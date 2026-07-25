"""Tests for the VaultWatch API (FastAPI) — PS1 and PS2 as independent systems."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.core.case_store import CaseStore
from backend.app.main import create_app

ROOT = Path(__file__).resolve().parents[2]


def _client() -> TestClient:
    app = create_app(case_store=CaseStore(":memory:"), seed=True, root=str(ROOT))
    return TestClient(app)


def _case_id(client: TestClient, entity_id: str, domain: str) -> str:
    items = client.get("/cases", params={"domain": domain}).json()["cases"]
    return next(item["case_id"] for item in items if item["entity_id"] == entity_id)


def test_health_and_seeded_cases() -> None:
    client = _client()
    health = client.get("/health").json()
    assert health["status"] == "ok"
    assert health["cases"] == 34  # 17 CERT + 17 PaySim, independent, no fusion

    listing = client.get("/cases").json()
    assert listing["count"] == 34
    ps1_listing = client.get("/cases", params={"domain": "ps1_behavioral"}).json()
    ps2_listing = client.get("/cases", params={"domain": "ps2_transaction"}).json()
    assert ps1_listing["count"] == 17
    assert ps2_listing["count"] == 17
    assert all(c["domain"] == "ps1_behavioral" for c in ps1_listing["cases"])
    assert all(c["domain"] == "ps2_transaction" for c in ps2_listing["cases"])


def test_same_entity_gets_two_independent_cases() -> None:
    client = _client()
    ps1_case = client.get(f"/cases/{_case_id(client, 'CERT:CET3786', 'ps1_behavioral')}").json()
    ps2_case = client.get(f"/cases/{_case_id(client, 'CERT:CET3786', 'ps2_transaction')}").json()
    assert ps1_case["case_id"] != ps2_case["case_id"]
    assert ps1_case["domain"] == "ps1_behavioral"
    assert ps2_case["domain"] == "ps2_transaction"
    # Each domain's own score alone drives its own decision — no cross-domain gate.
    assert ps1_case["access_decision"] == "revoke"
    assert ps2_case["access_decision"] == "revoke"
    assert client.get("/cases/NOPE").status_code == 404


def test_dismiss_feedback_flow() -> None:
    client = _client()
    case_id = _case_id(client, "CERT:CET3786", "ps1_behavioral")
    resp = client.post(f"/cases/{case_id}/feedback", json={"action": "dismiss", "reason": "confirmed benign"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "dismissed" and body["suppressed"] is True
    assert "CERT:CET3786" in client.get("/suppressions").json()["suppressed_entities"]

    # dismissing again -> invalid transition (409)
    again = client.post(f"/cases/{case_id}/feedback", json={"action": "dismiss"})
    assert again.status_code == 409


def test_bad_action_is_422() -> None:
    client = _client()
    assert client.post("/cases/NOPE/feedback", json={"action": "nope"}).status_code == 422
