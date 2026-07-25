"""Explainable e-commerce purchase-fraud scoring for PS2.

Loads the trained XGBoost model and turns a purchase's features into a shared
``RiskAssessment`` whose ``reasons`` come straight from that purchase's SHAP
contributions (top drivers, rendered in plain English). This is the PS2
"explainable AI-driven threat intelligence" requirement — every score ships
with its structured "why" from the moment it is created.

Two entry points:

- ``score_row(row, ...)``: ``row`` already holds the model's exact feature
  columns (as produced by ``ml.data_pipeline.ecommerce_features.build_feature_set``
  + ``ml.models.train_fraud_model.one_hot_encode`` for offline/batch scoring).
- ``score_purchase(purchase, ...)``: ``purchase`` is a raw purchase request
  (user_id, signup_time, purchase_time, purchase_value, device_id, source,
  browser, sex, age, ip_address). Directly-observed features are derived
  in-process; device/IP history features require persistent state this
  stateless scorer does not have and default to a documented cold start
  (see ``_derive_live_row``) unless the caller supplies precomputed values.

Usage:
    scorer = FraudScorer(root="/path/to/repo")
    assessment = scorer.score_purchase(purchase_fields, entity_id="E027")
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Mapping

import numpy as np
import pandas as pd
import xgboost as xgb

from backend.app.shared.assessment_schema import stable_assessment_id
from backend.app.shared.entities import Reason, RiskAssessment
from ml.data_pipeline.ecommerce_features import load_ip_country_map, map_ip_to_country

DOMAIN = "ps2_transaction"
DEFAULT_MODEL_PATH = "ml/models/fraud_model.json"
DEFAULT_META_PATH = "ml/models/fraud_model_meta.json"
DEFAULT_IP_COUNTRY_PATH = "data/raw/fraud_ecommerce/IpAddress_to_Country.csv"
MODEL_VERSION = "ecommerce-xgb-v1"
SOURCE = "fraud_ecommerce"

# Live (single-request) history features this stateless scorer cannot compute
# without a persistent feature store keyed by device_id/ip_address/user_id.
# They default to cold start (0 / no prior activity) at live-scoring time
# unless the caller supplies precomputed values via purchase["features"].
# See docs/DATASETS.md "Online inference limitations".
LIVE_HISTORY_FEATURES = (
    "prior_txn_count_on_device",
    "prior_txn_count_on_ip",
    "prior_distinct_users_on_device",
    "prior_distinct_users_on_ip",
    "has_prior_device_activity",
    "has_prior_ip_activity",
)

# Plain-English phrasing for numeric/indicator model features, used to render
# reasons. One-hot categorical dummies (source_*, browser_*, sex_*, country_*)
# are phrased generically by ``_phrase``.
FEATURE_PHRASES: dict[str, str] = {
    "purchase_value": "purchase value",
    "age": "customer age",
    "seconds_since_signup": "time between account signup and this purchase",
    "purchase_hour": "hour of day the purchase occurred",
    "purchase_dayofweek": "day of week of the purchase",
    "is_weekend": "purchase occurred on a weekend",
    "is_unknown_country": "the IP address could not be mapped to a known country",
    "prior_txn_count_on_device": "prior purchases seen from this device",
    "prior_txn_count_on_ip": "prior purchases seen from this IP address",
    "prior_distinct_users_on_device": "distinct users previously seen on this device",
    "prior_distinct_users_on_ip": "distinct users previously seen on this IP address",
    "has_prior_device_activity": "this device has prior purchase history",
    "has_prior_ip_activity": "this IP address has prior purchase history",
}

_CATEGORY_PREFIX_PHRASES: dict[str, str] = {
    "source_": "traffic source is ",
    "browser_": "browser is ",
    "sex_": "customer sex is ",
    "country_": "purchase IP maps to country ",
}

# PS2's own access-control vocabulary — deliberately distinct from the shared
# ALLOW/STEP_UP_AUTH/THROTTLE/REVOKE AccessDecision used for Case storage
# (backend/app/core/decision.py), which stays the same for PS1 and PS2 alike.
# This is the fraud-specific recommendation returned in the live-scoring
# response. Bands scale off the model's own validation-tuned threshold rather
# than a fixed cutoff, so a fresh training run's threshold still yields
# sensible bands.
RISK_LEVELS = ("low", "medium", "high", "critical")
RECOMMENDED_ACTIONS = ("APPROVE", "STEP_UP", "HOLD", "BLOCK")


def classify_risk(probability: float, threshold: float) -> tuple[str, str]:
    """Map a fraud probability to a PS2 risk level + recommended action.

    Bands are relative to the model's own tuned ``threshold`` (not a fixed
    0.9 cutoff): below half the threshold is APPROVE, up to the threshold is
    STEP_UP, up to double the threshold (capped at 0.95) is HOLD, and above
    that is BLOCK.
    """
    block_at = min(0.95, threshold * 2)
    if probability >= block_at:
        return "critical", "BLOCK"
    if probability >= threshold:
        return "high", "HOLD"
    if probability >= threshold * 0.5:
        return "medium", "STEP_UP"
    return "low", "APPROVE"


def _phrase(feature: str) -> str:
    if feature in FEATURE_PHRASES:
        return FEATURE_PHRASES[feature]
    for prefix, label in _CATEGORY_PREFIX_PHRASES.items():
        if feature.startswith(prefix):
            return label + feature[len(prefix):]
    return feature


def _as_float(value) -> float:
    """Coerce a possibly-missing numeric/flag value to a float (missing -> 0)."""
    if value is None:
        return 0.0
    try:
        if pd.isna(value):
            return 0.0
    except (TypeError, ValueError):
        pass
    if isinstance(value, (bool, np.bool_)):
        return float(int(value))
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _parse_time(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


class FraudScorer:
    """Loads the trained model + SHAP explainer and scores e-commerce purchases."""

    def __init__(
        self,
        root: str | Path = ".",
        model_path: str = DEFAULT_MODEL_PATH,
        meta_path: str = DEFAULT_META_PATH,
        ip_country_path: str = DEFAULT_IP_COUNTRY_PATH,
    ) -> None:
        root = Path(root)
        meta = json.loads((root / meta_path).read_text(encoding="utf-8"))
        self.features: list[str] = list(meta["features"])
        self.numeric_features: list[str] = list(meta.get("numeric_features", []))
        self.categories: dict[str, list[str]] = dict(meta.get("categorical_features", {}))
        self.threshold: float = float(meta.get("threshold", 0.5))
        self.calibration: dict | None = meta.get("calibration")
        self.source: str = SOURCE
        self.model_version: str = MODEL_VERSION

        self._booster = xgb.Booster()
        self._booster.load_model(str(root / model_path))
        self._booster.set_param({"nthread": 1})

        # TreeExplainer is exact and fast for tree models; created once and reused.
        import shap

        self._explainer = shap.TreeExplainer(self._booster)

        ip_country_full_path = root / ip_country_path
        self._country_ranges = (
            load_ip_country_map(str(ip_country_full_path)) if ip_country_full_path.exists() else None
        )

    def _frame(self, row: Mapping) -> pd.DataFrame:
        values = {}
        for feature in self.features:
            value = row[feature] if feature in row else np.nan
            if isinstance(value, (bool, np.bool_)):
                value = int(value)
            values[feature] = pd.to_numeric(pd.Series([value]), errors="coerce")
        return pd.DataFrame(values, columns=self.features)

    def _apply_calibration(self, proba: float) -> float:
        if not self.calibration:
            return proba
        x = np.asarray(self.calibration["x_thresholds"], dtype=float)
        y = np.asarray(self.calibration["y_thresholds"], dtype=float)
        return float(np.interp(proba, x, y))

    def predict_proba(self, row: Mapping) -> float:
        matrix = xgb.DMatrix(self._frame(row), feature_names=self.features)
        raw = float(self._booster.predict(matrix)[0])
        return self._apply_calibration(raw)

    def recommended_action(self, probability: float) -> tuple[str, str]:
        """PS2's own (risk_level, recommended_action) for a scored probability."""
        return classify_risk(probability, self.threshold)

    def _derive_live_row(self, purchase: Mapping) -> dict:
        """Build the model feature row for a raw, unscored purchase request.

        Directly-observed features (purchase value/age/timing/country) are
        computed here. Device/IP history features default to cold start
        (see ``LIVE_HISTORY_FEATURES``) unless the caller passes precomputed
        values through ``purchase["features"]`` (e.g. from an online feature
        store keyed by device_id/ip_address/user_id).
        """

        required = ("purchase_value", "age", "purchase_time")
        missing = [field for field in required if purchase.get(field) is None]
        if missing:
            raise ValueError(f"Missing required purchase field(s): {', '.join(missing)}")

        purchase_time = _parse_time(purchase.get("purchase_time"))
        if purchase_time is None:
            raise ValueError("purchase_time could not be parsed as an ISO timestamp")
        signup_time = _parse_time(purchase.get("signup_time"))

        row: dict = {
            "purchase_value": _as_float(purchase.get("purchase_value")),
            "age": _as_float(purchase.get("age")),
            "purchase_hour": float(purchase_time.hour),
            "purchase_dayofweek": float(purchase_time.weekday()),
            "is_weekend": float(purchase_time.weekday() >= 5),
        }
        row["seconds_since_signup"] = (
            (purchase_time - signup_time).total_seconds() if signup_time is not None else np.nan
        )

        ip_address = purchase.get("ip_address")
        country = "Unknown"
        if ip_address is not None and self._country_ranges is not None:
            country = map_ip_to_country(pd.Series([ip_address]), self._country_ranges).iloc[0]
        row["is_unknown_country"] = float(country == "Unknown")

        raw_categories = {
            "source": purchase.get("source"),
            "browser": purchase.get("browser"),
            "sex": purchase.get("sex"),
            "country": country,
        }
        for column, values in self.categories.items():
            raw_value = raw_categories.get(column)
            for value in values:
                row[f"{column}_{value}"] = float(raw_value is not None and str(raw_value) == value)

        precomputed_history = purchase.get("features") or {}
        for feature in LIVE_HISTORY_FEATURES:
            row[feature] = _as_float(precomputed_history.get(feature, 0.0))

        row["event_time"] = purchase_time
        row["entity_id"] = purchase.get("entity_id")
        return row

    def score_purchase(
        self,
        purchase: Mapping,
        entity_id: str | None = None,
        top_k: int = 3,
    ) -> RiskAssessment:
        """Score a raw, unscored purchase request. Never requires the fraud label."""

        row = self._derive_live_row(purchase)
        return self.score_row(row, entity_id=entity_id or purchase.get("entity_id"), top_k=top_k)

    def score_row(
        self,
        row: Mapping,
        entity_id: str | None = None,
        top_k: int = 3,
    ) -> RiskAssessment:
        """Score a row already holding the model's feature columns."""

        frame = self._frame(row)
        raw_proba = float(self._booster.predict(xgb.DMatrix(frame, feature_names=self.features))[0])
        proba = self._apply_calibration(raw_proba)

        contributions = np.asarray(self._explainer.shap_values(frame))
        if contributions.ndim == 2:
            contributions = contributions[0]
        reasons = self._reasons(frame.iloc[0], contributions, top_k)

        resolved_id = entity_id or str(row.get("entity_id") if hasattr(row, "get") else None) or "unknown"
        event_time = row.get("event_time") if hasattr(row, "get") else None
        event_time = event_time if isinstance(event_time, datetime) else _parse_time(event_time)
        time_basis = "observed_purchase_time" if event_time is not None else "unknown"

        return RiskAssessment(
            entity_id=resolved_id, score=proba, reasons=reasons,
            assessment_id=stable_assessment_id(SOURCE, resolved_id, event_time, MODEL_VERSION),
            schema_version="1.0", domain=DOMAIN, event_time=event_time,
            time_basis=time_basis, source=SOURCE, model_version=MODEL_VERSION,
        )

    def score_frame(self, feature_frame: pd.DataFrame, top_k: int = 3) -> list[RiskAssessment]:
        """Score every row of an already-featured frame (offline/batch path)."""
        assessments: list[RiskAssessment] = []
        for record in feature_frame.to_dict(orient="records"):
            assessments.append(self.score_row(record, entity_id=record.get("entity_id"), top_k=top_k))
        return assessments

    def _reasons(self, values: pd.Series, contributions: np.ndarray, top_k: int) -> list[Reason]:
        abs_total = float(np.abs(contributions).sum()) + 1e-12
        order = np.argsort(-np.abs(contributions))
        reasons: list[Reason] = []
        for idx in order[:top_k]:
            feature = self.features[idx]
            signed = float(contributions[idx])
            if signed == 0.0:
                continue
            direction = "raises" if signed > 0 else "lowers"
            raw_value = values[feature]
            raw_txt = "n/a" if pd.isna(raw_value) else f"{float(raw_value):g}"
            phrase = _phrase(feature)
            reasons.append(
                Reason(
                    signal_name=feature,
                    domain=DOMAIN,
                    weight=round(abs(signed) / abs_total, 4),
                    raw_value=f"{phrase} ({feature}={raw_txt}); {direction} fraud risk",
                )
            )
        return reasons


def score_transactions(
    feature_frame: pd.DataFrame,
    root: str | Path = ".",
    top_k: int = 3,
) -> list[RiskAssessment]:
    """Convenience wrapper: load the scorer once and score a feature frame."""

    return FraudScorer(root=root).score_frame(feature_frame, top_k=top_k)
