"""
The one-page summary a lender sees first: enough to decide in a couple of minutes whether to pursue
the file, without asking for the basics. Business-level facts and the request only; the applicant's
personal details and documents stay in the secure portal.
"""
import json

from app.engine.credit_bands import BANDS, BAND_LABELS
from app.engine.direct import INDUSTRIES
from app.engine.documents import DOC_TYPES


def _credit_label(score, basis):
    if score is None:
        return None
    if basis == "self_reported":
        for band, low in BANDS.items():
            if low == score:
                return f"{BAND_LABELS[band]} (self-reported, not verified)"
    return str(score)


def _years(v):
    if v is None:
        return None
    return int(v) if float(v).is_integer() else round(float(v), 1)


def _loan_type_label(key):
    from app.engine.loan_types import LOAN_TYPES
    for t in LOAN_TYPES:
        if t["key"] == key:
            return t.get("label") or t.get("name") or key
    return (key or "").replace("_", " ").title() or None


def build(db, referral):
    from app.engine import applicant_service as AS
    from app.engine.handoff_service import document_summary
    from app.models.application import Application
    from app.models.application_financials import ApplicationFinancials

    app_row = db.query(Application).filter(Application.id == referral.application_id).first()
    fin = db.query(ApplicationFinancials).filter(ApplicationFinancials.application_id == referral.application_id).first()
    pre = json.loads(referral.prequal_json or "{}")
    docs = document_summary(db, referral)
    industries = dict(INDUSTRIES)
    debt = fin.annual_debt_payments if fin else None
    noi = fin.annual_net_operating_income if fin else None
    return {
        "reference": referral.public_id,
        "request": {
            "amount": app_row.loan_amount if app_row else None,
            "loan_type": _loan_type_label(app_row.loan_type) if app_row else None,
        },
        "business": {
            "name": referral.business_name,
            "state": referral.business_state,
            "industry": industries.get(referral.industry, referral.industry),
            "years_in_business": _years(fin.years_in_business) if fin else None,
        },
        "financials": {
            "annual_revenue": fin.annual_revenue if fin else None,
            "annual_net_operating_income": noi,
            "annual_debt_payments": debt,
            # Existing debt coverage: income divided by existing debt payments (before the new loan).
            "existing_debt_coverage": round(noi / debt, 2) if noi and debt else None,
            "source": "Provided by the applicant",
        },
        "credit": _credit_label(app_row.credit_score if app_row else None, pre.get("credit_basis")),
        "why_matched": [m for m in (r.get("message", str(r)) if isinstance(r, dict) else str(r)
                                    for r in pre.get("reasons", [])) if "will be required" not in m],
        "documents": [{"type": t, "label": DOC_TYPES.get(t, t), "received": t not in docs["missing"]}
                      for t in docs["required"]],
        "open_requests": len(AS.open_requests(db, referral)) if AS.applies_to(db, referral) else 0,
    }


def _money(v):
    return f"${v:,.0f}" if isinstance(v, (int, float)) else "Not provided"


def html(summary, escape):
    """The summary as an HTML block for the lender status page."""
    s = summary
    rows = [
        ("Request", f"{_money(s['request']['amount'])} &middot; {escape(s['request']['loan_type'] or 'Not specified')}"),
        ("Business", " &middot; ".join(escape(str(x)) for x in (s["business"]["name"], s["business"]["industry"],
                                                                  s["business"]["state"]) if x)),
        ("Time in business", f"{s['business']['years_in_business']} years" if s["business"]["years_in_business"] is not None
         else "Not provided"),
        ("Annual revenue", _money(s["financials"]["annual_revenue"])),
        ("Net operating income", _money(s["financials"]["annual_net_operating_income"])),
        ("Existing debt payments", _money(s["financials"]["annual_debt_payments"]) + " / year"),
        ("Existing debt coverage", f"{s['financials']['existing_debt_coverage']}x" if s["financials"]["existing_debt_coverage"]
         else "No existing debt" if not s["financials"]["annual_debt_payments"] else "Not available"),
        ("Credit", escape(s["credit"] or "Not provided")),
    ]
    table = "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in rows)
    why = "".join(f"<li>{escape(r)}</li>" for r in s["why_matched"])
    docs = "".join(f"<li>{'&#10003;' if d['received'] else '&#9675;'} {escape(d['label'])}</li>" for d in s["documents"])
    received = sum(1 for d in s["documents"] if d["received"])
    return (
        "<div class='sum'><h3>File summary</h3>"
        f"<table>{table}</table>"
        "<p class='muted'>Financial figures are provided by the applicant. Personal details and documents are in "
        "the secure portal (use the access code from your first email).</p>"
        + (f"<h4>Why it matched your criteria</h4><ul>{why}</ul>" if why else "")
        + f"<h4>Documents ({received} of {len(s['documents'])} received)</h4><ul class='docs'>{docs}</ul></div>"
    )
