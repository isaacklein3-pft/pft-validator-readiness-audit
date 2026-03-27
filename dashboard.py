"""
Validator Fleet Operational Readiness Audit Dashboard Module
Post Fiat Network -- Superstructure Validator Platform

Ingests FleetReadinessReport JSON produced by FleetReadinessAuditor
(fleet_readiness_audit.py, rewarded at 8,500 PFT) and serves two
read-only FastAPI endpoints:

  GET /fleet/readiness
      Fleet-level verdict, pass/fail counts, distinct operator count,
      operator diversity status, healthy fraction, and audit timestamp.

  GET /fleet/readiness/{wallet_address}
      Per-validator six-dimension scores (integrity, liveness, latency,
      ceremony, resource, staleness) with pass/fail per dimension and
      composite score. 404 on unknown wallet_address.

Schema contract
---------------
The ingestion layer accepts the exact JSON produced by
FleetReadinessReport.to_dict() / to_json(). Field names, dimension
names, and identifiers are taken verbatim from fleet_readiness_audit.py.

Telemetry signal references
----------------------------
NODE_HEARTBEAT          heartbeat_age_seconds     gap trigger at 90s (M5 A.1)
NODE_INTEGRITY          integrity_pass            any fail floors composite to 0 (M5 2.1)
NODE_LATENCY_P95        latency_p95_ms            critical above 400ms (M5 2.1, M3 CRS)
NODE_CEREMONY_SUCCESS   ceremony_success_rate     critical below 0.95 (M5 2.1)
NODE_SLOT_PARTICIPATION slot_participation_rate   critical below 0.90 (M5 2.1)
NODE_RESOURCE           resource_utilization_pct  CPU healthy below 80% (M5 2.1)
NODE_FRESHNESS          freshness_age_seconds     1.0 below 60s; 0.5 at 60-90s; 0.0 above 90s (M5 3.1)

Operator diversity gate
-----------------------
Fleet PASS requires BOTH:
  - healthy_fraction >= min_healthy_fraction_required (default 0.80, M5 Val Ops)
  - distinct_operators >= min_distinct_operators_required (default 2, M3/M5 OCP minimum)
"""

import json
import time
import logging
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

logger = logging.getLogger("readiness_dashboard")

# Report freshness window for operator display.
# Conservative 5-minute ceiling; NODE_FRESHNESS offline threshold is 90s (M5 3.1).
REPORT_FRESHNESS_WINDOW_SECONDS = 300.0


# ---------------------------------------------------------------------------
# Pydantic models -- mirror FleetReadinessReport.to_dict() output exactly
# ---------------------------------------------------------------------------

class DimensionResult(BaseModel):
    dimension: str    # integrity | liveness | latency | ceremony | resource | staleness
    passed: bool
    score: float      # 1.0 = pass, 0.0 = fail; integrity fail floors validator to 0
    detail: str       # sourced from audit engine dimension detail string


class ValidatorDetail(BaseModel):
    wallet_address: str    # XRP-format identifier (e.g. rAlpha1); primary key
    operator_id: str       # operator running this validator (e.g. op-A)
    overall_passed: bool
    composite_score: float  # 0.0 if integrity fails; else mean of dimension scores
    dimensions: list[DimensionResult]
    # Staleness metadata parsed from NODE_FRESHNESS staleness dimension detail.
    # freshness_age_seconds: age of last payload in seconds at audit time.
    # freshness_band: FRESH | STALE | OFFLINE (M5 3.1 three-band multiplier).
    freshness_age_seconds: Optional[float] = None
    freshness_band: Optional[str] = None


class FleetSummaryResponse(BaseModel):
    fleet_verdict: str                    # PASS | FAIL
    total_validators: int
    passing_count: int
    failing_count: int
    healthy_fraction: float
    min_healthy_fraction_required: float  # default 0.80
    distinct_operators: int
    min_distinct_operators_required: int  # default 2 (M3/M5 OCP minimum)
    operator_diversity_passed: bool
    audit_timestamp: float
    report_age_seconds: float
    report_fresh: bool


# ---------------------------------------------------------------------------
# In-memory store
# ---------------------------------------------------------------------------

class ReadinessStore:
    """
    In-memory store populated from FleetReadinessReport JSON output.

    Holds the last successfully ingested report. Both endpoints return 503
    before any report has been loaded, distinguishing an uninitialized
    dashboard from a validator not found in the report (404).
    """

    def __init__(self) -> None:
        self._raw: Optional[dict[str, Any]] = None
        self._by_wallet: dict[str, ValidatorDetail] = {}

    def load_from_dict(self, raw: dict[str, Any]) -> None:
        """
        Validate and ingest a FleetReadinessReport dict.
        Field names match FleetReadinessReport.to_dict() exactly.
        Raises ValueError with a descriptive message on schema mismatch.
        """
        if not isinstance(raw, dict):
            raise ValueError("Report must be a JSON object")

        required = {
            "fleet_verdict",
            "total_validators",
            "passing_count",
            "failing_count",
            "healthy_fraction",
            "min_healthy_fraction_required",
            "distinct_operators",
            "min_distinct_operators_required",
            "operator_diversity_passed",
            "audit_timestamp",
            "validators",
        }
        missing = required - raw.keys()
        if missing:
            raise ValueError(f"Report missing required fields: {sorted(missing)}")

        if raw["fleet_verdict"] not in ("PASS", "FAIL"):
            raise ValueError(
                f"fleet_verdict must be 'PASS' or 'FAIL', got {raw['fleet_verdict']!r}"
            )

        if not isinstance(raw["validators"], list):
            raise ValueError("'validators' must be a JSON array")

        index: dict[str, ValidatorDetail] = {}
        for i, v in enumerate(raw["validators"]):
            if not isinstance(v, dict):
                raise ValueError(f"validators[{i}] is not a dict")
            try:
                detail = ValidatorDetail(**v)
            except Exception as exc:
                raise ValueError(f"validators[{i}] failed validation: {exc}") from exc
            # Parse staleness metadata from NODE_FRESHNESS dimension detail string.
            # Detail format: "NODE_FRESHNESS age 45.0s -> FRESH (within 60s) ..."
            # Surfaces freshness_age_seconds and freshness_band as explicit fields
            # so callers do not need to parse the detail string themselves.
            for dim in detail.dimensions:
                if dim.dimension == "staleness":
                    try:
                        age_part = dim.detail.split("age ")[1].split("s ")[0]
                        detail.freshness_age_seconds = float(age_part)
                    except (IndexError, ValueError):
                        pass
                    try:
                        band_segment = dim.detail.split("-> ")[1]
                        band_word = band_segment.split(" ")[0]
                        if band_word in ("FRESH", "STALE", "OFFLINE"):
                            detail.freshness_band = band_word
                    except (IndexError, ValueError):
                        pass
                    break

            index[detail.wallet_address] = detail

        self._raw = raw
        self._by_wallet = index
        logger.info(
            "Audit report ingested: fleet_verdict=%s validators=%d distinct_operators=%d",
            raw["fleet_verdict"],
            raw["total_validators"],
            raw["distinct_operators"],
        )

    def load_from_json_string(self, json_str: str) -> None:
        """Parse a JSON string and ingest as a FleetReadinessReport."""
        try:
            raw = json.loads(json_str)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON: {exc}") from exc
        self.load_from_dict(raw)

    def _require_report(self) -> dict[str, Any]:
        if self._raw is None:
            raise HTTPException(
                status_code=503,
                detail=(
                    "No audit report loaded. "
                    "Run FleetReadinessAuditor and POST the result to /ingest."
                ),
            )
        return self._raw

    def fleet_summary(self) -> FleetSummaryResponse:
        raw = self._require_report()
        age = time.time() - raw["audit_timestamp"]
        return FleetSummaryResponse(
            fleet_verdict=raw["fleet_verdict"],
            total_validators=raw["total_validators"],
            passing_count=raw["passing_count"],
            failing_count=raw["failing_count"],
            healthy_fraction=raw["healthy_fraction"],
            min_healthy_fraction_required=raw["min_healthy_fraction_required"],
            distinct_operators=raw["distinct_operators"],
            min_distinct_operators_required=raw["min_distinct_operators_required"],
            operator_diversity_passed=raw["operator_diversity_passed"],
            audit_timestamp=raw["audit_timestamp"],
            report_age_seconds=round(age, 2),
            report_fresh=age <= REPORT_FRESHNESS_WINDOW_SECONDS,
        )

    def get_validator(self, wallet_address: str) -> ValidatorDetail:
        self._require_report()
        detail = self._by_wallet.get(wallet_address)
        if detail is None:
            raise HTTPException(
                status_code=404,
                detail=f"Validator '{wallet_address}' not found in current audit report",
            )
        return detail


# ---------------------------------------------------------------------------
# FastAPI application factory
# ---------------------------------------------------------------------------

def create_app(store: Optional[ReadinessStore] = None) -> FastAPI:
    """
    Return the FastAPI application.
    Accepts an optional pre-populated ReadinessStore for test injection.
    """
    if store is None:
        store = ReadinessStore()

    app = FastAPI(
        title="Validator Fleet Operational Readiness Dashboard",
        description=(
            "Ingests FleetReadinessReport JSON from the Post Fiat audit engine "
            "and exposes fleet readiness summaries and per-validator dimension "
            "detail for operator and network participant consumption."
        ),
        version="1.0.0",
    )

    app.state.store = store

    @app.post("/ingest", summary="Ingest FleetReadinessReport JSON")
    async def ingest(payload: dict[str, Any]) -> dict[str, Any]:
        """
        Load a FleetReadinessReport JSON object into the in-memory store.
        Expects the exact output of FleetReadinessReport.to_dict().
        Returns 422 on schema mismatch.
        """
        try:
            store.load_from_dict(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        raw = store._raw
        return {
            "status": "ok",
            "fleet_verdict": raw["fleet_verdict"],
            "total_validators": raw["total_validators"],
            "distinct_operators": raw["distinct_operators"],
        }

    @app.get(
        "/fleet/readiness",
        response_model=FleetSummaryResponse,
        summary="Fleet-level readiness verdict",
    )
    async def fleet_readiness() -> FleetSummaryResponse:
        """
        Aggregate pass/fail counts, healthy fraction, distinct operator count,
        operator diversity status, fleet verdict, and audit timestamp.

        fleet_verdict is PASS only when BOTH gates pass:
          - healthy_fraction >= min_healthy_fraction_required (default 0.80)
          - distinct_operators >= min_distinct_operators_required (default 2)

        This mirrors the two-gate logic in FleetReadinessAuditor.audit().
        """
        return store.fleet_summary()

    @app.get(
        "/fleet/readiness/{wallet_address}",
        response_model=ValidatorDetail,
        summary="Per-validator readiness detail",
    )
    async def validator_readiness(wallet_address: str) -> ValidatorDetail:
        """
        Six-dimension scores (integrity, liveness, latency, ceremony,
        resource, staleness) with pass/fail per dimension, composite score,
        and audit engine detail string for the requested validator.

        Keyed by wallet_address (XRP-format, e.g. rAlpha1).
        Returns 404 if wallet_address is not in the current audit report.
        """
        return store.get_validator(wallet_address)

    return app


# ---------------------------------------------------------------------------
# Module-level app instance for uvicorn
# ---------------------------------------------------------------------------

app = create_app()
