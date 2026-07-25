# PS2 — Fraud Detection & Explainability Layer

- `fraud_detection/` — Fraud E-commerce-based fraud pattern models (see `docs/PS2_FRAUD_MODEL.md`)
- `correlation_engine/` — optional Kafka transport adapter for case ingestion; not on the live HTTP path, no cross-domain correlation
- `explainability/` — structured reason generation for every alert

PS1 and PS2 are independent problem statements: each produces its own case
from its own score, with no cross-domain fusion or corroboration.

See docs/ARCHITECTURE.md, docs/FEATURES.md, and docs/PS2_FRAUD_MODEL.md for full spec.
