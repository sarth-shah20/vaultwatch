# VaultWatch Frontend

React + Tailwind + Vite operations workspace for two independent security
pipelines.

## Product layout

The two tabs at the top are the primary separation boundary:

- **Employees · Insider threat** — CERT/Isolation Forest alerts.
- **Customers · Transaction fraud** — FraudCom/XGBoost alerts.

Each tab uses the same SOC workflow without mixing evidence between domains:

1. The left queue lists alerts in descending model-risk order.
2. Each alert is reduced to its risk score, employee/account, log excerpt, and
   observed time.
3. Selecting an alert opens its dedicated workspace on the right.
4. The workspace leads with the agent brief and enforced action, shows
   analyst-visible activity logs instead of model features, and keeps secondary
   event context behind a disclosure.
5. The case chat calls `POST /cases/{case_id}/agent/chat` and stays grounded in
   that case and its domain-specific enrichment tools.

Historical cases created before agent enrichment display a clear `not run`
state. New qualifying detections are analyzed automatically once the shared
LiteLLM model is configured.

## Run locally

Prerequisites: Node 18+ and the backend dependencies.

Terminal 1, from the repository root:

```bash
python3 -m uvicorn backend.app.main:app --port 8000
```

Terminal 2, from `frontend/`:

```bash
npm install
npm run dev
```

Open `http://localhost:5173`. Vite proxies the API to `localhost:8000`. For a
different development backend:

```bash
VITE_API_TARGET=http://host:port npm run dev
```

The frontend deliberately does not hold the ingestion API key. Model detections
should enter through trusted server-side ingestion, while analysts use the
browser only for investigation, case chat, and workflow actions.

Live ingestion can include raw analyst-visible entries in `context.logs`.
These entries pass through to the case and agent unchanged; model features and
explanation weights are deliberately not used as a UI fallback.

## Shared agent model

The backend health response reports whether the shared model is configured, and
the case chat shows whether the model is ready.

The frontend needs no code change when the team chooses between Gemma and
Gemini 3.1 Pro; only backend environment variables change.
