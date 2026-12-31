"""
A plan for applicants no lender fits yet: what would change the answer, and when to check again.

Built from the closest lender in the network (the one with the fewest unmet requirements), so every
step is something that would actually move this applicant toward a yes. Shown only to Capital Goose's
own (direct) applicants; partners keep seeing the general blockers from reasons.py, without lender
thresholds.
"""
import json
from datetime import date, timedelta

DEFAULT_RECHECK_DAYS = 90

CREDIT_TIPS = ("Paying credit card balances down below 30% of their limits, paying every bill on time and "
               "disputing any mistakes on your report usually helps most. You can get your reports free at "
               "annualcreditreport.com.")


def _money(n):
    return f"${int(round(n)):,}"


def _add_months(d, months):
    y, m = divmod(d.month - 1 + months, 12)
    return date(d.year + y, m + 1, 1)


def _closest(results, lenders):
    """results: LenderEligibilityResult rows. Returns (lender, unmet_checks) with the fewest unmet requirements."""
    best = None
    for r in results:
        lender = lenders.get(r.lender_id)
        if lender is None:
            continue
        checks = json.loads(r.details or "[]")
        unmet = [c for c in checks if c["status"] != "pass" and c["criterion"] != "pfs"]
        # Fewest unmet; then prefer lenders whose misses are about the business (fixable) over geography.
        key = (len(unmet), any(c["criterion"] == "geography" for c in unmet), lender.name)
        if best is None or key < best[0]:
            best = (key, lender, unmet)
    return (best[1], best[2]) if best else (None, [])


def build_plan(results, lenders, fin, loan_amount, state, today=None):
    """
    results: LenderEligibilityResult rows for the application; lenders: {id: BankProfile};
    fin: ApplicationFinancials-like object (or None). Returns
    {"steps": [{"title", "detail"}], "recheck_on": date, "closest_unmet": int} or None if nothing to plan.
    """
    today = today or date.today()
    lender, unmet = _closest(results, lenders)
    if lender is None:
        return None
    steps = []
    recheck = today + timedelta(days=DEFAULT_RECHECK_DAYS)
    g = lambda name: getattr(fin, name, None) if fin is not None else None  # noqa: E731

    for c in unmet:
        crit, status = c["criterion"], c["status"]
        if status == "unknown" and crit != "geography":
            steps.append({"title": "Fill in everything", "detail": "We were missing some numbers, so we couldn't check "
                          "every requirement. Checking again with every field filled in could change the result."})
            continue
        if crit == "credit_score":
            steps.append({"title": f"Raise your credit score to about {lender.min_credit_score} or higher",
                          "detail": CREDIT_TIPS})
        elif crit == "geography":
            steps.append({"title": "We're adding lenders in your state",
                          "detail": f"No lender in our network serves {state or 'your state'} yet. Ask us to remind "
                                    "you and we'll check again for you later."})
        elif crit == "years_in_business":
            need = lender.years_in_business_required or 0
            have = g("years_in_business") or 0
            months = max(1, int(round((need - have) * 12)))
            when = _add_months(today, months)
            recheck = max(recheck, when)
            steps.append({"title": f"Reach {need:g} years in business (around {when.strftime('%B %Y')})",
                          "detail": "Most lenders in our network want at least this much history. Keep your books and "
                                    "bank statements tidy in the meantime; it makes the file stronger."})
        elif crit == "annual_revenue":
            target = lender.min_annual_revenue or 0
            have = g("annual_revenue") or 0
            steps.append({"title": f"Grow yearly revenue to about {_money(target)}",
                          "detail": f"That's about {_money(max(target - have, 0))} more per year than you reported."})
        elif crit == "dscr":
            need = lender.min_dscr or 0
            noi, debt = g("annual_net_operating_income"), g("annual_debt_payments")
            if noi is not None and noi <= 0:
                steps.append({"title": "Show a yearly profit before loan payments",
                              "detail": "Lenders need to see that the business earns more than it spends before "
                                        "loan payments and taxes."})
            elif noi is not None and debt:
                more_income = max(need * debt - noi, 0)
                less_debt = max(debt - noi / need, 0) if need else 0
                steps.append({"title": "Free up more cash flow for loan payments",
                              "detail": f"Lenders want your yearly profit before loan payments to be at least {need:g} "
                                        f"times your yearly debt payments. Raising it by about {_money(more_income)} "
                                        f"or lowering yearly debt payments by about {_money(less_debt)} would get you "
                                        "there."})
        elif crit == "loan_amount":
            lo, hi = lender.min_loan_amount, lender.max_loan_amount
            if lo and hi:
                rng = f"between {_money(lo)} and {_money(hi)}"
            elif lo:
                rng = f"at least {_money(lo)}"
            else:
                rng = f"up to {_money(hi)}"
            steps.append({"title": f"Try asking for {rng}",
                          "detail": f"You asked for {_money(loan_amount or 0)}. A request in this range fits a lender "
                                    "in our network, if the rest of your file does."})
    if not steps:
        return None
    # Collapse duplicate "fill in" steps.
    seen, uniq = set(), []
    for s in steps:
        if s["title"] not in seen:
            seen.add(s["title"])
            uniq.append(s)
    return {"steps": uniq, "recheck_on": recheck, "closest_unmet": len(unmet)}


def plan_for(db, referral):
    from app.models.application import Application
    from app.models.application_financials import ApplicationFinancials
    from app.models.bank_profile import BankProfile
    from app.models.eligibility_result import LenderEligibilityResult
    app_row = db.query(Application).filter(Application.id == referral.application_id).first()
    results = db.query(LenderEligibilityResult).filter(
        LenderEligibilityResult.application_id == referral.application_id).all()
    if not app_row or not results:
        return None
    ids = [r.lender_id for r in results if r.lender_id]
    lenders = {b.id: b for b in db.query(BankProfile).filter(BankProfile.id.in_(ids)).all()}
    fin = db.query(ApplicationFinancials).filter(ApplicationFinancials.application_id == app_row.id).first()
    return build_plan(results, lenders, fin, app_row.loan_amount, referral.business_state)
