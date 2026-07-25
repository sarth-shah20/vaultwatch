# Fraud E-commerce Model — Evaluation Report

- Trained: 2026-07-25T18:23:52.614401+00:00
- Scope: e-commerce PURCHASE fraud (device/IP reuse, signup-to-purchase timing, purchase-value anomalies) — NOT bank-transfer/UPI fraud.
- Split: chronological on purchase_time (train<= 2015-08-05T11:07:00, val<= 2015-09-14T02:14:58, test after).
- Calibration: isotonic, applied (validation Brier 0.1408 -> 0.0413).

## Baseline vs. final model (held-out test set)

| Model | Features | Threshold | PR-AUC | ROC-AUC | Precision | Recall | F1 | FPR | Alerts/1000 | Brier |
|---|---|---|---|---|---|---|---|---|---|---|
| baseline (logistic, purchase attrs only) | 5 | 0.3076 | 0.0442 | 0.4828 | 0.040 | 0.135 | 0.062 | 0.1547 | 153.80 | 0.0767 |
| final (XGBoost, full feature set) | 38 | 0.1996 | 0.1255 | 0.6451 | 0.230 | 0.339 | 0.274 | 0.0545 | 67.46 | 0.0410 |

## Final model — threshold sweep (held-out test set)

| Threshold | Precision | Recall | F1 | FPR | Alerts/1000 |
|---|---|---|---|---|---|
| 0.1996 | 0.230 | 0.339 | 0.274 | 0.0545 | 67.46 |
| 0.3000 | 0.339 | 0.076 | 0.125 | 0.0071 | 10.28 |
| 0.5000 | 0.000 | 0.000 | 0.000 | 0.0000 | 0.00 |
| 0.7000 | 0.000 | 0.000 | 0.000 | 0.0000 | 0.00 |
| 0.9000 | 0.000 | 0.000 | 0.000 | 0.0000 | 0.00 |

## Final model detail

- Test rows 22,666, fraud 1,034; frozen threshold 0.1996 (tuned on validation only); best_iteration 11.
- Confusion (tn, fp, fn, tp): 20454, 1178, 683, 351.
- Fraud capture rate 0.339; false positive rate 0.0545; 67.46 alerts per 1,000 transactions.
- Top SHAP features: seconds_since_signup, prior_txn_count_on_device, prior_txn_count_on_ip, has_prior_ip_activity, prior_distinct_users_on_device.

## Known limitations

- Fraud_Data.csv has exactly one purchase per user_id, so user-level velocity features (user_prior_txn_count, time_since_user_prev_txn_seconds, purchase_value_vs_user_avg_ratio, has_user_history) are always cold-start and were excluded from training; the pipeline still computes them for any future dataset with repeat purchasers.
- `country` is capped to the most frequent values seen in training; rarer/unseen countries fall back to no country flag rather than an explicit 'other' signal.
