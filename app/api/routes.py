from fastapi import APIRouter, Depends
from app.api import (
    apply, brand,
    intake, package, applications, webhooks, vault, bank_portal,
    admin_lenders, admin_bank_users, admin_eligibility, admin_access_grants,
    admin_partners, admin_referrals, partner_v1, lender_status, widget, checkin, demo, bank_dashboard,
)
from app.api.admin_auth import require_admin
from app.db.session import get_db

router = APIRouter()

# Internal-only routers: require the X-Admin-Key header
router.include_router(intake.router, prefix="/intake", dependencies=[Depends(require_admin)])
router.include_router(package.router, prefix="/package", dependencies=[Depends(require_admin)])
router.include_router(applications.router, prefix="/applications", dependencies=[Depends(require_admin)])
router.include_router(admin_lenders.router, prefix="/admin/lenders", dependencies=[Depends(require_admin)])
router.include_router(admin_bank_users.router, prefix="/admin/bank-users", dependencies=[Depends(require_admin)])
router.include_router(admin_eligibility.router, prefix="/admin/eligibility", dependencies=[Depends(require_admin)])
router.include_router(admin_access_grants.router, prefix="/admin/access-grants", dependencies=[Depends(require_admin)])
router.include_router(admin_partners.router, prefix="/admin/partners", dependencies=[Depends(require_admin)])
router.include_router(admin_referrals.router, prefix="/admin/referrals", dependencies=[Depends(require_admin)])

# Called by Zapier (has its own protection) and by banks (login required)
router.include_router(webhooks.router, prefix="/webhooks")
router.include_router(vault.router, prefix="/vault")
router.include_router(bank_portal.router, prefix="/bank-portal")
router.include_router(bank_dashboard.router, prefix="/bank")

# Headless partner API: authenticated by the partner's own X-API-Key
router.include_router(partner_v1.router, prefix="/v1")

# No-login lender status links: the unguessable token in the URL is the credential
router.include_router(lender_status.router, prefix="/lender-status")
router.include_router(checkin.router, prefix="/checkin")
router.include_router(demo.router, prefix="/demo")

# Hosted pre-qual form + iframe widget: single-use session token in the URL, no API key in the browser
router.include_router(widget.router, prefix="/widget")
router.include_router(apply.router, prefix="/apply")
router.include_router(brand.router)   # /static/fonts for the branded pages


@router.get("/admin/readiness", dependencies=[Depends(require_admin)], tags=["admin"])
def launch_readiness(db=Depends(get_db)):
    """Configuration problems to fix before taking live customers. Empty list means ready."""
    from app.core.readiness import readiness_problems
    problems = readiness_problems(db)
    return {"ready": not problems, "problems": problems}
