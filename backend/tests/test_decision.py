"""Single-domain access decision — a score alone is never the output."""
from __future__ import annotations

from backend.app.core.decision import DecisionConfig, decide_access
from backend.app.shared.entities import AccessDecision


def test_thresholds_resolve_to_the_right_action() -> None:
    assert decide_access(0.95) == AccessDecision.REVOKE
    assert decide_access(0.9) == AccessDecision.REVOKE
    assert decide_access(0.8) == AccessDecision.STEP_UP_AUTH
    assert decide_access(0.7) == AccessDecision.STEP_UP_AUTH
    assert decide_access(0.5) == AccessDecision.THROTTLE
    assert decide_access(0.4) == AccessDecision.THROTTLE
    assert decide_access(0.1) == AccessDecision.ALLOW


def test_no_corroboration_required_for_revoke() -> None:
    """Unlike the old cross-domain gate, one domain's own score is sufficient."""
    assert decide_access(0.95) == AccessDecision.REVOKE


def test_custom_config_thresholds() -> None:
    config = DecisionConfig(revoke_threshold=0.99, step_up_threshold=0.5, throttle_threshold=0.2)
    assert decide_access(0.95, config) == AccessDecision.STEP_UP_AUTH
    assert decide_access(0.99, config) == AccessDecision.REVOKE
