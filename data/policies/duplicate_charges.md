# Duplicate Charge Policy

## Definition of a Verified Duplicate Charge

A payment qualifies as a verified duplicate charge only when database records confirm **all** of the following:
- Both payments belong to the **same authenticated customer** and the **same subscription**.
- Both payments have status `succeeded`.
- The second payment is marked as a duplicate of the earlier payment (same billing cycle and amount).
- The duplicate payment has **not already been refunded**.

Customer claims alone do not verify a duplicate charge. If database records show only one charge, the claim is not verified and must be escalated or denied with factual payment history.

## Automatic Refund Threshold

- A verified duplicate charge of **₹2,000 or less** (≤ `200000` paise) is **refunded automatically** without waiting for human approval.
- A verified duplicate charge **above ₹2,000** (> `200000` paise) **requires human approval** before execution.

## Single-Refund and Amount Limits

- Only the duplicate payment is refunded; the original valid charge remains active.
- Each payment can be refunded **only once**. If the duplicate payment has already been refunded, deny the second refund request and share the existing refund confirmation.
- The refund amount must never exceed the duplicate payment's amount.

## Unverified Duplicate Claims

- If a customer reports being charged twice but only one succeeded payment exists (for example, a failed retry plus one succeeded payment), do **not** issue a refund.
- Explain clearly what the payment records show, and escalate to a human if the customer suspects an external bank hold.
