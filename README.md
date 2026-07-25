# VaultWatch

VaultWatch is an agent-assisted security operations workspace for two
independent banking risk pipelines:

- **Employees / insider risk:** CERT behavioral data → Isolation Forest →
  insider-threat SOC agent.
- **Customers / transaction fraud:** FraudCom-ready transaction data → XGBoost
  → fraud SOC agent.

Both agents use one shared LLM through LiteLLM, but each pipeline has its own
prompt, tool allow-list, evidence, cases, and workflow. Employee and customer
evidence is never fused.

## What changed on this feature branch

### 1. Independent ML-to-agent pipelines

The previous cross-domain correlation flow has been replaced with two
independent detection and investigation paths:

```text
CERT behavioral window
  → Isolation Forest
  → insider SOC agent
  → deterministic access decision
  → employee case

FraudCom transaction row
  → XGBoost + SHAP
  → fraud SOC agent
  → deterministic access decision
  → customer case
```

The ML detector remains the enforcement input. The agent adds investigation
context and an advisory recommendation; it cannot silently modify the model
score or enforced action.

### 2. LiteLLM SOC agents

`backend/app/agents/` adds:

- a shared LiteLLM orchestration layer;
- separate insider and fraud analyst configurations;
- bounded tool-calling loops;
- structured agent results and audit metadata;
- case-grounded analyst chat;
- fail-safe behavior when the model or a tool is unavailable.

The insider agent can consult employee/IAM, asset, indicator, and earlier
employee-case context. The fraud agent can consult account/KYC, beneficiary,
indicator, and earlier fraud-case context. Neither agent can query the other
domain's case history.

### 3. Shared model, provider still configurable

Both agents and both chat experiences use `VAULTWATCH_LITELLM_MODEL`. The final
provider is intentionally not hard-coded because the team is choosing between:

- Gemini 3.1 Pro through the Gemini API;
- Gemma through a local or hosted Ollama-compatible endpoint.

Changing the provider does not require frontend or pipeline code changes.

### 4. FraudCom-ready transaction scorer

The transaction scorer now reads dataset and eligibility behavior from model
metadata instead of assuming PaySim everywhere. A FraudCom hand-off needs:

1. the trained XGBoost artifact;
2. its ordered feature list;
3. the alert threshold;
4. the dataset/model version;
5. optional eligible transaction types.

The currently committed demonstration snapshots may still identify PaySim.
They are legacy demo data and will be replaced when the FraudCom artifact and
prepared rows are available.

### 5. Structured agent analysis on every case

The shared assessment contract now supports:

- agent run status;
- analyst verdict and confidence;
- human-readable summary;
- cited enrichment evidence;
- tools consulted;
- recommended action;
- provider/model audit information;
- error details when enrichment is unavailable;
- analyst-visible event context.

Detections continue to persist when agent enrichment is disabled or fails.

### 6. Raw analyst-log transport

Live ingestion accepts analyst-visible log objects through `context.logs`.
These logs are stored with the case and are available to both the SOC agent and
the frontend.

```json
{
  "user_id": "CET3786",
  "event_time": "2031-01-01T09:42:09Z",
  "features": {},
  "context": {
    "session_id": "SESSION-27",
    "logs": [
      {
        "timestamp": "2031-01-01T09:41:55Z",
        "event": "USB device connected",
        "device_id": "USB-19",
        "hostname": "WKSTN-027"
      }
    ]
  }
}
```

`context.logs` must contain operational event or transaction data, not ML
features, SHAP values, robust-z scores, or explanation weights.

The older committed case snapshots did not preserve their original raw event
rows. For those cases, the frontend shows only retained event metadata such as
activity type, event time, monitoring window, and transaction balances. It does
not fabricate missing logs and does not expose model-debugging text as a
substitute.

### 7. New analyst frontend

The React frontend was rebuilt as a minimal investigation workspace:

- two primary tabs: **Employees** and **Customers**;
- independent, risk-sorted alert queues;
- readable identities such as `Employee CET3786`;
- compact activity-log previews instead of model feature names;
- a focused case header with the enforced action;
- agent brief and agent chat combined into one surface;
- raw activity/transaction logs in a dedicated log pane;
- secondary event metadata hidden behind an expandable disclosure;
- acknowledge, escalate, and dismiss workflow actions;
- light editorial visual system with separate employee and customer accents;
- responsive desktop and mobile layouts.

The UI deliberately does not display robust-z values, SHAP weights, feature
keys, or model percentages to an analyst.

## Architecture

```mermaid
flowchart LR
    subgraph Employees["Employee pipeline"]
        CERT["CERT behavioral window"] --> IF["Isolation Forest"]
        IF --> IA["Insider SOC agent"]
        IT["IAM / HR / asset / indicator tools"] --> IA
        IA --> EC["Employee case"]
    end

    subgraph Customers["Customer pipeline"]
        FC["FraudCom transaction row"] --> XGB["XGBoost + SHAP"]
        XGB --> FA["Fraud SOC agent"]
        FT["Account / KYC / beneficiary / indicator tools"] --> FA
        FA --> CC["Customer case"]
    end

    LLM["Shared LiteLLM model"] --> IA
    LLM --> FA
    EC --> UI["VaultWatch analyst workspace"]
    CC --> UI
```

The pipelines share infrastructure and a model provider, not domain evidence.

## Repository map

```text
backend/app/
  agents/
    soc_analyst.py       LiteLLM orchestration and independent analyst agents
    tools.py             bounded, read-only enrichment tools
  core/
    live_scoring.py      prepared-row scoring, event context, agent execution
    case_ingestion.py    validation, decisioning, and case creation
    case_store.py        SQLite-backed case and feedback storage
  ps2_correlation/
    fraud_detection/     dataset-aware XGBoost scorer
  shared/
    entities.py          domain entities including agent analysis
    assessment_schema.py versioned API transport schema
  main.py                FastAPI routes

frontend/src/
  App.jsx                two-tab alert queue and application shell
  components/
    AgentWorkspace.jsx   case brief, activity log, actions, and agent chat
  lib/
    activity.js          analyst-safe log formatting
    api.js               backend client
    model.js             domain and decision vocabulary

docs/
  AGENT_PIPELINE.md      model configuration and FraudCom hand-off
  LIVE_SCORING.md        live scoring boundary and request contracts
  ARCHITECTURE.md        wider system context
```

## API changes

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/health` | API, case count, and shared-agent configuration status |
| `GET` | `/cases` | list independent employee or customer cases |
| `GET` | `/cases/{case_id}` | retrieve one case and its agent analysis |
| `POST` | `/cases/{case_id}/feedback` | acknowledge, escalate, or dismiss |
| `POST` | `/cases/{case_id}/agent/chat` | case-grounded conversation with the domain agent |
| `POST` | `/ingest/behavioral` | score a prepared CERT window, enrich, and store |
| `POST` | `/ingest/transaction` | score a prepared transaction, enrich, and store |
| `POST` | `/assessments` | ingest externally scored assessment envelopes |

Protected ingestion routes use `X-Ingestion-API-Key`. The browser never stores
the ingestion credential.

## Model configuration

Install dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
```

Gemini 3.1 Pro:

```bash
export VAULTWATCH_LITELLM_MODEL=gemini/gemini-3.1-pro-preview
export GEMINI_API_KEY=your-key
export VAULTWATCH_INGESTION_API_KEY=your-ingestion-key
```

Gemma through Ollama:

```bash
export VAULTWATCH_LITELLM_MODEL=ollama/gemma3:12b
export VAULTWATCH_LITELLM_API_BASE=http://localhost:11434
export VAULTWATCH_INGESTION_API_KEY=your-ingestion-key
```

Run the backend:

```bash
python3 -m uvicorn backend.app.main:app --port 8000
```

If no model is configured, ML scoring, case creation, deterministic decisions,
and workflow actions continue to work. Agent analysis and chat report that the
shared model is unavailable.

Additional environment variables are documented in
[`docs/AGENT_PIPELINE.md`](docs/AGENT_PIPELINE.md).

## Frontend

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`. Vite proxies API calls to
`http://localhost:8000`.

Production build:

```bash
cd frontend
npm run build
```

## Tests

Run the complete backend suite from the repository root:

```bash
PYTHONPATH=. .venv/bin/pytest -q backend/tests
```

Focused tests for the agent and live-ingestion paths:

```bash
PYTHONPATH=. .venv/bin/pytest -q \
  backend/tests/test_soc_analyst.py \
  backend/tests/test_ingest_behavioral.py \
  backend/tests/test_ingest_transaction.py
```

The feature implementation was validated with:

- frontend production build;
- `git diff --check`;
- 15 focused agent/live-ingestion tests;
- the complete backend suite from the earlier pipeline integration pass.

## Remaining team decisions

- Select the shared model: Gemini 3.1 Pro or Gemma.
- Replace the legacy transaction demo snapshot and model artifact with the
  teammate's FraudCom output.
- Map FraudCom raw transaction fields into `context.logs`.
- Replace the JSON demo enrichment adapter with real read-only IAM, HR, EDR,
  SIEM, threat-intelligence, and core-banking connectors for production.

## Important boundaries

- Employee and customer pipelines are independent.
- Agent recommendations are advisory.
- Enforcement remains deterministic.
- Tool access is read-only and domain-scoped.
- Raw logs and model features are different data contracts.
- Historical data gaps are shown honestly rather than filled with fabricated
  events.
