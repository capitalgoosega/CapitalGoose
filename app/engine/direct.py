"""
Capital Goose's own customers (capitalgoose.io) use the same hosted flow as
partners, through a built-in first-party partner. That keeps one code path:
consent, matching, documents, handoff, follow-ups, metrics and exports all work
the same way, and direct customers show up in reports as "Capital Goose Direct".
"""
from app.engine.security import generate_api_key
from app.models.partner import Partner

DIRECT_PARTNER_NAME = "Capital Goose Direct"

# How long a direct customer has to come back and upload documents after
# their result. Partners' sessions keep the shorter window in widget.py.
DIRECT_RESUME_DAYS = 7

# Industries offered on the form (stored as data; not used to match lenders).
INDUSTRIES = [
    ("construction", "Construction and trades"),
    ("retail", "Retail"),
    ("restaurant", "Restaurant and food service"),
    ("professional_services", "Professional services"),
    ("healthcare", "Healthcare"),
    ("transportation", "Transportation and logistics"),
    ("manufacturing", "Manufacturing"),
    ("real_estate", "Real estate"),
    ("ecommerce", "E-commerce"),
    ("other", "Other"),
]
INDUSTRY_KEYS = {k for k, _ in INDUSTRIES}


def is_direct(partner) -> bool:
    return bool(partner) and partner.name == DIRECT_PARTNER_NAME


def get_direct_partner(db) -> Partner:
    """The first-party partner, created on first use. Its API key is never shown or used."""
    partner = db.query(Partner).filter(Partner.name == DIRECT_PARTNER_NAME).first()
    if partner:
        return partner
    _key, prefix, key_hash = generate_api_key("live")
    partner = Partner(name=DIRECT_PARTNER_NAME, mode="live", api_key_prefix=prefix,
                      api_key_hash=key_hash, active=True)
    db.add(partner)
    db.commit()
    db.refresh(partner)
    return partner


def industry_from_text(text: str) -> str:
    """Maps a free-text business type (e.g. from the website's signup form) to a key, or ''."""
    t = (text or "").strip().lower()
    if not t:
        return ""
    if t in INDUSTRY_KEYS:
        return t
    for key, label in INDUSTRIES:
        if t == label.lower() or key.split("_")[0] in t or label.lower().split()[0] in t:
            return key
    return "other"


def split_name(full: str):
    parts = (full or "").strip().split()
    if not parts:
        return "", ""
    return parts[0], " ".join(parts[1:])
