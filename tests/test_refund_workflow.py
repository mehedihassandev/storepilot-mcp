"""
Unit tests for MongoDB human-in-the-loop refund workflow, Slack signature
verification, webhook HTTP endpoints, and FastMCP tool registration.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import urlencode

# Ensure required config vars exist when running in environments without .env
os.environ.setdefault("SLACK_BOT_TOKEN", "xoxb-test-token")
os.environ.setdefault("SLACK_CHANNEL_IDS", "C12345678")
os.environ.setdefault("GITHUB_TOKEN", "ghp_test_token")
os.environ.setdefault("MONGODB_URI", "mongodb://localhost:27017")
os.environ.setdefault("SLACK_SIGNING_SECRET", "test-slack-signing-secret")

from starlette.testclient import TestClient  # noqa: E402

from src import server  # noqa: E402
from src import webhook_server  # noqa: E402
from src.tools import mongo_tools, refund_tools  # noqa: E402


class _InsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class _InMemoryCursor:
    def __init__(self, docs: list[dict]):
        self._docs = docs

    def sort(self, field: str, direction: int):
        reverse = direction < 0
        self._docs.sort(key=lambda d: str(d.get(field, "")), reverse=reverse)
        return self

    def limit(self, n: int):
        self._docs = self._docs[:n]
        return self

    def __iter__(self):
        return iter(self._docs)


class InMemoryCollection:
    """Minimal in-memory MongoDB Collection mock for unit testing."""

    def __init__(self, initial_docs: list[dict] | None = None):
        self.docs: list[dict] = [deepcopy(d) for d in (initial_docs or [])]

    @staticmethod
    def _match(doc: dict, flt: dict) -> bool:
        for k, v in flt.items():
            if k == "$or":
                if not any(InMemoryCollection._match(doc, clause) for clause in v):
                    return False
            elif k == "$and":
                if not all(InMemoryCollection._match(doc, clause) for clause in v):
                    return False
            elif isinstance(v, dict) and "$lte" in v:
                val = doc.get(k)
                if val is None or val > v["$lte"]:
                    return False
            else:
                doc_val = doc.get(k)
                if doc_val != v and str(doc_val) != str(v):
                    return False
        return True

    def find_one(self, flt: dict) -> dict | None:
        for d in self.docs:
            if self._match(d, flt):
                return deepcopy(d)
        return None

    def find(self, flt: dict | None = None):
        flt = flt or {}
        matched = [deepcopy(d) for d in self.docs if self._match(d, flt)]
        return _InMemoryCursor(matched)

    def insert_one(self, doc: dict) -> _InsertResult:
        copied = deepcopy(doc)
        copied.setdefault("_id", f"mock_{len(self.docs) + 1}")
        self.docs.append(copied)
        return _InsertResult(copied["_id"])

    def update_one(self, flt: dict, update: dict):
        for d in self.docs:
            if self._match(d, flt):
                for k, v in update.get("$set", {}).items():
                    d[k] = deepcopy(v)
                return

    def find_one_and_update(self, flt: dict, update: dict, return_document=None):
        for d in self.docs:
            if self._match(d, flt):
                for k, v in update.get("$set", {}).items():
                    d[k] = deepcopy(v)
                return deepcopy(d)
        return None


class FakeDB:
    def __init__(
        self,
        orders: list[dict] | None = None,
        refunds: list[dict] | None = None,
        products: list[dict] | None = None,
    ):
        self._collections = {
            "orders": InMemoryCollection(orders),
            "refund_requests": InMemoryCollection(refunds),
            "products": InMemoryCollection(products),
        }

    def __getitem__(self, name: str) -> InMemoryCollection:
        return self._collections[name]


def _sign_slack(secret: str, ts: str, body: bytes) -> str:
    basestring = f"v0:{ts}:{body.decode('utf-8')}".encode("utf-8")
    return "v0=" + hmac.new(secret.encode("utf-8"), basestring, hashlib.sha256).hexdigest()


class RefundWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.sample_order = {
            "_id": "ord_mongo_1",
            "orderNumber": "ORD-1001",
            "customerEmail": "buyer@example.com",
            "totalAmount": 129.50,
            "currency": "USD",
            "status": "paid",
            "createdAt": datetime.now(timezone.utc) - timedelta(days=3),
        }
        self.fake_db = FakeDB(orders=[self.sample_order])

    def test_request_refund_does_not_refund_directly_and_posts_to_slack(self):
        with (
            patch.object(refund_tools, "get_db", return_value=self.fake_db),
            patch.object(
                refund_tools,
                "post_refund_approval_request",
                return_value={"ok": True, "channel": "C12345678", "ts": "1700000.123", "error": None},
            ) as mock_slack,
        ):
            res = refund_tools.request_refund(
                order_id="ORD-1001",
                reason="Damaged item",
                customer_email="buyer@example.com",
            )

        self.assertTrue(res["success"])
        self.assertFalse(res["refund_executed"])
        self.assertEqual(res["status"], "pending_approval")
        self.assertTrue(res["slack_notified"])
        mock_slack.assert_called_once()

        # Order status must remain "paid", only refundStatus becomes pending_approval
        stored_order = self.fake_db["orders"].find_one({"orderNumber": "ORD-1001"})
        self.assertEqual(stored_order["status"], "paid")
        self.assertEqual(stored_order["refundStatus"], "pending_approval")

    def test_request_refund_is_idempotent_while_pending(self):
        with (
            patch.object(refund_tools, "get_db", return_value=self.fake_db),
            patch.object(
                refund_tools,
                "post_refund_approval_request",
                return_value={"ok": True, "channel": "C12345678", "ts": "1700000.123", "error": None},
            ) as mock_slack,
        ):
            first = refund_tools.request_refund(order_id="ORD-1001", reason="Wrong size")
            second = refund_tools.request_refund(order_id="ORD-1001", reason="Wrong size")

        self.assertEqual(
            first["refund_request"]["refund_request_id"],
            second["refund_request"]["refund_request_id"],
        )
        self.assertTrue(second["already_pending"])
        self.assertEqual(mock_slack.call_count, 1)

    def test_request_refund_rejects_mismatched_email(self):
        with patch.object(refund_tools, "get_db", return_value=self.fake_db):
            res = refund_tools.request_refund(
                order_id="ORD-1001",
                reason="Want refund",
                customer_email="attacker@example.com",
            )
        self.assertFalse(res["success"])
        self.assertIn("does not match", res["error"])

    def test_approve_refund_updates_mongodb_and_prevents_double_approval(self):
        with (
            patch.object(refund_tools, "get_db", return_value=self.fake_db),
            patch.object(
                refund_tools,
                "post_refund_approval_request",
                return_value={"ok": True, "channel": "C12345678", "ts": "1700000.123", "error": None},
            ),
            patch.object(
                refund_tools,
                "update_refund_slack_message",
                return_value={"ok": True, "error": None},
            ) as mock_update,
        ):
            created = refund_tools.request_refund(order_id="ORD-1001", reason="Defective")
            req_id = created["refund_request"]["refund_request_id"]

            approved = refund_tools.resolve_refund_request(
                refund_request_id=req_id,
                decision="approved",
                reviewer="@mehedi",
            )
            duplicate = refund_tools.resolve_refund_request(
                refund_request_id=req_id,
                decision="approved",
                reviewer="@other",
            )

        self.assertTrue(approved["success"])
        self.assertTrue(approved["refund_executed"])
        self.assertEqual(approved["decision"], "approved")
        self.assertFalse(duplicate["success"])
        self.assertTrue(duplicate["already_resolved"])
        mock_update.assert_called_once()

        stored_order = self.fake_db["orders"].find_one({"orderNumber": "ORD-1001"})
        self.assertEqual(stored_order["status"], "refunded")
        self.assertEqual(stored_order["refundStatus"], "refunded")
        self.assertEqual(stored_order["refundApprovedBy"], "@mehedi")

    def test_reject_refund_keeps_order_paid(self):
        with (
            patch.object(refund_tools, "get_db", return_value=self.fake_db),
            patch.object(
                refund_tools,
                "post_refund_approval_request",
                return_value={"ok": True, "channel": "C12345678", "ts": "1700000.123", "error": None},
            ),
            patch.object(
                refund_tools,
                "update_refund_slack_message",
                return_value={"ok": True, "error": None},
            ),
        ):
            created = refund_tools.request_refund(order_id="ORD-1001", reason="Changed mind")
            rejected = refund_tools.resolve_refund_request(
                refund_request_id=created["refund_request"]["refund_request_id"],
                decision="rejected",
                reviewer="@mehedi",
                note="Final sale item",
            )

        self.assertTrue(rejected["success"])
        self.assertFalse(rejected["refund_executed"])
        self.assertEqual(rejected["decision"], "rejected")

        stored_order = self.fake_db["orders"].find_one({"orderNumber": "ORD-1001"})
        self.assertEqual(stored_order["status"], "paid")
        self.assertEqual(stored_order["refundStatus"], "rejected")


class WebhookAndServerTests(unittest.TestCase):
    def setUp(self):
        self.fake_db = FakeDB(
            orders=[
                {
                    "_id": "ord_mongo_2",
                    "orderNumber": "ORD-2002",
                    "customerEmail": "shopper@example.com",
                    "totalAmount": 50.0,
                    "currency": "USD",
                    "status": "paid",
                }
            ],
            products=[
                {"_id": "prod_1", "name": "Wireless Mouse", "stock": 3},
            ],
        )
        self.client = TestClient(webhook_server.create_webhook_app())

    def test_slack_signature_verification(self):
        secret = "test-secret"
        slack_payload = json.dumps({"type": "block_actions", "actions": []})
        raw_body = urlencode({"payload": slack_payload}).encode("utf-8")

        with patch.object(webhook_server, "SLACK_SIGNING_SECRET", secret):
            bad_ts = str(int(time.time()))
            bad_resp = self.client.post(
                "/slack/interactivity",
                content=raw_body,
                headers={
                    "content-type": "application/x-www-form-urlencoded",
                    "x-slack-request-timestamp": bad_ts,
                    "x-slack-signature": "v0=wrong",
                },
            )
            self.assertEqual(bad_resp.status_code, 401)

            stale_ts = str(int(time.time()) - 400)
            stale_resp = self.client.post(
                "/slack/interactivity",
                content=raw_body,
                headers={
                    "content-type": "application/x-www-form-urlencoded",
                    "x-slack-request-timestamp": stale_ts,
                    "x-slack-signature": _sign_slack(secret, stale_ts, raw_body),
                },
            )
            self.assertEqual(stale_resp.status_code, 401)

            good_ts = str(int(time.time()))
            good_resp = self.client.post(
                "/slack/interactivity",
                content=raw_body,
                headers={
                    "content-type": "application/x-www-form-urlencoded",
                    "x-slack-request-timestamp": good_ts,
                    "x-slack-signature": _sign_slack(secret, good_ts, raw_body),
                },
            )
            self.assertEqual(good_resp.status_code, 200)

    def test_http_chatbot_request_and_slack_approval_flow(self):
        with (
            patch.object(refund_tools, "get_db", return_value=self.fake_db),
            patch.object(
                refund_tools,
                "post_refund_approval_request",
                return_value={"ok": True, "channel": "C12345678", "ts": "1700000.999", "error": None},
            ),
            patch.object(
                refund_tools,
                "update_refund_slack_message",
                return_value={"ok": True, "error": None},
            ),
            patch.object(webhook_server, "SLACK_SIGNING_SECRET", "test-secret"),
            patch.object(webhook_server, "WEBHOOK_API_TOKEN", "bridge-secret"),
        ):
            # 0. Unauthorized chatbot call rejected
            unauth_bot = self.client.post(
                "/api/refund-requests",
                json={"order_id": "ORD-2002", "reason": "Late delivery"},
            )
            self.assertEqual(unauth_bot.status_code, 401)

            # 1. Next.js chatbot submits refund request
            create_resp = self.client.post(
                "/api/refund-requests",
                headers={"Authorization": "Bearer bridge-secret"},
                json={
                    "order_id": "ORD-2002",
                    "customer_email": "shopper@example.com",
                    "reason": "Late delivery",
                },
            )
            self.assertEqual(create_resp.status_code, 200)
            created = create_resp.json()
            self.assertFalse(created["refund_executed"])
            req_id = created["refund_request"]["refund_request_id"]

            # 2. Unauthorized Slack callback fails with 401
            unauth = self.client.post("/slack/interactivity", content=b"payload={}")
            self.assertEqual(unauth.status_code, 401)

            # 3. Valid Slack Approve button click completes refund
            slack_payload = json.dumps(
                {
                    "type": "block_actions",
                    "user": {"username": "admin_mehedi"},
                    "actions": [{"action_id": "approve_refund", "value": req_id}],
                }
            )
            raw_body = urlencode({"payload": slack_payload}).encode("utf-8")
            ts = str(int(time.time()))
            sig = _sign_slack("test-secret", ts, raw_body)

            slack_resp = self.client.post(
                "/slack/interactivity",
                content=raw_body,
                headers={
                    "content-type": "application/x-www-form-urlencoded",
                    "x-slack-request-timestamp": ts,
                    "x-slack-signature": sig,
                },
            )
            self.assertEqual(slack_resp.status_code, 200)
            self.assertTrue(slack_resp.json()["ok"])

            # Order is now refunded in MongoDB
            self.assertEqual(
                self.fake_db["orders"].find_one({"orderNumber": "ORD-2002"})["status"],
                "refunded",
            )

            # 4. Chatbot polls status by refund_request_id and by order_id
            status_resp = self.client.get(
                f"/api/refund-requests/{req_id}",
                headers={"Authorization": "Bearer bridge-secret"},
            )
            self.assertEqual(status_resp.status_code, 200)
            self.assertEqual(status_resp.json()["refund_requests"][0]["status"], "approved")

            by_order_resp = self.client.get(
                "/api/refund-requests",
                params={"order_id": "ORD-2002"},
                headers={"Authorization": "Bearer bridge-secret"},
            )
            self.assertEqual(by_order_resp.status_code, 200)
            self.assertEqual(by_order_resp.json()["count"], 1)
            self.assertEqual(by_order_resp.json()["refund_requests"][0]["refund_request_id"], req_id)

    def test_mcp_server_registers_all_tools_and_stock_tool_works(self):
        health = server.server_health()
        self.assertEqual(health["server"], "storepilot-mcp")
        self.assertEqual(len(health["tools_available"]), 17)
        self.assertIn("request_refund", health["tools_available"])
        self.assertIn("lookup_order", health["tools_available"])
        self.assertIn("get_daily_sales_report", health["tools_available"])
        self.assertIn("send_daily_sales_report", health["tools_available"])

        with patch.object(mongo_tools, "get_db", return_value=self.fake_db):
            stock_res = server.check_product_stock(low_stock_threshold=5)
        self.assertIsNone(stock_res["error"])
        self.assertEqual(stock_res["count"], 1)
        self.assertEqual(stock_res["products"][0]["name"], "Wireless Mouse")

    def test_extract_order_amount_supports_nextjs_pricing_schema(self):
        order_doc = {
            "orderNumber": "ORD-9001",
            "pricing": {
                "itemsTotal": 90.0,
                "shippingFee": 10.0,
                "tax": 5.0,
                "discount": 0.0,
                "orderTotal": 105.0,
                "currency": "USD",
            },
        }
        amount, currency = mongo_tools.extract_order_amount(order_doc)
        self.assertEqual(amount, 105.0)
        self.assertEqual(currency, "USD")

    def test_extract_order_created_at_supports_placed_at(self):
        placed = datetime(2026, 11, 20, 10, 30, tzinfo=timezone.utc)
        parsed = mongo_tools.extract_order_created_at({"placedAt": placed})
        self.assertEqual(parsed, placed)

    def test_http_mcp_endpoint_requires_bearer_and_lists_tools(self):
        with patch.object(webhook_server, "WEBHOOK_API_TOKEN", "mcp-secret"):
            with TestClient(webhook_server.create_webhook_app()) as mcp_client:
                root_resp = mcp_client.get("/")
                self.assertEqual(root_resp.status_code, 200)
                self.assertEqual(root_resp.json()["mcp_endpoint"], "/mcp")

                unauth_resp = mcp_client.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                    headers={"Accept": "application/json, text/event-stream"},
                )
                self.assertEqual(unauth_resp.status_code, 401)

                headers = {
                    "Authorization": "Bearer mcp-secret",
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                }
                init_resp = mcp_client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "test-client", "version": "1.0.0"},
                        },
                    },
                )
                self.assertEqual(init_resp.status_code, 200)

                tools_resp = mcp_client.post(
                    "/mcp",
                    headers=headers,
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                )
                self.assertEqual(tools_resp.status_code, 200)
                tool_names = [t["name"] for t in tools_resp.json()["result"]["tools"]]
                self.assertEqual(len(tool_names), 17)
                self.assertIn("request_refund", tool_names)
                self.assertIn("get_daily_sales_report", tool_names)


if __name__ == "__main__":
    unittest.main()
