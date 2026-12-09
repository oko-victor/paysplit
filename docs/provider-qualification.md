# Payment provider qualification — PaySplit

## Decision status

No payment provider is selected yet. PaySplit must not treat a temporary payment instruction as a dedicated salary account, and must not treat a test-mode feature description as proof that the complete flow is testable.

## Required provider capabilities

Before implementing a provider-specific adapter, obtain written confirmation from the provider or the assessment's authorized project sponsor that the approved sandbox account can:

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

## Approval gate

Do not add provider-specific account provisioning, webhook trust, or payout execution until the capability list above is confirmed. Do not use live credentials, real money, real BVN/NIN, selfies, or real bank-account details for assessment testing.

## Information needed from the authorized account owner

The backend implementation only needs:
- Provider name and confirmation of the enabled sandbox products.
- Sandbox API base URL and confirmation that separate test credentials exist.
- Webhook signing/verification method and test event names.
- Confirmation that static virtual accounts and outbound transfers can both be exercised in test mode.

Credentials must be entered directly into an approved secret manager or deployment environment by an authorized adult account owner. Never place secret keys in source control, issues, screenshots, or chat.