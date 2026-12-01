"""
server.py — FastMCP server exposing all tools to AI agents
(Antigravity, Claude Desktop, ChatGPT, etc.)

Run with:  uv run python -m src.server
Or via stdio (Claude Desktop / Antigravity MCP config).
"""

from datetime import date
from mcp.server.fastmcp import FastMCP

from src.tools.slack_tools    import (
    get_channel_messages,
    get_all_channels_messages,
    list_configured_channels,
)
from src.tools.github_tools   import (
    get_issues,
    get_pull_requests,
    get_recent_activity,
    get_all_repos_summary,
)
from src.tools.obsidian_tools import (
    read_report,
    list_reports,
    search_vault,
    vault_stats,
)
from src.tools.report_builder import build_and_save_report
from src.tools.mongo_tools import (
    check_mongo_health,
    check_product_stock as query_product_stock,
    get_ecommerce_summary as fetch_ecommerce_summary,
    lookup_order as query_order,
)
from src.tools.refund_tools import (
    get_refund_status as query_refund_status,
    list_refund_requests as query_refund_requests,
    request_refund as create_refund_request,
)
from src.tools.sales_report_tools import (
    generate_daily_sales_report as build_daily_sales_report,
    send_daily_sales_report_to_slack as post_daily_sales_report,
)
from src.config import (
    GITHUB_REPOS,
    MONGODB_DB_NAME,
    MONGODB_URI,
    SLACK_CHANNEL_IDS,
    SLACK_REFUND_CHANNEL_ID,
    SLACK_SALES_REPORT_CHANNEL_ID,
)

# ── FastMCP server instance ───────────────────────────────────────────────────
mcp = FastMCP(
    "ecommerce-nextjs-mcp",
    instructions=(
        "This server reads your Slack messages, GitHub issues & PRs, writes "
        "daily reports to your Obsidian vault, and connects to your eCommerce "
        "MongoDB database for order/stock lookup and human-approved refunds. "
        "IMPORTANT: Never execute refunds directly; always call request_refund() "
        "which creates a pending request in MongoDB and posts Approve/Reject "
        "buttons to Slack for human confirmation."
    ),
)


# ════════════════════════════════════════════════════════════════════════════
#  SLACK TOOLS
# ════════════════════════════════════════════════════════════════════════════

@mcp.tool()
def get_slack_messages(channel_id: str, hours_back: int = 12) -> dict:
    """
    Read recent messages from a specific Slack channel.

    Args:
        channel_id: The Slack channel ID (e.g. C12345678).
                    Use list_slack_channels() to find IDs.
        hours_back: How many hours back to look (default: 12).

    Returns a dict with channel_name, messages list (user, text, timestamp).
    """
    return get_channel_messages(channel_id, hours_back)


@mcp.tool()
def get_all_slack_messages(hours_back: int = 12) -> list:
    """
    Read recent messages from ALL configured Slack channels.

    Args:
        hours_back: How many hours back to look (default: 12).

    Returns a list of channel dicts, each with messages.
    """
    return get_all_channels_messages(hours_back)


@mcp.tool()
def list_slack_channels() -> list:
    """
    List all Slack channels this bot is configured to read.
    Returns channel IDs and names. Use these IDs with get_slack_messages().
    """
    return list_configured_channels()


# ════════════════════════════════════════════════════════════════════════════
#  GITHUB TOOLS
# ════════════════════════════════════════════════════════════════════════════

@mcp.tool()
def get_github_issues(repo: str = "", state: str = "open") -> dict:
    """
    Get issues for a GitHub repository.

    Args:
        repo:  "owner/repo" format. Leave empty to use the first configured repo.
        state: "open" (default), "closed", or "all".

    Returns a dict with issues list (number, title, url, labels, age, assignees).
    """
    repo = repo or (GITHUB_REPOS[0] if GITHUB_REPOS else "")
    if not repo:
        return {"error": "No repo specified and no GITHUB_REPOS configured."}
    return get_issues(repo, state)


@mcp.tool()
def get_github_prs(repo: str = "", state: str = "open") -> dict:
    """
    Get pull requests for a GitHub repository.

    Args:
        repo:  "owner/repo" format. Leave empty to use the first configured repo.
        state: "open" (default), "closed", or "all".

    Returns a dict with prs list (number, title, url, author, approvals, age).
    """
    repo = repo or (GITHUB_REPOS[0] if GITHUB_REPOS else "")
    if not repo:
        return {"error": "No repo specified and no GITHUB_REPOS configured."}
    return get_pull_requests(repo, state)


@mcp.tool()
def get_github_activity(repo: str = "", hours_back: int = 24) -> dict:
    """
    Get recent GitHub activity: commits, new issues, and merged PRs.

    Args:
        repo:       "owner/repo" format. Leave empty to use first configured repo.
        hours_back: How many hours back to look (default: 24).

    Returns commits, new_issues, and merged_prs from that time window.
    """
    repo = repo or (GITHUB_REPOS[0] if GITHUB_REPOS else "")
    if not repo:
        return {"error": "No repo specified and no GITHUB_REPOS configured."}
    return get_recent_activity(repo, hours_back)


@mcp.tool()
def get_all_github_summary(state: str = "open") -> list:
    """
    Get issues + PRs summary for ALL configured GitHub repos at once.

    Args:
        state: "open" (default), "closed", or "all".

    Returns a list of repo summaries with issue and PR counts.
    """
    return get_all_repos_summary(state)


# ════════════════════════════════════════════════════════════════════════════
#  OBSIDIAN / REPORT TOOLS
# ════════════════════════════════════════════════════════════════════════════

@mcp.tool()
def generate_report_now(period: str = "manual") -> dict:
    """
    Generate and save a daily report to Obsidian right now (on demand).

    Args:
        period: Label for the report — "morning", "evening", or "manual".
                Default is "manual" so it doesn't overwrite scheduled reports.

    Returns the file path, success status, and stats (message count, issues, PRs).
    """
    return build_and_save_report(period)


@mcp.tool()
def get_daily_report(report_date: str = "", period: str = "morning") -> dict:
    """
    Read a previously generated daily report from Obsidian.

    Args:
        report_date: Date in YYYY-MM-DD format. Leave empty for today.
        period:      "morning", "evening", or "manual". Default: "morning".

    Returns the full Markdown content of the report.
    """
    if report_date:
        try:
            parsed_date = date.fromisoformat(report_date)
        except ValueError:
            return {"error": f"Invalid date format: {report_date!r}. Use YYYY-MM-DD."}
    else:
        parsed_date = date.today()

    return read_report(parsed_date, period)


@mcp.tool()
def list_daily_reports(days_back: int = 7) -> list:
    """
    List all saved daily reports from the last N days.

    Args:
        days_back: How many days to look back (default: 7).

    Returns a list of report filenames, dates, periods, and sizes.
    """
    return list_reports(days_back)


@mcp.tool()
def search_obsidian_notes(query: str, max_results: int = 10) -> list:
    """
    Search all Markdown notes in the Obsidian vault for a keyword or phrase.

    Args:
        query:       The text to search for (case-insensitive).
        max_results: Maximum number of matching files to return (default: 10).

    Returns a list of matching files with the lines that matched.
    """
    return search_vault(query, max_results)


@mcp.tool()
def get_vault_stats() -> dict:
    """
    Get statistics about your Obsidian vault:
    total note count, total report count, and vault path.
    """
    return vault_stats()


# ════════════════════════════════════════════════════════════════════════════
#  MONGODB & ECOMMERCE REFUND TOOLS
# ════════════════════════════════════════════════════════════════════════════

@mcp.tool()
def mongo_health() -> dict:
    """
    Check the MongoDB connection and return document counts for orders,
    products, and refund_requests collections.
    """
    return check_mongo_health()


@mcp.tool()
def lookup_order(order_id: str = "", customer_email: str = "", limit: int = 5) -> dict:
    """
    Look up eCommerce orders in MongoDB by order_id (ObjectId, orderNumber, or orderId)
    and/or customer_email. Read-only and safe for chatbot queries.
    """
    return query_order(order_id=order_id, customer_email=customer_email, limit=limit)


@mcp.tool()
def check_product_stock(query: str = "", low_stock_threshold: int = 10, limit: int = 20) -> dict:
    """
    Search products in MongoDB by name/title/SKU/slug, or leave query empty
    to list products at or below low_stock_threshold.
    """
    return query_product_stock(
        query=query,
        low_stock_threshold=low_stock_threshold,
        limit=limit,
    )


@mcp.tool()
def get_ecommerce_summary(hours_back: int = 24) -> dict:
    """
    Get a summary of recent eCommerce orders, revenue, order statuses,
    pending refund requests, and low-stock products from MongoDB.
    """
    return fetch_ecommerce_summary(hours_back=hours_back)


@mcp.tool()
def request_refund(
    order_id: str,
    reason: str,
    customer_email: str = "",
    requested_by: str = "chatbot",
    amount: float | None = None,
) -> dict:
    """
    Request a refund for an order WITHOUT refunding it directly.
    Creates a 'pending_approval' refund request in MongoDB and posts an
    interactive Approve/Reject card to Slack for human confirmation.
    """
    return create_refund_request(
        order_id=order_id,
        reason=reason,
        customer_email=customer_email,
        requested_by=requested_by,
        amount=amount,
    )


@mcp.tool()
def get_refund_status(refund_request_id: str = "", order_id: str = "") -> dict:
    """
    Check the current approval status of a refund request ('pending_approval',
    'approved', or 'rejected') by refund_request_id (e.g. REF-1A2B3C4D) or order_id.
    """
    return query_refund_status(refund_request_id=refund_request_id, order_id=order_id)


@mcp.tool()
def list_refund_requests(status: str = "pending_approval", limit: int = 20) -> dict:
    """
    List refund requests from MongoDB filtered by status:
    'pending_approval' (default), 'approved', 'rejected', or 'all'.
    """
    return query_refund_requests(status=status, limit=limit)


@mcp.tool()
def get_daily_sales_report(report_date: str = "") -> dict:
    """
    Generate a standard daily eCommerce sales & refund report from MongoDB
    (products sold, top product, top category, gross sales, total refunds,
    net revenue, approved/rejected/pending refund counts).

    Args:
        report_date: Optional 'YYYY-MM-DD', 'today' (default), or 'yesterday'.
    """
    return build_daily_sales_report(report_date=report_date)


@mcp.tool()
def send_daily_sales_report(report_date: str = "", channel_id: str = "") -> dict:
    """
    Generate the daily eCommerce sales & refund report and post it to the
    configured Slack sales report channel.
    """
    return post_daily_sales_report(
        report_date=report_date,
        channel_id=channel_id,
        triggered_by="mcp-tool",
    )


# ════════════════════════════════════════════════════════════════════════════
#  SERVER HEALTH
# ════════════════════════════════════════════════════════════════════════════

@mcp.tool()
def server_health() -> dict:
    """
    Check the health of the ecommerce-nextjs-mcp server and its configuration.
    Returns configured Slack channels, GitHub repos, and MongoDB status.
    """
    return {
        "status":                     "ok",
        "server":                     "ecommerce-nextjs-mcp",
        "slack_channels":             SLACK_CHANNEL_IDS,
        "slack_refund_channel":       SLACK_REFUND_CHANNEL_ID,
        "slack_sales_report_channel": SLACK_SALES_REPORT_CHANNEL_ID,
        "github_repos":               GITHUB_REPOS,
        "mongodb_configured":         bool(MONGODB_URI),
        "mongodb_database":           MONGODB_DB_NAME if MONGODB_URI else None,
        "tools_available": [
            "get_slack_messages",
            "get_all_slack_messages",
            "list_slack_channels",
            "get_github_issues",
            "get_github_prs",
            "get_github_activity",
            "get_all_github_summary",
            "generate_report_now",
            "get_daily_report",
            "list_daily_reports",
            "search_obsidian_notes",
            "get_vault_stats",
            "mongo_health",
            "lookup_order",
            "check_product_stock",
            "get_ecommerce_summary",
            "request_refund",
            "get_refund_status",
            "list_refund_requests",
            "get_daily_sales_report",
            "send_daily_sales_report",
            "server_health",
        ],
    }


# ── Entry point ───────────────────────────────────────────────────────────────
def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
