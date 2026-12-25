"""
Launch-readiness checks on the running configuration.

Logged as warnings at startup, and returned by GET /admin/readiness so you can
check production before taking live customers. Nothing here changes behaviour.
"""
import logging
import os

log = logging.getLogger("capitalgoose.readiness")


def _on(name):
    return os.environ.get(name, "").strip().lower() in ("true", "1", "yes")


def readiness_problems(db=None):
    from app.core.config import settings
    from app.engine.consent import consent_text_approved, current_consent

    problems = []
    if settings.database_url.startswith("sqlite"):
        problems.append("DATABASE_URL is SQLite. Production must use Postgres.")
    if _on("DEMO_ENABLED"):
        problems.append("DEMO_ENABLED is on. Turn it off unless you are showing the demo.")
    if _on("TEST_MODE"):
        problems.append("TEST_MODE is on, so emails are redirected to the test inbox.")
    if len(os.environ.get("ADMIN_API_KEY", "")) < 32:
        problems.append("ADMIN_API_KEY is missing or shorter than 32 characters.")
    if not os.environ.get("DOCUMENT_ENCRYPTION_KEY"):
        problems.append("DOCUMENT_ENCRYPTION_KEY is not set. Documents can't be stored. Keep a backup of this key.")
    provider = os.environ.get("CREDIT_PROVIDER", "simulated").strip().lower()
    if provider == "simulated":
        problems.append("CREDIT_PROVIDER is 'simulated' (random scores). Set it to 'self_reported' for live customers.")
    if not consent_text_approved():
        problems.append(f"Consent wording '{current_consent()[0]}' is not approved. After counsel signs off, "
                        f"set CONSENT_APPROVED_VERSION={current_consent()[0]}.")
    if not (os.environ.get("SENDER_EMAIL") or settings.sender_email):
        problems.append("SENDER_EMAIL is not set.")
    if _on("DISABLE_FOLLOWUPS"):
        problems.append("DISABLE_FOLLOWUPS is on, so lender reminders and borrower check-ins won't send.")
    if not _on("LEGACY_INTAKE_DISABLED"):
        problems.append("The old Cognito/Zapier intake is still on. Once capitalgoose.io links to /apply and the Zap is "
                        "off, set LEGACY_INTAKE_DISABLED=true.")
    if not os.environ.get("REDIS_URL"):
        problems.append("REDIS_URL is not set. Fine with one replica; set it before running more than one.")
    if db is not None:
        from app.models.bank_profile import BankProfile
        ready = (db.query(BankProfile)
                 .filter(BankProfile.active == True, BankProfile.verified == True)  # noqa: E712
                 .filter(BankProfile.contact_email.isnot(None), BankProfile.contact_email != "")
                 .filter(BankProfile.allowed_states.isnot(None))
                 .all())
        if not ready:
            problems.append("No lender can be matched (needs active, verified, a contact email and states).")
        not_ready = (db.query(BankProfile).filter(BankProfile.active == True).all())  # noqa: E712
        for lender in not_ready:
            if lender not in ready:
                problems.append(f"Lender '{lender.name}' is active but can't match yet: "
                                "it needs verified, a contact email and allowed states.")
    return problems


def log_readiness(db=None):
    for problem in readiness_problems(db):
        log.warning("launch readiness: %s", problem)
