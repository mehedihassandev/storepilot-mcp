"""
mongo_tools.py — MongoDB connection and read/query helpers for eCommerce-nextjs.

Uses lazy connection initialization so importing the MCP server works even if
MONGODB_URI has not been configured yet; tools return a clear config error instead.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from bson import ObjectId
from bson.decimal128 import Decimal128
from pymongo import MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError

from src.config import (
    MONGODB_DB_NAME,
    MONGODB_ORDERS_COLLECTION,
    MONGODB_PRODUCTS_COLLECTION,
    MONGODB_REFUNDS_COLLECTION,
    MONGODB_URI,
)

_client: MongoClient | None = None


def _get_client() -> MongoClient:
    """Return a cached MongoClient, raising a clear error if MONGODB_URI is unset."""
    global _client
    if not MONGODB_URI:
        raise ValueError(
            "MONGODB_URI is not configured. Add MONGODB_URI to eCommerce-nextjs-mcp/.env."
        )
    if _client is None:
        _client = MongoClient(MONGODB_URI, serverSelectionTimeoutMS=5000)
    return _client


def get_db() -> Database:
    """Return the configured MongoDB database instance."""
    return _get_client()[MONGODB_DB_NAME]


def serialize_value(value: Any) -> Any:
    """Convert BSON/Mongo types into JSON-serializable Python values."""
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, Decimal128):
        return float(value.to_decimal())
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    if isinstance(value, list):
        return [serialize_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): serialize_value(v) for k, v in value.items()}
    return value


def build_order_filter(order_id: str) -> dict[str, Any]:
    """Match an order across common Next.js/Mongoose ID fields."""
    cleaned = order_id.strip()
    clauses: list[dict[str, Any]] = [
        {"orderNumber": cleaned},
        {"orderId": cleaned},
        {"_id": cleaned},
    ]
    if ObjectId.is_valid(cleaned):
        clauses.insert(0, {"_id": ObjectId(cleaned)})
    return {"$or": clauses}


def extract_order_email(order_doc: dict[str, Any]) -> str:
    """Extract customer email from common eCommerce order document shapes."""
    for key in ("customerEmail", "email", "userEmail"):
        val = order_doc.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    for nested_key in ("customer", "user", "shippingAddress", "billingAddress"):
        nested = order_doc.get(nested_key)
        if isinstance(nested, dict):
            email = nested.get("email")
            if isinstance(email, str) and email.strip():
                return email.strip()

    return ""


def extract_order_amount(order_doc: dict[str, Any]) -> tuple[float, str]:
    """Extract (amount, currency) from common order total fields (including eCommerce-nextjs pricing)."""
    pricing = order_doc.get("pricing")
    if isinstance(pricing, dict):
        currency = str(pricing.get("currency") or order_doc.get("currency") or "USD").upper()
        raw_total = pricing.get("orderTotal")
        if raw_total is not None:
            try:
                if isinstance(raw_total, Decimal128):
                    return float(raw_total.to_decimal()), currency
                return float(raw_total), currency
            except (TypeError, ValueError):
                pass

    currency = str(order_doc.get("currency") or "USD").upper()
    for key in ("totalAmount", "totalPrice", "total", "amount", "grandTotal"):
        raw = order_doc.get(key)
        if raw is not None:
            try:
                if isinstance(raw, Decimal128):
                    return float(raw.to_decimal()), currency
                return float(raw), currency
            except (TypeError, ValueError):
                continue
    return 0.0, currency


def extract_order_created_at(order_doc: dict[str, Any]) -> datetime | None:
    """Parse placedAt / createdAt into a timezone-aware UTC datetime if present."""
    for key in ("placedAt", "createdAt", "created_at", "paidAt", "orderDate"):
        raw = order_doc.get(key)
        if isinstance(raw, datetime):
            return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return None


def check_mongo_health() -> dict[str, Any]:
    """Ping MongoDB and return collection document counts."""
    try:
        db = get_db()
        db.command("ping")
        return {
            "connected": True,
            "database": MONGODB_DB_NAME,
            "collections": {
                MONGODB_ORDERS_COLLECTION: db[MONGODB_ORDERS_COLLECTION].count_documents({}),
                MONGODB_PRODUCTS_COLLECTION: db[MONGODB_PRODUCTS_COLLECTION].count_documents({}),
                MONGODB_REFUNDS_COLLECTION: db[MONGODB_REFUNDS_COLLECTION].count_documents({}),
            },
            "error": None,
        }
    except (ValueError, PyMongoError) as exc:
        return {
            "connected": False,
            "database": MONGODB_DB_NAME,
            "collections": {},
            "error": str(exc),
        }


def lookup_order(
    order_id: str = "",
    customer_email: str = "",
    limit: int = 5,
) -> dict[str, Any]:
    """
    Look up orders in MongoDB by order ID/number and/or customer email.
    """
    if not order_id.strip() and not customer_email.strip():
        return {"orders": [], "count": 0, "error": "Provide order_id or customer_email."}

    try:
        db = get_db()
        orders_col = db[MONGODB_ORDERS_COLLECTION]

        filters: list[dict[str, Any]] = []
        if order_id.strip():
            filters.append(build_order_filter(order_id))
        if customer_email.strip():
            email_pattern = f"^{re.escape(customer_email.strip())}$"
            filters.append(
                {
                    "$or": [
                        {"customerEmail": {"$regex": email_pattern, "$options": "i"}},
                        {"email": {"$regex": email_pattern, "$options": "i"}},
                        {"userEmail": {"$regex": email_pattern, "$options": "i"}},
                        {"customer.email": {"$regex": email_pattern, "$options": "i"}},
                        {"shippingAddress.email": {"$regex": email_pattern, "$options": "i"}},
                    ]
                }
            )

        query: dict[str, Any] = filters[0] if len(filters) == 1 else {"$and": filters}
        safe_limit = max(1, min(limit, 25))
        docs = list(
            orders_col.find(query)
            .sort([("placedAt", -1), ("createdAt", -1)])
            .limit(safe_limit)
        )

        return {
            "orders": [serialize_value(doc) for doc in docs],
            "count": len(docs),
            "error": None,
        }
    except (ValueError, PyMongoError) as exc:
        return {"orders": [], "count": 0, "error": str(exc)}


def check_product_stock(
    query: str = "",
    low_stock_threshold: int = 10,
    limit: int = 20,
) -> dict[str, Any]:
    """
    Search products by name/title/SKU, or list products at or below low_stock_threshold.
    """
    try:
        db = get_db()
        products_col = db[MONGODB_PRODUCTS_COLLECTION]
        safe_limit = max(1, min(limit, 50))

        mongo_filter: dict[str, Any] = {}
        if query.strip():
            q = re.escape(query.strip())
            mongo_filter = {
                "$or": [
                    {"name": {"$regex": q, "$options": "i"}},
                    {"title": {"$regex": q, "$options": "i"}},
                    {"brand": {"$regex": q, "$options": "i"}},
                    {"sku": {"$regex": q, "$options": "i"}},
                    {"specifications.sku": {"$regex": q, "$options": "i"}},
                    {"specifications.modelNumber": {"$regex": q, "$options": "i"}},
                    {"slug": {"$regex": q, "$options": "i"}},
                ]
            }
        else:
            mongo_filter = {
                "$or": [
                    {"stock": {"$lte": low_stock_threshold}},
                    {"quantity": {"$lte": low_stock_threshold}},
                    {"inventory": {"$lte": low_stock_threshold}},
                ]
            }

        docs = list(products_col.find(mongo_filter).limit(safe_limit))
        return {
            "products": [serialize_value(doc) for doc in docs],
            "count": len(docs),
            "error": None,
        }
    except (ValueError, PyMongoError) as exc:
        return {"products": [], "count": 0, "error": str(exc)}


def get_ecommerce_summary(hours_back: int = 24) -> dict[str, Any]:
    """
    Aggregate recent orders, revenue, status breakdown, and pending refund requests.
    """
    try:
        db = get_db()
        orders_col = db[MONGODB_ORDERS_COLLECTION]
        refunds_col = db[MONGODB_REFUNDS_COLLECTION]
        products_col = db[MONGODB_PRODUCTS_COLLECTION]

        since = datetime.now(timezone.utc) - timedelta(hours=max(1, hours_back))
        recent_orders = list(
            orders_col.find(
                {
                    "$or": [
                        {"placedAt": {"$gte": since}},
                        {"createdAt": {"$gte": since}},
                        {"created_at": {"$gte": since}},
                        {"createdAt": {"$gte": since.isoformat()}},
                    ]
                }
            )
        )

        total_revenue = 0.0
        currency = "USD"
        status_counts: dict[str, int] = {}

        for order in recent_orders:
            amount, order_currency = extract_order_amount(order)
            if order_currency:
                currency = order_currency
            status = str(order.get("status") or order.get("orderStatus") or "unknown").lower()
            status_counts[status] = status_counts.get(status, 0) + 1
            if status != "refunded":
                total_revenue += amount

        pending_refunds = refunds_col.count_documents({"status": "pending_approval"})
        low_stock_count = products_col.count_documents(
            {
                "$or": [
                    {"stock": {"$lte": 10}},
                    {"quantity": {"$lte": 10}},
                    {"inventory": {"$lte": 10}},
                ]
            }
        )

        return {
            "hours_back": hours_back,
            "recent_orders_count": len(recent_orders),
            "recent_revenue": round(total_revenue, 2),
            "currency": currency,
            "order_statuses": status_counts,
            "pending_refund_requests": pending_refunds,
            "low_stock_products": low_stock_count,
            "error": None,
        }
    except (ValueError, PyMongoError) as exc:
        return {
            "hours_back": hours_back,
            "recent_orders_count": 0,
            "recent_revenue": 0.0,
            "currency": "USD",
            "order_statuses": {},
            "pending_refund_requests": 0,
            "low_stock_products": 0,
            "error": str(exc),
        }
