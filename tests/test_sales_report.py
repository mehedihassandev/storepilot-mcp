"""
Unit tests for daily eCommerce sales report analytics, Slack formatting,
23:59 scheduler registration, Slack slash command / button triggers, and n8n HTTP API.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import unittest
from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.parse import urlencode

os.environ.setdefault("SLACK_BOT_TOKEN", "xoxb-test-token")
os.environ.setdefault("SLACK_CHANNEL_IDS", "C12345678")
os.environ.setdefault("GITHUB_TOKEN", "ghp_test_token")
os.environ.setdefault("OBSIDIAN_VAULT_PATH", "/tmp/obsidian-test-vault")
os.environ.setdefault("MONGODB_URI", "mongodb://localhost:27017")
os.environ.setdefault("SLACK_SIGNING_SECRET", "test-secret")

from starlette.testclient import TestClient  # noqa: E402

from src import scheduler, server, webhook_server  # noqa: E402
from src.tools import mongo_tools, sales_report_tools, slack_tools  # noqa: E402


class _SimpleCursor:
    def __init__(self, docs: list[dict]):
        self._docs = docs

    def __iter__(self):
        return iter(self._docs)


class _SimpleCollection:
    def __init__(self, docs: list[dict] | None = None):
        self.docs = [deepcopy(d) for d in (docs or [])]

    @staticmethod
    def _match(doc: dict, flt: dict) -> bool:
        for k, v in flt.items():
            if k == "$or":
                if not any(_SimpleCollection._match(doc, clause) for clause in v):
                    return False
            elif isinstance(v, dict):
                val = doc.get(k)
                if "$in" in v:
                    if val not in v["$in"] and str(val) not in [str(x) for x in v["$in"]]:
                        return False
                if "$gte" in v:
                    if val is None or val < v["$gte"]:
                        return False
                if "$lt" in v:
                    if val is None or val >= v["$lt"]:
                        return False
            else:
                if doc.get(k) != v:
                    return False
        return True

    def find(self, flt: dict | None = None, _projection: dict | None = None):
        flt = flt or {}
        return _SimpleCursor([deepcopy(d) for d in self.docs if self._match(d, flt)])

    def count_documents(self, flt: dict | None = None) -> int:
        flt = flt or {}
        return sum(1 for d in self.docs if self._match(d, flt))


class _SimpleDB:
    def __init__(self, collections: dict[str, _SimpleCollection]):
        self._cols = collections

    def __getitem__(self, name: str) -> _SimpleCollection:
        return self._cols[name]


def _sign_slack(secret: str, timestamp: str, body: bytes) -> str:
    base = f"v0:{timestamp}:{body.decode('utf-8')}".encode("utf-8")
    return "v0=" + hmac.new(secret.encode("utf-8"), base, hashlib.sha256).hexdigest()


class DailySalesReportTests(unittest.TestCase):
    def setUp(self):
        # 2026-12-01 06:00 UTC = 2026-12-01 12:00 Asia/Dhaka
        self.day_ts = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)
        self.prev_day_ts = datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)

        self.fake_db = _SimpleDB(
            {
                "categories": _SimpleCollection(
                    [
                        {"_id": "cat_audio", "name": "Audio"},
                        {"_id": "cat_acc", "name": "Accessories"},
                    ]
                ),
                "products": _SimpleCollection(
                    [
                        {"_id": "prod_1", "name": "Studio Headphones", "categories": ["cat_audio"]},
                        {"_id": "prod_2", "name": "Wireless Mouse", "categories": ["cat_acc"]},
                    ]
                ),
                "orders": _SimpleCollection(
                    [
                        {
                            "_id": "ord_1",
                            "orderNumber": "ORD-101",
                            "status": "delivered",
                            "paymentMethod": "Credit/Debit Card",
                            "placedAt": self.day_ts,
                            "pricing": {
                                "itemsTotal": 200.0,
                                "shippingFee": 0.0,
                                "tax": 16.0,
                                "discount": 0.0,
                                "orderTotal": 216.0,
                                "currency": "USD",
                            },
                            "items": [
                                {
                                    "productId": "prod_1",
                                    "name": "Studio Headphones",
                                    "brand": "SoundMax",
                                    "quantity": 2,
                                    "unitPrice": 100.0,
                                    "lineTotal": 200.0,
                                }
                            ],
                        },
                        {
                            "_id": "ord_2",
                            "orderNumber": "ORD-102",
                            "status": "refunded",
                            "paymentMethod": "bKash",
                            "placedAt": self.day_ts,
                            "pricing": {
                                "itemsTotal": 50.0,
                                "shippingFee": 0.0,
                                "tax": 4.0,
                                "discount": 0.0,
                                "orderTotal": 54.0,
                                "currency": "USD",
                            },
                            "items": [
                                {
                                    "productId": "prod_2",
                                    "name": "Wireless Mouse",
                                    "brand": "Logi",
                                    "quantity": 1,
                                    "unitPrice": 50.0,
                                    "lineTotal": 50.0,
                                }
                            ],
                        },
                        {
                            "_id": "ord_cancelled",
                            "orderNumber": "ORD-103",
                            "status": "cancelled",
                            "paymentMethod": "Cash On Delivery",
                            "placedAt": self.day_ts,
                            "pricing": {
                                "itemsTotal": 999.0,
                                "shippingFee": 0.0,
                                "tax": 0.0,
                                "discount": 0.0,
                                "orderTotal": 999.0,
                                "currency": "USD",
                            },
                            "items": [
                                {
                                    "productId": "prod_2",
                                    "name": "Wireless Mouse",
                                    "brand": "Logi",
                                    "quantity": 10,
                                    "unitPrice": 99.9,
                                    "lineTotal": 999.0,
                                }
                            ],
                        },
                        {
                            # Yesterday's order should NOT appear in 2026-12-01 sales
                            "_id": "ord_old",
                            "orderNumber": "ORD-100",
                            "status": "delivered",
                            "paymentMethod": "Credit/Debit Card",
                            "placedAt": self.prev_day_ts,
                            "pricing": {"orderTotal": 500.0, "currency": "USD"},
                            "items": [],
                        },
                    ]
                ),
                "refund_requests": _SimpleCollection(
                    [
                        {
                            "refund_request_id": "REF-APP1",
                            "order_id": "ORD-102",
                            "order_mongo_id": "ord_2",
                            "amount": 54.0,
                            "currency": "USD",
                            "status": "approved",
                            "reason": "Defective",
                            "reviewed_by": "@admin",
                            "created_at": self.day_ts,
                            "reviewed_at": self.day_ts,
                            "updated_at": self.day_ts,
                        },
                        {
                            "refund_request_id": "REF-REJ1",
                            "order_id": "ORD-101",
                            "order_mongo_id": "ord_1",
                            "amount": 216.0,
                            "currency": "USD",
                            "status": "rejected",
                            "reason": "Changed mind",
                            "reviewed_by": "@admin",
                            "created_at": self.day_ts,
                            "reviewed_at": self.day_ts,
                            "updated_at": self.day_ts,
                        },
                        {
                            "refund_request_id": "REF-PEN1",
                            "order_id": "ORD-100",
                            "order_mongo_id": "ord_old",
                            "amount": 500.0,
                            "currency": "USD",
                            "status": "pending_approval",
                            "reason": "Late delivery",
                            "created_at": self.day_ts,
                            "updated_at": self.day_ts,
                        },
                    ]
                ),
            }
        )
        self.client = TestClient(webhook_server.app)

    def test_generate_daily_sales_report_aggregates_products_categories_and_refunds(self):
        with patch.object(sales_report_tools, "get_db", return_value=self.fake_db):
            report = sales_report_tools.generate_daily_sales_report("2026-12-01")

        self.assertTrue(report["success"])
        self.assertEqual(report["orders"]["total_orders"], 3)
        self.assertEqual(report["orders"]["active_orders"], 2)
        self.assertEqual(report["orders"]["cancelled_orders"], 1)

        # Gross = 216 + 54 = 270 (cancelled 999 excluded); Refunded = 54; Net = 216
        self.assertEqual(report["financials"]["gross_sales"], 270.0)
        self.assertEqual(report["financials"]["total_refunded_amount"], 54.0)
        self.assertEqual(report["financials"]["net_revenue"], 216.0)
        self.assertEqual(report["financials"]["total_units_sold"], 3)

        self.assertEqual(report["top_product"]["name"], "Studio Headphones")
        self.assertEqual(report["top_product"]["units_sold"], 2)
        self.assertEqual(report["top_category"]["category"], "Audio")
        self.assertEqual(report["top_category"]["units_sold"], 2)

        self.assertEqual(report["refunds"]["requests_created_today"], 3)
        self.assertEqual(report["refunds"]["approved_today"], 1)
        self.assertEqual(report["refunds"]["rejected_today"], 1)
        self.assertEqual(report["refunds"]["pending_created_today"], 1)
        self.assertEqual(report["refunds"]["total_open_pending"], 1)

    def test_post_daily_sales_report_and_n8n_http_endpoints(self):
        posted = []

        def fake_post(channel, text, blocks):
            posted.append({"channel": channel, "text": text, "blocks": blocks})
            return {"ok": True, "channel": channel, "ts": "1700000000.1"}

        with (
            patch.object(sales_report_tools, "get_db", return_value=self.fake_db),
            patch.object(slack_tools._client, "chat_postMessage", side_effect=fake_post),
            patch.object(webhook_server, "WEBHOOK_API_TOKEN", "n8n-secret"),
            patch.object(sales_report_tools, "SLACK_SALES_REPORT_CHANNEL_ID", "C_SALES"),
            patch.object(slack_tools, "SLACK_SALES_REPORT_CHANNEL_ID", "C_SALES"),
        ):
            # Unauthorized without token
            unauth = self.client.get("/api/reports/daily-sales?date=2026-12-01")
            self.assertEqual(unauth.status_code, 401)

            # GET JSON report (for n8n)
            get_res = self.client.get(
                "/api/reports/daily-sales?date=2026-12-01",
                headers={"Authorization": "Bearer n8n-secret"},
            )
            self.assertEqual(get_res.status_code, 200)
            self.assertEqual(get_res.json()["financials"]["net_revenue"], 216.0)

            # POST report to Slack
            post_res = self.client.post(
                "/api/reports/daily-sales",
                json={"date": "2026-12-01", "triggered_by": "n8n"},
                headers={"Authorization": "Bearer n8n-secret"},
            )
            self.assertEqual(post_res.status_code, 200)
            self.assertTrue(post_res.json()["success"])
            self.assertEqual(len(posted), 1)
            self.assertEqual(posted[0]["channel"], "C_SALES")

    def test_slack_slash_command_and_button_trigger_sales_report(self):
        posted = []

        def fake_post(channel, text, blocks):
            posted.append({"channel": channel, "text": text, "blocks": blocks})
            return {"ok": True, "channel": channel, "ts": "1700000000.2"}

        with (
            patch.object(sales_report_tools, "get_db", return_value=self.fake_db),
            patch.object(slack_tools._client, "chat_postMessage", side_effect=fake_post),
            patch.object(webhook_server, "SLACK_SIGNING_SECRET", "test-secret"),
            patch.object(webhook_server, "SLACK_SALES_REPORT_CHANNEL_ID", "C_SALES"),
            patch.object(sales_report_tools, "SLACK_SALES_REPORT_CHANNEL_ID", "C_SALES"),
            patch.object(slack_tools, "SLACK_SALES_REPORT_CHANNEL_ID", "C_SALES"),
        ):
            # 1. Slash command /sales-report 2026-12-01
            cmd_body = urlencode(
                {
                    "command": "/sales-report",
                    "text": "2026-12-01",
                    "channel_id": "C_SALES",
                    "user_name": "mehedi",
                }
            ).encode("utf-8")
            ts = str(int(time.time()))
            cmd_resp = self.client.post(
                "/slack/commands",
                content=cmd_body,
                headers={
                    "content-type": "application/x-www-form-urlencoded",
                    "x-slack-request-timestamp": ts,
                    "x-slack-signature": _sign_slack("test-secret", ts, cmd_body),
                },
            )
            self.assertEqual(cmd_resp.status_code, 200)
            self.assertIn("Generating daily sales report", cmd_resp.json()["text"])

            # Wait briefly for background thread
            for _ in range(20):
                if posted:
                    break
                time.sleep(0.02)
            self.assertEqual(len(posted), 1)

            # 2. Interactive button click ("🔄 Generate Latest Report")
            btn_payload = json.dumps(
                {
                    "type": "block_actions",
                    "user": {"username": "mehedi"},
                    "channel": {"id": "C_SALES"},
                    "actions": [{"action_id": "generate_sales_report", "value": "2026-12-01"}],
                }
            )
            btn_body = urlencode({"payload": btn_payload}).encode("utf-8")
            btn_resp = self.client.post(
                "/slack/interactivity",
                content=btn_body,
                headers={
                    "content-type": "application/x-www-form-urlencoded",
                    "x-slack-request-timestamp": ts,
                    "x-slack-signature": _sign_slack("test-secret", ts, btn_body),
                },
            )
            self.assertEqual(btn_resp.status_code, 200)
            self.assertTrue(btn_resp.json()["ok"])
            self.assertEqual(len(posted), 2)

    def test_scheduler_registers_daily_sales_report_at_23_59(self):
        sched = scheduler.create_sales_report_scheduler()
        jobs = {j.id: j for j in sched.get_jobs()}
        self.assertIn("daily_sales_report", jobs)
        self.assertIn("23", str(jobs["daily_sales_report"].trigger))
        self.assertIn("59", str(jobs["daily_sales_report"].trigger))


if __name__ == "__main__":
    unittest.main()
