"""CONFLICT entry and exits, and signal loss outside ACTIVE.

VCP_STATE_MACHINE.md transitions T3, T4, T6, T7 and T9.
"""

from __future__ import annotations

import pytest

from vcp.adaptation.state_machine import StateMachineConfig, VCPStateMachine


def _evaluate(state: str, event: dict[str, object]) -> dict[str, object]:
    return VCPStateMachine().evaluate(state, event)


def test_t4_failed_composition_enters_conflict() -> None:
    result = _evaluate("TRANSITIONING", {"type": "composition", "outcome": "conflict"})
    assert result["final_state"] == "CONFLICT"
    assert result["previous_constitutions_active"] is True


def test_t3_resolved_composition_returns_to_active() -> None:
    result = _evaluate("TRANSITIONING", {"type": "composition", "outcome": "resolved"})
    assert result["final_state"] == "ACTIVE"


def test_t6_resolution_leaves_conflict() -> None:
    result = _evaluate("CONFLICT", {"type": "composition", "outcome": "resolved"})
    assert result["final_state"] == "ACTIVE"
    assert result["constitutions"] == "resolved_constitutions"


def test_t7_resolution_timeout_leaves_conflict() -> None:
    waiting = _evaluate("CONFLICT", {"type": "tick", "elapsed_since_transition_seconds": 29})
    assert waiting["final_state"] == "CONFLICT"
    result = _evaluate("CONFLICT", {"type": "tick", "elapsed_since_transition_seconds": 30})
    assert result["final_state"] == "ACTIVE"
    assert result["constitutions"] == "previous_constitutions"
    assert result["conflict_logged"] is True


def test_conflict_timeout_is_configurable_and_bounded() -> None:
    machine = VCPStateMachine(StateMachineConfig(conflict_timeout_seconds=10))
    result = machine.evaluate("CONFLICT", {"type": "tick", "elapsed_since_transition_seconds": 10})
    assert result["final_state"] == "ACTIVE"
    with pytest.raises(ValueError):
        StateMachineConfig(conflict_timeout_seconds=0)


@pytest.mark.parametrize("state", ["TRANSITIONING", "CONFLICT"])
def test_t9_signal_loss_degrades_transitioning_and_conflict(state: str) -> None:
    result = _evaluate(state, {"type": "signal_loss", "silence_duration_seconds": 31})
    assert result["final_state"] == "DEGRADED"


def test_composition_outcome_is_validated() -> None:
    with pytest.raises(ValueError):
        _evaluate("TRANSITIONING", {"type": "composition", "outcome": "maybe"})


@pytest.mark.parametrize("state", ["IDLE", "ACTIVE", "DEGRADED", "EMERGENCY"])
def test_composition_outside_transitioning_or_conflict_is_a_no_op(state: str) -> None:
    result = _evaluate(state, {"type": "composition", "outcome": "conflict"})
    assert result["final_state"] == state


def test_degraded_minimum_dwell_queues_a_restored_signal() -> None:
    """VCP_STATE_MACHINE.md section 6.2: DEGRADED has a 10 s minimum dwell."""
    machine = VCPStateMachine()
    early = machine.evaluate(
        "DEGRADED",
        {"type": "context_signal", "stable_for_seconds": 3},
        {"dwell_time_elapsed_seconds": 9},
    )
    assert early["final_state"] == "DEGRADED"
    assert early["pending_context_queued"] is True
    later = machine.evaluate(
        "DEGRADED",
        {"type": "context_signal", "stable_for_seconds": 3},
        {"dwell_time_elapsed_seconds": 10},
    )
    assert later["final_state"] == "ACTIVE"
