# Trained fraud model artifact

The trained Fraud E-commerce model is **committed directly** to this folder
for team handoff, so teammates can load and score without retraining:

| File | What it is |
|---|---|
| `fraud_model.json` | XGBoost booster (see `docs/PS2_FRAUD_MODEL.md` for metrics) |
| `fraud_model_meta.json` | Feature list (numeric + one-hot categorical), fit categories, tuned threshold, calibration, split, params |

The previous PaySim-era `fraud_model_hardened.json` / `fraud_model_hardened_meta.json`
dual-model setup has been removed — that split existed only to separate PaySim's
raw-balance-column artifacts from its behavioral features, which has no
equivalent in this dataset.

## Loading a model

```python
from backend.app.ps2_correlation.fraud_detection import FraudScorer

scorer = FraudScorer(root=".")
```

The scorer reads the feature list, fit categories, threshold, and calibration
knots from `fraud_model_meta.json`.

## Regenerating

Place `Fraud_Data.csv` and `IpAddress_to_Country.csv` under
`data/raw/fraud_ecommerce/` (see `docs/DATASETS.md`), then:

```bash
python3 ml/models/train_fraud_model.py
```

Fixed random seeds make the results reproducible. Other `*.json` files
written under `ml/models/` remain gitignored; only the two files above are
tracked.
