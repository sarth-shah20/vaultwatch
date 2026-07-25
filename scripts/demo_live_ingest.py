"""Live "inject a signal, watch it get scored" demo driver.

POSTs two committed demo inputs to the live-scoring endpoints:
  1. a real prepared CERT behavioral window  -> POST /ingest/behavioral (PS1)
  2. a realistic transaction feature row      -> POST /ingest/transaction (PS2)
PS1 and PS2 are independent problem statements: each produces its own case with
its own access decision, straight from that domain's own score — there is no
cross-domain fusion. The server runs the models in-process; nothing is
pre-scored.

Prereqs: a running API with VAULTWATCH_INGESTION_API_KEY set, and the CERT
behavioral joblib artifact present (gitignored; retrain or copy in). The fraud
model is committed, so the transaction leg works on a fresh clone.

Usage:
  VAULTWATCH_INGESTION_API_KEY=... python scripts/demo_live_ingest.py
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE = os.getenv("VAULTWATCH_API_BASE", "http://127.0.0.1:8000")


def _load(rel_path: str) -> dict:
    payload = json.loads((ROOT / rel_path).read_text(encoding="utf-8"))
    payload.pop("_label", None)  # request models forbid extra fields
    return payload


def _print_case(base: str, result: dict, fired_key: str) -> None:
    if not result.get(fired_key):
        print(f"  no case produced — reason: {result.get('reason')}")
        return
    case_id = result["affected_case_ids"][0]
    case = httpx.get(f"{base}/cases/{case_id}", timeout=30).json()
    print(json.dumps({
        "case_id": case.get("case_id"),
        "domain": case.get("domain"),
        "entity_id": case.get("entity_id"),
        "score": case.get("score"),
        "access_decision": case.get("access_decision"),
    }, indent=2))


def main() -> int:
    key = os.getenv("VAULTWATCH_INGESTION_API_KEY")
    if not key:
        print("set VAULTWATCH_INGESTION_API_KEY to the API's configured ingestion key", file=sys.stderr)
        return 2
    headers = {"X-Ingestion-API-Key": key}

    print("PS1 · behavioral (insider threat):")
    behavioral = httpx.post(f"{BASE}/ingest/behavioral", headers=headers, json=_load("data/synthetic/live_demo_behavioral_window.json"), timeout=60).json()
    _print_case(BASE, behavioral, "alerted")

    print("\nPS2 · transaction (fraud):")
    transaction = httpx.post(f"{BASE}/ingest/transaction", headers=headers, json=_load("data/synthetic/live_demo_transaction.json"), timeout=60).json()
    _print_case(BASE, transaction, "scored")

    if not (behavioral.get("alerted") or transaction.get("scored")):
        print("\nneither leg produced a case — check the ingestion key and demo fixtures", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
