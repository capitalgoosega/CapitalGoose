"""
Keeping Capital Goose's own applicants (and their lender) in one place after the file is sent:

1. Live status: every lender update emails the applicant and shows on their private status page,
   which stays open while the file is active.
2. Requests and messages: the lender asks for a document or information through us; the applicant
   answers or uploads into the same file; each side is told by email. Nobody needs to go around us.
3. Second match: after a lender declines, the applicant can send the same file to the next-best
   eligible lender with one click (and a fresh consent naming that lender).

Applies to direct customers (partner "Capital Goose Direct"). Partners' applicants are kept up to
date by the partner, through webhooks.
"""
import json
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from html import escape

from app.engine import statuses as S
from app.engine.direct import is_direct
from app.engine.lender_links import LINK_TTL_DAYS, hash_link_token, new_link_token

log = logging.getLogger("capitalgoose.applicant")

# How long the applicant's private status link stays open. Renewed each time we email them.
STATUS_LINK_DAYS = 365
# The most lenders one applicant's file is sent to (first match included).
MAX_LENDERS = 3
REMATCH_CONSENT_SUFFIX = "+next-lender-v1"
# Advance consent: the applicant names backup lenders up front; on a decline we send the file on by ourselves.
# Off until the attorney approves the wording: AUTO_NEXT_LENDER=true turns it on.
AUTO_NEXT_CONSENT_VERSION = "auto-next-v1"
AUTO_NEXT_CONSENT_SUFFIX = "+" + AUTO_NEXT_CONSENT_VERSION

# What the applicant sees for each status.
APPLICANT_STATUS = {
    S.PREQUALIFIED: ("Matched", "You matched with {lender}. Upload your documents to send your file."),
    S.SUBMITTED: ("Sent to {lender}", "Your file was sent to {lender}. We've asked them to confirm they received it "
                  "within one business day, and we'll tell you the moment they do."),
    S.LENDER_RECEIVED: ("Under review", "{lender} received your file and is reviewing it."),
    S.APPROVED: ("Approved by {lender}", "{lender} marked your request as approved. They'll contact you about the "
                 "terms and next steps."),
    S.CLOSING: ("Closing", "{lender} is preparing to close your loan."),
    S.FUNDED: ("Funded", "{lender} reports that your loan has funded. Congratulations!"),
    S.DECLINED: ("Not approved by {lender}", "{lender} wasn't able to approve your request."),
    S.WITHDRAWN: ("Withdrawn", "This request was withdrawn."),
}
NOTIFY_STATUSES = {S.SUBMITTED, S.LENDER_RECEIVED, S.APPROVED, S.CLOSING, S.FUNDED, S.DECLINED}


def _now():
    return datetime.now(timezone.utc)


def _base_url():
    return os.environ.get("APP_BASE_URL", "https://capitalgoose-production.up.railway.app").rstrip("/")


def _models():
    from app.models import partner as P
    return P


# ---- the applicant's chain of referrals (one per lender tried) ----------------------------------

def chain(db, referral):
    """All referrals for this applicant, oldest first (first match, then any next-lender sends)."""
    P = _models()
    root = referral
    seen = {root.id}
    while root.parent_referral_id:
        parent = db.query(P.Referral).filter(P.Referral.id == root.parent_referral_id).first()
        if not parent or parent.id in seen:
            break
        seen.add(parent.id)
        root = parent
    out = [root]
    while True:
        child = (db.query(P.Referral).filter(P.Referral.parent_referral_id == out[-1].id)
                 .order_by(P.Referral.id.desc()).first())
        if not child or child.id in seen:
            break
        seen.add(child.id)
        out.append(child)
    return out


def latest(db, referral):
    return chain(db, referral)[-1]


def partner_of(db, referral):
    P = _models()
    return db.query(P.Partner).filter(P.Partner.id == referral.partner_id).first()


def applies_to(db, referral):
    return is_direct(partner_of(db, referral))


# ---- links and email ---------------------------------------------------------------------------

def status_link(db, referral):
    """A fresh private link to the applicant's status page. Earlier links keep working."""
    P = _models()
    token = secrets.token_urlsafe(32)
    db.add(P.WidgetSession(
        partner_id=referral.partner_id, token_hash=hash_link_token(token), external_ref="status-link",
        prefill_json="{}", expires_at=_now() + timedelta(days=STATUS_LINK_DAYS), referral_id=referral.id,
    ))
    db.commit()
    return f"{_base_url()}/widget/{token}"


def _application(db, referral):
    from app.models.application import Application
    return db.query(Application).filter(Application.id == referral.application_id).first()


def _send(db, referral, to, label, subject, html):
    from app.engine.handoff_service import HandoffError, resolve_recipient
    from app.services.email_service import send_email
    try:
        recipient, suppress = resolve_recipient(db, referral, to, label)
    except HandoffError:
        return False
    if suppress:
        return False
    send_email(recipient, subject, html, html=True)
    return True


def _wrap(first_name, paragraphs, link, link_label, heading, eyebrow=None, status=None):
    """A branded email to a direct applicant (see app/api/brand.py). Paragraphs are already escaped HTML."""
    from app.api.brand import email_html
    return email_html(heading, first_name, paragraphs, link, link_label, eyebrow=eyebrow, status=status)


def _first_name(app_row):
    return (app_row.name or "").split(" ")[0] if app_row and app_row.name else ""


def label_for(status, lender):
    title, text = APPLICANT_STATUS.get(status, (status.replace("_", " ").title(), ""))
    lender = lender or "the lender"
    return title.format(lender=lender), text.format(lender=lender)


def on_status_change(db, referral, new_status, source):
    """Called after every status change. Emails a direct applicant about lender progress."""
    try:
        if new_status not in NOTIFY_STATUSES or not applies_to(db, referral):
            return
        if new_status == S.DECLINED and source == "engine":
            return   # e.g. the age check; the applicant already saw that result on screen
        app_row = _application(db, referral)
        if not app_row or not app_row.email:
            return
        title, text = label_for(new_status, referral.lender_name)
        paras = [escape(text)]
        child = maybe_auto_next(db, referral) if new_status == S.DECLINED else None
        if child is not None:
            paras.append(f"As you asked, we sent your file to <strong>{escape(child.lender_name)}</strong>, the next "
                         "lender that fits. You don't need to do anything; we'll tell you when they confirm.")
        elif new_status == S.DECLINED and next_lenders(db, referral):
            paras.append("Another lender in our network may be a fit. You can send your file to them with one "
                         "click on your status page.")
        if new_status in (S.APPROVED, S.CLOSING, S.FUNDED, S.DECLINED, S.LENDER_RECEIVED):
            paras.append("This is not a loan approval or a commitment to lend from Capital Goose. The lender makes "
                         "all credit decisions." if new_status != S.FUNDED else "Thank you for using Capital Goose.")
        _send(db, referral, app_row.email, "applicant", f"Capital Goose update: {title}",
              _wrap(_first_name(app_row), paras, status_link(db, referral), "See your status", title,
                    eyebrow="Update", status=new_status))
    except Exception as e:   # never let a notification break a status update
        db.rollback()
        log.warning("applicant status email failed for %s: %s", getattr(referral, "public_id", "?"), type(e).__name__)


# ---- requests and messages ---------------------------------------------------------------------

def messages(db, referral):
    P = _models()
    ids = [r.id for r in chain(db, referral)]
    return db.query(P.FileMessage).filter(P.FileMessage.referral_id.in_(ids)).order_by(P.FileMessage.id).all()


def open_requests(db, referral):
    P = _models()
    return (db.query(P.FileMessage)
            .filter(P.FileMessage.referral_id == referral.id, P.FileMessage.author == "lender",
                    P.FileMessage.request_doc_type.isnot(None), P.FileMessage.resolved_at.is_(None))
            .order_by(P.FileMessage.id).all())


def can_message(db, referral):
    """Messages are open from submission until the file is funded, declined or withdrawn."""
    return applies_to(db, referral) and referral.status in (S.SUBMITTED, S.LENDER_RECEIVED, S.APPROVED, S.CLOSING)


def _lender(db, referral):
    from app.models.bank_profile import BankProfile
    return db.query(BankProfile).filter(BankProfile.name == referral.lender_name).first() if referral.lender_name else None


def lender_message(db, referral, body, author_label, doc_type=None):
    """The lender asks something (optionally a specific document). Emails the applicant."""
    from app.engine.documents import DOC_TYPES
    P = _models()
    body = (body or "").strip()[:1000]
    if doc_type and (doc_type not in DOC_TYPES):
        raise ValueError("Unknown document type")
    if not body and not doc_type:
        raise ValueError("Please write a message or choose a document to request.")
    if not can_message(db, referral):
        raise PermissionError("Messages aren't available for this file.")
    if not body:
        body = f"Please upload: {DOC_TYPES[doc_type]}."
    msg = P.FileMessage(referral_id=referral.id, author="lender", author_label=author_label, body=body,
                        request_doc_type=doc_type)
    db.add(msg)
    db.commit()
    app_row = _application(db, referral)
    if app_row and app_row.email:
        lender = referral.lender_name or "The lender"
        ask = f"{escape(lender)} asked for a document: <strong>{escape(DOC_TYPES[doc_type])}</strong>." if doc_type \
            else f"{escape(lender)} sent you a message about your request."
        _send(db, referral, app_row.email, "applicant", f"{lender} needs something from you",
              _wrap(_first_name(app_row), [ask, f"&ldquo;{escape(body)}&rdquo;",
                                           "Please answer or upload it on your status page so it reaches them right away."],
                    status_link(db, referral), "Answer or upload", f"{lender} needs something from you",
                    eyebrow="Action needed", status=referral.status))
    return msg


def _notify_lender(db, referral, what):
    """Tells the lender there's activity on a file. No applicant details in the email."""
    P = _models()
    lender = _lender(db, referral)
    if not lender or not lender.contact_email:
        return
    token, token_hash = new_link_token()
    db.add(P.LenderStatusLink(referral_id=referral.id, bank_profile_id=lender.id, token_hash=token_hash,
                              expires_at=_now() + timedelta(days=LINK_TTL_DAYS)))
    db.commit()
    html = (f"<p>Hello,</p><p>{escape(what)} on Capital Goose file <strong>{escape(referral.public_id)}</strong>.</p>"
            f"<p><a href='{_base_url()}/lender-status/{token}'>Open the file's status page</a> to read it and reply. "
            "New documents are in the secure portal with your existing access code.</p>"
            "<p>This link is private to this file; please do not forward it.</p><p>Capital Goose</p>")
    _send(db, referral, lender.contact_email, lender.name, f"Applicant update on Capital Goose file {referral.public_id}", html)


def applicant_message(db, referral, body, first_name=None):
    P = _models()
    body = (body or "").strip()[:1000]
    if not body:
        raise ValueError("Please write a message.")
    if not can_message(db, referral):
        raise PermissionError("Messages aren't available for this file.")
    msg = P.FileMessage(referral_id=referral.id, author="applicant", author_label=first_name, body=body)
    db.add(msg)
    db.commit()
    _notify_lender(db, referral, "The applicant replied")
    return msg


def can_upload_requested(db, referral, doc_type):
    return applies_to(db, referral) and any(m.request_doc_type == doc_type for m in open_requests(db, referral))


def after_requested_upload(db, referral, doc_type):
    from app.engine.documents import DOC_TYPES
    for m in open_requests(db, referral):
        if m.request_doc_type == doc_type:
            m.resolved_at = _now()
    db.commit()
    _notify_lender(db, referral, f"The applicant uploaded the {DOC_TYPES.get(doc_type, 'document').lower()} you asked for")


# ---- second match after a decline --------------------------------------------------------------

def _tried(db, referral):
    return {r.lender_name for r in chain(db, referral) if r.lender_name}


def next_lenders(db, referral):
    """Eligible lenders this applicant hasn't been sent to yet, best fit first."""
    from app.models.bank_profile import BankProfile
    from app.models.eligibility_result import LenderEligibilityResult
    links = chain(db, referral)
    if len(links) >= MAX_LENDERS:
        return []
    root = links[0]
    tried = _tried(db, referral)
    names = [r.lender_name for r in db.query(LenderEligibilityResult).filter(
        LenderEligibilityResult.application_id == root.application_id, LenderEligibilityResult.eligible == True,  # noqa: E712
    ).all() if r.lender_name not in tried]
    if not names:
        return []
    lenders = (db.query(BankProfile).filter(BankProfile.name.in_(names), BankProfile.active == True,  # noqa: E712
                                            BankProfile.verified == True,  # noqa: E712
                                            BankProfile.contact_email.isnot(None), BankProfile.contact_email != "")
               .all())
    lenders.sort(key=lambda b: (-(b.min_credit_score or 0), b.name))
    return lenders


def can_rematch(db, referral):
    return applies_to(db, referral) and referral.status == S.DECLINED and bool(next_lenders(db, referral))


def rematch(db, referral, lender_name, signer_ip=None, consent_suffix=REMATCH_CONSENT_SUFFIX):
    """
    Sends the applicant's file to the next lender: a new referral (so each lender's outcome is kept
    separately), the same answers and documents, and a new consent naming that lender.
    Returns the new referral; hands it off right away when that lender's document list is complete.
    """
    from app.engine.handoff_service import document_summary, handoff
    from app.engine.loan_range import likely_range
    from app.engine.reasons import match_reasons
    from app.engine.security import new_public_id
    from app.models.application import Application
    from app.models.application_financials import ApplicationFinancials
    from app.models.document_blob import DocumentBlob
    from app.models.eligibility_result import LenderEligibilityResult
    from app.services.audit_service import log_event
    P = _models()

    if not can_rematch(db, referral):
        raise PermissionError("A next lender isn't available for this file.")
    candidates = {b.name: b for b in next_lenders(db, referral)}
    lender = candidates.get(lender_name)
    if not lender:
        raise ValueError("That lender isn't available for this file.")
    existing = db.query(P.Referral).filter(P.Referral.parent_referral_id == referral.id).first()
    if existing:
        return existing   # double click

    old_app = _application(db, referral)
    root = chain(db, referral)[0]
    new_app = Application(name=old_app.name, email=old_app.email, loan_amount=old_app.loan_amount,
                          loan_type=old_app.loan_type, credit_score=old_app.credit_score, status="received",
                          lender=lender.name)
    db.add(new_app)
    db.flush()
    new_app.source_entry_id = f"api:rematch:{new_app.id}"
    fin = db.query(ApplicationFinancials).filter(ApplicationFinancials.application_id == old_app.id).first()
    if fin:
        db.add(ApplicationFinancials(application_id=new_app.id, years_in_business=fin.years_in_business,
                                     annual_revenue=fin.annual_revenue, dscr=fin.dscr,
                                     annual_net_operating_income=fin.annual_net_operating_income,
                                     annual_debt_payments=fin.annual_debt_payments))
    checks = []
    for r in db.query(LenderEligibilityResult).filter(LenderEligibilityResult.application_id == root.application_id).all():
        db.add(LenderEligibilityResult(application_id=new_app.id, lender_id=r.lender_id, lender_name=r.lender_name,
                                       eligible=r.eligible, details=r.details))
        if r.lender_name == lender.name:
            checks = json.loads(r.details or "[]")
    for b in db.query(DocumentBlob).filter(DocumentBlob.application_id == old_app.id).all():
        db.add(DocumentBlob(application_id=new_app.id, filename=b.filename, content_type=b.content_type,
                            doc_type=b.doc_type, content=b.content))   # already encrypted; copied as is

    old_pre = json.loads(referral.prequal_json or "{}")
    child = P.Referral(
        public_id=new_public_id("ref"), partner_id=referral.partner_id, application_id=new_app.id,
        external_ref=referral.external_ref, idempotency_key=f"next-lender:{referral.id}",
        status=S.PREQUALIFIED, business_name=referral.business_name, business_state=referral.business_state,
        industry=referral.industry, lender_name=lender.name, parent_referral_id=referral.id,
        auto_next_json=referral.auto_next_json,
        prequal_json=json.dumps({"matched": True, "reasons": match_reasons(checks), "blockers": [],
                                 "likely_range": likely_range(lender.min_loan_amount, lender.max_loan_amount),
                                 "credit_basis": old_pre.get("credit_basis")}),
    )
    db.add(child)
    db.flush()
    first = db.query(P.Consent).filter(P.Consent.referral_id == root.id).order_by(P.Consent.id).first()
    db.add(P.Consent(referral_id=child.id, partner_id=referral.partner_id,
                     signer_name=first.signer_name if first else (old_app.name or ""),
                     consent_version=(first.consent_version if first else "unknown") + consent_suffix,
                     captured_at=_now(), signer_ip=signer_ip))
    db.add(P.StatusEvent(referral_id=child.id, status=S.RECEIVED, source="engine",
                         detail=f"next lender after decline of {referral.public_id}"))
    db.add(P.StatusEvent(referral_id=child.id, status=S.PREQUALIFIED, source="engine", detail=f"matched {lender.name}"))
    db.commit()
    log_event(db, f"[next-lender] {referral.public_id} -> {child.public_id} ({lender.name})")

    if not document_summary(db, child)["missing"]:
        handoff(db, child)
    return child


def rematch_consent_text(lender_name):
    return (f"I agree that Capital Goose may share the information and documents I already provided, including the "
            f"credit score range I selected, with {lender_name}, only so that {lender_name} can evaluate my request. "
            "Everything else I agreed to before still applies.")


def auto_next_enabled():
    return os.environ.get("AUTO_NEXT_LENDER", "").strip().lower() == "true"


def backup_lenders(db, referral):
    """Other lenders that fit this applicant, best fit first, as many as could still be tried."""
    return next_lenders(db, referral)


def auto_next_consent_text(first_lender, backups):
    names = ", ".join(backups)
    return (f"If {first_lender} doesn't approve my request, I agree that Capital Goose may send the information and "
            f"documents I provided, including the credit score range I selected, to the next of these lenders that "
            f"still fits my request, one at a time: {names}. Each lender may use it only to evaluate my request. "
            "I can turn this off at any time before a lender declines. Everything else I agreed to before still applies.")


def auto_next(db, referral):
    try:
        data = json.loads(referral.auto_next_json or "{}")
    except ValueError:
        return {}
    return data if data.get("lenders") else {}


def save_auto_next(db, referral, accept, signer_ip=None):
    """Records (or withdraws) the applicant's advance consent to backup lenders. Returns the saved names."""
    if not auto_next_enabled():
        raise PermissionError("This option isn't available yet.")
    if not applies_to(db, referral) or referral.status in S.TERMINAL:
        raise PermissionError("This file can't be changed now.")
    if not accept:
        referral.auto_next_json = None
        db.commit()
        return []
    names = [b.name for b in backup_lenders(db, referral)]
    if not names:
        raise PermissionError("No other lender fits this request right now.")
    referral.auto_next_json = json.dumps({
        "lenders": names, "accepted_at": _now().isoformat(), "signer_ip": signer_ip,
        "version": AUTO_NEXT_CONSENT_VERSION, "first_lender": referral.lender_name,
    })
    db.commit()
    from app.services.audit_service import log_event
    log_event(db, f"[auto-next] {referral.public_id} consented to backup lenders: {', '.join(names)}")
    return names


def maybe_auto_next(db, referral):
    """After a lender decline: send the file to the next consented backup lender. Returns the new referral or None."""
    if not auto_next_enabled() or referral.status != S.DECLINED or not applies_to(db, referral):
        return None
    consented = auto_next(db, referral).get("lenders") or []
    for lender in next_lenders(db, referral):
        if lender.name in consented:
            try:
                return rematch(db, referral, lender.name, signer_ip=auto_next(db, referral).get("signer_ip"),
                               consent_suffix=AUTO_NEXT_CONSENT_SUFFIX)
            except Exception as e:
                db.rollback()
                log.warning("automatic next lender failed for %s: %s", referral.public_id, type(e).__name__)
                return None
    return None


CHOSEN_LENDER_CONSENT_SUFFIX = "+chosen-lender-v1"


def fitting_lenders(db, referral):
    """The matched lender first, then every other lender that fits and hasn't been tried."""
    from app.models.bank_profile import BankProfile
    current = db.query(BankProfile).filter(BankProfile.name == referral.lender_name).first()
    return ([current] if current else []) + backup_lenders(db, referral)


def has_terms(lender):
    return bool(lender.typical_rate or lender.typical_term or lender.typical_days_to_decision)


def comparison_ready(lenders):
    """Show the side-by-side only when at least two fitting lenders have shared typical terms."""
    return sum(1 for b in lenders if has_terms(b)) >= 2


def choose_consent_text(new_lender, old_lender):
    return (f"I choose {new_lender}. I agree that Capital Goose may share the information and documents I provide, "
            f"including the credit score range I selected, with {new_lender} instead of {old_lender}, only so that "
            f"{new_lender} can evaluate my request. Everything else I agreed to before still applies.")


def choose_lender(db, referral, lender_name, signer_ip=None):
    """Before the file is sent, the applicant picks a different fitting lender (with consent naming it)."""
    from app.engine.loan_range import likely_range
    from app.engine.reasons import match_reasons
    from app.models.eligibility_result import LenderEligibilityResult
    from app.services.audit_service import log_event
    P = _models()
    if not applies_to(db, referral) or referral.status != S.PREQUALIFIED:
        raise PermissionError("Your file has already been sent, so the lender can't be changed.")
    options = {b.name: b for b in backup_lenders(db, referral)}
    lender = options.get(lender_name)
    if not lender:
        raise ValueError("That lender isn't available for this file.")
    old = referral.lender_name
    root = chain(db, referral)[0]
    res = db.query(LenderEligibilityResult).filter(LenderEligibilityResult.application_id == root.application_id,
                                                   LenderEligibilityResult.lender_name == lender.name).first()
    pre = json.loads(referral.prequal_json or "{}")
    pre.update({"reasons": match_reasons(json.loads(res.details or "[]") if res else []),
                "likely_range": likely_range(lender.min_loan_amount, lender.max_loan_amount)})
    referral.prequal_json = json.dumps(pre)
    referral.lender_name = lender.name
    referral.auto_next_json = None     # the backup list changed; ask again
    app_row = _application(db, referral)
    if app_row:
        app_row.lender = lender.name
    first = db.query(P.Consent).filter(P.Consent.referral_id == referral.id).order_by(P.Consent.id).first()
    db.add(P.Consent(referral_id=referral.id, partner_id=referral.partner_id,
                     signer_name=first.signer_name if first else ((app_row.name if app_row else "") or ""),
                     consent_version=(first.consent_version if first else "unknown") + CHOSEN_LENDER_CONSENT_SUFFIX,
                     captured_at=_now(), signer_ip=signer_ip))
    db.add(P.StatusEvent(referral_id=referral.id, status=S.PREQUALIFIED, source="engine",
                         detail=f"applicant chose {lender.name} instead of {old}"))
    db.commit()
    log_event(db, f"[choose-lender] {referral.public_id}: {old} -> {lender.name}")
    return referral


# ---- live updates ------------------------------------------------------------------------------

def version(db, referral):
    """Changes whenever anything either side should see changes (status, messages, documents)."""
    from app.models.document_blob import DocumentBlob
    P = _models()
    refs = chain(db, referral)
    ids = [r.id for r in refs]
    last_event = db.query(P.StatusEvent.id).filter(P.StatusEvent.referral_id.in_(ids)) \
        .order_by(P.StatusEvent.id.desc()).first()
    msgs = db.query(P.FileMessage).filter(P.FileMessage.referral_id.in_(ids)).all()
    docs = db.query(DocumentBlob.id).filter(DocumentBlob.application_id == refs[-1].application_id).count()
    parts = [refs[-1].id, refs[-1].status, last_event[0] if last_event else 0, len(msgs),
             sum(1 for m in msgs if m.resolved_at), docs]
    return "-".join(str(p) for p in parts)


# Reloads the page when the other side does something. Waits while the user is typing or
# choosing a file, polls only while the tab is visible, and backs off after an hour.
LIVE_JS = """
(function(){
  var live=document.getElementById('live'); if(!live)return;
  var url=live.dataset.url||(location.pathname.replace(/\\/$/,'')+'/version'), v=live.dataset.v, started=Date.now();
  function busy(){var a=document.activeElement;
    if(a&&(a.tagName==='TEXTAREA'||a.tagName==='INPUT'||a.tagName==='SELECT'))return true;
    var t=document.querySelectorAll('textarea');for(var i=0;i<t.length;i++){if(t[i].value.trim())return true;}
    var f=document.querySelectorAll('input[type=file]');for(var j=0;j<f.length;j++){if(f[j].files&&f[j].files.length)return true;}
    return false;}
  function tick(){
    var wait=(Date.now()-started>3600000)?120000:15000;
    if(document.visibilityState!=='visible'){setTimeout(tick,wait);return;}
    fetch(url,{cache:'no-store'}).then(function(r){
      if(r.status===401||r.status===403||r.status===404||r.status===410)return 'stop';
      if(r.status===429){wait=300000;return null;}
      return r.ok?r.json():null;}).then(function(j){
      if(j==='stop')return;
      if(j&&j.v&&j.v!==v){ if(busy()){var n=document.getElementById('livenote');if(n)n.textContent='This file was just updated. It will refresh when you finish.';setTimeout(tick,5000);return;}
        location.reload(); return; }
      setTimeout(tick,wait);
    }).catch(function(){setTimeout(tick,wait*2);});
  }
  setTimeout(tick,15000);
})();
"""


# ---- unfinished documents ------------------------------------------------------------------------

def doc_reminder(db, referral, kind):
    """
    Emails a direct applicant whose file isn't sent yet: what's done, what's left, and their link back.
    Returns True if an email went out.
    """
    from app.engine.documents import DOC_TYPES
    from app.engine.handoff_service import document_summary
    if not applies_to(db, referral) or referral.status != S.PREQUALIFIED:
        return False
    app_row = _application(db, referral)
    if not app_row or not app_row.email:
        return False
    summary = document_summary(db, referral)
    required, missing = summary["required"], summary["missing"]
    done = len(required) - len(missing)
    lender = escape(referral.lender_name or "the lender")
    last = kind == "docs_d3"
    if missing:
        subject = f"{done} of {len(required)} documents done for {referral.lender_name or 'your lender'}"
        left = "".join(f"<li>{escape(DOC_TYPES.get(t, t))}</li>" for t in missing)
        paras = [f"You've uploaded <strong>{done} of {len(required)}</strong> documents for {lender}. "
                 f"{len(missing)} to go:<ul style='margin:8px 0 0;padding-left:20px'>{left}</ul>",
                 "Pick up right where you left off. Your answers and uploads are saved."]
        if any(t in missing for t in ("sba_form_1919", "personal_financial_statement")):
            paras.append("The SBA forms come pre-filled with what you already told us, so you only "
                         "complete the rest and sign.")
        heading, label = f"{len(missing)} to go", "Finish my documents"
    else:
        subject = f"Your file is ready to send to {referral.lender_name or 'your lender'}"
        paras = [f"All your documents are uploaded. One tap sends your file to {lender}."]
        heading, label = "Your file is ready to send", "Send my file"
    if last:
        paras.append("This is our last reminder about this file.")
    html = _wrap(_first_name(app_row), paras, status_link(db, referral), label, heading, eyebrow="Reminder")
    return _send(db, referral, app_row.email, "the applicant", subject, html)



# ---- no match yet: the check-again reminder ----------------------------------------------------------

def recheck_reminder(db, referral):
    """The email a no-match applicant asked for on their plan's date. Returns True if it went out."""
    from app.engine.next_steps import plan_for
    app_row = _application(db, referral)
    if not app_row or not app_row.email:
        return False
    plan = plan_for(db, referral)
    paras = ["You asked us to remind you to check again. A lot can change in a few months, and lenders in our "
             "network update what they look for too."]
    if plan:
        items = "".join(f"<li>{escape(st['title'])}</li>" for st in plan["steps"])
        paras.append(f"Last time, these would have made the difference:<ul style='margin:8px 0 0;padding-left:20px'>{items}</ul>")
    paras.append("Checking takes about two minutes and never affects your credit score.")
    html = _wrap(_first_name(app_row), paras, f"{_base_url()}/apply", "Check again", "Time to check again",
                 eyebrow="Reminder")
    return _send(db, referral, app_row.email, "the applicant", "Time to check again with Capital Goose", html)
