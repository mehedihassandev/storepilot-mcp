"""
refund_tools.py — Human-in-the-loop refund workflow for eCommerce-nextjs.

Rules enforced here:
  1. Chatbot / AI agent NEVER refunds an order directly.
  2. request_refund() records a `pending_approval` document in MongoDB and posts
     an interactive Slack message with Approve / Reject buttons.
  3. Only resolve_refund_request() (called by the Slack interactivity webhook or
     explicit human confirmation) transitions the order to `refunded` in MongoDB.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from pymongo import DESCENDING, ReturnDocument
from pymongo.errors import PyMongoError

from src.config import (
    MONGODB_ORDERS_COLLECTION,
    MONGODB_REFUNDS_COLLECTION,
    REFUND_WINDOW_DAYS,
)
from src.tools.mongo_tools import (
    build_order_filter,
    extract_order_amount,
    extract_order_created_at,
    extract_order_email,
    get_db,
    serialize_value,
)
from src.tools.slack_tools import (
    post_refund_approval_request,
    update_refund_slack_message,
)


def _is_order_already_refunded(order_doc: dict[str, Any]) -> bool:
    for field in ("status", "orderStatus", "paymentStatus", "refundStatus"):
        val = str(order_doc.get(field) or "").strip().lower()
        if val == "refunded":
            return True
    return False


def request_refund(
    order_id: str,
    reason: str,
    customer_email: str = "",
    requested_by: str = "chatbot",
    amount: float | None = None,
    channel_id: str = "",
) -> dict[str, Any]:
    """
    Create a pending refund request in MongoDB and send a Slack approval card.
    Does NOT execute the refund immediately.
    """
    clean_order_id = order_id.strip()
    clean_reason = reason.strip()
    clean_email = customer_email.strip()

    if not clean_order_id:
        return {"success": False, "refund_executed": False, "error": "order_id is required."}
    if not clean_reason:
        return {"success": False, "refund_executed": False, "error": "reason is required."}

    try:
        db = get_db()
        orders_col = db[MONGODB_ORDERS_COLLECTION]
        refunds_col = db[MONGODB_REFUNDS_COLLECTION]

        order_doc = orders_col.find_one(build_order_filter(clean_order_id))
        if not order_doc:
            return {
                "success": False,
                "refund_executed": False,
                "error": f"Order '{clean_order_id}' not found in MongoDB.",
            }

        order_email = extract_order_email(order_doc)
        if clean_email and order_email and clean_email.lower() != order_email.lower():
            return {
                "success": False,
                "refund_executed": False,
                "error": "Customer email does not match the order record.",
            }

        if _is_order_already_refunded(order_doc):
            return {
                "success": False,
                "refund_executed": False,
                "error": f"Order '{clean_order_id}' has already been refunded.",
            }

        display_order_id = str(
            order_doc.get("orderNumber") or order_doc.get("orderId") or order_doc["_id"]
        )
        order_mongo_id = order_doc["_id"]

        # Idempotency: avoid creating duplicate pending requests for the same order
        existing = refunds_col.find_one(
            {
                "status": "pending_approval",
                "$or": [
                    {"order_mongo_id": order_mongo_id},
                    {"order_id": display_order_id},
                    {"order_id": clean_order_id},
                ],
            }
        )
        if existing:
            return {
                "success": True,
                "already_pending": True,
                "refund_executed": False,
                "status": "pending_approval",
                "refund_request": serialize_value(existing),
                "message": (
                    f"Refund request {existing['refund_request_id']} is already pending "
                    "human approval in Slack."
                ),
            }

        order_amount, currency = extract_order_amount(order_doc)
        refund_amount = order_amount if amount is None else float(amount)
        if refund_amount < 0:
            return {
                "success": False,
                "refund_executed": False,
                "error": "Refund amount cannot be negative.",
            }
        if order_amount > 0 and refund_amount > order_amount:
            return {
                "success": False,
                "refund_executed": False,
                "error": (
                    f"Requested refund ({refund_amount:.2f} {currency}) exceeds "
                    f"order total ({order_amount:.2f} {currency})."
                ),
            }

        now = datetime.now(timezone.utc)
        created_at = extract_order_created_at(order_doc)
        order_age_days: int | None = None
        within_window = True
        if created_at is not None:
            order_age_days = max(0, (now - created_at).days)
            within_window = order_age_days <= REFUND_WINDOW_DAYS

        refund_request_id = f"REF-{uuid.uuid4().hex[:8].upper()}"
        effective_email = clean_email or order_email

        request_doc: dict[str, Any] = {
            "refund_request_id": refund_request_id,
            "order_id": display_order_id,
            "order_mongo_id": order_mongo_id,
            "amount": round(refund_amount, 2),
            "currency": currency,
            "customer_email": effective_email,
            "reason": clean_reason,
            "requested_by": requested_by.strip() or "chatbot",
            "status": "pending_approval",
            "within_refund_window": within_window,
            "order_age_days": order_age_days,
            "slack_channel": "",
            "slack_ts": "",
            "slack_error": None,
            "reviewed_by": None,
            "reviewed_at": None,
            "reviewer_note": "",
            "created_at": now,
            "updated_at": now,
        }

        insert_res = refunds_col.insert_one(request_doc)
        request_doc["_id"] = insert_res.inserted_id

        # Mark refund status as pending_approval ONLY (do NOT mark order as refunded)
        orders_col.update_one(
            {"_id": order_mongo_id},
            {
                "$set": {
                    "refundStatus": "pending_approval",
                    "activeRefundRequestId": refund_request_id,
                    "updatedAt": now,
                }
            },
        )

        slack_res = post_refund_approval_request(
            refund_request_id=refund_request_id,
            order_id=display_order_id,
            amount=refund_amount,
            currency=currency,
            customer_email=effective_email,
            reason=clean_reason,
            requested_by=request_doc["requested_by"],
            within_refund_window=within_window,
            order_age_days=order_age_days,
            channel_id=channel_id,
        )

        refunds_col.update_one(
            {"_id": insert_res.inserted_id},
            {
                "$set": {
                    "slack_channel": slack_res.get("channel", ""),
                    "slack_ts": slack_res.get("ts", ""),
                    "slack_error": slack_res.get("error"),
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )

        request_doc["slack_channel"] = slack_res.get("channel", "")
        request_doc["slack_ts"] = slack_res.get("ts", "")
        request_doc["slack_error"] = slack_res.get("error")

        return {
            "success": True,
            "already_pending": False,
            "refund_executed": False,
            "status": "pending_approval",
            "slack_notified": bool(slack_res.get("ok")),
            "slack_error": slack_res.get("error"),
            "refund_request": serialize_value(request_doc),
            "message": (
                f"Refund request {refund_request_id} created and sent to Slack for human confirmation. "
                "The order has NOT been refunded yet."
                if slack_res.get("ok")
                else f"Refund request {refund_request_id} saved as pending_approval, but Slack notification failed: {slack_res.get('error')}"
            ),
        }
    except (ValueError, PyMongoError) as exc:
        return {"success": False, "refund_executed": False, "error": str(exc)}


def resolve_refund_request(
    refund_request_id: str,
    decision: str,
    reviewer: str,
    note: str = "",
) -> dict[str, Any]:
    """
    Finalize a pending refund request after human confirmation in Slack.
    Uses atomic find_one_and_update on status='pending_approval' to prevent double refunds.
    """
    clean_id = refund_request_id.strip()
    norm_decision = decision.strip().lower()
    if norm_decision in ("approve", "approved"):
        norm_decision = "approved"
    elif norm_decision in ("reject", "rejected", "deny", "denied"):
        norm_decision = "rejected"
    else:
        return {"success": False, "error": f"Invalid decision '{decision}'. Use 'approved' or 'rejected'."}

    clean_reviewer = reviewer.strip() or "slack-reviewer"
    now = datetime.now(timezone.utc)

    try:
        db = get_db()
        refunds_col = db[MONGODB_REFUNDS_COLLECTION]
        orders_col = db[MONGODB_ORDERS_COLLECTION]

        updated_req = refunds_col.find_one_and_update(
            {"refund_request_id": clean_id, "status": "pending_approval"},
            {
                "$set": {
                    "status": norm_decision,
                    "reviewed_by": clean_reviewer,
                    "reviewed_at": now,
                    "reviewer_note": note.strip(),
                    "updated_at": now,
                }
            },
            return_document=ReturnDocument.AFTER,
        )

        if not updated_req:
            existing = refunds_col.find_one({"refund_request_id": clean_id})
            if not existing:
                return {"success": False, "error": f"Refund request '{clean_id}' not found."}
            return {
                "success": False,
                "already_resolved": True,
                "status": existing.get("status"),
                "refund_request": serialize_value(existing),
                "error": (
                    f"Refund request '{clean_id}' was already {existing.get('status')} "
                    f"by {existing.get('reviewed_by') or 'unknown'}."
                ),
            }

        order_filter = (
            {"_id": updated_req["order_mongo_id"]}
            if updated_req.get("order_mongo_id") is not None
            else build_order_filter(updated_req["order_id"])
        )

        if norm_decision == "approved":
            orders_col.update_one(
                order_filter,
                {
                    "$set": {
                        "status": "refunded",
                        "refundStatus": "refunded",
                        "refundedAt": now,
                        "refundApprovedBy": clean_reviewer,
                        "refundAmount": updated_req.get("amount", 0.0),
                        "refundReason": updated_req.get("reason", ""),
                        "activeRefundRequestId": None,
                        "updatedAt": now,
                    }
                },
            )
        else:
            orders_col.update_one(
                order_filter,
                {
                    "$set": {
                        "refundStatus": "rejected",
                        "refundRejectedBy": clean_reviewer,
                        "refundRejectionNote": note.strip(),
                        "activeRefundRequestId": None,
                        "updatedAt": now,
                    }
                },
            )

        slack_update = update_refund_slack_message(
            channel_id=updated_req.get("slack_channel", ""),
            ts=updated_req.get("slack_ts", ""),
            decision=norm_decision,
            reviewer=clean_reviewer,
            refund_request_id=updated_req["refund_request_id"],
            order_id=updated_req["order_id"],
            amount=float(updated_req.get("amount", 0.0)),
            currency=str(updated_req.get("currency", "USD")),
            customer_email=str(updated_req.get("customer_email", "")),
            reason=str(updated_req.get("reason", "")),
            note=note.strip(),
        )

        return {
            "success": True,
            "decision": norm_decision,
            "refund_executed": norm_decision == "approved",
            "slack_updated": bool(slack_update.get("ok")),
            "slack_error": slack_update.get("error"),
            "refund_request": serialize_value(updated_req),
            "message": (
                f"Refund {clean_id} approved by {clean_reviewer}; order {updated_req['order_id']} marked refunded in MongoDB."
                if norm_decision == "approved"
                else f"Refund {clean_id} rejected by {clean_reviewer}; order {updated_req['order_id']} was not refunded."
            ),
        }
    except (ValueError, PyMongoError) as exc:
        return {"success": False, "error": str(exc)}


def get_refund_status(refund_request_id: str = "", order_id: str = "") -> dict[str, Any]:
    """Check the status of a refund request by refund_request_id or order_id."""
    if not refund_request_id.strip() and not order_id.strip():
        return {"refund_requests": [], "count": 0, "error": "Provide refund_request_id or order_id."}

    try:
        refunds_col = get_db()[MONGODB_REFUNDS_COLLECTION]
        if refund_request_id.strip():
            doc = refunds_col.find_one({"refund_request_id": refund_request_id.strip()})
            if not doc:
                return {"refund_requests": [], "count": 0, "error": f"Refund request '{refund_request_id}' not found."}
            return {"refund_requests": [serialize_value(doc)], "count": 1, "error": None}

        docs = list(
            refunds_col.find({"order_id": order_id.strip()})
            .sort("created_at", DESCENDING)
            .limit(10)
        )
        return {"refund_requests": [serialize_value(d) for d in docs], "count": len(docs), "error": None}
    except (ValueError, PyMongoError) as exc:
        return {"refund_requests": [], "count": 0, "error": str(exc)}


def list_refund_requests(status: str = "pending_approval", limit: int = 20) -> dict[str, Any]:
    """List refund requests filtered by status ('pending_approval', 'approved', 'rejected', or 'all')."""
    try:
        refunds_col = get_db()[MONGODB_REFUNDS_COLLECTION]
        clean_status = status.strip().lower()
        query: dict[str, Any] = {} if clean_status in ("", "all") else {"status": clean_status}
        safe_limit = max(1, min(limit, 100))
        docs = list(refunds_col.find(query).sort("created_at", DESCENDING).limit(safe_limit))
        return {
            "status_filter": clean_status or "all",
            "refund_requests": [serialize_value(d) for d in docs],
            "count": len(docs),
            "error": None,
        }
    except (ValueError, PyMongoError) as exc:
        return {"status_filter": status, "refund_requests": [], "count": 0, "error": str(exc)}
