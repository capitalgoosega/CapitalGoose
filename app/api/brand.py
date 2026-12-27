"""
Capital Goose's own look (capitalgoose.io) for the pages and emails a direct applicant sees.

Partner widgets embedded on other companies' sites keep the neutral look: only pages for the built-in
"Capital Goose Direct" partner get the `cg` class and this header and footer.

Fonts (Inter, Space Grotesk; SIL Open Font License, see app/static/fonts/LICENSE-*.txt) are served
from this app because the pages' Content-Security-Policy allows no outside fonts. The logo is loaded
from capitalgoose.io, which the branded pages' policy allows as an image source.
"""
from html import escape
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import Response

from app.engine import statuses as S

router = APIRouter()

LOGO_URL = "https://capitalgoose.io/wp-content/uploads/2026/04/Capital-Goose-3-scaled.png"
LOGO_ORIGIN = "https://capitalgoose.io"
SUPPORT_EMAIL = "info@capitalgoose.io"
SITE_URL = "https://capitalgoose.io"

NAVY, CARD, ORANGE, GREEN = "#0A0F1E", "#0D162C", "#FF9F1C", "#34D399"

_FONT_DIR = Path(__file__).resolve().parent.parent / "static" / "fonts"
_FONTS = {p.name for p in _FONT_DIR.glob("*.woff2")}


@router.get("/static/fonts/{name}", include_in_schema=False)
def font(name: str):
    if name not in _FONTS:
        return Response(status_code=404)
    return Response((_FONT_DIR / name).read_bytes(), media_type="font/woff2",
                    headers={"Cache-Control": "public, max-age=31536000, immutable",
                             "Access-Control-Allow-Origin": "*"})


def csp_extra():
    """Added to a branded page's Content-Security-Policy."""
    return f"font-src 'self'; img-src {LOGO_ORIGIN}; "


_FACES = "".join(
    f"@font-face{{font-family:'{fam}';font-style:normal;font-weight:{w};font-display:swap;"
    f"src:url('/static/fonts/{file}-latin-{w}-normal.woff2') format('woff2')}}"
    for fam, file, weights in (("Inter", "inter", (400, 500, 600)), ("Space Grotesk", "space-grotesk", (500, 600, 700)))
    for w in weights)

# Layered over the widget's base CSS when the body has class `cg`.
CSS = _FACES + f"""
body.cg{{max-width:none;padding:0;background:{NAVY};color:#8A9BBF;font-family:Inter,system-ui,sans-serif;-webkit-font-smoothing:antialiased}}
.cg a{{color:{ORANGE}}}.cg a:hover{{color:#FFB74D}}
.cg .cg-top{{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:14px 20px;border-bottom:1px solid #18223D}}
.cg .cg-top img{{height:40px;width:auto;display:block}}
.cg .cg-lock{{display:flex;align-items:center;gap:6px;font-size:13px;font-weight:500;color:#8A9BBF}}
.cg .cg-live{{color:{GREEN}}}.cg .cg-live i{{width:8px;height:8px;border-radius:50%;background:{GREEN};display:inline-block}}
.cg .cg-main{{max-width:760px;margin:0 auto;padding:28px 20px 40px}}
.cg .cg-foot{{border-top:1px solid #18223D;padding:20px;display:flex;flex-wrap:wrap;justify-content:space-between;gap:10px;font-size:13px;color:#8A9BBF}}
.cg .cg-foot nav{{display:flex;gap:18px}}
.cg h1,.cg h2,.cg h3{{font-family:'Space Grotesk',Inter,sans-serif;color:#F5F7FF}}
.cg h1{{font-size:clamp(32px,6vw,48px);line-height:1.08;margin:12px 0 10px;font-weight:700}}.cg h1 em{{font-style:normal;color:{ORANGE}}}
.cg h2{{font-size:26px;margin:0 0 6px}}.cg h3{{font-size:19px;font-weight:600;margin:0 0 14px;color:#F5F7FF}}
.cg .muted{{color:#8A9BBF}}.cg p{{line-height:1.55}}
.cg .pill{{display:inline-flex;align-items:center;gap:6px;padding:5px 11px;border-radius:999px;border:1px solid rgba(52,211,153,.35);background:rgba(52,211,153,.08);font-size:11px;font-weight:600;letter-spacing:.07em;color:{GREEN};text-transform:uppercase}}
.cg .steps{{display:flex;gap:8px;margin:22px 0}}.cg .steps i{{flex:1;height:4px;border-radius:2px;background:#24304F}}.cg .steps i.on{{background:{ORANGE}}}
.cg .card{{background:{CARD};border:1px solid rgba(255,159,28,.15);border-radius:20px;padding:26px;margin-top:18px}}
.cg label{{color:#C5D0EA;font-weight:500;margin-top:14px}}
.cg input,.cg select,.cg textarea{{background:#0A1224;border:1px solid #24304F;color:#F5F7FF;border-radius:10px;padding:12px 14px;font-family:Inter,sans-serif}}
.cg input:focus,.cg select:focus,.cg textarea:focus{{outline:2px solid {ORANGE};outline-offset:1px;border-color:transparent}}
.cg input::placeholder,.cg textarea::placeholder{{color:#6F7FA3}}
.cg input[type=checkbox]{{width:22px;height:22px;accent-color:{ORANGE}}}
.cg .chk{{align-items:center;margin-top:16px}}.cg .chk label{{color:#F5F7FF;font-size:15px;margin:0}}.cg .chk input{{margin:0;flex:none}}
.cg .cg-main>h3{{margin-top:32px}}.cg .doc .done{{margin-left:auto}}
.cg .consent{{background:#0A1224;border:1px solid #24304F;border-radius:12px;max-height:180px;overflow:auto;padding:6px 16px;color:#A9B6D3;line-height:1.6}}
.cg button{{background:{ORANGE};color:#000;font-family:'Space Grotesk',Inter,sans-serif;font-weight:600;font-size:17px;border-radius:10px;padding:15px;min-height:52px}}
.cg button:hover{{background:#FFB24D}}.cg button[disabled]{{opacity:1;background:#3A3220;color:#B8A27A}}
.cg .btn2{{background:transparent;border:1px solid {ORANGE};color:{ORANGE}}}.cg .btn2:hover{{background:rgba(255,159,28,.08)}}
.cg .err{{color:#FCA5A5}}
.cg .ok,.cg .no{{background:{CARD};border-radius:20px;padding:22px;margin-top:0}}
.cg .ok{{border:1px solid rgba(52,211,153,.35)}}.cg .no{{border:1px solid #24304F}}
.cg .ok h2,.cg .no h2{{font-size:30px;margin:12px 0 8px}}.cg .ok p,.cg .no p{{color:#A9B6D3}}.cg .ok strong{{color:#F5F7FF}}
.cg .ok ul,.cg .no ul{{color:#A9B6D3;padding-left:20px}}
.cg .eyebrow{{font-size:12px;font-weight:600;letter-spacing:.08em;color:{ORANGE};text-transform:uppercase}}
.cg .docs-head{{display:flex;justify-content:space-between;align-items:baseline;margin-top:28px}}.cg .docs-head h3{{margin:0}}
.cg .docs-head b{{color:{ORANGE};font-size:14px}}
{"".join(f".cg .bar i.w{n}{{width:{n}%}}" for n in range(0, 101, 10))}
.cg .bar{{height:6px;border-radius:3px;background:#24304F;margin:12px 0 14px}}.cg .bar i{{display:block;height:6px;border-radius:3px;background:{ORANGE}}}
.cg .doc{{background:{CARD};border:1px solid #18223D;border-radius:14px;padding:14px 16px;margin-top:8px;color:#F5F7FF;font-weight:600}}
.cg .doc .hint{{color:#8A9BBF;font-weight:400;font-size:12.5px;line-height:1.5}}.cg .doc .hint a{{color:{ORANGE}}}
.cg .doc.have{{opacity:.92}}.cg .done{{color:{GREEN};font-weight:600}}
.cg .doc input[type=file]{{background:transparent;border:0;padding:0;color:#8A9BBF;font-size:13px}}
.cg .doc input[type=file]::file-selector-button{{background:transparent;color:{ORANGE};border:1px solid {ORANGE};border-radius:10px;padding:9px 14px;margin-right:10px;font:600 14px 'Space Grotesk',Inter,sans-serif;cursor:pointer}}
.cg .req{{background:rgba(255,159,28,.08);border:1px solid rgba(255,159,28,.45);border-radius:16px;padding:18px;margin-top:18px}}
.cg .req h3{{font-size:16px;margin-bottom:6px}}.cg .req .doc{{background:transparent;border:0;padding:6px 0;margin:0}}
.cg .tips,.cg .coach{{background:{CARD};border:1px solid #24304F;border-radius:14px;color:#A9B6D3}}.cg .coach b{{color:#F5F7FF}}
.cg .tips li span{{color:#8A9BBF}}.cg .tips strong{{color:#F5F7FF}}
.cg .msg{{border:1px solid #18223D;background:{CARD};border-radius:14px 14px 14px 4px;padding:12px 14px;margin:10px 0;color:#F5F7FF;max-width:520px}}
.cg .msg.me{{margin-left:auto;background:#1A2440;border-color:#2A3757;border-radius:14px 14px 4px 14px}}.cg .msg small{{color:#8A9BBF;margin-bottom:4px}}
.cg .tl{{list-style:none;padding:0}}.cg .tl li{{color:#8A9BBF;font-size:14px}}
.cg .track{{display:flex;margin:22px 0 4px}}.cg .track div{{flex:1;display:flex;flex-direction:column;align-items:center;gap:6px;font-size:11.5px;color:#8A9BBF;text-align:center}}
.cg .track span{{width:26px;height:26px;border-radius:50%;box-sizing:border-box;border:2px solid #24304F;display:flex;align-items:center;justify-content:center;color:{NAVY};font-weight:700;font-size:14px}}
.cg .track .d span{{background:{GREEN};border-color:{GREEN}}}.cg .track .d{{color:#C5D0EA}}
.cg .track .c span{{background:{ORANGE};border-color:{ORANGE};box-shadow:0 0 0 5px rgba(255,159,28,.2)}}.cg .track .c{{color:{ORANGE};font-weight:600}}
@media (max-width:560px){{.cg .card{{padding:20px}}.cg .row{{flex-wrap:wrap}}.cg .row>div{{flex:1 1 140px}}}}
"""

# Extra rules for the lender-facing pages (status page, portal, dashboard). Used together with CSS on <body class="cg">.
BANK_EXTRA = f"""
.cg button{{border:0;cursor:pointer}}.cg .cg-main.narrow button{{margin-top:4px}}
.cg .cg-main.wide{{max-width:1000px}}.cg .cg-main.narrow{{max-width:480px}}
.cg .cg-top .who{{display:flex;align-items:center;gap:12px;font-size:13px;font-weight:500;color:#C5D0EA}}
.cg .cg-top button{{min-height:0;padding:8px 14px;font-size:14px;background:transparent;border:1px solid {ORANGE};color:{ORANGE}}}
.cg .cg-top button:hover{{background:rgba(255,159,28,.08)}}
.cg .hidden{{display:none}}
.cg .login{{max-width:420px;margin:40px auto 0}}
.cg strong,.cg b{{color:#F5F7FF}}.cg li{{color:#C5D0EA}}
.cg h4{{font-family:'Space Grotesk',Inter,sans-serif;font-size:15px;color:#F5F7FF;margin:16px 0 6px}}
.cg input,.cg select,.cg textarea{{width:100%;margin-top:4px;font-size:16px;box-sizing:border-box}}
.cg button.p{{min-height:44px;padding:10px 16px;font-size:15px;margin:6px 6px 0 0}}
.cg button.alt{{background:transparent;border:1px solid {ORANGE};color:{ORANGE}}}.cg button.alt:hover{{background:rgba(255,159,28,.08)}}
.cg .card{{overflow-x:auto}}
.cg .tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:18px 0}}
.cg .tile{{background:{CARD};border:1px solid #18223D;border-radius:14px;padding:14px 16px}}
.cg .tile b{{font-family:'Space Grotesk',Inter,sans-serif;font-size:28px;display:block;color:#F5F7FF}}.cg .tile span{{font-size:12px;color:#8A9BBF}}
.cg table{{width:100%;border-collapse:collapse;font-size:14px}}
.cg th,.cg td{{text-align:left;padding:10px 8px;border-bottom:1px solid #18223D;color:#C5D0EA;vertical-align:top}}
.cg thead th{{font-size:12px;font-weight:600;letter-spacing:.05em;text-transform:uppercase;color:#8A9BBF}}
.cg tr.row{{cursor:pointer}}.cg tr.row:hover{{background:#101B36}}.cg tr.warn{{background:rgba(255,159,28,.1)}}
.cg .badge{{display:inline-block;padding:3px 10px;border-radius:999px;border:1px solid rgba(255,159,28,.45);background:rgba(255,159,28,.08);color:{ORANGE};font-size:12px;font-weight:600;text-transform:capitalize}}
.cg .sum{{background:{CARD};border:1px solid rgba(255,159,28,.15);border-radius:16px;padding:6px 18px 16px;margin:16px 0}}
.cg table.sum{{display:table;padding:6px 14px;border-radius:12px}}
.cg .sum th{{width:45%;font-size:14px;font-weight:500;color:#8A9BBF;text-transform:none;letter-spacing:0}}.cg .sum td{{color:#F5F7FF;font-weight:500}}
.cg .sum tr:last-child th,.cg .sum tr:last-child td{{border-bottom:0}}
.cg .docs{{list-style:none;padding-left:0}}.cg .docs li{{margin:4px 0}}
.cg .note{{background:{CARD};border:1px solid #18223D;border-radius:14px 14px 14px 4px;padding:10px 14px;margin:8px 0;font-size:14px;color:#F5F7FF;max-width:560px}}
.cg .note.me{{margin-left:auto;background:#1A2440;border-color:#2A3757;border-radius:14px 14px 4px 14px}}
.cg .msg small,.cg .note small{{display:block}}
.cg .tl{{padding-left:18px}}.cg .tl li{{margin:4px 0;font-size:14px;color:#8A9BBF}}
.cg #error{{color:#FCA5A5;margin-top:10px}}.cg code{{color:#FFB74D;font-size:16px;word-break:break-all}}
.cg #docs{{list-style:none;padding:0}}.cg #docs li{{margin:10px 0}}
@media (max-width:560px){{.cg .cg-top .who span{{display:none}}.cg th,.cg td{{padding:8px 6px}}}}
"""

_LOCK = ("<svg width='15' height='15' viewBox='0 0 24 24' fill='none' stroke='#34D399' stroke-width='2' aria-hidden='true'>"
         "<rect x='5' y='11' width='14' height='10' rx='2'/><path d='M8 11V7a4 4 0 0 1 8 0v4'/></svg>")


def header_html(live=False):
    right = ("<div class='cg-lock cg-live'><i></i>Live</div>" if live
             else f"<div class='cg-lock'>{_LOCK}Secure application</div>")
    return (f"<header class='cg-top'><a href='{SITE_URL}' aria-label='Capital Goose home'>"
            f"<img src='{LOGO_URL}' alt='Capital Goose' width='153' height='40'></a>{right}</header>")


def footer_html(private_note=False):
    left = ("This private link is just for you. Please don't forward it." if private_note
            else f"Questions? <a href='mailto:{SUPPORT_EMAIL}'>{SUPPORT_EMAIL}</a>")
    return (f"<footer class='cg-foot'><div>{left}</div><nav><a href='mailto:{SUPPORT_EMAIL}'>Contact</a>"
            f"<a href='{SITE_URL}'>capitalgoose.io</a></nav></footer>")


def page(inner, live=False, private_note=False):
    return f"{header_html(live)}<main class='cg-main'>{inner}</main>{footer_html(private_note)}"


def steps_html(done):
    """The 3-step bar: apply, documents, send."""
    return "<div class='steps' aria-hidden='true'>" + "".join(
        f"<i class='{'on' if i < done else ''}'></i>" for i in range(3)) + "</div>"


TRACK = [("Matched", None), ("Sent", S.SUBMITTED), ("Review", S.LENDER_RECEIVED),
         ("Approved", S.APPROVED), ("Funded", S.FUNDED)]


def _track_index(status):
    order = {S.PREQUALIFIED: 0, S.SUBMITTED: 1, S.LENDER_RECEIVED: 2, S.APPROVED: 3, S.CLOSING: 3, S.FUNDED: 4}
    return order.get(status)


def track_html(status):
    """Matched > Sent > Review > Approved > Funded, for a file on its forward path. Empty otherwise."""
    cur = _track_index(status)
    if cur is None:
        return ""
    cells = []
    for i, (label, _) in enumerate(TRACK):
        done = i < cur or (i == cur and status == S.FUNDED)
        cls = "d" if done else ("c" if i == cur else "")
        mark = "&#10003;" if done else ""
        cells.append(f"<div role='listitem' class='{cls}'><span>{mark}</span>{label}</div>")
    return f"<div class='track' role='list' aria-label='Where your file stands'>{''.join(cells)}</div>"


# ---- email ----------------------------------------------------------------------------------------

def _email_track(status):
    cur = _track_index(status)
    if cur is None or cur == 0:
        return ""
    names = ["Matched", "Sent", "Under review", "Approved", "Funded"]
    parts = [f"<span style='color:#B35F00;font-weight:bold'>{n}</span>" if i == cur else n for i, n in enumerate(names)]
    return ("<table role='presentation' width='100%' cellpadding='0' cellspacing='0' style='margin:4px 0 18px'><tr>"
            "<td style='background:#F4F6FA;border-radius:12px;padding:14px 16px;font-family:Arial,sans-serif'>"
            "<div style='font-size:12px;font-weight:bold;color:#4A5675;letter-spacing:.04em'>WHERE YOUR FILE STANDS</div>"
            f"<div style='font-size:14px;color:#141B2E;margin-top:6px'>{' &rarr; '.join(parts)}</div></td></tr></table>")


def email_html(heading, first_name, paragraphs, link, link_label, eyebrow=None, status=None, private=True):
    """A branded applicant email: navy header with the logo, white body, orange button. Inline styles only."""
    hi = f"Hi {escape(first_name)}," if first_name else "Hello,"
    body = "".join(f"<p style='margin:0 0 14px;font-size:15px;line-height:1.6;color:#3A4560'>{p}</p>" for p in paragraphs)
    tag = (f"<td align='right' style='font-family:Arial,sans-serif;font-size:11px;font-weight:bold;letter-spacing:.08em;"
           f"color:{ORANGE}'>{escape(eyebrow.upper())}</td>") if eyebrow else "<td></td>"
    button = (f"<table role='presentation' cellpadding='0' cellspacing='0' style='margin:6px 0 20px'><tr>"
              f"<td style='background:{ORANGE};border-radius:10px'><a href='{escape(link)}' style='display:inline-block;"
              f"padding:14px 24px;font-family:Arial,sans-serif;font-size:15px;font-weight:bold;color:#000000;"
              f"text-decoration:none'>{escape(link_label)}</a></td></tr></table>") if link else ""
    note = ("<p style='margin:0;font-size:13px;line-height:1.55;color:#4A5675'>This private link is just for you. "
            "Please don't forward it.</p>") if private and link else ""
    return (
        "<!doctype html><html><body style='margin:0;padding:0;background:#E9ECF3'>"
        "<table role='presentation' width='100%' cellpadding='0' cellspacing='0' style='background:#E9ECF3'><tr><td align='center' style='padding:24px 12px'>"
        "<table role='presentation' width='100%' cellpadding='0' cellspacing='0' style='max-width:560px;background:#FFFFFF;border-radius:16px;overflow:hidden'>"
        f"<tr><td style='background:{NAVY};padding:18px 26px'><table role='presentation' width='100%' cellpadding='0' cellspacing='0'><tr>"
        f"<td><img src='{LOGO_URL}' alt='Capital Goose' width='153' height='40' style='display:block;border:0;height:40px;width:auto'></td>{tag}"
        "</tr></table></td></tr>"
        "<tr><td style='padding:28px 26px 8px;font-family:Arial,sans-serif'>"
        f"<h1 style='margin:0 0 16px;font-family:\"Space Grotesk\",Arial,sans-serif;font-size:24px;line-height:1.25;color:#141B2E'>{escape(heading)}</h1>"
        f"<p style='margin:0 0 14px;font-size:15px;line-height:1.6;color:#3A4560'>{hi}</p>{body}{button}{_email_track(status)}{note}"
        "</td></tr>"
        "<tr><td style='border-top:1px solid #E3E7EF;padding:16px 26px;font-family:Arial,sans-serif;font-size:12px;line-height:1.6;color:#4A5675'>"
        f"Capital Goose &middot; Questions? Write to <a href='mailto:{SUPPORT_EMAIL}' style='color:#B35F00'>{SUPPORT_EMAIL}</a>"
        "</td></tr></table></td></tr></table></body></html>")
