import logging
import re

from fastapi import FastAPI


# The Cognito webhook authenticates with ?key=<secret> in its URL, and uvicorn's
# access log prints full URLs. Mask that value so the secret never reaches the logs.
_SECRET_QUERY = re.compile(r"((?:^|[?&])(?:key|token)=)[^&\s]+", re.IGNORECASE)


class _RedactSecretQueryParams(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _SECRET_QUERY.sub(r"\1[redacted]", a) if isinstance(a, str) else a
                for a in record.args
            )
        return True


logging.getLogger("uvicorn.access").addFilter(_RedactSecretQueryParams())

from app.api.routes import router

from app.db.session import Base, engine, SessionLocal
from app.models.bank_profile import BankProfile
from app.models.bank_user import BankUser  # noqa: F401  (makes sure the table gets created)
from app.models import partner as _partner_models  # noqa: F401  (partners, referrals, consents, status events, webhooks)


# Schema changes are Alembic migrations in migrations/versions. A brand-new database
# (local SQLite or a fresh Postgres) is built from the models and marked up to date;
# an existing one runs whatever migrations it hasn't had yet, each exactly once.
from app.db.migrate import run_migrations
run_migrations()


# Starting lender data, from the Banking Partner Requirements sheet and
# Karon's follow-up answers. The seed only ADDS missing lenders and fills
# blank fields. It never overwrites a value already set, so edits made
# through /admin/lenders survive redeploys.
#
# allowed_states: "ALL" = nationwide, "MN" or "GA,FL" = those states,
# None = unknown (never matches until filled in).
SEED_LENDERS = [
    dict(
        name="AFN (Advance Financial)",
        min_loan_amount=10000, max_loan_amount=5000000,   # per Kenny via Karon, Dec 2026
        contact_email="eberry@afnllc.com",
        min_credit_score=650, max_credit_score=850,
        allowed_states="ALL", geography_status="confirmed",
        verified=True,
        cash_flow_requirement="$100K revenue min, $200K preferred",
        min_dscr=None, min_annual_revenue=100000,
        years_in_business_required=2, pfs_required=True, active=True,
    ),
    dict(
        name="Celtic Bank",
        min_loan_amount=50000, max_loan_amount=5000000,   # per Kenny via Karon, Dec 2026
        contact_email="BSmith@celticbank.com",
        min_credit_score=680, max_credit_score=850,
        allowed_states="ALL", geography_status="confirmed",
        verified=True,
        cash_flow_requirement="DSCR 1.20x", min_dscr=1.20, min_annual_revenue=None,
        years_in_business_required=2, pfs_required=True, active=True,
    ),
    dict(
        # Enabled Dec 2026, but contact email and geography are still pending, so it can't
        # match until both are filled in through PATCH /admin/lenders/{id}.
        name="KeyBank",
        contact_email=None,
        min_credit_score=680, max_credit_score=850,
        allowed_states=None, geography_status="needs_clarification",
        verified=True,
        cash_flow_requirement="DSCR 1.15x", min_dscr=1.15, min_annual_revenue=None,
        years_in_business_required=2, pfs_required=True, active=True,
    ),
    dict(
        # Enabled Dec 2026, but contact email and geography are still pending, so it can't
        # match until both are filled in through PATCH /admin/lenders/{id}.
        name="TD Bank",
        contact_email=None,
        min_credit_score=680, max_credit_score=850,
        allowed_states=None, geography_status="needs_clarification",
        verified=True,
        cash_flow_requirement="DSCR 1.15x", min_dscr=1.15, min_annual_revenue=None,
        years_in_business_required=2, pfs_required=True, active=True,
    ),
    dict(
        # Minnesota only for now, per Karon.
        name="Scale Bank",
        # Loan limits: Kenny is not sure yet. Left blank, so no limit is enforced.
        contact_email="ann.franklin@scale.bank",
        min_credit_score=680, max_credit_score=850,
        allowed_states="MN", geography_status="provisional",
        verified=True,
        cash_flow_requirement="DSCR 1.25x", min_dscr=1.25, min_annual_revenue=None,
        years_in_business_required=2, pfs_required=True, active=True,
    ),
    dict(
        name="United Midwest",
        min_loan_amount=20000, max_loan_amount=150000,   # per Kenny via Karon, Dec 2026
        contact_email="loanservicing@umwsb.com",
        min_credit_score=680, max_credit_score=850,
        allowed_states="ALL", geography_status="confirmed",
        verified=True,
        cash_flow_requirement="DSCR 1.20x", min_dscr=1.20, min_annual_revenue=None,
        years_in_business_required=2, pfs_required=True, active=True,
    ),
    dict(
        name="South State Bank",
        min_loan_amount=20000, max_loan_amount=500000,   # per Kenny via Karon, Dec 2026
        contact_email="ddwarika@southstatebank.com",
        min_credit_score=680, max_credit_score=850,
        allowed_states="GA", geography_status="confirmed",
        verified=True,
        cash_flow_requirement="DSCR 1.25x", min_dscr=1.25, min_annual_revenue=None,
        years_in_business_required=2, pfs_required=True, active=True,
    ),
    dict(
        # The sheet only says "South East". This state list is an assumption
        # and needs confirming. Edit it with PATCH /admin/lenders/{id}.
        name="HTB",
        min_loan_amount=20000, max_loan_amount=500000,   # per Kenny via Karon, Dec 2026
        contact_email="brian.moon@htb.com",
        min_credit_score=680, max_credit_score=850,
        allowed_states="AL,FL,GA,KY,MS,NC,SC,TN,VA,WV", geography_status="provisional",
        verified=True,
        cash_flow_requirement="DSCR 1.25x", min_dscr=1.25, min_annual_revenue=None,
        years_in_business_required=2, pfs_required=True, active=True,
    ),
]


# Each lender's document list (see app/engine/lender_documents.py). Like everything in the seed,
# it only fills a blank value, so a list changed through /admin/lenders is never overwritten.
import json as _json
from app.engine.lender_documents import LENDER_DOC_LISTS
for _seed in SEED_LENDERS:
    if _seed["name"] in LENDER_DOC_LISTS:
        _seed["required_doc_types"] = _json.dumps(LENDER_DOC_LISTS[_seed["name"]])


def seed_lenders():
    db = SessionLocal()
    try:
        for seed in SEED_LENDERS:
            lender = db.query(BankProfile).filter(BankProfile.name == seed["name"]).first()
            if lender is None:
                db.add(BankProfile(**seed))
                continue
            for field, value in seed.items():
                if field != "name" and value is not None and getattr(lender, field) is None:
                    setattr(lender, field, value)
        db.commit()
    finally:
        db.close()


seed_lenders()

from app.core.readiness import log_readiness
_db = SessionLocal()
try:
    log_readiness(_db)
finally:
    _db.close()


app = FastAPI(
    title="Capitol Goose Fintech API",
    version="1.0.0"
)


# Request limits and basic security headers for every route (see app/core/request_guard.py)
from app.core.request_guard import RequestGuard
app.add_middleware(RequestGuard)

app.include_router(router)

# Delivers queued partner webhooks (with retries). Set DISABLE_WEBHOOK_WORKER=1 to turn off.
from app.engine.webhook_service import start_worker
start_worker(SessionLocal)

# Weekly lender reminders and 30/60/90-day borrower check-ins. Set DISABLE_FOLLOWUPS=1 to turn off.
from app.engine.followup_service import start_worker as start_followup_worker
start_followup_worker(SessionLocal)


@app.get("/")
def root():
    return {
        "message": "Capitol Goose Programmatic Underwriting API Running"
    }


# ---- TEST COPY ONLY: the outbox of emails that would have been sent -------------------------------
from html import escape as _esc
from fastapi.responses import HTMLResponse as _HTML
from app.services.email_service import TEST_OUTBOX as _OUTBOX


@app.get("/test-outbox", response_class=_HTML, include_in_schema=False)
def _test_outbox():
    rows = []
    for m in reversed(_OUTBOX):
        body = m["body"] if m["html"] else "<pre style='white-space:pre-wrap;font:14px system-ui'>" + _esc(m["body"]) + "</pre>"
        rows.append(f"<div style='border:1px solid #cbd5e1;border-radius:10px;padding:10px 14px;margin:10px 0'>"
                    f"<div style='color:#64748b;font-size:13px'>{_esc(m['at'])} &middot; to <b>{_esc(m['to'])}</b></div>"
                    f"<div style='font-weight:700;margin:4px 0'>{_esc(m['subject'])}</div>{body}</div>")
    return ("<!doctype html><meta name=viewport content='width=device-width'><meta http-equiv=refresh content=10>"
            "<body style='font-family:system-ui;max-width:640px;margin:0 auto;padding:16px'>"
            "<h2>Test outbox</h2><p style='color:#64748b'>Test copy: these emails were NOT sent. Refreshes every 10 seconds.</p>"
            + ("".join(rows) or "<p>No emails yet.</p>") + "</body>")


# TEST COPY ONLY: list the fill-in fields of the official SBA forms, to map pre-fill data.
@app.get("/test-sba-fields", include_in_schema=False)
def _test_sba_fields(form: str = "1919"):
    import io, json, urllib.request
    from fastapi.responses import PlainTextResponse
    from pypdf import PdfReader
    urls = {"1919": "https://cdn.www.sba.gov/app/uploads/2025/03/23230955/2025.02.27%20Form%201919%20-%20Updates%20%28FINAL%29_03-12-2025%20%281%29.pdf?download=1",
            "413": "https://cdn.www.sba.gov/app/uploads/2025/02/23230710/SBAForm413.pdf?download=1"}
    req = urllib.request.Request(urls[form], headers={"User-Agent": "Mozilla/5.0 CapitalGoose"})
    data = urllib.request.urlopen(req, timeout=30).read()
    r = PdfReader(io.BytesIO(data))
    lines = [f"bytes={len(data)} pages={len(r.pages)} encrypted={r.is_encrypted} xfa={'/XFA' in (r.trailer['/Root'].get('/AcroForm') or {})}"]
    for pi, page in enumerate(r.pages):
        for a in page.get("/Annots") or []:
            a = a.get_object()
            if a.get("/Subtype") != "/Widget":
                continue
            name = a.get("/T"); parent = a.get("/Parent")
            full = str(name) if name else ""
            p = parent
            while p is not None:
                po = p.get_object()
                if po.get("/T"):
                    full = f"{po.get('/T')}.{full}" if full else str(po.get("/T"))
                p = po.get("/Parent")
            ft = a.get("/FT") or (parent.get_object().get("/FT") if parent else None)
            tu = a.get("/TU") or (parent.get_object().get("/TU") if parent else None)
            states = list((a.get("/AP") or {}).get("/N", {}).keys()) if ft == "/Btn" else ""
            rect = [round(float(x)) for x in a.get("/Rect", [])]
            lines.append(f"p{pi+1} {ft} | {full} | tip={tu} | {states} | {rect}")
    return PlainTextResponse("\n".join(lines))
