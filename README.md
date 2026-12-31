# Capital Goose — headless funding engine

Capital Goose sits inside other companies' apps (contractor software, CPAs, chambers).
When a customer taps "see what you qualify for," the engine:

1. collects consent,
2. runs a credit step (self-reported credit ranges at launch; a credit bureau later),
3. matches ONE best-fit lender,
4. collects documents,
5. hands the file to the lender and tracks it to **funded**,
6. follows up automatically and reports a lending-accuracy metric (goal: 50%).

Partners reach it through a REST API (`/v1`) or an embeddable hosted widget.

## Start here

Read **[docs/HEADLESS_API.md](docs/HEADLESS_API.md)** — it covers auth, referrals, the widget,
documents, webhooks, follow-ups, outcomes and the demo.

## Run it locally

Use Python 3.12 or 3.13 (not an alpha build).

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m uvicorn app.main:app --reload
```

It uses a local SQLite file (`lsp.db`) by default, and no other settings are needed to start it. Production uses
Postgres via `DATABASE_URL`.

## Database migrations

Schema changes are Alembic migrations in `migrations/versions/`, and they run automatically at startup:

- a brand-new database is built from the models and marked up to date;
- an existing one runs each migration it hasn't had yet, exactly once (Alembic records them in `alembic_version`).

To change the schema, edit the model, then run `alembic revision -m "what changed"` and write the upgrade by hand.
Production's first deploy with Alembic runs `0001_baseline` (the statements `main.py` used to run on every start,
all safe to repeat) and `0002_enable_all_lenders`.

## Tests

```bash
pytest tests/test_engine_pure.py        # fast, no server needed
pytest tests/test_headless_api.py       # integration tests (SQLite by default; set DATABASE_URL for Postgres)
```

CI runs everything on both SQLite and Postgres.

`scripts/smoke_test.py` runs an end-to-end check against a deployment using a sandbox partner.
It needs `ADMIN_API_KEY` in your environment. Never paste keys into chat or commit them.

## Demo app

Set `DEMO_ENABLED=true` and open `/demo` for a fake partner app that calls the real API.
Keep it off in production unless you are showing it.

## Layout

| Path | What it holds |
| --- | --- |
| `app/api/` | HTTP routes: partner API, widget, check-in, admin, demo |
| `app/engine/` | Business logic: referrals, consent, credit, documents, handoff, follow-ups |
| `app/models/`, `app/schemas/` | Database tables and request/response shapes |
| `app/services/` | Email, eligibility, encryption, documents |
| `app/db/`, `migrations/` | Database connection and Alembic migrations |
| `docs/` | API documentation |
| `scripts/` | Smoke test and webhook test helpers |
| `tests/` | Pure and integration tests |

## Direct customers (capitalgoose.io)

Capital Goose's own website sends visitors to `/apply`. There is no Cognito form, no Zapier and no second form:

1. `/apply` starts a session for the built-in partner **Capital Goose Direct** (created automatically, `live`)
   and opens the hosted form, branded Capital Goose. Anything the visitor already typed on the website can be
   passed along: `/apply?name=Jane%20Doe&email=jane@example.com&business_type=Restaurant&amount=150000`.
2. The answer appears on screen right away (matched lender and why, or the reasons we couldn't match).
3. On the same page they upload documents and press **Send my file**, which hands the file to the lender.
4. They also get one email with the result and a private link back to the page, valid for 7 days, so they can
   gather documents and finish later.

Direct customers appear in every report and export as partner "Capital Goose Direct". `/apply` is paused
(503) until the consent wording is approved.

### After the file is sent (direct customers)

- **Live status.** The applicant's private link is their status page for as long as the file is open
  (renewed each time we email them). Every lender update (received, approved, closing, funded, declined) emails
  them right away and shows on the page with a history.
- **Requests and messages stay on Capital Goose.** On the lender's status page (no login) and the bank
  dashboard, the lender can message the applicant or request a specific document. The applicant is emailed,
  answers or uploads on their status page, and the lender is emailed back. Uploads land in the same file, so the
  lender sees them in the secure portal with the access code they already have. Lenders' emails never contain
  applicant details.
- **Next lender after a decline.** If the lender declines and another lender fit the applicant's original check,
  the status page offers to send the same file there. That takes one click plus a new consent that names that lender
  (consent version `<original>+next-lender-v1`). It creates a new referral linked to the first (`parent_referral_id`),
  so each lender's outcome stays separate in reports. Documents are carried over, and the file goes out at once if
  that lender's document list is already complete. Up to 3 lenders per applicant.
- **Per-lender document lists.** `PATCH /admin/lenders/{id}` with
  `{"required_doc_types": ["bank_statement", "business_tax_return", "debt_schedule", ...]}` sets what that lender
  needs before a file is sent. `[]` goes back to the standard list (bank statement, tax return, government ID,
  plus a Personal Financial Statement where required). Allowed types: see `DOC_TYPES` in `app/engine/documents.py`.

The old intake (Cognito form -> Zapier -> "pre-qualified" email -> second Cognito form) is still reachable at
`/webhooks/*`. Once the website links to `/apply` and the Zap is off, set `LEGACY_INTAKE_DISABLED=true` to
retire it (those endpoints then answer 410).

## Before taking live customers

Call `GET /admin/readiness` (with `X-Admin-Key`) on production. It lists every setting that still needs fixing;
the same list is logged at startup. An empty list means ready.

## Key settings (environment variables)

`DATABASE_URL`, `ADMIN_API_KEY` (32+ characters), `CREDIT_PROVIDER` (`self_reported` for launch; `simulated` is
sandbox-only), `CONSENT_APPROVED_VERSION` (the consent version counsel approved, e.g. `widget-2026-12-sr-v1`),
`DEMO_ENABLED`, `SENDER_EMAIL`, `REPLY_TO_EMAIL`, `TEST_MODE`, `TEST_RECIPIENT_EMAIL`,
`DOCUMENT_ENCRYPTION_KEY` (keep a backup: lose it and stored documents can't be read), `DISABLE_FOLLOWUPS`,
`CAPITAL_GOOSE_WEBHOOK_KEY` (Zapier webhooks are refused until it's set), `REDIS_URL` (needed before running more
than one replica, so rate limits are shared).

Switches for the "why us instead of my bank" features (all off by default):

- `AUTO_NEXT_LENDER=true`: matched applicants can agree up front that, if their lender says no, we send the file
  to the next named backup lender automatically. Leave off until the attorney approves the wording in
  `applicant_service.auto_next_consent_text` (version `auto-next-v1`). Without it, the one-click next-lender
  button still works.
- `PLAID_CLIENT_ID`, `PLAID_SECRET`, `PLAID_ENV` (`sandbox` or `production`): shows "Connect your bank instead"
  on the bank statement row. Needs Plaid's Statements product enabled on the account. Statements are downloaded
  once and the bank connection is removed right away; no Plaid tokens are stored.
- Lender terms: set `typical_rate`, `typical_term` and `typical_days_to_decision` on lenders
  (`PATCH /admin/lenders/{id}`). The side-by-side comparison appears once two lenders that fit an applicant have
  terms. Only enter what the lender has actually told us.
- Numbers: `GET /admin/referrals/metrics/outcomes` (match rate, approval rate, days to decision, funded after an
  earlier no). Wait for `ready_to_publish` before quoting them.

## Working rules

- Work in a branch and open a pull request; do not push to `main`.
- Do not change anything in Railway (production) without asking.
- Never use real customer data in development or tests.
- Never commit secrets. Keys live in Railway variables.
