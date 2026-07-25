"""VaultWatch API — PS1 (insider-threat) and PS2 (fraud) as independent systems.

No cross-domain correlation: each detection stands as its own Case, scoped to
its own domain, with its own access-control decision.
"""
from __future__ import annotations

import os
import secrets
from typing import Optional

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from backend.app.core.case_ingestion import (
    AssessmentBatchEnvelope, CaseIngestionService, build_demo_cases,
)
from backend.app.core.case_store import DEFAULT_DB, CaseStore
from backend.app.core.lifecycle import ACTION_TO_STATUS, InvalidTransition
from backend.app.core.live_scoring import (
    BehavioralWindowIngestRequest,
    TransactionIngestRequest,
    score_and_ingest_behavioral,
    score_and_ingest_transaction,
)
from backend.app.ps1_insider_threat.providers import PS1ProviderConfig
from backend.app.quantum_module.crypto_inventory.inventory import (
    DEFAULT_INVENTORY_PATH, build_report, load_inventory,
)


class FeedbackIn(BaseModel):
    action: str
    reason: Optional[str] = None
    analyst: str = "analyst"


def create_app(
    case_store: Optional[CaseStore] = None, seed: bool = True, root: str = ".",
    ingestion_api_key: str | None = None, fraud_scorer=None, cert_scorer=None,
) -> FastAPI:
    app = FastAPI(title="VaultWatch API", version="0.2.0")
    app.state.case_store = case_store or CaseStore(DEFAULT_DB)
    app.state.ingestion_service = CaseIngestionService(app.state.case_store)
    app.state.ingestion_api_key = ingestion_api_key if ingestion_api_key is not None else os.getenv("VAULTWATCH_INGESTION_API_KEY")
    app.state.ps1_provider_config = PS1ProviderConfig.from_env()
    # Live scorers are expensive to construct (model + SHAP explainer / joblib
    # bundle), so build once, lazily, on first ingest request. Tests inject tiny
    # models here, mirroring the case_store injection above.
    app.state.fraud_scorer = fraud_scorer
    app.state.cert_scorer = cert_scorer

    def require_ingestion_key(provided: str | None) -> None:
        configured_key = app.state.ingestion_api_key
        if not configured_key:
            raise HTTPException(status_code=503, detail="assessment ingestion API key is not configured")
        if not provided or not secrets.compare_digest(provided, configured_key):
            raise HTTPException(status_code=401, detail="invalid ingestion API key")

    def get_fraud_scorer():
        if app.state.fraud_scorer is None:
            from backend.app.ps2_correlation.fraud_detection import FraudScorer
            app.state.fraud_scorer = FraudScorer(root=root)
        return app.state.fraud_scorer

    def get_cert_scorer():
        if app.state.cert_scorer is None:
            from ml.models.cert_behavioral_scorer import CertBehavioralScorer
            app.state.cert_scorer = CertBehavioralScorer(root=root)
        return app.state.cert_scorer

    if seed:
        try:
            app.state.case_store.seed(build_demo_cases(root=root))
        except Exception as exc:
            app.state.seed_error = str(exc)

    @app.get("/providers")
    def providers() -> dict:
        config = app.state.ps1_provider_config
        return {"primary": config.primary, "shadow": config.shadow, "domain": "ps1_behavioral", "shadow_counts_as_corroboration": False}

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "cases": len(app.state.case_store.list_cases())}

    @app.post("/assessments")
    def post_assessments(envelope: AssessmentBatchEnvelope, x_ingestion_api_key: str | None = Header(default=None)) -> dict:
        require_ingestion_key(x_ingestion_api_key)
        try:
            return app.state.ingestion_service.ingest_envelope(envelope).as_dict()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.post("/ingest/transaction")
    def ingest_transaction(req: TransactionIngestRequest, x_ingestion_api_key: str | None = Header(default=None)) -> dict:
        """Score one prepared PaySim feature row live, then decide + store its own case."""
        require_ingestion_key(x_ingestion_api_key)
        try:
            return score_and_ingest_transaction(get_fraud_scorer(), app.state.ingestion_service, req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.post("/ingest/behavioral")
    def ingest_behavioral(req: BehavioralWindowIngestRequest, x_ingestion_api_key: str | None = Header(default=None)) -> dict:
        """Score one prepared CERT behavioral window live, then decide + store its own case."""
        require_ingestion_key(x_ingestion_api_key)
        try:
            return score_and_ingest_behavioral(get_cert_scorer(), app.state.ingestion_service, req)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/cases")
    def list_cases(domain: Optional[str] = None, status: Optional[str] = None, min_score: Optional[float] = None) -> dict:
        items = app.state.case_store.list_cases(domain=domain, status=status, min_score=min_score)
        return {"count": len(items), "cases": items}

    @app.get("/cases/{case_id}")
    def get_case(case_id: str) -> dict:
        try:
            return app.state.case_store.get_case(case_id)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"case '{case_id}' not found")

    @app.get("/cases/{case_id}/feedback")
    def case_feedback(case_id: str) -> dict:
        return {"feedback": app.state.case_store.feedback_log(case_id)}

    @app.post("/cases/{case_id}/feedback")
    def post_feedback(case_id: str, body: FeedbackIn) -> dict:
        if body.action.lower() not in ACTION_TO_STATUS:
            raise HTTPException(status_code=422, detail=f"action must be one of {sorted(ACTION_TO_STATUS)}")
        try:
            return app.state.case_store.record_feedback(case_id, body.action, body.reason, body.analyst)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"case '{case_id}' not found")
        except InvalidTransition as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.get("/suppressions")
    def suppressions() -> dict:
        return {"suppressed_entities": app.state.case_store.suppressed_entities()}

    @app.get("/demo/live-payloads")
    def demo_live_payloads() -> dict:
        """Serve the committed demo inputs for the live-injection walkthrough.

        These are the same fixtures scripts/demo_live_ingest.py posts. Served so
        the dashboard has one source of truth instead of its own stale copy.
        """
        import json
        from pathlib import Path

        root_path = Path(root)
        out: dict = {}
        for name, rel in (
            ("behavioral", "data/synthetic/live_demo_behavioral_window.json"),
            ("transaction", "data/synthetic/live_demo_transaction.json"),
        ):
            path = root_path / rel
            if not path.exists():
                raise HTTPException(status_code=404, detail=f"demo payload '{name}' not found")
            payload = json.loads(path.read_text(encoding="utf-8"))
            out[name] = {"label": payload.pop("_label", None), "payload": payload}
        return out

    @app.get("/quantum/report")
    def quantum_report() -> dict:
        from pathlib import Path
        inventory_path = Path(root) / DEFAULT_INVENTORY_PATH
        if not inventory_path.exists():
            raise HTTPException(status_code=404, detail="crypto inventory not found")
        return build_report(load_inventory(inventory_path))

    return app


app = create_app()
