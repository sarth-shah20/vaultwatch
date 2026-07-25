"""Step-7 PS1 parallel cutover tests."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.core.case_ingestion import build_case
from backend.app.core.case_store import CaseStore
from backend.app.main import create_app
from backend.app.ps1_insider_threat.providers import PS1ProviderConfig, load_parallel_providers
from backend.app.shared.entities import Reason, RiskAssessment

ROOT = Path(__file__).resolve().parents[2]


def test_default_parallel_cutover_promotes_cert_and_keeps_dtaa_shadow(monkeypatch) -> None:
    monkeypatch.delenv("PS1_PRIMARY_PROVIDER", raising=False)
    monkeypatch.delenv("PS1_SHADOW_PROVIDER", raising=False)
    config = PS1ProviderConfig.from_env()
    assert (config.primary, config.shadow) == ("cert", "dtaa")
    run = load_parallel_providers(ROOT, config)
    assert run.primary_provider == "cert" and run.shadow_provider == "dtaa"
    assert run.primary_assessments and run.shadow_assessments
    assert all(item.domain == "ps1_behavioral" for item in [*run.primary_assessments, *run.shadow_assessments])
    assert run.comparison_summary()["caveat"].startswith("Comparison is operational")


def test_provider_config_rejects_invalid_or_same_shadow(monkeypatch) -> None:
    monkeypatch.setenv("PS1_PRIMARY_PROVIDER", "bogus")
    with pytest.raises(ValueError, match="PRIMARY"):
        PS1ProviderConfig.from_env()
    monkeypatch.setenv("PS1_PRIMARY_PROVIDER", "cert")
    monkeypatch.setenv("PS1_SHADOW_PROVIDER", "cert")
    with pytest.raises(ValueError, match="differ"):
        PS1ProviderConfig.from_env()


def test_primary_and_shadow_each_become_their_own_case() -> None:
    """Parallel cutover: primary (cert) and shadow (dtaa) assessments for the
    same entity never fuse — each is its own independent PS1 case."""
    now = datetime(2031, 1, 1, tzinfo=timezone.utc)
    dtaa = RiskAssessment("CERT:USER", .9, [Reason("dtaa", "ps1_behavioral", .9)], assessment_id="dtaa", domain="ps1_behavioral", event_time=now)
    cert = RiskAssessment("CERT:USER", .95, [Reason("cert", "ps1_behavioral", .95)], assessment_id="cert", domain="ps1_behavioral", event_time=now + timedelta(minutes=1))
    dtaa_case, cert_case = build_case(dtaa), build_case(cert)
    assert dtaa_case.case_id != cert_case.case_id
    assert dtaa_case.domain == cert_case.domain == "ps1_behavioral"


def test_provider_endpoint_exposes_resolved_cutover_policy(monkeypatch) -> None:
    monkeypatch.setenv("PS1_PRIMARY_PROVIDER", "cert")
    monkeypatch.setenv("PS1_SHADOW_PROVIDER", "dtaa")
    app = create_app(case_store=CaseStore(":memory:"), seed=False)
    payload = TestClient(app).get("/providers").json()
    assert payload == {"primary": "cert", "shadow": "dtaa", "domain": "ps1_behavioral", "shadow_counts_as_corroboration": False}
