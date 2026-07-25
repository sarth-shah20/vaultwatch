"""Tests for the SQLite case store + feedback/suppression loop."""
from __future__ import annotations

import pytest

from backend.app.core.case_store import CaseStore
from backend.app.core.lifecycle import InvalidTransition
from backend.app.shared.entities import AccessDecision, Case, IncidentStatus, Reason, RiskAssessment


def _case(cid: str, eid: str, domain: str = "ps1_behavioral", score: float = 0.95) -> Case:
    return Case(
        case_id=cid, entity_id=eid, domain=domain, score=score,
        assessment=RiskAssessment(eid, score, [Reason("s", domain, score, "why")], domain=domain),
        status=IncidentStatus.ESCALATED, access_decision=AccessDecision.REVOKE,
    )


@pytest.fixture
def store() -> CaseStore:
    s = CaseStore(":memory:")
    s.seed([
        _case("PS1-A", "E001", "ps1_behavioral", 0.95),
        _case("PS2-B", "E002", "ps2_transaction", 0.6),
    ])
    return s


def test_seed_list_and_get(store: CaseStore) -> None:
    items = store.list_cases()
    assert [i["case_id"] for i in items] == ["PS1-A", "PS2-B"]  # sorted by score desc
    assert store.get_case("PS1-A")["entity_id"] == "E001"
    assert store.list_cases(min_score=0.9)[0]["case_id"] == "PS1-A"
    with pytest.raises(KeyError):
        store.get_case("NOPE")


def test_list_filters_by_domain(store: CaseStore) -> None:
    ps1_only = store.list_cases(domain="ps1_behavioral")
    assert [i["case_id"] for i in ps1_only] == ["PS1-A"]
    ps2_only = store.list_cases(domain="ps2_transaction")
    assert [i["case_id"] for i in ps2_only] == ["PS2-B"]


def test_dismiss_updates_status_and_suppresses_entity(store: CaseStore) -> None:
    updated = store.record_feedback("PS1-A", "dismiss", reason="false positive")
    assert updated["status"] == IncidentStatus.DISMISSED.value
    assert updated["suppressed"] is True
    assert "E001" in store.suppressed_entities()
    assert store.feedback_log("PS1-A")[0]["action"] == "dismiss"


def test_terminal_state_blocks_further_transitions(store: CaseStore) -> None:
    store.record_feedback("PS1-A", "dismiss")
    with pytest.raises(InvalidTransition):
        store.record_feedback("PS1-A", "escalate")


def test_feedback_on_missing_case_raises(store: CaseStore) -> None:
    with pytest.raises(KeyError):
        store.record_feedback("NOPE", "acknowledge")
