"""
webhook_server.py — HTTP webhook server for:
  1. POST /slack/interactivity   — Slack Approve / Reject button callbacks
  2. POST /api/refund-requests   — Bridge endpoint for eCommerce-nextjs chatbot
  3. GET  /api/refund-requests/{refund_request_id} — Status check for chatbot
  4. GET  /health                — Health check

Run standalone:
    uv run python -m src.webhook_server
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import threading
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import parse_qs

import uvicorn
from slack_sdk import WebClient
from slack_sdk.signature import SignatureVerifier
from slack_sdk.socket_mode import SocketModeClient
from slack_sdk.socket_mode.request import SocketModeRequest
from slack_sdk.socket_mode.response import SocketModeResponse
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from src.config import (
    SLACK_APP_TOKEN,
    SLACK_BOT_TOKEN,
    SLACK_SALES_REPORT_CHANNEL_ID,
    SLACK_SIGNING_SECRET,
    WEBHOOK_API_TOKEN,
    WEBHOOK_HOST,
    WEBHOOK_PORT,
)
from src.server import mcp
from src.tools.mongo_tools import check_mongo_health
from src.tools.refund_tools import (
    get_refund_status,
    request_refund,
    resolve_refund_request,
)
from src.tools.sales_report_tools import (
    generate_daily_sales_report,
    send_daily_sales_report_to_slack,
)

log = logging.getLogger("webhook_server")


def _verify_bearer_token(request: Request) -> bool:
    """Validate Bearer token if WEBHOOK_API_TOKEN is configured; otherwise allow loopback only."""
    if WEBHOOK_API_TOKEN:
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            return False
        token = auth[7:].strip()
        return hmac.compare_digest(token, WEBHOOK_API_TOKEN)

    client_host = request.client.host if request.client else ""
    return client_host in ("127.0.0.1", "::1", "localhost", "testclient")


async def root_endpoint(request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "status": "ok",
            "service": "storepilot-mcp",
            "mcp_endpoint": "/mcp",
            "health_endpoint": "/health",
        }
    )


async def health_endpoint(request: Request) -> JSONResponse:
    mongo = await run_in_threadpool(check_mongo_health)
    return JSONResponse(
        {
            "status": "ok",
            "server": "storepilot-mcp-webhook",
            "mcp_endpoint": "/mcp",
            "slack_signing_configured": bool(SLACK_SIGNING_SECRET),
            "slack_socket_mode_configured": bool(SLACK_APP_TOKEN),
            "slack_sales_report_channel": SLACK_SALES_REPORT_CHANNEL_ID,
            "api_token_configured": bool(WEBHOOK_API_TOKEN),
            "mongodb": mongo,
        }
    )


def _trigger_sales_report_in_background(
    report_date: str = "",
    channel_id: str = "",
    triggered_by: str = "slack",
) -> None:
    def _worker():
        res = send_daily_sales_report_to_slack(
            report_date=report_date,
            channel_id=channel_id,
            triggered_by=triggered_by,
        )
        if res.get("success"):
            log.info(
                "📊 Manual sales report posted (date=%s, channel=%s, by=%s)",
                res.get("report", {}).get("date"),
                res.get("slack", {}).get("channel"),
                triggered_by,
            )
        else:
            log.error("📊 Manual sales report failed: %s", res.get("error"))

    if os.getenv("VERCEL"):
        # Serverless runtimes freeze background threads after the HTTP response returns.
        _worker()
    else:
        threading.Thread(target=_worker, daemon=True, name="manual-sales-report").start()


def _verify_slack_http_request(raw_body: str, request: Request) -> JSONResponse | None:
    if not SLACK_SIGNING_SECRET:
        log.error("Received Slack callback but SLACK_SIGNING_SECRET is unset.")
        return JSONResponse(
            {"error": "SLACK_SIGNING_SECRET is not configured on the server."},
            status_code=500,
        )
    verifier = SignatureVerifier(SLACK_SIGNING_SECRET)
    headers = {k.lower(): v for k, v in request.headers.items()}
    if not verifier.is_valid_request(raw_body, headers):
        log.warning("Rejected Slack callback due to invalid signature.")
        return JSONResponse({"error": "Invalid Slack signature."}, status_code=401)
    return None


def _process_slack_interaction_payload(payload: dict) -> dict:
    """Process a parsed Slack interactive payload and return a response dict."""
    if payload.get("type") != "block_actions":
        return {"ok": True, "ignored": payload.get("type")}

    actions = payload.get("actions") or []
    if not actions:
        return {"ok": True, "ignored": "no_actions"}

    action = actions[0]
    action_id = str(action.get("action_id") or "")
    action_value = str(action.get("value") or "").strip()

    user_info = payload.get("user") or {}
    reviewer = (
        user_info.get("username")
        or user_info.get("name")
        or user_info.get("id")
        or "slack-user"
    )

    if action_id == "generate_sales_report":
        channel_id = str((payload.get("channel") or {}).get("id") or "").strip()
        target_channel = SLACK_SALES_REPORT_CHANNEL_ID or channel_id
        result = send_daily_sales_report_to_slack(
            report_date=action_value,
            channel_id=target_channel,
            triggered_by=f"@{reviewer} (Slack button)",
        )
        if result.get("success"):
            return {"ok": True, "result": result}
        return {
            "ok": False,
            "response_type": "ephemeral",
            "replace_original": False,
            "text": f"⚠️ {result.get('error', 'Failed to generate sales report.')}",
        }

    refund_request_id = action_value
    if action_id == "approve_refund":
        decision = "approved"
    elif action_id == "reject_refund":
        decision = "rejected"
    else:
        return {"ok": True, "ignored_action": action_id}

    log.info(
        "Processing Slack refund action=%s request=%s reviewer=@%s",
        decision,
        refund_request_id,
        reviewer,
    )
    result = resolve_refund_request(
        refund_request_id=refund_request_id,
        decision=decision,
        reviewer=f"@{reviewer}",
    )

    if result.get("success"):
        log.info("Refund %s resolved as %s", refund_request_id, decision)
        return {"ok": True, "result": result}

    log.warning(
        "Refund %s resolution failed: %s",
        refund_request_id,
        result.get("error"),
    )
    return {
        "ok": False,
        "response_type": "ephemeral",
        "replace_original": False,
        "text": f"⚠️ {result.get('error', 'Unable to process refund decision.')}",
    }


async def slack_interactivity_endpoint(request: Request) -> JSONResponse:
    """
    Receive Slack Block Kit button clicks (Approve / Reject refund or Generate Sales Report),
    verify X-Slack-Signature, and execute the action.
    """
    raw_body = (await request.body()).decode("utf-8", errors="replace")
    auth_err = _verify_slack_http_request(raw_body, request)
    if auth_err is not None:
        return auth_err

    form = parse_qs(raw_body)
    payload_raw = (form.get("payload") or [""])[0]
    if not payload_raw:
        return JSONResponse({"error": "Missing Slack payload."}, status_code=400)

    try:
        payload = json.loads(payload_raw)
    except json.JSONDecodeError:
        return JSONResponse({"error": "Malformed JSON payload."}, status_code=400)

    response_payload = await run_in_threadpool(_process_slack_interaction_payload, payload)
    return JSONResponse(response_payload)


def _process_slack_slash_command(form_data: dict[str, list[str]] | dict[str, Any]) -> dict:
    def _field(name: str) -> str:
        val = form_data.get(name)
        if isinstance(val, list):
            return str(val[0] or "").strip() if val else ""
        return str(val or "").strip()

    report_date = _field("text")
    channel_id = SLACK_SALES_REPORT_CHANNEL_ID or _field("channel_id")
    user_name = _field("user_name") or _field("user_id") or "slack-user"
    command_name = _field("command") or "/sales-report"

    if not channel_id:
        return {
            "response_type": "ephemeral",
            "text": "⚠️ No Slack channel configured. Set `SLACK_SALES_REPORT_CHANNEL_ID` in `.env`.",
        }

    _trigger_sales_report_in_background(
        report_date=report_date,
        channel_id=channel_id,
        triggered_by=f"@{user_name} ({command_name})",
    )
    label = report_date or "today"
    return {
        "response_type": "ephemeral",
        "text": f"⏳ Generating daily sales report for `{label}` and posting to <#{channel_id}>…",
    }


async def slack_commands_endpoint(request: Request) -> JSONResponse:
    """Handle Slack slash commands (e.g., `/sales-report` or `/sales-report yesterday`)."""
    raw_body = (await request.body()).decode("utf-8", errors="replace")
    auth_err = _verify_slack_http_request(raw_body, request)
    if auth_err is not None:
        return auth_err

    form = parse_qs(raw_body)
    payload = await run_in_threadpool(_process_slack_slash_command, form)
    return JSONResponse(payload)


def _process_slack_event_payload(payload: dict) -> dict:
    if payload.get("type") == "url_verification":
        return {"challenge": payload.get("challenge", "")}

    if payload.get("type") != "event_callback":
        return {"ok": True}

    event = payload.get("event") or {}
    if event.get("type") == "app_mention":
        text = str(event.get("text") or "").lower()
        if "sales" in text or "report" in text:
            report_date = "yesterday" if "yesterday" in text else ""
            channel_id = SLACK_SALES_REPORT_CHANNEL_ID or str(event.get("channel") or "")
            user_id = str(event.get("user") or "slack-user")
            _trigger_sales_report_in_background(
                report_date=report_date,
                channel_id=channel_id,
                triggered_by=f"<@{user_id}> (@mention)",
            )
    return {"ok": True}


async def slack_events_endpoint(request: Request) -> JSONResponse:
    """Handle Slack Events API (URL verification + `@bot sales report` mentions)."""
    raw_body = (await request.body()).decode("utf-8", errors="replace")
    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError:
        return JSONResponse({"error": "Malformed JSON payload."}, status_code=400)

    auth_err = _verify_slack_http_request(raw_body, request)
    if auth_err is not None:
        return auth_err

    result = await run_in_threadpool(_process_slack_event_payload, payload)
    return JSONResponse(result)


async def create_refund_request_endpoint(request: Request) -> JSONResponse:
    """
    HTTP bridge for eCommerce-nextjs chatbot to submit a refund request.
    Creates a pending_approval record in MongoDB and posts to Slack (never refunds directly).
    """
    if not _verify_bearer_token(request):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body."}, status_code=400)

    if not isinstance(body, dict):
        return JSONResponse({"error": "JSON object expected."}, status_code=400)

    order_id = str(body.get("order_id") or body.get("orderId") or "")
    reason = str(body.get("reason") or "")
    customer_email = str(body.get("customer_email") or body.get("customerEmail") or "")
    requested_by = str(body.get("requested_by") or body.get("requestedBy") or "ecommerce-chatbot")
    amount = body.get("amount")
    if amount is not None:
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            return JSONResponse({"error": "amount must be a number."}, status_code=400)

    result = await run_in_threadpool(
        request_refund,
        order_id=order_id,
        reason=reason,
        customer_email=customer_email,
        requested_by=requested_by,
        amount=amount,
    )
    status_code = 200 if result.get("success") else 400
    return JSONResponse(result, status_code=status_code)


async def get_refund_request_endpoint(request: Request) -> JSONResponse:
    if not _verify_bearer_token(request):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    refund_request_id = request.path_params.get("refund_request_id", "")
    order_id = request.query_params.get("order_id", "") or request.query_params.get("orderId", "")
    if not refund_request_id:
        refund_request_id = request.query_params.get("refund_request_id", "") or request.query_params.get("refundRequestId", "")

    result = await run_in_threadpool(
        get_refund_status,
        refund_request_id=refund_request_id,
        order_id=order_id,
    )
    if refund_request_id:
        status_code = 200 if result.get("count", 0) > 0 else 404
    else:
        status_code = 400 if result.get("error") else 200
    return JSONResponse(result, status_code=status_code)


async def get_daily_sales_report_endpoint(request: Request) -> JSONResponse:
    """HTTP bridge (for n8n or dashboards) to fetch daily sales analytics JSON."""
    if not _verify_bearer_token(request):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    report_date = request.query_params.get("date", "")
    result = await run_in_threadpool(generate_daily_sales_report, report_date)
    status_code = 200 if result.get("success") else 400
    return JSONResponse(result, status_code=status_code)


async def post_daily_sales_report_endpoint(request: Request) -> JSONResponse:
    """HTTP bridge (for n8n or manual triggers) to generate and post daily sales report to Slack."""
    if not _verify_bearer_token(request):
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    body: dict[str, Any] = {}
    raw = await request.body()
    if raw:
        try:
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                return JSONResponse({"error": "JSON object expected."}, status_code=400)
            body = parsed
        except Exception:
            return JSONResponse({"error": "Invalid JSON body."}, status_code=400)

    report_date = str(body.get("date") or body.get("report_date") or "")
    channel_id = str(body.get("channel_id") or "")
    triggered_by = str(body.get("triggered_by") or "http-api")

    result = await run_in_threadpool(
        send_daily_sales_report_to_slack,
        report_date=report_date,
        channel_id=channel_id,
        triggered_by=triggered_by,
    )
    status_code = 200 if result.get("success") else 400
    return JSONResponse(result, status_code=status_code)


class _AuthenticatedMcpASGI:
    """ASGI wrapper requiring Bearer token (or loopback) before forwarding to FastMCP."""

    def __init__(self, mcp_http_app: ASGIApp) -> None:
        self.mcp_http_app = mcp_http_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive=receive)
        if not _verify_bearer_token(request):
            response = JSONResponse({"error": "Unauthorized"}, status_code=401)
            await response(scope, receive, send)
            return

        forward_scope = dict(scope)
        forward_scope["path"] = "/mcp"
        forward_scope["raw_path"] = b"/mcp"

        # Serverless platforms (like Vercel) may invoke ASGI without running lifespan.
        if getattr(mcp.session_manager, "_task_group", None) is None:
            if getattr(mcp.session_manager, "_has_started", False):
                mcp._session_manager = None
                self.mcp_http_app = mcp.streamable_http_app()
            async with mcp.session_manager.run():
                await self.mcp_http_app(forward_scope, receive, send)
            return

        await self.mcp_http_app(forward_scope, receive, send)


def create_webhook_app() -> Starlette:
    """Build the Starlette ASGI app for MCP Streamable HTTP, Slack callbacks, and HTTP bridge routes."""
    if getattr(mcp, "_session_manager", None) is not None and getattr(
        mcp._session_manager, "_has_started", False
    ):
        mcp._session_manager = None

    mcp_http_app = mcp.streamable_http_app()
    authenticated_mcp = _AuthenticatedMcpASGI(mcp_http_app)

    @asynccontextmanager
    async def _lifespan(_app: Starlette):
        async with mcp.session_manager.run():
            yield

    return Starlette(
        debug=False,
        lifespan=_lifespan,
        routes=[
            Route("/", root_endpoint, methods=["GET"]),
            Route("/health", health_endpoint, methods=["GET"]),
            Route("/mcp", authenticated_mcp, methods=["GET", "POST", "DELETE"]),
            Route("/mcp/", authenticated_mcp, methods=["GET", "POST", "DELETE"]),
            Route("/slack/interactivity", slack_interactivity_endpoint, methods=["POST"]),
            Route("/slack/commands", slack_commands_endpoint, methods=["POST"]),
            Route("/slack/events", slack_events_endpoint, methods=["POST"]),
            Route("/api/refund-requests", create_refund_request_endpoint, methods=["POST"]),
            Route("/api/refund-requests", get_refund_request_endpoint, methods=["GET"]),
            Route(
                "/api/refund-requests/{refund_request_id:str}",
                get_refund_request_endpoint,
                methods=["GET"],
            ),
            Route("/api/reports/daily-sales", get_daily_sales_report_endpoint, methods=["GET"]),
            Route("/api/reports/daily-sales", post_daily_sales_report_endpoint, methods=["POST"]),
        ],
    )


app = create_webhook_app()


def start_slack_socket_mode() -> SocketModeClient | None:
    """
    If SLACK_APP_TOKEN (xapp-...) is configured, connect to Slack Socket Mode
    so interactive buttons, slash commands, and @mentions work without ngrok/cloudflared.
    """
    if not SLACK_APP_TOKEN or not SLACK_BOT_TOKEN:
        return None

    client = SocketModeClient(
        app_token=SLACK_APP_TOKEN,
        web_client=WebClient(token=SLACK_BOT_TOKEN),
    )

    def _listener(sm_client: SocketModeClient, req: SocketModeRequest):
        if req.type == "slash_commands" and isinstance(req.payload, dict):
            ack_payload = _process_slack_slash_command(req.payload)
            sm_client.send_socket_mode_response(
                SocketModeResponse(envelope_id=req.envelope_id, payload=ack_payload)
            )
            return

        sm_client.send_socket_mode_response(SocketModeResponse(envelope_id=req.envelope_id))
        if req.type == "interactive" and isinstance(req.payload, dict):
            _process_slack_interaction_payload(req.payload)
        elif req.type == "events_api" and isinstance(req.payload, dict):
            _process_slack_event_payload(req.payload)

    client.socket_mode_request_listeners.append(_listener)
    try:
        client.connect()
    except Exception as exc:
        log.error(
            "❌ Slack Socket Mode failed to connect (%s). "
            "Continuing with HTTP server only.",
            exc,
        )
        return None
    log.info("🔌 Slack Socket Mode connected for refund approvals & sales reports.")
    return client


def start_webhook_server_thread(
    host: str = WEBHOOK_HOST,
    port: int = WEBHOOK_PORT,
) -> tuple[uvicorn.Server, threading.Thread]:
    """Start Uvicorn in a daemon thread (used when ENABLE_WEBHOOK_SERVER=true)."""
    start_slack_socket_mode()
    config = uvicorn.Config(app, host=host, port=port, log_level="info")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True, name="slack-webhook-server")
    thread.start()
    return server, thread


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    socket_client = start_slack_socket_mode()

    log.info("🌐 Starting Slack/eCommerce webhook server on http://%s:%d", WEBHOOK_HOST, WEBHOOK_PORT)
    try:
        uvicorn.run(app, host=WEBHOOK_HOST, port=WEBHOOK_PORT, log_level="info")
    finally:
        if socket_client is not None:
            socket_client.close()


if __name__ == "__main__":
    main()
