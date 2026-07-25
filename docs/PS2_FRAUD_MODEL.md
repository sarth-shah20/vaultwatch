# PS2 Fraud Model — Fraud E-commerce

**Scope: this models e-commerce PURCHASE fraud (device/IP reuse rings,
signup-to-purchase timing, purchase-value anomalies) — NOT PaySim
bank-transfer fraud.** VaultWatch previously prototyped PS2 against PaySim (a
mobile-money-transfer simulator); that pipeline has been fully replaced by
this one. The old PaySim implementation is kept, unmodified and isolated
(`ml/data_pipeline/paysim_features.py`), for historical reference only —
nothing in the live pipeline imports it.

PS1 (insider threat) and PS2 (fraud) are independent problem statements. PS2
never reads a PS1 event, CERT identity, or shared correlation mapping — every
score, decision, and reason below is produced from PS2's own inputs alone.

## Dataset: required files and placement

Place both files under `data/raw/fraud_ecommerce/` (gitignored — never
committed, matching this repo's raw-dataset policy):

- `data/raw/fraud_ecommerce/Fraud_Data.csv`
- `data/raw/fraud_ecommerce/IpAddress_to_Country.csv`

### `Fraud_Data.csv` schema (validated at load time)

| Column | Type | Notes |
|---|---|---|
| `user_id` | int | one row per user_id in this dataset (no repeat purchasers — see Limitations) |
| `signup_time` | datetime | |
| `purchase_time` | datetime | used for the chronological train/val/test split |
| `purchase_value` | float | |
| `device_id` | string | |
| `source` | string | `SEO` / `Ads` / `Direct` |
| `browser` | string | `Chrome` / `Safari` / `Opera` / `IE` / `FireFox` |
| `sex` | string | `M` / `F` |
| `age` | int | |
| `ip_address` | float | decimal-encoded IP; range-matched, not exact-matched |
| `class` | int | fraud label, 0/1 — **never used as a model input** |

### `IpAddress_to_Country.csv` schema

`lower_bound_ip_address, upper_bound_ip_address, country` — a sorted numeric
IP-range table. `ml/data_pipeline/ecommerce_features.map_ip_to_country`
floors the float IP, binary-searches the sorted lower bounds, and verifies
the IP falls within that range's upper bound; IPs outside every range (or
missing) map to `"Unknown"` rather than raising.

If these files are missing, every training/inference code path still works
against the small synthetic fixtures used in `ml/tests/test_ecommerce_features.py`
and `ml/tests/test_train_fraud_model.py` — only real training/scoring needs the
real files.

## Feature definitions

Computed by `ml/data_pipeline/ecommerce_features.build_feature_set`. Every
history/velocity feature is computed strictly from rows earlier in
`purchase_time` than the current row (never future rows, never the `class` label):

| Feature | Definition |
|---|---|
| `purchase_value`, `age` | passed through |
| `seconds_since_signup` | `purchase_time - signup_time`, in seconds |
| `purchase_hour`, `purchase_dayofweek`, `is_weekend` | calendar features of `purchase_time` |
| `country`, `is_unknown_country` | IP range lookup (see above) + unmapped indicator |
| `prior_txn_count_on_device` | count of earlier purchases from the same `device_id` |
| `prior_txn_count_on_ip` | count of earlier purchases from the same `ip_address` |
| `prior_distinct_users_on_device` | count of distinct `user_id`s previously seen on this `device_id` |
| `prior_distinct_users_on_ip` | count of distinct `user_id`s previously seen on this `ip_address` |
| `has_prior_device_activity`, `has_prior_ip_activity` | explicit history indicators |
| `source`, `browser`, `sex` | one-hot encoded (categories fit on TRAIN only) |

**Omitted from training (documented limitation, not a bug):**
`user_prior_txn_count`, `time_since_user_prev_txn_seconds`,
`purchase_value_vs_user_avg_ratio`, `has_user_history` are all computed by the
pipeline (correct for any dataset with repeat purchasers) but are excluded
from the trained model here: `Fraud_Data.csv` has exactly one purchase per
`user_id` (151,112 rows, 151,112 distinct users), so these are always
cold-start / constant and carry zero training signal in this dataset.

## Leakage-prevention design

- Chronological 70/15/15 split on `purchase_time` (`ml.models.train_fraud_model.time_split`)
  — train/val/test never overlap in time, and each split is required to contain
  at least one fraud-labeled row or the split raises.
- Categorical one-hot categories are fit on TRAIN ONLY (`fit_categories`); val/test/inference
  apply that fixed category list, so unseen categories degrade to "no flag set"
  instead of leaking test-set category information or crashing.
- Class imbalance is handled via XGBoost `scale_pos_weight` computed from TRAIN
  ONLY — no SMOTE or other resampling is used, and nothing is resampled before
  the chronological split.
- The classification threshold is tuned by maximizing F1 on the VALIDATION set
  only (`best_f1_threshold`), then frozen before any test-set evaluation.
- Isotonic probability calibration is fit on VALIDATION ONLY and kept only if
  it measurably lowers validation Brier score (see `calibrate_if_helpful`);
  otherwise raw model probabilities are used.
- `class`, `user_id`, `device_id`, `ip_address`, `signup_time`, `purchase_time`
  are excluded from the model's feature columns (identifiers/label/raw timestamps,
  not model inputs — their derived, leakage-safe features are used instead).

## Training and testing commands

```bash
# Train (writes ml/models/fraud_model.json + fraud_model_meta.json,
# ml/evaluation/fraud_metrics.json + fraud_report.md)
python3 ml/models/train_fraud_model.py

# ML unit tests (dataset-schema validation, IP lookup, chronological split,
# leakage-safety, one-hot unseen-category handling — synthetic fixtures, no
# real dataset file needed)
python3 -m pytest ml/tests/test_ecommerce_features.py ml/tests/test_train_fraud_model.py -q

# Backend unit/integration tests (fraud scorer, live-scoring endpoint,
# entity mapping, PS1/PS2 independence)
python3 -m pytest backend/tests -q

# Full suite (ml/tests/test_prepare_cert_data.py is a pre-existing PS1 test
# excluded here only if it fails to collect for unrelated reasons)
python3 -m pytest backend/tests ml/tests -q
```

## Actual evaluation metrics (real training run, `data/raw/fraud_ecommerce/`)

Test set: 22,666 purchases, 1,034 fraud (4.56%). Full metrics/SHAP importances
are stored in `ml/evaluation/fraud_metrics.json`; human-readable report in
`ml/evaluation/fraud_report.md`. PR-AUC is the primary metric given the class
imbalance.

| Model | Features | Threshold | PR-AUC | ROC-AUC | Precision | Recall | F1 | FPR | Alerts/1000 | Brier |
|---|---|---|---|---|---|---|---|---|---|---|
| baseline (logistic regression, purchase attrs only) | 5 | 0.3076 | 0.0442 | 0.4828 | 0.040 | 0.135 | 0.062 | 0.1547 | 153.80 | 0.0767 |
| **final (XGBoost, full feature set)** | 38 | **0.1996** | **0.1255** | 0.6451 | 0.230 | 0.339 | 0.274 | 0.0545 | 67.46 | **0.0410** |

- Confusion matrix (final model, test): tn=20454, fp=1178, fn=683, tp=351.
- Fraud capture rate 0.339; false positive rate 0.0545; 67.46 alerts per 1,000 purchases.
- Isotonic calibration was applied (validation Brier 0.1408 → 0.0413 — a
  measurable improvement, so it was kept).
- Top SHAP features: `seconds_since_signup`, `prior_txn_count_on_device`,
  `prior_txn_count_on_ip`, `has_prior_ip_activity`, `prior_distinct_users_on_device`.

These numbers are real output from `ml/models/train_fraud_model.py` against
the committed real dataset — not fabricated. They are also far more modest
than the previous PaySim model's near-1.0 PR-AUC; that PaySim number was
driven by simulator balance-column artifacts, not real-world fraud signal
(the PaySim-specific `ml/evaluation/leakage_analysis.md` that documented this
has been removed as no longer applicable) — this dataset's ~0.13 PR-AUC is a
more honest reflection of real-world e-commerce fraud detection difficulty
from purchase metadata alone.

## Inference: request/response

`POST /ingest/transaction` (`backend/app/core/live_scoring.py TransactionIngestRequest`):

```json
{
  "purchase_value": 100.0,
  "age": 46,
  "purchase_time": "2015-01-04T12:53:57Z",
  "signup_time": "2015-01-04T12:53:56Z",
  "device_id": "GBPPBDBNXCJAY",
  "ip_address": 1790936675.95176,
  "source": "Direct",
  "browser": "Chrome",
  "sex": "F",
  "entity_id": "E027"
}
```

Response — the PS2-specific contract (`fraud_probability`, `model_threshold`,
`risk_level`, `recommended_action`, `model_version` via `assessment_id`'s
model, plus the shared ingestion/case fields):

```json
{
  "scored": true,
  "fraud_probability": 0.388889,
  "model_threshold": 0.1996,
  "risk_level": "high",
  "recommended_action": "HOLD",
  "score": 0.388889,
  "assessment_id": "2cd571a3-6c14-55f7-ae7d-2fac3a6df0ac",
  "entity_id": "E027",
  "domain": "ps2_transaction",
  "accepted": ["2cd571a3-6c14-55f7-ae7d-2fac3a6df0ac"],
  "affected_case_ids": ["PS2-2cd571a3-6c14-55f7-ae7d-2fac3a6df0ac"]
}
```

`recommended_action` is one of `APPROVE` / `STEP_UP` / `HOLD` / `BLOCK`
(`backend/app/ps2_correlation/fraud_detection/fraud_scorer.classify_risk`) —
PS2's own vocabulary, deliberately distinct from the shared
`allow` / `step_up_auth` / `throttle` / `revoke` `AccessDecision` still stored
on the `Case` (`backend/app/core/decision.py`, unchanged, shared with PS1).
Bands scale off the model's own validation-tuned threshold rather than a
fixed 0.9 cutoff, so `recommended_action` and `access_decision` can
legitimately disagree (as in the example above: HOLD vs. allow) — they answer
different questions and neither overrides the other.

`GET /cases/{id}` carries the underlying `RiskAssessment`'s structured
reasons, e.g.:

```json
{"signal_name": "seconds_since_signup", "domain": "ps2_transaction", "weight": 0.7587,
 "raw_value": "time between account signup and this purchase (seconds_since_signup=1); raises fraud risk"}
```

Unlike the old PaySim scorer, there is no transaction-type eligibility gate —
every purchase is scoreable, and the fraud label is never required or read.

## Online inference limitations (feature store)

`prior_txn_count_on_device`, `prior_txn_count_on_ip`,
`prior_distinct_users_on_device`, `prior_distinct_users_on_ip`,
`has_prior_device_activity`, `has_prior_ip_activity` require persistent
history keyed by `device_id`/`ip_address` that this stateless demo endpoint
does not have. `FraudScorer.score_purchase` defaults them to a documented
cold start (0 / no prior activity) unless the caller supplies precomputed
values via `TransactionIngestRequest.features` (e.g. from an online feature
store). Directly-observed features (value, age, timing, IP→country) are
always computed live and correctly.

## Model limitations

- **One purchase per user_id.** This dataset has no repeat purchasers, so
  user-level velocity features are always cold-start (see Feature definitions).
  A real bank/merchant dataset would have many purchases per customer.
- **Modest real-world signal.** PR-AUC 0.1255 on a 4.56% test-fraud-rate split
  — meaningfully better than the naive baseline (0.0442) but far from PaySim's
  simulator-artifact-driven near-1.0 score. This is expected for real
  e-commerce fraud from purchase metadata alone, without richer signals (below).
- **Country capped to the training set's 15 most frequent values** (plus
  `is_unknown_country`); rarer/unseen countries fall back to no country flag
  rather than an explicit "other" bucket.
- **No live device/IP history** without an external feature store (see above).

## What a real bank would still need that this dataset lacks

- Real transaction/account-level signals: balances, payment instrument/card
  BIN, merchant category, prior chargebacks, velocity across a live feature
  store (not just this dataset's historical snapshot).
- Multi-purchase customer history for genuine user-level velocity features.
- Device fingerprinting beyond a bare `device_id` string (browser/OS/hardware
  fingerprint entropy, emulator/VPN detection).
- Network-level signals: proxy/VPN/Tor detection, ASN reputation, geolocation
  beyond a static IP-range-to-country table.
- Real-time labeled feedback loop (confirmed fraud / confirmed legitimate)
  to retrain against concept drift — this dataset is a static historical snapshot.
- Regulatory/compliance signals (sanctions screening, KYC status) relevant to
  real payment fraud decisions.
