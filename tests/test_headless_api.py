"""
End-to-end test of the partner API against a throwaway SQLite database.
Skipped automatically where FastAPI/SQLAlchemy aren't installed.
"""
import os
import tempfile
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")
pytest.importorskip("httpx")

_tmp = tempfile.mkdtemp()
if not os.environ.get("DATABASE_URL"):
    os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["DOCUMENT_ENCRYPTION_KEY"] = "WZ5vNlo4JqkJ2m6n2XQ8gXx0bq0H0m1y8o9K1b2c3d4="  # test-only Fernet key
os.environ["CREDIT_PROVIDER"] = "simulated"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
ADMIN = {"X-Admin-Key": os.environ["ADMIN_API_KEY"]}


def _payload(**over):
    body = {
        "external_ref": "job-123",
        "applicant": {
            "first_name": "Test", "last_name": "Owner", "email": "owner@example.com",
            "dob": "1980-01-01",
            "address": {"street": "1 Main St", "city": "Atlanta", "state": "GA", "zip": "30301"},
        },
        "business": {
            "legal_name": "Test Roofing LLC", "state": "GA", "industry": "construction",
            "years_in_business": 5, "annual_revenue": 900000,
            "annual_net_operating_income": 300000, "annual_debt_payments": 100000,
        },
        "loan": {"amount": 250000, "type": "sba_7a"},
        "consent": {
            "accepted": True, "signer_name": "Test Owner", "consent_version": "2026-10-v1",
            "captured_at": datetime.now(timezone.utc).isoformat(),
        },
    }
    body.update(over)
    return body


@pytest.fixture(scope="module")
def sandbox_key():
    r = client.post("/admin/partners", json={"name": "Test Partner"}, headers=ADMIN)
    assert r.status_code == 201, r.text
    assert r.json()["api_key"].startswith("cg_sandbox_")
    return r.json()["api_key"]


def test_requires_api_key():
    assert client.post("/v1/referrals", json=_payload()).status_code == 401
    assert client.post("/v1/referrals", json=_payload(), headers={"X-API-Key": "nope"}).status_code == 401


def test_consent_is_mandatory(sandbox_key):
    bad = _payload()
    bad["consent"]["accepted"] = False
    r = client.post("/v1/referrals", json=bad, headers={"X-API-Key": sandbox_key})
    assert r.status_code == 422


def test_referral_lifecycle_and_idempotency(sandbox_key):
    h = {"X-API-Key": sandbox_key, "Idempotency-Key": "abc-1"}
    r = client.post("/v1/referrals", json=_payload(), headers=h)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] in ("prequalified", "no_match")   # simulated score is random
    # never expose the score itself (the word may appear as a blocker name when there is no match)
    assert "credit_score" not in body and "credit_score" not in body.get("prequalification", {})
    ref_id = body["referral_id"]

    replay = client.post("/v1/referrals", json=_payload(), headers=h).json()
    assert replay["referral_id"] == ref_id and replay["idempotent_replay"] is True

    got = client.get(f"/v1/referrals/{ref_id}", headers={"X-API-Key": sandbox_key})
    assert got.status_code == 200 and got.json()["timeline"][0]["status"] == "received"


def test_under_18_is_declined_without_a_pull(sandbox_key):
    young = _payload()
    young["applicant"]["dob"] = f"{datetime.now().year - 10}-01-01"
    r = client.post("/v1/referrals", json=young, headers={"X-API-Key": sandbox_key})
    assert r.status_code == 201 and r.json()["status"] == "declined"


def test_partners_cannot_see_each_others_referrals(sandbox_key):
    other = client.post("/admin/partners", json={"name": "Other Partner"}, headers=ADMIN).json()["api_key"]
    ref_id = client.post("/v1/referrals", json=_payload(), headers={"X-API-Key": sandbox_key}).json()["referral_id"]
    assert client.get(f"/v1/referrals/{ref_id}", headers={"X-API-Key": other}).status_code == 404


def test_live_key_refused_while_credit_provider_is_simulated(monkeypatch):
    from app.engine.consent import current_consent
    monkeypatch.setenv("CONSENT_APPROVED_VERSION", current_consent()[0])   # get past the consent gate
    live = client.post("/admin/partners", json={"name": "Live Partner", "mode": "live"}, headers=ADMIN).json()["api_key"]
    body = _payload()
    body["consent"]["consent_version"] = current_consent()[0]
    r = client.post("/v1/referrals", json=body, headers={"X-API-Key": live})
    assert r.status_code == 503


def test_admin_milestones_and_accuracy(sandbox_key):
    ref_id = None
    for _ in range(40):  # simulated scores are random; find one that prequalifies
        body = client.post("/v1/referrals", json=_payload(), headers={"X-API-Key": sandbox_key}).json()
        if body["status"] == "prequalified":
            ref_id = body["referral_id"]
            break
    if ref_id is None:
        pytest.skip("no seeded lender matched this profile")
    for st in ("submitted", "approved", "closing", "funded"):
        r = client.post(f"/admin/referrals/{ref_id}/status", json={"status": st}, headers=ADMIN)
        assert r.status_code == 200, r.text
    assert client.post(f"/admin/referrals/{ref_id}/status", json={"status": "approved"}, headers=ADMIN).status_code == 409
    m = client.get("/admin/referrals/metrics/lending-accuracy?include_sandbox=true", headers=ADMIN).json()
    assert m["funded"] >= 1 and m["sample_is_small"] is True


def test_revoked_key_stops_working():
    created = client.post("/admin/partners", json={"name": "Temp Partner"}, headers=ADMIN).json()
    key = created["api_key"]
    assert client.get("/v1/referrals", headers={"X-API-Key": key}).status_code == 200
    client.post(f"/admin/partners/{created['id']}/revoke", headers=ADMIN)
    assert client.get("/v1/referrals", headers={"X-API-Key": key}).status_code == 401


# ---- documents, handoff, lender status link ----------------------------------
import re  # noqa: E402

def _real_pdf():
    import io
    from pypdf import PdfWriter
    w = PdfWriter()
    w.add_blank_page(612, 792)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


PDF = _real_pdf()   # uploads are opened and re-saved now, so the test file must be a real PDF


def _prequalified(key):
    for _ in range(60):
        body = client.post("/v1/referrals", json=_payload(), headers={"X-API-Key": key}).json()
        if body["status"] == "prequalified":
            return body["referral_id"]
    pytest.skip("no seeded lender matched this profile")


def test_upload_validation_and_submit_requires_documents(sandbox_key, monkeypatch):
    sent = []
    monkeypatch.setattr("app.engine.handoff_service.send_lender_handoff_email", lambda *a: sent.append(a))
    h = {"X-API-Key": sandbox_key}
    ref = _prequalified(sandbox_key)

    bad = client.put(f"/v1/referrals/{ref}/documents/bank_statement?filename=x.exe", content=b"MZ not a pdf", headers=h)
    assert bad.status_code == 415
    assert client.put(f"/v1/referrals/{ref}/documents/nonsense?filename=x.pdf", content=PDF, headers=h).status_code == 422

    assert client.post(f"/v1/referrals/{ref}/submit", headers=h).status_code == 422   # nothing uploaded yet
    ok = client.put(f"/v1/referrals/{ref}/documents/bank_statement?filename=jan.pdf", content=PDF, headers=h)
    assert ok.status_code == 201 and "bank_statement" not in ok.json()["missing"]
    assert sent == []   # nothing emailed before submit


def test_full_handoff_and_lender_link_flow(sandbox_key, monkeypatch):
    sent = []
    monkeypatch.setattr("app.engine.handoff_service.send_lender_handoff_email", lambda *a: sent.append(a))
    monkeypatch.setenv("TEST_RECIPIENT_EMAIL", "inbox@example.com")   # sandbox referrals go here, never to a lender
    h = {"X-API-Key": sandbox_key}
    ref = _prequalified(sandbox_key)
    # Upload whatever this lender's document list asks for.
    missing = ["bank_statement"]
    while missing:
        t = missing[0]
        up = client.put(f"/v1/referrals/{ref}/documents/{t}?filename={t}.pdf", content=PDF, headers=h)
        assert up.status_code == 201
        missing = up.json()["missing"]

    r = client.post(f"/v1/referrals/{ref}/submit", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "submitted"
    assert client.post(f"/v1/referrals/{ref}/submit", headers=h).json()["idempotent_replay"] is True
    assert len(sent) == 1 and sent[0][0] == "inbox@example.com"
    token = re.search(r"/lender-status/([\w-]+)", sent[0][3]).group(1)

    # GET only shows the page; it must not change anything (email scanners open links).
    page = client.get(f"/lender-status/{token}")
    assert page.status_code == 200 and "no-store" in page.headers["cache-control"]
    assert client.get(f"/v1/referrals/{ref}", headers=h).json()["status"] == "submitted"

    assert client.post(f"/lender-status/{token}", content="status=declined").status_code == 422   # reason required
    assert client.post(f"/lender-status/{token}", content="status=approved").status_code == 200
    assert client.post(f"/lender-status/{token}", content="status=lender_received").status_code == 409   # no going back
    done = client.post(f"/lender-status/{token}", content="status=declined&reason_code=collateral")
    assert done.status_code == 200
    assert client.get(f"/lender-status/{token}").status_code == 404   # link retired after a final outcome
    assert client.get("/lender-status/not-a-real-token").status_code == 404

    m = client.get("/admin/referrals/metrics/lending-accuracy?include_sandbox=true", headers=ADMIN).json()
    assert m["decline_reasons"].get("collateral", 0) >= 1


# ---- loan range + hosted widget ----------------------------------------------
import json  # noqa: E402


def test_likely_range_appears_when_lender_has_limits(sandbox_key):
    lenders = client.get("/admin/lenders/", headers=ADMIN).json()["lenders"]
    for l in lenders:
        client.patch(f"/admin/lenders/{l['id']}", json={"min_loan_amount": 50000, "max_loan_amount": 500000}, headers=ADMIN)
    assert client.patch(f"/admin/lenders/{lenders[0]['id']}",
                        json={"min_loan_amount": 9, "max_loan_amount": 1}, headers=ADMIN).status_code == 422
    for _ in range(60):
        body = client.post("/v1/referrals", json=_payload(), headers={"X-API-Key": sandbox_key}).json()
        if body["status"] == "prequalified":
            assert body["prequalification"]["likely_range"] == {"min": 50000, "max": 500000}
            break
    big = _payload()
    big["loan"]["amount"] = 5_000_000
    assert client.post("/v1/referrals", json=big, headers={"X-API-Key": sandbox_key}).json()["status"] == "no_match"


def _widget_body(**over):
    p = _payload()
    body = {"applicant": p["applicant"], "business": p["business"], "loan": p["loan"],
            "signer_name": "Test Owner", "consent_accepted": True}
    body.update(over)
    return body


def test_widget_session_and_submit_flow(sandbox_key):
    h = {"X-API-Key": sandbox_key}
    assert client.post("/v1/widget-sessions", json={"prefill": {"ssn": "1"}}, headers=h).status_code == 422
    assert client.post("/v1/widget-sessions", json={"allowed_origin": "https://evil.com/x"}, headers=h).status_code == 422

    s = client.post("/v1/widget-sessions", headers=h, json={
        "external_ref": "w-1", "allowed_origin": "https://app.partner.com", "prefill": {"first_name": "Pat"}})
    assert s.status_code == 201, s.text
    token = s.json()["token"]

    page = client.get(f"/widget/{token}")
    assert page.status_code == 200 and "Pat" in page.text
    csp = page.headers["content-security-policy"]
    assert "frame-ancestors https://app.partner.com" in csp and "unsafe-inline" not in csp
    assert "style=" not in page.text.replace("style nonce", "")        # CSP blocks inline style attributes

    assert client.post(f"/widget/{token}/submit", json=_widget_body(consent_accepted=False)).status_code == 422
    done = client.post(f"/widget/{token}/submit", json=_widget_body())
    assert done.status_code == 200, done.text
    assert client.post(f"/widget/{token}/submit", json=_widget_body()).status_code == 409   # single use

    result = client.get(f"/widget/{token}")
    assert result.status_code == 200 and ("may qualify" in result.text or "couldn't match" in result.text)
    refs = client.get("/v1/referrals?external_ref=w-1", headers=h).json()["referrals"]
    assert len(refs) == 1


def test_widget_bad_tokens_and_embed_script():
    assert client.get("/widget/not-a-token").status_code == 404
    assert client.post("/widget/not-a-token/submit", json={}).status_code == 404
    js = client.get("/widget/embed.js")
    assert js.status_code == 200 and "CapitalGooseWidget" in js.text


def test_live_widget_sessions_blocked_until_consent_text_approved(monkeypatch):
    monkeypatch.delenv("CONSENT_TEXT_APPROVED", raising=False)
    live = client.post("/admin/partners", json={"name": "Live Widget Partner", "mode": "live"}, headers=ADMIN).json()["api_key"]
    assert client.post("/v1/widget-sessions", json={}, headers={"X-API-Key": live}).status_code == 503


def test_lender_loan_limits_validation_and_clearing():
    made = client.post("/admin/lenders/", json={"name": "Limit Test Bank", "min_loan_amount": 25000,
                                                "max_loan_amount": 400000}, headers=ADMIN)
    assert made.status_code in (200, 201), made.text
    lid = made.json()["id"]
    assert client.post("/admin/lenders/", json={"name": "Bad Limit Bank", "min_loan_amount": -5}, headers=ADMIN).status_code == 422
    assert client.patch(f"/admin/lenders/{lid}", json={"max_loan_amount": 0}, headers=ADMIN).status_code == 422
    assert client.patch(f"/admin/lenders/{lid}", json={"min_loan_amount": 500000}, headers=ADMIN).status_code == 422   # min above max
    cleared = client.patch(f"/admin/lenders/{lid}", json={"min_loan_amount": None, "max_loan_amount": None}, headers=ADMIN)
    assert cleared.status_code == 200
    assert cleared.json()["min_loan_amount"] is None and cleared.json()["max_loan_amount"] is None   # blank = no limit


def test_seeded_loan_limits_match_what_the_lenders_told_us():
    from app.main import SEED_LENDERS
    limits = {l["name"]: (l.get("min_loan_amount"), l.get("max_loan_amount")) for l in SEED_LENDERS}
    assert limits["AFN (Advance Financial)"] == (10_000, 5_000_000)
    assert limits["Celtic Bank"] == (50_000, 5_000_000)
    assert limits["United Midwest"] == (20_000, 150_000)
    assert limits["South State Bank"] == (20_000, 500_000)
    assert limits["HTB"] == (20_000, 500_000)
    assert limits["Scale Bank"] == (None, None)     # not confirmed yet: no limit enforced
    for lo, hi in limits.values():
        assert lo is None or hi is None or lo <= hi


def test_consent_endpoint_and_live_referrals_need_current_approved_wording(monkeypatch):
    from app.engine.consent import current_consent
    monkeypatch.setenv("CREDIT_PROVIDER", "self_reported")
    live = client.post("/admin/partners", json={"name": "Live SR Partner", "mode": "live"}, headers=ADMIN).json()["api_key"]
    got = client.get("/v1/consent", headers={"X-API-Key": live}).json()
    assert got["consent_version"] == current_consent()[0] and got["approved"] is False
    body = _payload()
    body["applicant"]["credit_band"] = "720_plus"
    body["consent"]["consent_version"] = got["consent_version"]
    monkeypatch.delenv("CONSENT_APPROVED_VERSION", raising=False)
    assert client.post("/v1/referrals", json=body, headers={"X-API-Key": live}).status_code == 503   # not approved yet
    monkeypatch.setenv("CONSENT_APPROVED_VERSION", got["consent_version"])
    body["consent"]["consent_version"] = "some-old-wording"
    assert client.post("/v1/referrals", json=body, headers={"X-API-Key": live}).status_code == 422   # wrong wording
    body["consent"]["consent_version"] = got["consent_version"]
    body["external_ref"] = "live-sr-1"
    r = client.post("/v1/referrals", json=body, headers={"X-API-Key": live})
    assert r.status_code == 201, r.text
    assert r.json()["prequalification"]["credit_basis"] == "self_reported"


def test_widget_shows_self_reported_wording(monkeypatch, sandbox_key):
    monkeypatch.setenv("CREDIT_PROVIDER", "self_reported")
    token = client.post("/v1/widget-sessions", json={}, headers={"X-API-Key": sandbox_key}).json()["token"]
    page = client.get(f"/widget/{token}").text
    assert "does not obtain my credit report" in page


def test_all_seeded_lenders_enabled_but_unverified_or_unreachable_never_match():
    from app.db.session import SessionLocal
    from app.models.application import Application
    from app.models.bank_profile import BankProfile
    from app.services.eligibility_service import evaluate_lenders
    db = SessionLocal()
    try:
        seeded = db.query(BankProfile).filter(BankProfile.name.in_(["KeyBank", "TD Bank", "Celtic Bank", "HTB"])).all()
        assert seeded and all(l.active and l.verified for l in seeded)
        db.add(BankProfile(name="Unverified Test Bank", contact_email="x@example.com", min_credit_score=300,
                           max_credit_score=850, allowed_states="ALL", verified=False, active=True))
        app_row = Application(name="Test", email="t@example.com", loan_amount=100_000, status="test")
        db.add(app_row)
        db.commit()
        fin = {"years_in_business": 10, "annual_revenue": 5_000_000, "annual_net_operating_income": 2_000_000,
               "annual_debt_payments": 10_000, "dscr": 200.0}
        names = {l.name for l in evaluate_lenders(db, app_row.id, 800, "GA", fin, True, 100_000)}
        assert "Unverified Test Bank" not in names
        assert "KeyBank" not in names and "TD Bank" not in names   # no contact email / states yet
    finally:
        db.close()


def test_readiness_endpoint():
    r = client.get("/admin/readiness", headers=ADMIN)
    assert r.status_code == 200 and isinstance(r.json()["problems"], list)
    assert client.get("/admin/readiness").status_code == 401


# ---- direct customers (capitalgoose.io -> /apply) -----------------------------

def _go_live(monkeypatch):
    from app.engine.consent import current_consent
    monkeypatch.setenv("CREDIT_PROVIDER", "self_reported")
    monkeypatch.setenv("CONSENT_APPROVED_VERSION", current_consent()[0])


def test_apply_paused_until_consent_approved(monkeypatch):
    monkeypatch.setenv("CREDIT_PROVIDER", "self_reported")
    monkeypatch.delenv("CONSENT_APPROVED_VERSION", raising=False)
    monkeypatch.delenv("CONSENT_TEXT_APPROVED", raising=False)
    assert client.get("/apply").status_code == 503
    assert client.post("/apply/start").status_code == 503


def test_apply_page_does_not_create_sessions_on_get(monkeypatch):
    _go_live(monkeypatch)
    from app.db.session import SessionLocal
    from app.models.partner import WidgetSession
    db = SessionLocal()
    before = db.query(WidgetSession).count()
    r = client.get("/apply?name=Jane%20Doe")
    assert r.status_code == 200 and "/apply/start" in r.text and "noindex" in r.text
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert db.query(WidgetSession).count() == before   # crawlers following the link create nothing
    db.close()


def test_direct_customer_full_flow(monkeypatch):
    _go_live(monkeypatch)
    emails = []
    monkeypatch.setattr("app.services.email_service.send_email", lambda *a, **k: emails.append((a, k)))
    start = client.post("/apply/start?name=Jane%20Q%20Doe&email=jane@example.com&business_type=Restaurant"
                        "&amount=150000&junk=<script>", headers={"Accept": "application/json"})
    assert start.status_code == 201, start.text
    url = start.json()["url"]
    token = url.rsplit("/", 1)[1]

    page = client.get(url)
    assert page.status_code == 200
    assert "<body class='cg'" in page.text and "alt='Capital Goose'" in page.text and "Provided on behalf of" not in page.text
    assert "font-src 'self'; img-src https://capitalgoose.io" in page.headers["content-security-policy"]
    assert "Jane" in page.text and "Q Doe" in page.text and "150000" in page.text
    assert "value='restaurant' selected" in page.text and "<script>" not in page.text.split("<script nonce")[0]
    assert "We do not pull your credit report" in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]

    body = _widget_body()
    body["business"]["industry"] = "restaurant"
    body["applicant"]["email"] = "jane@example.com"
    body["applicant"]["first_name"] = "Jane"
    body["applicant"]["credit_band"] = "720_plus"
    done = client.post(f"{url}/submit", json=body)
    assert done.status_code == 200, done.text

    # One result email, with a private link back to the same page.
    assert len(emails) == 1
    (to, subject, html), _ = emails[0]
    assert to == "jane@example.com" and token in html and "Capital Goose" in subject

    from app.db.session import SessionLocal
    from app.engine.lender_links import hash_link_token
    from app.models.partner import Partner, Referral, WidgetSession
    db = SessionLocal()
    sess = db.query(WidgetSession).filter(WidgetSession.token_hash == hash_link_token(token)).one()
    expires = sess.expires_at if sess.expires_at.tzinfo else sess.expires_at.replace(tzinfo=timezone.utc)
    assert expires - datetime.now(timezone.utc) > timedelta(days=6)        # a week to come back
    ref = db.query(Referral).filter(Referral.id == sess.referral_id).one()
    partner = db.query(Partner).filter(Partner.id == ref.partner_id).one()
    assert partner.name == "Capital Goose Direct" and partner.mode == "live"
    assert ref.industry == "restaurant" if hasattr(ref, "industry") else True
    db.close()

    result = client.get(url)
    if "may qualify" in result.text:
        assert "We emailed you a private link" in result.text


def test_partner_widget_keeps_partner_wording(sandbox_key):
    token = client.post("/v1/widget-sessions", json={"prefill": {"industry": "retail"}},
                        headers={"X-API-Key": sandbox_key}).json()["token"]
    page = client.get(f"/widget/{token}").text
    assert "Provided on behalf of Test Partner" in page and "class='brand'" not in page
    assert "value='retail' selected" in page


def test_legacy_cognito_intake_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("LEGACY_INTAKE_DISABLED", "true")
    assert client.post("/webhooks/zapier-application", json={}).status_code == 410
    assert client.post("/webhooks/cognito-application?key=x", json={}).status_code == 410
    monkeypatch.delenv("LEGACY_INTAKE_DISABLED")
    assert client.post("/webhooks/zapier-application", json={}).status_code == 401   # back to normal auth


def test_prefill_mapping_is_safe():
    from app.api.apply import prefill_from_params
    out = prefill_from_params({"name": "Ann Lee", "business_type": "E-commerce store", "amount": "75000",
                               "ssn": "123", "dob": "1990-01-01", "email": "a@b.co"})
    assert out == {"first_name": "Ann", "last_name": "Lee", "industry": "ecommerce", "loan_amount": "75000",
                   "email": "a@b.co"}


# ---- after the file is sent: live status, lender requests, next lender ----------------------

def _capture(monkeypatch):
    sent = {"email": [], "handoff": []}
    monkeypatch.setattr("app.services.email_service.send_email", lambda *a, **k: sent["email"].append(a))
    monkeypatch.setattr("app.engine.handoff_service.send_lender_handoff_email", lambda *a: sent["handoff"].append(a))
    return sent


def _direct_submitted(monkeypatch, sent):
    _go_live(monkeypatch)
    url = client.post("/apply/start?name=Sam%20Rivera&email=sam@example.com",
                      headers={"Accept": "application/json"}).json()["url"]
    body = _widget_body()
    body["applicant"].update({"first_name": "Sam", "last_name": "Rivera", "email": "sam@example.com",
                              "credit_band": "720_plus"})
    body["business"].update({"industry": "retail", "annual_revenue": 3_000_000,
                             "annual_net_operating_income": 900_000, "annual_debt_payments": 50_000, "years_in_business": 8})
    body["loan"]["amount"] = 150_000
    assert client.post(f"{url}/submit", json=body).status_code == 200
    page = client.get(url).text
    if "may qualify" not in page:
        pytest.skip("no lender matched this profile")
    for doc in sorted(set(re.findall(r"data-doc='([a-z0-9_]+)'", page))):
        assert client.put(f"{url}/documents/{doc}?filename={doc}.pdf", content=PDF).status_code == 201
    assert client.post(f"{url}/send").status_code == 200, client.get(url).text[-500:]
    status_url = sent["handoff"][-1][3]
    return url, "/lender-status/" + status_url.rsplit("/", 1)[1]


def test_direct_applicant_tracker_requests_and_next_lender(monkeypatch):
    sent = _capture(monkeypatch)
    url, lender_url = _direct_submitted(monkeypatch, sent)

    # 1. Live status: the send itself emails the applicant, and the page is now a tracker.
    subjects = [a[1] for a in sent["email"]]
    assert any("Sent to" in s for s in subjects), subjects
    page = client.get(url).text
    assert "Sent to" in page and "We email you whenever this changes" in page and "History" in page

    # 2. The lender asks for a document through us; the applicant is emailed a link to answer.
    lp = client.get(lender_url).text
    assert "Applicant" in lp and "Send to applicant" in lp
    n = len(sent["email"])
    r = client.post(f"{lender_url}/applicant", content="doc_type=debt_schedule&body=Please+add+your+debt+schedule",
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200 and "sent to the applicant" in r.text
    to, subject, html = sent["email"][n]
    assert to == "sam@example.com" and "needs something" in subject and "/widget/" in html
    page = client.get(url).text
    assert "asked for" in page and "data-doc='debt_schedule'" in page

    # The applicant can upload only what was asked for, and the lender hears about it.
    assert client.put(f"{url}/documents/balance_sheet?filename=b.pdf", content=PDF).status_code == 409
    n = len(sent["email"])
    assert client.put(f"{url}/documents/debt_schedule?filename=d.pdf", content=PDF).status_code == 201
    assert any("Applicant update" in a[1] for a in sent["email"][n:])
    assert "data-doc='debt_schedule'" not in client.get(url).text          # request resolved
    assert "(uploaded)" in client.get(lender_url).text

    # Messages both ways.
    n = len(sent["email"])
    assert client.post(f"{url}/messages", json={"body": "Sent it - anything else?"}).status_code == 200
    assert any("Applicant update" in a[1] for a in sent["email"][n:])
    assert "Sent it - anything else?" in client.get(lender_url).text

    # 3. Lender declines: applicant is emailed and offered the next-best lender, if there is one.
    n = len(sent["email"])
    from app.engine.lender_links import REASON_CODES
    reason = next(iter(REASON_CODES))
    r = client.post(lender_url, content=f"status=declined&reason_code={reason}",
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200
    assert any("Not approved" in a[1] for a in sent["email"][n:])
    page = client.get(url).text
    assert "Not approved by" in page
    if "Send my file to" not in page:
        pytest.skip("only one lender fit this profile")
    nxt = re.search(r"data-lender='([^']+)'", page).group(1)
    assert client.post(f"{url}/next-lender", json={"lender": nxt}).status_code == 422          # consent needed
    assert client.post(f"{url}/next-lender", json={"lender": "Nope Bank", "consent_accepted": True}).status_code == 422
    handoffs = len(sent["handoff"])
    r = client.post(f"{url}/next-lender", json={"lender": nxt, "consent_accepted": True})
    assert r.status_code == 200, r.text
    page = client.get(url).text
    if f"Sent to {nxt}" in page:
        assert len(sent["handoff"]) == handoffs + 1      # documents carried over, sent straight away
    else:
        assert "upload your documents" in page            # that lender wants more documents first

    from app.db.session import SessionLocal
    from app.models.partner import Consent, Referral
    db = SessionLocal()
    child = db.query(Referral).filter(Referral.lender_name == nxt, Referral.parent_referral_id.isnot(None)) \
        .order_by(Referral.id.desc()).first()
    assert child is not None
    consent = db.query(Consent).filter(Consent.referral_id == child.id).one()
    assert consent.consent_version.endswith("+next-lender-v1")
    db.close()
    # The history covers both lenders.
    assert "Not approved by" in page and nxt in page


def test_lender_cannot_message_partner_applicants(monkeypatch, sandbox_key):
    from app.db.session import SessionLocal
    from app.engine import applicant_service as AS
    from app.models.partner import Referral
    ref_id = _prequalified(sandbox_key)
    db = SessionLocal()
    ref = db.query(Referral).filter(Referral.public_id == ref_id).one()
    assert not AS.can_message(db, ref)
    with pytest.raises(PermissionError):
        AS.lender_message(db, ref, "hi", "Bank")
    db.close()


def test_per_lender_document_list():
    lenders = client.get("/admin/lenders", headers=ADMIN).json()
    lender = next(l for l in (lenders if isinstance(lenders, list) else lenders["lenders"]) if l["name"] == "Celtic Bank")
    bad = client.patch(f"/admin/lenders/{lender['id']}", json={"required_doc_types": ["tarot_reading"]}, headers=ADMIN)
    assert bad.status_code == 422
    ok = client.patch(f"/admin/lenders/{lender['id']}", json={"required_doc_types": ["bank_statement", "debt_schedule"]},
                      headers=ADMIN)
    assert ok.status_code == 200 and ok.json()["required_doc_types"] == ["bank_statement", "debt_schedule"]
    from app.engine.documents import required_doc_types
    import json as _json
    assert required_doc_types(True, _json.dumps(["bank_statement", "debt_schedule"])) == \
        ["bank_statement", "debt_schedule", "personal_financial_statement"]
    assert client.patch(f"/admin/lenders/{lender['id']}", json={"required_doc_types": []}, headers=ADMIN).json()[
        "required_doc_types"] == []


def test_seeded_lenders_have_document_lists():
    from app.engine.lender_documents import LENDER_DOC_LISTS
    lenders = client.get("/admin/lenders", headers=ADMIN).json()
    lenders = lenders if isinstance(lenders, list) else lenders["lenders"]
    by_name = {l["name"]: l for l in lenders}
    assert by_name["United Midwest"]["required_doc_types"] == LENDER_DOC_LISTS["United Midwest"]
    assert "sba_form_1919" in by_name["HTB"]["required_doc_types"]


def test_document_list_explains_each_document(monkeypatch):
    sent = _capture(monkeypatch)
    _go_live(monkeypatch)
    url = client.post("/apply/start", headers={"Accept": "application/json"}).json()["url"]
    body = _widget_body()
    body["applicant"]["credit_band"] = "720_plus"
    body["business"].update({"annual_revenue": 3_000_000, "annual_net_operating_income": 900_000,
                             "annual_debt_payments": 50_000, "years_in_business": 8})
    body["loan"]["amount"] = 150_000
    client.post(f"{url}/submit", json=body)
    page = client.get(url).text
    if "may qualify" not in page:
        pytest.skip("no lender matched this profile")
    from app.engine.documents import DOC_HINTS
    for doc in set(re.findall(r"data-doc='([a-z0-9_]+)'", page)):
        assert DOC_HINTS[doc].split(":")[0][:30] in page.replace("&#x27;", "'")
    if "data-doc='sba_form_1919'" in page:
        assert "sba.gov/document/sba-form-1919" in page


def test_lender_summary_live_versions_and_first_nudge(monkeypatch):
    sent = _capture(monkeypatch)
    url, lender_url = _direct_submitted(monkeypatch, sent)

    # The lender sees a one-page summary first: request, business, figures, credit range, documents.
    lp = client.get(lender_url).text
    assert "File summary" in lp and "Existing debt coverage" in lp and "18.0x" in lp
    assert "self-reported, not verified" in lp and "Why it matched your criteria" in lp
    assert re.search(r"Documents \((\d+) of \1 received\)", lp)
    assert "Sam" not in lp.split("File summary")[1].split("Update this file")[0]   # no personal details
    assert "id='live'" in lp and "/version" in lp

    # Live updates: both sides' version changes when the other side acts.
    v_app = client.get(f"{url}/version").json()["v"]
    v_lender = client.get(f"{lender_url}/version").json()["v"]
    client.post(f"{lender_url}/applicant", content="body=Quick+question",
                headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert client.get(f"{url}/version").json()["v"] != v_app
    assert client.get(f"{lender_url}/version").json()["v"] != v_lender
    assert client.get("/lender-status/not-a-token/version").status_code == 404
    page = client.get(url).text
    assert "id='live'" in page and "within one business day" in page

    # One business day later, a lender that hasn't confirmed receipt gets a nudge (once).
    from app.db.session import SessionLocal
    from app.engine.followup_service import run_due
    from app.models.partner import FollowUp, Referral, StatusEvent
    import app.engine.followup_service as FSV
    reminders = []
    monkeypatch.setattr(FSV, "send_lender_reminder_email", lambda *a: reminders.append(a))
    db = SessionLocal()
    token = url.rsplit("/", 1)[1]
    from app.engine.lender_links import hash_link_token
    from app.models.partner import WidgetSession
    ref = db.query(Referral).filter(Referral.id == db.query(WidgetSession).filter(
        WidgetSession.token_hash == hash_link_token(token)).one().referral_id).one()
    submitted = db.query(StatusEvent).filter(StatusEvent.referral_id == ref.id, StatusEvent.status == "submitted").one().created_at
    submitted = submitted if submitted.tzinfo else submitted.replace(tzinfo=timezone.utc)
    later = submitted + timedelta(days=4)            # at least one business day, whatever the weekday
    run_due(db, now=later)
    run_due(db, now=later)
    kinds = [f.kind for f in db.query(FollowUp).filter(FollowUp.referral_id == ref.id).all()]
    mine = [r for r in reminders if r[2] == ref.public_id]
    assert kinds.count("lender_d1") == 1 and len(mine) == 1 and mine[0][4] == 0
    db.close()


def test_first_nudge_email_wording(monkeypatch):
    sent = []
    monkeypatch.setattr("app.services.email_service.send_email", lambda *a, **k: sent.append(a))
    from app.services.email_service import send_lender_reminder_email
    send_lender_reminder_email("bank@example.com", "Celtic Bank", "ref_x", "https://x/lender-status/t", 0)
    assert "yesterday" in sent[0][2] and "waiting to hear that it arrived" in sent[0][2]
    send_lender_reminder_email("bank@example.com", "Celtic Bank", "ref_x", "https://x/lender-status/t", 2)
    assert "2 week(s) ago" in sent[1][2]


# ---- request limits and upload cleaning ---------------------------------------
def _pdf_with(js=False, attach=False, password=None):
    import io
    from pypdf import PdfWriter
    w = PdfWriter()
    w.add_blank_page(612, 792)
    if js:
        w.add_js("app.alert('x');")
    if attach:
        w.add_attachment("payload.exe", b"MZPAYLOAD" * 20)
    if password:
        w.encrypt(user_password=password, owner_password="o")
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def test_client_ip_prefers_railway_real_ip():
    from starlette.requests import Request
    from app.core.client_ip import client_ip
    req = lambda h: Request({"type": "http", "headers": [(k.encode(), v.encode()) for k, v in h.items()], "client": ("10.0.0.9", 1)})
    assert client_ip(req({"x-real-ip": "203.0.113.5", "x-forwarded-for": "1.1.1.1"})) == "203.0.113.5"
    assert client_ip(req({"x-forwarded-for": "198.51.100.7, 10.0.0.1"})) == "198.51.100.7"
    assert client_ip(req({})) == "10.0.0.9"


def test_bank_login_is_rate_limited_per_address():
    ip = {"X-Real-IP": "203.0.113.10"}
    body = {"email": "nobody@example.com", "password": "wrong-password-123"}
    codes = [client.post("/bank-portal/login", json=body, headers=ip).status_code for _ in range(12)]
    assert codes[:10] == [401] * 10 and codes[10] == 429
    # another visitor is unaffected
    assert client.post("/bank-portal/login", json=body, headers={"X-Real-IP": "203.0.113.11"}).status_code == 401


def test_guessing_the_admin_key_gets_blocked():
    ip = {"X-Real-IP": "203.0.113.20"}
    codes = [client.get("/admin/referrals", headers={**ip, "X-Admin-Key": f"guess-{i}"}).status_code for i in range(21)]
    assert codes[:20] == [401] * 20 and codes[20] == 429
    # blocked even with the right key, for the rest of the window
    assert client.get("/admin/referrals", headers={**ip, **ADMIN}).status_code == 429
    assert client.get("/admin/referrals", headers={"X-Real-IP": "203.0.113.21", **ADMIN}).status_code == 200


def test_guessing_links_gets_blocked_and_headers_are_set():
    ip = {"X-Real-IP": "203.0.113.30"}
    codes = [client.get(f"/lender-status/guess{i}", headers=ip).status_code for i in range(31)]
    assert codes[:30] == [404] * 30 and codes[30] == 429
    assert client.get("/checkin/another-guess", headers=ip).status_code == 429   # same address, other link type
    r = client.get("/lender-status/fresh", headers={"X-Real-IP": "203.0.113.31"})
    assert r.status_code == 404
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["referrer-policy"] in ("no-referrer", "same-origin")


def test_uploads_are_cleaned_and_bad_pdfs_refused(sandbox_key):
    from app.db.session import SessionLocal
    from app.models.document_blob import DocumentBlob
    from app.services.crypto_service import decrypt_bytes
    h = {"X-API-Key": sandbox_key}
    ref = _prequalified(sandbox_key)
    up = client.put(f"/v1/referrals/{ref}/documents/bank_statement?filename=s.pdf", content=_pdf_with(js=True, attach=True), headers=h)
    assert up.status_code == 201, up.text
    db = SessionLocal()
    try:
        stored = decrypt_bytes(db.query(DocumentBlob).filter(DocumentBlob.id == up.json()["document_id"]).one().content)
    finally:
        db.close()
    assert stored.startswith(b"%PDF") and b"/JavaScript" not in stored and b"MZPAYLOAD" not in stored
    locked = client.put(f"/v1/referrals/{ref}/documents/government_id?filename=id.pdf", content=_pdf_with(password="pw"), headers=h)
    assert locked.status_code == 422 and "password" in locked.json()["detail"]
    fake = client.put(f"/v1/referrals/{ref}/documents/government_id?filename=id.pdf", content=b"%PDF-1.4\n% fake\n", headers=h)
    assert fake.status_code == 422 and "couldn't open" in fake.json()["detail"]


def test_brand_only_for_direct_applicants_and_fonts_served(sandbox_key):
    # a partner's embedded widget keeps the neutral look and the strict image/font policy
    token = client.post("/v1/widget-sessions", json={}, headers={"X-API-Key": sandbox_key}).json()["token"]
    page = client.get(f"/widget/{token}")
    assert page.status_code == 200
    assert "<body class=''" in page.text and "capitalgoose.io/wp-content" not in page.text
    assert "img-src" not in page.headers["content-security-policy"]
    f = client.get("/static/fonts/inter-latin-400-normal.woff2")
    assert f.status_code == 200 and f.headers["content-type"] == "font/woff2" and f.content[:4] == b"wOF2"
    assert client.get("/static/fonts/../../main.py").status_code == 404
    assert client.get("/static/fonts/nope.woff2").status_code == 404


def test_branded_status_email_has_tracker():
    from app.api.brand import email_html
    html = email_html("Under review", "Maria", ["Celtic Bank received your file."], "https://x/widget/t",
                      "See your status", eyebrow="Update", status="lender_received")
    assert "WHERE YOUR FILE STANDS" in html and ">Under review</span>" in html and "info@capitalgoose.io" in html
    assert "Hi Maria," in html and "See your status" in html



def test_unfinished_documents_reminders(monkeypatch):
    _go_live(monkeypatch)
    emails = []
    monkeypatch.setattr("app.services.email_service.send_email", lambda *a, **k: emails.append(a))
    url = client.post("/apply/start?name=Rae%20Lin&email=rae@example.com&business_type=Restaurant",
                      headers={"Accept": "application/json"}).json()["url"]
    body = _widget_body()
    body["business"]["industry"] = "restaurant"
    body["applicant"]["email"] = "rae@example.com"
    body["applicant"]["credit_band"] = "720_plus"
    assert client.post(f"{url}/submit", json=body).status_code == 200
    assert client.put(f"{url}/documents/bank_statement?filename=s.pdf", content=PDF).status_code == 201
    emails.clear()

    from app.db.session import SessionLocal
    from app.engine.followup_service import run_doc_reminders
    from app.models.partner import Referral
    db = SessionLocal()
    try:
        ref = db.query(Referral).order_by(Referral.id.desc()).first()
        assert ref.status == "prequalified"
        created = ref.created_at if ref.created_at.tzinfo else ref.created_at.replace(tzinfo=timezone.utc)
        rae = lambda: [e for e in emails if e[0] == "rae@example.com"]
        run_doc_reminders(db, now=created + timedelta(hours=2))
        assert rae() == []
        run_doc_reminders(db, now=created + timedelta(hours=26))
        run_doc_reminders(db, now=created + timedelta(hours=27))                     # at most once
        assert len(rae()) == 1
        to, subject, html = rae()[-1]
        assert subject.startswith("1 of ") and "Finish my documents" in html and "/widget/" in html
        assert "last reminder" not in html and "SBA forms come pre-filled" in html
        run_doc_reminders(db, now=created + timedelta(days=3, hours=1))
        assert len(rae()) == 2 and "This is our last reminder" in rae()[-1][2]
        run_doc_reminders(db, now=created + timedelta(days=5))
        assert len(rae()) == 2
    finally:
        db.close()


def _fake_form(text_names, box_names):
    """A tiny fillable PDF with the given text fields and checkboxes (stands in for the SBA forms)."""
    import io
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject, TextStringObject
    w = PdfWriter()
    page = w.add_blank_page(612, 792)
    fields = ArrayObject()
    for i, n in enumerate(list(text_names) + list(box_names)):
        is_box = n in box_names
        d = DictionaryObject({
            NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Widget"),
            NameObject("/FT"): NameObject("/Btn" if is_box else "/Tx"), NameObject("/T"): TextStringObject(n),
            NameObject("/Rect"): ArrayObject([NumberObject(20), NumberObject(700 - 20 * i), NumberObject(300), NumberObject(715 - 20 * i)]),
            NameObject("/P"): page.indirect_reference,
        })
        if is_box:
            d[NameObject("/V")] = NameObject("/Off")
            d[NameObject("/AS")] = NameObject("/Off")
        fields.append(w._add_object(d))
    page[NameObject("/Annots")] = fields
    w._root_object[NameObject("/AcroForm")] = DictionaryObject({NameObject("/Fields"): fields})
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def test_sba_form_values_only_use_what_the_applicant_gave():
    from app.engine.sba_forms import values_for
    data = {"name": "Rae Lin", "email": "rae@example.com", "phone": "(404) 555-0100", "street": "1 Main St",
            "city": "Atlanta", "state": "GA", "zip": "30308", "business_name": "Lin Bakery LLC",
            "years_in_business": 6, "loan_amount": 150000, "loan_type": "working_capital"}
    t, boxes = values_for("sba_form_1919", data)
    assert t["applicantname"] == "Lin Bakery LLC" and t["ownHome1"] == "1 Main St, Atlanta, GA 30308"
    assert t["busphone"] == "404-555-0100" and t["capitalAmt"] == "150,000" and ("llc", "/On") in boxes
    assert not any(k.startswith(("q", "race", "eth", "stat", "ownTin", "ownPerc", "sig", "rep" "Sig")) for k in t)
    t, boxes = values_for("personal_financial_statement", {**data, "loan_type": "sba_7a"})
    assert t["City, State, & Zip Code"] == "Atlanta, GA 30308" and t["Print Name"] == "Rae Lin"
    assert ("7(a) loan/04 loan/Surety Bonds", "/Yes") in boxes and "Social Security No" not in t
    t, boxes = values_for("sba_form_1919", {"name": "A B", "business_name": "AB Holdings", "loan_type": "sba_7a"})
    assert boxes == [] and "capitalAmt" not in t                  # no guessing an entity type or purpose


def test_prefilled_sba_form_download(monkeypatch):
    import io
    from pypdf import PdfReader
    from app.engine import sba_forms
    _go_live(monkeypatch)
    monkeypatch.setattr("app.services.email_service.send_email", lambda *a, **k: None)
    blank = _fake_form(["applicantname", "pocEmail", "ownHome1", "busphone", "capitalAmt"], ["llc", "workCap"])
    monkeypatch.setattr(sba_forms, "_blank", lambda doc_type: blank)
    url = client.post("/apply/start?name=Rae%20Lin&email=rae2@example.com&business_type=Restaurant",
                      headers={"Accept": "application/json"}).json()["url"]
    body = _widget_body()
    body["business"].update(industry="restaurant", legal_name="Lin Bakery LLC")
    body["applicant"].update(email="rae2@example.com", credit_band="720_plus", phone="404-555-0100")
    body["applicant"]["address"].update(street="1 Main St", city="Atlanta", state="GA", zip="30308")
    body["loan"].update(type="working_capital", amount=150000)
    assert client.post(f"{url}/submit", json=body).status_code == 200
    page = client.get(url).text
    path = url.split("testserver")[-1] if "testserver" in url else url
    if "sba_form_1919" in page:
        assert f"{path}/forms/sba_form_1919.pdf" in page and "__FORMS__" not in page
    r = client.get(f"{url}/forms/sba_form_1919.pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert "attachment" in r.headers["content-disposition"]
    f = {k: v.get("/V") for k, v in PdfReader(io.BytesIO(r.content)).get_fields().items()}
    assert f["applicantname"] == "Lin Bakery LLC" and f["pocEmail"] == "rae2@example.com"
    assert f["ownHome1"] == "1 Main St, Atlanta, GA 30308" and f["busphone"] == "404-555-0100"
    assert f["llc"] == "/On" and f["capitalAmt"] == "150,000"
    # the stored address is encrypted, not readable in the database
    from app.db.session import SessionLocal
    from app.models.application import Application
    db = SessionLocal()
    try:
        row = db.query(Application).filter(Application.email == "rae2@example.com").one()
        assert row.contact_enc and "Main St" not in row.contact_enc
    finally:
        db.close()
    assert client.get(f"{url}/forms/bank_statement.pdf").status_code == 404
    assert client.get("/widget/not-a-token/forms/sba_form_1919.pdf").status_code == 404

    def down(doc_type):
        raise sba_forms.FormUnavailable(doc_type)
    monkeypatch.setattr(sba_forms, "_blank", down)
    r = client.get(f"{url}/forms/personal_financial_statement.pdf", follow_redirects=False)
    assert r.status_code == 302 and "sba.gov" in r.headers["location"]


def test_application_form_supports_browser_autofill(monkeypatch):
    _go_live(monkeypatch)
    url = client.post("/apply/start?name=Ann%20Bo&email=ann@example.com", headers={"Accept": "application/json"}).json()["url"]
    page = client.get(url).text
    for name, token in [("first_name", "given-name"), ("last_name", "family-name"), ("email", "email"),
                        ("phone", "tel"), ("dob", "bday"), ("street", "address-line1"), ("city", "address-level2"),
                        ("addr_state", "address-level1"), ("zip", "postal-code"), ("legal_name", "organization")]:
        assert re.search(rf"name='{name}'[^>]*autocomplete='{token}'", page), name
    assert re.search(r"name='revenue'[^>]*autocomplete='off'", page)      # business numbers never autofilled
