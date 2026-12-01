"""
obsidian_tools.py — Write and read Markdown files in an Obsidian vault.

We write directly to the filesystem (no plugin required).
Obsidian watches the folder and picks up changes instantly.
"""

import os
from datetime import date, datetime, timezone
from pathlib import Path
from src.config import OBSIDIAN_VAULT_PATH, OBSIDIAN_DAILY_FOLDER


# ── Helpers ───────────────────────────────────────────────────────────────────

def _reports_dir() -> Path:
    """Return (and create if needed) the daily reports folder in the vault."""
    folder = OBSIDIAN_VAULT_PATH / OBSIDIAN_DAILY_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _report_filename(report_date: date, period: str) -> str:
    """
    Build the filename for a report.
    period: "morning" | "evening" | "manual"
    Example: 2026-11-30-morning.md
    """
    return f"{report_date.isoformat()}-{period}.md"


# ── Public Functions ──────────────────────────────────────────────────────────

def write_report(content: str, period: str = "morning", report_date: date | None = None) -> dict:
    """
    Write a Markdown report to the Obsidian Daily Reports folder.

    Args:
        content:     Full Markdown string to write.
        period:      "morning", "evening", or "manual"
        report_date: Date for the report (defaults to today).

    Returns:
        {"path": str, "success": bool, "error": str | None}
    """
    if report_date is None:
        report_date = date.today()

    filename = _report_filename(report_date, period)
    full_path = _reports_dir() / filename

    try:
        full_path.write_text(content, encoding="utf-8")
        return {"path": str(full_path), "success": True, "error": None}
    except OSError as e:
        return {"path": str(full_path), "success": False, "error": str(e)}


def read_report(report_date: date | None = None, period: str = "morning") -> dict:
    """
    Read a previously written report from the vault.

    Args:
        report_date: Date to read (defaults to today).
        period:      "morning", "evening", or "manual"

    Returns:
        {"content": str | None, "path": str, "found": bool, "error": str | None}
    """
    if report_date is None:
        report_date = date.today()

    filename = _report_filename(report_date, period)
    full_path = _reports_dir() / filename

    if not full_path.exists():
        return {
            "content": None,
            "path":    str(full_path),
            "found":   False,
            "error":   f"Report not found: {filename}",
        }

    try:
        content = full_path.read_text(encoding="utf-8")
        return {"content": content, "path": str(full_path), "found": True, "error": None}
    except OSError as e:
        return {"content": None, "path": str(full_path), "found": False, "error": str(e)}


def list_reports(days_back: int = 7) -> list[dict]:
    """
    List all report files from the last N days.

    Returns:
        [{"filename": str, "path": str, "date": str, "period": str, "size_kb": float}, ...]
    """
    folder = _reports_dir()
    today = date.today()
    results = []

    for i in range(days_back):
        check_date = date.fromordinal(today.toordinal() - i)
        for period in ("morning", "evening", "manual"):
            filename = _report_filename(check_date, period)
            full_path = folder / filename
            if full_path.exists():
                size_kb = full_path.stat().st_size / 1024
                results.append({
                    "filename": filename,
                    "path":     str(full_path),
                    "date":     check_date.isoformat(),
                    "period":   period,
                    "size_kb":  round(size_kb, 2),
                })

    return results


def search_vault(query: str, max_results: int = 10) -> list[dict]:
    """
    Simple full-text search across all Markdown files in the vault.
    Case-insensitive substring match.

    Returns:
        [{"file": str, "relative_path": str, "matches": [str], "match_count": int}, ...]
    """
    if not OBSIDIAN_VAULT_PATH.exists():
        return []

    query_lower = query.lower()
    results = []

    for md_file in OBSIDIAN_VAULT_PATH.rglob("*.md"):
        try:
            text = md_file.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        if query_lower not in text.lower():
            continue

        # Collect matching lines (up to 5 per file)
        matching_lines = [
            line.strip()
            for line in text.splitlines()
            if query_lower in line.lower()
        ][:5]

        rel_path = str(md_file.relative_to(OBSIDIAN_VAULT_PATH))
        results.append({
            "file":          md_file.name,
            "relative_path": rel_path,
            "matches":       matching_lines,
            "match_count":   len(matching_lines),
        })

        if len(results) >= max_results:
            break

    return results


def vault_stats() -> dict:
    """Return basic stats about the vault (file count, report count)."""
    if not OBSIDIAN_VAULT_PATH.exists():
        return {"error": f"Vault path not found: {OBSIDIAN_VAULT_PATH}"}

    all_md   = list(OBSIDIAN_VAULT_PATH.rglob("*.md"))
    reports  = list(_reports_dir().glob("*.md"))

    return {
        "vault_path":    str(OBSIDIAN_VAULT_PATH),
        "total_notes":   len(all_md),
        "total_reports": len(reports),
        "reports_folder": str(_reports_dir()),
    }
