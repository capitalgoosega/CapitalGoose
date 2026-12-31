"""
"Connect your bank instead": the applicant links their business bank account through Plaid, and we pull
the bank's own PDF statements for the last few months and file them as the bank-statement document.

Privacy by design: the access token is used once, inside one request, and the connection is removed right
after (/item/remove). Nothing from Plaid is stored except the statement PDF itself, which is cleaned and
encrypted like any other upload.

Off unless PLAID_CLIENT_ID and PLAID_SECRET are set. PLAID_ENV=sandbox (default) or production.
Uses Plaid's Statements product, which must be enabled on the Plaid account.
"""
import io
import os
from datetime import date, timedelta

import httpx

MONTHS = 3
TIMEOUT = 30.0
HOSTS = {"sandbox": "https://sandbox.plaid.com", "production": "https://production.plaid.com"}
LINK_SCRIPT = "https://cdn.plaid.com/link/v2/stable/link-initialize.js"


class PlaidError(Exception):
    """Something the applicant can't fix by retrying the same way; message is safe to show."""


def enabled():
    return bool(os.environ.get("PLAID_CLIENT_ID") and os.environ.get("PLAID_SECRET"))


def env():
    e = os.environ.get("PLAID_ENV", "sandbox").strip().lower()
    return e if e in HOSTS else "sandbox"


def host():
    return HOSTS[env()]


def csp_extra():
    """What the page's Content-Security-Policy must allow for Plaid Link (only added where it's offered)."""
    return {"script": "https://cdn.plaid.com", "frame": "https://cdn.plaid.com", "connect": host()}


def _post(path, body, client=None):
    body = {"client_id": os.environ.get("PLAID_CLIENT_ID"), "secret": os.environ.get("PLAID_SECRET"), **body}
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT)
    try:
        r = client.post(host() + path, json=body)
    finally:
        if own:
            client.close()
    if r.status_code != 200:
        code = ""
        try:
            code = r.json().get("error_code", "")
        except ValueError:
            pass
        raise PlaidError(f"Plaid {path} failed ({r.status_code} {code})".strip())
    return r


def _window(today=None):
    today = today or date.today()
    end = today.replace(day=1) - timedelta(days=1)              # last day of last month
    start = end.replace(day=1)
    for _ in range(MONTHS - 1):
        start = (start - timedelta(days=1)).replace(day=1)
    return start, end


def link_token(user_ref, client=None):
    """A short-lived token the browser uses to open Plaid Link. user_ref: our opaque id for the applicant."""
    start, end = _window()
    r = _post("/link/token/create", {
        "client_name": "Capital Goose",
        "language": "en",
        "country_codes": ["US"],
        "user": {"client_user_id": user_ref},
        "products": ["statements"],
        "statements": {"start_date": start.isoformat(), "end_date": end.isoformat()},
    }, client)
    return r.json()["link_token"]


def statements_pdf(public_token, client=None):
    """
    Exchanges the browser's one-time token, downloads the statements for the last MONTHS months, removes the
    connection, and returns one combined PDF (bytes) plus how many statements it holds.
    """
    from pypdf import PdfReader, PdfWriter
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT)
    access = None
    try:
        access = _post("/item/public_token/exchange", {"public_token": public_token}, client).json()["access_token"]
        listing = _post("/statements/list", {"access_token": access}, client).json()
        start, end = _window()
        wanted = []
        for account in listing.get("accounts", []):
            for st in account.get("statements", []):
                y, m = int(st.get("year", 0)), int(st.get("month", 0))
                if y and m and start <= date(y, m, 1) <= end:
                    wanted.append((y, m, account.get("account_name") or "", st["statement_id"]))
        if not wanted:
            raise PlaidError("Your bank didn't share any statements for the last few months. Please upload them instead.")
        wanted.sort()
        writer = PdfWriter()
        for _, _, _, sid in wanted:
            pdf = _post("/statements/download", {"access_token": access, "statement_id": sid}, client).content
            for page in PdfReader(io.BytesIO(pdf)).pages:
                writer.add_page(page)
        out = io.BytesIO()
        writer.write(out)
        return out.getvalue(), len(wanted)
    finally:
        if access:
            try:
                _post("/item/remove", {"access_token": access}, client)
            except Exception:
                pass
        if own:
            client.close()
