"""
Bank dashboard: one place where a bank's staff see every file Capital Goose has sent them, update a
file's status, message us on a file, and reach their named Capital Goose contact.

Sign-in reuses the existing bank login (/bank-portal/login then /bank-portal/login/mfa: password plus an
authenticator code). Every call here is scoped to the signed-in user's own bank. The dashboard shows
business-level facts only (business name, state, amount, type). Applicant personal details and documents stay
in the existing secure channel.
"""
import secrets
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.engine import statuses as S
from app.engine import applicant_service as AS
from app.engine import file_summary as FS
from app.engine.documents import DOC_TYPES
from app.engine.bank_summary import days_between, needs_response, summarize_files
from app.engine.lender_links import REASON_CODES, allowed_actions
from app.engine.ratelimit import SlidingWindowLimiter
from app.engine.referral_service import InvalidTransition, record_status
from app.models.application import Application
from app.models.bank_profile import BankProfile
from app.models.bank_user import BankUser
from app.models.partner import BankNote, LenderStatusLink, Referral, StatusEvent
from app.services.audit_service import log_event
from app.services.auth_service import verify_token

router = APIRouter()
_write_limiter = SlidingWindowLimiter(limit=30, window_seconds=60, name="bank_write")

LOAN_TYPE_LABELS = {"sba_7a": "SBA 7(a)", "sba_504": "SBA 504", "equipment": "Equipment",
                    "working_capital": "Working capital", "other": "Other"}


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.isoformat() if dt else None


def _auth(request: Request, db: Session = Depends(get_db)):
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    claims = verify_token(token, typ="access") if token else None
    if not claims:
        raise HTTPException(status_code=401, detail="Please sign in again.")
    user = db.query(BankUser).filter(BankUser.id == claims.get("bank_user_id")).first()
    if not user or user.status != "active":
        raise HTTPException(status_code=401, detail="Please sign in again.")
    bank = db.query(BankProfile).filter(BankProfile.id == user.bank_profile_id).first()
    if not bank:
        raise HTTPException(status_code=401, detail="Please sign in again.")
    return user, bank


def _bank_referrals(db, bank):
    ids = [row[0] for row in db.query(LenderStatusLink.referral_id)
           .filter(LenderStatusLink.bank_profile_id == bank.id).distinct().all()]
    if not ids:
        return []
    return db.query(Referral).filter(Referral.id.in_(ids)).order_by(Referral.updated_at.desc()).limit(300).all()


def _own_referral(db, bank, public_id):
    ref = db.query(Referral).filter(Referral.public_id == public_id).first()
    link = None
    if ref:
        link = db.query(LenderStatusLink).filter(
            LenderStatusLink.referral_id == ref.id, LenderStatusLink.bank_profile_id == bank.id).first()
    if not ref or not link:
        raise HTTPException(status_code=404, detail="File not found")   # same answer for "not yours"
    return ref


def _row(ref, app_row, now):
    return {
        "reference": ref.public_id,
        "business": ref.business_name,
        "state": ref.business_state,
        "amount": app_row.loan_amount if app_row else None,
        "loan_type": LOAN_TYPE_LABELS.get(app_row.loan_type, app_row.loan_type) if app_row else None,
        "status": ref.status,
        "submitted_at": _iso(ref.submitted_at),
        "updated_at": _iso(ref.updated_at),
        "days_since_update": days_between(ref.updated_at, now),
        "needs_response": needs_response(ref.status, ref.updated_at, now),
    }


def _apps(db, refs):
    ids = [r.application_id for r in refs]
    if not ids:
        return {}
    return {a.id: a for a in db.query(Application).filter(Application.id.in_(ids)).all()}


@router.get("/api/me", tags=["bank-dashboard"])
def me(ctx=Depends(_auth)):
    user, bank = ctx
    return {
        "bank_name": bank.name,
        "user": user.email,
        "contact": {"name": bank.rm_name, "email": bank.rm_email, "phone": bank.rm_phone},
    }


@router.get("/api/summary", tags=["bank-dashboard"])
def summary(ctx=Depends(_auth), db: Session = Depends(get_db)):
    _, bank = ctx
    refs = _bank_referrals(db, bank)
    files = [{"status": r.status, "submitted_at": r.submitted_at, "funded_at": r.funded_at, "updated_at": r.updated_at}
             for r in refs]
    return summarize_files(files, _now())


@router.get("/api/files", tags=["bank-dashboard"])
def files(ctx=Depends(_auth), db: Session = Depends(get_db)):
    _, bank = ctx
    refs = _bank_referrals(db, bank)
    apps = _apps(db, refs)
    now = _now()
    return {"files": [_row(r, apps.get(r.application_id), now) for r in refs]}


@router.get("/api/files/{public_id}", tags=["bank-dashboard"])
def file_detail(public_id: str, ctx=Depends(_auth), db: Session = Depends(get_db)):
    _, bank = ctx
    ref = _own_referral(db, bank, public_id)
    app_row = db.query(Application).filter(Application.id == ref.application_id).first()
    events = db.query(StatusEvent).filter(StatusEvent.referral_id == ref.id).order_by(StatusEvent.created_at).all()
    notes = db.query(BankNote).filter(BankNote.referral_id == ref.id, BankNote.bank_profile_id == bank.id) \
        .order_by(BankNote.created_at).all()
    return {
        "file": _row(ref, app_row, _now()),
        "timeline": [{"status": e.status, "at": _iso(e.created_at),
                      "by": "You" if e.source == "lender" else "Capital Goose",
                      "reason": REASON_CODES.get(e.reason_code)} for e in events if e.status not in (S.RECEIVED,)],
        "notes": [{"author": "You" if n.author == "bank" else "Capital Goose",
                   "label": n.author_label, "body": n.body, "at": _iso(n.created_at)} for n in notes],
        "actions": [{"status": s, "label": label} for s, label in allowed_actions(ref.status)],
        "reasons": REASON_CODES,
        "summary": FS.build(db, ref),
        "version": AS.version(db, ref),
        # Conversation with the applicant, through Capital Goose (direct customers only).
        "applicant": {
            "can_message": AS.can_message(db, ref),
            "messages": [{"author": {"lender": "You", "applicant": "Applicant"}.get(m.author, "Capital Goose"),
                          "body": m.body, "at": _iso(m.created_at),
                          "requested": DOC_TYPES.get(m.request_doc_type) if m.request_doc_type else None,
                          "resolved": bool(m.resolved_at)} for m in AS.messages(db, ref)],
            "doc_types": {k: v for k, v in DOC_TYPES.items()},
        },
    }


class StatusIn(BaseModel):
    status: str
    reason_code: Optional[str] = None


class NoteIn(BaseModel):
    body: str = Field(min_length=1, max_length=1000)


class ApplicantRequestIn(BaseModel):
    body: str = Field(default="", max_length=1000)
    doc_type: Optional[str] = None


@router.post("/api/files/{public_id}/status", tags=["bank-dashboard"])
def set_status(public_id: str, payload: StatusIn, ctx=Depends(_auth), db: Session = Depends(get_db)):
    user, bank = ctx
    if not _write_limiter.allow(f"u{user.id}"):
        raise HTTPException(status_code=429, detail="Slow down a moment.")
    ref = _own_referral(db, bank, public_id)
    allowed = {s for s, _ in allowed_actions(ref.status)}
    if payload.status not in allowed:
        raise HTTPException(status_code=409, detail="That update isn't available right now.")
    reason = payload.reason_code
    if payload.status == S.DECLINED:
        if reason not in REASON_CODES:
            raise HTTPException(status_code=422, detail="Please choose a reason for declining.")
    else:
        reason = None
    try:
        record_status(db, ref, payload.status, detail=f"reported by {bank.name} via dashboard ({user.email})",
                      source="lender", reason_code=reason)
    except InvalidTransition:
        raise HTTPException(status_code=409, detail="That update isn't available right now.")
    log_event(db, f"[bank-dashboard] referral {ref.public_id} -> {payload.status} by {bank.name}")
    return {"ok": True, "status": ref.status}


@router.post("/api/files/{public_id}/notes", tags=["bank-dashboard"])
def add_note(public_id: str, payload: NoteIn, ctx=Depends(_auth), db: Session = Depends(get_db)):
    user, bank = ctx
    if not _write_limiter.allow(f"u{user.id}"):
        raise HTTPException(status_code=429, detail="Slow down a moment.")
    ref = _own_referral(db, bank, public_id)
    body = payload.body.strip()
    if not body:
        raise HTTPException(status_code=422, detail="Please write a note.")
    db.add(BankNote(referral_id=ref.id, bank_profile_id=bank.id, author="bank", author_label=user.email, body=body))
    db.commit()
    return {"ok": True}


@router.post("/api/files/{public_id}/applicant", tags=["bank-dashboard"])
def ask_applicant(public_id: str, payload: ApplicantRequestIn, ctx=Depends(_auth), db: Session = Depends(get_db)):
    """Ask the applicant for a document or information. They're emailed and answer on their status page."""
    user, bank = ctx
    if not _write_limiter.allow(f"u{user.id}"):
        raise HTTPException(status_code=429, detail="Slow down a moment.")
    ref = _own_referral(db, bank, public_id)
    try:
        AS.lender_message(db, ref, payload.body, f"{bank.name} ({user.email})", payload.doc_type or None)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except PermissionError as e:
        raise HTTPException(status_code=409, detail=str(e))
    log_event(db, f"[bank-dashboard] {bank.name} messaged the applicant on {ref.public_id}")
    return {"ok": True}


_STYLE = """
.sum{border-collapse:collapse;width:100%;margin:6px 0 10px}.sum th{text-align:left;font-weight:600;padding:3px 8px 3px 0;color:#334155;width:45%}.sum td{padding:3px 0}
*{box-sizing:border-box}body{font-family:system-ui,sans-serif;margin:0;background:#f1f5f9;color:#0f172a}
header{background:#0f766e;color:#fff;padding:14px 20px;display:flex;justify-content:space-between;align-items:center}
header h1{font-size:18px;margin:0}header button{background:transparent;border:1px solid #fff;color:#fff;border-radius:8px;padding:6px 12px;cursor:pointer}
main{max-width:1000px;margin:0 auto;padding:16px}
.card{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:14px 16px;margin-bottom:14px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:14px}
.tile{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:12px}.tile b{font-size:24px;display:block}.tile span{font-size:12px;color:#475569}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:8px 6px;border-bottom:1px solid #e2e8f0}
tr.row{cursor:pointer}tr.row:hover{background:#f8fafc}.badge{display:inline-block;padding:2px 8px;border-radius:99px;background:#e2e8f0;font-size:12px}
.warn{background:#fef3c7}.muted{color:#475569;font-size:13px}.err{color:#b91c1c;font-size:14px;margin-top:8px}
input,select,textarea{font-size:16px;padding:9px;border:1px solid #cbd5e1;border-radius:8px;width:100%;margin-top:4px}
button.p{background:#0f766e;color:#fff;border:0;border-radius:8px;padding:10px 14px;font-size:15px;cursor:pointer;margin:6px 6px 0 0}
button.alt{background:#fff;color:#0f766e;border:1px solid #0f766e}
.login{max-width:380px;margin:60px auto}.hidden{display:none}.note{border-left:3px solid #99f6e4;padding:4px 10px;margin:8px 0;font-size:14px}
.note.me{border-color:#0f766e}.tl li{margin:4px 0;font-size:14px}
"""

_JS = """
(function(){
  var tok=null, $=function(id){return document.getElementById(id);};
  function el(tag,attrs,kids){var e=document.createElement(tag);for(var k in (attrs||{})){if(k==='text')e.textContent=attrs[k];else if(k==='class')e.className=attrs[k];else e.setAttribute(k,attrs[k]);}
    (kids||[]).forEach(function(c){e.appendChild(typeof c==='string'?document.createTextNode(c):c);});return e;}
  function api(path,opts){opts=opts||{};opts.headers=Object.assign({'Authorization':'Bearer '+tok,'Content-Type':'application/json'},opts.headers||{});
    return fetch(path,opts).then(function(r){return r.json().then(function(j){if(r.status===401){signOut();throw new Error('signed out');}if(!r.ok)throw new Error(j.detail||'Something went wrong');return j;});});}
  function money(n){return n==null?'':'$'+Number(n).toLocaleString();}
  function label(s){return String(s).replace(/_/g,' ');}
  function show(id,on){$(id).classList.toggle('hidden',!on);}
  function signOut(){tok=null;try{sessionStorage.removeItem('cgbank');}catch(e){} show('app',false);show('login',true);$('step1').classList.remove('hidden');$('step2').classList.add('hidden');}

  var challenge=null;
  $('f1').addEventListener('submit',function(e){e.preventDefault();$('e1').textContent='';
    fetch('/bank-portal/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email:$('em').value.trim(),password:$('pw').value})})
    .then(function(r){return r.json().then(function(j){if(!r.ok)throw new Error(j.detail||'Could not sign in');return j;});})
    .then(function(j){challenge=j.challenge_token;$('pw').value='';$('step1').classList.add('hidden');$('step2').classList.remove('hidden');$('code').focus();})
    .catch(function(x){$('e1').textContent=x.message;});});
  $('f2').addEventListener('submit',function(e){e.preventDefault();$('e2').textContent='';
    fetch('/bank-portal/login/mfa',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({challenge_token:challenge,code:$('code').value.trim()})})
    .then(function(r){return r.json().then(function(j){if(!r.ok)throw new Error(j.detail||'Invalid code');return j;});})
    .then(function(j){tok=j.access_token;try{sessionStorage.setItem('cgbank',tok);}catch(e){} $('code').value='';start();})
    .catch(function(x){$('e2').textContent=x.message;});});
  $('out').addEventListener('click',signOut);

  function start(){show('login',false);show('app',true);
    api('/bank/api/me').then(function(m){$('bn').textContent=m.bank_name+' - Capital Goose dashboard';
      var c=m.contact||{},box=$('rm');box.textContent='';
      if(c.name||c.email||c.phone){box.appendChild(el('b',{text:'Your Capital Goose contact'}));
        box.appendChild(el('div',{text:c.name||''}));
        if(c.email)box.appendChild(el('div',{class:'muted',text:c.email}));
        if(c.phone)box.appendChild(el('div',{class:'muted',text:c.phone}));
      }else{box.appendChild(el('span',{class:'muted',text:'Your Capital Goose contact will appear here.'}));}
    }).catch(function(){});
    loadSummary();loadFiles();}
  function loadSummary(){api('/bank/api/summary').then(function(s){var t=$('tiles');t.textContent='';
    [['Open files',s.open],['Funded',s.funded],['Declined',s.declined],['Need a response',s.needs_response],
     ['Avg days to fund',s.avg_days_to_fund==null?'-':s.avg_days_to_fund]].forEach(function(p){
      t.appendChild(el('div',{class:'tile'},[el('b',{text:String(p[1])}),el('span',{text:p[0]})]));});}).catch(function(){});}
  function loadFiles(){api('/bank/api/files').then(function(d){var b=$('rows');b.textContent='';
    if(!d.files.length){b.appendChild(el('tr',{},[el('td',{colspan:'5',class:'muted',text:'No files yet. Files appear here when Capital Goose sends them to you.'})]));return;}
    d.files.forEach(function(f){var tr=el('tr',{class:'row'+(f.needs_response?' warn':'')},[
      el('td',{text:f.reference}),el('td',{text:f.business||''}),el('td',{text:(money(f.amount)+' '+(f.loan_type||'')).trim()}),
      el('td',{},[el('span',{class:'badge',text:label(f.status)})]),
      el('td',{class:'muted',text:f.days_since_update==null?'':(f.days_since_update+'d ago')})]);
      tr.addEventListener('click',function(){openFile(f.reference);});b.appendChild(tr);});}).catch(function(){});}

  var liveRef=null, liveV=null, liveTimer=null;
  function typing(){var a=document.activeElement;if(a&&(a.tagName==='TEXTAREA'||a.tagName==='INPUT'||a.tagName==='SELECT'))return true;
    var t=$('detail').querySelectorAll('textarea');for(var i=0;i<t.length;i++){if(t[i].value.trim())return true;}return false;}
  function watch(ref,v){liveRef=ref;liveV=v;if(liveTimer)clearTimeout(liveTimer);
    liveTimer=setTimeout(function poll(){if(liveRef!==ref||!tok)return;
      if(document.visibilityState!=='visible'||typing()){liveTimer=setTimeout(poll,15000);return;}
      api('/bank/api/files/'+encodeURIComponent(ref)).then(function(d){if(liveRef!==ref)return;
        if(d.version!==liveV){openFile(ref);}else{liveTimer=setTimeout(poll,15000);}})
      .catch(function(){liveTimer=setTimeout(poll,60000);});},15000);}
  function sumTable(s){var t=el('table',{class:'sum'});function row(k,v){t.appendChild(el('tr',{},[el('th',{text:k}),el('td',{text:v})]));}
    var fi=s.financials||{};
    row('Request',[money(s.request.amount),s.request.loan_type].filter(Boolean).join(' - '));
    row('Business',[s.business.name,s.business.industry,s.business.state].filter(Boolean).join(' - '));
    row('Time in business',s.business.years_in_business!=null?s.business.years_in_business+' years':'Not provided');
    row('Annual revenue',fi.annual_revenue!=null?money(fi.annual_revenue):'Not provided');
    row('Net operating income',fi.annual_net_operating_income!=null?money(fi.annual_net_operating_income):'Not provided');
    row('Existing debt payments',fi.annual_debt_payments!=null?money(fi.annual_debt_payments)+' / year':'Not provided');
    row('Existing debt coverage',fi.existing_debt_coverage?fi.existing_debt_coverage+'x':(fi.annual_debt_payments?'Not available':'No existing debt'));
    row('Credit',s.credit||'Not provided');
    var got=s.documents.filter(function(x){return x.received;}).length;
    row('Documents',got+' of '+s.documents.length+' received'+(s.open_requests?(' - '+s.open_requests+' requested from applicant'):''));
    return t;}
  function openFile(ref){api('/bank/api/files/'+encodeURIComponent(ref)).then(function(d){var p=$('detail');p.textContent='';show('detail',true);
    watch(ref,d.version);
    var f=d.file;p.appendChild(el('h3',{text:(f.business||'File')+' - '+f.reference}));
    p.appendChild(el('p',{class:'muted',text:[money(f.amount),f.loan_type,f.state,'Status: '+label(f.status)].filter(Boolean).join(' | ')}));
    if(d.summary){p.appendChild(el('h4',{text:'File summary'}));p.appendChild(sumTable(d.summary));
      if(d.summary.why_matched&&d.summary.why_matched.length){var ul=el('ul');d.summary.why_matched.forEach(function(w){ul.appendChild(el('li',{text:w}));});
        p.appendChild(el('p',{class:'muted',text:'Why it matched your criteria (figures provided by the applicant):'}));p.appendChild(ul);}}
    var err=el('div',{class:'err'});
    if(d.actions.length){var reason=el('select',{},[el('option',{value:'',text:'If declining, choose a reason'})]);
      Object.keys(d.reasons).forEach(function(k){reason.appendChild(el('option',{value:k,text:d.reasons[k]}));});
      var bar=el('div');d.actions.forEach(function(a){var b=el('button',{class:'p'+(a.status==='declined'?' alt':''),type:'button',text:a.label});
        b.addEventListener('click',function(){err.textContent='';
          api('/bank/api/files/'+encodeURIComponent(ref)+'/status',{method:'POST',body:JSON.stringify({status:a.status,reason_code:a.status==='declined'?reason.value:null})})
          .then(function(){openFile(ref);loadFiles();loadSummary();}).catch(function(x){err.textContent=x.message;});});bar.appendChild(b);});
      p.appendChild(el('p',{class:'muted',text:'Update this file:'}));p.appendChild(reason);p.appendChild(bar);}
    p.appendChild(err);
    var ap=d.applicant||{};
    if(ap.can_message||(ap.messages&&ap.messages.length)){
      p.appendChild(el('h4',{text:'Applicant'}));
      p.appendChild(el('p',{class:'muted',text:'Ask the applicant for a document or information. They are emailed and answer here.'}));
      (ap.messages||[]).forEach(function(m){p.appendChild(el('div',{class:'note'+(m.author==='You'?' me':'')},[el('b',{text:m.author+': '}),
        document.createTextNode(m.body+(m.requested?(' [requested: '+m.requested+(m.resolved?', uploaded':'')+']'):''))]));});
      if(ap.can_message){var dt=el('select',{},[el('option',{value:'',text:'No document, just a message'})]);
        Object.keys(ap.doc_types).forEach(function(k){if(k!=='other')dt.appendChild(el('option',{value:k,text:'Request: '+ap.doc_types[k]}));});
        var ab=el('textarea',{rows:'3',maxlength:'1000',placeholder:'Message to the applicant'});
        var asend=el('button',{class:'p',type:'button',text:'Send to applicant'});var aerr=el('div',{class:'err'});
        asend.addEventListener('click',function(){aerr.textContent='';if(!ab.value.trim()&&!dt.value)return;
          api('/bank/api/files/'+encodeURIComponent(ref)+'/applicant',{method:'POST',body:JSON.stringify({body:ab.value,doc_type:dt.value||null})})
          .then(function(){openFile(ref);}).catch(function(x){aerr.textContent=x.message;});});
        p.appendChild(dt);p.appendChild(ab);p.appendChild(asend);p.appendChild(aerr);}
    }
    p.appendChild(el('h4',{text:'Messages with Capital Goose'}));
    if(!d.notes.length)p.appendChild(el('p',{class:'muted',text:'No messages yet.'}));
    d.notes.forEach(function(n){p.appendChild(el('div',{class:'note'+(n.author==='You'?' me':'')},[el('b',{text:n.author+': '}),document.createTextNode(n.body)]));});
    var ta=el('textarea',{rows:'3',maxlength:'1000',placeholder:'Message the Capital Goose team about this file'});
    var send=el('button',{class:'p',type:'button',text:'Send message'});var nerr=el('div',{class:'err'});
    send.addEventListener('click',function(){nerr.textContent='';if(!ta.value.trim())return;
      api('/bank/api/files/'+encodeURIComponent(ref)+'/notes',{method:'POST',body:JSON.stringify({body:ta.value})}).then(function(){openFile(ref);}).catch(function(x){nerr.textContent=x.message;});});
    p.appendChild(ta);p.appendChild(send);p.appendChild(nerr);
    p.appendChild(el('h4',{text:'History'}));var ul=el('ul',{class:'tl'});
    d.timeline.forEach(function(t){ul.appendChild(el('li',{text:label(t.status)+(t.reason?' ('+t.reason+')':'')+' - '+t.by+' - '+new Date(t.at).toLocaleString()}));});
    p.appendChild(ul);
    var close=el('button',{class:'p alt',type:'button',text:'Close'});close.addEventListener('click',function(){show('detail',false);});p.appendChild(close);
    p.scrollIntoView({behavior:'smooth'});
  }).catch(function(x){});}

  try{var t=sessionStorage.getItem('cgbank'); if(t){tok=t;start();}}catch(e){}
})();
"""


@router.get("", response_class=HTMLResponse, tags=["bank-dashboard"])
def page():
    nonce = secrets.token_urlsafe(16)
    html = (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'><meta name='robots' content='noindex'>"
        f"<title>Capital Goose - bank dashboard</title><style nonce='{nonce}'>{_STYLE}</style></head><body>"
        "<header><h1 id='bn'>Capital Goose bank dashboard</h1><button id='out' type='button'>Sign out</button></header>"
        "<main>"
        "<div id='login' class='card login'><h2>Sign in</h2>"
        "<div id='step1'><form id='f1'><label>Email<input id='em' type='email' autocomplete='username' required></label>"
        "<label>Password<input id='pw' type='password' autocomplete='current-password' required></label>"
        "<div class='err' id='e1' role='alert'></div><button class='p' type='submit'>Continue</button></form></div>"
        "<div id='step2' class='hidden'><form id='f2'><p class='muted'>Enter the 6-digit code from your authenticator app.</p>"
        "<input id='code' inputmode='numeric' autocomplete='one-time-code' maxlength='8' required>"
        "<div class='err' id='e2' role='alert'></div><button class='p' type='submit'>Sign in</button></form></div></div>"
        "<div id='app' class='hidden'><div class='card' id='rm'></div><div class='tiles' id='tiles'></div>"
        "<div class='card'><h3>Your files</h3><table><thead><tr><th>Reference</th><th>Business</th><th>Request</th>"
        "<th>Status</th><th>Last update</th></tr></thead><tbody id='rows'></tbody></table></div>"
        "<div class='card hidden' id='detail'></div></div></main>"
        f"<script nonce='{nonce}'>{_JS}</script></body></html>"
    )
    csp = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'; "
           "form-action 'none'; base-uri 'none'; frame-ancestors 'none'")
    return HTMLResponse(html, headers={
        "Content-Security-Policy": csp, "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex, nofollow", "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff"})
