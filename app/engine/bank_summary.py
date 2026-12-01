"""Numbers shown to a bank on its dashboard. Pure functions.

Only counts and timings about the bank's own files. Nothing about applicants.
"""
from datetime import timezone

from app.engine import statuses as S

STALE_DAYS = 7   # an open file with no update for this long is flagged "needs a response"


def _aware(dt):
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def days_between(a, b):
    a, b = _aware(a), _aware(b)
    if a is None or b is None:
        return None
    return max(0, (b - a).days)


def is_open(status):
    return status not in S.TERMINAL and status not in (S.RECEIVED, S.PREQUALIFIED)


def needs_response(status, updated_at, now):
    """Open with the bank and quiet for a week or more."""
    if not is_open(status):
        return False
    days = days_between(updated_at, now)
    return days is not None and days >= STALE_DAYS


def summarize_files(files, now):
    """files: dicts with status, submitted_at, funded_at, updated_at. Returns the dashboard tiles."""
    funded = [f for f in files if f["status"] == S.FUNDED]
    declined = [f for f in files if f["status"] == S.DECLINED]
    to_fund = [d for d in (days_between(f.get("submitted_at"), f.get("funded_at")) for f in funded) if d is not None]
    return {
        "total": len(files),
        "open": sum(1 for f in files if is_open(f["status"])),
        "funded": len(funded),
        "declined": len(declined),
        "needs_response": sum(1 for f in files if needs_response(f["status"], f.get("updated_at"), now)),
        "avg_days_to_fund": round(sum(to_fund) / len(to_fund)) if to_fund else None,
    }
