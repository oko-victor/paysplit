# PaySplit API

The backend for **PaySplit**, a fintech service that routes a user's incoming
salary into multiple destinations — savings wallets and transfers to other
people — based on rules the user defines, executed automatically every pay
cycle. This repository delivers the API and the engine behind it: verification,
the split engine, the money record, scheduling and payments. It is consumed by
separate web and mobile clients; there is no UI here.

## How a pay cycle works

1. The user defines wallets, beneficiaries and split rules (percentage or fixed
   kobo amounts, priority 1–10).
2. The user registers an expected deposit with `POST /payment-intents` and
   receives a unique reference.
3. The payment provider delivers a verified `charge.success` webhook carrying
   that reference.
4. PaySplit reconciles the event: it credits the user's salary collection
   account in the double-entry ledger (exactly once, idempotently).
5. If auto-split is enabled, the split runs immediately: rules are evaluated in
   priority order against the original salary amount, internal wallet
   allocations are posted as balanced ledger entries, and beneficiary
   allocations are recorded as `pending_external_transfer`.
6. The user receives a `split.completed` notification; every movement is
   queryable from the ledger via `/transactions`, wallet balances, activity,
   receipts and CSV/PDF statements.
7. A background scheduler retries any provider event that could not be
   reconciled when it arrived.

Split-engine guarantees: percentages always use the original confirmed salary
amount, rules are evaluated in priority then creation order, a rule is either
funded in full or skipped (`skipped_insufficient_funds`), and the remainder
stays in the salary account.

## Deployment

A live deployment runs on Render (free web-service plan) with a free-tier
managed Postgres. The committed `render.yaml` blueprint describes the service;
Render applies `alembic upgrade head` during build.

Deploying your own instance:

1. Push this repository to GitHub.
2. In Render, choose **New + → Blueprint** and select the repository.
3. Set the secret environment variables listed in `render.yaml`:
   `DATABASE_URL` (free Neon/Supabase Postgres), `JWT_SECRET`, `ADMIN_EMAIL`,
   `ADMIN_PASSWORD`, `SUPABASE_URL`, `SUPABASE_ANON_KEY`, and optionally
   `PAYSTACK_SECRET_KEY` (test mode).
4. Point the Paystack dashboard's webhook URL for your test business at
   `https://<your-service>/webhooks/paystack`.

`/health` reports liveness; `/ready` reports database readiness.

## API documentation

- **OpenAPI specification**: [`docs/openapi.json`](docs/openapi.json), exported
  from the running app by `scripts/export_openapi.py`. Also served live at
  `/openapi.json` with interactive docs at `/docs`.
- **Postman collection**: [`docs/postman_collection.json`](docs/postman_collection.json)
  — import it, set the `baseUrl` variable, and add a Bearer token where needed.
- **curl walkthrough**: [`docs/curl-examples.md`](docs/curl-examples.md) — a
  complete end-to-end worked example, including how to sign a test webhook.

## Run locally

1. Python 3.11+.
2. `python -m venv .venv && source .venv/bin/activate` (Windows Git Bash:
   `source .venv/Scripts/activate`).
3. `pip install -e ".[dev]"`
4. `cp .env.example .env` and set:
   - a long random `JWT_SECRET`,
   - `SUPABASE_URL` / `SUPABASE_ANON_KEY` from your Supabase project (customer
     authentication),
   - `ADMIN_EMAIL` and a strong `ADMIN_PASSWORD` (separate admin login),
   - optionally `PAYSTACK_SECRET_KEY` starting `sk_test_` to exercise webhooks,
   - `DATABASE_URL` (defaults to a local SQLite file).
5. Apply the schema: `alembic upgrade head`.
6. Start the API: `uvicorn app.main:app --reload`.
7. Open `http://127.0.0.1:8000/docs`.

Run the test suite with `pytest` (75 tests). GitHub Actions runs the same suite
on every push and pull request (`.github/workflows/tests.yml`).

## Architecture overview

```
app/
  main.py                  FastAPI app, health/ready, lifespan scheduler
  models.py                SQLAlchemy models (profiles, wallets, beneficiaries,
                           split rules, salary accounts, ledger, split runs,
                           payment intents, webhook events, notifications, audit)
  core/                    Settings, kobo/percentage money helpers
  providers/supabase_auth.py  Customer identity adapter
  api/                     auth, resources, payments, split_runs, receipts,
                           notifications, admin
  services/
    split_engine.py        Pure, deterministic rule evaluation
    split_runs.py          Idempotent preview persisted to split_run_items
    split_execution.py     Internal wallet allocation postings, per-rule keys
    ledger.py              Balanced, idempotent double-entry posting
    reconciliation.py      Webhook event -> salary credit -> auto-split
    provider_webhooks.py   Paystack signature verification + normalisation
    scheduler.py           Background reconciliation retry loop
    audit.py               Audit event recording
migrations/versions/       Alembic revisions (0001-0003)
docs/                      OpenAPI spec, Postman collection, curl examples,
                           demo script, provider qualification notes
```

Design decisions worth knowing:

- **Ledger, not balances.** Every movement is a balanced, immutable set of
  double-entry rows posted through one function that enforces balancing,
  single-currency, ownership and an idempotency key. Balances and history are
  derived from entries, so retries and re-delivered webhooks can never credit
  an account twice.
- **Webhooks never move money on their own.** A webhook is verified, stored and
  only reconciled against a matching payment intent by reference; the credit
  and the auto-split then flow through the same audited services the manual
  endpoints use.
- **Ownership is enforced server-side** on every resource and split run;
  beneficiary and salary account numbers are masked in all API responses.
- **Eligibility is server-side.** Split runs require a verified email, approved
  KYC status and an active salary account.

## Safety and test-data rules

- All payment activity stays in provider **test/sandbox** mode; no real money
  moves and no real identity data belongs in this build.
- Provider secrets, admin credentials and identity data live only in hosting
  environment settings, never in Git.

## Current status

Working end to end: registration/login via Supabase Auth, profile with
auto-split preference, wallets, beneficiaries, split rules, payment intents,
verified webhook intake, reconciliation to salary credit, automatic split
execution on every confirmed pay cycle, manual preview/execute endpoints,
ledger-derived balances/history/statements/receipts, in-app notifications,
audit logging, admin dashboard (read-only, separate credential), background
reconciliation scheduler, 75 automated tests and CI.

Deliberately out of scope in this build: actual bank transfers to
beneficiaries (allocations stop at `pending_external_transfer` until a payout
adapter is configured), provider-side virtual account provisioning and KYC
submission flows. `docs/provider-qualification.md` records the provider
capability questions that gate those integrations.
