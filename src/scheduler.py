"""
scheduler.py — APScheduler background scheduler.

Triggers report generation at:
  • 10:00 AM  (morning report)
  • 7:00 PM   (evening report)

Both in the timezone set in .env (default: Asia/Dhaka).
"""

import logging
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from zoneinfo import ZoneInfo
from src.config import (
    ENABLE_SALES_REPORT_SCHEDULER,
    SALES_REPORT_HOUR,
    SALES_REPORT_MINUTE,
    SCHEDULE_EVENING_HOUR,
    SCHEDULE_EVENING_MINUTE,
    SCHEDULE_MORNING_HOUR,
    SCHEDULE_MORNING_MINUTE,
    TIMEZONE,
)
from src.tools.report_builder import build_and_save_report
from src.tools.sales_report_tools import send_daily_sales_report_to_slack

log = logging.getLogger("scheduler")


# ── Report Job Functions ──────────────────────────────────────────────────────

def run_morning_report():
    """Called by APScheduler at the configured morning time."""
    log.info("⏰ Scheduler: generating morning report…")
    try:
        result = build_and_save_report(period="morning")
        if result["success"]:
            stats = result.get("stats", {})
            log.info(
                "✅ Morning report saved → %s  "
                "(%d Slack msgs · %d issues · %d PRs)",
                result["path"],
                stats.get("slack_messages", 0),
                stats.get("open_issues", 0),
                stats.get("open_prs", 0),
            )
        else:
            log.error("❌ Morning report failed: %s", result.get("error"))
    except Exception as exc:
        log.exception("💥 Unexpected error in morning report job: %s", exc)


def run_evening_report():
    """Called by APScheduler at the configured evening time."""
    log.info("⏰ Scheduler: generating evening report…")
    try:
        result = build_and_save_report(period="evening")
        if result["success"]:
            stats = result.get("stats", {})
            log.info(
                "✅ Evening report saved → %s  "
                "(%d Slack msgs · %d issues · %d PRs)",
                result["path"],
                stats.get("slack_messages", 0),
                stats.get("open_issues", 0),
                stats.get("open_prs", 0),
            )
        else:
            log.error("❌ Evening report failed: %s", result.get("error"))
    except Exception as exc:
        log.exception("💥 Unexpected error in evening report job: %s", exc)


def run_daily_sales_report():
    """Called by APScheduler at 23:59 (11:59 PM) to post the daily sales report to Slack."""
    log.info("⏰ Scheduler: generating daily eCommerce sales report…")
    try:
        result = send_daily_sales_report_to_slack(triggered_by="scheduler (23:59)")
        if result.get("success"):
            report = result.get("report") or {}
            financials = report.get("financials") or {}
            orders = report.get("orders") or {}
            log.info(
                "✅ Daily sales report posted to Slack (%s) — %d orders · net revenue %.2f %s",
                result.get("slack", {}).get("channel", ""),
                orders.get("active_orders", 0),
                float(financials.get("net_revenue", 0.0)),
                report.get("currency", "USD"),
            )
        else:
            log.error("❌ Daily sales report failed: %s", result.get("error"))
    except Exception as exc:
        log.exception("💥 Unexpected error in daily sales report job: %s", exc)


def _add_sales_report_job(scheduler: BackgroundScheduler, tz: ZoneInfo) -> None:
    if not ENABLE_SALES_REPORT_SCHEDULER:
        log.info("⏸️  Sales report scheduler disabled (ENABLE_SALES_REPORT_SCHEDULER=false).")
        return

    scheduler.add_job(
        run_daily_sales_report,
        trigger=CronTrigger(
            hour=SALES_REPORT_HOUR,
            minute=SALES_REPORT_MINUTE,
            timezone=tz,
        ),
        id="daily_sales_report",
        name="Nightly eCommerce Daily Sales Report",
        replace_existing=True,
        misfire_grace_time=300,
    )
    log.info(
        "📊 Daily sales report scheduled at %02d:%02d (%s)",
        SALES_REPORT_HOUR,
        SALES_REPORT_MINUTE,
        TIMEZONE,
    )


def create_sales_report_scheduler() -> BackgroundScheduler:
    """Create a lightweight scheduler containing ONLY the nightly sales report job."""
    tz = ZoneInfo(TIMEZONE)
    scheduler = BackgroundScheduler(timezone=tz)
    _add_sales_report_job(scheduler, tz)
    return scheduler


# ── Scheduler Setup ───────────────────────────────────────────────────────────

def create_scheduler() -> BackgroundScheduler:
    """
    Build and return a configured BackgroundScheduler (not yet started).
    Call scheduler.start() and scheduler.shutdown() from main.py.
    """
    tz = ZoneInfo(TIMEZONE)

    scheduler = BackgroundScheduler(timezone=tz)

    # Morning job
    scheduler.add_job(
        run_morning_report,
        trigger=CronTrigger(
            hour=SCHEDULE_MORNING_HOUR,
            minute=SCHEDULE_MORNING_MINUTE,
            timezone=tz,
        ),
        id="morning_report",
        name="Morning Daily Report",
        replace_existing=True,
        misfire_grace_time=300,   # run if up to 5 min late
    )

    # Evening job
    scheduler.add_job(
        run_evening_report,
        trigger=CronTrigger(
            hour=SCHEDULE_EVENING_HOUR,
            minute=SCHEDULE_EVENING_MINUTE,
            timezone=tz,
        ),
        id="evening_report",
        name="Evening Daily Report",
        replace_existing=True,
        misfire_grace_time=300,
    )

    _add_sales_report_job(scheduler, tz)

    log.info(
        "📅 Scheduler configured — morning %02d:%02d · evening %02d:%02d · sales %02d:%02d (%s)",
        SCHEDULE_MORNING_HOUR, SCHEDULE_MORNING_MINUTE,
        SCHEDULE_EVENING_HOUR, SCHEDULE_EVENING_MINUTE,
        SALES_REPORT_HOUR, SALES_REPORT_MINUTE,
        TIMEZONE,
    )

    return scheduler
