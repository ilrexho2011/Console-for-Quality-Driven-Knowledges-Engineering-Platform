# SAP CPI Call failed with HTTP 502 — CPI_APIM_HTTP_502 (CPI APIM HTTP 502)

environment: "demo"
customer_id: "RCMO"
system_id: "CPI-RCMO"
sap_sid: "CPI"
artifact_type: "runbook"
object_name: "CPI_APIM_HTTP_502"
priority: "P2"
interface_id: "orders-api-v1"
integration_flow_id: "orders-api-v1"
integration_flow_name: "orders-api-v1"
package_name: "Multiple packages"
review_cycle: "monthly"
version: "v1"

RUNBOOK ID
RB-P2-0072

RUNBOOK TITLE
SAP CPI Call failed with HTTP 502 — CPI_APIM_HTTP_502 (CPI APIM HTTP 502)

CUSTOMER
RCMO

SYSTEM
CPI

PRIORITY
P2

VERSION
v1

## 1. PURPOSE

- Purpose: triage, diagnose, recover, and validate one canonical CPI-RCMO issue, the CPI APIM HTTP 502 condition (call failed with HTTP 502 (CPI APIM HTTP 502)).
- Use this runbook only for object_name CPI_APIM_HTTP_502 and taxonomy HTTP | BACKEND | ERROR | 502.

## 2. BUSINESS CONTEXT

- Background: integration processing on interface orders-api-v1. A failure blocks downstream business processing.
- Priority: P2.

## 3. TECHNICAL LANDSCAPE

- Overview: CPI-RCMO runs the affected processing inside orders-api-v1.
- Integration flow name: orders-api-v1.
- Error pattern: HTTP | BACKEND | ERROR | 502.
- api proxy: orders-api-v1
- product: gold
- backend: crm-backend
- http method: POST
- source subtype: BACKEND

## 4. MONITORING AND MPL EVIDENCE

- Evidence: id req-aa11bb | object | Error: Backend returned HTTP 502 Bad Gateway
- Success baseline: no successful transmission recorded yet for orders-api-v1 in the observed window.
- Status: FAILED.
- Preserve this evidence before configuration changes, replay, retry, or redelivery.

## 5. ERROR SIGNATURE

- Canonical error: CPI_APIM_HTTP_502.
- Error code: CPI_APIM_HTTP_502.
- Search phrase: `call failed with HTTP 502`
- Runtime object: orders-api-v1.
- Normalized taxonomy: HTTP | BACKEND | ERROR | 502.

## 6. KNOWN ROOT CAUSES

- Root cause: Downstream system returned an error during processing.
- Root cause: Configuration or payload mismatch on the failing step.

## 7. PREREQUISITES FOR INVESTIGATION

- Precondition: access to monitoring for orders-api-v1.
- Precondition: a representative failed message is available for replay.

## 8. DIAGNOSIS STEPS

- Check: Inspect the failing object for CPI APIM HTTP 502 (CPI_APIM_HTTP_502).
- Verify: Correct configuration or data
- Verify: Reprocess one corrected unit

## 9. RECOVERY STEPS

- Solution: resolve CPI APIM HTTP 502; Inspect the failing object.
- Fix: Correct configuration or data
- Replay: one corrected message for orders-api-v1 and watch the result.

## 10. ESCALATION CRITERIA

- Escalate: raise a P2 incident if CPI_APIM_HTTP_502 persists after replay.
- Escalate: notify the integration team when the condition recurs for orders-api-v1.

## 11. POST-FIX VALIDATION

- Verify: MPL status COMPLETED for the representative message after remediation.
- Confirm: HTTP | BACKEND | ERROR | 502 does not reappear in the post-fix monitoring window for orders-api-v1.

## 12. ROLLBACK

- Stop new traffic to orders-api-v1 when the correction increases failures.
- Restore the recorded pre-change revision or configuration.
- Re-enable the previous safe route, consumer, policy revision, or schedule.
- Do not replay messages during rollback until the final processing state is reconciled.
- Escalate when rollback cannot restore the previous stable state.

## 13. RELATED ARTIFACTS

- Paired KEDB: KB_RCMO_CPI_APIM_HTTP_502_P2_v1.md
- Paired KEDB ID: KEDB-P2-0072
- Cross-reference object_name: CPI_APIM_HTTP_502
- Cross-reference taxonomy: HTTP | BACKEND | ERROR | 502
