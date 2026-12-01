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
import threading
from urllib.parse import parse_qs

import uvicorn
from slack_sdk.signature import SignatureVerifier
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from src.config import (
    SLACK_SIGNING_SECRET,
    WEBHOOK_API_TOKEN,
    WEBHOOK_HOST,
    WEBHOOK_PORT,
)
from src.tools.mongo_tools import check_mongo_health
from src.tools.refund_tools import (
    get_refund_status,
    request_refund,
    resolve_refund_request,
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


async def health_endpoint(request: Request) -> JSONResponse:
    mongo = await run_in_threadpool(check_mongo_health)
    return JSONResponse(
        {
            "status": "ok",
            "server": "ecommerce-nextjs-mcp-webhook",
            "slack_signing_configured": bool(SLACK_SIGNING_SECRET),
            "api_token_configured": bool(WEBHOOK_API_TOKEN),
            "mongodb": mongo,
        }
    )


async def slack_interactivity_endpoint(request: Request) -> JSONResponse:
    """
    Receive Slack Block Kit button clicks (Approve / Reject refund),
    verify X-Slack-Signature, and finalize the refund in MongoDB.
    """
    if not SLACK_SIGNING_SECRET:
        return JSONResponse(
            {"error": "SLACK_SIGNING_SECRET is not configured on the server."},
            status_code=500,
        )

    raw_body = (await request.body()).decode("utf-8", errors="replace")
    verifier = SignatureVerifier(SLACK_SIGNING_SECRET)
    headers = {k.lower(): v for k, v in request.headers.items()}
    if not verifier.is_valid_request(raw_body, headers):
        return JSONResponse({"error": "Invalid Slack signature."}, status_code=401)

    form = parse_qs(raw_body)
    payload_raw = (form.get("payload") or [""])[0]
    if not payload_raw:
        return JSONResponse({"error": "Missing Slack payload."}, status_code=400)

    try:
        payload = json.loads(payload_raw)
    except json.JSONDecodeError:
        return JSONResponse({"error": "Malformed JSON payload."}, status_code=400)

    if payload.get("type") != "block_actions":
        return JSONResponse({"ok": True, "ignored": payload.get("type")})

    actions = payload.get("actions") or []
    if not actions:
        return JSONResponse({"ok": True, "ignored": "no_actions"})

    action = actions[0]
    action_id = str(action.get("action_id") or "")
    refund_request_id = str(action.get("value") or "").strip()

    user_info = payload.get("user") or {}
    reviewer = (
        user_info.get("username")
        or user_info.get("name")
        or user_info.get("id")
        or "slack-user"
    )

    if action_id == "approve_refund":
        decision = "approved"
    elif action_id == "reject_refund":
        decision = "rejected"
    else:
        return JSONResponse({"ok": True, "ignored_action": action_id})

    result = await run_in_threadpool(
        resolve_refund_request,
        refund_request_id=refund_request_id,
        decision=decision,
        reviewer=f"@{reviewer}",
    )

    # Slack expects HTTP 200 to avoid showing a network error banner in the client.
    if result.get("success"):
        return JSONResponse({"ok": True, "result": result})

    return JSONResponse(
        {
            "ok": False,
            "response_type": "ephemeral",
            "replace_original": False,
            "text": f"⚠️ {result.get('error', 'Unable to process refund decision.')}",
        }
    )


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


def create_webhook_app() -> Starlette:
    """Build the Starlette ASGI app for Slack interactivity and chatbot bridge routes."""
    return Starlette(
        debug=False,
        routes=[
            Route("/health", health_endpoint, methods=["GET"]),
            Route("/slack/interactivity", slack_interactivity_endpoint, methods=["POST"]),
            Route("/api/refund-requests", create_refund_request_endpoint, methods=["POST"]),
            Route("/api/refund-requests", get_refund_request_endpoint, methods=["GET"]),
            Route(
                "/api/refund-requests/{refund_request_id:str}",
                get_refund_request_endpoint,
                methods=["GET"],
            ),
        ],
    )


app = create_webhook_app()


def start_webhook_server_thread(
    host: str = WEBHOOK_HOST,
    port: int = WEBHOOK_PORT,
) -> tuple[uvicorn.Server, threading.Thread]:
    """Start Uvicorn in a daemon thread (used when ENABLE_WEBHOOK_SERVER=true)."""
    config = uvicorn.Config(app, host=host, port=port, log_level="info")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True, name="slack-webhook-server")
    thread.start()
    return server, thread


def main():
    log.info("🌐 Starting Slack/eCommerce webhook server on http://%s:%d", WEBHOOK_HOST, WEBHOOK_PORT)
    uvicorn.run(app, host=WEBHOOK_HOST, port=WEBHOOK_PORT, log_level="info")


if __name__ == "__main__":
    main()
