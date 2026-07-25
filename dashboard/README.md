# VaultWatch Analyst Dashboard (Streamlit)

A thin analyst console that consumes the VaultWatch API (`backend/app/main.py`)
and renders per-domain `Case` records. PS1 (insider threat) and PS2 (fraud) are
independent detectors — no cross-domain correlation.

## What it shows
- Header metrics: total cases, revoke decisions, PS1 case count, PS2 case count.
- Bar chart of cases by access decision.
- Per-case **case file**: domain, score, status, and its reasons.
- **Analyst actions** — Acknowledge / Escalate / Dismiss (with reason) — which POST
  to the API, drive the alert lifecycle, and (on dismiss) suppress the entity.

## Run
From the repo root, in two terminals:
```
# 1) API
uvicorn backend.app.main:app --reload

# 2) Dashboard  (VAULTWATCH_API overrides the API URL if not localhost:8000)
streamlit run dashboard/app.py
```

## Layout
- `client.py` — thin, testable API client + data-shaping helpers (`summarize`,
  `reasons_by_domain`). An httpx client can be injected for tests.
- `app.py` — the Streamlit UI (kept thin; logic lives in `client.py`).

Install: `pip install -r dashboard/requirements.txt`.
