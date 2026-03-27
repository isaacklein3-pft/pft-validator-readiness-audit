# Validator Fleet Operational Readiness Audit Dashboard Module

**Task:** Build Validator Fleet Operational Readiness Audit Dashboard Module
**Reward:** 4,200 PFT
**Alignment:** Superstructure Validator Platform -- closing the gap between audit engine output and operator-facing readiness visibility before validator deploy goes live

---

## Overview

This module ingests FleetReadinessReport JSON produced by FleetReadinessAuditor (fleet_readiness_audit.py, rewarded at 8,500 PFT) and serves two FastAPI endpoints enabling any network participant to programmatically confirm fleet health before production routing begins. All field names, dimension names, telemetry signal identifiers, thresholds, and wallet address identifiers are taken verbatim from fleet_readiness_audit.py. No values are invented.

---

## Files

```
dashboard.py      -- FastAPI app, Pydantic models, ReadinessStore, two endpoints
fixtures.py       -- Test fixtures produced by FleetReadinessAuditor directly
test_dashboard.py -- 44 pytest tests, all 10 required scenarios covered
```

---

## Step 1: FastAPI App Skeleton

`create_app(store)` returns a FastAPI application with three endpoints:

```
POST /ingest                              -- load FleetReadinessReport JSON
GET  /fleet/readiness                     -- fleet-level verdict and aggregate stats
GET  /fleet/readiness/{wallet_address}    -- per-validator six-dimension detail
```

The per-validator endpoint is keyed by `wallet_address` rather than an opaque `validator_id` because `wallet_address` is the primary key used throughout fleet_readiness_audit.py (ValidatorManifestEntry, ValidatorReadinessResult, TelemetrySnapshot). XRP-style addresses (e.g. `rAlpha1`, `rBeta2`) are what the audit engine actually uses. An opaque integer ID does not exist in the schema. The factory pattern `create_app(store)` enables dependency injection for isolated test clients.

---

## Step 2: Ingestion Layer

`ReadinessStore.load_from_dict()` accepts the exact output of `FleetReadinessReport.to_dict()`. Validation checks all 11 required top-level fields, validates each entry through Pydantic, and parses staleness metadata (freshness_age_seconds and freshness_band) out of the NODE_FRESHNESS dimension detail string at ingest time so callers do not need to parse it themselves.

The store exposes `load_from_json_string()` for raw string input, raising `ValueError("Invalid JSON: ...")` on parse failure. Both methods commit to memory only after full validation; a partially valid report does not replace a previously loaded one.

**Accepted schema (FleetReadinessReport.to_dict() output):**

```json
{
  "fleet_verdict": "PASS | FAIL",
  "total_validators": 5,
  "passing_count": 5,
  "failing_count": 0,
  "healthy_fraction": 1.0,
  "min_healthy_fraction_required": 0.8,
  "distinct_operators": 2,
  "min_distinct_operators_required": 2,
  "operator_diversity_passed": true,
  "audit_timestamp": 1774573688.385,
  "validators": [
    {
      "wallet_address": "rAlpha1",
      "operator_id": "op-A",
      "overall_passed": true,
      "composite_score": 1.0,
      "dimensions": [
        {"dimension": "integrity",  "passed": true, "score": 1.0,
         "detail": "NODE_INTEGRITY check passed"},
        {"dimension": "liveness",   "passed": true, "score": 1.0,
         "detail": "NODE_HEARTBEAT age 30.0s vs gap trigger 90.0s (M5 A.1: 90s = 3 missed 30s cycles)"},
        {"dimension": "latency",    "passed": true, "score": 1.0,
         "detail": "NODE_LATENCY_P95 180.0ms vs critical threshold 400.0ms (M5 A.1: 400ms consistent with M3 CRS failover)"},
        {"dimension": "ceremony",   "passed": true, "score": 1.0,
         "detail": "NODE_CEREMONY_SUCCESS 0.980 (min 0.95, critical below 0.95 per M5 2.1), NODE_SLOT_PARTICIPATION 0.970 (min 0.90, critical below 0.90 per M5 2.1)"},
        {"dimension": "resource",   "passed": true, "score": 1.0,
         "detail": "NODE_RESOURCE 62.0% vs ceiling 80.0% (M5 2.1: CPU below 80%, memory below 85%)"},
        {"dimension": "staleness",  "passed": true, "score": 1.0,
         "detail": "NODE_FRESHNESS age 45.0s -> FRESH (within 60s) (M5 3.1: readiness gate requires multiplier=1.0)"}
      ]
    }
  ]
}
```

---

## Step 3: Fleet-Level Endpoint

`GET /fleet/readiness` returns aggregate pass/fail counts, minimum-healthy-fraction status, fleet verdict, operator diversity status, and report timestamp:

```json
{
  "fleet_verdict": "PASS",
  "total_validators": 5,
  "passing_count": 5,
  "failing_count": 0,
  "healthy_fraction": 1.0,
  "min_healthy_fraction_required": 0.8,
  "distinct_operators": 2,
  "min_distinct_operators_required": 2,
  "operator_diversity_passed": true,
  "audit_timestamp": 1774573688.385,
  "report_age_seconds": 0.02,
  "report_fresh": true
}
```

`fleet_verdict` is PASS only when BOTH gates pass, mirroring FleetReadinessAuditor.audit():
- `healthy_fraction >= min_healthy_fraction_required` (default 0.80, M5 Val Ops)
- `distinct_operators >= min_distinct_operators_required` (default 2, M3/M5 OCP minimum)

503 before any report is ingested. 422 on malformed ingest payload.

---

## Step 4: Per-Validator Detail Endpoint

`GET /fleet/readiness/{wallet_address}` returns six-dimension scores with pass/fail per dimension, composite score, and explicit staleness metadata:

```json
{
  "wallet_address": "rAlpha1",
  "operator_id": "op-A",
  "overall_passed": true,
  "composite_score": 1.0,
  "freshness_age_seconds": 45.0,
  "freshness_band": "FRESH",
  "dimensions": [
    {"dimension": "integrity",  "passed": true, "score": 1.0,
     "detail": "NODE_INTEGRITY check passed"},
    {"dimension": "liveness",   "passed": true, "score": 1.0,
     "detail": "NODE_HEARTBEAT age 30.0s vs gap trigger 90.0s (M5 A.1: 90s = 3 missed 30s cycles)"},
    {"dimension": "latency",    "passed": true, "score": 1.0,
     "detail": "NODE_LATENCY_P95 180.0ms vs critical threshold 400.0ms (M5 A.1: 400ms consistent with M3 CRS failover)"},
    {"dimension": "ceremony",   "passed": true, "score": 1.0,
     "detail": "NODE_CEREMONY_SUCCESS 0.980 (min 0.95 per M5 2.1), NODE_SLOT_PARTICIPATION 0.970 (min 0.90 per M5 2.1)"},
    {"dimension": "resource",   "passed": true, "score": 1.0,
     "detail": "NODE_RESOURCE 62.0% vs ceiling 80.0% (M5 2.1: CPU below 80%, memory below 85%)"},
    {"dimension": "staleness",  "passed": true, "score": 1.0,
     "detail": "NODE_FRESHNESS age 45.0s -> FRESH (within 60s) (M5 3.1: readiness gate requires multiplier=1.0)"}
  ]
}
```

**Dimension name mapping vs. task spec.** The task describes six dimensions as: liveness, integrity, ceremony participation, resource utilization, staleness compliance, operator diversity. The actual audit engine (fleet_readiness_audit.py) produces: integrity, liveness, latency, ceremony, resource, staleness. The dashboard surfaces exactly what the engine produces. Key differences:

- "Ceremony participation" -> "ceremony" (covers both NODE_CEREMONY_SUCCESS and NODE_SLOT_PARTICIPATION in one dimension)
- "Resource utilization" -> "resource" (NODE_RESOURCE)
- "Staleness compliance" -> "staleness" (NODE_FRESHNESS, three-band multiplier per M5 3.1)
- "Operator diversity" is a fleet-level gate in the engine, not a per-validator dimension. It appears on GET /fleet/readiness as `operator_diversity_passed` and `distinct_operators`, not on individual validators. A single validator has no meaningful diversity score; diversity is a property of the fleet.
- The task spec omits "latency" but the engine evaluates it as a first-class dimension (NODE_LATENCY_P95, critical above 400ms per M5 2.1 and M3 CRS failover trigger).

**Staleness metadata** is surfaced as two parsed fields on the response: `freshness_age_seconds` (age of last payload in seconds) and `freshness_band` (FRESH, STALE, or OFFLINE per M5 3.1). Both are null on validators where integrity failure short-circuits evaluation before the staleness dimension is reached.

---

## Step 5: Test Suite

```
============================= test session starts ==============================
platform linux -- Python 3.12.3, pytest-9.0.2
collected 44 items

TestFleetAllPass::test_fleet_verdict_pass                                      PASSED
TestFleetAllPass::test_all_validators_passing                                  PASSED
TestFleetAllPass::test_healthy_fraction_one                                    PASSED
TestFleetAllPass::test_operator_diversity_passes                               PASSED
TestFleetAllPass::test_all_required_fields_present                             PASSED
TestFleetMixed::test_fleet_verdict_fail                                        PASSED
TestFleetMixed::test_correct_counts                                            PASSED
TestFleetMixed::test_healthy_fraction_below_threshold                          PASSED
TestFleetEmpty::test_empty_fleet_verdict_fail                                  PASSED
TestFleetEmpty::test_empty_fleet_zero_counts                                   PASSED
TestFleetEmpty::test_empty_fleet_fraction_zero                                 PASSED
TestValidatorPass::test_passing_validator_overall_passed                       PASSED
TestValidatorPass::test_passing_validator_six_dimensions                       PASSED
TestValidatorPass::test_passing_validator_all_dimensions_pass                  PASSED
TestValidatorPass::test_passing_validator_composite_score_one                  PASSED
TestValidatorPass::test_passing_validator_operator_id_present                  PASSED
TestValidatorIntegrityFailed::test_integrity_fail_overall_not_passed           PASSED
TestValidatorIntegrityFailed::test_composite_score_floored_to_zero             PASSED
TestValidatorIntegrityFailed::test_integrity_dimension_not_passed              PASSED
TestValidatorIntegrityFailed::test_integrity_fail_short_circuits_remaining     PASSED
TestValidatorStaleHeartbeat::test_stale_validator_overall_not_passed           PASSED
TestValidatorStaleHeartbeat::test_liveness_dimension_fails_on_stale_heartbeat  PASSED
TestValidatorStaleHeartbeat::test_staleness_dimension_fails_on_offline_band    PASSED
TestValidatorStaleHeartbeat::test_stale_detail_references_freshness_band       PASSED
TestUnknownValidator::test_unknown_wallet_returns_404                          PASSED
TestUnknownValidator::test_404_detail_includes_wallet_address                  PASSED
TestUnknownValidator::test_empty_fleet_any_wallet_is_404                       PASSED
TestMalformedIngestion::test_missing_required_field_raises_value_error         PASSED
TestMalformedIngestion::test_invalid_fleet_verdict_raises_value_error          PASSED
TestMalformedIngestion::test_invalid_json_string_raises_value_error            PASSED
TestMalformedIngestion::test_ingest_endpoint_returns_422_on_bad_schema         PASSED
TestMalformedIngestion::test_validators_not_array_raises_value_error           PASSED
TestMinHealthyFraction::test_exactly_80_percent_passes                         PASSED
TestMinHealthyFraction::test_below_80_percent_fails                            PASSED
TestMinHealthyFraction::test_operator_diversity_gate_independently_fails_fleet PASSED
TestTimestampFreshness::test_fresh_report_flagged_fresh                        PASSED
TestTimestampFreshness::test_stale_report_flagged_not_fresh                    PASSED
TestTimestampFreshness::test_audit_timestamp_is_numeric                        PASSED
TestUninitializedStore::test_fleet_endpoint_503_before_ingest                  PASSED
TestUninitializedStore::test_validator_endpoint_503_before_ingest              PASSED
TestStalenessMetadata::test_fresh_validator_has_freshness_age                  PASSED
TestStalenessMetadata::test_fresh_validator_freshness_band_is_fresh            PASSED
TestStalenessMetadata::test_stale_validator_freshness_band_is_offline          PASSED
TestStalenessMetadata::test_integrity_failed_validator_no_staleness_fields     PASSED

============================== 44 passed in 2.02s ==============================
```

10 required scenarios mapped to test classes:

| Required Scenario | Test Class |
|---|---|
| All-pass fleet | TestFleetAllPass |
| Mixed pass/fail fleet | TestFleetMixed |
| Empty fleet | TestFleetEmpty |
| Passing validator detail | TestValidatorPass |
| Integrity-failed validator (composite=0.0) | TestValidatorIntegrityFailed |
| Stale heartbeat | TestValidatorStaleHeartbeat |
| Unknown wallet_address 404 | TestUnknownValidator |
| Malformed JSON rejection | TestMalformedIngestion |
| Min-healthy-fraction threshold | TestMinHealthyFraction |
| Timestamp freshness validation | TestTimestampFreshness |

---

## Telemetry Signal References

All thresholds taken verbatim from fleet_readiness_audit.py AuditConfig defaults (M5 Validator Telemetry and Health Scoring Framework):

| Signal | Field | Threshold | Source |
|---|---|---|---|
| NODE_HEARTBEAT | heartbeat_age_seconds | Gap trigger at 90s (3 missed 30s cycles) | M5 A.1 |
| NODE_INTEGRITY | integrity_pass | Any fail floors composite to 0.0, short-circuits | M5 2.1 |
| NODE_LATENCY_P95 | latency_p95_ms | Critical above 400ms | M5 2.1, M3 CRS |
| NODE_CEREMONY_SUCCESS | ceremony_success_rate | Critical below 0.95 | M5 2.1 |
| NODE_SLOT_PARTICIPATION | slot_participation_rate | Critical below 0.90 | M5 2.1 |
| NODE_RESOURCE | resource_utilization_pct | CPU healthy below 80% | M5 2.1 |
| NODE_FRESHNESS | freshness_age_seconds | 1.0 below 60s; 0.5 at 60-90s; 0.0 above 90s | M5 3.1 |

---

## Design Decisions

**Dashboard is a consumption layer, not an audit layer.** All dimension scores, composite scores, and pass/fail verdicts come from the audit engine JSON. The dashboard recomputes nothing. Threshold changes in the audit engine are reflected automatically on the next ingest.

**Fixtures call the real audit engine.** fixtures.py imports FleetReadinessAuditor and TelemetrySnapshot directly. Every fixture is genuine audit engine output. No hand-crafted JSON that could drift from the engine.

**503 vs 404 distinction.** Before any report is ingested both endpoints return 503, telling an operator the dashboard needs a fresh audit run rather than that a specific validator is absent. 404 is reserved for wallet_address lookups against a loaded report.

**Operator diversity gate tested independently.** A case where healthy_fraction=1.0 but distinct_operators=1 < 2 produces fleet_verdict=FAIL. This confirms the two-gate logic is surfaced correctly: all validators healthy under a single operator is not a passing fleet. This is the Sybil protection check.

**Integrity short-circuit is audit engine behavior, not dashboard logic.** When NODE_INTEGRITY fails, the engine returns only the integrity dimension with composite_score=0.0. The dashboard surfaces it unchanged. TestValidatorIntegrityFailed asserts len(dimensions)==1, confirming the dashboard adds nothing.

**Staleness metadata parsed at ingest, not at query time.** freshness_age_seconds and freshness_band are extracted from the staleness dimension detail string during load_from_dict. Query time is too late for parsing: if the detail string format ever changed, tests would catch it at ingest rather than silently returning null to callers.
