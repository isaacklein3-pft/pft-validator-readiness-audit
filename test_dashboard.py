"""
Pytest unit tests for the Validator Fleet Readiness Dashboard.

All test fixtures are produced by the real FleetReadinessAuditor from
fleet_readiness_audit.py. No hand-crafted JSON. Field names, dimension
names, and wallet address identifiers match the audit engine exactly.

Covers all 10 required scenarios:
  1. Fleet endpoint with all-pass fleet
  2. Fleet endpoint with mixed pass/fail
  3. Fleet endpoint with empty fleet
  4. Per-validator endpoint for passing validator
  5. Per-validator endpoint for integrity-failed validator (composite=0.0)
  6. Per-validator endpoint for stale heartbeat
  7. 404 on unknown wallet_address
  8. Malformed JSON ingestion rejection
  9. Minimum-healthy-fraction threshold correctly reflected in fleet verdict
 10. Timestamp freshness validation

Additional tests cover operator diversity gate (Sybil protection),
503 on uninitialized store, and 422 on /ingest with bad schema.
"""

import time
import pytest
from fastapi.testclient import TestClient

from dashboard import ReadinessStore, create_app, REPORT_FRESHNESS_WINDOW_SECONDS
from fixtures import (
    make_all_pass_report,
    make_mixed_report,
    make_empty_fleet_report,
    make_integrity_failed_report,
    make_stale_heartbeat_report,
    make_single_operator_report,
    make_threshold_boundary_report,
    make_backdated_report,
)


# ---------------------------------------------------------------------------
# Client factory helper
# ---------------------------------------------------------------------------

def _client(report: dict) -> TestClient:
    store = ReadinessStore()
    store.load_from_dict(report)
    return TestClient(create_app(store))


# ---------------------------------------------------------------------------
# TEST 1: Fleet endpoint with all-pass fleet
# ---------------------------------------------------------------------------

class TestFleetAllPass:
    def test_fleet_verdict_pass(self):
        r = _client(make_all_pass_report()).get("/fleet/readiness")
        assert r.status_code == 200
        assert r.json()["fleet_verdict"] == "PASS"

    def test_all_validators_passing(self):
        data = _client(make_all_pass_report()).get("/fleet/readiness").json()
        assert data["total_validators"] == 5
        assert data["passing_count"] == 5
        assert data["failing_count"] == 0

    def test_healthy_fraction_one(self):
        data = _client(make_all_pass_report()).get("/fleet/readiness").json()
        assert data["healthy_fraction"] == 1.0
        assert data["min_healthy_fraction_required"] == pytest.approx(0.80)

    def test_operator_diversity_passes(self):
        data = _client(make_all_pass_report()).get("/fleet/readiness").json()
        # Two distinct operators in all-pass fixture (op-A, op-B)
        assert data["distinct_operators"] == 2
        assert data["min_distinct_operators_required"] == 2
        assert data["operator_diversity_passed"] is True

    def test_all_required_fields_present(self):
        data = _client(make_all_pass_report()).get("/fleet/readiness").json()
        required = {
            "fleet_verdict", "total_validators", "passing_count", "failing_count",
            "healthy_fraction", "min_healthy_fraction_required",
            "distinct_operators", "min_distinct_operators_required",
            "operator_diversity_passed", "audit_timestamp",
            "report_age_seconds", "report_fresh",
        }
        assert required.issubset(data.keys())


# ---------------------------------------------------------------------------
# TEST 2: Fleet endpoint with mixed pass/fail
# ---------------------------------------------------------------------------

class TestFleetMixed:
    def test_fleet_verdict_fail(self):
        data = _client(make_mixed_report()).get("/fleet/readiness").json()
        assert data["fleet_verdict"] == "FAIL"

    def test_correct_counts(self):
        data = _client(make_mixed_report()).get("/fleet/readiness").json()
        assert data["total_validators"] == 5
        assert data["passing_count"] == 3
        assert data["failing_count"] == 2

    def test_healthy_fraction_below_threshold(self):
        data = _client(make_mixed_report()).get("/fleet/readiness").json()
        # 3/5 = 0.60 < 0.80
        assert data["healthy_fraction"] == pytest.approx(0.60, abs=0.001)


# ---------------------------------------------------------------------------
# TEST 3: Fleet endpoint with empty fleet
# ---------------------------------------------------------------------------

class TestFleetEmpty:
    def test_empty_fleet_verdict_fail(self):
        data = _client(make_empty_fleet_report()).get("/fleet/readiness").json()
        assert data["fleet_verdict"] == "FAIL"

    def test_empty_fleet_zero_counts(self):
        data = _client(make_empty_fleet_report()).get("/fleet/readiness").json()
        assert data["total_validators"] == 0
        assert data["passing_count"] == 0
        assert data["failing_count"] == 0

    def test_empty_fleet_fraction_zero(self):
        data = _client(make_empty_fleet_report()).get("/fleet/readiness").json()
        assert data["healthy_fraction"] == 0.0


# ---------------------------------------------------------------------------
# TEST 4: Per-validator endpoint for passing validator
# ---------------------------------------------------------------------------

class TestValidatorPass:
    def test_passing_validator_overall_passed(self):
        r = _client(make_all_pass_report()).get("/fleet/readiness/rAlpha1")
        assert r.status_code == 200
        assert r.json()["overall_passed"] is True

    def test_passing_validator_six_dimensions(self):
        data = _client(make_all_pass_report()).get("/fleet/readiness/rAlpha1").json()
        dim_names = {d["dimension"] for d in data["dimensions"]}
        # Real audit engine produces exactly these six dimension names
        assert dim_names == {"integrity", "liveness", "latency", "ceremony", "resource", "staleness"}

    def test_passing_validator_all_dimensions_pass(self):
        data = _client(make_all_pass_report()).get("/fleet/readiness/rAlpha1").json()
        for d in data["dimensions"]:
            assert d["passed"] is True, f"Expected {d['dimension']} to pass"

    def test_passing_validator_composite_score_one(self):
        data = _client(make_all_pass_report()).get("/fleet/readiness/rAlpha1").json()
        assert data["composite_score"] == pytest.approx(1.0)

    def test_passing_validator_operator_id_present(self):
        data = _client(make_all_pass_report()).get("/fleet/readiness/rAlpha1").json()
        assert data["operator_id"] == "op-A"


# ---------------------------------------------------------------------------
# TEST 5: Per-validator for integrity-failed validator (composite floored to 0)
# ---------------------------------------------------------------------------

class TestValidatorIntegrityFailed:
    def test_integrity_fail_overall_not_passed(self):
        r = _client(make_integrity_failed_report()).get("/fleet/readiness/rIntegrityFail1")
        assert r.status_code == 200
        assert r.json()["overall_passed"] is False

    def test_composite_score_floored_to_zero(self):
        data = _client(make_integrity_failed_report()).get("/fleet/readiness/rIntegrityFail1").json()
        # M5 2.1: NODE_INTEGRITY fail floors composite to 0.0
        assert data["composite_score"] == 0.0

    def test_integrity_dimension_not_passed(self):
        data = _client(make_integrity_failed_report()).get("/fleet/readiness/rIntegrityFail1").json()
        integrity = next(d for d in data["dimensions"] if d["dimension"] == "integrity")
        assert integrity["passed"] is False
        assert integrity["score"] == 0.0

    def test_integrity_fail_short_circuits_remaining_dimensions(self):
        data = _client(make_integrity_failed_report()).get("/fleet/readiness/rIntegrityFail1").json()
        # Audit engine short-circuits on integrity fail: only integrity dimension present
        assert len(data["dimensions"]) == 1
        assert data["dimensions"][0]["dimension"] == "integrity"


# ---------------------------------------------------------------------------
# TEST 6: Per-validator for stale heartbeat
# ---------------------------------------------------------------------------

class TestValidatorStaleHeartbeat:
    def test_stale_validator_overall_not_passed(self):
        r = _client(make_stale_heartbeat_report()).get("/fleet/readiness/rStale1")
        assert r.status_code == 200
        assert r.json()["overall_passed"] is False

    def test_liveness_dimension_fails_on_stale_heartbeat(self):
        data = _client(make_stale_heartbeat_report()).get("/fleet/readiness/rStale1").json()
        liveness = next(d for d in data["dimensions"] if d["dimension"] == "liveness")
        # heartbeat_age=120s > 90s OCP gap trigger (M5 A.1)
        assert liveness["passed"] is False

    def test_staleness_dimension_fails_on_offline_band(self):
        data = _client(make_stale_heartbeat_report()).get("/fleet/readiness/rStale1").json()
        staleness = next(d for d in data["dimensions"] if d["dimension"] == "staleness")
        # freshness_age=120s > 90s -> NODE_FRESHNESS multiplier=0.0, OFFLINE band (M5 3.1)
        assert staleness["passed"] is False

    def test_stale_detail_references_freshness_band(self):
        data = _client(make_stale_heartbeat_report()).get("/fleet/readiness/rStale1").json()
        staleness = next(d for d in data["dimensions"] if d["dimension"] == "staleness")
        # Audit engine detail string names the OFFLINE band explicitly
        assert "OFFLINE" in staleness["detail"]


# ---------------------------------------------------------------------------
# TEST 7: 404 on unknown wallet_address
# ---------------------------------------------------------------------------

class TestUnknownValidator:
    def test_unknown_wallet_returns_404(self):
        r = _client(make_all_pass_report()).get("/fleet/readiness/rGhost999")
        assert r.status_code == 404

    def test_404_detail_includes_wallet_address(self):
        r = _client(make_all_pass_report()).get("/fleet/readiness/rGhost999")
        assert "rGhost999" in r.json()["detail"]

    def test_empty_fleet_any_wallet_is_404(self):
        r = _client(make_empty_fleet_report()).get("/fleet/readiness/rAlpha1")
        assert r.status_code == 404


# ---------------------------------------------------------------------------
# TEST 8: Malformed JSON ingestion rejection
# ---------------------------------------------------------------------------

class TestMalformedIngestion:
    def test_missing_required_field_raises_value_error(self):
        store = ReadinessStore()
        # fleet_verdict missing
        with pytest.raises(ValueError, match="missing required fields"):
            store.load_from_dict({
                "total_validators": 0,
                "passing_count": 0,
                "failing_count": 0,
                "healthy_fraction": 0.0,
                "min_healthy_fraction_required": 0.8,
                "distinct_operators": 0,
                "min_distinct_operators_required": 2,
                "operator_diversity_passed": False,
                "audit_timestamp": time.time(),
                "validators": [],
            })

    def test_invalid_fleet_verdict_raises_value_error(self):
        store = ReadinessStore()
        bad = make_all_pass_report()
        bad["fleet_verdict"] = "UNKNOWN"
        with pytest.raises(ValueError, match="fleet_verdict"):
            store.load_from_dict(bad)

    def test_invalid_json_string_raises_value_error(self):
        store = ReadinessStore()
        with pytest.raises(ValueError, match="Invalid JSON"):
            store.load_from_json_string("{ not valid json !!!")

    def test_ingest_endpoint_returns_422_on_bad_schema(self):
        app = create_app()
        client = TestClient(app)
        r = client.post("/ingest", json={"garbage": True})
        assert r.status_code == 422

    def test_validators_not_array_raises_value_error(self):
        store = ReadinessStore()
        bad = make_all_pass_report()
        bad["validators"] = "not-a-list"
        with pytest.raises(ValueError, match="must be a JSON array"):
            store.load_from_dict(bad)


# ---------------------------------------------------------------------------
# TEST 9: Min-healthy-fraction threshold correctly reflected in fleet verdict
# ---------------------------------------------------------------------------

class TestMinHealthyFraction:
    def test_exactly_80_percent_passes(self):
        # 8 of 10 = 0.80 exactly, two operators -> should PASS both gates
        report = make_threshold_boundary_report(passing_count=8, total_count=10)
        data = _client(report).get("/fleet/readiness").json()
        assert data["healthy_fraction"] == pytest.approx(0.80, abs=0.001)
        assert data["fleet_verdict"] == "PASS"

    def test_below_80_percent_fails(self):
        # 7 of 10 = 0.70 < 0.80 -> FAIL
        report = make_threshold_boundary_report(passing_count=7, total_count=10)
        data = _client(report).get("/fleet/readiness").json()
        assert data["healthy_fraction"] == pytest.approx(0.70, abs=0.001)
        assert data["fleet_verdict"] == "FAIL"

    def test_operator_diversity_gate_independently_fails_fleet(self):
        # All validators healthy, but only one operator -> diversity gate fails fleet
        report = make_single_operator_report()
        data = _client(report).get("/fleet/readiness").json()
        assert data["healthy_fraction"] == 1.0
        assert data["operator_diversity_passed"] is False
        assert data["fleet_verdict"] == "FAIL"


# ---------------------------------------------------------------------------
# TEST 10: Timestamp freshness validation
# ---------------------------------------------------------------------------

class TestTimestampFreshness:
    def test_fresh_report_flagged_fresh(self):
        # Report produced right now: must be fresh
        data = _client(make_all_pass_report()).get("/fleet/readiness").json()
        assert data["report_fresh"] is True
        assert data["report_age_seconds"] < REPORT_FRESHNESS_WINDOW_SECONDS

    def test_stale_report_flagged_not_fresh(self):
        # Backdate audit_timestamp by 10 minutes
        report = make_backdated_report(age_seconds=600)
        data = _client(report).get("/fleet/readiness").json()
        assert data["report_fresh"] is False
        assert data["report_age_seconds"] >= REPORT_FRESHNESS_WINDOW_SECONDS

    def test_audit_timestamp_is_numeric(self):
        data = _client(make_all_pass_report()).get("/fleet/readiness").json()
        assert isinstance(data["audit_timestamp"], (int, float))
        assert data["audit_timestamp"] > 0


# ---------------------------------------------------------------------------
# Additional: 503 on uninitialized store
# ---------------------------------------------------------------------------

class TestUninitializedStore:
    def test_fleet_endpoint_503_before_ingest(self):
        app = create_app()
        r = TestClient(app).get("/fleet/readiness")
        assert r.status_code == 503

    def test_validator_endpoint_503_before_ingest(self):
        app = create_app()
        r = TestClient(app).get("/fleet/readiness/rAlpha1")
        assert r.status_code == 503


# ---------------------------------------------------------------------------
# Additional: Staleness metadata explicitly parsed on per-validator endpoint
# ---------------------------------------------------------------------------

class TestStalenessMetadata:
    def test_fresh_validator_has_freshness_age(self):
        data = _client(make_all_pass_report()).get("/fleet/readiness/rAlpha1").json()
        # freshness_age_seconds parsed from NODE_FRESHNESS detail string
        assert data["freshness_age_seconds"] == pytest.approx(45.0, abs=1.0)

    def test_fresh_validator_freshness_band_is_fresh(self):
        data = _client(make_all_pass_report()).get("/fleet/readiness/rAlpha1").json()
        assert data["freshness_band"] == "FRESH"

    def test_stale_validator_freshness_band_is_offline(self):
        # freshness_age=120s > 90s -> OFFLINE band (M5 3.1 multiplier=0.0)
        data = _client(make_stale_heartbeat_report()).get("/fleet/readiness/rStale1").json()
        assert data["freshness_band"] == "OFFLINE"
        assert data["freshness_age_seconds"] == pytest.approx(120.0, abs=1.0)

    def test_integrity_failed_validator_no_staleness_fields(self):
        # Integrity failure short-circuits evaluation before staleness dimension
        data = _client(make_integrity_failed_report()).get("/fleet/readiness/rIntegrityFail1").json()
        assert data["freshness_age_seconds"] is None
        assert data["freshness_band"] is None
