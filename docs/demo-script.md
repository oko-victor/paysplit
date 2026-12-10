# PaySplit demo script (3–5 minutes)

Record the terminal and browser side by side. Every command below exists in
`docs/curl-examples.md`; copy from there to avoid typos.

## 0. Intro (15s)

"This is the PaySplit backend: a FastAPI service that verifies users, credits
salaries from provider webhooks, and splits every pay cycle automatically
according to rules the user defines — with a full double-entry ledger behind
it."

## 1. The API is live and documented (30s)

- Open `$BASE/docs` — the generated OpenAPI/Swagger UI.
- Show `docs/openapi.json` and `docs/postman_collection.json` in the repo.
- `curl $BASE/health` and `curl $BASE/ready` — live deployment.

## 2. The rules a user defines (45s)

From a logged-in user token (Postman or curl):

- Create a wallet "Savings".
- Create a beneficiary "Mother" (masked account number in the response).
- Create two split rules: 10% percentage rule to the wallet (priority 1) and a
  100,000 NGN fixed rule to Mother (priority 2).
- `PATCH /profile` shows `auto_split_enabled: true`.

Point out the priority ordering and the percentage base: percentages always use
the original confirmed salary, matching the PRD example.

## 3. Salary arrives — the split runs itself (90s)

- `POST /payment-intents` — show the returned reference `PSPLIT-...`.
- Construct a Paystack test-mode `charge.success` webhook carrying that
  reference and the salary amount (the snippet in `docs/curl-examples.md`
  section 6 computes the HMAC signature).
- Send it to `POST /webhooks/paystack`. The response shows
  `processing_status: "reconciled_salary_credit"`.

One webhook call did, atomically and idempotently:

1. credited the salary collection ledger account,
2. created the split run,
3. posted the 10% wallet allocation as a balanced ledger entry,
4. recorded Mother's 100,000 NGN as `pending_external_transfer`,
5. stored a `split.completed` notification.

## 4. The money record (45s)

- `GET /transactions` — salary pay-in and wallet allocation, with receipt links.
- `GET /wallets/<id>/balance` — ledger-derived balance.
- Download `statements.csv` — open it to show the double-entry rows.
- `GET /audit-logs` — every action recorded.

## 5. Idempotency proof (30s)

Re-send the exact same webhook. The response is
`duplicate: true`; `/transactions` still shows exactly one salary credit and
one wallet allocation. "Retried webhooks and retried executions can never
credit an account twice — every posting carries an idempotency key."

## 6. Admin view (30s)

- `POST /admin/auth/login` with the env-configured admin credential.
- `GET /admin/dashboard`, `GET /admin/transactions` — platform-wide, read-only,
  bank details masked.

## 7. Tests and closing (20s)

- `pytest` — 75 passing tests covering the engine, ledger, reconciliation,
  ownership isolation and masking.
- Close: "Beneficiary payouts stop at `pending_external_transfer` by design:
  no bank transfer is initiated in this assessment build. Everything else —
  verification, the split engine, the ledger, scheduling and webhook
  reconciliation — is working end to end."
