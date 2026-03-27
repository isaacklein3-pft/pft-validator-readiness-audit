"""
Test fixtures for the Validator Fleet Readiness Dashboard.

Uses FleetReadinessAuditor directly from fleet_readiness_audit.py so every
fixture is produced by the real audit engine rather than hand-crafted JSON.
Wallet addresses use the XRP-style identifiers from the audit engine demo.
Operator IDs follow the op-A / op-B convention from the same source.
"""

import sys
import time
from pathlib import Path

# Make the uploaded audit engine importable
sys.path.insert(0, "/mnt/user-data/uploads")

from fleet_readiness_audit import (
    AuditConfig,
    FleetReadinessAuditor,
    FleetReadinessReport,
    TelemetrySnapshot,
    SIGNAL_HEARTBEAT,
    SIGNAL_LATENCY_P95,
    SIGNAL_CEREMONY_SUCCESS,
    SIGNAL_SLOT_PARTICIPATION,
    SIGNAL_RESOURCE,
    SIGNAL_INTEGRITY,
    SIGNAL_FRESHNESS,
)


# ---------------------------------------------------------------------------
# Shared manifest builder
# ---------------------------------------------------------------------------

def _manifest_entry(
    wallet_address: str,
    operator_id: str,
    region: str = "us-east-1",
) -> dict:
    return {
        "wallet_address": wallet_address,
        "software_version": "2.1.0",
        "operator_id": operator_id,
        "expected_telemetry_channels": [
            SIGNAL_HEARTBEAT,
            SIGNAL_LATENCY_P95,
            SIGNAL_CEREMONY_SUCCESS,
            SIGNAL_SLOT_PARTICIPATION,
            SIGNAL_RESOURCE,
            SIGNAL_INTEGRITY,
            SIGNAL_FRESHNESS,
        ],
        "deployment_metadata": {
            "environment": "mainnet",
            "region": region,
            "deploy_timestamp": "2026-03-25T00:00:00Z",
        },
    }


def _healthy_telemetry(wallet_address: str) -> TelemetrySnapshot:
    """All dimensions within M5-anchored pass thresholds."""
    return TelemetrySnapshot(
        wallet_address=wallet_address,
        heartbeat_age_seconds=30.0,          # well below 90s gap trigger (M5 A.1)
        latency_p95_ms=180.0,                # below 400ms critical threshold (M5 2.1)
        ceremony_success_rate=0.98,          # above 0.95 critical minimum (M5 2.1)
        slot_participation_rate=0.97,        # above 0.90 critical minimum (M5 2.1)
        resource_utilization_pct=62.0,       # below 80% CPU ceiling (M5 2.1)
        integrity_pass=True,
        freshness_age_seconds=45.0,          # within 60s -> NODE_FRESHNESS multiplier=1.0 (M5 3.1)
    )


def _integrity_failed_telemetry(wallet_address: str) -> TelemetrySnapshot:
    """NODE_INTEGRITY=False. Audit engine floors composite_score to 0 and short-circuits."""
    return TelemetrySnapshot(
        wallet_address=wallet_address,
        heartbeat_age_seconds=30.0,
        latency_p95_ms=180.0,
        ceremony_success_rate=0.98,
        slot_participation_rate=0.97,
        resource_utilization_pct=62.0,
        integrity_pass=False,               # floors composite score to 0.0 (M5 2.1)
        freshness_age_seconds=45.0,
    )


def _stale_heartbeat_telemetry(wallet_address: str) -> TelemetrySnapshot:
    """
    Heartbeat age above 90s gap trigger (M5 A.1) and NODE_FRESHNESS
    age above 90s (multiplier=0.0, offline band per M5 3.1).
    """
    return TelemetrySnapshot(
        wallet_address=wallet_address,
        heartbeat_age_seconds=120.0,         # exceeds 90s OCP gap trigger (M5 A.1)
        latency_p95_ms=180.0,
        ceremony_success_rate=0.98,
        slot_participation_rate=0.97,
        resource_utilization_pct=62.0,
        integrity_pass=True,
        freshness_age_seconds=120.0,         # >90s -> multiplier=0.0, OFFLINE band (M5 3.1)
    )


def _liveness_failed_telemetry(wallet_address: str) -> TelemetrySnapshot:
    """Heartbeat age above 90s but freshness within threshold -- isolated liveness failure."""
    return TelemetrySnapshot(
        wallet_address=wallet_address,
        heartbeat_age_seconds=100.0,         # exceeds 90s gap trigger
        latency_p95_ms=180.0,
        ceremony_success_rate=0.98,
        slot_participation_rate=0.97,
        resource_utilization_pct=62.0,
        integrity_pass=True,
        freshness_age_seconds=45.0,
    )


# ---------------------------------------------------------------------------
# Fixture generators -- all produce real FleetReadinessReport output
# ---------------------------------------------------------------------------

def make_all_pass_report() -> dict:
    """
    Five validators, two distinct operators (op-A, op-B), all dimensions pass.
    Fleet verdict: PASS (fraction=1.0 >= 0.80, distinct_operators=2 >= 2).
    """
    manifest = [
        _manifest_entry("rAlpha1", "op-A", "us-east-1"),
        _manifest_entry("rBeta2",  "op-B", "eu-west-1"),
        _manifest_entry("rGamma3", "op-A", "us-west-2"),
        _manifest_entry("rDelta4", "op-B", "ap-southeast-1"),
        _manifest_entry("rEpsilon5", "op-A", "eu-central-1"),
    ]
    telemetry = {
        "rAlpha1":   _healthy_telemetry("rAlpha1"),
        "rBeta2":    _healthy_telemetry("rBeta2"),
        "rGamma3":   _healthy_telemetry("rGamma3"),
        "rDelta4":   _healthy_telemetry("rDelta4"),
        "rEpsilon5": _healthy_telemetry("rEpsilon5"),
    }
    auditor = FleetReadinessAuditor()
    return auditor.audit(manifest, telemetry).to_dict()


def make_mixed_report() -> dict:
    """
    Five validators, two distinct operators. Three pass, two fail.
    healthy_fraction=0.60 < 0.80 -> fleet verdict: FAIL.
    """
    manifest = [
        _manifest_entry("rAlpha1", "op-A"),
        _manifest_entry("rBeta2",  "op-B"),
        _manifest_entry("rGamma3", "op-A"),
        _manifest_entry("rDelta4", "op-B"),
        _manifest_entry("rEpsilon5", "op-A"),
    ]
    telemetry = {
        "rAlpha1":   _healthy_telemetry("rAlpha1"),
        "rBeta2":    _healthy_telemetry("rBeta2"),
        "rGamma3":   _healthy_telemetry("rGamma3"),
        "rDelta4":   _integrity_failed_telemetry("rDelta4"),
        "rEpsilon5": _liveness_failed_telemetry("rEpsilon5"),
    }
    auditor = FleetReadinessAuditor()
    return auditor.audit(manifest, telemetry).to_dict()


def make_empty_fleet_report() -> dict:
    """Empty manifest. Fleet verdict: FAIL (no validators, fraction=0.0)."""
    auditor = FleetReadinessAuditor()
    return auditor.audit([], {}).to_dict()


def make_integrity_failed_report() -> dict:
    """
    Single validator with NODE_INTEGRITY=False.
    Audit engine: composite_score=0.0, short-circuits remaining dimensions.
    Fleet verdict: FAIL (fraction=0.0 < 0.80, operator_diversity=1 < 2).
    """
    manifest = [_manifest_entry("rIntegrityFail1", "op-A")]
    telemetry = {"rIntegrityFail1": _integrity_failed_telemetry("rIntegrityFail1")}
    auditor = FleetReadinessAuditor()
    return auditor.audit(manifest, telemetry).to_dict()


def make_stale_heartbeat_report() -> dict:
    """
    Single validator with heartbeat_age=120s (above 90s OCP gap trigger)
    and freshness_age=120s (above 90s -> NODE_FRESHNESS multiplier=0.0,
    OFFLINE band per M5 3.1). Liveness and staleness dimensions both fail.
    """
    manifest = [_manifest_entry("rStale1", "op-A")]
    telemetry = {"rStale1": _stale_heartbeat_telemetry("rStale1")}
    auditor = FleetReadinessAuditor()
    return auditor.audit(manifest, telemetry).to_dict()


def make_single_operator_report() -> dict:
    """
    Four healthy validators all under one operator.
    healthy_fraction=1.0 >= 0.80 but distinct_operators=1 < 2.
    Fleet verdict: FAIL (operator diversity gate fails).
    This tests the Sybil / operator diversity gate independently.
    """
    manifest = [
        _manifest_entry("rAlpha1", "op-A"),
        _manifest_entry("rBeta2",  "op-A"),
        _manifest_entry("rGamma3", "op-A"),
        _manifest_entry("rDelta4", "op-A"),
    ]
    telemetry = {
        "rAlpha1": _healthy_telemetry("rAlpha1"),
        "rBeta2":  _healthy_telemetry("rBeta2"),
        "rGamma3": _healthy_telemetry("rGamma3"),
        "rDelta4": _healthy_telemetry("rDelta4"),
    }
    auditor = FleetReadinessAuditor()
    return auditor.audit(manifest, telemetry).to_dict()


def make_threshold_boundary_report(passing_count: int, total_count: int) -> dict:
    """
    Parameterized report for testing healthy-fraction boundary conditions.
    Uses two distinct operators to isolate fraction from diversity gate.
    Validators rPass-001..N use healthy telemetry; rFail-001..M use
    liveness-failed telemetry.
    """
    manifest = []
    telemetry = {}
    for i in range(passing_count):
        addr = f"rPass{i+1:03d}"
        op = "op-A" if i % 2 == 0 else "op-B"
        manifest.append(_manifest_entry(addr, op))
        telemetry[addr] = _healthy_telemetry(addr)
    for i in range(total_count - passing_count):
        addr = f"rFail{i+1:03d}"
        op = "op-A" if i % 2 == 0 else "op-B"
        manifest.append(_manifest_entry(addr, op))
        telemetry[addr] = _liveness_failed_telemetry(addr)
    auditor = FleetReadinessAuditor()
    return auditor.audit(manifest, telemetry).to_dict()


def make_backdated_report(age_seconds: float) -> dict:
    """
    All-pass report with audit_timestamp backdated by age_seconds.
    Used for timestamp freshness tests.
    """
    report = make_all_pass_report()
    report["audit_timestamp"] = time.time() - age_seconds
    return report
