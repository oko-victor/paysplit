# PaySplit API

Backend foundation for the PaySplit assessment, following the supplied Project Scope and PRD.

## Implemented in this branch

- FastAPI application with generated OpenAPI documentation at `/docs`.
- Liveness endpoint at `/health` and database-backed readiness endpoint at `/ready`.
- Integer-kobo money conversion and percentage helpers.
- Deterministic split calculation: ascending priority, earlier-created rule wins ties, percentages use the original confirmed salary amount, insufficient-funds rules are skipped in full, and remainder stays in the salary account.
- Supabase Auth adapter for registration, email verification, password login/reset/update and current-user lookup (requires a configured Supabase project).
- SQLAlchemy persistence foundation and relational models for profiles, wallets, beneficiaries, split rules, salary accounts, split runs and ledger records.
- User-owned profile, wallet, beneficiary and split-rule APIs with ownership checks and validation.
- Expected salary day profile setting (display-only; it does not trigger processing).
- Masked salary-account status plus consent-gated Paystack test-account provisioning; account details are exposed only after the signed assignment event activates the account.
- Financial eligibility endpoint that reports email-verification, KYC-approval and active salary-account blockers.
- Paystack test-mode dedicated-account provisioning with explicit user consent, email/KYC gates, and assignment-webhook activation.
- Sandbox customer records use synthetic Paystack contact details; the API does not send the user's name, email or phone number to Paystack test mode.
- Paystack test-mode webhook verification using timestamped signing secrets (with legacy test-key signature support), minimized event storage, and idempotent transaction reconciliation.
- Server-side Paystack transaction verification matched to the assigned customer and account before posting salary credits to the balanced ledger.
- Balanced, idempotent double-entry ledger posting service.
- Wallet ledger-account provisioning and ledger-derived wallet balances.
- Internal wallet split execution with per-rule idempotency and test-mode Paystack beneficiary payouts with stable references, ledger reservation, and verified settlement or reversal.
- Ledger-backed transaction history endpoint with pagination.
- Downloadable ledger-backed CSV and PDF statements with bounded pagination.
- Per-wallet activity endpoint backed by wallet ledger entries, with ownership checks and pagination.
- Polling worker that reconciles Paystack events, verifies salary payments, creates and executes split runs, and retries planned runs idempotently.
- User audit events for registration, successful login, email verification, password reset requests, password updates, profile, wallet, beneficiary, split-rule and split-run changes, with an authenticated audit-history endpoint.
- Beneficiary bank account numbers are masked in API responses.
- Beneficiary and salary-account numbers and account names are encrypted in the database with AES-GCM, including normalized assignment events waiting for reconciliation; production API and worker processes require the same 32-byte `FIELD_ENCRYPTION_KEY`.
- Automated tests for money conversion, split calculations, available-funds handling, internal wallet allocation idempotency, ledger posting, resource APIs, ownership isolation, profile validation, salary-account masking, eligibility and webhook signature/idempotency.
- Separate admin login using environment-managed credentials and short-lived, role-scoped admin JWTs.
- Read-only admin dashboard and paginated views for users, salary accounts, transactions, wallets, beneficiaries, split rules and split-run outcomes.
- Admin access audit events; sensitive bank account numbers remain masked in admin list responses.
- GitHub Actions workflow for running the test suite.

## Run locally

1. Use Python 3.11 or newer.
2. Create and activate a virtual environment: `python -m venv .venv && source .venv/bin/activate`
3. Install dependencies: `pip install -e ".[dev]"`
4. Copy `.env.example` to `.env` and set a long random `JWT_SECRET`. Generate `FIELD_ENCRYPTION_KEY` with `python -c 'import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())'`; store it safely because encrypted bank details cannot be read without the same key. Configure `SUPABASE_URL` and `SUPABASE_ANON_KEY` from your own Supabase project for customer authentication endpoints. Configure `ADMIN_EMAIL` and a strong `ADMIN_PASSWORD` in the hosting secret manager for the separate admin login; do not commit either value. Set `CORS_ALLOWED_ORIGINS` to a comma-separated list of exact web app origins; wildcard origins are rejected.
5. Apply the database schema: `alembic upgrade head`.
6. Start the API: `uvicorn app.main:app --reload`.
7. In a separate process, start the salary split worker: `python -m app.jobs.process_salary_splits`.
8. Open `http://127.0.0.1:8000/docs`.

The worker polls every 60 seconds by default. Transient provider and database failures receive a persisted retry time with jittered exponential backoff capped at one hour; unresolved account mappings are retried every minute. It reconciles signed Paystack events, verifies inbound transactions before ledger credit, executes eligible split runs, and processes or verifies queued beneficiary transfers. It processes salary transactions only for verified users with approved KYC and an active salary account. Use `python -m app.jobs.process_salary_splits --once` for a single batch from an external scheduler.

### Container image

Build with `docker build -t paysplit-api .`, provide `DATABASE_URL` and a strong `JWT_SECRET`, and run `alembic upgrade head` as a release step before starting the API container. Run a second container from the same image with command `python -m app.jobs.process_salary_splits` for the worker. Keep provider and auth secrets in the hosting platform's secret manager. The API and worker need the same database and Paystack test key; the API also needs its own JWT, webhook-signing and auth-provider settings.

### Render deployment

`render.yaml` defines a web service, worker, and PostgreSQL database. It runs Alembic migrations before API deploys and checks `/ready`. The worker waits for the database to reach the current Alembic head before polling, so it cannot query newly deployed tables while the API migration is still running. Provisioning those resources requires a connected Render account and creates paid services; add Paystack test keys, the same field-encryption key for API and worker, and Supabase settings through Render's secret prompts. Live Paystack keys are rejected by this build.

Database schema changes are managed with Alembic. After changing SQLAlchemy models, create a new revision with `alembic revision --autogenerate -m "describe schema change"`, review the generated migration, and apply it with `alembic upgrade head`. Do not edit an already-applied revision.

Migrations `0006_encrypt_bank_details`, `0007_bigint_money_amounts` and `0008_worker_retry_schedule` are forward-only: rolling them back requires restoring a database backup and the matching field-encryption key. Migration `0006` stops if existing encrypted values cannot be authenticated with the configured key; restore the original key before retrying.

Run tests with `pytest`. GitHub Actions runs the same test suite on pushes and pull requests.

## Tool choices

- Python and FastAPI for typed API development and generated OpenAPI.
- SQLAlchemy and PostgreSQL for relational persistence and transaction boundaries.
- Paystack test mode for dedicated salary accounts, inbound payment verification, webhook reconciliation, and outbound beneficiary transfers.
- A provider-backed KYC adapter is still pending sandbox qualification; Dojah is not enabled.
- Pytest for automated tests.

Paystack test-mode capabilities were confirmed by the project account owner. Live credentials remain rejected. Dojah KYC sandbox access and synthetic identity fixtures are still unconfirmed. Credentials must be set only in the hosting provider's secret environment, never committed to Git.

## Safety and test-data rules

- Keep all payment activity in provider test/sandbox mode. No real money is to move.
- Use only provider-issued synthetic test identities and fixtures for KYC/liveness testing. Do not submit real NIN, BVN, selfie or other personal identity data to this assessment implementation.
- Do not share provider secrets, passwords or identity data in chat, issues or source control.
- Back up `FIELD_ENCRYPTION_KEY` separately from the database. Replacing it without re-encrypting the stored values will make bank details unreadable.

## Current status

This repository contains a locally runnable backend foundation, not a fully deployed product. Wallet balances and transaction history are ledger-derived. Split previews, internal wallet allocations, CSV/PDF statements, receipts, user notifications and audit history are implemented. Paystack sandbox salary-account provisioning and inbound salary reconciliation are implemented; the API verifies each transaction with Paystack, matches the test domain, reference, amount, currency, customer and dedicated account, then posts an idempotent ledger credit. The polling worker automatically executes wallet rules and sends beneficiary rules through Paystack test transfers. It reserves source funds in the ledger and settles or returns them only after transfer verification. The admin API provides audited, read-only operations using one environment-managed credential.

The following product workflows are still incomplete: provider-backed KYC; production scheduling configuration and monitoring; admin write and review workflows; production admin account lifecycle; and deployment. There is currently no API workflow that can verify or approve KYC. A trusted, qualified KYC integration must set the profile status after verification; account provisioning and split execution stay blocked until then. Do not manually approve profiles for user testing. Inbound and outbound reconciliation only accept Paystack test transactions; live mode is disabled. The webhook queues signed events; the worker verifies and reconciles them, posts salary credits, triggers splits, and checks transfer outcomes. Supabase Auth routes require a configured project and have not been verified against one.

Paystack sandbox capability was confirmed for this project. Live mode remains disabled. Do not treat webhook payloads as proof of funds; only the server-side transaction verification path may post a salary credit. No real-money or production salary-to-split flow is claimed as complete. Provider and KYC constraints are documented in [the provider qualification checklist](docs/provider-qualification.md).

### Salary account and payment endpoints

- `GET /eligibility` reports email, KYC and active-account gates.
- `POST /salary-account/provision` requires verified email, approved KYC and explicit consent. The JSON body is `{"consent_to_salary_account": true}`. It creates a Paystack test customer using synthetic contact details and waits for the signed assignment event before exposing the account.
- `GET /salary-account` returns an account number masked to its last four digits, or a status with no account details while assignment is pending.
- `POST /webhooks/paystack` verifies the raw-body signature, stores only normalized event fields and returns `200`. The worker verifies the payment or transfer against Paystack before changing the ledger.
- `GET /admin/provider-work` reports queued webhook and payout retries to an authenticated admin without returning normalized payloads or bank details. The admin dashboard includes queue and retry counts.

### Split runs and internal wallet allocations

- `POST /split-runs/preview` accepts a previously reconciled `salary_transaction_id` and persists its plan. The worker automatically executes eligible planned runs, so this response is not a dry-run guarantee.
- The service requires a successful salary pay-in ledger transaction, an active salary account, and a matching NGN salary-collection ledger account.
- Active rules are evaluated in priority and creation order. Percentages use the original salary credit; fixed and percentage rules are checked against currently available funds.
- Each rule outcome is persisted in `split_run_items`, including requested and available amounts and insufficient-funds skips.
- Repeating the same preview for the same salary transaction returns the existing plan (idempotent).
- `GET /split-runs/{run_id}` returns the saved preview.
- `POST /split-runs/{run_id}/execute` posts internal wallet allocations and reserves beneficiary allocations as balanced ledger entries. Each rule has an idempotency key.
- The worker creates Paystack transfer recipients from resolved beneficiary account details and sends test-mode payouts using a stable reference.
- Pending payouts stay reserved. For an ambiguous result, the worker verifies first and retries only with the same stored recipient and reference. Verified success settles the reserve; verified failure or reversal returns the amount to the salary account.
- Paystack webhook events are signature-checked, queued, then reconciled by the worker. No webhook payload alone can credit or debit the ledger.
- Internal wallet credits are ledger bookkeeping. Only a successful Paystack transfer verification is reported as an external bank payout.
