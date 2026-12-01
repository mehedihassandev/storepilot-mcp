"""
config.py — Load and validate all environment variables.
Everything the app needs lives here. Import from this module, not from os.environ directly.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env from the project root (parent of src/)
_env_path = Path(__file__).parent.parent / ".env"
load_dotenv(dotenv_path=_env_path)


def _require(key: str) -> str:
    """Get a required env var or raise a helpful error."""
    val = os.getenv(key, "").strip()
    if not val:
        raise EnvironmentError(
            f"❌ Missing required environment variable: {key}\n"
            f"   Copy .env.example → .env and fill in your values."
        )
    return val


def _csv(key: str, default: str = "") -> list[str]:
    """Parse a comma-separated env var into a list of non-empty strings."""
    raw = os.getenv(key, default).strip()
    return [item.strip() for item in raw.split(",") if item.strip()]


# ── Slack ────────────────────────────────────────────────────────────────────
SLACK_BOT_TOKEN: str    = _require("SLACK_BOT_TOKEN")
SLACK_CHANNEL_IDS: list = _csv("SLACK_CHANNEL_IDS")
SLACK_LOOKBACK_HOURS: int = int(os.getenv("SLACK_LOOKBACK_HOURS", "12"))

# ── GitHub ───────────────────────────────────────────────────────────────────
GITHUB_TOKEN: str    = _require("GITHUB_TOKEN")
GITHUB_REPOS: list   = _csv("GITHUB_REPOS")

# ── Obsidian ─────────────────────────────────────────────────────────────────
OBSIDIAN_VAULT_PATH: Path = Path(_require("OBSIDIAN_VAULT_PATH")).expanduser()
OBSIDIAN_DAILY_FOLDER: str = os.getenv("OBSIDIAN_DAILY_FOLDER", "Daily Reports")

# ── Scheduler ────────────────────────────────────────────────────────────────
TIMEZONE: str             = os.getenv("TIMEZONE", "UTC")
SCHEDULE_MORNING_HOUR: int   = int(os.getenv("SCHEDULE_MORNING_HOUR", "10"))
SCHEDULE_MORNING_MINUTE: int = int(os.getenv("SCHEDULE_MORNING_MINUTE", "0"))
SCHEDULE_EVENING_HOUR: int   = int(os.getenv("SCHEDULE_EVENING_HOUR", "19"))
SCHEDULE_EVENING_MINUTE: int = int(os.getenv("SCHEDULE_EVENING_MINUTE", "0"))

# ── MCP Server ───────────────────────────────────────────────────────────────
MCP_TRANSPORT: str  = os.getenv("MCP_TRANSPORT", "stdio")
MCP_HTTP_PORT: int  = int(os.getenv("MCP_HTTP_PORT", "8080"))

# ── MongoDB (eCommerce-nextjs) ───────────────────────────────────────────────
MONGODB_URI: str                 = os.getenv("MONGODB_URI", "").strip()
MONGODB_DB_NAME: str             = os.getenv("MONGODB_DB_NAME", "nextjs-ecom").strip() or "nextjs-ecom"
MONGODB_ORDERS_COLLECTION: str     = os.getenv("MONGODB_ORDERS_COLLECTION", "orders").strip() or "orders"
MONGODB_PRODUCTS_COLLECTION: str   = os.getenv("MONGODB_PRODUCTS_COLLECTION", "products").strip() or "products"
MONGODB_CATEGORIES_COLLECTION: str = os.getenv("MONGODB_CATEGORIES_COLLECTION", "categories").strip() or "categories"
MONGODB_REFUNDS_COLLECTION: str    = os.getenv("MONGODB_REFUNDS_COLLECTION", "refund_requests").strip() or "refund_requests"
REFUND_WINDOW_DAYS: int            = int(os.getenv("REFUND_WINDOW_DAYS", "30"))

# ── Slack Refund Approvals, Sales Reports & Webhook ──────────────────────────
SLACK_REFUND_CHANNEL_ID: str = (
    os.getenv("SLACK_REFUND_CHANNEL_ID", "").strip()
    or (SLACK_CHANNEL_IDS[0] if SLACK_CHANNEL_IDS else "")
)
SLACK_SALES_REPORT_CHANNEL_ID: str = os.getenv("SLACK_SALES_REPORT_CHANNEL_ID", "").strip()
SALES_REPORT_HOUR: int             = int(os.getenv("SALES_REPORT_HOUR", "23"))
SALES_REPORT_MINUTE: int           = int(os.getenv("SALES_REPORT_MINUTE", "59"))
ENABLE_SALES_REPORT_SCHEDULER: bool = os.getenv("ENABLE_SALES_REPORT_SCHEDULER", "true").strip().lower() in {"1", "true", "yes"}
SLACK_SIGNING_SECRET: str   = os.getenv("SLACK_SIGNING_SECRET", "").strip()
SLACK_APP_TOKEN: str        = os.getenv("SLACK_APP_TOKEN", "").strip()
WEBHOOK_API_TOKEN: str      = os.getenv("WEBHOOK_API_TOKEN", "").strip()
WEBHOOK_HOST: str           = os.getenv("WEBHOOK_HOST", "127.0.0.1").strip() or "127.0.0.1"
WEBHOOK_PORT: int           = int(os.getenv("WEBHOOK_PORT", "8081"))
ENABLE_WEBHOOK_SERVER: bool = os.getenv("ENABLE_WEBHOOK_SERVER", "false").strip().lower() in {"1", "true", "yes"}
