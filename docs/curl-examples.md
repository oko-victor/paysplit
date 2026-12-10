# PaySplit API — curl examples

A worked end-to-end walkthrough of the main flows. Replace `$BASE` with your
deployment URL (for example `https://paysplit-api.onrender.com`) and follow the
steps in order.

Authentication uses Supabase Auth. Steps 1–3 need `SUPABASE_URL` and
`SUPABASE_ANON_KEY` configured on the deployment; the admin endpoints need
`ADMIN_EMAIL` and `ADMIN_PASSWORD`.

## 0. System health

```bash
BASE=https://paysplit-api.onrender.com

curl -s "$BASE/health"
# {"status":"ok","environment":"production"}

curl -s "$BASE/ready"
# {"status":"ready"}
```

## 1. Register, verify and log in

```bash
curl -s -X POST "$BASE/auth/register" \
  -H "Content-Type: application/json" \
  -d '{
        "first_name": "Ada",
        "last_name": "Obi",
        "email": "ada@example.test",
        "password": "correct-horse-battery"
      }'

# Confirm with the verification token from the Supabase email, then log in:
curl -s -X POST "$BASE/auth/verify-email" \
  -H "Content-Type: application/json" \
  -d '{"token_hash": "<token-from-email>"}'

curl -s -X POST "$BASE/auth/login" \
  -H "Content-Type: application/json" \
  -d '{"email": "ada@example.test", "password": "correct-horse-battery"}'
# {"access_token": "...", ...}

TOKEN="<access_token>"
AUTH="Authorization: Bearer $TOKEN"
```

## 2. Profile, eligibility and auto-split preference

```bash
curl -s "$BASE/profile" -H "$AUTH"
curl -s "$BASE/eligibility" -H "$AUTH"

# Auto-split runs automatically on every confirmed salary credit.
# Turn it off/on:
curl -s -X PATCH "$BASE/profile" -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"auto_split_enabled": true}'
```

## 3. Create a wallet and a beneficiary

```bash
curl -s -X POST "$BASE/wallets" -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"name": "Savings", "category": "Savings", "target_amount_kobo": 200000000}'

curl -s -X POST "$BASE/beneficiaries" -H "$AUTH" -H "Content-Type: application/json" \
  -d '{
        "name": "Mother",
        "category": "Family",
        "bank_code": "058",
        "account_number": "0123456789",
        "narration": "Monthly support"
      }'
```

## 4. Define split rules (priority 1 runs first)

Example for a 600,000 NGN salary (60,000,000 kobo):

```bash
# 10% of every salary to the Savings wallet
curl -s -X POST "$BASE/split-rules" -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"destination_type": "wallet", "destination_id": "<wallet_id>", "method": "percentage", "percentage": 10, "priority": 1}'

# 100,000 NGN to Mother, every cycle
curl -s -X POST "$BASE/split-rules" -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"destination_type": "beneficiary", "destination_id": "<beneficiary_id>", "method": "fixed", "fixed_amount_kobo": 10000000, "priority": 2}'
```

## 5. Register an expected salary deposit (payment intent)

```bash
curl -s -X POST "$BASE/payment-intents" -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"amount_kobo": 60000000}'
# {"id": "...", "reference": "PSPLIT-<id>", "amount_kobo": 60000000, "status": "pending"}
```

Fund the salary account with that reference. When the provider delivers the
`charge.success` webhook with this reference, PaySplit posts the salary credit
and — because auto-split is enabled — previews and executes the split
automatically.

## 6. Webhook intake (Paystack test mode)

This is what the provider calls. The signature is HMAC-SHA512 of the raw body
using your `PAYSTACK_SECRET_KEY` (test mode only).

```bash
BODY='{"event":"charge.success","data":{"id":321,"reference":"PSPLIT-<intent-id>","amount":60000000,"currency":"NGN"}}'
SIG=$(printf '%s' "$BODY" | openssl dgst -sha512 -hmac "$PAYSTACK_SECRET_KEY" | awk '{print $2}')

curl -s -X POST "$BASE/webhooks/paystack" \
  -H "Content-Type: application/json" \
  -H "X-Paystack-Signature: $SIG" \
  -d "$BODY"
# {"accepted": true, "duplicate": false, "processing_status": "reconciled_salary_credit"}
```

After this one call:

- the salary collection ledger account is credited (idempotently),
- a split run is created and executed for the active rules,
- internal wallet allocations are posted as balanced ledger entries,
- beneficiary allocations are recorded as `pending_external_transfer`,
- a `split.completed` notification is stored for the user.

## 7. Inspect the money record

```bash
curl -s "$BASE/transactions" -H "$AUTH"                 # ledger-backed history
curl -s "$BASE/wallets/<wallet_id>/balance" -H "$AUTH"  # ledger-derived balance
curl -s "$BASE/wallets/<wallet_id>/activity" -H "$AUTH" # per-wallet ledger entries
curl -s "$BASE/notifications" -H "$AUTH"                # split result notification
curl -s "$BASE/statements.csv" -H "$AUTH" -o statement.csv
curl -s "$BASE/statements.pdf" -H "$AUTH" -o statement.pdf
curl -s "$BASE/transactions/<transaction_id>/receipt" -H "$AUTH" -o receipt.json
```

## 8. Manual split runs (optional)

```bash
curl -s -X POST "$BASE/split-runs/preview" -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"salary_transaction_id": "<ledger transaction id from /transactions>"}'

curl -s -X POST "$BASE/split-runs/<run_id>/execute" -H "$AUTH"
```

## 9. Admin (separate credential, separate token)

```bash
ADMIN_TOKEN=$(curl -s -X POST "$BASE/admin/auth/login" \
  -H "Content-Type: application/json" \
  -d "{\"email\": \"$ADMIN_EMAIL\", \"password\": \"$ADMIN_PASSWORD\"}" \
  | python -c "import sys, json; print(json.load(sys.stdin)['access_token'])")

curl -s "$BASE/admin/dashboard" -H "Authorization: Bearer $ADMIN_TOKEN"
curl -s "$BASE/admin/users" -H "Authorization: Bearer $ADMIN_TOKEN"
curl -s "$BASE/admin/transactions" -H "Authorization: Bearer $ADMIN_TOKEN"
```

## Notes

- Every ledger posting is idempotent: re-delivered webhooks and retried split
  executions never credit an account twice.
- Beneficiary payouts stop at `pending_external_transfer` in this build: no
  bank transfer is initiated until a payout adapter is configured.
- A background scheduler retries any `charge.success` event that could not be
  reconciled immediately (for example, when the payment intent is created after
  the webhook arrives).
