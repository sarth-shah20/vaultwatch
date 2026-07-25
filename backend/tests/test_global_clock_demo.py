"""Global synthetic-clock regression check for the PaySim step -> timestamp anchor."""
from __future__ import annotations

from backend.app.shared.time_mapping import paysim_step_to_event_time


def test_paysim_global_clock_anchor_is_fixed() -> None:
    assert paysim_step_to_event_time(0).isoformat() == "2010-01-01T00:00:00+00:00"
    assert paysim_step_to_event_time(13).isoformat() == "2010-01-01T13:00:00+00:00"
