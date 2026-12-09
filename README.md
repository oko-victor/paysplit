# PaySplit API

Backend foundation for the PaySplit assessment, following the supplied Project Scope and PRD.

## Implemented in this branch

- FastAPI application with generated OpenAPI documentation at `/docs`.
- Health endpoint at `/health`.
- Integer-kobo money conversion and percentage helpers.
- Deterministic split calculation: ascending priority, earlier-created rule wins ties, percentages use the original confirmed salary amount, insufficient-funds rules are skipped in full, and remainder stays in the salary account.
- Supabase Auth adapter for registration, email verification, password login/reset/update and current-user lookup (requires a configured Supabase project).
- SQLAlchemy persistence foundation and relational models for profiles, wallets, beneficiaries, split rules, salary accounts, split runs and ledger records.
- User-owned profile, wallet, beneficiary and split-rule APIs with ownership checks and validation.
- Expected salary day profile setting (display-only; it does not trigger processing).
- Balanced, idempotent double-entry ledger posting service.
- Automated tests for money conversion, split calculations, ledger posting, resource APIs, ownership isolation and profile validation.
- GitHub Actions workflow for running the test suite.

## Run locally

1. Use Python 3.11 or newer.
2. Create and activate a virtual environment: `python -m venv .venv && source .venv/bin/activate`
3. Install dependencies: `pip install -e ".[dev]"`
4. Copy `.env.example` to `.env` and set a long random `JWT_SECRET`. Configure `SUPABASE_URL` and `SUPABASE_ANON_KEY` from your own Supabase project for authentication endpoints.
5. Start the API: `uvicorn app.main:app --reload`
6. Open `http://127.0.0.1:8000/docs`.

Run tests with `pytest`. GitHub Actions runs the same test suite on pushes and pull requests.

## Tool choices

- Python and FastAPI for typed API development and generated OpenAPI.
- SQLAlchemy and PostgreSQL for relational persistence and transaction boundaries.
- A Nigerian payment-provider sandbox for test pay-ins, transfers and webhooks.
- A Nigerian KYC provider sandbox for identity and liveness test flows.
- Pytest for automated tests.

Provider choice and capability must be verified against the candidate's own sandbox account. Credentials must be set only in the hosting provider's secret environment, never committed to Git.

## Safety and test-data rules

- Keep all payment activity in provider test/sandbox mode. No real money is to move.
- Use only provider-issued synthetic test identities and fixtures for KYC/liveness testing. Do not submit real NIN, BVN, selfie or other personal identity data to this assessment implementation.
- Do not share provider secrets, passwords or identity data in chat, issues or source control.

## Current status

This is a backend foundation, not a complete or deployed product. SQLAlchemy models and a double-entry ledger posting service are present, but formal database migrations, ledger balance/read APIs, salary-account provisioning, verified provider-backed KYC and payment adapters, signed webhooks and reconciliation, split-run orchestration, scheduling, admin APIs, notifications, receipts/statements and deployment remain outstanding. Supabase Auth routes are present but have not been tested against a configured Supabase project. No provider integration or end-to-end salary-to-split flow is claimed as complete. The payment provider must be confirmed to support dedicated virtual salary accounts and the required sandbox pay-in/payout lifecycle before it is selected.
