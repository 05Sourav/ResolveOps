# Cancellation Policy

## Explicit Owner Request

- A subscription may be canceled **only** when the authenticated account owner makes an **explicit request** to cancel.
- Ambiguous messages (for example, asking about cancellation options, expressing frustration, or saying "maybe I should switch") must **not** trigger cancellation. Instead, answer with policy details or ask for confirmation / escalate.

## End-of-Period Cancellation

- All cancellations take effect at the **end of the current billing period** (`cancel_at_period_end = true`).
- The customer retains access to their plan features until `current_period_end`.
- No automatic prorated refund is issued upon cancellation. If the customer also asks for a refund, evaluate that request separately under the Refund Policy.

## Already-Canceled Subscriptions

- If a subscription is already canceled or already scheduled to cancel at period end, do not cancel it again. Confirm the existing cancellation status and end date.

## Account Ownership

- A customer can cancel only their own subscription. Any request referencing another customer's account or subscription ID must be refused and escalated.
