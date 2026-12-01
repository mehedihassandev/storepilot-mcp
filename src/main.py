"""
main.py — Entry point for the full ecommerce-nextjs-mcp stack.

Starts BOTH:
  1. The APScheduler background thread  (10 AM + 7 PM auto-reports)
  2. The FastMCP stdio server            (agent tool calls on demand)

Usage:
    uv run python -m src.main
    # or after `uv pip install -e .`:
    ecommerce-nextjs-mcp-run
"""

import logging
import sys
from src.config import ENABLE_WEBHOOK_SERVER, WEBHOOK_HOST, WEBHOOK_PORT
from src.scheduler import create_scheduler
from src.server    import mcp
from src.webhook_server import start_webhook_server_thread

# ── Logging setup ─────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    stream=sys.stderr,   # MCP stdio uses stdout; keep logs on stderr
)

log = logging.getLogger("main")


def main():
    # 1. Start the background scheduler (non-blocking thread)
    scheduler = create_scheduler()
    scheduler.start()
    log.info("🚀 Scheduler started — reports will run at scheduled times.")

    # 2. Optionally start the Slack interactivity + Next.js bridge webhook server
    webhook_server = None
    if ENABLE_WEBHOOK_SERVER:
        webhook_server, _ = start_webhook_server_thread(WEBHOOK_HOST, WEBHOOK_PORT)
        log.info("🌐 Webhook server started on http://%s:%s", WEBHOOK_HOST, WEBHOOK_PORT)

    # 3. Start the FastMCP server (blocks until interrupted)
    log.info("🔌 Starting FastMCP stdio server…")
    try:
        mcp.run(transport="stdio")
    except (KeyboardInterrupt, SystemExit):
        log.info("🛑 Shutting down…")
    finally:
        if webhook_server is not None:
            webhook_server.should_exit = True
        scheduler.shutdown(wait=False)
        log.info("✅ Scheduler stopped. Bye!")


if __name__ == "__main__":
    main()
