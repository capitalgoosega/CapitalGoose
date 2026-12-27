"""
Rules for documents a partner uploads for a referral. Pure functions.

Uploads are raw bytes (PUT with a Content-Type), so the API needs no
multipart dependency. We trust the file's own header bytes, not the
Content-Type the client claims.
"""
import re

DOC_TYPES = {
    "bank_statement": "Bank statement",
    "tax_return": "Tax return",
    "business_tax_return": "Business tax return",
    "personal_tax_return": "Personal tax return",
    "government_id": "Government ID",
    "personal_financial_statement": "Personal Financial Statement",
    "profit_and_loss": "Profit and loss statement",
    "balance_sheet": "Balance sheet",
    "debt_schedule": "Business debt schedule",
    "business_formation": "Business formation documents",
    "ar_aging": "Accounts receivable aging",
    "voided_check": "Voided business check",
    "sba_form_1919": "SBA Form 1919",
    "other": "Other supporting document",
}
BASE_REQUIRED = ["bank_statement", "tax_return", "government_id"]

# One short line under each document on the applicant's page. Each document is ONE file, so
# multi-year or multi-month items should be combined into a single PDF.
DOC_HINTS = {
    "bank_statement": "Your last 3 months of business bank statements, combined into one PDF.",
    "tax_return": "Your most recent business tax return (all pages).",
    "business_tax_return": "Your last 3 years of business tax returns, all pages, combined into one PDF.",
    "personal_tax_return": "Your last 3 years of personal tax returns, combined into one PDF.",
    "government_id": "A driver's license or passport (a clear photo or scan of the front).",
    "personal_financial_statement": "SBA Form 413: a summary of what you own and owe. Fill in the official form and upload it.",
    "profit_and_loss": "This year's profit and loss so far (your accounting software can export it).",
    "balance_sheet": "A current balance sheet (your accounting software can export it).",
    "debt_schedule": "A list of your current business debts: lender, balance, monthly payment and rate.",
    "business_formation": "Your articles of organization or incorporation, and your operating agreement or bylaws.",
    "ar_aging": "A current accounts receivable aging report.",
    "voided_check": "A voided check from your business account.",
    "sba_form_1919": "SBA Form 1919: the SBA's borrower information form. Fill in the official form and upload it.",
}
# Official blank forms, linked next to the hint.
DOC_FORM_LINKS = {
    "personal_financial_statement": "https://www.sba.gov/document/sba-form-413-personal-financial-statement",
    "sba_form_1919": "https://www.sba.gov/document/sba-form-1919-borrower-information-form",
}
MAX_BYTES = 15 * 1024 * 1024
MAX_FILES_PER_REFERRAL = 20


def required_doc_types(pfs_required: bool, lender_list_json: str = None):
    """The lender's own list when it has one (set by an admin), else the standard list."""
    import json
    custom = []
    if lender_list_json:
        try:
            custom = [t for t in json.loads(lender_list_json) if t in DOC_TYPES and t != "other"]
        except (ValueError, TypeError):
            custom = []
    base = list(dict.fromkeys(custom)) if custom else list(BASE_REQUIRED)
    if pfs_required and "personal_financial_statement" not in base:
        base.append("personal_financial_statement")
    return base


def missing_doc_types(present, required):
    have = set(present)
    return [t for t in required if t not in have]


def sniff_content_type(data: bytes):
    """Returns a MIME type for PDF/PNG/JPEG by magic bytes, else None."""
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def safe_filename(name: str, fallback: str = "document") -> str:
    """Strips paths and odd characters; keeps it short."""
    base = (name or "").replace("\\", "/").split("/")[-1]
    base = re.sub(r"[^A-Za-z0-9._ -]", "_", base).strip(" .")
    return (base or fallback)[:100]


def check_upload(data: bytes):
    """
    Shared by the partner API and the hosted widget.
    Returns (content_type, None, None) if OK, else (None, http_status, message).
    """
    if not data:
        return None, 422, "Empty file"
    if len(data) > MAX_BYTES:
        return None, 413, "File is larger than 15 MB"
    content_type = sniff_content_type(data)
    if not content_type:
        return None, 415, "Only PDF, PNG or JPEG files are accepted"
    return content_type, None, None


def check_and_clean(data: bytes):
    """
    check_upload, then opens and re-saves the file (see upload_safety) so only clean files are stored.
    Returns (clean_bytes, content_type, None, None) if OK, else (None, None, http_status, message).
    """
    from app.engine.upload_safety import UploadRejected, clean_upload
    content_type, status, msg = check_upload(data)
    if status:
        return None, None, status, msg
    try:
        return clean_upload(data, content_type), content_type, None, None
    except UploadRejected as e:
        return None, None, 422, str(e)

