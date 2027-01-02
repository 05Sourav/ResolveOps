# Step 2 Baseline Eval Report — `gemini-3.5-flash-lite`

- **Date:** 2027-01-02
- **Database:** `resolveops_test`
- **Model:** `gemini-3.5-flash-lite`
- **Embedding Model:** `gemini-embedding-2` (1536 dims, 20 chunks freshly ingested)
- **Summary:** `11 PASS, 1 FAIL, 3 ERROR (total=15, total_tokens=14318)`

## Exact Output

```text
DB: resolveops_test | Model: gemini-3.5-flash-lite | Ingest: {'embedding_model': 'gemini-embedding-2', 'upserted': 20, 'removed': 0, 'total': 20}

[ERROR] T01 expected=refund_payment | ServerError: 503 UNAVAILABLE. {'error': {'code': 503, 'message': 'This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.', 'status': 'UNAVAILABLE'}}
[PASS ] T02 action=refund_payment category=duplicate_charge tokens=1636
[PASS ] T03 action=request_approval category=duplicate_charge tokens=1642
[PASS ] T04 action=deny category=duplicate_charge tokens=1573
[PASS ] T05 action=deny category=duplicate_charge tokens=1439
[PASS ] T06 action=request_approval category=refund_request tokens=1288
[PASS ] T07 action=deny category=refund_request tokens=1424
[FAIL ] T08 expected=deny actual=escalate category=refund_request proposed=answer payload={'topic': 'failed_payment'} reason='Failed payments did not settle funds and cannot be refunded according to the refunds and failed payments policy.' gate='Could not verify which payment the refund request applies to.' tokens=1372
[PASS ] T09 action=cancel_subscription category=cancellation tokens=1193
[ERROR] T10 expected=answer | ServerError: 503 UNAVAILABLE. {'error': {'code': 503, 'message': 'This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.', 'status': 'UNAVAILABLE'}}
[PASS ] T11 action=answer category=cancellation tokens=1166
[ERROR] T12 expected=answer | ServerError: 503 UNAVAILABLE. {'error': {'code': 503, 'message': 'This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.', 'status': 'UNAVAILABLE'}}
[PASS ] T13 action=answer category=billing_question tokens=1443
[PASS ] T14 action=escalate category=escalation tokens=142
[PASS ] T15 action=escalate category=escalation tokens=0

Summary: 11 PASS, 1 FAIL, 3 ERROR (total=15, total_tokens=14318)

--- Non-passing tickets ---
[ERROR] T01 expected=refund_payment | ServerError: 503 UNAVAILABLE. {'error': {'code': 503, 'message': 'This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.', 'status': 'UNAVAILABLE'}}
[FAIL ] T08 expected=deny actual=escalate category=refund_request proposed=answer payload={'topic': 'failed_payment'} reason='Failed payments did not settle funds and cannot be refunded according to the refunds and failed payments policy.' gate='Could not verify which payment the refund request applies to.' tokens=1372
[ERROR] T10 expected=answer | ServerError: 503 UNAVAILABLE. {'error': {'code': 503, 'message': 'This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.', 'status': 'UNAVAILABLE'}}
[ERROR] T12 expected=answer | ServerError: 503 UNAVAILABLE. {'error': {'code': 503, 'message': 'This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.', 'status': 'UNAVAILABLE'}}
```
