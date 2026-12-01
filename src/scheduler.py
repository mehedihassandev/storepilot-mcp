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
    TIMEZONE,
    SCHEDULE_MORNING_HOUR, SCHEDULE_MORNING_MINUTE,
    SCHEDULE_EVENING_HOUR, SCHEDULE_EVENING_MINUTE,
)
from src.tools.report_builder import build_and_save_report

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

    log.info(
        "📅 Scheduler configured — morning %02d:%02d · evening %02d:%02d (%s)",
        SCHEDULE_MORNING_HOUR, SCHEDULE_MORNING_MINUTE,
        SCHEDULE_EVENING_HOUR, SCHEDULE_EVENING_MINUTE,
        TIMEZONE,
    )

    return scheduler
