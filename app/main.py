import logging
import re

from fastapi import FastAPI
from sqlalchemy import text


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


# One-time additive migrations. Safe to run on every startup.
with engine.connect() as conn:
    conn.execute(text("ALTER TABLE IF EXISTS document_access_grants ADD COLUMN IF NOT EXISTS bank_profile_id INTEGER"))
    conn.execute(text("ALTER TABLE IF EXISTS document_blobs ADD COLUMN IF NOT EXISTS doc_type VARCHAR"))
    conn.execute(text("ALTER TABLE IF EXISTS referral_status_events ADD COLUMN IF NOT EXISTS reason_code VARCHAR"))

    conn.execute(text("ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS allowed_states VARCHAR"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS geography_status VARCHAR"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS min_dscr DOUBLE PRECISION"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS min_annual_revenue INTEGER"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS min_loan_amount INTEGER"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS max_loan_amount INTEGER"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_profiles DROP COLUMN IF EXISTS geographic_scope"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS rm_name VARCHAR"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS rm_email VARCHAR"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_profiles ADD COLUMN IF NOT EXISTS rm_phone VARCHAR"))

    conn.execute(text("ALTER TABLE IF EXISTS bank_users ALTER COLUMN password_hash DROP NOT NULL"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS status VARCHAR"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS invite_token_hash VARCHAR"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS invite_expires_at TIMESTAMP WITH TIME ZONE"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS mfa_secret_enc VARCHAR"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS mfa_enabled BOOLEAN DEFAULT FALSE"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS mfa_last_step INTEGER"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS failed_attempts INTEGER DEFAULT 0"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS locked_until TIMESTAMP WITH TIME ZONE"))
    conn.execute(text("ALTER TABLE IF EXISTS bank_users ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMP WITH TIME ZONE"))

    # NEW: audit log can now hold refused attempts
    conn.execute(text("ALTER TABLE IF EXISTS document_access_log ALTER COLUMN application_id DROP NOT NULL"))
    conn.execute(text("ALTER TABLE IF EXISTS document_access_log ADD COLUMN IF NOT EXISTS outcome VARCHAR"))
    conn.execute(text("ALTER TABLE IF EXISTS document_access_log ADD COLUMN IF NOT EXISTS reason VARCHAR"))
    conn.execute(text("ALTER TABLE IF EXISTS document_access_log ADD COLUMN IF NOT EXISTS code_hint VARCHAR"))
    conn.commit()

Base.metadata.create_all(bind=engine)

# One-time cleanup: remove the old shared-password logins (they have no
# status). Banks now get in through invitations only.
with engine.connect() as conn:
    conn.execute(text("DELETE FROM bank_users WHERE status IS NULL"))
    conn.commit()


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
        verified=False,
        cash_flow_requirement="DSCR 1.20x", min_dscr=1.20, min_annual_revenue=None,
        years_in_business_required=2, pfs_required=True, active=True,
    ),
    dict(
        # Contact email and geography both pending clarification. Inactive.
        name="KeyBank",
        contact_email=None,
        min_credit_score=680, max_credit_score=850,
        allowed_states=None, geography_status="needs_clarification",
        verified=False,
        cash_flow_requirement="DSCR 1.15x", min_dscr=1.15, min_annual_revenue=None,
        years_in_business_required=2, pfs_required=True, active=False,
    ),
    dict(
        # Contact email and geography both pending clarification. Inactive.
        name="TD Bank",
        contact_email=None,
        min_credit_score=680, max_credit_score=850,
        allowed_states=None, geography_status="needs_clarification",
        verified=False,
        cash_flow_requirement="DSCR 1.15x", min_dscr=1.15, min_annual_revenue=None,
        years_in_business_required=2, pfs_required=True, active=False,
    ),
    dict(
        # Minnesota only for now, per Karon.
        name="Scale Bank",
        # Loan limits: Kenny is not sure yet. Left blank, so no limit is enforced.
        contact_email="ann.franklin@scale.bank",
        min_credit_score=680, max_credit_score=850,
        allowed_states="MN", geography_status="provisional",
        verified=False,
        cash_flow_requirement="DSCR 1.25x", min_dscr=1.25, min_annual_revenue=None,
        years_in_business_required=2, pfs_required=True, active=True,
    ),
    dict(
        name="United Midwest",
        min_loan_amount=20000, max_loan_amount=150000,   # per Kenny via Karon, Dec 2026
        contact_email="loanservicing@umwsb.com",
        min_credit_score=680, max_credit_score=850,
        allowed_states="ALL", geography_status="confirmed",
        verified=False,
        cash_flow_requirement="DSCR 1.20x", min_dscr=1.20, min_annual_revenue=None,
        years_in_business_required=2, pfs_required=True, active=True,
    ),
    dict(
        name="South State Bank",
        min_loan_amount=20000, max_loan_amount=500000,   # per Kenny via Karon, Dec 2026
        contact_email="ddwarika@southstatebank.com",
        min_credit_score=680, max_credit_score=850,
        allowed_states="GA", geography_status="confirmed",
        verified=False,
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
        verified=False,
        cash_flow_requirement="DSCR 1.25x", min_dscr=1.25, min_annual_revenue=None,
        years_in_business_required=2, pfs_required=True, active=True,
    ),
]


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


app = FastAPI(
    title="Capitol Goose Fintech API",
    version="1.0.0"
)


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
