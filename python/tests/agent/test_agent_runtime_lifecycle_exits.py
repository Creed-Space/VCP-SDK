"""Run, effect and accretion lifecycle exits required by VEP-0006 (VCP-Spec).

Covers: draft -> preflighted -> ready (STS-002), no control of a completed,
cancelled or failed run (terminal statuses in STS-002), compensation recorded
as a ``compensated`` effect (STS-003), and the host-owned review that releases
or rejects quarantined and review-required accretion candidates (ACC-004,
ACC-008).
"""

from __future__ import annotations

import pytest
from test_agent_runtime_complete import (
    FIXED_NOW,
    accretive_setup,
    controlled_setup,
    run,
)

from vcp.agent import (
    EffectStatus,
    LocalAccretiveRuntime,
    LocalControlledRuntime,
    ResultStatus,
)


def test_preflight_passes_through_preflighted_before_ready() -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(clock=lambda: FIXED_NOW)
        runtime, _, governed_run, affordance = await controlled_setup(service)
        seen: list[str] = []

        async def before_decision(intent):  # type: ignore[no-untyped-def]
            seen.append(service._runs[intent.run_ref].status.value)

        service._before_decision = before_decision
        result = await runtime.preflight(  # type: ignore[attr-defined]
            governed_run, affordance, {"key": "mode", "value": "safe"}
        )
        assert result.status == ResultStatus.READY
        assert seen == ["preflighted"]
        assert service._runs[governed_run.ref].status.value == "ready"

    run(scenario())


@pytest.mark.parametrize("terminal", ["completed", "cancelled", "failed"])
@pytest.mark.parametrize("operation", ["resume", "pause", "cancel", "escalate", "object"])
def test_control_refuses_a_terminal_run(terminal: str, operation: str) -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(clock=lambda: FIXED_NOW)
        runtime, _, governed_run, affordance = await controlled_setup(service)
        arguments = {"key": "mode", "value": "safe"}
        intent = (
            await runtime.preflight(governed_run, affordance, arguments)  # type: ignore[attr-defined]
        ).require_value()
        if terminal == "cancelled":
            await runtime.control(  # type: ignore[attr-defined]
                governed_run, "cancel", "stop", idempotency_key="stop"
            )
        else:
            if terminal == "completed":
                await runtime.perform(intent, arguments)  # type: ignore[attr-defined]
            await runtime.prove(governed_run)  # type: ignore[attr-defined]
        assert service._runs[governed_run.ref].status.value == terminal

        result = await runtime.control(  # type: ignore[attr-defined]
            governed_run, operation, "after the end", idempotency_key="late"
        )
        assert result.status == ResultStatus.BLOCKED
        assert result.failure is not None
        assert result.failure.code == "control.run-terminal"
        assert service._runs[governed_run.ref].status.value == terminal
        assert "late" not in service._control_results

    run(scenario())


def test_compensation_records_a_compensated_effect_and_cannot_complete() -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(clock=lambda: FIXED_NOW)
        runtime, _, governed_run, affordance = await controlled_setup(service)
        arguments = {"key": "undo-me", "value": "temporary"}
        intent = (
            await runtime.preflight(governed_run, affordance, arguments)  # type: ignore[attr-defined]
        ).require_value()
        await runtime.perform(intent, arguments)  # type: ignore[attr-defined]

        first = await runtime.control(  # type: ignore[attr-defined]
            governed_run, "compensate", "undo", idempotency_key="undo-1"
        )
        assert first.status == ResultStatus.READY
        assert service.setting("undo-me") is None
        receipt = service._receipts[service._receipt_for_run[governed_run.ref]]
        assert receipt.effect_status == EffectStatus.COMPENSATED

        again = await runtime.control(  # type: ignore[attr-defined]
            governed_run, "compensate", "undo twice", idempotency_key="undo-2"
        )
        assert again.status == ResultStatus.BLOCKED

        await runtime.prove(governed_run)  # type: ignore[attr-defined]
        assert service._runs[governed_run.ref].status.value != "completed"

    run(scenario())


async def _candidate(service: LocalAccretiveRuntime, **kwargs):  # type: ignore[no-untyped-def]
    runtime, governed_run, evidence_ref = await accretive_setup(service)
    proposal = await runtime.propose_accretion(  # type: ignore[attr-defined]
        governed_run, provenance_refs=(evidence_ref,), content={"steps": ["safe"]}, **kwargs
    )
    return runtime, proposal.require_value()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"candidate_kind": "procedure", "scope": ("tenant:local-reference", "tenant:other")},
        {"candidate_kind": "preference", "scope": ("tenant:local-reference",)},
    ],
    ids=["quarantined", "review-required"],
)
def test_host_review_releases_a_held_candidate_for_promotion(kwargs) -> None:  # type: ignore[no-untyped-def]
    async def scenario() -> None:
        service = LocalAccretiveRuntime(clock=lambda: FIXED_NOW)
        runtime, candidate = await _candidate(service, **kwargs)
        held = await runtime.promote(candidate)  # type: ignore[attr-defined]
        assert held.status in {ResultStatus.BLOCKED, ResultStatus.AWAITING_REVIEW}
        assert not hasattr(runtime, "record_accretion_review")

        released = await service.record_accretion_review(
            candidate.ref, "vcp:artifact:principal:human-reviewer", approve=True
        )
        assert released.quarantine_status != "quarantined"
        promoted = await runtime.promote(released)  # type: ignore[attr-defined]
        assert promoted.status == ResultStatus.READY

    run(scenario())


def test_host_review_rejection_is_final() -> None:
    async def scenario() -> None:
        service = LocalAccretiveRuntime(clock=lambda: FIXED_NOW)
        runtime, candidate = await _candidate(
            service,
            candidate_kind="procedure",
            scope=("tenant:local-reference", "tenant:other"),
        )
        rejected = await service.record_accretion_review(
            candidate.ref, "vcp:artifact:principal:human-reviewer", approve=False
        )
        assert rejected.quarantine_status == "rejected"
        assert (await runtime.promote(rejected)).status == ResultStatus.BLOCKED  # type: ignore[attr-defined]
        with pytest.raises(ValueError):
            await service.record_accretion_review(
                candidate.ref, "vcp:artifact:principal:human-reviewer", approve=True
            )

    run(scenario())


def test_host_review_refuses_a_candidate_that_needs_none() -> None:
    async def scenario() -> None:
        service = LocalAccretiveRuntime(clock=lambda: FIXED_NOW)
        _, candidate = await _candidate(
            service, candidate_kind="procedure", scope=("tenant:local-reference",)
        )
        with pytest.raises(ValueError):
            await service.record_accretion_review(
                candidate.ref, "vcp:artifact:principal:human-reviewer", approve=True
            )

    run(scenario())
