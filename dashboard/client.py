"""Thin, testable client for the VaultWatch API.

The Streamlit dashboard uses this to talk to the FastAPI backend; keeping the
HTTP/data-shaping logic here (and the UI thin) makes it unit-testable. An httpx
client can be injected for tests (bound to the ASGI app), otherwise it targets
the configured base URL.
"""
from __future__ import annotations

import os
from typing import Any, Optional

import httpx

DEFAULT_BASE_URL = os.environ.get("VAULTWATCH_API", "http://localhost:8000")

# Color per access decision, for the dashboard.
DECISION_COLOR = {
    "revoke": "#c0392b",
    "step_up_auth": "#e67e22",
    "throttle": "#f1c40f",
    "allow": "#27ae60",
}


class CaseAPIClient:
    def __init__(self, base_url: str = DEFAULT_BASE_URL, http: Optional[httpx.Client] = None) -> None:
        self._http = http or httpx.Client(base_url=base_url, timeout=10.0)

    def health(self) -> dict:
        return self._http.get("/health").json()

    def list_cases(self, domain: Optional[str] = None, status: Optional[str] = None,
                   min_score: Optional[float] = None) -> list[dict]:
        params = {k: v for k, v in {"domain": domain, "status": status, "min_score": min_score}.items() if v is not None}
        resp = self._http.get("/cases", params=params)
        resp.raise_for_status()
        return resp.json()["cases"]

    def get_case(self, case_id: str) -> dict:
        resp = self._http.get(f"/cases/{case_id}")
        resp.raise_for_status()
        return resp.json()

    def send_feedback(self, case_id: str, action: str, reason: Optional[str] = None) -> httpx.Response:
        return self._http.post(f"/cases/{case_id}/feedback", json={"action": action, "reason": reason})

    def suppressions(self) -> list[str]:
        return self._http.get("/suppressions").json()["suppressed_entities"]


def summarize(cases: list[dict]) -> dict[str, Any]:
    """Aggregate for the dashboard header (counts by decision, per domain)."""
    by_decision: dict[str, int] = {}
    by_domain: dict[str, int] = {}
    for c in cases:
        by_decision[c.get("access_decision") or "none"] = by_decision.get(c.get("access_decision") or "none", 0) + 1
        by_domain[c.get("domain") or "unknown"] = by_domain.get(c.get("domain") or "unknown", 0) + 1
    return {
        "total": len(cases),
        "by_decision": by_decision,
        "by_domain": by_domain,
        "revoke": by_decision.get("revoke", 0),
        "suppressed": sum(1 for c in cases if c.get("suppressed")),
    }


def case_reasons(case: dict) -> list[dict]:
    """The single assessment's reasons behind this case."""
    return case.get("assessment", {}).get("reasons", [])
