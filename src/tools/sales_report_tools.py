"""
sales_report_tools.py — Automated & on-demand Daily Sales Report analytics for eCommerce-nextjs.

Aggregates orders, product quantities, categories, gross/net revenue, and
human-in-the-loop refund metrics for a given calendar day in the configured TIMEZONE.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from bson import ObjectId
from pymongo.errors import PyMongoError

from src.config import (
    MONGODB_CATEGORIES_COLLECTION,
    MONGODB_ORDERS_COLLECTION,
    MONGODB_PRODUCTS_COLLECTION,
    MONGODB_REFUNDS_COLLECTION,
    SLACK_SALES_REPORT_CHANNEL_ID,
    TIMEZONE,
)
from src.tools.mongo_tools import (
    extract_order_amount,
    extract_order_created_at,
    get_db,
    serialize_value,
)


def resolve_report_date(report_date: str = "") -> date:
    """Resolve '', 'today', 'yesterday', or 'YYYY-MM-DD' in the configured TIMEZONE."""
    tz = ZoneInfo(TIMEZONE)
    now_local = datetime.now(tz)
    cleaned = report_date.strip().lower()

    if not cleaned or cleaned == "today":
        return now_local.date()
    if cleaned == "yesterday":
        return now_local.date() - timedelta(days=1)

    return date.fromisoformat(cleaned)


def _to_utc_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _in_window(dt: datetime | None, start_utc: datetime, end_utc: datetime) -> bool:
    return dt is not None and start_utc <= dt < end_utc


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def generate_daily_sales_report(report_date: str = "") -> dict[str, Any]:
    """
    Build a comprehensive daily sales & refund report from MongoDB for the
    specified local calendar day (defaults to today in TIMEZONE).
    """
    try:
        target_date = resolve_report_date(report_date)
    except ValueError:
        return {
            "success": False,
            "error": f"Invalid report_date '{report_date}'. Use YYYY-MM-DD, 'today', or 'yesterday'.",
        }

    tz = ZoneInfo(TIMEZONE)
    day_start_local = datetime.combine(target_date, time.min, tzinfo=tz)
    day_end_local = day_start_local + timedelta(days=1)
    start_utc = day_start_local.astimezone(timezone.utc)
    end_utc = day_end_local.astimezone(timezone.utc)

    try:
        db = get_db()
        orders_col = db[MONGODB_ORDERS_COLLECTION]
        products_col = db[MONGODB_PRODUCTS_COLLECTION]
        categories_col = db[MONGODB_CATEGORIES_COLLECTION]
        refunds_col = db[MONGODB_REFUNDS_COLLECTION]

        # Fetch orders placed in the local day window (with createdAt fallback)
        day_orders = list(
            orders_col.find(
                {
                    "$or": [
                        {"placedAt": {"$gte": start_utc, "$lt": end_utc}},
                        {"createdAt": {"$gte": start_utc, "$lt": end_utc}},
                    ]
                }
            )
        )

        # Filter precisely by effective order placement timestamp
        orders_today: list[dict[str, Any]] = []
        for order in day_orders:
            placed_dt = extract_order_created_at(order)
            if _in_window(placed_dt, start_utc, end_utc):
                orders_today.append(order)

        # Load category name map and product -> category names map
        category_names: dict[str, str] = {}
        for cat in categories_col.find({}, {"name": 1}):
            cat_name = str(cat.get("name") or "").strip()
            if cat_name:
                category_names[str(cat["_id"])] = cat_name

        product_ids_raw: set[Any] = set()
        for order in orders_today:
            for item in order.get("items") or []:
                pid = item.get("productId")
                if pid is not None:
                    product_ids_raw.add(pid)
                    if isinstance(pid, str) and ObjectId.is_valid(pid):
                        product_ids_raw.add(ObjectId(pid))

        product_category_map: dict[str, list[str]] = {}
        if product_ids_raw:
            for prod in products_col.find(
                {"_id": {"$in": list(product_ids_raw)}},
                {"categories": 1},
            ):
                cats = [
                    category_names[str(cid)]
                    for cid in (prod.get("categories") or [])
                    if str(cid) in category_names
                ]
                product_category_map[str(prod["_id"])] = cats or ["Uncategorized"]

        # Order & product & category aggregations
        currency = "USD"
        status_breakdown: dict[str, int] = {}
        payment_methods: dict[str, dict[str, Any]] = {}
        product_stats: dict[str, dict[str, Any]] = {}
        category_stats: dict[str, dict[str, Any]] = {}

        active_orders = 0
        cancelled_orders = 0
        refunded_orders_placed_today = 0
        gross_sales = 0.0
        items_subtotal = 0.0
        shipping_collected = 0.0
        tax_collected = 0.0
        discounts_given = 0.0
        cancelled_amount = 0.0
        total_units_sold = 0

        for order in orders_today:
            order_total, order_currency = extract_order_amount(order)
            if order_currency:
                currency = order_currency

            status = str(order.get("status") or "placed").strip().lower()
            status_breakdown[status] = status_breakdown.get(status, 0) + 1

            if status == "cancelled":
                cancelled_orders += 1
                cancelled_amount += order_total
                continue

            active_orders += 1
            if status == "refunded":
                refunded_orders_placed_today += 1

            gross_sales += order_total
            pricing = order.get("pricing") or {}
            items_subtotal += _safe_float(pricing.get("itemsTotal"), order_total)
            shipping_collected += _safe_float(pricing.get("shippingFee"))
            tax_collected += _safe_float(pricing.get("tax"))
            discounts_given += _safe_float(pricing.get("discount"))

            pm = str(order.get("paymentMethod") or "Unknown").strip() or "Unknown"
            if pm not in payment_methods:
                payment_methods[pm] = {"orders": 0, "amount": 0.0}
            payment_methods[pm]["orders"] += 1
            payment_methods[pm]["amount"] = round(
                payment_methods[pm]["amount"] + order_total, 2
            )

            seen_products_in_order: set[str] = set()
            for item in order.get("items") or []:
                pid_str = str(item.get("productId") or item.get("name") or "unknown")
                pname = str(item.get("name") or "Unnamed Product").strip()
                pbrand = str(item.get("brand") or "").strip()
                qty = max(0, _safe_int(item.get("quantity"), 0))
                line_total = _safe_float(
                    item.get("lineTotal"),
                    _safe_float(item.get("unitPrice")) * qty,
                )
                cats = product_category_map.get(pid_str, ["Uncategorized"])

                total_units_sold += qty

                if pid_str not in product_stats:
                    product_stats[pid_str] = {
                        "product_id": pid_str,
                        "name": pname,
                        "brand": pbrand,
                        "categories": cats,
                        "units_sold": 0,
                        "revenue": 0.0,
                        "orders_count": 0,
                    }
                product_stats[pid_str]["units_sold"] += qty
                product_stats[pid_str]["revenue"] = round(
                    product_stats[pid_str]["revenue"] + line_total, 2
                )
                if pid_str not in seen_products_in_order:
                    product_stats[pid_str]["orders_count"] += 1
                    seen_products_in_order.add(pid_str)

                for cat_name in cats:
                    if cat_name not in category_stats:
                        category_stats[cat_name] = {
                            "category": cat_name,
                            "units_sold": 0,
                            "revenue": 0.0,
                            "_product_ids": set(),
                        }
                    category_stats[cat_name]["units_sold"] += qty
                    category_stats[cat_name]["revenue"] = round(
                        category_stats[cat_name]["revenue"] + line_total, 2
                    )
                    category_stats[cat_name]["_product_ids"].add(pid_str)

        products_sold = sorted(
            product_stats.values(),
            key=lambda p: (-p["units_sold"], -p["revenue"], p["name"]),
        )
        categories_sold = sorted(
            [
                {
                    "category": c["category"],
                    "units_sold": c["units_sold"],
                    "revenue": c["revenue"],
                    "products_count": len(c["_product_ids"]),
                }
                for c in category_stats.values()
            ],
            key=lambda c: (-c["units_sold"], -c["revenue"], c["category"]),
        )

        # Refund metrics for the day (requests created or resolved today)
        refund_docs_today = list(
            refunds_col.find(
                {
                    "$or": [
                        {"created_at": {"$gte": start_utc, "$lt": end_utc}},
                        {"reviewed_at": {"$gte": start_utc, "$lt": end_utc}},
                        {"updated_at": {"$gte": start_utc, "$lt": end_utc}},
                    ]
                }
            )
        )

        requests_created_today = 0
        approved_today = 0
        approved_amount_today = 0.0
        rejected_today = 0
        pending_created_today = 0
        approved_order_keys: set[str] = set()
        recent_requests: list[dict[str, Any]] = []

        for req in refund_docs_today:
            created_dt = _to_utc_datetime(req.get("created_at"))
            reviewed_dt = _to_utc_datetime(req.get("reviewed_at")) or _to_utc_datetime(
                req.get("updated_at")
            )
            req_status = str(req.get("status") or "").strip().lower()
            req_amount = _safe_float(req.get("amount"))

            created_in_day = _in_window(created_dt, start_utc, end_utc)
            resolved_in_day = req_status in ("approved", "rejected") and _in_window(
                reviewed_dt, start_utc, end_utc
            )

            if created_in_day:
                requests_created_today += 1
                if req_status == "pending_approval":
                    pending_created_today += 1

            if resolved_in_day:
                if req_status == "approved":
                    approved_today += 1
                    approved_amount_today += req_amount
                    if req.get("order_mongo_id") is not None:
                        approved_order_keys.add(str(req["order_mongo_id"]))
                    if req.get("order_id"):
                        approved_order_keys.add(str(req["order_id"]))
                elif req_status == "rejected":
                    rejected_today += 1

            if created_in_day or resolved_in_day:
                recent_requests.append(
                    {
                        "refund_request_id": req.get("refund_request_id"),
                        "order_id": req.get("order_id"),
                        "amount": round(req_amount, 2),
                        "currency": str(req.get("currency") or currency),
                        "status": req_status,
                        "reason": req.get("reason", ""),
                        "reviewed_by": req.get("reviewed_by"),
                    }
                )

        # Also count any orders refunded directly in MongoDB today without a refund_request record
        direct_refunded_today = list(
            orders_col.find(
                {
                    "status": "refunded",
                    "refundedAt": {"$gte": start_utc, "$lt": end_utc},
                }
            )
        )
        for ord_doc in direct_refunded_today:
            oid_str = str(ord_doc.get("_id"))
            onum_str = str(ord_doc.get("orderNumber") or "")
            if oid_str not in approved_order_keys and onum_str not in approved_order_keys:
                amt = _safe_float(ord_doc.get("refundAmount")) or extract_order_amount(ord_doc)[0]
                approved_today += 1
                approved_amount_today += amt

        total_open_pending = refunds_col.count_documents({"status": "pending_approval"})

        net_revenue = round(gross_sales - approved_amount_today, 2)
        avg_order_value = round(gross_sales / active_orders, 2) if active_orders > 0 else 0.0

        return serialize_value(
            {
                "success": True,
                "date": target_date.isoformat(),
                "timezone": TIMEZONE,
                "generated_at": datetime.now(tz).isoformat(),
                "currency": currency,
                "orders": {
                    "total_orders": len(orders_today),
                    "active_orders": active_orders,
                    "cancelled_orders": cancelled_orders,
                    "refunded_orders_placed_today": refunded_orders_placed_today,
                    "status_breakdown": status_breakdown,
                },
                "financials": {
                    "gross_sales": round(gross_sales, 2),
                    "items_subtotal": round(items_subtotal, 2),
                    "shipping_collected": round(shipping_collected, 2),
                    "tax_collected": round(tax_collected, 2),
                    "discounts_given": round(discounts_given, 2),
                    "cancelled_amount": round(cancelled_amount, 2),
                    "total_refunded_amount": round(approved_amount_today, 2),
                    "net_revenue": net_revenue,
                    "average_order_value": avg_order_value,
                    "total_units_sold": total_units_sold,
                },
                "top_product": products_sold[0] if products_sold else None,
                "top_category": categories_sold[0] if categories_sold else None,
                "products_sold": products_sold,
                "categories_sold": categories_sold,
                "refunds": {
                    "requests_created_today": requests_created_today,
                    "resolved_today": approved_today + rejected_today,
                    "approved_today": approved_today,
                    "approved_amount_today": round(approved_amount_today, 2),
                    "rejected_today": rejected_today,
                    "pending_created_today": pending_created_today,
                    "total_open_pending": total_open_pending,
                    "recent_requests": recent_requests,
                },
                "payment_methods": payment_methods,
                "error": None,
            }
        )
    except (ValueError, PyMongoError) as exc:
        return {"success": False, "date": target_date.isoformat(), "error": str(exc)}


def send_daily_sales_report_to_slack(
    report_date: str = "",
    channel_id: str = "",
    triggered_by: str = "scheduler",
) -> dict[str, Any]:
    """Generate the daily sales report for `report_date` and post it to Slack."""
    from src.tools.slack_tools import post_daily_sales_report

    report = generate_daily_sales_report(report_date)
    if not report.get("success"):
        return {
            "success": False,
            "report": report,
            "slack": {"ok": False, "error": report.get("error")},
            "error": report.get("error"),
        }

    target_channel = (channel_id or SLACK_SALES_REPORT_CHANNEL_ID).strip()
    slack_res = post_daily_sales_report(
        report=report,
        channel_id=target_channel,
        triggered_by=triggered_by,
    )
    return {
        "success": bool(slack_res.get("ok")),
        "report": report,
        "slack": slack_res,
        "error": slack_res.get("error"),
    }
