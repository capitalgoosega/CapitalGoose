"""
When to nudge. Pure functions, no database.

Lender: a nudge one business day after submission if they haven't confirmed they received the file,
then a weekly status reminder while the file is still open (up to 8 weeks).
Borrower: a check-in at 30, 60 and 90 days after submission.
Unfinished documents: a reminder one day after the match and again on day three, while the file
hasn't been sent yet (direct applicants only).

Only the CURRENT window is ever sent. If the app was down for a month, we do
not send a burst of old reminders when it comes back.
"""
from datetime import timedelta

from app.engine import statuses as S

ACTIVE = {S.SUBMITTED, S.LENDER_RECEIVED, S.APPROVED, S.CLOSING}
MAX_LENDER_WEEKS = 8
BORROWER_DAYS = (30, 60, 90)
BORROWER_GRACE_DAYS = 14
BORROWER_ANSWERS = {
    "funded": "Yes, I received the funds",
    "waiting": "Still waiting to hear back",
    "other_option": "I went with another option",
    "not_needed": "I no longer need the loan",
}


LENDER_FIRST_NUDGE = "lender_d1"


def next_business_day(dt):
    """The same time one business day later (Friday -> Monday)."""
    out = dt + timedelta(days=1)
    while out.weekday() >= 5:      # Saturday, Sunday
        out += timedelta(days=1)
    return out


def lender_kind(week: int) -> str:
    return f"lender_w{week}"


def borrower_kind(days: int) -> str:
    return f"borrower_{days}"


def due_followups(now, submitted_at, status, sent_kinds):
    """Returns the follow-up kinds to send right now, in order."""
    if submitted_at is None or status not in ACTIVE:
        return []
    sent = set(sent_kinds)
    due = []

    age = now - submitted_at
    # Not yet confirmed as received: nudge after one business day (until the weekly reminders start).
    if (status == S.SUBMITTED and next_business_day(submitted_at) <= now < submitted_at + timedelta(days=7)
            and LENDER_FIRST_NUDGE not in sent):
        due.append(LENDER_FIRST_NUDGE)
    week = int(age.total_seconds() // (7 * 86400))     # completed weeks since submission
    if 1 <= week <= MAX_LENDER_WEEKS and lender_kind(week) not in sent:
        due.append(lender_kind(week))

    for d in BORROWER_DAYS:
        start = submitted_at + timedelta(days=d)
        if start <= now < start + timedelta(days=BORROWER_GRACE_DAYS) and borrower_kind(d) not in sent:
            due.append(borrower_kind(d))
    return due


# (kind, starts this many days after the match, window ends this many days after the match)
DOC_REMINDERS = (("docs_d1", 1, 3), ("docs_d3", 3, 7))


def due_doc_reminder(now, matched_at, status, sent_kinds):
    """The unfinished-documents reminder to send now, if any. Only the current window; never a backlog."""
    if matched_at is None or status != S.PREQUALIFIED:
        return None
    age_days = (now - matched_at).total_seconds() / 86400
    sent = set(sent_kinds)
    for kind, start, end in DOC_REMINDERS:
        if start <= age_days < end and kind not in sent:
            return kind
    return None

