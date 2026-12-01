"""
report_builder.py — Assembles the final Markdown daily report from
Slack messages + GitHub issues/PRs and writes it to Obsidian.
"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from src.config import MONGODB_URI, TIMEZONE
from src.tools.slack_tools  import get_all_channels_messages
from src.tools.github_tools import get_all_repos_summary
from src.tools.mongo_tools  import get_ecommerce_summary
from src.tools.obsidian_tools import write_report


# ── Markdown Sections ─────────────────────────────────────────────────────────

def _build_slack_section(channels: list[dict]) -> str:
    lines = ["## 💬 Slack Summary\n"]

    any_messages = False
    for ch in channels:
        channel_name = ch.get("channel_name", ch["channel_id"])
        messages     = ch.get("messages", [])
        error        = ch.get("error")

        if error:
            lines.append(f"### {channel_name}\n")
            lines.append(f"> ⚠️ Could not read channel: `{error}`\n\n")
            continue

        if not messages:
            lines.append(f"### {channel_name}\n")
            lines.append(f"> 🔇 No messages in the last {ch['hours_back']} hours.\n\n")
            continue

        any_messages = True
        lines.append(f"### {channel_name} ({len(messages)} messages)\n")
        for msg in messages:
            user = msg["user"]
            text = msg["text"].replace("\n", " ")  # flatten multi-line
            ts   = msg["timestamp"]
            lines.append(f"- **{user}** @ {ts}: {text}\n")
        lines.append("")

    if not any_messages:
        lines.append("> No new Slack messages found.\n")

    return "\n".join(lines)


def _build_github_section(repos: list[dict]) -> str:
    lines = ["## 🐛 GitHub — Open Issues & Pull Requests\n"]

    for repo in repos:
        repo_name = repo["repo"]
        error     = repo.get("error")
        issues    = repo.get("issues", [])
        prs       = repo.get("prs", [])

        lines.append(f"### `{repo_name}`\n")

        if error:
            lines.append(f"> ⚠️ Error fetching data: `{error}`\n\n")
            continue

        # Issues
        if issues:
            lines.append(f"**Issues ({len(issues)} open)**\n")
            for issue in issues:
                labels   = " ".join(f"`{l}`" for l in issue["labels"]) if issue["labels"] else ""
                assignees = ", ".join(issue["assignees"]) if issue["assignees"] else "unassigned"
                lines.append(
                    f"- [#{issue['number']}]({issue['url']}) {issue['title']} "
                    f"— {issue['age']} {labels} · 👤 {assignees}\n"
                )
        else:
            lines.append("**Issues:** ✅ None open\n")

        lines.append("")

        # Pull Requests
        if prs:
            lines.append(f"**Pull Requests ({len(prs)} open)**\n")
            for pr in prs:
                draft_tag  = " 🚧 DRAFT" if pr["draft"] else ""
                approval   = f"✅ {pr['approvals']} approval(s)" if pr["approvals"] > 0 else "⏳ awaiting review"
                lines.append(
                    f"- [#{pr['number']}]({pr['url']}) {pr['title']}"
                    f"{draft_tag} — by **{pr['author']}** · {pr['age']} · {approval}\n"
                )
        else:
            lines.append("**Pull Requests:** ✅ None open\n")

        lines.append("")

    return "\n".join(lines)


def _build_actions_section(repos: list[dict]) -> str:
    """Auto-detect items that likely need attention."""
    actions = []

    for repo in repos:
        for pr in repo.get("prs", []):
            if pr.get("approvals", 0) >= 1 and not pr.get("draft"):
                actions.append(
                    f"- 🔀 **[#{pr['number']}]({pr['url']})** in `{repo['repo']}` "
                    f"has {pr['approvals']} approval(s) — ready to merge?"
                )
        for issue in repo.get("issues", []):
            if "bug" in [l.lower() for l in issue.get("labels", [])]:
                actions.append(
                    f"- 🐛 **[#{issue['number']}]({issue['url']})** in `{repo['repo']}` "
                    f"is a bug — {issue['age']}"
                )

    if not actions:
        return "## ✅ Action Items\n\n> No urgent items detected.\n"

    return "## ✅ Action Items\n\n" + "\n".join(actions) + "\n"


def _build_ecommerce_section(summary: dict | None) -> str:
    if not summary:
        return ""
    if summary.get("error"):
        return f"## 🛒 eCommerce (MongoDB)\n\n> ⚠️ Could not fetch store summary: `{summary['error']}`\n"

    statuses = summary.get("order_statuses") or {}
    status_line = ", ".join(f"{k}: {v}" for k, v in statuses.items()) if statuses else "none"
    return (
        "## 🛒 eCommerce (MongoDB — Last 24h)\n\n"
        f"- **Recent Orders:** {summary.get('recent_orders_count', 0)} ({status_line})\n"
        f"- **Recent Revenue:** {summary.get('recent_revenue', 0.0):.2f} {summary.get('currency', 'USD')}\n"
        f"- **Pending Refund Approvals:** {summary.get('pending_refund_requests', 0)}\n"
        f"- **Low-Stock Products (<=10):** {summary.get('low_stock_products', 0)}\n"
    )


# ── Main Builder ──────────────────────────────────────────────────────────────

def build_and_save_report(period: str = "morning") -> dict:
    """
    Full pipeline: fetch Slack + GitHub → assemble Markdown → write to Obsidian.

    Args:
        period: "morning" | "evening" | "manual"

    Returns:
        {"path": str, "success": bool, "error": str | None, "stats": dict}
    """
    tz     = ZoneInfo(TIMEZONE)
    now    = datetime.now(tz)
    today  = now.date()
    now_str = now.strftime("%Y-%m-%d %H:%M")
    emoji   = "🌅" if period == "morning" else ("🌆" if period == "evening" else "🛠️")

    # ── Fetch data ──────────────────────────────────────────────────────────
    slack_channels = get_all_channels_messages()
    github_repos   = get_all_repos_summary(state="open")
    ecom_summary   = get_ecommerce_summary(hours_back=24) if MONGODB_URI else None

    # ── Build Markdown ──────────────────────────────────────────────────────
    total_slack_msgs = sum(len(ch.get("messages", [])) for ch in slack_channels)
    total_issues     = sum(r.get("issues_count", 0) for r in github_repos)
    total_prs        = sum(r.get("prs_count", 0) for r in github_repos)

    next_period = "evening at 7:00 PM" if period == "morning" else "tomorrow morning at 10:00 AM"

    header = f"""# {emoji} Daily Report — {today.isoformat()} ({period.capitalize()})
*Generated at {now_str} · {TIMEZONE}*

> **Summary:** {total_slack_msgs} Slack messages · {total_issues} open issues · {total_prs} open PRs

---

"""

    footer = f"""
---

*⏰ Next report: {next_period}*
*🤖 Generated by ecommerce-nextjs-mcp*
"""

    slack_section   = _build_slack_section(slack_channels)
    github_section  = _build_github_section(github_repos)
    ecom_section    = _build_ecommerce_section(ecom_summary)
    actions_section = _build_actions_section(github_repos)

    sections = [header + slack_section, github_section]
    if ecom_section:
        sections.append(ecom_section)
    sections.append(actions_section)
    full_content = "\n---\n\n".join(sections) + footer

    # ── Write to Obsidian ───────────────────────────────────────────────────
    result = write_report(full_content, period=period, report_date=today)
    result["stats"] = {
        "slack_messages": total_slack_msgs,
        "open_issues":    total_issues,
        "open_prs":       total_prs,
        "period":         period,
        "generated_at":   now_str,
    }

    return result
