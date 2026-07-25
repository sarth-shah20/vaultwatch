"""Transport-neutral case ingestion.

HTTP and Kafka both submit the same versioned batch envelope of scored
``RiskAssessment`` payloads. Each assessment becomes exactly one ``Case`` in
its own domain — no cross-domain windowing, no fusion. Transports only
authenticate/deserialize/acknowledge; this service owns validation,
idempotency, decisioning, and storage.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.app.core.case_store import CaseStore
from backend.app.core.decision import DEFAULT_DECISION_CONFIG, DecisionConfig, decide_access
from backend.app.shared.assessment_schema import SCHEMA_VERSION, RiskAssessmentTransport
from backend.app.shared.entities import Case, RiskAssessment

_DOMAIN_PREFIX = {"ps1_behavioral": "PS1", "ps2_transaction": "PS2"}


class AssessmentBatchEnvelope(BaseModel):
    """Versioned envelope; assessment payloads validate individually.

    Keeping assessments as raw objects permits partial success and an explicit
    rejected list instead of rejecting an entire batch at HTTP parsing time.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: str = SCHEMA_VERSION
    assessments: list[dict[str, Any]] = Field(min_length=1, max_length=1000)


@dataclass
class RejectedAssessment:
    index: int
    errors: list[dict[str, Any]]
    assessment_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"index": self.index, "assessment_id": self.assessment_id, "errors": self.errors}


@dataclass
class IngestionResult:
    accepted: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    rejected: list[RejectedAssessment] = field(default_factory=list)
    affected_case_ids: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "duplicate": self.duplicates,
            "rejected": [item.as_dict() for item in self.rejected],
            "affected_case_ids": self.affected_case_ids,
        }


def case_id_for(assessment: RiskAssessment) -> str:
    prefix = _DOMAIN_PREFIX.get(assessment.domain, "CASE")
    return f"{prefix}-{assessment.assessment_id}"


def build_case(assessment: RiskAssessment, config: DecisionConfig = DEFAULT_DECISION_CONFIG) -> Case:
    return Case(
        case_id=case_id_for(assessment), entity_id=assessment.entity_id, domain=assessment.domain,
        score=assessment.score, assessment=assessment, access_decision=decide_access(assessment.score, config),
    )


class CaseIngestionService:
    """Shared live-ingestion application service — one case per assessment."""

    def __init__(self, case_store: CaseStore, config: DecisionConfig = DEFAULT_DECISION_CONFIG) -> None:
        self.case_store = case_store
        self.config = config

    def ingest_envelope(self, envelope: AssessmentBatchEnvelope) -> IngestionResult:
        if envelope.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema_version {envelope.schema_version!r}; expected {SCHEMA_VERSION!r}")
        result = IngestionResult()
        affected: set[str] = set()
        for index, raw in enumerate(envelope.assessments):
            try:
                assessment = RiskAssessmentTransport.model_validate(raw).to_entity()
            except ValidationError as exc:
                result.rejected.append(RejectedAssessment(
                    index=index, assessment_id=raw.get("assessment_id"), errors=exc.errors(include_url=False, include_context=False),
                ))
                continue
            case = build_case(assessment, self.config)
            existing = None
            try:
                existing = self.case_store.get_case(case.case_id)
            except KeyError:
                pass
            self.case_store.upsert([case])
            if existing is None:
                result.accepted.append(assessment.assessment_id)
            else:
                result.duplicates.append(assessment.assessment_id)
            affected.add(case.case_id)
        result.affected_case_ids = sorted(affected)
        return result


def build_demo_cases(root: str = ".") -> list[Case]:
    """Score fixtures into independent per-domain cases — no merge step."""
    import json
    from pathlib import Path

    from backend.app.ps2_correlation.ps1_adapter import load_ps1_assessments

    root_path = Path(root)

    def load(rel_path: str) -> list[RiskAssessment]:
        path = root_path / rel_path
        if not path.exists():
            return []
        payload = json.loads(path.read_text(encoding="utf-8"))
        fields = set(RiskAssessmentTransport.model_fields)
        return [RiskAssessmentTransport.model_validate({key: value for key, value in item.items() if key in fields}).to_entity() for item in payload["assessments"]]

    cert = load("data/synthetic/cert_demo_assessments.json")
    ps1 = cert or load_ps1_assessments(root=root_path)
    ps2 = load("data/synthetic/ps2_demo_assessments.json")
    return [build_case(a) for a in [*ps1, *ps2]]
