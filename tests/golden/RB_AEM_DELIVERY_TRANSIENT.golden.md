# SAP CPI Transient delivery failure — CPI_AEM_DELIVERY_TRANSIENT (CPI AEM DELIVERY TRANSIENT)

environment: "demo"
customer_id: "RCMO"
system_id: "CPI-RCMO"
sap_sid: "CPI"
artifact_type: "runbook"
object_name: "CPI_AEM_DELIVERY_TRANSIENT"
priority: "P2"
interface_id: "Q.ORDERS.IN"
integration_flow_id: "Q.ORDERS.IN"
integration_flow_name: "Q.ORDERS.IN"
package_name: "Multiple packages"
review_cycle: "monthly"
version: "v1"

RUNBOOK ID
RB-P2-0073

RUNBOOK TITLE
SAP CPI Transient delivery failure — CPI_AEM_DELIVERY_TRANSIENT (CPI AEM DELIVERY TRANSIENT)

CUSTOMER
RCMO

SYSTEM
CPI

PRIORITY
P2

VERSION
v1

## 1. PURPOSE

- Purpose: triage, diagnose, recover, and validate one canonical CPI-RCMO issue, the CPI AEM DELIVERY TRANSIENT condition (transient delivery failure (CPI AEM DELIVERY TRANSIENT)).
- Use this runbook only for object_name CPI_AEM_DELIVERY_TRANSIENT and taxonomy AEM | DELIVERY | FAILURE | TRANSIENT.

## 2. BUSINESS CONTEXT

- Background: integration processing on interface Q.ORDERS.IN. A failure blocks downstream business processing.
- Priority: P2.

## 3. TECHNICAL LANDSCAPE

- Overview: CPI-RCMO runs the affected processing inside Q.ORDERS.IN.
- Integration flow name: Q.ORDERS.IN.
- Error pattern: AEM | DELIVERY | FAILURE | TRANSIENT.
- broker: BROKER_PROD
- queue: Q.ORDERS.IN
- topic: orders/created
- consumer: order-consumer-1
- delivery count: 3
- source subtype: DELIVERY

## 4. MONITORING AND MPL EVIDENCE

- Evidence: object | Error: transient delivery failure
- Success baseline: no successful transmission recorded yet for Q.ORDERS.IN in the observed window.
- Status: FAILED.
- Preserve this evidence before configuration changes, replay, retry, or redelivery.

## 5. ERROR SIGNATURE

- Canonical error: CPI_AEM_DELIVERY_TRANSIENT.
- Error code: CPI_AEM_DELIVERY_TRANSIENT.
- Search phrase: `transient delivery failure`
- Runtime object: Q.ORDERS.IN.
- Normalized taxonomy: AEM | DELIVERY | FAILURE | TRANSIENT.

## 6. KNOWN ROOT CAUSES

- Root cause: Downstream system returned an error during processing.
- Root cause: Configuration or payload mismatch on the failing step.

## 7. PREREQUISITES FOR INVESTIGATION

- Precondition: access to monitoring for Q.ORDERS.IN.
- Precondition: a representative failed message is available for replay.

## 8. DIAGNOSIS STEPS

- Check: Inspect the failing object for CPI AEM DELIVERY TRANSIENT (CPI_AEM_DELIVERY_TRANSIENT).
- Verify: Correct configuration or data
- Verify: Reprocess one corrected unit

## 9. RECOVERY STEPS

- Solution: resolve CPI AEM DELIVERY TRANSIENT; Inspect the failing object.
- Fix: Correct configuration or data
- Replay: one corrected message for Q.ORDERS.IN and watch the result.

## 10. ESCALATION CRITERIA

- Escalate: raise a P2 incident if CPI_AEM_DELIVERY_TRANSIENT persists after replay.
- Escalate: notify the integration team when the condition recurs for Q.ORDERS.IN.

## 11. POST-FIX VALIDATION

- Verify: MPL status COMPLETED for the representative message after remediation.
- Confirm: AEM | DELIVERY | FAILURE | TRANSIENT does not reappear in the post-fix monitoring window for Q.ORDERS.IN.

## 12. ROLLBACK

- Stop new traffic to Q.ORDERS.IN when the correction increases failures.
- Restore the recorded pre-change revision or configuration.
- Re-enable the previous safe route, consumer, policy revision, or schedule.
- Do not replay messages during rollback until the final processing state is reconciled.
- Escalate when rollback cannot restore the previous stable state.

## 13. RELATED ARTIFACTS

- Paired KEDB: KB_RCMO_CPI_AEM_DELIVERY_TRANSIENT_P2_v1.md
- Paired KEDB ID: KEDB-P2-0073
- Cross-reference object_name: CPI_AEM_DELIVERY_TRANSIENT
- Cross-reference taxonomy: AEM | DELIVERY | FAILURE | TRANSIENT
