"""Train an explainable XGBoost fraud model on the Fraud E-commerce dataset.

Replaces the PaySim mobile-money-transfer trainer. Models e-commerce purchase
fraud (device/IP reuse rings, signup-to-purchase timing, purchase-value
anomalies), not bank-transfer/UPI fraud.

Pipeline: load Fraud_Data.csv + IpAddress_to_Country.csv -> build leakage-safe
features (ml.data_pipeline.ecommerce_features) -> chronological 70/15/15 split
on purchase_time -> fit categorical encoding + class weight on TRAIN ONLY ->
XGBoost with scale_pos_weight + early stopping -> validation-tuned threshold,
frozen before test -> isotonic calibration kept only if it measurably lowers
validation Brier score -> evaluate on the untouched test set (PR-AUC as
primary metric, plus ROC-AUC/precision/recall/F1/confusion matrix/FPR/fraud
capture rate/alerts-per-1000/Brier) -> compare against a simple baseline.

Run: python3 ml/models/train_fraud_model.py
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    confusion_matrix,
    precision_recall_curve,
    precision_recall_fscore_support,
    roc_auc_score,
)
from sklearn.preprocessing import StandardScaler

from ml.data_pipeline.ecommerce_features import build_feature_set, load_fraud_data, load_ip_country_map

# Directly observed, leakage-safe numeric/indicator features.
NUMERIC_FEATURE_COLUMNS = [
    "purchase_value",
    "age",
    "seconds_since_signup",
    "purchase_hour",
    "purchase_dayofweek",
    "is_weekend",
    "is_unknown_country",
    "prior_txn_count_on_device",
    "prior_txn_count_on_ip",
    "prior_distinct_users_on_device",
    "prior_distinct_users_on_ip",
    "has_prior_device_activity",
    "has_prior_ip_activity",
]

# source/browser/sex are low-cardinality -> one-hot every value seen in train.
# country has 180+ distinct values -> cap to the most frequent COUNTRY_TOP_K in
# train; anything else (rare or truly unseen at inference) simply gets no
# country_* flag set, which keeps dimensionality bounded and degrades
# gracefully instead of erroring (see one_hot_encode).
FULL_CATEGORY_COLUMNS = ["source", "browser", "sex"]
CAPPED_CATEGORY_COLUMNS = ["country"]
COUNTRY_TOP_K = 15

# Degenerate in this dataset: Fraud_Data.csv has exactly one purchase per
# user_id (151,112 rows, 151,112 distinct user_ids), so user-level velocity
# features are always cold-start / constant and carry no training signal.
# ecommerce_features.py still computes them correctly for any dataset that
# *does* have repeat purchasers; they are omitted from the trained model here
# rather than trained on zero variance. See docs/DATASETS.md for detail.
DEGENERATE_FEATURE_COLUMNS = [
    "user_prior_txn_count",
    "time_since_user_prev_txn_seconds",
    "purchase_value_vs_user_avg_ratio",
    "has_user_history",
]

LABEL = "class"
BASELINE_FEATURE_COLUMNS = ["purchase_value", "age", "seconds_since_signup", "purchase_hour", "is_weekend"]

MODEL_VERSION = "ecommerce-xgb-v1"
DEFAULT_FRAUD_DATA_PATH = "data/raw/fraud_ecommerce/Fraud_Data.csv"
DEFAULT_IP_COUNTRY_PATH = "data/raw/fraud_ecommerce/IpAddress_to_Country.csv"
MODEL_PATH = "ml/models/fraud_model.json"
META_PATH = "ml/models/fraud_model_meta.json"
METRICS_PATH = "ml/evaluation/fraud_metrics.json"
REPORT_PATH = "ml/evaluation/fraud_report.md"

THRESHOLD_SWEEP_OPTIONS = [0.3, 0.5, 0.7, 0.9]

XGB_PARAMS = dict(
    n_estimators=400,
    max_depth=5,
    learning_rate=0.08,
    subsample=0.8,
    colsample_bytree=0.8,
    min_child_weight=2.0,
    reg_lambda=1.0,
    objective="binary:logistic",
    eval_metric="aucpr",
    tree_method="hist",
    random_state=42,
    n_jobs=-1,
)


def build_matrix(fraud_data_path: str, ip_country_path: str) -> pd.DataFrame:
    """Load the raw dataset and build the full leakage-safe feature frame."""

    df = load_fraud_data(fraud_data_path)
    ranges = load_ip_country_map(ip_country_path)
    return build_feature_set(df, ranges).reset_index(drop=True)


def time_split(feats: pd.DataFrame, train_frac: float = 0.70, val_frac: float = 0.15):
    """Chronological 70/15/15 split on purchase_time (no future leakage)."""

    sorted_times = feats["purchase_time"].sort_values(kind="mergesort").to_numpy()
    n = len(sorted_times)
    train_cut = sorted_times[int(train_frac * n)]
    val_cut = sorted_times[int((train_frac + val_frac) * n)]
    if val_cut <= train_cut:
        val_cut = train_cut + np.timedelta64(1, "s")

    train = feats[feats["purchase_time"] <= train_cut]
    val = feats[(feats["purchase_time"] > train_cut) & (feats["purchase_time"] <= val_cut)]
    test = feats[feats["purchase_time"] > val_cut]
    for name, part in (("train", train), ("val", val), ("test", test)):
        if part.empty or part[LABEL].sum() == 0:
            raise ValueError(f"Split '{name}' is empty or has no fraud positives; adjust fractions.")
    return train, val, test, pd.Timestamp(train_cut), pd.Timestamp(val_cut)


def fit_categories(train: pd.DataFrame) -> dict[str, list[str]]:
    """Learn one-hot category values from TRAIN ONLY."""

    categories: dict[str, list[str]] = {}
    for column in FULL_CATEGORY_COLUMNS:
        categories[column] = sorted(str(v) for v in train[column].dropna().unique().tolist())
    for column in CAPPED_CATEGORY_COLUMNS:
        top = train[column].value_counts().head(COUNTRY_TOP_K).index.tolist()
        categories[column] = sorted(str(v) for v in top)
    return categories


def one_hot_encode(df: pd.DataFrame, categories: dict[str, list[str]]) -> tuple[pd.DataFrame, list[str]]:
    """One-hot encode using ONLY category values learned from train.

    A value absent from ``categories`` (unseen at fit time, or outside the
    capped top-K) produces an all-zero row for that column's dummies instead
    of raising -- unseen categories degrade gracefully rather than crashing.
    """

    encoded = df.copy()
    dummy_columns: list[str] = []
    for column, values in categories.items():
        for value in values:
            dummy_name = f"{column}_{value}"
            encoded[dummy_name] = (encoded[column].astype("string") == value).astype("int8")
            dummy_columns.append(dummy_name)
    return encoded, dummy_columns


def best_f1_threshold(y_true: np.ndarray, proba: np.ndarray) -> float:
    """Threshold that maximizes F1 on the validation set."""

    precision, recall, thresholds = precision_recall_curve(y_true, proba)
    if len(thresholds) == 0:
        return 0.5
    f1 = 2 * precision[:-1] * recall[:-1] / (precision[:-1] + recall[:-1] + 1e-12)
    return float(thresholds[int(np.nanargmax(f1))])


def train_model(train: pd.DataFrame, val: pd.DataFrame, features: list[str]) -> xgb.XGBClassifier:
    y_train = train[LABEL].to_numpy()
    pos = max(int(y_train.sum()), 1)
    neg = int((y_train == 0).sum())
    model = xgb.XGBClassifier(
        scale_pos_weight=neg / pos,
        early_stopping_rounds=40,
        **XGB_PARAMS,
    )
    model.fit(
        train[features], y_train,
        eval_set=[(val[features], val[LABEL].to_numpy())],
        verbose=False,
    )
    return model


def calibrate_if_helpful(
    val_y: np.ndarray, val_proba: np.ndarray
) -> tuple[IsotonicRegression | None, bool, float, float]:
    """Fit isotonic calibration on validation; keep it only if Brier improves."""

    iso = IsotonicRegression(out_of_bounds="clip")
    iso.fit(val_proba, val_y)
    calibrated = iso.predict(val_proba)
    brier_before = float(brier_score_loss(val_y, val_proba))
    brier_after = float(brier_score_loss(val_y, calibrated))
    used = brier_after < brier_before - 1e-4
    return (iso if used else None), used, brier_before, brier_after


def apply_calibration(iso: IsotonicRegression | None, proba: np.ndarray) -> np.ndarray:
    return iso.predict(proba) if iso is not None else proba


def evaluate(y_true: np.ndarray, proba: np.ndarray, threshold: float) -> dict:
    y_pred = (proba >= threshold).astype(int)
    precision, recall, f1, _ = precision_recall_fscore_support(
        y_true, y_pred, average="binary", zero_division=0
    )
    tn, fp, fn, tp = confusion_matrix(y_true, y_pred, labels=[0, 1]).ravel()
    n = len(y_true)
    return {
        "threshold": float(threshold),
        "rows": int(n),
        "fraud": int(y_true.sum()),
        "pr_auc": float(average_precision_score(y_true, proba)),
        "roc_auc": float(roc_auc_score(y_true, proba)),
        "precision": float(precision),
        "recall": float(recall),
        "f1": float(f1),
        "confusion_matrix": {"tn": int(tn), "fp": int(fp), "fn": int(fn), "tp": int(tp)},
        "false_positive_rate": float(fp / (fp + tn)) if (fp + tn) else 0.0,
        "fraud_capture_rate": float(tp / (tp + fn)) if (tp + fn) else 0.0,
        "alerts_per_1000": float((tp + fp) / n * 1000) if n else 0.0,
        "brier_score": float(brier_score_loss(y_true, proba)),
    }


def shap_importance(model: xgb.XGBClassifier, x: pd.DataFrame, features: list[str], sample: int = 3000) -> list[dict]:
    import shap

    subset = x.sample(min(sample, len(x)), random_state=42)
    values = shap.TreeExplainer(model).shap_values(subset)
    mean_abs = np.abs(values).mean(axis=0)
    ranked = sorted(zip(features, mean_abs), key=lambda kv: -kv[1])
    return [{"feature": f, "mean_abs_shap": float(v)} for f, v in ranked]


def run_baseline(train: pd.DataFrame, val: pd.DataFrame, test: pd.DataFrame) -> dict:
    """Simple baseline: logistic regression over directly observed purchase
    attributes only -- no device/IP history engineering."""

    scaler = StandardScaler().fit(train[BASELINE_FEATURE_COLUMNS])
    clf = LogisticRegression(class_weight="balanced", max_iter=1000, random_state=42)
    clf.fit(scaler.transform(train[BASELINE_FEATURE_COLUMNS]), train[LABEL].to_numpy())

    val_proba = clf.predict_proba(scaler.transform(val[BASELINE_FEATURE_COLUMNS]))[:, 1]
    threshold = best_f1_threshold(val[LABEL].to_numpy(), val_proba)
    test_proba = clf.predict_proba(scaler.transform(test[BASELINE_FEATURE_COLUMNS]))[:, 1]

    return {
        "label": "baseline logistic regression (purchase attributes only, no device/IP history)",
        "features": BASELINE_FEATURE_COLUMNS,
        "threshold": threshold,
        "metrics": {
            "validation": evaluate(val[LABEL].to_numpy(), val_proba, threshold),
            "test": evaluate(test[LABEL].to_numpy(), test_proba, threshold),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fraud-data", default=DEFAULT_FRAUD_DATA_PATH)
    parser.add_argument("--ip-country", default=DEFAULT_IP_COUNTRY_PATH)
    parser.add_argument("--root", default=".", help="repo root for output paths")
    args = parser.parse_args()
    root = Path(args.root).resolve()

    start = time.time()
    print("Building e-commerce feature matrix ...")
    feats = build_matrix(args.fraud_data, args.ip_country)
    print(f"  {len(feats):,} rows, {int(feats[LABEL].sum()):,} fraud "
          f"({100 * feats[LABEL].mean():.3f}%)")

    train, val, test, train_cut, val_cut = time_split(feats)
    split_meta = {
        "train_max_purchase_time": train_cut.isoformat(),
        "val_max_purchase_time": val_cut.isoformat(),
        "strategy": "chronological_purchase_time",
    }
    print(f"Time split by purchase_time: train<= {train_cut} ({len(train):,}), "
          f"val<= {val_cut} ({len(val):,}), test> {val_cut} ({len(test):,})")

    categories = fit_categories(train)
    train, dummy_columns = one_hot_encode(train, categories)
    val, _ = one_hot_encode(val, categories)
    test, _ = one_hot_encode(test, categories)
    feature_columns = NUMERIC_FEATURE_COLUMNS + dummy_columns

    print("\n== baseline: logistic regression ==")
    baseline = run_baseline(train, val, test)
    b = baseline["metrics"]["test"]
    print(f"  TEST PR-AUC={b['pr_auc']:.4f} ROC-AUC={b['roc_auc']:.4f} "
          f"precision={b['precision']:.3f} recall={b['recall']:.3f} F1={b['f1']:.3f}")

    print(f"\n== final: XGBoost ({len(feature_columns)} features) ==")
    model = train_model(train, val, feature_columns)

    val_proba_raw = model.predict_proba(val[feature_columns])[:, 1]
    iso, calibration_used, brier_before, brier_after = calibrate_if_helpful(
        val[LABEL].to_numpy(), val_proba_raw
    )
    val_proba = apply_calibration(iso, val_proba_raw)
    threshold = best_f1_threshold(val[LABEL].to_numpy(), val_proba)

    test_proba_raw = model.predict_proba(test[feature_columns])[:, 1]
    test_proba = apply_calibration(iso, test_proba_raw)

    val_metrics = evaluate(val[LABEL].to_numpy(), val_proba, threshold)
    test_metrics = evaluate(test[LABEL].to_numpy(), test_proba, threshold)
    threshold_sweep = [
        evaluate(test[LABEL].to_numpy(), test_proba, t)
        for t in sorted(set(THRESHOLD_SWEEP_OPTIONS + [threshold]))
    ]
    importance = shap_importance(model, test[feature_columns], feature_columns)

    print(f"  calibration: {'applied (Brier ' + format(brier_before, '.4f') + ' -> ' + format(brier_after, '.4f') + ')' if calibration_used else 'skipped (no measurable Brier improvement on validation)'}")
    print(f"  TEST PR-AUC={test_metrics['pr_auc']:.4f} ROC-AUC={test_metrics['roc_auc']:.4f} "
          f"precision={test_metrics['precision']:.3f} recall={test_metrics['recall']:.3f} F1={test_metrics['f1']:.3f}")
    print(f"  top features: {[i['feature'] for i in importance[:5]]}")

    (root / "ml/models").mkdir(parents=True, exist_ok=True)
    (root / "ml/evaluation").mkdir(parents=True, exist_ok=True)

    model.save_model(str(root / MODEL_PATH))
    meta = {
        "model_version": MODEL_VERSION,
        "model_path": MODEL_PATH,
        "dataset": "fraud_ecommerce",
        "features": feature_columns,
        "numeric_features": NUMERIC_FEATURE_COLUMNS,
        "categorical_features": categories,
        "excluded_degenerate_features": DEGENERATE_FEATURE_COLUMNS,
        "label_column": LABEL,
        "threshold": threshold,
        "best_iteration": int(model.best_iteration),
        "scale_pos_weight": float(model.get_params()["scale_pos_weight"]),
        "split": split_meta,
        "xgb_params": XGB_PARAMS,
        "calibration": (
            {
                "method": "isotonic",
                "x_thresholds": iso.X_thresholds_.tolist(),
                "y_thresholds": iso.y_thresholds_.tolist(),
                "val_brier_before": brier_before,
                "val_brier_after": brier_after,
            }
            if calibration_used
            else None
        ),
        "trained_at": datetime.now(timezone.utc).isoformat(),
    }
    (root / META_PATH).write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    results = {
        "baseline": baseline,
        "final": {
            "meta": meta,
            "metrics": {"validation": val_metrics, "test": test_metrics},
            "threshold_sweep": threshold_sweep,
            "shap_importance": importance,
        },
    }
    (root / METRICS_PATH).write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    _write_report(root / REPORT_PATH, results)

    print(f"\nSaved model + report. Done in {time.time() - start:.1f}s.")


def _write_report(path: Path, results: dict) -> None:
    baseline, final = results["baseline"], results["final"]
    split = final["meta"]["split"]
    b, f = baseline["metrics"]["test"], final["metrics"]["test"]
    calibration = final["meta"]["calibration"]
    lines = [
        "# Fraud E-commerce Model — Evaluation Report",
        "",
        f"- Trained: {final['meta']['trained_at']}",
        "- Scope: e-commerce PURCHASE fraud (device/IP reuse, signup-to-purchase timing, "
        "purchase-value anomalies) — NOT bank-transfer/UPI fraud.",
        f"- Split: chronological on purchase_time (train<= {split['train_max_purchase_time']}, "
        f"val<= {split['val_max_purchase_time']}, test after).",
        f"- Calibration: {'isotonic, applied (validation Brier ' + format(calibration['val_brier_before'], '.4f') + ' -> ' + format(calibration['val_brier_after'], '.4f') + ')' if calibration else 'not applied (no measurable validation Brier improvement)'}.",
        "",
        "## Baseline vs. final model (held-out test set)",
        "",
        "| Model | Features | Threshold | PR-AUC | ROC-AUC | Precision | Recall | F1 | FPR | Alerts/1000 | Brier |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
        f"| baseline (logistic, purchase attrs only) | {len(baseline['features'])} | {baseline['threshold']:.4f} | "
        f"{b['pr_auc']:.4f} | {b['roc_auc']:.4f} | {b['precision']:.3f} | {b['recall']:.3f} | {b['f1']:.3f} | "
        f"{b['false_positive_rate']:.4f} | {b['alerts_per_1000']:.2f} | {b['brier_score']:.4f} |",
        f"| final (XGBoost, full feature set) | {len(final['meta']['features'])} | {final['meta']['threshold']:.4f} | "
        f"{f['pr_auc']:.4f} | {f['roc_auc']:.4f} | {f['precision']:.3f} | {f['recall']:.3f} | {f['f1']:.3f} | "
        f"{f['false_positive_rate']:.4f} | {f['alerts_per_1000']:.2f} | {f['brier_score']:.4f} |",
        "",
        "## Final model — threshold sweep (held-out test set)",
        "",
        "| Threshold | Precision | Recall | F1 | FPR | Alerts/1000 |",
        "|---|---|---|---|---|---|",
    ]
    for row in final["threshold_sweep"]:
        lines.append(
            f"| {row['threshold']:.4f} | {row['precision']:.3f} | {row['recall']:.3f} | {row['f1']:.3f} | "
            f"{row['false_positive_rate']:.4f} | {row['alerts_per_1000']:.2f} |"
        )
    cm = f["confusion_matrix"]
    lines += [
        "",
        "## Final model detail",
        "",
        f"- Test rows {f['rows']:,}, fraud {f['fraud']:,}; frozen threshold {final['meta']['threshold']:.4f} "
        f"(tuned on validation only); best_iteration {final['meta']['best_iteration']}.",
        f"- Confusion (tn, fp, fn, tp): {cm['tn']}, {cm['fp']}, {cm['fn']}, {cm['tp']}.",
        f"- Fraud capture rate {f['fraud_capture_rate']:.3f}; false positive rate {f['false_positive_rate']:.4f}; "
        f"{f['alerts_per_1000']:.2f} alerts per 1,000 transactions.",
        f"- Top SHAP features: {', '.join(i['feature'] for i in final['shap_importance'][:5])}.",
        "",
        "## Known limitations",
        "",
        "- Fraud_Data.csv has exactly one purchase per user_id, so user-level velocity "
        f"features ({', '.join(results['final']['meta']['excluded_degenerate_features'])}) "
        "are always cold-start and were excluded from training; the pipeline still "
        "computes them for any future dataset with repeat purchasers.",
        "- `country` is capped to the most frequent values seen in training; rarer/unseen "
        "countries fall back to no country flag rather than an explicit 'other' signal.",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
