"""Live in-process scoring for the raw-ish ingestion endpoints.

Moves the live boundary from *scored assessments* to *unscored inputs*: the
server runs the existing models in-process, produces a validated
``RiskAssessment``, and feeds the same ``CaseIngestionService`` used by
``POST /assessments`` (so decisioning and case storage are reused unchanged).
Each request produces one independent, single-domain case — no cross-domain
correlation.

Honesty boundary: model INFERENCE is live here. Raw log -> feature engineering
(CERT 30-day baselines, PaySim trailing-window features) remains an offline batch
stage. Inputs are prepared feature rows/windows, not raw logs.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from backend.app.core.case_ingestion import AssessmentBatchEnvelope, CaseIngestionService
from backend.app.shared.assessment_schema import RiskAssessmentTransport
from backend.app.shared.entities import RiskAssessment
from backend.app.shared.entity_mapping import resolve_entity


class SOCEventContext(BaseModel):
    """Identifiers an agent may use for enrichment; these are not ML features."""

    model_config = ConfigDict(extra="forbid")

    data_source: str | None = None
    transaction_id: str | None = None
    session_id: str | None = None
    asset_id: str | None = None
    origin_account_id: str | None = None
    destination_account_id: str | None = None
    source_ip: str | None = None
    device_id: str | None = None
    geo: str | None = None
    channel: str | None = None
    indicators: list[str] = Field(default_factory=list, max_length=20)
    logs: list[dict[str, Any]] = Field(
        default_factory=list,
        max_length=100,
        description="raw analyst-visible activity or transaction log entries; never model features",
    )


class TransactionIngestRequest(BaseModel):
    """One prepared transaction feature row to score live."""

    model_config = ConfigDict(extra="forbid")

    type: str = Field(min_length=1, description="raw transaction type; eligibility is declared by the loaded model metadata")
    entity_id: str | None = None
    name_orig: str | None = Field(default=None, description="PaySim origin account, resolved via the entity mapping when entity_id is absent")
    data_source: str | None = Field(default=None, min_length=1, description="optional dataset override; defaults to the loaded model metadata")
    event_time: datetime | None = None
    step: int | None = None
    features: dict[str, float] = Field(default_factory=dict, description="feature columns declared by the loaded fraud model metadata")
    context: SOCEventContext = Field(default_factory=SOCEventContext)


class BehavioralWindowIngestRequest(BaseModel):
    """One prepared CERT behavioral window to score live."""

    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1)
    entity_id: str | None = None
    window_start: datetime | None = None
    window_end: datetime | None = None
    event_time: datetime | None = None
    features: dict[str, float] = Field(default_factory=dict, description="the CERT model feature columns")
    context: SOCEventContext = Field(default_factory=SOCEventContext)


class _TransactionScorer(Protocol):
    def score_row(self, row: Any, entity_id: str | None = ..., top_k: int = ...) -> RiskAssessment | None: ...


class _BehavioralScorer(Protocol):
    def score_window(self, window: Any, entity_id: str | None = ...) -> RiskAssessment | None: ...


class _AnalystPipeline(Protocol):
    def analyze(self, assessment: RiskAssessment, event_context: dict[str, Any] | None = ...) -> Any: ...


def _resolve_entity(explicit: str | None, raw_id: str | None, source: str) -> str | None:
    """Prefer an explicit canonical id; else resolve via the mapping; else None."""
    if explicit:
        return explicit
    if raw_id:
        try:
            return resolve_entity(raw_id, source)
        except ValueError:
            return None
    return None


def _ingest(assessment: RiskAssessment, ingestion_service: CaseIngestionService) -> dict[str, Any]:
    transport = RiskAssessmentTransport.from_entity(assessment)
    envelope = AssessmentBatchEnvelope(
        assessments=[transport.model_dump(mode="json")],
    )
    result = ingestion_service.ingest_envelope(envelope)
    return {
        "score": round(assessment.score, 6),
        "assessment_id": assessment.assessment_id,
        "entity_id": assessment.entity_id,
        "domain": assessment.domain,
        "agent_analysis": (
            transport.agent_analysis.model_dump(mode="json")
            if transport.agent_analysis is not None else None
        ),
        **result.as_dict(),
    }


def score_and_ingest_transaction(
    scorer: _TransactionScorer,
    ingestion_service: CaseIngestionService,
    req: TransactionIngestRequest,
    analyst_pipeline: _AnalystPipeline | None = None,
) -> dict[str, Any]:
    data_source = req.data_source or str(getattr(scorer, "source", "paysim"))
    entity_id = _resolve_entity(req.entity_id, req.name_orig, data_source)
    row: dict[str, Any] = dict(req.features)
    row["type"] = req.type
    row["data_source"] = data_source
    if req.event_time is not None:
        row["event_time"] = req.event_time
    if req.step is not None:
        row["step"] = req.step
    assessment = scorer.score_row(row, entity_id=entity_id)
    if assessment is None:
        return {"scored": False, "reason": "transaction is not eligible for the loaded fraud model"}
    context = req.context.model_dump(exclude_none=True)
    context.update({
        "data_source": data_source,
        "origin_account_id": context.get("origin_account_id") or req.name_orig,
    })
    assessment.event_context = context
    if analyst_pipeline is not None:
        assessment.agent_analysis = analyst_pipeline.analyze(assessment, context)
    return {"scored": True, **_ingest(assessment, ingestion_service)}


def score_and_ingest_behavioral(
    scorer: _BehavioralScorer,
    ingestion_service: CaseIngestionService,
    req: BehavioralWindowIngestRequest,
    analyst_pipeline: _AnalystPipeline | None = None,
) -> dict[str, Any]:
    entity_id = _resolve_entity(req.entity_id, req.user_id, "cert")
    window: dict[str, Any] = dict(req.features)
    window["user_id"] = req.user_id
    window["window_start"] = req.window_start
    window["window_end"] = req.window_end
    window["event_time"] = req.event_time
    assessment = scorer.score_window(window, entity_id=entity_id)
    if assessment is None:
        return {"alerted": False, "reason": "calibrated risk below alert threshold"}
    context = req.context.model_dump(exclude_none=True)
    context["cert_user_id"] = req.user_id
    assessment.event_context = context
    if analyst_pipeline is not None:
        assessment.agent_analysis = analyst_pipeline.analyze(assessment, context)
    return {"alerted": True, **_ingest(assessment, ingestion_service)}
