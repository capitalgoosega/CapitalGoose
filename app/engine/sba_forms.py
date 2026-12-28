"""
Official SBA forms, pre-filled with what the applicant already told us.

We fill only facts the applicant gave: names, contact details, home address, business legal name,
years in business, loan amount and type, and the entity type when the legal name states it (LLC).
Everything else stays blank for the applicant: every yes/no eligibility question, demographics,
tax IDs, ownership percentages, assets and liabilities, signatures and dates. The applicant reviews
the form, completes it, signs it and uploads it as usual.

The blank forms come from sba.gov the first time they are needed and are kept in memory. If sba.gov
can't be reached, callers fall back to the official page link.
"""
import io
import logging
import re
import threading
import urllib.request
from datetime import datetime, timezone

log = logging.getLogger(__name__)

FORMS = {
    # doc_type: (official PDF, effective date, file name for the applicant)
    "sba_form_1919": ("https://cdn.www.sba.gov/app/uploads/2025/03/23230955/2025.02.27%20Form%201919%20-%20Updates%20"
                      "%28FINAL%29_03-12-2025%20%281%29.pdf?download=1", "2025-03-19", "SBA-Form-1919-prefilled.pdf"),
    "personal_financial_statement": ("https://cdn.www.sba.gov/app/uploads/2025/02/23230710/SBAForm413.pdf?download=1",
                                     "2025-02-13", "SBA-Form-413-prefilled.pdf"),
}
_BLANKS = {}
_LOCK = threading.Lock()


class FormUnavailable(Exception):
    pass


def _blank(doc_type):
    with _LOCK:
        if doc_type in _BLANKS:
            return _BLANKS[doc_type]
    url = FORMS[doc_type][0]
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "CapitalGoose/1.0 (+https://capitalgoose.io)"})
        data = urllib.request.urlopen(req, timeout=20).read(5_000_000)
    except Exception as e:
        log.warning("sba form %s: download failed (%s)", doc_type, type(e).__name__)
        raise FormUnavailable(doc_type)
    if not data.startswith(b"%PDF"):
        raise FormUnavailable(doc_type)
    with _LOCK:
        _BLANKS[doc_type] = data
    return data


def _phone(p):
    d = re.sub(r"\D", "", p or "")
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return f"{d[:3]}-{d[3:6]}-{d[6:]}" if len(d) == 10 else (p or "")


def _entity(legal_name):
    n = f" {legal_name or ''} ".upper().replace(".", "").replace(",", " ")
    if " LLC " in n or " L L C " in n or " LIMITED LIABILITY COMPANY " in n:
        return "llc"
    if any(w in n for w in (" INC ", " CORP ", " CORPORATION ", " INCORPORATED ")):
        return "corp"
    return None


def values_for(doc_type, data):
    """
    data: name, email, phone, street, city, state, zip, business_name, years_in_business,
    loan_amount, loan_type. Returns (text_fields, checkboxes_on) for that form.
    """
    name = (data.get("name") or "").strip()
    street = (data.get("street") or "").strip()
    csz = ", ".join(x for x in (data.get("city"), f"{data.get('state') or ''} {data.get('zip') or ''}".strip()) if x)
    full_addr = ", ".join(x for x in (street, csz) if x)
    biz = (data.get("business_name") or "").strip()
    phone = _phone(data.get("phone"))
    entity = _entity(biz)
    amount = f"{int(data['loan_amount']):,}" if data.get("loan_amount") else ""
    ltype = data.get("loan_type")
    text, boxes = {}, []

    if doc_type == "personal_financial_statement":
        text = {"Name": name, "Home Address": street, "City, State, & Zip Code": csz,
                "Business Name of Applicant/Borrower": biz, "Business Phone xxx-xxx-xxxx": phone,
                "Print Name": name}
        if ltype in ("sba_7a", "sba_504"):
            boxes.append(("7(a) loan/04 loan/Surety Bonds", "/Yes"))
        if entity == "llc":
            boxes.append(("Business Type: LLC", "/Yes"))
        elif entity == "corp":
            boxes.append(("Business Type: Corporation", "/Yes"))
    elif doc_type == "sba_form_1919":
        yib = data.get("years_in_business")
        began = str(datetime.now(timezone.utc).year - int(yib)) if yib not in (None, "") else ""
        text = {"applicantname": biz, "busphone": phone, "yearbeginoperations": began,
                "pocName": name, "pocEmail": data.get("email") or "",
                "ownName1": name, "ownHome1": full_addr, "ownName": name, "repName": name}
        purpose = {"equipment": ("purpEquip", "EquipAmt"), "working_capital": ("workCap", "capitalAmt"),
                   "sba_504": ("purchConstr", "purchAmt")}.get(ltype)
        if purpose and amount:
            boxes.append((purpose[0], "/On"))
            text[purpose[1]] = amount
        if entity == "llc":
            boxes.append(("llc", "/On"))
    return {k: v for k, v in text.items() if v}, boxes


def prefilled(doc_type, data):
    """The official form with the applicant's details filled in, as PDF bytes."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import BooleanObject, NameObject

    if doc_type not in FORMS:
        raise KeyError(doc_type)
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(_blank(doc_type))))
    text, boxes = values_for(doc_type, data)
    for page in writer.pages:
        writer.update_page_form_field_values(page, text, auto_regenerate=False)
        for annot in page.get("/Annots") or []:
            a = annot.get_object()
            for field, on in boxes:
                if a.get("/T") == field:
                    a[NameObject("/V")] = NameObject(on)
                    a[NameObject("/AS")] = NameObject(on)
    # Ask PDF readers to draw the filled values; the applicant keeps editing in any reader.
    writer._root_object["/AcroForm"][NameObject("/NeedAppearances")] = BooleanObject(True)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
