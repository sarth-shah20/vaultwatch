"""Risk-based access decision — a domain's own score, on its own.

No cross-domain corroboration gate: PS1 and PS2 are separate problem
statements, each with its own detector and its own decision. A score alone is
never the output (CLAUDE.md principle #4) — this always resolves to an actual
access-control action.
"""
from __future__ import annotations

from dataclasses import dataclass

from backend.app.shared.entities import AccessDecision


@dataclass(frozen=True)
class DecisionConfig:
    revoke_threshold: float = 0.9
    step_up_threshold: float = 0.7
    throttle_threshold: float = 0.4


DEFAULT_DECISION_CONFIG = DecisionConfig()


def decide_access(score: float, config: DecisionConfig = DEFAULT_DECISION_CONFIG) -> AccessDecision:
    if score >= config.revoke_threshold:
        return AccessDecision.REVOKE
    if score >= config.step_up_threshold:
        return AccessDecision.STEP_UP_AUTH
    if score >= config.throttle_threshold:
        return AccessDecision.THROTTLE
    return AccessDecision.ALLOW
