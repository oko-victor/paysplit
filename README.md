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
- Read-only salary-account status endpoint with masked account number; it never fabricates or provisions account details.
- Financial eligibility endpoint that reports email-verification, KYC-approval and active salary-account blockers.
- Paystack test-mode webhook signature verification and normalized, idempotent event intake. Events are stored for reconciliation and never move money or post ledger entries by themselves.
- Balanced, idempotent double-entry ledger posting service.
- Wallet ledger-account provisioning and ledger-derived wallet balances.
- Internal wallet split execution with per-rule idempotency; beneficiary rules are recorded as pending external payout and are not sent to a bank.
- Ledger-backed transaction history endpoint with pagination.
- Downloadable ledger-backed CSV and PDF statements with bounded pagination.
- Per-wallet activity endpoint backed by wallet ledger entries, with ownership checks and pagination.
- User audit events for registration, successful login, email verification, password reset requests, password updates, profile, wallet, beneficiary, split-rule and split-run changes, with an authenticated audit-history endpoint.
- Beneficiary bank account numbers are masked in API responses.
- Automated tests for money conversion, split calculations, available-funds handling, internal wallet allocation idempotency, ledger posting, resource APIs, ownership isolation, profile validation, salary-account masking, eligibility and webhook signature/idempotency.
- Separate admin login using environment-managed credentials and short-lived, role-scoped admin JWTs.
- Read-only admin dashboard and paginated views for users, salary accounts, transactions, wallets, beneficiaries, split rules and split-run outcomes.
- Admin access audit events; sensitive bank account numbers remain masked in admin list responses.
- GitHub Actions workflow for running the test suite.

## Run locally

1. Use Python 3.11 or newer.
2. Create and activate a virtual environment: `python -m venv .venv && source .venv/bin/activate`
3. Install dependencies: `pip install -e ".[dev]"`
4. Copy `.env.example` to `.env` and set a long random `JWT_SECRET`. Configure `SUPABASE_URL` and `SUPABASE_ANON_KEY` from your own Supabase project for customer authentication endpoints. Configure `ADMIN_EMAIL` and a strong `ADMIN_PASSWORD` in the hosting secret manager for the separate admin login; do not commit either value.
5. Apply the database schema: `alembic upgrade head`.
6. Start the API: `uvicorn app.main:app --reload`.
7. Open `http://127.0.0.1:8000/docs`.

Database schema changes are managed with Alembic. After changing SQLAlchemy models, create a new revision with `alembic revision --autogenerate -m "describe schema change"`, review the generated migration, and apply it with `alembic upgrade head`. Do not edit an already-applied revision.

Run tests with `pytest`. GitHub Actions runs the same test suite on pushes and pull requests.

## Tool choices

- Python and FastAPI for typed API development and generated OpenAPI.
- SQLAlchemy and PostgreSQL for relational persistence and transaction boundaries.
- A Nigerian payment-provider sandbox for test pay-ins and webhooks. Paystack test-mode webhook intake is currently a narrow, verified event-recording layer; it is not a full payment adapter.
- A Nigerian KYC provider sandbox for identity and liveness test flows.
- Pytest for automated tests.

Provider choice and capability must be verified against the candidate's own sandbox account. Credentials must be set only in the hosting provider's secret environment, never committed to Git.

## Safety and test-data rules

- Keep all payment activity in provider test/sandbox mode. No real money is to move.
- Use only provider-issued synthetic test identities and fixtures for KYC/liveness testing. Do not submit real NIN, BVN, selfie or other personal identity data to this assessment implementation.
- Do not share provider secrets, passwords or identity data in chat, issues or source control.

## Current status

This is a backend foundation, not a complete or deployed product. Wallet balances and transaction history are derived from the ledger. Split previews and internal wallet allocation ledger postings are implemented with per-rule idempotency. Beneficiary allocations remain pending external payout; no bank transfer is initiated. Provider-backed salary-account provisioning, verified provider-backed KYC, a complete payment adapter, webhook-to-payment reconciliation, automated scheduling, admin write/workflow actions and deployment remain outstanding. In-app notification storage and user read/list endpoints are implemented; automated event-to-notification delivery is not yet wired to confirmed provider events. Receipts and CSV statements are ledger-backed; PDF statements are not implemented. The admin API is currently read-only and uses one environment-managed admin credential; production multi-admin account lifecycle, role management and password-reset delivery are not yet implemented. Admin login and admin read actions are audited. The webhook endpoint only verifies a Paystack test-mode signature and records an idempotent event; it does not credit a salary balance or trigger a split. Supabase Auth routes are present but have not been tested against a configured Supabase project. No provider integration or end-to-end salary-to-split flow is claimed as complete. The payment provider must be confirmed to support dedicated virtual salary accounts and the required sandbox pay-in/payout lifecycle before it is selected.

### Split runs and internal wallet allocations

- `POST /split-runs/preview` accepts a previously reconciled `salary_transaction_id`.
- The service requires a successful salary pay-in ledger transaction, an active salary account, and a matching NGN salary-collection ledger account.
- Active rules are evaluated in priority and creation order. Percentages use the original salary credit; fixed and percentage rules are checked against currently available funds.
- Each rule outcome is persisted in `split_run_items`, including requested and available amounts and insufficient-funds skips.
- Repeating the same preview for the same salary transaction returns the existing plan (idempotent).
- `GET /split-runs/{run_id}` returns the saved preview.
- `POST /split-runs/{run_id}/execute` posts internal wallet allocations as balanced ledger entries. Each rule has an idempotency key so a retry cannot credit a wallet twice.
- Beneficiary allocations are marked `pending_external_transfer`; they are not sent to a bank until a verified provider payout adapter is configured.
- Internal wallet allocations are ledger bookkeeping, not a claim that an external bank transfer occurred. The Paystack webhook intake still only records events pending reconciliation.
