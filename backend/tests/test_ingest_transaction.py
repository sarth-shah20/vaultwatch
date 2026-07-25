"""Live purchase scoring endpoint: server scores a raw e-commerce purchase in-process."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest
import xgboost as xgb
from fastapi.testclient import TestClient

from backend.app.core.case_store import CaseStore
from backend.app.main import create_app
from backend.app.ps2_correlation.fraud_detection import FraudScorer

KEY = "live-test-key"

NUMERIC_FEATURES = [
    "purchase_value", "age", "seconds_since_signup", "purchase_hour", "purchase_dayofweek",
    "is_weekend", "is_unknown_country", "prior_txn_count_on_device", "prior_txn_count_on_ip",
    "prior_distinct_users_on_device", "prior_distinct_users_on_ip",
    "has_prior_device_activity", "has_prior_ip_activity",
]
CATEGORIES = {"source": ["Ads", "SEO"], "browser": ["Chrome", "Safari"], "sex": ["F", "M"], "country": ["Unknown"]}
DUMMY_FEATURES = [f"{col}_{val}" for col, values in CATEGORIES.items() for val in values]
FEATURE_COLUMNS = NUMERIC_FEATURES + DUMMY_FEATURES


@pytest.fixture
def fraud_scorer(tmp_path) -> FraudScorer:
    rng = np.random.default_rng(0)
    n = 800
    x = pd.DataFrame({feature: rng.normal(size=n) for feature in FEATURE_COLUMNS})
    y = (x["seconds_since_signup"] < -0.3).astype(int)
    model = xgb.XGBClassifier(n_estimators=40, max_depth=3, eval_metric="logloss", random_state=0, n_jobs=1)
    model.fit(x, y)
    (tmp_path / "ml/models").mkdir(parents=True)
    model.save_model(str(tmp_path / "ml/models/fraud_model.json"))
    (tmp_path / "ml/models/fraud_model_meta.json").write_text(
        json.dumps({
            "features": FEATURE_COLUMNS, "numeric_features": NUMERIC_FEATURES,
            "categorical_features": CATEGORIES, "threshold": 0.5, "calibration": None,
        }),
        encoding="utf-8",
    )
    return FraudScorer(root=tmp_path)


def _client(scorer: FraudScorer, key: str | None = KEY) -> TestClient:
    app = create_app(case_store=CaseStore(":memory:"), seed=False, ingestion_api_key=key, fraud_scorer=scorer)
    return TestClient(app)


def _purchase(**overrides) -> dict:
    body = {
        "purchase_value": 120.0,
        "age": 33,
        "purchase_time": "2015-01-01T00:05:00Z",
        "signup_time": "2015-01-01T00:00:00Z",
        "entity_id": "E027",
    }
    body.update(overrides)
    return body


def _post(client: TestClient, body: dict, key: str = KEY):
    return client.post("/ingest/transaction", headers={"X-Ingestion-API-Key": key}, json=body)


def test_purchase_is_scored_and_creates_case(fraud_scorer) -> None:
    client = _client(fraud_scorer)
    result = _post(client, _purchase()).json()

    assert result["scored"] is True
    assert 0.0 <= result["score"] <= 1.0
    assert result["fraud_probability"] == pytest.approx(result["score"])
    assert 0.0 <= result["model_threshold"] <= 1.0
    assert result["risk_level"] in {"low", "medium", "high", "critical"}
    assert result["recommended_action"] in {"APPROVE", "STEP_UP", "HOLD", "BLOCK"}
    assert result["entity_id"] == "E027"
    assert result["domain"] == "ps2_transaction"
    assert result["accepted"] == [result["assessment_id"]]
    assert result["affected_case_ids"]
    cases = client.get("/cases").json()["cases"]
    assert any(c["entity_id"] == "E027" for c in cases)


def test_every_purchase_is_scored_no_type_gating(fraud_scorer) -> None:
    """Unlike PaySim, there is no transaction-type eligibility gate: every purchase scores."""
    client = _client(fraud_scorer)
    result = _post(client, _purchase(entity_id="E010")).json()
    assert result["scored"] is True


def test_wrong_key_is_rejected(fraud_scorer) -> None:
    client = _client(fraud_scorer)
    assert _post(client, _purchase(), key="nope").status_code == 401


def test_unconfigured_key_returns_503(fraud_scorer) -> None:
    client = _client(fraud_scorer, key="")
    assert _post(client, _purchase()).status_code == 503


def test_malformed_body_returns_422(fraud_scorer) -> None:
    client = _client(fraud_scorer)
    # missing required "purchase_value" and "age"
    assert client.post(
        "/ingest/transaction", headers={"X-Ingestion-API-Key": KEY}, json={"purchase_time": "2015-01-01T00:00:00Z"}
    ).status_code == 422
