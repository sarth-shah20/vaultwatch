"""Tests for the dashboard API client (bound to the FastAPI app in-process)."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.core.case_store import CaseStore
from backend.app.main import create_app
from dashboard.client import CaseAPIClient, case_reasons, summarize

ROOT = Path(__file__).resolve().parents[2]


def _client() -> CaseAPIClient:
    app = create_app(case_store=CaseStore(":memory:"), seed=True, root=str(ROOT))
    # starlette's TestClient is a sync httpx.Client subclass -> drop-in for the client.
    return CaseAPIClient(http=TestClient(app))


def _case_id(client: CaseAPIClient, entity_id: str, domain: str) -> str:
    return next(item["case_id"] for item in client.list_cases(domain=domain) if item["entity_id"] == entity_id)


def test_list_and_get_cases() -> None:
    client = _client()
    cases = client.list_cases()
    assert len(cases) == 34  # 17 CERT + 17 PaySim, independent, no fusion
    detail = client.get_case(_case_id(client, "CERT:CET3786", "ps1_behavioral"))
    assert detail["entity_id"] == "CERT:CET3786"


def test_summarize_counts_decisions_and_domains() -> None:
    client = _client()
    summary = summarize(client.list_cases())
    assert summary["total"] == 34
    assert summary["by_domain"]["ps1_behavioral"] == 17
    assert summary["by_domain"]["ps2_transaction"] == 17


def test_case_reasons_come_from_its_own_assessment() -> None:
    client = _client()
    reasons = case_reasons(client.get_case(_case_id(client, "CERT:CET3786", "ps1_behavioral")))
    assert reasons and all("signal_name" in r for r in reasons)


def test_feedback_drives_lifecycle_and_suppression() -> None:
    client = _client()
    case_id = _case_id(client, "CERT:CET3786", "ps1_behavioral")
    resp = client.send_feedback(case_id, "dismiss", "confirmed benign")
    assert resp.status_code == 200 and resp.json()["status"] == "dismissed"
    assert "CERT:CET3786" in client.suppressions()
    # illegal repeat transition surfaces as a non-200 the UI can show
    assert client.send_feedback(case_id, "dismiss").status_code == 409
