"""Live behavioral scoring endpoint (PS1) — independent of PS2.

Builds a tiny CERT IsolationForest bundle in-fixture (the real joblib artifact is
gitignored), so the endpoint scores a prepared window in-process.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest
import xgboost as xgb
from fastapi.testclient import TestClient
from sklearn.ensemble import IsolationForest
from sklearn.feature_selection import VarianceThreshold
from sklearn.preprocessing import RobustScaler

from backend.app.core.case_store import CaseStore
from backend.app.main import create_app
from backend.app.ps2_correlation.fraud_detection import FraudScorer
from ml.models.cert_behavioral_scorer import CertBehavioralScorer
from ml.models.train_cert_behavioral_model import anomaly_scores

KEY = "live-test-key"
T0 = datetime(2031, 1, 1, tzinfo=timezone.utc)

# Two of these are robust-z columns so the scorer can derive explanation reasons.
CERT_FEATURES = ["logon_count_user_robust_z", "file_copy_count_role_robust_z", "off_hours_activity"]

# PS2 fraud-scorer fixture columns, only used by the cross-domain independence
# check below (test_behavioral_and_transaction_produce_independent_cases) — the
# PS1 behavioral tests in this file never touch these.
_PS2_NUMERIC_FEATURES = [
    "purchase_value", "age", "seconds_since_signup", "purchase_hour", "purchase_dayofweek",
    "is_weekend", "is_unknown_country", "prior_txn_count_on_device", "prior_txn_count_on_ip",
    "prior_distinct_users_on_device", "prior_distinct_users_on_ip",
    "has_prior_device_activity", "has_prior_ip_activity",
]
_PS2_CATEGORIES = {"source": ["Ads", "SEO"], "browser": ["Chrome", "Safari"], "sex": ["F", "M"], "country": ["Unknown"]}
_PS2_FEATURE_COLUMNS = _PS2_NUMERIC_FEATURES + [
    f"{col}_{val}" for col, values in _PS2_CATEGORIES.items() for val in values
]


@pytest.fixture
def cert_scorer() -> CertBehavioralScorer:
    rng = np.random.default_rng(0)
    normal = pd.DataFrame(
        {feature: rng.normal(scale=1.0, size=400) for feature in CERT_FEATURES}, columns=CERT_FEATURES,
    )
    selector = VarianceThreshold(0.0).fit(normal)
    scaler = RobustScaler().fit(selector.transform(normal))
    model = IsolationForest(random_state=0, n_estimators=60).fit(scaler.transform(selector.transform(normal)))
    bundle = {
        "variant": "email_enhanced",
        "feature_columns_before_variance_filter": CERT_FEATURES,
        "selected_feature_columns": CERT_FEATURES,
        "selector": selector, "scaler": scaler, "model": model,
    }
    scorer = CertBehavioralScorer(bundle=bundle)
    # Calibrate against the normal population; an extreme window exceeds every
    # knot, so np.interp returns the right edge (1.0) -> above the 0.99 threshold.
    normal_anomaly = np.sort(anomaly_scores(normal, CERT_FEATURES, selector, scaler, model))
    scorer.bundle = {
        **bundle,
        "calibration_knots": normal_anomaly,
        "calibration_percentiles": np.linspace(0.0, 1.0, len(normal_anomaly)),
    }
    return scorer


def _fraud_scorer(tmp_path) -> FraudScorer:
    rng = np.random.default_rng(1)
    n = 800
    x = pd.DataFrame({feature: rng.normal(size=n) for feature in _PS2_FEATURE_COLUMNS})
    y = (x["seconds_since_signup"] < -0.3).astype(int)
    model = xgb.XGBClassifier(n_estimators=40, max_depth=3, eval_metric="logloss", random_state=0, n_jobs=1)
    model.fit(x, y)
    (tmp_path / "ml/models").mkdir(parents=True)
    model.save_model(str(tmp_path / "ml/models/fraud_model.json"))
    (tmp_path / "ml/models/fraud_model_meta.json").write_text(
        json.dumps({
            "features": _PS2_FEATURE_COLUMNS, "numeric_features": _PS2_NUMERIC_FEATURES,
            "categorical_features": _PS2_CATEGORIES, "threshold": 0.5, "calibration": None,
        }),
        encoding="utf-8",
    )
    return FraudScorer(root=tmp_path)


def _client(cert=None, fraud=None) -> TestClient:
    app = create_app(case_store=CaseStore(":memory:"), seed=False, ingestion_api_key=KEY, cert_scorer=cert, fraud_scorer=fraud)
    return TestClient(app)


def _window(entity_id: str, minutes: int, **feature_overrides) -> dict:
    features = {feature: 0.0 for feature in CERT_FEATURES}
    features.update(feature_overrides)
    return {
        "user_id": "VSC6934", "entity_id": entity_id,
        "window_start": (T0 + timedelta(minutes=minutes)).isoformat(),
        "window_end": (T0 + timedelta(minutes=minutes + 60)).isoformat(),
        "event_time": (T0 + timedelta(minutes=minutes)).isoformat(),
        "features": features,
    }


def _post_behavioral(client, body):
    return client.post("/ingest/behavioral", headers={"X-Ingestion-API-Key": KEY}, json=body)


def test_anomalous_window_alerts_and_creates_case(cert_scorer) -> None:
    client = _client(cert=cert_scorer)
    body = _window("E027", 0, logon_count_user_robust_z=30.0, file_copy_count_role_robust_z=28.0, off_hours_activity=25.0)
    body["context"] = {
        "session_id": "SESSION-27",
        "logs": [
            {
                "timestamp": T0.isoformat(),
                "event": "USB device connected",
                "device_id": "USB-19",
                "hostname": "WKSTN-027",
            }
        ],
    }
    result = _post_behavioral(client, body).json()
    assert result["alerted"] is True
    assert result["domain"] == "ps1_behavioral"
    assert result["entity_id"] == "E027"
    assert result["accepted"] == [result["assessment_id"]]
    assert client.get("/cases").json()["count"] == 1
    stored = client.get(f"/cases/{result['affected_case_ids'][0]}").json()
    assert stored["assessment"]["event_context"]["logs"][0]["event"] == "USB device connected"
    assert stored["assessment"]["event_context"]["logs"][0]["hostname"] == "WKSTN-027"


def test_normal_window_below_threshold_does_not_alert(cert_scorer) -> None:
    client = _client(cert=cert_scorer)
    result = _post_behavioral(client, _window("E027", 0)).json()
    assert result["alerted"] is False
    assert client.get("/cases").json()["count"] == 0


def test_behavioral_and_transaction_produce_independent_cases(cert_scorer, tmp_path) -> None:
    """PS1 and PS2 are separate problem statements: one entity tripping both
    detectors produces two independent cases, each with its own decision —
    never one fused case."""
    client = _client(cert=cert_scorer, fraud=_fraud_scorer(tmp_path))

    behavioral = _post_behavioral(client, _window(
        "E027", 0, logon_count_user_robust_z=30.0, file_copy_count_role_robust_z=28.0, off_hours_activity=25.0,
    )).json()
    assert behavioral["alerted"] is True

    transaction = client.post(
        "/ingest/transaction", headers={"X-Ingestion-API-Key": KEY},
        json={
            "purchase_value": 120.0, "age": 33, "entity_id": "E027",
            "purchase_time": (T0 + timedelta(minutes=45)).isoformat(),
            "signup_time": T0.isoformat(),
        },
    ).json()
    assert transaction["scored"] is True

    ps1_case_id = behavioral["affected_case_ids"][0]
    ps2_case_id = transaction["affected_case_ids"][0]
    assert ps1_case_id != ps2_case_id

    ps1_case = client.get(f"/cases/{ps1_case_id}").json()
    ps2_case = client.get(f"/cases/{ps2_case_id}").json()
    assert ps1_case["domain"] == "ps1_behavioral"
    assert ps2_case["domain"] == "ps2_transaction"
    assert client.get("/cases").json()["count"] == 2
