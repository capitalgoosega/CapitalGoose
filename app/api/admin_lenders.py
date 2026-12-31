import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr, field_validator
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.bank_profile import BankProfile, GEOGRAPHY_STATUSES, normalize_allowed_states

router = APIRouter()


def _check_states(value):
    return normalize_allowed_states(value)


def _check_status(value):
    if value is not None and value not in GEOGRAPHY_STATUSES:
        raise ValueError(f"geography_status must be one of {sorted(GEOGRAPHY_STATUSES)}")
    return value


def _check_amount(value):
    if value is not None and value <= 0:
        raise ValueError("loan amounts must be greater than 0 (leave blank for no limit)")
    return value


class LenderCreate(BaseModel):
    name: str
    contact_email: Optional[EmailStr] = None
    min_credit_score: int = 0
    max_credit_score: int = 850
    allowed_states: Optional[str] = None
    geography_status: Optional[str] = "confirmed"
    verified: bool = False
    cash_flow_requirement: Optional[str] = None
    min_dscr: Optional[float] = None
    min_annual_revenue: Optional[int] = None
    min_loan_amount: Optional[int] = None
    max_loan_amount: Optional[int] = None
    years_in_business_required: Optional[int] = 2
    pfs_required: bool = True
    active: bool = True

    _v_states = field_validator("allowed_states")(lambda cls, v: _check_states(v))
    _v_status = field_validator("geography_status")(lambda cls, v: _check_status(v))
    _v_amounts = field_validator("min_loan_amount", "max_loan_amount")(lambda cls, v: _check_amount(v))


class LenderUpdate(BaseModel):
    name: Optional[str] = None
    contact_email: Optional[EmailStr] = None
    min_credit_score: Optional[int] = None
    max_credit_score: Optional[int] = None
    allowed_states: Optional[str] = None
    geography_status: Optional[str] = None
    verified: Optional[bool] = None
    cash_flow_requirement: Optional[str] = None
    min_dscr: Optional[float] = None
    min_annual_revenue: Optional[int] = None
    min_loan_amount: Optional[int] = None
    max_loan_amount: Optional[int] = None
    years_in_business_required: Optional[int] = None
    pfs_required: Optional[bool] = None
    active: Optional[bool] = None
    rm_name: Optional[str] = None
    rm_email: Optional[EmailStr] = None
    rm_phone: Optional[str] = None
    # Document types this lender wants up front, e.g. ["bank_statement", "business_tax_return"]. [] = standard list.
    required_doc_types: Optional[list] = None
    # Typical terms the lender shared with us, shown to applicants (see BankProfile).
    typical_rate: Optional[str] = None
    typical_term: Optional[str] = None
    typical_days_to_decision: Optional[int] = None

    _v_states = field_validator("allowed_states")(lambda cls, v: _check_states(v))
    _v_status = field_validator("geography_status")(lambda cls, v: _check_status(v))
    _v_amounts = field_validator("min_loan_amount", "max_loan_amount")(lambda cls, v: _check_amount(v))


def lender_to_dict(b: BankProfile):
    return {
        "id": b.id,
        "name": b.name,
        "contact_email": b.contact_email,
        "min_credit_score": b.min_credit_score,
        "max_credit_score": b.max_credit_score,
        "allowed_states": b.allowed_states,
        "geography_status": b.geography_status,
        "verified": b.verified,
        "cash_flow_requirement": b.cash_flow_requirement,
        "min_dscr": b.min_dscr,
        "min_annual_revenue": b.min_annual_revenue,
        "min_loan_amount": b.min_loan_amount,
        "max_loan_amount": b.max_loan_amount,
        "years_in_business_required": b.years_in_business_required,
        "pfs_required": b.pfs_required,
        "active": b.active,
        "rm_name": b.rm_name,
        "rm_email": b.rm_email,
        "rm_phone": b.rm_phone,
        "required_doc_types": json.loads(b.required_doc_types) if getattr(b, "required_doc_types", None) else [],
        "typical_rate": b.typical_rate,
        "typical_term": b.typical_term,
        "typical_days_to_decision": b.typical_days_to_decision,
    }


@router.get("/", tags=["admin-lenders"])
def list_lenders(db: Session = Depends(get_db)):
    lenders = db.query(BankProfile).order_by(BankProfile.id).all()
    return {"lenders": [lender_to_dict(b) for b in lenders]}


@router.post("/", tags=["admin-lenders"])
def create_lender(payload: LenderCreate, db: Session = Depends(get_db)):
    if db.query(BankProfile).filter(BankProfile.name == payload.name).first():
        raise HTTPException(status_code=409, detail="A lender with that name already exists")
    if payload.min_loan_amount is not None and payload.max_loan_amount is not None \
            and payload.min_loan_amount > payload.max_loan_amount:
        raise HTTPException(status_code=422, detail="min_loan_amount can't be greater than max_loan_amount")
    lender = BankProfile(**payload.model_dump())
    db.add(lender)
    db.commit()
    db.refresh(lender)
    return lender_to_dict(lender)


@router.patch("/{lender_id}", tags=["admin-lenders"])
def update_lender(lender_id: int, payload: LenderUpdate, db: Session = Depends(get_db)):
    lender = db.query(BankProfile).filter(BankProfile.id == lender_id).first()
    if not lender:
        raise HTTPException(status_code=404, detail="Lender not found")

    changes = payload.model_dump(exclude_unset=True)

    new_name = changes.get("name")
    if new_name and new_name != lender.name:
        if db.query(BankProfile).filter(BankProfile.name == new_name).first():
            raise HTTPException(status_code=409, detail="A lender with that name already exists")

    lo = changes.get("min_loan_amount", lender.min_loan_amount)
    hi = changes.get("max_loan_amount", lender.max_loan_amount)
    if lo is not None and hi is not None and lo > hi:
        raise HTTPException(status_code=422, detail="min_loan_amount can't be greater than max_loan_amount")

    if "required_doc_types" in changes:
        import json
        from app.engine.documents import DOC_TYPES
        wanted = changes["required_doc_types"] or []
        bad = [t for t in wanted if t not in DOC_TYPES or t == "other"]
        if bad:
            raise HTTPException(status_code=422, detail=f"Unknown document types: {bad}. Allowed: {sorted(set(DOC_TYPES) - {'other'})}")
        changes["required_doc_types"] = json.dumps(list(dict.fromkeys(wanted))) if wanted else None

    for key in ("typical_rate", "typical_term"):
        if key in changes:
            changes[key] = (changes[key] or "").strip()[:80] or None
    if changes.get("typical_days_to_decision") is not None and not 0 < changes["typical_days_to_decision"] <= 365:
        raise HTTPException(status_code=422, detail="typical_days_to_decision must be between 1 and 365")

    for field, value in changes.items():
        setattr(lender, field, value)
    db.commit()
    db.refresh(lender)
    return lender_to_dict(lender)
