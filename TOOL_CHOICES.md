# Tool-choice writeup

What I used, and why.

## Language and framework

**Python 3.12 + FastAPI.** The deliverable is a typed JSON API that separate
web and mobile clients consume; FastAPI gives me request/response validation
via Pydantic, generated OpenAPI for free (a listed deliverable), and async
handlers for the webhook path. Python's `Decimal` support matters for the
percentage maths in the split engine — float-only money arithmetic is how
fintech bugs happen.

## Data layer

**PostgreSQL + SQLAlchemy 2.0 (ORM) + Alembic.** A salary-splitting product is
fundamentally relational: users, wallets, beneficiaries, rules, runs and ledger
entries all reference each other, and the ledger needs transactional
boundaries. Alembic manages schema changes as reviewed migrations instead of
hand-edited SQL. For local development and CI the same models run on SQLite,
which keeps the test suite fast and dependency-free.

## The money record

I implemented a small **double-entry ledger** rather than mutating balances:
every movement (salary pay-in, wallet allocation) is a balanced set of entries
against immutable accounts, posted through one function that enforces
balancing, single currency, ownership and an idempotency key. Balances and
history are derived from entries. This is the pattern real payment systems use
because it makes every kobo auditable and retries safe.

## Auth

**Supabase Auth** for customer identity (email verification, password flows),
verified server-side by forwarding the bearer token; the local profile row is
provisioned on first authenticated request. A separate **environment-managed
admin credential** with its own short-lived JWT keeps admin access out of the
customer identity store. Chosen because it is free, removes password storage
from the assessment build, and the API stays provider-agnostic behind one
adapter (`app/providers/supabase_auth.py`).

## Payments

**Paystack (test mode only)** for the pay-in webhook. The webhook path verifies
the HMAC-SHA512 signature with the test secret, normalises the event, stores it
idempotently, and reconciliation matches it to a payment intent by reference
before any ledger posting. No real money can move. A full payout adapter
(bank transfers to beneficiaries) is deliberately out of scope in this build:
allocations for beneficiaries stop at `pending_external_transfer` and are
recorded, not sent.

## Scheduling

A **asyncio background task inside the FastAPI lifespan** retries webhook
reconciliation every 60 seconds (configurable). Chosen over Celery/Redis: the
reconciliation work is a single idempotent pass over a small table, and adding
a broker would double the deployment surface on a free host for no benefit at
this scale. The task starts and stops cleanly with the app.

## Testing and CI

**Pytest** with in-memory SQLite fixtures — 75 tests covering the split engine
edge cases, ledger invariants, webhook signature and idempotency, reconciliation
and auto-split, ownership isolation, masking and the admin API. The same suite
runs on **GitHub Actions** for every push and pull request.

## Sandbox and hosting

- Local sandbox: Python virtual environment on Windows (Git Bash).
- Deployment target: **Render** free web service, configured by the committed
  `render.yaml` blueprint; the database is a free-tier managed Postgres
  (Neon/Supabase) supplied as `DATABASE_URL`. Render runs `alembic upgrade head`
  on build, so schema and code ship together.
- Secrets live only in the hosting platform's environment settings — nothing
  sensitive is committed.

## Tooling for the deliverables

- **OpenAPI spec**: exported from the running app (`scripts/export_openapi.py`)
  to `docs/openapi.json`, so the committed spec always matches the code.
- **Postman collection**: generated from that spec into
  `docs/postman_collection.json`; plus a hand-written worked walkthrough in
  `docs/curl-examples.md`.
- **Demo**: scripted in `docs/demo-script.md` so the recording follows the real
  end-to-end flow (rules → webhook → automatic split → ledger → idempotency
  proof → admin).

## What I would do next with more time

1. A provider payout adapter so beneficiary allocations move past
   `pending_external_transfer` (Paystack Transfer API, still test mode).
2. A queue-backed worker for reconciliation/payouts instead of the in-process
   loop, once volume justifies it.
3. Provider-backed KYC and virtual salary-account provisioning behind the same
   adapter seam the Supabase and Paystack integrations already use.
