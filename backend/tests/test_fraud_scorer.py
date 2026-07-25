"""Tests for the explainable e-commerce fraud scorer (trains a tiny model in a fixture)."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest
import xgboost as xgb

from backend.app.ps2_correlation.fraud_detection import DOMAIN, FraudScorer, classify_risk
from backend.app.shared.entities import Reason, RiskAssessment

NUMERIC_FEATURES = [
    "purchase_value", "age", "seconds_since_signup", "purchase_hour", "purchase_dayofweek",
    "is_weekend", "is_unknown_country", "prior_txn_count_on_device", "prior_txn_count_on_ip",
    "prior_distinct_users_on_device", "prior_distinct_users_on_ip",
    "has_prior_device_activity", "has_prior_ip_activity",
]
CATEGORIES = {
    "source": ["Ads", "SEO"],
    "browser": ["Chrome", "Safari"],
    "sex": ["F", "M"],
    "country": ["United States", "Unknown"],
}
DUMMY_FEATURES = [f"{col}_{val}" for col, values in CATEGORIES.items() for val in values]
FEATURE_COLUMNS = NUMERIC_FEATURES + DUMMY_FEATURES


def _write_country_csv(tmp_path) -> None:
    (tmp_path / "data/raw/fraud_ecommerce").mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        {
            "lower_bound_ip_address": [16777216],
            "upper_bound_ip_address": [16777471],
            "country": ["Australia"],
        }
    ).to_csv(tmp_path / "data/raw/fraud_ecommerce/IpAddress_to_Country.csv", index=False)


def _write_model(tmp_path, meta_extra: dict | None = None):
    rng = np.random.default_rng(0)
    n = 800
    x = pd.DataFrame({feature: rng.normal(size=n) for feature in FEATURE_COLUMNS})
    y = ((x["seconds_since_signup"] < -0.3) | (x["prior_txn_count_on_device"] > 0.5)).astype(int)

    model = xgb.XGBClassifier(
        n_estimators=40, max_depth=3, eval_metric="logloss", random_state=0, n_jobs=1
    )
    model.fit(x, y)

    (tmp_path / "ml/models").mkdir(parents=True)
    model.save_model(str(tmp_path / "ml/models/fraud_model.json"))
    meta = {
        "features": FEATURE_COLUMNS,
        "numeric_features": NUMERIC_FEATURES,
        "categorical_features": CATEGORIES,
        "threshold": 0.5,
        "calibration": None,
    }
    meta.update(meta_extra or {})
    (tmp_path / "ml/models/fraud_model_meta.json").write_text(json.dumps(meta), encoding="utf-8")


@pytest.fixture
def scorer_root(tmp_path):
    """Train a small, separable model over the real feature columns and save it."""

    _write_model(tmp_path)
    _write_country_csv(tmp_path)
    return tmp_path


def _row(**overrides) -> dict:
    row = {feature: 0.0 for feature in FEATURE_COLUMNS}
    row.update(overrides)
    return row


def test_score_row_returns_explained_risk_assessment(scorer_root) -> None:
    scorer = FraudScorer(root=scorer_root)
    row = _row(seconds_since_signup=-5.0, prior_txn_count_on_device=1.0)

    assessment = scorer.score_row(row, entity_id="E027", top_k=3)

    assert isinstance(assessment, RiskAssessment)
    assert assessment.entity_id == "E027"
    assert 0.0 <= assessment.score <= 1.0
    assert 1 <= len(assessment.reasons) <= 3
    for reason in assessment.reasons:
        assert isinstance(reason, Reason)
        assert reason.domain == DOMAIN
        assert 0.0 <= reason.weight <= 1.0
        assert reason.signal_name in FEATURE_COLUMNS
        assert reason.raw_value  # human-readable evidence attached


def test_score_frame_preserves_order_and_scores_higher_signal_higher(scorer_root) -> None:
    scorer = FraudScorer(root=scorer_root)
    frame = pd.DataFrame(
        [
            _row(entity_id="E010"),
            _row(entity_id="E027", seconds_since_signup=-9.0, prior_txn_count_on_device=1.0),
        ]
    )

    assessments = scorer.score_frame(frame)

    assert [a.entity_id for a in assessments] == ["E010", "E027"]
    assert assessments[1].score >= assessments[0].score


def test_missing_features_do_not_crash(scorer_root) -> None:
    scorer = FraudScorer(root=scorer_root)
    assessment = scorer.score_row({"purchase_value": 1000.0}, entity_id="E001")
    assert isinstance(assessment, RiskAssessment)
    assert 0.0 <= assessment.score <= 1.0


def test_score_purchase_derives_features_and_never_requires_label(scorer_root) -> None:
    scorer = FraudScorer(root=scorer_root)
    purchase = {
        "purchase_value": 250.0,
        "age": 30,
        "signup_time": "2015-01-01T00:00:00+00:00",
        "purchase_time": "2015-01-01T00:05:00+00:00",  # 5 minutes after signup
        "device_id": "DEV-1",
        "ip_address": 16777217.0,  # maps to Australia in the fixture range table
        "source": "SEO",
        "browser": "Chrome",
        "sex": "F",
    }

    assessment = scorer.score_purchase(purchase, entity_id="E027")

    assert isinstance(assessment, RiskAssessment)
    assert assessment.domain == DOMAIN
    assert assessment.source == "fraud_ecommerce"
    assert assessment.model_version == "ecommerce-xgb-v1"
    assert assessment.event_time is not None
    assert assessment.event_time.isoformat() == "2015-01-01T00:05:00+00:00"
    assert assessment.time_basis == "observed_purchase_time"
    assert "class" not in purchase and "is_fraud" not in purchase  # label never required


def test_score_purchase_missing_required_field_raises(scorer_root) -> None:
    scorer = FraudScorer(root=scorer_root)
    with pytest.raises(ValueError, match="Missing required purchase field"):
        scorer.score_purchase({"age": 30, "purchase_time": "2015-01-01T00:00:00Z"})


def test_score_purchase_unmapped_ip_is_unknown_country(scorer_root) -> None:
    scorer = FraudScorer(root=scorer_root)
    purchase = {
        "purchase_value": 10.0, "age": 40, "purchase_time": "2015-01-01T00:00:00Z",
        "ip_address": 999999999.0,  # outside the fixture's one small range
    }

    row = scorer._derive_live_row(purchase)

    assert row["is_unknown_country"] == 1.0
    assert row["country_Unknown"] == 1.0
    assert row["country_United States"] == 0.0


def test_score_purchase_cold_starts_history_features_by_default(scorer_root) -> None:
    scorer = FraudScorer(root=scorer_root)
    purchase = {"purchase_value": 10.0, "age": 40, "purchase_time": "2015-01-01T00:00:00Z"}

    row = scorer._derive_live_row(purchase)

    for feature in (
        "prior_txn_count_on_device", "prior_txn_count_on_ip",
        "has_prior_device_activity", "has_prior_ip_activity",
    ):
        assert row[feature] == 0.0


def test_score_purchase_accepts_precomputed_history_features(scorer_root) -> None:
    scorer = FraudScorer(root=scorer_root)
    purchase = {
        "purchase_value": 10.0, "age": 40, "purchase_time": "2015-01-01T00:00:00Z",
        "features": {"prior_txn_count_on_device": 3.0, "has_prior_device_activity": 1.0},
    }

    row = scorer._derive_live_row(purchase)

    assert row["prior_txn_count_on_device"] == 3.0
    assert row["has_prior_device_activity"] == 1.0


def test_calibration_is_applied_when_present(tmp_path) -> None:
    _write_model(
        tmp_path,
        meta_extra={
            "calibration": {
                "method": "isotonic",
                "x_thresholds": [0.0, 0.5, 1.0],
                "y_thresholds": [0.0, 0.1, 1.0],
            }
        },
    )
    _write_country_csv(tmp_path)
    scorer = FraudScorer(root=tmp_path)

    raw = scorer._booster.predict(
        xgb.DMatrix(scorer._frame(_row()), feature_names=scorer.features)
    )[0]
    calibrated = scorer._apply_calibration(float(raw))

    assessment = scorer.score_row(_row(), entity_id="E001")
    assert assessment.score == pytest.approx(calibrated)


def test_classify_risk_bands_relative_to_threshold() -> None:
    assert classify_risk(0.05, threshold=0.4) == ("low", "APPROVE")
    assert classify_risk(0.25, threshold=0.4) == ("medium", "STEP_UP")
    assert classify_risk(0.5, threshold=0.4) == ("high", "HOLD")
    assert classify_risk(0.95, threshold=0.4) == ("critical", "BLOCK")


def test_classify_risk_never_reuses_the_old_fixed_point_nine_threshold() -> None:
    # A model tuned to a low threshold must still be able to reach BLOCK well
    # under 0.9 — recommended actions scale with the model's own threshold,
    # not a hardcoded correlation-engine cutoff.
    assert classify_risk(0.35, threshold=0.15) == ("critical", "BLOCK")


def test_recommended_action_reads_the_scorer_threshold(scorer_root) -> None:
    scorer = FraudScorer(root=scorer_root)
    assert scorer.recommended_action(0.0) == ("low", "APPROVE")
    assert scorer.recommended_action(1.0) == ("critical", "BLOCK")
