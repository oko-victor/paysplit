# Payment provider qualification — PaySplit

## Decision status

Paystack is selected for this implementation's test-mode adapter. The project account owner confirmed the sandbox can exercise reusable salary accounts, inbound payments, transaction lookup, signed webhooks, and outbound transfers. PaySplit still refuses live Paystack credentials. Account-owner confirmation does not establish that PaySplit is production-approved or authorized to process customer funds.

## Paystack status

The project account owner confirmed these Paystack test-mode capabilities: reusable salary accounts, inbound payment simulation, transaction lookup, signed webhooks, and outbound transfer simulation. The API and worker use Paystack's test-key-only integration. Set `PAYSTACK_SECRET_KEY` and `PAYSTACK_WEBHOOK_SIGNING_SECRETS` in a secret manager; do not put them in source control or chat.

## KYC status

Dojah sandbox access and synthetic BVN/NIN fixtures are **not confirmed**. The backend does not call Dojah and has no self-service KYC approval flow. Until an authorized account owner confirms a sandbox with provider-issued synthetic fixtures, KYC approval remains an externally managed `kyc_status` value. Do not submit real identity data or invent a KYC approval API for testing.

## Required provider capabilities

Before adding any new provider-specific adapter, obtain written confirmation from the provider or the assessment's authorized project sponsor that the approved sandbox account can:

1. Create a reusable, customer-linked NGN virtual account for each eligible PaySplit user.
2. Receive a simulated inbound bank transfer into that account in test mode.
3. Emit signed webhooks for successful and failed account assignment and inbound payment events.
4. Provide transaction lookup/requery so delayed or uncertain webhook outcomes can be reconciled.
5. Support outbound bank-transfer testing for beneficiary allocations, including status webhooks and transaction verification.
6. Provide synthetic test data and sandbox credentials without requiring real customer identity data for this assessment.
7. Permit the proposed salary collection and allocation use case under the merchant's approved business category and terms.

## Provider documentation reviewed (9 December 2026)

### Paystack

- DVA overview: https://paystack.com/docs/v2/payments/channels/dedicated-virtual-accounts
- Create/assign flow: https://paystack.com/docs/v2/payments/channels/dedicated-virtual-accounts/create-and-assign-dedicated-virtual-accounts
- The current DVA overview says the business must have completed its go-live process.
- Create/assign documentation describes test-bank for test-key DVA creation, but availability must be confirmed for the actual sandbox merchant account.
- DVA payment events include charge.success; account assignment has success/failure events.
- Do not infer that the whole salary pay-in and payout flow is testable merely because test keys exist.

### Flutterwave

- Virtual-account overview: https://developer.flutterwave.com/docs/virtual-accounts/introduction
- NGN virtual-account guide: https://developer.flutterwave.com/docs/virtual-accounts/ngn
- Documentation describes static accounts as permanent/reusable and suitable for customer wallet funding.
- Flutterwave support documentation currently lists virtual-account funding as unavailable in test mode. Written confirmation of a supported sandbox simulation is required before selecting it.

## Remaining qualification gate

Paystack capabilities listed above are confirmed for test mode only. Provider-backed KYC and production use remain unqualified. Do not enable live credentials, real money, real BVN/NIN, selfies, or real bank-account details for assessment testing.

## Information needed from the authorized account owner

The backend implementation only needs:
- For Dojah KYC work: confirmation that the account owner has access to the test account, that Dojah-issued synthetic fixtures are available, and that sending those test identifiers to the sandbox is approved.
- For deployment: connect the authorized Render account, then enter Paystack test keys, webhook signing secrets, Supabase settings, and admin credentials directly in Render's secret manager.

Credentials must be entered directly into an approved secret manager or deployment environment by an authorized adult account owner. Never place secret keys in source control, issues, screenshots, or chat.
