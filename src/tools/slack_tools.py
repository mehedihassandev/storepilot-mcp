"""
slack_tools.py — Read Slack messages via the Slack Web API.

All functions return plain Python dicts/lists so they can be
used both by the FastMCP tools and by the report builder.
"""

from datetime import datetime, timezone, timedelta
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from src.config import (
    SLACK_BOT_TOKEN,
    SLACK_CHANNEL_IDS,
    SLACK_LOOKBACK_HOURS,
    SLACK_REFUND_CHANNEL_ID,
    SLACK_SALES_REPORT_CHANNEL_ID,
)


# ── Client (created once, reused) ────────────────────────────────────────────
_client = WebClient(token=SLACK_BOT_TOKEN)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _resolve_username(user_id: str) -> str:
    """Convert a Slack user ID like U12345 to a display name."""
    try:
        info = _client.users_info(user=user_id)
        profile = info["user"]["profile"]
        return profile.get("display_name") or profile.get("real_name") or user_id
    except SlackApiError:
        return user_id


def _get_channel_name(channel_id: str) -> str:
    """Return the channel name for a given channel ID."""
    try:
        info = _client.conversations_info(channel=channel_id)
        return "#" + info["channel"]["name"]
    except SlackApiError:
        return channel_id


# ── Public Functions ──────────────────────────────────────────────────────────

def get_channel_messages(channel_id: str, hours_back: int = SLACK_LOOKBACK_HOURS) -> dict:
    """
    Fetch messages from a single Slack channel for the last N hours.

    Returns:
        {
            "channel_id": str,
            "channel_name": str,
            "hours_back": int,
            "messages": [
                {"user": str, "text": str, "timestamp": str, "ts": str},
                ...
            ],
            "error": str | None
        }
    """
    oldest_ts = (
        datetime.now(timezone.utc) - timedelta(hours=hours_back)
    ).timestamp()

    channel_name = _get_channel_name(channel_id)

    try:
        result = _client.conversations_history(
            channel=channel_id,
            oldest=str(oldest_ts),
            limit=200,          # max per page; enough for a 12-hour window
        )

        messages = []
        for msg in result.get("messages", []):
            # Skip bot messages, channel join/leave events, etc.
            if msg.get("subtype") or msg.get("bot_id"):
                continue

            user_id = msg.get("user", "unknown")
            ts_float = float(msg.get("ts", 0))
            ts_str = datetime.fromtimestamp(ts_float, tz=timezone.utc).strftime(
                "%Y-%m-%d %H:%M UTC"
            )

            messages.append({
                "user":      _resolve_username(user_id),
                "text":      msg.get("text", ""),
                "timestamp": ts_str,
                "ts":        msg.get("ts", ""),
            })

        # Oldest messages first
        messages.reverse()

        return {
            "channel_id":   channel_id,
            "channel_name": channel_name,
            "hours_back":   hours_back,
            "messages":     messages,
            "error":        None,
        }

    except SlackApiError as e:
        return {
            "channel_id":   channel_id,
            "channel_name": channel_name,
            "hours_back":   hours_back,
            "messages":     [],
            "error":        str(e.response["error"]),
        }


def get_all_channels_messages(hours_back: int = SLACK_LOOKBACK_HOURS) -> list[dict]:
    """
    Fetch messages from ALL configured channels.

    Returns a list of channel result dicts (same shape as get_channel_messages).
    """
    results = []
    for channel_id in SLACK_CHANNEL_IDS:
        results.append(get_channel_messages(channel_id, hours_back))
    return results


def list_configured_channels() -> list[dict]:
    """
    Return names and IDs for all configured channels.
    Useful for agents to reference correct channel names.
    """
    channels = []
    for channel_id in SLACK_CHANNEL_IDS:
        channels.append({
            "id":   channel_id,
            "name": _get_channel_name(channel_id),
        })
    return channels


def post_refund_approval_request(
    refund_request_id: str,
    order_id: str,
    amount: float,
    currency: str,
    customer_email: str,
    reason: str,
    requested_by: str = "chatbot",
    within_refund_window: bool = True,
    order_age_days: int | None = None,
    channel_id: str = "",
) -> dict:
    """
    Post an interactive Slack Block Kit message asking a human to Approve or Reject
    a pending refund request. Does NOT execute any refund by itself.
    """
    target_channel = (channel_id or SLACK_REFUND_CHANNEL_ID).strip()
    if not target_channel:
        return {
            "ok": False,
            "channel": "",
            "ts": "",
            "error": "No Slack refund channel configured (set SLACK_REFUND_CHANNEL_ID or SLACK_CHANNEL_IDS).",
        }

    window_note = "Within policy window"
    if order_age_days is not None:
        window_note = (
            f"{order_age_days}d old (within window)"
            if within_refund_window
            else f"⚠️ {order_age_days}d old (OUTSIDE policy window)"
        )

    blocks = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "🔄 Refund Approval Required",
                "emoji": True,
            },
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Request ID:*\n`{refund_request_id}`"},
                {"type": "mrkdwn", "text": f"*Order ID:*\n`{order_id}`"},
                {"type": "mrkdwn", "text": f"*Amount:*\n{amount:.2f} {currency}"},
                {"type": "mrkdwn", "text": f"*Customer:*\n{customer_email or 'N/A'}"},
                {"type": "mrkdwn", "text": f"*Requested By:*\n{requested_by}"},
                {"type": "mrkdwn", "text": f"*Order Age:*\n{window_note}"},
            ],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*Reason:*\n> {reason}",
            },
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": "⚠️ *Status: Pending Human Confirmation.* Order has NOT been refunded yet.",
                }
            ],
        },
        {
            "type": "actions",
            "block_id": "refund_approval_actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "✅ Approve Refund", "emoji": True},
                    "style": "primary",
                    "action_id": "approve_refund",
                    "value": refund_request_id,
                    "confirm": {
                        "title": {"type": "plain_text", "text": "Confirm Refund Approval"},
                        "text": {
                            "type": "mrkdwn",
                            "text": f"Approve refund of *{amount:.2f} {currency}* for order `{order_id}`?",
                        },
                        "confirm": {"type": "plain_text", "text": "Yes, Approve"},
                        "deny": {"type": "plain_text", "text": "Cancel"},
                    },
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "❌ Reject Refund", "emoji": True},
                    "style": "danger",
                    "action_id": "reject_refund",
                    "value": refund_request_id,
                },
            ],
        },
    ]

    fallback = (
        f"Refund approval required for order {order_id} "
        f"({amount:.2f} {currency}) — Request {refund_request_id}"
    )

    try:
        resp = _client.chat_postMessage(
            channel=target_channel,
            text=fallback,
            blocks=blocks,
        )
        return {
            "ok": True,
            "channel": resp.get("channel", target_channel),
            "ts": resp.get("ts", ""),
            "error": None,
        }
    except SlackApiError as e:
        return {
            "ok": False,
            "channel": target_channel,
            "ts": "",
            "error": str(e.response["error"]),
        }


def update_refund_slack_message(
    channel_id: str,
    ts: str,
    decision: str,
    reviewer: str,
    refund_request_id: str,
    order_id: str,
    amount: float,
    currency: str,
    customer_email: str,
    reason: str,
    note: str = "",
) -> dict:
    """
    Replace the Approve/Reject buttons on the Slack message with the final
    audit result once a human confirms or rejects the refund.
    """
    if not channel_id or not ts:
        return {"ok": False, "error": "Missing Slack channel_id or ts."}

    approved = decision == "approved"
    badge = "✅ Refund APPROVED" if approved else "❌ Refund REJECTED"
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    status_line = (
        f"Order `{order_id}` has been marked *refunded* in MongoDB."
        if approved
        else f"Refund request was *rejected*. Order `{order_id}` was NOT refunded."
    )

    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": badge, "emoji": True},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Request ID:*\n`{refund_request_id}`"},
                {"type": "mrkdwn", "text": f"*Order ID:*\n`{order_id}`"},
                {"type": "mrkdwn", "text": f"*Amount:*\n{amount:.2f} {currency}"},
                {"type": "mrkdwn", "text": f"*Customer:*\n{customer_email or 'N/A'}"},
                {"type": "mrkdwn", "text": f"*Reviewed By:*\n{reviewer}"},
                {"type": "mrkdwn", "text": f"*Reviewed At:*\n{now_str}"},
            ],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*Reason:*\n> {reason}" + (f"\n\n*Reviewer Note:*\n> {note}" if note else ""),
            },
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": status_line}],
        },
    ]

    try:
        _client.chat_update(
            channel=channel_id,
            ts=ts,
            text=f"{badge} — Order {order_id} by {reviewer}",
            blocks=blocks,
        )
        return {"ok": True, "error": None}
    except SlackApiError as e:
        return {"ok": False, "error": str(e.response["error"])}


def _truncate_mrkdwn(text: str, limit: int = 2850) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 25].rstrip() + "\n_... (truncated)_"


def post_daily_sales_report(
    report: dict,
    channel_id: str = "",
    triggered_by: str = "scheduler",
) -> dict:
    """
    Post a formatted standard Daily Sales & Refund Report to Slack with a
    manual 'Generate Latest Report' button.
    """
    target_channel = (channel_id or SLACK_SALES_REPORT_CHANNEL_ID).strip()
    if not target_channel:
        return {
            "ok": False,
            "channel": "",
            "ts": "",
            "error": (
                "No Slack sales report channel configured "
                "(set SLACK_SALES_REPORT_CHANNEL_ID in .env)."
            ),
        }

    report_date = str(report.get("date") or "")
    tz_name = str(report.get("timezone") or "UTC")
    currency = str(report.get("currency") or "USD")
    orders = report.get("orders") or {}
    financials = report.get("financials") or {}
    refunds = report.get("refunds") or {}
    top_product = report.get("top_product")
    top_category = report.get("top_category")
    products_sold = report.get("products_sold") or []
    categories_sold = report.get("categories_sold") or []
    payment_methods = report.get("payment_methods") or {}
    status_breakdown = orders.get("status_breakdown") or {}

    gross_sales = float(financials.get("gross_sales", 0.0))
    refunded_amt = float(financials.get("total_refunded_amount", 0.0))
    net_revenue = float(financials.get("net_revenue", 0.0))
    aov = float(financials.get("average_order_value", 0.0))
    units_sold = int(financials.get("total_units_sold", 0))

    top_product_text = (
        f"*{top_product['name']}* ({top_product['units_sold']} units · "
        f"{top_product['revenue']:.2f} {currency})"
        if top_product
        else "No sales today"
    )
    top_category_text = (
        f"*{top_category['category']}* ({top_category['units_sold']} units · "
        f"{top_category['revenue']:.2f} {currency})"
        if top_category
        else "No sales today"
    )

    if categories_sold:
        cat_lines = [
            f"• *{c['category']}*: {c['units_sold']} units · {c['revenue']:.2f} {currency}"
            for c in categories_sold[:10]
        ]
        categories_text = _truncate_mrkdwn("\n".join(cat_lines))
    else:
        categories_text = "_No category sales recorded._"

    if products_sold:
        prod_lines = [
            f"{idx}. *{p['name']}* ({', '.join(p.get('categories') or ['Uncategorized'])}) — "
            f"{p['units_sold']} sold · {p['revenue']:.2f} {currency}"
            for idx, p in enumerate(products_sold[:15], start=1)
        ]
        if len(products_sold) > 15:
            prod_lines.append(f"_+ {len(products_sold) - 15} more products_")
        products_text = _truncate_mrkdwn("\n".join(prod_lines))
    else:
        products_text = "_No products sold on this date._"

    status_summary = (
        ", ".join(f"{k}: {v}" for k, v in sorted(status_breakdown.items()))
        if status_breakdown
        else "none"
    )
    payment_summary = (
        " · ".join(
            f"{pm}: {info['orders']} ({info['amount']:.2f} {currency})"
            for pm, info in payment_methods.items()
        )
        if payment_methods
        else "none"
    )

    blocks = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"📊 Daily Sales Report — {report_date}",
                "emoji": True,
            },
        },
        {
            "type": "section",
            "fields": [
                {
                    "type": "mrkdwn",
                    "text": (
                        f"*Orders:*\n{orders.get('active_orders', 0)} active "
                        f"({orders.get('cancelled_orders', 0)} cancelled)"
                    ),
                },
                {"type": "mrkdwn", "text": f"*Units Sold:*\n{units_sold}"},
                {"type": "mrkdwn", "text": f"*Gross Sales:*\n{gross_sales:.2f} {currency}"},
                {"type": "mrkdwn", "text": f"*Total Refunded:*\n-{refunded_amt:.2f} {currency}"},
                {"type": "mrkdwn", "text": f"*Net Revenue:*\n*{net_revenue:.2f} {currency}*"},
                {"type": "mrkdwn", "text": f"*Avg Order Value:*\n{aov:.2f} {currency}"},
            ],
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*🏆 Most Sold Product:*\n{top_product_text}"},
                {"type": "mrkdwn", "text": f"*🏷️ Top Category:*\n{top_category_text}"},
            ],
        },
        {"type": "divider"},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*📂 Sales by Category*\n{categories_text}",
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*📦 Products Sold Breakdown ({len(products_sold)} SKUs)*\n{products_text}",
            },
        },
        {"type": "divider"},
        {
            "type": "section",
            "fields": [
                {
                    "type": "mrkdwn",
                    "text": f"*🔄 Refund Requests Today:*\n{refunds.get('requests_created_today', 0)} created",
                },
                {
                    "type": "mrkdwn",
                    "text": (
                        f"*✅ Approved Today:*\n{refunds.get('approved_today', 0)} "
                        f"({float(refunds.get('approved_amount_today', 0.0)):.2f} {currency})"
                    ),
                },
                {
                    "type": "mrkdwn",
                    "text": f"*❌ Rejected Today:*\n{refunds.get('rejected_today', 0)}",
                },
                {
                    "type": "mrkdwn",
                    "text": (
                        f"*⏳ Pending Queue:*\n{refunds.get('pending_created_today', 0)} today · "
                        f"{refunds.get('total_open_pending', 0)} total open"
                    ),
                },
            ],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*🧾 Financial Breakdown:* Items `{float(financials.get('items_subtotal', 0.0)):.2f}` · "
                    f"Shipping `{float(financials.get('shipping_collected', 0.0)):.2f}` · "
                    f"Tax `{float(financials.get('tax_collected', 0.0)):.2f}` · "
                    f"Discounts `-{float(financials.get('discounts_given', 0.0)):.2f}`\n"
                    f"*📋 Statuses:* {status_summary}\n"
                    f"*💳 Payments:* {payment_summary}"
                ),
            },
        },
        {
            "type": "actions",
            "block_id": "sales_report_actions",
            "elements": [
                {
                    "type": "button",
                    "text": {
                        "type": "plain_text",
                        "text": "🔄 Generate Latest Report",
                        "emoji": True,
                    },
                    "action_id": "generate_sales_report",
                    "value": report_date,
                }
            ],
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Timezone: `{tz_name}` · Triggered by: `{triggered_by}`",
                }
            ],
        },
    ]

    fallback = (
        f"Daily Sales Report ({report_date}): "
        f"{orders.get('active_orders', 0)} orders, "
        f"Net Revenue {net_revenue:.2f} {currency}, "
        f"Approved Refunds {refunds.get('approved_today', 0)}"
    )

    try:
        resp = _client.chat_postMessage(
            channel=target_channel,
            text=fallback,
            blocks=blocks,
        )
        return {
            "ok": True,
            "channel": resp.get("channel", target_channel),
            "ts": resp.get("ts", ""),
            "error": None,
        }
    except SlackApiError as e:
        return {
            "ok": False,
            "channel": target_channel,
            "ts": "",
            "error": str(e.response["error"]),
        }
