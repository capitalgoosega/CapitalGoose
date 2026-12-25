# Capital Goose headless engine — partner API (v1, pilot)

Capital Goose is the decision engine behind a partner's own screens. A partner collects the
applicant's consent in their UI, calls us, and gets back a prequalification naming one lender.

## Auth
Send `X-API-Key: cg_<mode>_...` on every `/v1` call. Keys are issued by us
(`POST /admin/partners`), shown once, and stored only as a hash. `sandbox` keys use
**simulated** credit data (random scores — never for real applicants) unless `CREDIT_PROVIDER=self_reported`.
`live` keys are refused (503) while the provider is `simulated`, and until the consent wording in use is
approved (see **Consent** below).
Limit: 120 requests/minute per partner.

## Submit a referral
`POST /v1/referrals` (optional `Idempotency-Key` header — retries return the original)

```json
{
  "external_ref": "your-own-id",
  "applicant": {"first_name": "", "last_name": "", "email": "", "dob": "YYYY-MM-DD",
                "address": {"street": "", "city": "", "state": "GA", "zip": ""}},
  "business": {"legal_name": "", "state": "GA", "industry": "construction",
               "years_in_business": 5, "annual_revenue": 900000,
               "annual_net_operating_income": 300000, "annual_debt_payments": 100000},
  "loan": {"amount": 250000, "type": "sba_7a"},
  "consent": {"accepted": true, "signer_name": "", "consent_version": "widget-2026-12-sr-v1",
              "captured_at": "2026-11-22T13:00:00Z", "ip_address": "applicant's IP"}
}
```
`consent.accepted` must be `true`; nothing is pulled without it. Live partners must send the
`consent_version` from `GET /v1/consent` (anything else is refused with 422). Under-18 applicants are declined
before any credit pull. DOB and address are used for the check/pull and **not stored**.
The credit score is never returned to partners.

Response: `referral_id`, `status`, `prequalification {matched, lender, likely_range, reasons, blockers}`, `timeline`.
`likely_range` is `{min,max}` from the matched lender's loan-size limits, or `null` when none are configured
(set them with `PATCH /admin/lenders/{id}` `min_loan_amount` / `max_loan_amount`; unset = not enforced).
Only lenders that are **active**, **verified** and have a **contact email** are matched. A lender added through
`POST /admin/lenders` starts unverified: set `verified: true` with `PATCH /admin/lenders/{id}` once its terms are confirmed.

## Consent

`GET /v1/consent` returns `{consent_version, text, paragraphs, approved}`: the exact wording to show the applicant
before they submit, and the version to send back as `consent.consent_version`. The wording follows
`CREDIT_PROVIDER`: in `self_reported` mode it says no credit report is pulled; otherwise it is the bureau
(soft-pull) wording. Both texts live in `app/engine/consent.py`.

Approval is per version. Live referrals and live widget sessions are refused (503) until
`CONSENT_APPROVED_VERSION` on Railway equals the version in use (set it only after counsel signs off on that
exact text). The older `CONSENT_TEXT_APPROVED=true` still works, but only ever approves the November bureau
wording, so a changed text can never go live on an old approval.

## Read status
`GET /v1/referrals/{referral_id}` and `GET /v1/referrals?external_ref=&status=`

Statuses: `received → prequalified → submitted → lender_received → approved → closing → funded`,
with exits `no_match`, `declined`, `withdrawn`.

## Hosted form + embeddable widget
For partners with no UI of their own, or who want the consent screen to be ours.

1. **Your server** calls `POST /v1/widget-sessions` with your API key and optional
   `{external_ref, allowed_origin: "https://app.yoursite.com", prefill: {first_name, last_name, email, legal_name, state, years_in_business, annual_revenue, loan_amount, loan_type}}`.
   It returns a single-use `token` (valid 30 minutes), `embed_url` and `script_url`.
2. **The browser** never sees your API key. Embed with either an iframe on `embed_url`, or:
   ```html
   <div id="cg"></div>
   <script src="https://<host>/widget/embed.js"></script>
   <script>CapitalGooseWidget.mount(document.getElementById('cg'),
     {token: '<token>', onResult: function (r) { /* {referralId, status, matched} */ }});</script>
   ```
   `allowed_origin` is required to frame the widget (it sets `frame-ancestors` and the postMessage target);
   without it the page only works as a full-page link.
3. The applicant fills the form and agrees to **our** consent text (we record our wording version, the time and
   the IP — the browser can't supply them). The referral is created under your partner and the result page is shown.
   Check status with `GET /v1/referrals?external_ref=...` or webhooks, then continue with documents + submit.

Live partners can't mint sessions until the wording in use is approved (`CONSENT_APPROVED_VERSION`, see **Consent**).

## Documents and handoff
Once a referral is `prequalified`:

- `PUT /v1/referrals/{id}/documents/{doc_type}?filename=jan.pdf` — raw file bytes as the body
  (PDF, PNG or JPEG, max 15 MB, 20 files). `doc_type`: `bank_statement`, `tax_return`, `government_id`,
  `personal_financial_statement`, `other`. Files are checked by their real header bytes and stored encrypted.
- `GET /v1/referrals/{id}/documents` — what's uploaded, what's required, what's `missing`
  (the Personal Financial Statement is required only if the matched lender requires it).
- `POST /v1/referrals/{id}/submit` — says the file is complete. We email the matched lender a portal access
  code and a private status link (no applicant data in the email), and the referral becomes `submitted`.
  Safe to call twice. `422` lists missing documents.

**Sandbox keys never contact real lenders**: the handoff goes to `TEST_RECIPIENT_EMAIL`, or is suppressed if unset.

## Lender status links
The handoff email contains a private link. The page only *shows* status on GET (so email scanners can't change
anything); the lender presses a button — received / approved / closing / funded / declined — to record it.
Declines require a reason (credit, cash flow, collateral, time in business, documentation, policy, applicant
stopped responding, other). The link is retired after funded/declined. Reasons appear in
`GET /admin/referrals/metrics/lending-accuracy` under `decline_reasons` — the data for tuning lender rules.
`POST /admin/referrals/{id}/resend-handoff` issues a fresh code + link and revokes the old ones.

## Webhooks
If a webhook URL is configured (`PUT /admin/partners/{id}/webhook`, https only, public hosts only),
every status change posts `{"id","type":"referral.<status>","created_at","data":{referral_id,external_ref,status}}`.
Header `X-CapitalGoose-Signature: t=<unix>,v1=<hex>` where `v1 = HMAC_SHA256(secret, "<t>.<raw body>")`.
Reject if `t` is more than 5 minutes old. Any 2xx acknowledges; otherwise we retry
(1m, 5m, 30m, 2h, 12h). Payloads contain ids and status only.

## Internal (X-Admin-Key)
- `GET /admin/readiness` — configuration problems to fix before taking live customers (empty list = ready).
  The same list is logged as warnings at startup.
- `POST/GET /admin/partners`, `/{id}/rotate-key`, `/{id}/revoke`, `PUT /{id}/webhook`
- `GET /admin/referrals`, `POST /admin/referrals/{id}/status` (record lender milestones)
- `GET /admin/referrals/metrics/lending-accuracy` — funded ÷ fully submitted, with sample size
- `GET /admin/referrals/webhooks/deliveries`, `POST .../{event_id}/retry`

## Not built yet

- A real credit bureau provider (CRS, Array…). Launch uses self-reported ranges.
- Partner self-service portal (partners are set up through `/admin/partners`).
- Document data extraction.

Before any bureau pull, counsel must sign off on the bureau consent wording, FCRA permissible purpose and
Form 159 terms.

## Self-reported credit ranges (no bureau)

Set `CREDIT_PROVIDER=self_reported` on Railway. No credit report is pulled; the applicant picks a
range and we use its **lower bound** (so matching can only be more conservative). This unblocks
live partner keys while no bureau is contracted.

- API: add `applicant.credit_band` — one of `below_580`, `580_649`, `650_679`, `680_719`, `720_plus` (required in this mode).
- Hosted widget: a range selector appears automatically.
- Responses carry `prequalification.credit_basis` (`"self_reported"` vs a bureau name) so you can show the right caveat.
- This mode uses its own consent wording (`widget-2026-12-sr-v1`), which counsel must approve before you set `CONSENT_APPROVED_VERSION` to it.
- Switch to a bureau later by changing `CREDIT_PROVIDER`. The bureau consent wording then applies, and it needs its own approval.

## Capital Goose's own customers

`/apply` (public) runs the same hosted form for Capital Goose's direct customers, through the built-in partner
"Capital Goose Direct". See the README section "Direct customers". The form now asks for the business's
industry; partners can prefill it with `prefill.industry` (`construction`, `retail`, `restaurant`,
`professional_services`, `healthcare`, `transportation`, `manufacturing`, `real_estate`, `ecommerce`, `other`).

## Finishing inside the hosted widget

After a match, the widget shows the required documents and a **Send my file** button, so a partner with no UI of
its own can complete the whole flow. Under the hood (all keyed by the widget token, no API key in the browser):

- `PUT /widget/{token}/documents/{doc_type}?filename=...` (raw bytes: PDF/PNG/JPEG, 15 MB)
- `POST /widget/{token}/send`

The session stays valid for 24 hours after the check completes. API partners keep using
`PUT /v1/referrals/{id}/documents/{doc_type}` and `POST /v1/referrals/{id}/submit`.

## Follow-ups (automatic)

An hourly worker (disable with `DISABLE_FOLLOWUPS=1`) sends, for referrals that are submitted but not closed:

- **Lender:** a weekly status reminder for up to 8 weeks, with a fresh private status link.
- **Borrower:** a one-tap check-in at 30, 60 and 90 days (`/checkin/{token}`): funded / still waiting / went elsewhere / no longer needed.

Only the current window is sent (no bursts after downtime), each follow-up at most once. Sandbox referrals go to
`TEST_RECIPIENT_EMAIL` or are suppressed. All lender links are retired when a file is funded, declined or withdrawn.

Admin: `POST /admin/referrals/followups/run` (send due ones now), `GET /admin/referrals/checkins/list`.
Borrower answers are recorded for review; they do not change a referral's status (the lender remains the source of truth).

## Outcomes export and sandbox separation

- `GET /admin/referrals/metrics/lending-accuracy` now counts **live partners only** (sandbox test data never inflates the 50% goal). Add `?include_sandbox=true` to see everything.
- `GET /admin/referrals/outcomes/export` returns de-identified rows (lender, state, industry, credit score and its basis, financials, outcome, decline reason code, dates) for training the in-house decision model. No names, emails, addresses or free-text notes. Live partners only unless `?include_sandbox=true`. Rows with `credit_basis: self_reported` should be treated as lower quality than bureau data.

## Demo app (for showing partners)

Set `DEMO_ENABLED=true` on Railway, then open `/demo`: a pretend contractor app (BuildRight) that embeds the real
widget in sandbox mode, with a live API-call log, file-status timeline and "play the lender" buttons. Practice data only;
lender emails go to `TEST_RECIPIENT_EMAIL` or are suppressed. Remove `DEMO_ENABLED` when you are done showing it.

## Loan-type coaching and cash-flow tips (hosted widget)

- **Loan types:** the form explains each type in plain English (what it is, what it is often a fit for, one caution)
  and has a "What is the money for?" picker that selects a sensible type. Text lives in `app/engine/loan_types.py`.
  It is general guidance, not a promise of approval, rate or terms.
- **Cash-flow tips:** after a match, the applicant can upload a bank or accounting **CSV** export
  (`PUT /widget/{token}/accounting`, max 2 MB, at least two months). We read monthly totals and keep only a short
  summary (`referral_cashflow`); the file, descriptions and individual transactions are discarded. Transfers
  between the owner's own accounts are ignored. Logic is in `app/engine/cashflow.py`; a sample file is
  `docs/sample_bank_statement.csv`.
- The summary is **not** sent to lenders yet. That needs a decision on consent wording first.

## Bank dashboard (lender relationship)

`GET /bank` is a dashboard for a bank's staff. They sign in with the existing bank login (password plus authenticator
code; invite them with `POST /admin/bank-users`). Each user sees only their own bank's files: counts (open, funded,
declined, needs a response, average days to fund), a file list, and per file the status history, one-tap status
updates (same rules as the lender status link), and a short message thread with Capital Goose. Only business-level
facts are shown (business name, state, amount, loan type). Applicant personal details and documents stay in the
existing secure channel.

- **Relationship manager:** set `rm_name`, `rm_email`, `rm_phone` on a lender (`PATCH /admin/lenders/{id}`); they show
  at the top of that bank's dashboard.
- **Message a bank on a file:** `POST /admin/referrals/{public_id}/bank-note` with `{"body": "...", "author_label": "Karon"}`.
- A file counts as "needs a response" when it is open with the bank and has had no update for 7 days.
