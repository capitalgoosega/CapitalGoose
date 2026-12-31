"""
The numbers that answer "why use Capital Goose instead of going to my bank?": how often lenders say yes
to our files, how fast they decide, and how many applicants got funded only because we kept going after
a no. Applicant-level (one applicant = one chain of referrals, one per lender tried).

Live partners only (Capital Goose Direct is live); sandbox practice data never counts. Files whose
business name starts with "TEST" are left out, so QA runs don't skew the numbers.
"""
from statistics import median

from app.engine import statuses as S

# Don't publish percentages until this many applicants have a lender decision.
PUBLISH_MIN_DECIDED = 20
LENDER_SOURCES = {"lender", "admin"}
YES = {S.APPROVED, S.CLOSING, S.FUNDED}


def _days(a, b):
    if a is None or b is None:
        return None
    if a.tzinfo is None and b.tzinfo is not None:
        a = a.replace(tzinfo=b.tzinfo)
    if b.tzinfo is None and a.tzinfo is not None:
        b = b.replace(tzinfo=a.tzinfo)
    return max((b - a).total_seconds() / 86400.0, 0.0)


def _med(values):
    values = [v for v in values if v is not None]
    return round(median(values), 1) if values else None


def summarize(chains):
    """
    chains: one list per applicant, each a list of (referral, events) oldest first, where events are that
    referral's StatusEvents oldest first (objects with .status, .source, .created_at).
    """
    n = len(chains)
    matched = sent = confirmed = decided = approved = funded = funded_after_no = 0
    first_response, decision, to_funded = [], [], []
    lenders_tried = []
    for chain in chains:
        refs = [r for r, _ in chain]
        all_events = [(r, e) for r, evs in chain for e in evs]
        statuses = {e.status for _, e in all_events}
        if statuses & {S.PREQUALIFIED} or any(r.lender_name for r in refs):
            matched += 1
        submitted = [r.submitted_at for r in refs if r.submitted_at]
        if not submitted:
            continue
        sent += 1
        lenders_tried.append(sum(1 for r in refs if r.submitted_at))
        start = min(submitted)
        responses = [e for _, e in all_events
                     if e.status in (S.LENDER_RECEIVED, S.APPROVED, S.CLOSING, S.FUNDED)
                     or (e.status == S.DECLINED and e.source in LENDER_SOURCES)]
        if responses:
            confirmed += 1
            first_response.append(_days(start, min(e.created_at for e in responses)))
        yes = [e for _, e in all_events if e.status in YES]
        no = [e for _, e in all_events if e.status == S.DECLINED and e.source in LENDER_SOURCES]
        if yes or no:
            decided += 1
            first_decision = min(e.created_at for e in yes + no)
            decision.append(_days(start, first_decision))
        if yes:
            approved += 1
        f = [e for _, e in all_events if e.status == S.FUNDED]
        if f:
            funded += 1
            to_funded.append(_days(start, min(e.created_at for e in f)))
            if no:
                funded_after_no += 1

    rate = lambda a, b: round(a / b, 3) if b else None  # noqa: E731
    return {
        "applicants_checked": n,
        "matched": matched,
        "files_sent_to_a_lender": sent,
        "lender_confirmed_receipt": confirmed,
        "lender_decided": decided,
        "approved": approved,
        "funded": funded,
        "funded_after_an_earlier_no": funded_after_no,
        "match_rate": rate(matched, n),
        "approval_rate_of_decided": rate(approved, decided),
        "funded_rate_of_sent": rate(funded, sent),
        "median_days_to_first_lender_response": _med(first_response),
        "median_days_to_decision": _med(decision),
        "median_days_to_funded": _med(to_funded),
        "average_lenders_tried": round(sum(lenders_tried) / len(lenders_tried), 2) if lenders_tried else None,
        "ready_to_publish": decided >= PUBLISH_MIN_DECIDED,
        "note": (None if decided >= PUBLISH_MIN_DECIDED else
                 f"{decided} applicants have a lender decision so far. Wait for about {PUBLISH_MIN_DECIDED} "
                 "before quoting these numbers publicly."),
    }


def collect(db, include_sandbox=False):
    from app.engine.applicant_service import chain as chain_of
    from app.models.partner import Partner, Referral, StatusEvent
    q = db.query(Referral)
    if not include_sandbox:
        q = q.join(Partner, Partner.id == Referral.partner_id).filter(Partner.mode == "live")
    roots = [r for r in q.filter(Referral.parent_referral_id.is_(None)).all()
             if not (r.business_name or "").upper().startswith("TEST")]
    chains = []
    for root in roots:
        refs = chain_of(db, root)
        chains.append([(r, db.query(StatusEvent).filter(StatusEvent.referral_id == r.id)
                        .order_by(StatusEvent.id).all()) for r in refs])
    return summarize(chains)
