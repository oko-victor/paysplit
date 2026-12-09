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
- Read-only salary-account status endpoint with masked account number; it never fabricates or provisions account details.
- Financial eligibility endpoint that reports email-verification, KYC-approval and active salary-account blockers.
- Paystack test-mode webhook signature verification and normalized, idempotent event intake. Events are stored for reconciliation and never move money or post ledger entries by themselves.
- Balanced, idempotent double-entry ledger posting service.
- Automated tests for money conversion, split calculations, ledger posting, resource APIs, ownership isolation, profile validation, salary-account masking, eligibility and webhook signature/idempotency.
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
- A Nigerian payment-provider sandbox for test pay-ins and webhooks. Paystack test-mode webhook intake is currently a narrow, verified event-recording layer; it is not a full payment adapter.
- A Nigerian KYC provider sandbox for identity and liveness test flows.
- Pytest for automated tests.

Provider choice and capability must be verified against the candidate's own sandbox account. Credentials must be set only in the hosting provider's secret environment, never committed to Git.

## Safety and test-data rules

- Keep all payment activity in provider test/sandbox mode. No real money is to move.
- Use only provider-issued synthetic test identities and fixtures for KYC/liveness testing. Do not submit real NIN, BVN, selfie or other personal identity data to this assessment implementation.
- Do not share provider secrets, passwords or identity data in chat, issues or source control.

## Current status

This is a backend foundation, not a complete or deployed product. SQLAlchemy models and a double-entry ledger posting service are present, but formal database migrations, ledger balance/read APIs, salary-account provisioning, verified provider-backed KYC, a complete payment adapter, webhook-to-payment reconciliation, split-run orchestration, scheduling, admin APIs, notifications, receipts/statements and deployment remain outstanding. The webhook endpoint only verifies a Paystack test-mode signature and records an idempotent event; it does not credit a salary balance, trigger a split or initiate a transfer. Supabase Auth routes are present but have not been tested against a configured Supabase project. No provider integration or end-to-end salary-to-split flow is claimed as complete. The payment provider must be confirmed to support dedicated virtual salary accounts and the required sandbox pay-in/payout lifecycle before it is selected.

### Split-run preview (no money movement)

- `POST /split-runs/preview` accepts a previously reconciled `salary_transaction_id`.
- The service requires a successful salary pay-in ledger transaction, an active salary account, and a matching NGN salary-collection ledger account.
- Active rules are evaluated in priority and creation order using integer kobo and the original salary credit as the percentage base.
- Each rule outcome is persisted in `split_run_items`, including requested and available amounts and insufficient-funds skips.
- Repeating the same preview for the same salary transaction returns the existing plan (idempotent).
- `GET /split-runs/{run_id}` returns the saved preview.
- These endpoints are deliberately preview-only: they do not debit wallets, initiate bank transfers, or claim that any allocation has been executed. Provider reconciliation and the execution/transfer layer are still outstanding.
