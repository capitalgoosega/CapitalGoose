"""
The applicant's home address and phone, kept encrypted with the document key so they can be
pre-filled into the SBA forms later. Date of birth is never stored.
"""
import json

from app.services.crypto_service import decrypt_bytes, encrypt_bytes

FIELDS = ("street", "city", "state", "zip", "phone")


def seal_contact(values):
    clean = {k: str(values.get(k) or "").strip()[:200] for k in FIELDS}
    if not any(clean.values()):
        return None
    return encrypt_bytes(json.dumps(clean).encode()).decode()


def open_contact(application):
    token = getattr(application, "contact_enc", None)
    if not token:
        return {}
    try:
        return json.loads(decrypt_bytes(token.encode()))
    except Exception:
        return {}
