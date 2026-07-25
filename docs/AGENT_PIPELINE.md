# Independent ML → SOC Agent Pipelines

## Runtime architecture

```text
CERT prepared behavioral window
  → Isolation Forest + calibrated anomaly percentile + deviation reasons
  → insider-threat SOC agent (LiteLLM)
      tools: IAM/HR entity context, asset context, indicator reputation,
             earlier VaultWatch cases
  → RiskAssessment.agent_analysis
  → deterministic allow / throttle / step-up / revoke policy
  → PS1 case

FraudCom prepared transaction row
  → XGBoost probability + SHAP reasons
  → transaction-fraud SOC agent (LiteLLM)
      tools: account/KYC/beneficiary context, indicator reputation,
             earlier VaultWatch cases
  → RiskAssessment.agent_analysis
  → deterministic allow / throttle / step-up / revoke policy
  → PS2 case
```

The flows are independent. They do not share prompts or domain-only tools, and
the agent is explicitly told not to fuse the two problem statements. Shared
code is limited to orchestration, audit schema, entity identity, and safe tool
execution.

## Why the agent is after the model

The detector remains the fast, repeatable first stage. It emits its score and
structured reasons before any LLM runs. The SOC agent then sees that output and
can retrieve facts excluded from the training data, such as:

- IAM role, employment status, HR flags, or an approved change window;
- asset criticality, ownership, and data classification;
- beneficiary/account age, KYC status, watchlist, or mule-risk context;
- IP/device reputation;
- previous case outcomes for the same entity.

The agent returns a bounded verdict (`benign`, `suspicious`, `malicious`, or
`needs_review`), confidence, summary, cited evidence, and a recommended action.
Its recommendation is advisory. It never overwrites the original model score,
SHAP/deviation reasons, or the deterministic access decision.

If LiteLLM, a provider, or a tool fails, `agent_analysis.status` becomes
`unavailable`; the ML alert is still decided and persisted. This fail-open
behavior refers only to enrichment availability—it does not mean access is
automatically allowed.

## LiteLLM configuration

Install `backend/requirements.txt`, then set a LiteLLM model string and the
provider's normal credentials:

Gemini 3.1 Pro:

```bash
export VAULTWATCH_LITELLM_MODEL=gemini/gemini-3.1-pro-preview
export GEMINI_API_KEY=...
export VAULTWATCH_INGESTION_API_KEY=...
python3 -m uvicorn backend.app.main:app --port 8000
```

Gemma through a local Ollama server:

```bash
export VAULTWATCH_LITELLM_MODEL=ollama/gemma3:12b
export VAULTWATCH_LITELLM_API_BASE=http://localhost:11434
export VAULTWATCH_INGESTION_API_KEY=...
python3 -m uvicorn backend.app.main:app --port 8000
```

Both agents and case chat use this one shared model. The per-domain override
variables remain supported for later experimentation, but are not needed for
the current architecture.

Other controls:

| Variable | Default | Purpose |
|---|---:|---|
| `VAULTWATCH_AGENT_ENABLED` | enabled when a model is set | global kill switch |
| `VAULTWATCH_INSIDER_AGENT_MIN_SCORE` | `0.99` | minimum CERT percentile sent to the agent |
| `VAULTWATCH_FRAUD_AGENT_MIN_SCORE` | `0.5` | minimum XGBoost score sent to the agent |
| `VAULTWATCH_AGENT_MAX_TOOL_ROUNDS` | `4` | maximum tool-call rounds |
| `VAULTWATCH_AGENT_TIMEOUT_SECONDS` | `30` | timeout per LiteLLM completion |
| `VAULTWATCH_LITELLM_API_BASE` | unset | LiteLLM proxy or OpenAI-compatible base URL |
| `VAULTWATCH_SOC_CONTEXT_PATH` | `data/synthetic/soc_context.json` | read-only demo enrichment store |

When no model is configured, detections still work and are stored with an agent
status of `skipped`.

## Enrichment adapter

`data/synthetic/soc_context.json` is a demo adapter, not model training data.
The tool contracts live in `backend/app/agents/tools.py`. In production, replace
only their handlers with read-only clients for IAM, HR, EDR, SIEM, core banking,
or threat intelligence. Keep:

- explicit per-domain allow-lists;
- bounded arguments/results;
- read-only tool behavior;
- tool output treated as untrusted evidence;
- tool calls and cited evidence in the case audit payload.

Ingestion requests can include identifiers that the model did not use:

```json
{
  "type": "TRANSFER",
  "data_source": "fraudcom",
  "entity_id": "E027",
  "features": {"amount": 900000},
  "context": {
    "transaction_id": "TX-1001",
    "destination_account_id": "C-DEMO-DEST-001",
    "source_ip": "203.0.113.42",
    "channel": "mobile"
  }
}
```

## FraudCom hand-off contract

The agent layer is dataset-agnostic. Your teammate's FraudCom work only needs to
produce:

1. a prepared feature row for inference;
2. an XGBoost model artifact;
3. a metadata JSON file like:

```json
{
  "dataset": "fraudcom",
  "model_version": "fraudcom-xgb-v1",
  "features": ["amount", "velocity_1h", "device_risk"],
  "threshold": 0.67,
  "eligible_transaction_types": []
}
```

An empty `eligible_transaction_types` list means all transaction types are
eligible. Omitting it preserves legacy PaySim behavior for a PaySim artifact
(`TRANSFER` and `CASH_OUT` only). FraudCom should provide a real `event_time`;
PaySim's synthetic `step` clock is used only when the loaded/source dataset is
`paysim`.

The current `FEATURE_PHRASES` mapping can be extended with FraudCom feature names
to improve human-readable SHAP explanations. Unknown names still work and are
shown verbatim.
