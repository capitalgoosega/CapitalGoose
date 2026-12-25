"""
Public entry point for Capital Goose's own customers: https://<app>/apply

capitalgoose.io's "Get started" buttons link here, optionally with what the
visitor already typed on the site (?name=&email=&business_type=&amount=).
The page starts a hosted session with a POST (so crawlers following the link
don't create sessions) and sends the visitor straight into the form. No
account, no second form, no waiting for an email: the answer is on screen,
then they upload documents and send the file to the lender in the same place.
"""
import json
import secrets
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.engine.consent import consent_text_approved
from app.engine.direct import get_direct_partner, industry_from_text, split_name
from app.engine.lender_links import hash_link_token
from app.engine.ratelimit import SlidingWindowLimiter
from app.engine.widget_rules import PREFILL_FIELDS, SESSION_TTL_MINUTES
from app.models.partner import WidgetSession

router = APIRouter()
_page_limiter = SlidingWindowLimiter(limit=60, window_seconds=60, name="apply_page")
_start_limiter = SlidingWindowLimiter(limit=10, window_seconds=60, name="apply_start")

# Extra, friendlier names the website may send, mapped to prefill fields.
_ALIASES = {"amount": "loan_amount", "business_name": "legal_name", "company": "legal_name",
            "revenue": "annual_revenue", "years": "years_in_business"}


def _client_ip(request: Request):
    fwd = request.headers.get("x-forwarded-for")
    return fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else None)


def prefill_from_params(params) -> dict:
    """Keeps only known fields, short text; unknown ones are ignored (it's a public link)."""
    out = {}
    for raw_key, value in params.items():
        key = _ALIASES.get(raw_key, raw_key)
        text = str(value or "").strip()[:120]
        if not text:
            continue
        if key == "name":
            first, last = split_name(text)
            out.setdefault("first_name", first)
            if last:
                out.setdefault("last_name", last)
        elif key in ("business_type", "industry"):
            ind = industry_from_text(text)
            if ind:
                out["industry"] = ind
        elif key in PREFILL_FIELDS:
            out[key] = text
    return out


_PAGE_JS = """
(function(){
  var msg=document.getElementById('msg');
  fetch('/apply/start'+location.search,{method:'POST'})
  .then(function(r){return r.json().then(function(j){return {s:r.status,j:j};});})
  .then(function(x){ if(x.s===201&&x.j.url){location.replace(x.j.url);} else {msg.textContent=x.j.detail||'Something went wrong. Please refresh the page.';} })
  .catch(function(){msg.textContent='Network error. Please refresh the page.';});
})();
"""


def _page(inner, nonce, status=200):
    csp = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'; "
           "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
    html = (
        "<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<meta name='robots' content='noindex'><title>Capital Goose: see what you qualify for</title>"
        f"<style nonce='{nonce}'>body{{font-family:system-ui,sans-serif;color:#0f172a;display:flex;min-height:90vh;"
        "align-items:center;justify-content:center;margin:0;padding:16px}main{max-width:420px;text-align:center}"
        "button{font-size:16px;padding:12px 18px;border:0;border-radius:8px;background:#0f766e;color:#fff}"
        f".muted{{color:#475569}}</style></head><body><main>{inner}</main></body></html>"
    )
    return HTMLResponse(html, status_code=status, headers={
        "Content-Security-Policy": csp, "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex, nofollow", "X-Content-Type-Options": "nosniff"})


@router.get("", response_class=HTMLResponse, tags=["apply"])
def apply_page(request: Request):
    nonce = secrets.token_urlsafe(16)
    if not _page_limiter.allow(_client_ip(request)):
        return _page("<p>Too many requests. Please wait a minute and try again.</p>", nonce, status=429)
    if not consent_text_approved():
        return _page("<h2>We'll be right back</h2><p class='muted'>Applications are paused for a moment. "
                     "Please try again shortly or email info@capitalgoose.io.</p>", nonce, status=503)
    query = escape(("?" + urlencode(dict(request.query_params))) if request.query_params else "")
    return _page(
        "<h2>Starting your check&hellip;</h2><p class='muted' id='msg'>About two minutes. No credit pull.</p>"
        f"<noscript><form method='post' action='/apply/start{query}'><button>Continue</button></form></noscript>"
        f"<script nonce='{nonce}'>{_PAGE_JS}</script>", nonce)


@router.post("/start", tags=["apply"])
def apply_start(request: Request, db: Session = Depends(get_db)):
    if not _start_limiter.allow(_client_ip(request)):
        return JSONResponse({"detail": "Too many requests. Please wait a minute and try again."}, status_code=429)
    if not consent_text_approved():
        return JSONResponse({"detail": "Applications are paused for a moment. Please try again shortly."}, status_code=503)
    partner = get_direct_partner(db)
    token = secrets.token_urlsafe(32)
    db.add(WidgetSession(
        partner_id=partner.id, token_hash=hash_link_token(token), external_ref="capitalgoose.io",
        prefill_json=json.dumps(prefill_from_params(request.query_params)),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=SESSION_TTL_MINUTES * 2),
    ))
    db.commit()
    url = f"/widget/{token}"
    if "text/html" in request.headers.get("accept", "") and "application/json" not in request.headers.get("accept", ""):
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url, status_code=303)   # no-JavaScript fallback
    return JSONResponse({"url": url}, status_code=201)
