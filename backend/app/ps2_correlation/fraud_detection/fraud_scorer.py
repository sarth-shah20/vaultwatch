"""Explainable fraud scoring for PS2.

Loads the trained XGBoost model and turns a transaction's features into a shared
``RiskAssessment`` whose ``reasons`` come straight from that transaction's SHAP
contributions (top drivers, rendered in plain English). This is the PS2
"explainable AI-driven threat intelligence" requirement — every score ships with
its structured "why" from the moment it is created, ready for the correlation
engine and the incident case file.

Usage:
    scorer = FraudScorer(root="/path/to/repo")
    assessment = scorer.score_row(feature_row, entity_id="E027")

``feature_row`` is a mapping/Series holding the feature columns declared in the
model metadata. Legacy artifacts are produced by
``ml.data_pipeline.paysim_features.build_feature_set``; FraudCom adapters can
declare their own feature list and transaction-type eligibility.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Iterable, Mapping

import numpy as np
import pandas as pd
import xgboost as xgb

from backend.app.shared.assessment_schema import stable_assessment_id
from backend.app.shared.time_mapping import PAYSIM_TIME_BASIS, paysim_step_to_event_time
from backend.app.shared.entities import Reason, RiskAssessment

DOMAIN = "ps2_transaction"
DEFAULT_MODEL_PATH = "ml/models/fraud_model.json"
DEFAULT_META_PATH = "ml/models/fraud_model_meta.json"

# The model is trained only on the transaction types that ever carry fraud in
# PaySim. Any other type must NOT be scored — the model has no basis to
# discriminate on it, so the scorer returns None (no assessment) instead.
FRAUD_ELIGIBLE_TYPES = frozenset({"TRANSFER", "CASH_OUT"})

# Plain-English phrasing for each model feature, used to render reasons.
FEATURE_PHRASES: dict[str, str] = {
    "amount": "transaction amount",
    "oldbalanceOrg": "origin balance before the transaction",
    "newbalanceOrig": "origin balance after the transaction",
    "oldbalanceDest": "destination balance before the transaction",
    "newbalanceDest": "destination balance after the transaction",
    "error_balance_orig": "origin balance does not reconcile after the transaction",
    "error_balance_dest": "destination balance does not reconcile after the transaction",
    "is_merchant_dest": "destination is a merchant account",
    "hour_of_day": "hour of day",
    "day_index": "day index",
    "orig_txn_count_trailing_window": "origin transaction count in the trailing window",
    "orig_total_amount_trailing_window": "origin total amount in the trailing window",
    "orig_unique_dest_trailing_window": "distinct destinations in the trailing window",
    "orig_steps_since_prev_txn": "time since the origin's previous transaction",
    "amount_to_orig_trailing_avg_amount": "amount vs. the origin's recent average",
    "is_transfer_then_cashout": "a transfer was immediately followed by a cash-out",
    "type_CASH_OUT": "transaction type is CASH_OUT",
    "type_TRANSFER": "transaction type is TRANSFER",
}


def _as_float(value) -> float:
    """Coerce a possibly-missing one-hot/flag value to a float (missing -> 0)."""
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


def _event_time_and_basis(row: Mapping, source: str) -> tuple[datetime | None, str]:
    """Prefer the adapter timestamp; only derive a clock for legacy PaySim rows."""
    value = row.get("event_time", row.get("timestamp")) if hasattr(row, "get") else None
    if value is not None:
        if isinstance(value, datetime):
            return value, str(row.get("time_basis", PAYSIM_TIME_BASIS))
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")), str(
                row.get("time_basis", PAYSIM_TIME_BASIS)
            )
        except ValueError:
            pass
    step = row.get("step") if hasattr(row, "get") else None
    if source == "paysim" and step is not None and not pd.isna(step):
        return paysim_step_to_event_time(int(step)), PAYSIM_TIME_BASIS
    return None, "unknown"


class FraudScorer:
    """Loads the trained model + SHAP explainer and scores transactions."""

    def __init__(
        self,
        root: str | Path = ".",
        model_path: str = DEFAULT_MODEL_PATH,
        meta_path: str = DEFAULT_META_PATH,
    ) -> None:
        root = Path(root)
        meta = json.loads((root / meta_path).read_text(encoding="utf-8"))
        self.features: list[str] = list(meta["features"])
        self.threshold: float = float(meta.get("threshold", 0.5))
        self.source: str = str(meta.get("dataset", meta.get("source", "paysim"))).lower()
        self.model_version: str = str(meta.get("model_version", f"{self.source}-xgb-v1"))
        configured_types = meta.get("eligible_transaction_types")
        self.eligible_types: frozenset[str] = (
            frozenset(str(value) for value in configured_types)
            if configured_types is not None
            else (FRAUD_ELIGIBLE_TYPES if self.source == "paysim" else frozenset())
        )

        self._booster = xgb.Booster()
        self._booster.load_model(str(root / model_path))
        self._booster.set_param({"nthread": 1})

        # TreeExplainer is exact and fast for tree models; created once and reused.
        import shap

        self._explainer = shap.TreeExplainer(self._booster)

    def _frame(self, row: Mapping) -> pd.DataFrame:
        values = {}
        for feature in self.features:
            value = row[feature] if feature in row else np.nan
            if isinstance(value, (bool, np.bool_)):
                value = int(value)
            values[feature] = pd.to_numeric(pd.Series([value]), errors="coerce")
        return pd.DataFrame(values, columns=self.features)

    def predict_proba(self, row: Mapping) -> float:
        matrix = xgb.DMatrix(self._frame(row), feature_names=self.features)
        return float(self._booster.predict(matrix)[0])

    def is_eligible(self, row: Mapping) -> bool:
        """Whether this transaction is a type the model can score.

        Legacy PaySim metadata defaults to TRANSFER / CASH_OUT. Other datasets
        declare ``eligible_transaction_types`` in model metadata; an empty list
        means every type is eligible. Uses raw ``type`` when present, otherwise
        the legacy one-hot columns.
        """
        type_value = row.get("type") if hasattr(row, "get") else None
        if type_value is not None:
            try:
                missing = pd.isna(type_value)
            except (TypeError, ValueError):
                missing = False
            if not missing:
                return not self.eligible_types or str(type_value) in self.eligible_types
        cash_out = _as_float(row.get("type_CASH_OUT") if hasattr(row, "get") else None)
        transfer = _as_float(row.get("type_TRANSFER") if hasattr(row, "get") else None)
        return not self.eligible_types or bool(cash_out) or bool(transfer)

    def score_row(
        self,
        row: Mapping,
        entity_id: str | None = None,
        top_k: int = 3,
    ) -> RiskAssessment | None:
        """Return a RiskAssessment with SHAP-derived, plain-English reasons, or
        ``None`` when the transaction type is not eligible for the loaded model."""

        if not self.is_eligible(row):
            return None

        frame = self._frame(row)
        proba = float(self._booster.predict(xgb.DMatrix(frame, feature_names=self.features))[0])

        contributions = np.asarray(self._explainer.shap_values(frame))
        if contributions.ndim == 2:
            contributions = contributions[0]
        reasons = self._reasons(frame.iloc[0], contributions, top_k)

        row_entity = row.get("entity_id") if hasattr(row, "get") else None
        resolved_id = entity_id or (str(row_entity) if row_entity else "unknown")
        row_source = str(row.get("data_source", self.source)).lower() if hasattr(row, "get") else self.source
        event_time, time_basis = _event_time_and_basis(row, row_source)
        return RiskAssessment(
            entity_id=resolved_id, score=proba, reasons=reasons,
            assessment_id=stable_assessment_id(row_source, resolved_id, event_time, self.model_version),
            schema_version="1.0", domain=DOMAIN, event_time=event_time,
            time_basis=time_basis, source=row_source, model_version=self.model_version,
        )

    def score_frame(self, feature_frame: pd.DataFrame, top_k: int = 3) -> list[RiskAssessment]:
        """Score a feature frame, skipping rows whose type is not fraud-eligible."""
        assessments: list[RiskAssessment] = []
        for record in feature_frame.to_dict(orient="records"):
            assessment = self.score_row(record, entity_id=record.get("entity_id"), top_k=top_k)
            if assessment is not None:
                assessments.append(assessment)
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
            phrase = FEATURE_PHRASES.get(feature, feature)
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
