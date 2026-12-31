"""
Why use Capital Goose instead of going straight to a bank: every lender that fits, an automatic backup
after a no, terms side by side, a plan when nobody fits yet, bank statements straight from the bank,
and outcome numbers. Shares the throwaway database set up by test_headless_api.
"""
import re
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

pytest.importorskip("fastapi")

from tests.test_headless_api import ADMIN, PDF, _capture, _go_live, _widget_body, client  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_limits():
    """These tests click through many pages; start each with clean request counts."""
    import gc
    from app.engine.ratelimit import SlidingWindowLimiter
    for obj in gc.get_objects():
        if isinstance(obj, SlidingWindowLimiter):
            obj._hits.clear()
    yield


def _start(monkeypatch, email, **business):
    _go_live(monkeypatch)
    url = client.post(f"/apply/start?name=Pat%20Lane&email={email}", headers={"Accept": "application/json"}).json()["url"]
    body = _widget_body()
    body["applicant"].update({"first_name": "Pat", "last_name": "Lane", "email": email, "credit_band": "720_plus"})
    body["business"].update({"industry": "retail", "state": "GA", "annual_revenue": 3_000_000,
                             "annual_net_operating_income": 900_000, "annual_debt_payments": 50_000,
                             "years_in_business": 8, **business})
    body["loan"]["amount"] = 150_000
    r = client.post(f"{url}/submit", json=body)
    assert r.status_code == 200, r.text
    return url


def _upload_all(url):
    page = client.get(url).text
    for doc in sorted(set(re.findall(r"data-doc='([a-z0-9_]+)'", page))):
        assert client.put(f"{url}/documents/{doc}?filename={doc}.pdf", content=PDF).status_code == 201


def _db():
    from app.db.session import SessionLocal
    return SessionLocal()


def _referral_for(url):
    from app.engine.lender_links import hash_link_token
    from app.engine import applicant_service as AS
    from app.models.partner import Referral, WidgetSession
    db = _db()
    sess = db.query(WidgetSession).filter(WidgetSession.token_hash == hash_link_token(url.rsplit("/", 1)[1])).one()
    ref = AS.latest(db, db.query(Referral).filter(Referral.id == sess.referral_id).one())
    return db, ref


# ---- the plan when nobody fits yet --------------------------------------------------------------------

def _lender(**kw):
    base = dict(id=1, name="Bank A", min_credit_score=680, years_in_business_required=2, min_annual_revenue=None,
                min_dscr=1.25, min_loan_amount=50_000, max_loan_amount=500_000)
    base.update(kw)
    return NS(**base)


def _result(lender_id, *checks):
    import json
    return NS(lender_id=lender_id, details=json.dumps([{"criterion": c, "status": s, "detail": ""} for c, s in checks]))


def test_plan_uses_the_closest_lender_and_gives_real_numbers():
    from app.engine.next_steps import build_plan
    lenders = {1: _lender(), 2: _lender(id=2, name="Bank B", min_dscr=1.5)}
    fin = NS(years_in_business=1.5, annual_revenue=400_000, annual_net_operating_income=100_000, annual_debt_payments=100_000)
    results = [
        _result(1, ("credit_score", "pass"), ("years_in_business", "fail"), ("dscr", "fail"), ("loan_amount", "pass")),
        _result(2, ("credit_score", "fail"), ("years_in_business", "fail"), ("dscr", "fail"), ("loan_amount", "pass")),
    ]
    plan = build_plan(results, lenders, fin, 150_000, "GA", today=date(2027, 1, 15))
    titles = [s["title"] for s in plan["steps"]]
    assert plan["closest_unmet"] == 2 and len(titles) == 2             # Bank A: 2 misses, not Bank B's 3
    assert titles[0] == "Reach 2 years in business (around July 2027)"
    dscr = plan["steps"][1]["detail"]
    assert "1.25 times" in dscr and "$25,000" in dscr and "$20,000" in dscr   # 1.25*100k-100k ; 100k-100k/1.25
    assert plan["recheck_on"] == date(2027, 7, 1)                       # when the time-in-business gap closes

    loan = build_plan([_result(1, ("loan_amount", "fail"))], lenders, fin, 900_000, "GA")
    assert loan["steps"][0]["title"] == "Try asking for between $50,000 and $500,000"
    credit = build_plan([_result(1, ("credit_score", "fail"))], lenders, fin, 100_000, "GA")
    assert "680" in credit["steps"][0]["title"] and "annualcreditreport.com" in credit["steps"][0]["detail"]
    geo = build_plan([_result(1, ("geography", "fail"))], lenders, fin, 100_000, "WY")
    assert "WY" in geo["steps"][0]["detail"]


def test_no_match_shows_plan_and_check_again_reminder(monkeypatch):
    sent = _capture(monkeypatch)
    url = _start(monkeypatch, "young@example.com", years_in_business=1)
    page = client.get(url).text
    assert "Your plan to get there" in page and "Reach 2 years in business" in page
    assert "Remind me on" in page
    # The result email carries the plan and a link back to it.
    to, subject, html = [a for a in sent["email"] if a[0] == "young@example.com"][-1]
    assert "Not yet" in html and "See my plan" in html and "/widget/" in html

    assert client.post(f"{url}/recheck").status_code == 200
    assert "We'll email you on" in client.get(url).text
    db, ref = _referral_for(url)
    assert ref.recheck_at is not None
    from app.engine.followup_service import run_recheck_reminders
    n = len(sent["email"])
    assert run_recheck_reminders(db, now=datetime.now(timezone.utc)) == 0          # not due yet
    later = ref.recheck_at.replace(tzinfo=timezone.utc) + timedelta(hours=1)
    assert run_recheck_reminders(db, now=later) == 1
    assert run_recheck_reminders(db, now=later) == 0                                # once only
    to, subject, html = sent["email"][n]
    assert to == "young@example.com" and "check again" in subject and "/apply" in html
    db.close()


def test_partner_applicants_never_see_lender_thresholds(sandbox_key=None):
    from tests.test_headless_api import _payload
    r = client.post("/admin/partners", json={"name": "Threshold Partner"}, headers=ADMIN)
    key = r.json()["api_key"]
    token = client.post("/v1/widget-sessions", json={}, headers={"X-API-Key": key}).json()["token"]
    p = _payload()
    p["business"]["years_in_business"] = 1
    body = {"applicant": p["applicant"], "business": p["business"], "loan": p["loan"],
            "signer_name": "Test Owner", "consent_accepted": True}
    assert client.post(f"/widget/{token}/submit", json=body).status_code == 200
    page = client.get(f"/widget/{token}").text
    assert "Your plan to get there" not in page and "Reach 2 years" not in page


# ---- every lender that fits, and the automatic backup ---------------------------------------------------

def test_matched_page_lists_every_lender_that_fits(monkeypatch):
    _capture(monkeypatch)
    monkeypatch.delenv("AUTO_NEXT_LENDER", raising=False)
    url = _start(monkeypatch, "fit@example.com")
    page = client.get(url).text
    if "may qualify" not in page:
        pytest.skip("no lender matched")
    m = re.search(r"(\d+) lenders fit your business", page)
    assert m and int(m.group(1)) >= 2
    assert "without starting over" in page and "one-click button" in page
    assert "Turn on automatic backup" not in page                       # switched off until the attorney approves
    assert client.post(f"{url}/auto-next", json={"accept": True, "consent_accepted": True}).status_code == 409


def test_automatic_backup_sends_the_file_on_after_a_decline(monkeypatch):
    sent = _capture(monkeypatch)
    monkeypatch.setenv("AUTO_NEXT_LENDER", "true")
    url = _start(monkeypatch, "auto@example.com")
    page = client.get(url).text
    if "Turn on automatic backup" not in page:
        pytest.skip("only one lender fit")
    assert client.post(f"{url}/auto-next", json={"accept": True}).status_code == 422          # consent needed
    r = client.post(f"{url}/auto-next", json={"accept": True, "consent_accepted": True})
    assert r.status_code == 200
    backups = r.json()["lenders"]
    assert backups and "You're covered" in client.get(url).text

    _upload_all(url)
    assert client.post(f"{url}/send").status_code == 200
    lender_url = "/lender-status/" + sent["handoff"][-1][3].rsplit("/", 1)[1]
    from app.engine.lender_links import REASON_CODES
    n_handoff, n_email = len(sent["handoff"]), len(sent["email"])
    r = client.post(lender_url, content=f"status=declined&reason_code={next(iter(REASON_CODES))}",
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200

    db, ref = _referral_for(url)
    assert ref.parent_referral_id is not None and ref.lender_name == backups[0]   # moved on by itself
    from app.models.partner import Consent
    consent = db.query(Consent).filter(Consent.referral_id == ref.id).one()
    assert consent.consent_version.endswith("+auto-next-v1")
    assert any("As you asked, we sent your file to" in a[2] for a in sent["email"][n_email:])
    if ref.status == "submitted":
        assert len(sent["handoff"]) == n_handoff + 1                   # same documents, sent straight away
    db.close()
    page = client.get(url).text
    assert backups[0] in page


# ---- terms side by side, and choosing a lender ----------------------------------------------------------

def test_compare_terms_and_choose_a_different_lender(monkeypatch):
    _capture(monkeypatch)
    url = _start(monkeypatch, "compare@example.com")
    page = client.get(url).text
    if "lenders fit your business" not in page:
        pytest.skip("only one lender fit")
    assert "Compare the lenders that fit" not in page          # hidden until lenders share terms
    db, ref = _referral_for(url)
    from app.engine import applicant_service as AS
    fitting = AS.fitting_lenders(db, ref)
    first, other = fitting[0], fitting[1]
    db.close()
    try:
        for b, rate in ((first, "Prime + 2.75%"), (other, "Prime + 2.25%")):
            r = client.patch(f"/admin/lenders/{b.id}", json={"typical_rate": rate, "typical_term": "Up to 10 years",
                                                             "typical_days_to_decision": 7}, headers=ADMIN)
            assert r.status_code == 200 and r.json()["typical_rate"] == rate
        assert client.patch(f"/admin/lenders/{other.id}", json={"typical_days_to_decision": 0},
                            headers=ADMIN).status_code == 422
        page = client.get(url).text
        assert "Compare the lenders that fit" in page and "Prime + 2.25%" in page and "About 7 days" in page
        assert f"data-choose='{other.name}'" in page

        assert client.post(f"{url}/choose-lender", json={"lender": other.name}).status_code == 422
        assert client.post(f"{url}/choose-lender", json={"lender": "Nope", "consent_accepted": True}).status_code == 422
        assert client.post(f"{url}/choose-lender", json={"lender": other.name, "consent_accepted": True}).status_code == 200
        db, ref = _referral_for(url)
        assert ref.lender_name == other.name
        from app.models.partner import Consent
        assert any(c.consent_version.endswith("+chosen-lender-v1")
                   for c in db.query(Consent).filter(Consent.referral_id == ref.id).all())
        db.close()
        page = client.get(url).text
        assert f"Send my file to {other.name}" in page or "Upload all documents" in page

        _upload_all(url)
        assert client.post(f"{url}/send").status_code == 200
        assert client.post(f"{url}/choose-lender", json={"lender": first.name, "consent_accepted": True}).status_code in (409, 422)
    finally:
        for b in (first, other):
            client.patch(f"/admin/lenders/{b.id}", json={"typical_rate": None, "typical_term": None,
                                                         "typical_days_to_decision": None}, headers=ADMIN)


# ---- bank statements straight from the bank (Plaid) ----------------------------------------------------

def test_connect_bank_files_statements_and_disconnects(monkeypatch):
    import httpx
    from pypdf import PdfReader
    import io
    from app.engine import plaid_statements as PLAID
    _capture(monkeypatch)
    url = _start(monkeypatch, "plaid@example.com")
    page = client.get(url)
    if "data-doc='bank_statement'" not in page.text:
        pytest.skip("this lender doesn't ask for bank statements")
    assert "id='plaid'" not in page.text and "cdn.plaid.com" not in page.headers["content-security-policy"]
    assert client.post(f"{url}/plaid/link-token").status_code == 404

    monkeypatch.setenv("PLAID_CLIENT_ID", "test-client")
    monkeypatch.setenv("PLAID_SECRET", "test-secret")
    page = client.get(url)
    csp = page.headers["content-security-policy"]
    assert "id='plaid'" in page.text and "link-initialize.js" in page.text
    assert "script-src 'nonce-" in csp and "https://cdn.plaid.com" in csp and "frame-src https://cdn.plaid.com" in csp
    assert "https://sandbox.plaid.com" in csp

    start, end = PLAID._window()
    months = []
    d = start
    while d <= end:
        months.append(d)
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    calls = []

    def handler(req):
        import json
        path = req.url.path
        body = json.loads(req.content)
        calls.append(path)
        assert body["client_id"] == "test-client" and body["secret"] == "test-secret"
        if path == "/link/token/create":
            assert body["products"] == ["statements"] and body["statements"]["start_date"] == start.isoformat()
            return httpx.Response(200, json={"link_token": "link-sandbox-abc"})
        if path == "/item/public_token/exchange":
            return httpx.Response(200, json={"access_token": "access-sandbox-xyz"})
        if path == "/statements/list":
            sts = [{"statement_id": f"s{m.month}", "month": m.month, "year": m.year} for m in months]
            sts.append({"statement_id": "old", "month": 1, "year": 2001})
            return httpx.Response(200, json={"accounts": [{"account_name": "Checking", "statements": sts}]})
        if path == "/statements/download":
            assert body["statement_id"] != "old"
            return httpx.Response(200, content=PDF, headers={"Content-Type": "application/pdf"})
        if path == "/item/remove":
            assert body["access_token"] == "access-sandbox-xyz"
            return httpx.Response(200, json={"removed": True})
        return httpx.Response(404, json={"error_code": "NOPE"})

    real_client = httpx.Client
    monkeypatch.setattr(PLAID.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler)))
    r = client.post(f"{url}/plaid/link-token")
    assert r.status_code == 200 and r.json()["link_token"] == "link-sandbox-abc"
    assert client.post(f"{url}/plaid/statements", json={"public_token": "nope"}).status_code == 422
    r = client.post(f"{url}/plaid/statements", json={"public_token": "public-sandbox-123"})
    assert r.status_code == 200, r.text
    assert r.json()["statements"] == len(months)
    assert calls[-1] == "/item/remove"                       # never left connected

    db, ref = _referral_for(url)
    from app.engine.handoff_service import document_summary
    docs = {d["doc_type"] for d in document_summary(db, ref)["documents"]}
    assert "bank_statement" in docs
    from app.models.document_blob import DocumentBlob
    blob = db.query(DocumentBlob).filter(DocumentBlob.application_id == ref.application_id,
                                         DocumentBlob.doc_type == "bank_statement").one()
    from app.services.crypto_service import decrypt_bytes
    assert len(PdfReader(io.BytesIO(decrypt_bytes(blob.content))).pages) == len(months)
    db.close()
    page = client.get(url).text
    assert "id='plaid'" not in page and "link-initialize.js" not in page   # done: the row shows uploaded


def test_plaid_failure_still_disconnects(monkeypatch):
    import httpx
    from app.engine import plaid_statements as PLAID
    monkeypatch.setenv("PLAID_CLIENT_ID", "c")
    monkeypatch.setenv("PLAID_SECRET", "s")
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/item/public_token/exchange":
            return httpx.Response(200, json={"access_token": "access-1"})
        if req.url.path == "/statements/list":
            return httpx.Response(200, json={"accounts": []})
        return httpx.Response(200, json={})

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        with pytest.raises(PLAID.PlaidError, match="upload them instead"):
            PLAID.statements_pdf("public-x", client=c)
    assert calls[-1] == "/item/remove"


# ---- the numbers ------------------------------------------------------------------------------------------

def test_outcome_numbers():
    from app.engine.outcomes import summarize
    t0 = datetime(2027, 1, 1, tzinfo=timezone.utc)
    ev = lambda status, days, source="lender": NS(status=status, source=source, created_at=t0 + timedelta(days=days))  # noqa: E731
    ref = lambda name, sub: NS(lender_name=name, submitted_at=(t0 + timedelta(days=sub)) if sub is not None else None)  # noqa: E731
    chains = [
        # Declined by the first lender, funded by the second: the case going direct can't offer.
        [(ref("A", 0), [ev("prequalified", 0, "engine"), ev("submitted", 0, "engine"), ev("lender_received", 1), ev("declined", 3)]),
         (ref("B", 3), [ev("submitted", 3, "engine"), ev("approved", 8), ev("funded", 20)])],
        # Approved by the first lender.
        [(ref("A", 0), [ev("prequalified", 0, "engine"), ev("submitted", 0, "engine"), ev("lender_received", 2), ev("approved", 5)])],
        # Matched but never sent.
        [(ref("A", None), [ev("prequalified", 0, "engine")])],
        # No match.
        [(ref(None, None), [ev("no_match", 0, "engine")])],
    ]
    out = summarize(chains)
    assert out["applicants_checked"] == 4 and out["matched"] == 3 and out["files_sent_to_a_lender"] == 2
    assert out["lender_decided"] == 2 and out["approved"] == 2 and out["approval_rate_of_decided"] == 1.0
    assert out["funded"] == 1 and out["funded_after_an_earlier_no"] == 1
    assert out["median_days_to_first_lender_response"] == 1.5 and out["median_days_to_decision"] == 4.0
    assert out["average_lenders_tried"] == 1.5 and out["ready_to_publish"] is False


def test_outcomes_endpoint_needs_admin_and_leaves_out_test_files():
    assert client.get("/admin/referrals/metrics/outcomes").status_code in (401, 403)
    r = client.get("/admin/referrals/metrics/outcomes", headers=ADMIN)
    assert r.status_code == 200
    body = r.json()
    for key in ("match_rate", "approval_rate_of_decided", "median_days_to_decision", "funded_after_an_earlier_no",
                "ready_to_publish", "includes_sandbox"):
        assert key in body
    assert body["includes_sandbox"] is False
