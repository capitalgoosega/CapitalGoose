"""
Hosted pre-qualification form + embeddable iframe widget.

Flow: the partner's SERVER calls POST /v1/widget-sessions (API key) and hands the
returned token to the applicant's browser. The browser only ever holds that
single-use, 30-minute token. Consent is captured here, on our own page, with our
own wording and version.
"""
import json
import secrets
from datetime import datetime, timedelta, timezone
from html import escape

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.client_ip import client_ip
from app.api import brand
from app.engine import sba_forms
from app.db.session import get_db
from app.engine.consent import current_consent
from app.engine.direct import INDUSTRIES, INDUSTRY_KEYS, is_direct
from app.engine import applicant_service as AS
from app.engine.lender_links import hash_link_token
from app.engine.ratelimit import SlidingWindowLimiter
from app.engine.referral_service import EngineUnavailable, create_referral, serialize_referral
from app.engine import statuses as S
from app.engine.credit_bands import BAND_LABELS
from app.engine import cashflow as CF
from app.engine.loan_types import LOAN_TYPES, PURPOSES, get_type
from app.engine.credit_provider import ProviderNotConfigured, uses_self_reported
from app.engine.documents import DOC_FORM_LINKS, DOC_HINTS, DOC_TYPES, check_and_clean
from app.engine.handoff_service import HandoffError, document_summary, handoff, store_document
from app.models.application import Application
from app.models.partner import Partner, Referral, ReferralCashflow, WidgetSession
from app.schemas.partner_api import ReferralCreate

router = APIRouter()
_limiter = SlidingWindowLimiter(limit=60, window_seconds=60, name="widget")

_CSS = """
body{font-family:system-ui,sans-serif;margin:0 auto;max-width:640px;padding:16px;color:#0f172a;background:#fff}
h2{margin:0 0 4px}h3{margin:20px 0 6px;font-size:15px;color:#334155}
label{display:block;font-size:13px;color:#334155;margin-top:10px}
input,select{width:100%;box-sizing:border-box;font-size:16px;padding:9px;border:1px solid #cbd5e1;border-radius:8px;margin-top:3px}
.row{display:flex;gap:10px}.row>div{flex:1}
.consent{background:#f1f5f9;border-radius:8px;padding:4px 12px;font-size:13px;margin-top:14px}.consent p{margin:8px 0}
.chk{display:flex;gap:8px;align-items:flex-start;margin-top:10px}.chk input{width:auto;margin-top:3px}.chk label{margin:0}
button{margin-top:16px;width:100%;font-size:16px;padding:12px;border:0;border-radius:8px;background:#0f766e;color:#fff;cursor:pointer}
button[disabled]{opacity:.6}.err{color:#b91c1c;font-size:14px;margin-top:10px}.muted{color:#475569;font-size:13px}
.ok{background:#ecfdf5;border:1px solid #6ee7b7;border-radius:10px;padding:14px;margin-top:12px}
.doc{display:flex;justify-content:space-between;align-items:center;gap:8px;border-bottom:1px solid #e2e8f0;padding:8px 0;font-size:14px}
.doc input{width:auto;font-size:13px}.doc{flex-wrap:wrap}.doc span{flex:1 1 220px}.hint{display:block;color:#64748b;font-size:12px;margin-top:2px}.hint a{color:#0f766e}.done{color:#047857}
.no{background:#f8fafc;border:1px solid #cbd5e1;border-radius:10px;padding:14px;margin-top:12px}
.coach{background:#f0fdfa;border:1px solid #99f6e4;border-radius:10px;padding:10px 12px;margin-top:10px;font-size:13px}
.coach p{margin:4px 0}.coach b{color:#0f766e}
.tips{background:#f8fafc;border:1px solid #cbd5e1;border-radius:10px;padding:12px 14px;margin-top:12px}
.tl{padding-left:18px}.tl li{font-size:13px;margin:4px 0;color:#334155}
.msg{border-left:3px solid #99f6e4;padding:4px 10px;margin:8px 0;font-size:14px}.msg.me{border-color:#0f766e}
.msg small{display:block;color:#64748b}textarea{width:100%;box-sizing:border-box;font-size:16px;padding:9px;border:1px solid #cbd5e1;border-radius:8px;margin-top:6px}
.req{background:#fffbeb;border:1px solid #fcd34d;border-radius:10px;padding:10px 12px;margin-top:12px}
.brand{font-weight:700;color:#0f766e;font-size:18px;margin-bottom:10px}
.tips h3{margin-top:0}.tips li{margin:8px 0;font-size:14px}.tips li span{display:block;color:#475569;font-size:13px}
"""




def _load(db, token):
    sess = db.query(WidgetSession).filter(WidgetSession.token_hash == hash_link_token(token)).first()
    if not sess or sess.expires_at < datetime.now(timezone.utc):
        return None, None
    partner = db.query(Partner).filter(Partner.id == sess.partner_id, Partner.active == True).first()  # noqa: E712
    return (sess, partner) if partner else (None, None)


def _html(request, inner, sess=None, status=200, title="Check what you qualify for", branded=False, live=False):
    """branded: Capital Goose's own look (direct applicants only; partner widgets stay neutral)."""
    nonce = secrets.token_urlsafe(16)
    origin = sess.allowed_origin if sess and sess.allowed_origin else None
    csp = (
        f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
        f"{brand.csp_extra() if branded else ''}"
        f"connect-src 'self'; form-action 'none'; base-uri 'none'; "
        f"frame-ancestors {origin or chr(39) + 'none' + chr(39)}"
    )
    css = _CSS + (brand.CSS if branded else "")
    if branded:
        inner = brand.page(inner, live=live, private_note=live)
        title = f"{title} | Capital Goose"
    body = (
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<meta name='robots' content='noindex'><title>{escape(title)}</title><style nonce='{nonce}'>{css}</style></head>"
        f"<body class='{'cg' if branded else ''}' data-origin='{escape(origin or '')}'>{inner.replace('__NONCE__', nonce)}</body></html>"
    )
    return HTMLResponse(body, status_code=status, headers={
        "Content-Security-Policy": csp, "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex, nofollow", "X-Content-Type-Options": "nosniff",
    })


def _invalid(request):
    return _html(request, "<h2>Link not available</h2><p class='muted'>This form link is invalid or has expired. "
                          "Please go back and start again.</p>", status=404, title="Link not available")


_JS_FORM = """
(function(){
  var f=document.getElementById('f'), btn=document.getElementById('go'), err=document.getElementById('err');
  var origin=document.body.dataset.origin;
  function post(t,p){ if(origin&&window.parent!==window){ window.parent.postMessage(Object.assign({type:t},p||{}),origin);} }
  function size(){ post('capitalgoose:resize',{height:document.documentElement.scrollHeight}); }
  size(); window.addEventListener('load',size);
  function v(n){return (f.elements[n].value||'').trim();}
  function num(n){var x=parseFloat(v(n).replace(/[$,]/g,''));return isNaN(x)?null:x;}
  f.addEventListener('submit',function(e){
    e.preventDefault(); err.textContent=''; btn.disabled=true;
    var body={
      applicant:{first_name:v('first_name'),last_name:v('last_name'),email:v('email'),phone:v('phone')||null,dob:v('dob'),
        address:{street:v('street'),city:v('city'),state:v('addr_state'),zip:v('zip')},
        credit_band:(f.elements['credit_band']?v('credit_band'):null)||null},
      business:{legal_name:v('legal_name'),state:v('state'),industry:v('industry'),years_in_business:num('years'),
        annual_revenue:num('revenue'),annual_net_operating_income:num('noi'),annual_debt_payments:num('debt')},
      loan:{amount:num('amount'),type:v('loan_type')},
      signer_name:v('signer_name'),consent_accepted:f.elements['consent'].checked
    };
    fetch(location.pathname.replace(/\\/$/,'')+'/submit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
    .then(function(r){return r.json().then(function(j){return {s:r.status,j:j};});})
    .then(function(x){
      if(x.s===200||x.s===409){location.reload();return;}
      var d=x.j.errors?x.j.errors.map(function(e){return e.field+': '+e.message;}).join('\\n'):(x.j.detail||'Something went wrong.');
      err.textContent=d; btn.disabled=false; size();
    }).catch(function(){err.textContent='Network error. Please try again.';btn.disabled=false;});
  });
})();
"""

_JS_RESULT = """
(function(){
  var o=document.body.dataset.origin; if(!o||window.parent===window)return;
  var d=document.getElementById('res').dataset;
  window.parent.postMessage({type:'capitalgoose:result',referral_id:d.ref,status:d.status,matched:d.matched==='true'},o);
  window.parent.postMessage({type:'capitalgoose:resize',height:document.documentElement.scrollHeight},o);
})();
"""


# What each box is, so Chrome, Safari and phones can fill it from the person's saved details.
_AUTOFILL = {'first_name': 'given-name', 'last_name': 'family-name', 'email': 'email', 'dob': 'bday', 'street': 'address-line1', 'city': 'address-level2', 'addr_state': 'address-level1', 'zip': 'postal-code', 'legal_name': 'organization', 'signer_name': 'name', 'phone': 'tel'}


def _field(name, label, value="", type_="text", extra=""):
    ac = _AUTOFILL.get(name, "off")
    return (f"<label>{escape(label)}<input name='{name}' type='{type_}' value='{escape(value)}' "
            f"autocomplete='{ac}' {extra} required></label>")


def _band_field():
    if not uses_self_reported():
        return ""
    opts = "".join(f"<option value='{k}'>{escape(v)}</option>" for k, v in BAND_LABELS.items())
    return (f"<label>Your best estimate of your personal credit score<select name='credit_band' required>"
            f"<option value=''>Select a range</option>{opts}</select></label>"
            "<p class='muted'>We use the range you select. We do not pull your credit report.</p>")


def _industry_field(selected=""):
    opts = "".join(f"<option value='{k}'{' selected' if k == selected else ''}>{escape(label)}</option>"
                   for k, label in INDUSTRIES)
    return (f"<label>Industry<select name='industry' required><option value=''>Select your industry</option>{opts}"
            "</select></label>")


def _coach_block(selected):
    t = get_type(selected) or LOAN_TYPES[0]
    purposes = "".join(f"<option value='{escape(k)}'>{escape(label)}</option>" for k, label, _ in PURPOSES)
    return (
        "<label>Not sure which type to pick? What is the money for?"
        f"<select id='purpose'><option value=''>Choose what fits best</option>{purposes}</select></label>"
        "<div class='coach' id='lt-help' aria-live='polite'>"
        f"<p><b id='lt-title'>{escape(t['label'])}</b></p><p id='lt-what'>{escape(t['what'])}</p>"
        f"<p><b>Often a fit for:</b> <span id='lt-best'>{escape(t['best'])}</span></p>"
        f"<p class='muted' id='lt-note'>{escape(t['note'])}</p>"
        "<p class='muted'>This is general guidance, not a promise of approval, rate or terms. A lender makes the final call.</p>"
        "</div>")


_JS_COACH = """
(function(){
  var LT=__LT__, PUR=__PUR__;
  var sel=document.getElementById('loan_type'), pur=document.getElementById('purpose');
  if(!sel||!pur)return;
  function size(){var o=document.body.dataset.origin; if(o&&window.parent!==window)window.parent.postMessage({type:'capitalgoose:resize',height:document.documentElement.scrollHeight},o);}
  function put(id,v){document.getElementById(id).textContent=v;}
  function show(k){var t=LT[k]; if(!t)return; put('lt-title',t.label); put('lt-what',t.what); put('lt-best',t.best); put('lt-note',t.note); size();}
  sel.addEventListener('change',function(){show(sel.value);});
  pur.addEventListener('change',function(){var k=PUR[pur.value]; if(k){sel.value=k; show(k);}});
})();
"""


def _coach_js():
    lt = {t["key"]: {"label": t["label"], "what": t["what"], "best": t["best"], "note": t["note"]} for t in LOAN_TYPES}
    pur = {k: t for k, _, t in PURPOSES}
    safe = lambda o: json.dumps(o).replace("<", "\\u003c")   # noqa: E731
    return _JS_COACH.replace("__LT__", safe(lt)).replace("__PUR__", safe(pur))


def _form_hero(partner):
    if not is_direct(partner):
        return ("<h2>See what you qualify for</h2>"
                "<p class='muted'>Takes about two minutes. Checking does not affect your credit score.</p>")
    return ("<span class='pill'>No hard credit pull</span>"
            "<h1>See what you <em>qualify</em> for</h1>"
            "<p class='muted'>Takes about two minutes. Checking does not affect your credit score.</p>"
            + brand.steps_html(1))


def _form_html(sess, partner):
    pre = json.loads(sess.prefill_json or "{}")
    g = lambda k: pre.get(k, "")   # noqa: E731
    selected = g("loan_type") if get_type(g("loan_type")) else LOAN_TYPES[0]["key"]
    opts = "".join(f"<option value='{t['key']}'{' selected' if selected == t['key'] else ''}>{escape(t['label'])}</option>"
                   for t in LOAN_TYPES)
    return f"""
{_form_hero(partner)}
<form id='f'>
<section class='card'>
<h3>About you</h3>
<div class='row'><div>{_field('first_name','First name',g('first_name'))}</div><div>{_field('last_name','Last name',g('last_name'))}</div></div>
{_field('email','Email',g('email'),'email')}
<label>Phone (optional)<input name='phone' type='tel' autocomplete='tel'></label>
{_field('dob','Date of birth','', 'date')}
{_field('street','Home street address')}
<div class='row'><div>{_field('city','City')}</div><div>{_field('addr_state','State','', 'text','maxlength=2')}</div><div>{_field('zip','ZIP','', 'text','maxlength=10')}</div></div>
{_band_field()}
</section>
<section class='card'>
<h3>Your business</h3>
{_field('legal_name','Business legal name',g('legal_name'))}
{_industry_field(g('industry') if g('industry') in INDUSTRY_KEYS else '')}
<div class='row'><div>{_field('state','State of operation',g('state'),'text','maxlength=2')}</div><div>{_field('years','Years in business',g('years_in_business'),'number','min=0 step=0.5')}</div></div>
<div class='row'><div>{_field('revenue','Annual revenue ($)',g('annual_revenue'),'number','min=0')}</div><div>{_field('noi','Annual net operating income ($)','', 'number')}</div></div>
<p class='muted'>Net operating income is your yearly profit before loan payments and taxes. Debt payments are what you pay each year on existing business loans.</p>
{_field('debt','Annual existing debt payments ($)','', 'number','min=0')}
</section>
<section class='card'>
<h3>What you need</h3>
<div class='row'><div>{_field('amount','Amount requested ($)',g('loan_amount'),'number','min=1')}</div>
<div><label>Type<select name='loan_type' id='loan_type'>{opts}</select></label></div></div>
{_coach_block(selected)}
</section>
<section class='card'>
<h3>Your consent</h3>
<div class='consent'>{''.join('<p>' + escape(part) + '</p>' for part in current_consent()[1].split(chr(10) * 2))}</div>
<div class='chk'><input type='checkbox' name='consent' id='consent' required><label for='consent'>I have read and agree to the above.</label></div>
{_field('signer_name','Type your full name as your signature')}
</section>
<div class='err' id='err' role='alert'></div>
<button id='go' type='submit'>Check what I qualify for</button>
<p class='muted'>{"Capital Goose matches your business with lenders. We may receive a referral fee if a loan is made." if is_direct(partner) else "Provided on behalf of " + escape(partner.name) + " by Capital Goose."}</p>
</form>
<script nonce='__NONCE__'>{_JS_FORM}</script>
<script nonce='__NONCE__'>{_coach_js()}</script>
"""


_JS_DOCS = """
(function(){
  var base=location.pathname.replace(/\\/$/,''), err=document.getElementById('derr');
  function size(){var o=document.body.dataset.origin; if(o&&window.parent!==window)window.parent.postMessage({type:'capitalgoose:resize',height:document.documentElement.scrollHeight},o);}
  function fail(m){err.textContent=m;size();}
  Array.prototype.forEach.call(document.querySelectorAll('input[data-doc]'),function(inp){
    inp.addEventListener('change',function(){
      var file=inp.files[0]; if(!file)return; err.textContent='';
      if(file.size>15*1024*1024){fail('That file is larger than 15 MB.');return;}
      inp.disabled=true;
      fetch(base+'/documents/'+inp.dataset.doc+'?filename='+encodeURIComponent(file.name),{method:'PUT',body:file})
      .then(function(r){return r.json().then(function(j){return {s:r.status,j:j};});})
      .then(function(x){ if(x.s===201){location.reload();} else {fail(x.j.detail||'Upload failed.');inp.disabled=false;inp.value='';} })
      .catch(function(){fail('Network error. Please try again.');inp.disabled=false;});
    });
  });
  var go=document.getElementById('send');
  if(go)go.addEventListener('click',function(){
    go.disabled=true; err.textContent='';
    fetch(base+'/send',{method:'POST'}).then(function(r){return r.json().then(function(j){return {s:r.status,j:j};});})
    .then(function(x){ if(x.s===200){location.reload();} else {fail(x.j.detail||'Could not send.');go.disabled=false;} })
    .catch(function(){fail('Network error. Please try again.');go.disabled=false;});
  });
  size();
})();
"""


def _hint(doc_type):
    hint = DOC_HINTS.get(doc_type)
    if not hint:
        return ""
    link = DOC_FORM_LINKS.get(doc_type)
    if doc_type in sba_forms.FORMS:
        # __FORMS__ becomes this applicant's /widget/<token>/forms when the page is rendered.
        form = (f" <a href='__FORMS__/{doc_type}.pdf'><strong>Download it pre-filled</strong></a> with what you "
                f"already told us, then complete the rest, sign and upload it. "
                f"<a href='{escape(link)}' target='_blank' rel='noopener noreferrer'>Blank official form</a>")
    else:
        form = (f" <a href='{escape(link)}' target='_blank' rel='noopener noreferrer'>Get the form</a>" if link else "")
    return f"<small class='hint'>{escape(hint)}{form}</small>"


def _next_steps_html(db, referral, partner, lender):
    if referral.status != S.PREQUALIFIED:
        if referral.status in S.FORWARD_PATH and S.FORWARD_PATH.index(referral.status) >= S.FORWARD_PATH.index(S.SUBMITTED):
            return (f"<div class='ok'><h3>Your file was sent to {escape(lender)}</h3>"
                    "<p>They will review it and contact you directly. This is not a loan approval or a commitment to lend.</p></div>")
        return ""
    summary = document_summary(db, referral)
    have = {d["doc_type"] for d in summary["documents"]}
    rows = "".join(
        f"<div class='doc{' have' if t in have else ''}'><span>{escape(DOC_TYPES[t])}{_hint(t)}</span>"
        + ("<span class='done'>&#10003; Uploaded</span>" if t in have else f"<input type='file' data-doc='{t}' accept='application/pdf,image/png,image/jpeg'>")
        + "</div>"
        for t in summary["required"]
    )
    n_req = len(summary["required"])
    n_have = sum(1 for t in summary["required"] if t in have)
    pct = int(100 * n_have / n_req) if n_req else 100
    ready = not summary["missing"]
    btn = ("<button id='send' type='button'>Send my file to " + escape(lender) + "</button>") if ready else \
          "<p class='muted'>Upload all documents above to continue.</p>"
    return (f"<div class='docs-head'><h3>Next: upload your documents</h3><b>{n_have} of {n_req}</b></div>"
            f"<div class='bar' aria-hidden='true'><i class='w{10 * round(pct / 10)}'></i></div>"
            "<p class='muted'>PDF, PNG or JPEG, up to 15 MB each. Your files are encrypted "
            f"and shared only with {escape(lender)}. This is not a loan approval or a commitment to lend.</p>{rows}"
            f"<div class='err' id='derr' role='alert'></div>{btn}<script nonce='__NONCE__'>{_JS_DOCS}</script>")


_JS_ACCT = """
(function(){
  var base=location.pathname.replace(/\\/$/,''), err=document.getElementById('aerr');
  function size(){var o=document.body.dataset.origin; if(o&&window.parent!==window)window.parent.postMessage({type:'capitalgoose:resize',height:document.documentElement.scrollHeight},o);}
  var inp=document.getElementById('acct'); if(!inp)return;
  inp.addEventListener('change',function(){
    var file=inp.files[0]; if(!file)return; err.textContent='';
    if(file.size>2*1024*1024){err.textContent='That file is larger than 2 MB. Please export a shorter date range.';size();return;}
    inp.disabled=true;
    fetch(base+'/accounting',{method:'PUT',body:file}).then(function(r){return r.json().then(function(j){return {s:r.status,j:j};});})
    .then(function(x){ if(x.s===201){location.reload();} else {err.textContent=x.j.detail||'We could not read that file.';inp.disabled=false;inp.value='';size();} })
    .catch(function(){err.textContent='Network error. Please try again.';inp.disabled=false;});
  });
  size();
})();
"""


def _cashflow_for(db, referral):
    row = db.query(ReferralCashflow).filter(ReferralCashflow.referral_id == referral.id).first()
    if not row:
        return None
    try:
        return json.loads(row.summary_json)
    except ValueError:
        return None


def _accounting_html(db, referral):
    data = _cashflow_for(db, referral)
    can_upload = referral.status == S.PREQUALIFIED
    upload = (
        "<p class='muted'>Optional: upload a CSV export from your bank or accounting software (at least two months). "
        "We read only monthly totals and keep a short summary, not the file or your individual transactions.</p>"
        "<input type='file' id='acct' accept='.csv,text/csv'>"
        "<div class='err' id='aerr' role='alert'></div>"
        f"<script nonce='__NONCE__'>{_JS_ACCT}</script>"
    ) if can_upload else ""
    if not data:
        if not can_upload:
            return ""
        return f"<div class='tips'><h3>Get tips based on your cash flow</h3>{upload}</div>"
    s = data["summary"]
    items = "".join(f"<li><strong>{escape(x['title'])}</strong><span>{escape(x['detail'])}</span></li>"
                    for x in data.get("suggestions", []))
    stats = (f"<p class='muted'>Based on {int(s['n_months'])} months: about ${int(s['avg_in']):,} in and "
             f"${int(s['avg_out']):,} out per month on average.</p>")
    swap = f"<p class='muted'>Want to try a different file?</p>{upload}" if can_upload else ""
    return (f"<div class='tips'><h3>What your cash flow suggests</h3>{stats}<ul>{items}</ul>"
            f"<p class='muted'>{escape(CF.DISCLAIMER)}</p>{swap}</div>")


_JS_TRACK = """
(function(){
  var base=location.pathname.replace(/\\/$/,'');
  function post(path,body,errId,btn){var err=document.getElementById(errId);err.textContent='';if(btn)btn.disabled=true;
    fetch(base+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
    .then(function(r){return r.json().then(function(j){return {s:r.status,j:j};});})
    .then(function(x){ if(x.s===200){location.reload();} else {err.textContent=x.j.detail||'Something went wrong.';if(btn)btn.disabled=false;} })
    .catch(function(){err.textContent='Network error. Please try again.';if(btn)btn.disabled=false;});}
  var mb=document.getElementById('msend');
  if(mb)mb.addEventListener('click',function(){var t=document.getElementById('mbody').value.trim();if(!t)return;post('/messages',{body:t},'merr',mb);});
  var nb=document.getElementById('nsend');
  if(nb)nb.addEventListener('click',function(){var c=document.getElementById('nconsent');
    if(!c.checked){document.getElementById('nerr').textContent='Please check the box to agree first.';return;}
    post('/next-lender',{lender:nb.dataset.lender,consent_accepted:true},'nerr',nb);});
})();
"""


def _fmt_date(dt):
    if not dt:
        return ""
    return dt.strftime("%b %d, %Y").replace(" 0", " ")


def _timeline_html(db, referral):
    from app.models.partner import StatusEvent
    items = []
    for ref in AS.chain(db, referral):
        for e in db.query(StatusEvent).filter(StatusEvent.referral_id == ref.id).order_by(StatusEvent.id).all():
            if e.status in (S.RECEIVED, S.NO_MATCH) or e.detail == "credit pull failed":
                continue
            title, _ = AS.label_for(e.status, ref.lender_name)
            items.append(f"<li>{escape(_fmt_date(e.created_at))}: {escape(title)}</li>")
    return f"<h3>History</h3><ul class='tl'>{''.join(items)}</ul>" if items else ""


def _live_html(db, referral):
    """Keeps the applicant's page current without a refresh (see applicant_service.LIVE_JS)."""
    return ("<p class='muted' id='livenote' aria-live='polite'></p>"
            f"<div id='live' data-url='' data-v='{escape(AS.version(db, referral))}'></div>"
            f"<script nonce='__NONCE__'>{AS.LIVE_JS}</script>")


def _tracker_html(db, referral):
    """The applicant's status page after their file has been sent."""
    title, text = AS.label_for(referral.status, referral.lender_name)
    good = referral.status in (S.APPROVED, S.CLOSING, S.FUNDED)
    box = "ok" if good or referral.status in (S.SUBMITTED, S.LENDER_RECEIVED) else "no"
    app_row = AS._application(db, referral)
    amount = getattr(app_row, "loan_amount", None)
    eyebrow = " &middot; ".join(x for x in (escape(referral.business_name or ""), f"${int(amount):,}" if amount else "") if x)
    inner = (f"<div class='{box}'>" + (f"<div class='eyebrow'>{eyebrow}</div>" if eyebrow else "")
             + f"<h2>{escape(title)}</h2><p>{escape(text)}</p>"
             + ("" if referral.status in S.TERMINAL else "<p class='muted'>We email you whenever this changes.</p>")
             + "</div>" + brand.track_html(referral.status))
    parts = []

    reqs = AS.open_requests(db, referral)
    if reqs and AS.can_message(db, referral):
        rows = "".join(
            f"<div class='doc'><span>{escape(DOC_TYPES.get(m.request_doc_type, 'Document'))}{_hint(m.request_doc_type)}</span>"
            f"<input type='file' data-doc='{escape(m.request_doc_type)}' accept='application/pdf,image/png,image/jpeg'></div>"
            for m in reqs)
        parts.append(f"<div class='req'><h3>{escape(referral.lender_name or 'The lender')} asked for</h3>{rows}"
                     "<div class='err' id='derr' role='alert'></div></div>"
                     f"<script nonce='__NONCE__'>{_JS_DOCS}</script>")

    if AS.can_rematch(db, referral):
        nxt = AS.next_lenders(db, referral)[0]
        parts.append(
            f"<div class='tips'><h3>Try {escape(nxt.name)}</h3><p>Based on what you told us, {escape(nxt.name)} may also "
            "be a fit. We can send them the file you already prepared.</p>"
            f"<div class='consent'><p>{escape(AS.rematch_consent_text(nxt.name))}</p></div>"
            "<div class='chk'><input type='checkbox' id='nconsent'><label for='nconsent'>I agree.</label></div>"
            "<div class='err' id='nerr' role='alert'></div>"
            f"<button id='nsend' type='button' data-lender='{escape(nxt.name)}'>Send my file to {escape(nxt.name)}</button></div>")

    msgs = AS.messages(db, referral)
    if msgs or AS.can_message(db, referral):
        thread = "".join(
            f"<div class='msg{' me' if m.author == 'applicant' else ''}'><small>"
            f"{escape('You' if m.author == 'applicant' else (m.author_label if m.author == 'capital_goose' else (referral.lender_name or 'Lender')))}"
            f" &middot; {escape(_fmt_date(m.created_at))}</small>{escape(m.body)}</div>" for m in msgs)
        box_html = ("<textarea id='mbody' rows='3' maxlength='1000' placeholder='Write to the lender'></textarea>"
                    "<div class='err' id='merr' role='alert'></div><button id='msend' class='btn2' type='button'>Send message</button>"
                    ) if AS.can_message(db, referral) else ""
        parts.append(f"<h3>Messages with {escape(referral.lender_name or 'the lender')}</h3>"
                     f"{thread or '<p class=muted>No messages yet.</p>'}{box_html}")

    parts.append(_timeline_html(db, referral))
    parts.append(f"<script nonce='__NONCE__'>{_JS_TRACK}</script>")
    return inner, "".join(parts)


def _result_html(db, referral, partner):
    body = serialize_referral(db, referral)
    pre = body["prequalification"]
    if pre["matched"]:
        reasons = "".join(f"<li>{escape(r)}</li>" for r in pre["reasons"])
        rng = pre.get("likely_range")
        rng_txt = ""
        if rng and (rng.get("min") or rng.get("max")):
            lo = f"${rng['min']:,}" if rng.get("min") else "any amount"
            hi = f"${rng['max']:,}" if rng.get("max") else "no stated maximum"
            rng_txt = f"<p>Typical range this lender funds: {escape(lo)} to {escape(hi)}.</p>"
        inner = (f"<div class='ok'><span class='pill'>Matched</span><h2>You may qualify</h2><p>Based on what you told us, <strong>{escape(pre['lender'])}</strong> "
                 f"looks like a good fit.</p>{rng_txt}<ul>{reasons}</ul></div>")
        nxt = _accounting_html(db, referral) + _next_steps_html(db, referral, partner, pre["lender"])
    else:
        blockers = "".join(f"<li>{escape(b['message'])}</li>" for b in pre["blockers"])
        inner = ("<div class='no'><h2>We couldn't match you right now</h2><p>These are the main reasons:</p>"
                 f"<ul>{blockers}</ul></div>")
        nxt = "<p class='muted'>Your situation may change - you're welcome to check again later.</p>"
    if is_direct(partner):
        if referral.status not in (S.RECEIVED, S.PREQUALIFIED, S.NO_MATCH):
            inner, nxt = _tracker_html(db, referral)
        elif pre["matched"] and referral.status == S.PREQUALIFIED:
            nxt += ("<p class='muted'>We emailed you a private link to this page, so you can come back any time to "
                    "finish uploading and follow your file.</p>" + _timeline_html(db, referral))
        if referral.status == S.PREQUALIFIED:
            inner = brand.steps_html(2) + inner
        nxt += _live_html(db, referral)
    return (f"{inner}{nxt}<div id='res' data-ref='{escape(referral.public_id)}' data-status='{escape(referral.status)}' "
            f"data-matched='{'true' if pre['matched'] else 'false'}'></div><script nonce='__NONCE__'>{_JS_RESULT}</script>")


# Fixed paths first.
@router.get("/embed.js", tags=["widget"])
def embed_js():
    js = """(function(w){
  var script=document.currentScript, base=script?new URL(script.src).origin:'';
  w.CapitalGooseWidget={mount:function(el,opts){
    if(!el||!opts||!opts.token)throw new Error('CapitalGooseWidget.mount(el,{token})');
    var f=document.createElement('iframe');
    f.src=base+'/widget/'+encodeURIComponent(opts.token);
    f.title='Check what you qualify for'; f.referrerPolicy='no-referrer';
    f.style.cssText='width:100%;border:0;min-height:720px';
    el.appendChild(f);
    w.addEventListener('message',function(e){
      if(e.origin!==base||e.source!==f.contentWindow||!e.data||typeof e.data.type!=='string')return;
      if(e.data.type==='capitalgoose:resize'&&e.data.height)f.style.height=Math.min(e.data.height,4000)+'px';
      if(e.data.type==='capitalgoose:result'&&opts.onResult)opts.onResult({referralId:e.data.referral_id,status:e.data.status,matched:e.data.matched});
    });
    return f;
  }};
})(window);
"""
    return Response(js, media_type="application/javascript", headers={"Cache-Control": "public, max-age=300"})


@router.get("/{token}", response_class=HTMLResponse, tags=["widget"])
def show(token: str, request: Request, db: Session = Depends(get_db)):
    if not _limiter.allow(client_ip(request)):
        return _html(request, "<p>Too many requests. Please wait a minute.</p>", status=429)
    sess, partner = _load(db, token)
    if not sess:
        return _invalid(request)
    if sess.referral_id:
        referral = db.query(Referral).filter(Referral.id == sess.referral_id).first()
        referral = AS.latest(db, referral)   # after a next-lender send, show the newest file
        live = referral.status not in (S.RECEIVED, S.PREQUALIFIED, S.NO_MATCH)
        inner = _result_html(db, referral, partner).replace("__FORMS__", f"/widget/{token}/forms")
        return _html(request, inner, sess, branded=is_direct(partner), live=live,
                     title="Your file" if live else "Your result")
    return _html(request, _form_html(sess, partner), sess, branded=is_direct(partner))


@router.post("/{token}/submit", tags=["widget"])
async def submit(token: str, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    if not _limiter.allow(client_ip(request)):
        return JSONResponse({"detail": "Too many requests. Please wait a minute."}, status_code=429)
    sess, partner = _load(db, token)
    if not sess:
        return JSONResponse({"detail": "This form link has expired."}, status_code=404)
    if sess.referral_id:
        return JSONResponse({"detail": "Already submitted"}, status_code=409)
    try:
        body = json.loads((await request.body()) or b"{}")
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        return JSONResponse({"detail": "Invalid request"}, status_code=422)

    data = {
        "external_ref": sess.external_ref,
        "applicant": body.get("applicant"),
        "business": body.get("business"),
        "loan": body.get("loan"),
        "consent": {
            "accepted": body.get("consent_accepted") is True,
            "signer_name": str(body.get("signer_name") or ""),
            "consent_version": current_consent()[0],        # OUR wording and version, not the browser's
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "ip_address": client_ip(request),
        },
    }
    try:
        payload = ReferralCreate.model_validate(data)
    except ValidationError as e:
        return JSONResponse({"errors": [
            {"field": ".".join(str(x) for x in err["loc"]), "message": err["msg"]} for err in e.errors()
        ]}, status_code=422)

    try:
        referral, _ = create_referral(db, partner, payload, idempotency_key=f"widget:{sess.id}", partner_ip=client_ip(request))
    except ValueError as e:
        return JSONResponse({"detail": str(e)}, status_code=422)
    except (EngineUnavailable, ProviderNotConfigured):
        return JSONResponse({"detail": "This service is temporarily unavailable."}, status_code=503)
    except Exception:
        db.rollback()
        return JSONResponse({"detail": "We couldn't complete the check. Please try again."}, status_code=502)

    sess.referral_id = referral.id
    # Leave time to gather and upload documents. Direct customers get a week and an email
    # with a link back here; partners' applicants stay with the partner's own follow-up.
    window = timedelta(days=AS.STATUS_LINK_DAYS) if is_direct(partner) else timedelta(hours=24)
    sess.expires_at = datetime.now(timezone.utc) + window
    db.commit()
    if is_direct(partner):
        background.add_task(_email_result, serialize_referral(db, referral), payload.applicant.email,
                            payload.applicant.first_name, token)
    return {"ok": True}


def _email_result(body, to, first_name, token):
    """One email with the result and a private link back to this page. Best effort."""
    import os
    from app.services.email_service import send_email
    base = os.environ.get("APP_BASE_URL", "https://capitalgoose-production.up.railway.app").rstrip("/")
    link = f"{base}/widget/{token}"
    pre = body["prequalification"]
    if pre["matched"]:
        subject = "Your Capital Goose result: you may qualify"
        html = brand.email_html(
            "You may qualify", first_name,
            [f"Based on what you told us, <strong>{escape(pre['lender'])}</strong> looks like a good fit for your business.",
             "Your next step is to upload a few documents so we can send your file to them.",
             "Keep this email: the same link shows your file's status as the lender works on it.",
             "This is not a loan approval or a commitment to lend."],
            link, "Continue your application", eyebrow="Matched")
    else:
        subject = "Your Capital Goose result"
        reasons = "".join(f"<li>{escape(b['message'])}</li>" for b in pre["blockers"])
        html = brand.email_html(
            "We couldn't match you right now", first_name,
            [f"The main reasons:<ul style='margin:8px 0 0;padding-left:20px'>{reasons}</ul>",
             "Your situation may change, and you're welcome to check again at "
             "<a href='https://capitalgoose.io' style='color:#B35F00'>capitalgoose.io</a>."],
            None, None, private=False)
    send_email(to, subject, html, html=True)


def _active_session(db, token, request):
    """Returns (sess, partner, referral, error_response)."""
    if not _limiter.allow(client_ip(request)):
        return None, None, None, JSONResponse({"detail": "Too many requests. Please wait a minute."}, status_code=429)
    sess, partner = _load(db, token)
    if not sess or not sess.referral_id:
        return None, None, None, JSONResponse({"detail": "This link has expired."}, status_code=404)
    referral = db.query(Referral).filter(Referral.id == sess.referral_id).first()
    return sess, partner, AS.latest(db, referral), None


@router.get("/{token}/forms/{doc_type}.pdf", tags=["widget"])
def prefilled_form(token: str, doc_type: str, request: Request, db: Session = Depends(get_db)):
    """The official SBA form with this applicant's details filled in (see app/engine/sba_forms.py)."""
    from fastapi.responses import RedirectResponse
    from app.engine.applicant_contact import open_contact
    from app.models.application_financials import ApplicationFinancials
    if doc_type not in sba_forms.FORMS:
        return JSONResponse({"detail": "Unknown form"}, status_code=404)
    sess, partner, referral, err = _active_session(db, token, request)
    if err:
        return err
    app_row = AS._application(db, referral)
    fin = db.query(ApplicationFinancials).filter(ApplicationFinancials.application_id == referral.application_id).first()
    data = {"name": app_row.name if app_row else "", "email": app_row.email if app_row else "",
            "business_name": referral.business_name, "loan_amount": app_row.loan_amount if app_row else None,
            "loan_type": app_row.loan_type if app_row else None,
            "years_in_business": getattr(fin, "years_in_business", None), **open_contact(app_row)}
    try:
        pdf = sba_forms.prefilled(doc_type, data)
    except sba_forms.FormUnavailable:
        return RedirectResponse(DOC_FORM_LINKS[doc_type], status_code=302)
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": f"attachment; filename={sba_forms.FORMS[doc_type][2]}",
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.put("/{token}/documents/{doc_type}", status_code=201, tags=["widget"])
async def upload(token: str, doc_type: str, filename: str, request: Request, db: Session = Depends(get_db)):
    sess, partner, referral, err = _active_session(db, token, request)
    if err:
        return err
    if doc_type not in DOC_TYPES:
        return JSONResponse({"detail": "Unknown document type"}, status_code=422)
    requested = referral.status != S.PREQUALIFIED and AS.can_upload_requested(db, referral, doc_type)
    if referral.status != S.PREQUALIFIED and not requested:
        return JSONResponse({"detail": "Documents can no longer be added"}, status_code=409)
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > 15 * 1024 * 1024:
        return JSONResponse({"detail": "File is larger than 15 MB"}, status_code=413)
    data = await request.body()
    data, content_type, status, msg = check_and_clean(data)
    if status:
        return JSONResponse({"detail": msg}, status_code=status)
    try:
        store_document(db, referral, doc_type, filename, data, content_type)
    except HandoffError as e:
        return JSONResponse({"detail": str(e)}, status_code=409)
    if requested:
        AS.after_requested_upload(db, referral, doc_type)
    return {"ok": True}


@router.get("/{token}/version", tags=["widget"])
def live_version(token: str, request: Request, db: Session = Depends(get_db)):
    sess, partner, referral, err = _active_session(db, token, request)
    if err:
        return err
    return JSONResponse({"v": AS.version(db, referral)}, headers={"Cache-Control": "no-store"})


@router.post("/{token}/messages", tags=["widget"])
async def message(token: str, request: Request, db: Session = Depends(get_db)):
    sess, partner, referral, err = _active_session(db, token, request)
    if err:
        return err
    try:
        body = json.loads((await request.body()) or b"{}")
        text = str(body.get("body") or "") if isinstance(body, dict) else ""
        app_row = db.query(Application).filter(Application.id == referral.application_id).first()
        AS.applicant_message(db, referral, text, (app_row.name or "").split(" ")[0] if app_row else None)
    except ValueError as e:
        return JSONResponse({"detail": str(e) or "Invalid request"}, status_code=422)
    except PermissionError as e:
        return JSONResponse({"detail": str(e)}, status_code=409)
    return {"ok": True}


@router.post("/{token}/next-lender", tags=["widget"])
async def next_lender(token: str, request: Request, db: Session = Depends(get_db)):
    sess, partner, referral, err = _active_session(db, token, request)
    if err:
        return err
    try:
        body = json.loads((await request.body()) or b"{}")
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        return JSONResponse({"detail": "Invalid request"}, status_code=422)
    if body.get("consent_accepted") is not True:
        return JSONResponse({"detail": "Please check the box to agree first."}, status_code=422)
    try:
        AS.rematch(db, referral, str(body.get("lender") or ""), signer_ip=client_ip(request))
    except ValueError as e:
        return JSONResponse({"detail": str(e)}, status_code=422)
    except PermissionError as e:
        return JSONResponse({"detail": str(e)}, status_code=409)
    except HandoffError as e:
        return JSONResponse({"detail": str(e)}, status_code=409)
    return {"ok": True}


@router.post("/{token}/send", tags=["widget"])
def send(token: str, request: Request, db: Session = Depends(get_db)):
    sess, partner, referral, err = _active_session(db, token, request)
    if err:
        return err
    try:
        handoff(db, referral)
    except HandoffError as e:
        return JSONResponse({"detail": str(e)}, status_code=409)
    except Exception:
        db.rollback()
        return JSONResponse({"detail": "We couldn't send your file. Please try again."}, status_code=502)
    return {"ok": True}


@router.put("/{token}/accounting", status_code=201, tags=["widget"])
async def upload_accounting(token: str, request: Request, db: Session = Depends(get_db)):
    sess, partner, referral, err = _active_session(db, token, request)
    if err:
        return err
    if referral.status != S.PREQUALIFIED:
        return JSONResponse({"detail": "This can no longer be added"}, status_code=409)
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > CF.MAX_BYTES:
        return JSONResponse({"detail": "That file is larger than 2 MB. Please export a shorter date range."}, status_code=413)
    data = await request.body()
    try:
        summary = CF.summarize(CF.parse_statement_csv(CF.decode_statement(data)))
    except CF.StatementError as e:
        return JSONResponse({"detail": str(e)}, status_code=422)
    app_row = db.query(Application).filter(Application.id == referral.application_id).first()
    tips = CF.suggestions(summary, app_row.loan_amount if app_row else None, app_row.loan_type if app_row else None)
    payload = json.dumps({"summary": summary, "suggestions": tips})   # only the summary is kept, never the file
    row = db.query(ReferralCashflow).filter(ReferralCashflow.referral_id == referral.id).first()
    if row:
        row.summary_json = payload
        row.created_at = datetime.now(timezone.utc)
    else:
        db.add(ReferralCashflow(referral_id=referral.id, summary_json=payload))
    db.commit()
    return {"ok": True}
