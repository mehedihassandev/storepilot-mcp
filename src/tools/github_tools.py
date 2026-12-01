"""
github_tools.py — Read GitHub issues and pull requests via PyGithub.

All functions return plain Python dicts/lists so they can be
used by both the FastMCP tools and the report builder.
"""

from datetime import datetime, timezone, timedelta
from github import Github, GithubException
from src.config import GITHUB_TOKEN, GITHUB_REPOS

# ── Client (created once, reused) ────────────────────────────────────────────
_gh = Github(GITHUB_TOKEN)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _fmt_dt(dt: datetime | None) -> str:
    """Format a datetime to a readable string, handling None."""
    if dt is None:
        return "unknown"
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def _age(dt: datetime | None) -> str:
    """Return a human-readable age like '3 days ago'."""
    if dt is None:
        return "unknown"
    delta = datetime.now(timezone.utc) - dt.replace(tzinfo=timezone.utc)
    days = delta.days
    if days == 0:
        hours = delta.seconds // 3600
        return f"{hours}h ago" if hours > 0 else "just now"
    return f"{days}d ago"


# ── Public Functions ──────────────────────────────────────────────────────────

def get_issues(repo_name: str, state: str = "open") -> dict:
    """
    Fetch issues for a single repo.

    Args:
        repo_name: "owner/repo" format
        state:     "open", "closed", or "all"

    Returns:
        {
            "repo": str,
            "state": str,
            "issues": [
                {
                    "number": int,
                    "title": str,
                    "url": str,
                    "author": str,
                    "labels": [str],
                    "created_at": str,
                    "age": str,
                    "comments": int,
                    "assignees": [str],
                },
                ...
            ],
            "count": int,
            "error": str | None
        }
    """
    try:
        repo = _gh.get_repo(repo_name)
        raw_issues = repo.get_issues(state=state)

        issues = []
        for issue in raw_issues:
            # PyGithub returns PRs inside get_issues() — skip them
            if issue.pull_request:
                continue
            issues.append({
                "number":     issue.number,
                "title":      issue.title,
                "url":        issue.html_url,
                "author":     issue.user.login if issue.user else "unknown",
                "labels":     [lbl.name for lbl in issue.labels],
                "created_at": _fmt_dt(issue.created_at),
                "age":        _age(issue.created_at),
                "comments":   issue.comments,
                "assignees":  [a.login for a in issue.assignees],
            })

        return {
            "repo":   repo_name,
            "state":  state,
            "issues": issues,
            "count":  len(issues),
            "error":  None,
        }

    except GithubException as e:
        return {
            "repo":   repo_name,
            "state":  state,
            "issues": [],
            "count":  0,
            "error":  str(e),
        }


def get_pull_requests(repo_name: str, state: str = "open") -> dict:
    """
    Fetch pull requests for a single repo.

    Args:
        repo_name: "owner/repo" format
        state:     "open", "closed", or "all"

    Returns:
        {
            "repo": str,
            "state": str,
            "prs": [
                {
                    "number": int,
                    "title": str,
                    "url": str,
                    "author": str,
                    "base_branch": str,
                    "head_branch": str,
                    "created_at": str,
                    "age": str,
                    "draft": bool,
                    "review_count": int,
                    "approvals": int,
                    "labels": [str],
                },
                ...
            ],
            "count": int,
            "error": str | None
        }
    """
    try:
        repo = _gh.get_repo(repo_name)
        raw_prs = repo.get_pulls(state=state, sort="created", direction="desc")

        prs = []
        for pr in raw_prs:
            # Count approvals from reviews
            approvals = sum(
                1 for r in pr.get_reviews()
                if r.state == "APPROVED"
            )
            prs.append({
                "number":      pr.number,
                "title":       pr.title,
                "url":         pr.html_url,
                "author":      pr.user.login if pr.user else "unknown",
                "base_branch": pr.base.ref,
                "head_branch": pr.head.ref,
                "created_at":  _fmt_dt(pr.created_at),
                "age":         _age(pr.created_at),
                "draft":       pr.draft,
                "review_count": pr.get_reviews().totalCount,
                "approvals":   approvals,
                "labels":      [lbl.name for lbl in pr.labels],
            })

        return {
            "repo":  repo_name,
            "state": state,
            "prs":   prs,
            "count": len(prs),
            "error": None,
        }

    except GithubException as e:
        return {
            "repo":  repo_name,
            "state": state,
            "prs":   [],
            "count": 0,
            "error": str(e),
        }


def get_recent_activity(repo_name: str, hours_back: int = 24) -> dict:
    """
    Get commits, opened issues, and merged PRs from the last N hours.

    Returns:
        {
            "repo": str,
            "hours_back": int,
            "commits": [...],
            "new_issues": [...],
            "merged_prs": [...],
            "error": str | None
        }
    """
    since = datetime.now(timezone.utc) - timedelta(hours=hours_back)

    try:
        repo = _gh.get_repo(repo_name)

        # Recent commits on default branch
        commits = []
        for commit in repo.get_commits(since=since):
            commits.append({
                "sha":     commit.sha[:7],
                "message": commit.commit.message.split("\n")[0],  # first line only
                "author":  commit.commit.author.name if commit.commit.author else "unknown",
                "url":     commit.html_url,
                "date":    _fmt_dt(commit.commit.author.date if commit.commit.author else None),
            })

        # Recently opened issues
        new_issues = []
        for issue in repo.get_issues(state="open", since=since):
            if issue.pull_request:
                continue
            if issue.created_at and issue.created_at.replace(tzinfo=timezone.utc) >= since:
                new_issues.append({
                    "number": issue.number,
                    "title":  issue.title,
                    "url":    issue.html_url,
                    "author": issue.user.login if issue.user else "unknown",
                })

        # Recently merged PRs
        merged_prs = []
        for pr in repo.get_pulls(state="closed", sort="updated", direction="desc"):
            if pr.merged_at and pr.merged_at.replace(tzinfo=timezone.utc) >= since:
                merged_prs.append({
                    "number": pr.number,
                    "title":  pr.title,
                    "url":    pr.html_url,
                    "author": pr.user.login if pr.user else "unknown",
                    "merged_at": _fmt_dt(pr.merged_at),
                })
            elif pr.updated_at and pr.updated_at.replace(tzinfo=timezone.utc) < since:
                break  # PRs are sorted by updated desc — safe to stop

        return {
            "repo":       repo_name,
            "hours_back": hours_back,
            "commits":    commits,
            "new_issues": new_issues,
            "merged_prs": merged_prs,
            "error":      None,
        }

    except GithubException as e:
        return {
            "repo":       repo_name,
            "hours_back": hours_back,
            "commits":    [],
            "new_issues": [],
            "merged_prs": [],
            "error":      str(e),
        }


def get_all_repos_summary(state: str = "open") -> list[dict]:
    """
    Get issues + PRs for ALL configured repos at once.
    Returns a list of dicts, one per repo, each containing issues + prs keys.
    """
    summaries = []
    for repo_name in GITHUB_REPOS:
        issues_data = get_issues(repo_name, state=state)
        prs_data    = get_pull_requests(repo_name, state=state)
        summaries.append({
            "repo":        repo_name,
            "issues":      issues_data["issues"],
            "issues_count": issues_data["count"],
            "prs":         prs_data["prs"],
            "prs_count":   prs_data["count"],
            "error":       issues_data["error"] or prs_data["error"],
        })
    return summaries
