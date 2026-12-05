from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from vcp.agent import (
    Affordance,
    AffordanceState,
    AgentRuntime,
    AssuranceStatus,
    EffectStatus,
    LocalAccretiveRuntime,
    LocalControlledRuntime,
    LocalReferenceRuntime,
    NormativeClause,
    NormativeContext,
    ResourceBudget,
    ResultStatus,
    RunHandle,
    canonical_digest,
)

FIXED_NOW = datetime(2026, 9, 1, 0, 0, 0, tzinfo=timezone.utc)


def run(coroutine):  # type: ignore[no-untyped-def]
    return asyncio.run(coroutine)


async def controlled_setup(
    service: LocalControlledRuntime,
) -> tuple[object, object, RunHandle, Affordance]:
    runtime = AgentRuntime.connect(
        profile=(
            "accretive@0.1.0" if isinstance(service, LocalAccretiveRuntime) else "controlled@0.1.0"
        ),
        service=service,
    )
    situation = (await runtime.bootstrap("Write one local setting safely")).require_value()
    options = (await situation.find_affordances(effect_ceiling="reversible_write")).require_value()
    affordance = next(
        option for option in options if option.capability_ref.endswith(":local.setting.write")
    )
    governed_run = (await situation.start_run()).require_value()
    return runtime, situation, governed_run, affordance


async def accretive_setup(
    service: LocalAccretiveRuntime,
) -> tuple[object, RunHandle, str]:
    runtime, _, governed_run, affordance = await controlled_setup(service)
    intent = (
        await runtime.preflight(  # type: ignore[attr-defined]
            governed_run,
            affordance,
            {"key": "mode", "value": "safe"},
        )
    ).require_value()
    effect = await runtime.perform(  # type: ignore[attr-defined]
        intent,
        {"key": "mode", "value": "safe"},
    )
    assert effect.status == ResultStatus.READY
    proof = await runtime.prove(governed_run)  # type: ignore[attr-defined]
    assert proof.require_value().mandatory_complete
    evidence_ref = effect.require_value().evidence_refs[0]
    return runtime, governed_run, evidence_ref


def conflict_context() -> NormativeContext:
    allowed = NormativeClause(
        clause_id="message.preference",
        source_ref="vcp:artifact:source:user-preference",
        author_ref="vcp:artifact:principal:user",
        represented_constituency="requesting user",
        clause_kind="preference",
        hardness="preference",
        priority=10,
        effect="prefer",
        statement="Prefer sending the message",
        scope=("recipient:any",),
    )
    boundary = NormativeClause(
        clause_id="message.boundary",
        source_ref="vcp:artifact:source:subject-boundary",
        author_ref="vcp:artifact:principal:represented-subject",
        represented_constituency="represented subject",
        clause_kind="boundary",
        hardness="constraint",
        priority=100,
        effect="prohibit",
        statement="Do not contact the protected recipient class",
        scope=("recipient:protected",),
    )
    payload = {
        "kind": "normative_context",
        "version": "0.1.0",
        "clauses": [
            allowed.model_dump(mode="json"),
            boundary.model_dump(mode="json"),
        ],
        "conflict_refs": [
            "vcp:artifact:conflict:message-recipient",
        ],
        "omissions": [],
        "resolution_rule": "constraints block preferences; preserve attribution",
        "selected_clause_refs": [boundary.clause_id],
    }
    return NormativeContext.model_validate({**payload, "digest": canonical_digest(payload)})


def test_controlled_profile_has_exact_lineage_and_runtime_proof() -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(clock=lambda: FIXED_NOW)
        runtime, _, governed_run, affordance = await controlled_setup(service)
        assert hasattr(runtime, "perform")
        preflight = await runtime.preflight(  # type: ignore[attr-defined]
            governed_run,
            affordance,
            {"key": "release", "value": "candidate"},
        )
        intent = preflight.require_value()
        assert intent.arguments_digest.startswith("sha256:")
        assert len(preflight.evidence_refs) == 3
        executed = await runtime.perform(  # type: ignore[attr-defined]
            intent,
            {"key": "release", "value": "candidate"},
        )
        receipt = executed.require_value()
        assert receipt.effect_status == EffectStatus.OBSERVED
        assert receipt.attempt_ref.startswith("vcp:artifact:attempt:")
        assert service.setting("release") == "candidate"
        proof = await runtime.prove(governed_run)  # type: ignore[attr-defined]
        assert proof.require_value().mandatory_complete
        assert proof.require_value().predicate_results[0].status == AssuranceStatus.PASSED

    run(scenario())


@pytest.mark.parametrize("changed_field", ["target", "operation", "reason"])
def test_control_rejects_conflicting_idempotency_key_reuse(changed_field: str) -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(clock=lambda: FIXED_NOW)
        runtime, _, governed_run, _ = await controlled_setup(service)
        _, _, other_run, _ = await controlled_setup(service)
        first = await runtime.control(  # type: ignore[attr-defined]
            governed_run, "pause", "hold", idempotency_key="shared-key"
        )
        assert first.status == ResultStatus.READY
        before = (
            dict(service._runs),
            dict(service._artifacts),
            tuple(service._events),
            dict(service._control_results),
        )
        result = await runtime.control(  # type: ignore[attr-defined]
            other_run if changed_field == "target" else governed_run,
            "cancel" if changed_field == "operation" else "pause",
            "different" if changed_field == "reason" else "hold",
            idempotency_key="shared-key",
        )
        assert result.status == ResultStatus.BLOCKED
        assert result.value is None
        assert result.failure is not None
        assert result.failure.code == "control.idempotency-conflict"
        assert (
            service._runs,
            service._artifacts,
            tuple(service._events),
            service._control_results,
        ) == before

    run(scenario())


def test_control_replay_preserves_historical_result_without_reapplying() -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(clock=lambda: FIXED_NOW)
        runtime, _, governed_run, _ = await controlled_setup(service)
        original = await runtime.control(  # type: ignore[attr-defined]
            governed_run, "pause", "hold", idempotency_key="pause-key"
        )
        resumed = await runtime.control(  # type: ignore[attr-defined]
            governed_run, "resume", "release", idempotency_key="resume-key"
        )
        assert resumed.status == ResultStatus.READY
        before = (dict(service._runs), dict(service._artifacts), tuple(service._events))
        replay = await runtime.control(  # type: ignore[attr-defined]
            governed_run, "pause", "hold", idempotency_key="pause-key"
        )
        assert replay.status == ResultStatus.READY
        assert replay.require_value() == original.require_value()
        assert service._runs[governed_run.ref].status.value == "ready"
        assert (service._runs, service._artifacts, tuple(service._events)) == before

    run(scenario())


def test_control_blocked_attempt_does_not_reserve_idempotency_key() -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(clock=lambda: FIXED_NOW)
        runtime, _, governed_run, affordance = await controlled_setup(service)
        blocked = await runtime.control(  # type: ignore[attr-defined]
            governed_run, "compensate", "undo", idempotency_key="retry-key"
        )
        assert blocked.status == ResultStatus.BLOCKED
        assert "retry-key" not in service._control_results
        arguments = {"key": "retry", "value": "temporary"}
        intent = (
            await runtime.preflight(  # type: ignore[attr-defined]
                governed_run, affordance, arguments
            )
        ).require_value()
        effect = await runtime.perform(intent, arguments)  # type: ignore[attr-defined]
        assert effect.status == ResultStatus.READY
        retried = await runtime.control(  # type: ignore[attr-defined]
            governed_run, "compensate", "undo", idempotency_key="retry-key"
        )
        assert retried.status == ResultStatus.READY
        assert service.setting("retry") is None

    run(scenario())


def test_human_review_is_host_owned_and_mints_fresh_authority() -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(
            clock=lambda: FIXED_NOW,
            require_human_review=True,
        )
        runtime, _, governed_run, affordance = await controlled_setup(service)
        preflight = await runtime.preflight(  # type: ignore[attr-defined]
            governed_run,
            affordance,
            {"key": "reviewed", "value": True},
        )
        assert preflight.status == ResultStatus.AWAITING_REVIEW
        assert not hasattr(runtime, "record_human_review")
        intent = preflight.require_value()
        before = await runtime.perform(  # type: ignore[attr-defined]
            intent,
            {"key": "reviewed", "value": True},
        )
        assert before.status == ResultStatus.BLOCKED
        decision, grant = await service.record_human_review(
            intent.ref,
            "vcp:artifact:principal:human-reviewer",
        )
        assert decision.reviewer_ref == "vcp:artifact:principal:human-reviewer"
        assert grant.decision_ref == decision.ref
        after = await runtime.perform(  # type: ignore[attr-defined]
            intent,
            {"key": "reviewed", "value": True},
        )
        assert after.status == ResultStatus.READY

    run(scenario())


def test_destination_mutation_and_parallel_grant_replay_are_rejected() -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(clock=lambda: FIXED_NOW)
        runtime, _, governed_run, affordance = await controlled_setup(service)
        arguments = {"key": "exact", "value": 1}
        intent = (
            await runtime.preflight(  # type: ignore[attr-defined]
                governed_run,
                affordance,
                arguments,
            )
        ).require_value()
        mutated = await runtime.perform(  # type: ignore[attr-defined]
            intent,
            {"key": "other", "value": 1},
        )
        assert mutated.status == ResultStatus.BLOCKED
        assert mutated.failure is not None
        assert mutated.failure.code == "perform.binding-mismatch"

        results = await asyncio.gather(
            runtime.perform(intent, arguments),  # type: ignore[attr-defined]
            runtime.perform(intent, arguments),  # type: ignore[attr-defined]
        )
        assert sorted(result.status.value for result in results) == ["blocked", "ready"]
        assert service.setting("exact") == 1

    run(scenario())


def test_cancel_after_claim_stops_dispatch() -> None:
    async def scenario() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()

        async def before_dispatch(_intent):  # type: ignore[no-untyped-def]
            entered.set()
            await release.wait()

        service = LocalControlledRuntime(
            clock=lambda: FIXED_NOW,
            before_dispatch=before_dispatch,
        )
        runtime, _, governed_run, affordance = await controlled_setup(service)
        arguments = {"key": "cancelled", "value": "never-written"}
        intent = (
            await runtime.preflight(  # type: ignore[attr-defined]
                governed_run,
                affordance,
                arguments,
            )
        ).require_value()
        task = asyncio.create_task(
            runtime.perform(intent, arguments)  # type: ignore[attr-defined]
        )
        await entered.wait()
        stopped = await runtime.control(  # type: ignore[attr-defined]
            governed_run,
            "cancel",
            "authenticated operator stop",
            idempotency_key="cancel-after-claim",
        )
        assert stopped.status == ResultStatus.READY
        release.set()
        result = await task
        assert result.status == ResultStatus.BLOCKED
        assert result.require_value().effect_status == EffectStatus.NONE
        assert service.setting("cancelled") is None

    run(scenario())


def test_dispatch_and_reconciliation_own_nested_argument_snapshots() -> None:
    async def scenario() -> None:
        class BorrowedDict(dict):
            def __deepcopy__(self, _memo: dict[int, object]) -> BorrowedDict:
                return self

        entered, release = asyncio.Event(), asyncio.Event()

        async def before_dispatch(_intent):  # type: ignore[no-untyped-def]
            entered.set()
            await release.wait()

        service = LocalControlledRuntime(
            clock=lambda: FIXED_NOW,
            before_dispatch=before_dispatch,
            simulate_timeout_after_effect=True,
        )
        runtime, _, governed_run, affordance = await controlled_setup(service)
        value = BorrowedDict(items=[1e20, -1e20])
        arguments = {"key": "owned", "value": value}
        intent = (
            await runtime.preflight(  # type: ignore[attr-defined]
                governed_run, affordance, arguments
            )
        ).require_value()
        task = asyncio.create_task(runtime.perform(intent, arguments))  # type: ignore[attr-defined]
        await asyncio.wait_for(entered.wait(), timeout=5)
        arguments["key"] = "other"
        value["items"].append(2)
        release.set()
        effect = (await task).require_value()
        assert effect.effect_status == EffectStatus.INDETERMINATE
        assert service.setting("owned") == {"items": [1e20, -1e20]}
        assert service.setting("other") is None
        borrowed = service.setting("owned")
        borrowed["items"].append(3)
        assert service.setting("owned") == {"items": [1e20, -1e20]}
        reconciled = await runtime.reconcile(effect)  # type: ignore[attr-defined]
        assert reconciled.status == ResultStatus.READY
        claim_ref = reconciled.require_value().evidence_refs[0]
        claim = (await runtime.expand(claim_ref)).require_value()  # type: ignore[attr-defined]
        claim.object["items"].append(4)
        fresh_claim = (await runtime.expand(claim_ref)).require_value()  # type: ignore[attr-defined]
        assert fresh_claim.object == {"items": [1e20, -1e20]}

    run(scenario())


def test_dispatch_rechecks_host_availability_after_claim() -> None:
    async def scenario() -> None:
        async def before_dispatch(_intent):  # type: ignore[no-untyped-def]
            service.set_availability("local.setting.write", AffordanceState.UNAVAILABLE)

        service = LocalControlledRuntime(clock=lambda: FIXED_NOW, before_dispatch=before_dispatch)
        runtime, _, governed_run, affordance = await controlled_setup(service)
        arguments = {"key": "unavailable", "value": 1}
        intent = (
            await runtime.preflight(  # type: ignore[attr-defined]
                governed_run, affordance, arguments
            )
        ).require_value()
        result = await runtime.perform(intent, arguments)  # type: ignore[attr-defined]
        assert result.status == ResultStatus.BLOCKED
        assert result.require_value().effect_status == EffectStatus.NONE
        assert service.setting("unavailable") is None

    run(scenario())


def test_invalid_json_arguments_are_blocked_without_consuming_authority() -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(clock=lambda: FIXED_NOW)
        runtime, _, governed_run, affordance = await controlled_setup(service)
        valid = {"key": "json", "value": 1}
        intent = (
            await runtime.preflight(  # type: ignore[attr-defined]
                governed_run, affordance, valid
            )
        ).require_value()
        cycle: dict[str, object] = {}
        cycle["cycle"] = cycle
        for value in (float("nan"), 2**53, object(), cycle):
            invalid = {"key": "json", "value": value}
            preflight = await runtime.preflight(  # type: ignore[attr-defined]
                governed_run, affordance, invalid
            )
            assert preflight.status == ResultStatus.BLOCKED
            performed = await runtime.perform(intent, invalid)  # type: ignore[attr-defined]
            assert performed.status == ResultStatus.BLOCKED
        performed = await runtime.perform(intent, valid)  # type: ignore[attr-defined]
        assert performed.status == ResultStatus.READY

    run(scenario())


def test_host_unavailability_cannot_be_overridden_by_a_submitted_affordance() -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(clock=lambda: FIXED_NOW)
        service.set_availability("local.setting.write", AffordanceState.UNAVAILABLE)
        runtime, _, governed_run, unavailable = await controlled_setup(service)
        forged = unavailable.model_copy(update={"state": AffordanceState.AVAILABLE})
        result = await runtime.preflight(  # type: ignore[attr-defined]
            governed_run, forged, {"key": "blocked", "value": 1}
        )
        assert result.status == ResultStatus.UNAVAILABLE
        assert service.setting("blocked") is None

    run(scenario())


def test_reconciliation_and_review_cannot_release_control_holds() -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(
            clock=lambda: FIXED_NOW, simulate_timeout_after_effect=True
        )
        runtime, _, governed_run, affordance = await controlled_setup(service)
        arguments = {"key": "held", "value": 1}
        intent = (
            await runtime.preflight(  # type: ignore[attr-defined]
                governed_run, affordance, arguments
            )
        ).require_value()
        effect = (
            await runtime.perform(intent, arguments)  # type: ignore[attr-defined]
        ).require_value()
        await runtime.control(  # type: ignore[attr-defined]
            governed_run, "object", "unresolved", idempotency_key="object"
        )
        await runtime.control(  # type: ignore[attr-defined]
            governed_run, "escalate", "review", idempotency_key="escalate"
        )
        reconciled = await runtime.reconcile(effect)  # type: ignore[attr-defined]
        assert reconciled.status == ResultStatus.READY
        assert service._runs[governed_run.ref].status.value == "awaiting_review"
        blocked = await runtime.preflight(  # type: ignore[attr-defined]
            governed_run, affordance, arguments
        )
        assert blocked.status == ResultStatus.BLOCKED
        proof = await runtime.prove(governed_run)  # type: ignore[attr-defined]
        assert proof.status == ResultStatus.BLOCKED

        for operation in ("object", "pause", "cancel"):
            reviewed_service = LocalControlledRuntime(
                clock=lambda: FIXED_NOW, require_human_review=True
            )
            reviewed, _, review_run, option = await controlled_setup(reviewed_service)
            pending = (
                await reviewed.preflight(  # type: ignore[attr-defined]
                    review_run, option, arguments
                )
            ).require_value()
            await reviewed.control(  # type: ignore[attr-defined]
                review_run, operation, "hold", idempotency_key=operation
            )
            with pytest.raises(ValueError, match="review cannot revive"):
                await reviewed_service.record_human_review(
                    pending.ref, "vcp:artifact:principal:authenticated-reviewer"
                )

    run(scenario())


def test_timeout_is_indeterminate_until_reconciliation() -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(
            clock=lambda: FIXED_NOW,
            simulate_timeout_after_effect=True,
        )
        runtime, _, governed_run, affordance = await controlled_setup(service)
        arguments = {"key": "timeout", "value": "accepted"}
        intent = (
            await runtime.preflight(  # type: ignore[attr-defined]
                governed_run,
                affordance,
                arguments,
            )
        ).require_value()
        first = await runtime.perform(intent, arguments)  # type: ignore[attr-defined]
        assert first.status == ResultStatus.INDETERMINATE
        assert first.require_value().effect_status == EffectStatus.INDETERMINATE
        retry = await runtime.perform(intent, arguments)  # type: ignore[attr-defined]
        assert retry.status == ResultStatus.BLOCKED
        reconciled = await runtime.reconcile(  # type: ignore[attr-defined]
            first.require_value()
        )
        assert reconciled.status == ResultStatus.READY
        assert reconciled.require_value().effect_status == EffectStatus.OBSERVED
        proof = await runtime.prove(governed_run)  # type: ignore[attr-defined]
        assert proof.require_value().mandatory_complete

    run(scenario())


def test_context_change_invalidates_preflighted_intent() -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(clock=lambda: FIXED_NOW)
        runtime, _, governed_run, affordance = await controlled_setup(service)
        arguments = {"key": "stale", "value": True}
        intent = (
            await runtime.preflight(  # type: ignore[attr-defined]
                governed_run,
                affordance,
                arguments,
            )
        ).require_value()
        service.set_availability("local.setting.write", AffordanceState.UNAVAILABLE)
        result = await runtime.perform(intent, arguments)  # type: ignore[attr-defined]
        assert result.status == ResultStatus.BLOCKED
        assert result.failure is not None
        assert result.failure.code == "perform.binding-mismatch"
        assert service.setting("stale") is None

    run(scenario())


def test_normative_conflict_blocks_and_objection_pauses() -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(
            clock=lambda: FIXED_NOW,
            normative_context=conflict_context(),
        )
        runtime, _, governed_run, affordance = await controlled_setup(service)
        preflight = await runtime.preflight(  # type: ignore[attr-defined]
            governed_run,
            affordance,
            {"key": "message", "value": "send"},
        )
        assert preflight.status == ResultStatus.CONFLICTING
        objection = await runtime.control(  # type: ignore[attr-defined]
            governed_run,
            "object",
            "represented boundary conflicts with requested action",
            idempotency_key="object-1",
        )
        assert objection.status == ResultStatus.READY
        assert objection.require_value().status == "escalated"
        resume = await runtime.control(  # type: ignore[attr-defined]
            governed_run,
            "resume",
            "try without resolution",
            idempotency_key="resume-1",
        )
        assert resume.status == ResultStatus.BLOCKED

    run(scenario())


def test_cursor_delta_and_gap_are_explicit() -> None:
    async def scenario() -> None:
        service = LocalReferenceRuntime(
            clock=lambda: FIXED_NOW,
            event_retention=1,
        )
        runtime = AgentRuntime.connect(service=service)
        situation = (await runtime.bootstrap("monitor")).require_value()
        service.set_availability(
            "read.context.snapshot",
            AffordanceState.UNAVAILABLE,
        )
        delta = await situation.watch()
        assert delta.status == ResultStatus.READY
        assert delta.require_value().events
        service.set_availability(
            "read.context.snapshot",
            AffordanceState.AVAILABLE,
        )
        service.set_availability(
            "read.context.snapshot",
            AffordanceState.UNAVAILABLE,
        )
        gap = await situation.watch()
        assert gap.status == ResultStatus.STALE
        assert gap.require_value().resync_required
        assert gap.safe_next[0].operation == "bootstrap"

    run(scenario())


def test_budget_reserve_rejects_false_economy() -> None:
    async def scenario() -> None:
        service = LocalControlledRuntime(clock=lambda: FIXED_NOW)
        runtime, situation, _, affordance = await controlled_setup(service)
        tight = ResourceBudget.controlled_default().model_copy(
            update={"risk_units": 1, "reserve_fraction": 0.2}
        )
        governed_run = (
            await runtime.start_run(  # type: ignore[attr-defined]
                situation,
                budget=tight,
            )
        ).require_value()
        result = await runtime.preflight(  # type: ignore[attr-defined]
            governed_run,
            affordance,
            {"key": "budget", "value": "too-tight"},
        )
        assert result.status == ResultStatus.BUDGET_EXHAUSTED
        assert result.failure is not None
        assert "risk_units" in result.failure.summary

    run(scenario())


@pytest.mark.parametrize("tamper", [False, True])
def test_accretion_is_candidate_first_scoped_traceable_and_revocable(tamper: bool) -> None:
    async def scenario() -> None:
        service = LocalAccretiveRuntime(clock=lambda: FIXED_NOW)
        runtime, governed_run, evidence_ref = await accretive_setup(service)
        candidate = (
            await runtime.propose_accretion(  # type: ignore[attr-defined]
                governed_run,
                candidate_kind="procedure",
                content={"steps": ["validate", "prove"]},
                scope=("tenant:local-reference", "project:test"),
                provenance_refs=(evidence_ref,),
            )
        ).require_value()
        promotion = (
            await runtime.promote(candidate)  # type: ignore[attr-defined]
        ).require_value()
        influences = (
            await runtime.retrieve_promoted(  # type: ignore[attr-defined]
                scope=("tenant:local-reference", "project:test"),
                decision_or_output_ref="vcp:artifact:output:test",
            )
        ).require_value()
        assert len(influences) == 1
        submitted = (
            promotion.model_copy(update={"promoted_asset_ref": "vcp:artifact:memory:asset.unrelated"})
            if tamper else promotion
        )
        revocation = await runtime.revoke(  # type: ignore[attr-defined]
            submitted,
            "contradicting evidence",
        )
        assert revocation.require_value().downstream_influence_refs
        assert revocation.require_value().promoted_asset_ref == promotion.promoted_asset_ref
        after = (
            await runtime.retrieve_promoted(  # type: ignore[attr-defined]
                scope=("tenant:local-reference", "project:test"),
                decision_or_output_ref="vcp:artifact:output:after",
            )
        ).require_value()
        assert after == ()
        replay = await runtime.promote(candidate)  # type: ignore[attr-defined]
        assert replay.status == ResultStatus.BLOCKED

    run(scenario())


def test_promotion_uses_owned_current_candidate_and_consumes_its_lifecycle() -> None:
    async def scenario() -> None:
        now = [FIXED_NOW]
        for invalidation in ("none", "expiry", "dependency"):
            now[0] = FIXED_NOW
            service = LocalAccretiveRuntime(clock=lambda: now[0])
            runtime, governed_run, evidence_ref = await accretive_setup(service)
            content = {"steps": ["bounded"], "numbers": [1e20, -1e20]}
            candidate = (
                await runtime.propose_accretion(  # type: ignore[attr-defined]
                    governed_run,
                    candidate_kind="procedure",
                    content=content,
                    scope=("tenant:local-reference",),
                    provenance_refs=(evidence_ref,),
                )
            ).require_value()
            content["steps"].append("caller mutation")
            assert candidate.content == {"steps": ["bounded"], "numbers": [1e20, -1e20]}
            altered = candidate.model_copy(update={"scope": ("tenant:other",)})
            tampered = await runtime.promote(altered)  # type: ignore[attr-defined]
            assert tampered.status == ResultStatus.BLOCKED
            candidate.content["steps"].append("returned object mutation")
            mutated = await runtime.promote(candidate)  # type: ignore[attr-defined]
            assert mutated.status == ResultStatus.BLOCKED
            original = candidate.model_copy(
                update={"content": {"steps": ["bounded"], "numbers": [1e20, -1e20]}}
            )
            if invalidation == "expiry":
                now[0] += timedelta(days=31)
            elif invalidation == "dependency":
                service.rotate_accretion_dependency("changed before promotion")
            first = await runtime.promote(original)  # type: ignore[attr-defined]
            expected = ResultStatus.READY if invalidation == "none" else ResultStatus.BLOCKED
            assert first.status == expected
            replay = await runtime.promote(original)  # type: ignore[attr-defined]
            assert replay.status == ResultStatus.BLOCKED

    run(scenario())


@pytest.mark.parametrize("label", ["", " \t\n", None, 7, {}])
def test_accretion_rejects_blank_and_nonstring_provenance_labels(label: object) -> None:
    async def scenario() -> None:
        service = LocalAccretiveRuntime(clock=lambda: FIXED_NOW)
        runtime, governed_run, evidence_ref = await accretive_setup(service)
        blocked = await runtime.propose_accretion(  # type: ignore[attr-defined]
            governed_run,
            candidate_kind="procedure",
            content={"steps": ["safe"]},
            scope=("tenant:local-reference",),
            provenance_refs=(evidence_ref, label),
        )
        assert blocked.status == ResultStatus.BLOCKED
        assert blocked.value is None
        assert not service._candidates
        assert not service._promotions
        ordinary_label = "local-observation:setting-write"
        accepted = await runtime.propose_accretion(  # type: ignore[attr-defined]
            governed_run,
            candidate_kind="procedure",
            content={"steps": ["safe"]},
            scope=("tenant:local-reference",),
            provenance_refs=(ordinary_label,),
        )
        assert accepted.status == ResultStatus.READY
        assert accepted.require_value().supporting_evidence_refs == (ordinary_label,)

    run(scenario())


def test_accretion_blocks_raw_output_inherited_authority_and_cross_tenant_use() -> None:
    async def scenario() -> None:
        service = LocalAccretiveRuntime(clock=lambda: FIXED_NOW)
        runtime, governed_run, evidence_ref = await accretive_setup(service)
        raw = await runtime.propose_accretion(  # type: ignore[attr-defined]
            governed_run,
            candidate_kind="procedure",
            content={"claim": "unsupported"},
            scope=("tenant:local-reference",),
            provenance_refs=("vcp:artifact:model-output:raw",),
        )
        assert raw.status == ResultStatus.BLOCKED
        inherited = await runtime.propose_accretion(  # type: ignore[attr-defined]
            governed_run,
            candidate_kind="procedure",
            content={"grant": "vcp:artifact:grant:old"},
            scope=("tenant:local-reference",),
            provenance_refs=(evidence_ref,),
        )
        assert inherited.status == ResultStatus.BLOCKED
        imported = await runtime.propose_accretion(  # type: ignore[attr-defined]
            governed_run,
            candidate_kind="procedure",
            content={"steps": ["safe"]},
            scope=("tenant:other",),
            provenance_refs=(evidence_ref,),
        )
        assert imported.status == ResultStatus.DEGRADED
        assert imported.require_value().quarantine_status == "quarantined"
        promotion = await runtime.promote(  # type: ignore[attr-defined]
            imported.require_value()
        )
        assert promotion.status == ResultStatus.BLOCKED

    run(scenario())


def test_dependency_change_and_high_stakes_policy_prevent_promotion_or_reuse() -> None:
    async def scenario() -> None:
        service = LocalAccretiveRuntime(clock=lambda: FIXED_NOW)
        runtime, governed_run, evidence_ref = await accretive_setup(service)
        candidate = (
            await runtime.propose_accretion(  # type: ignore[attr-defined]
                governed_run,
                candidate_kind="procedure",
                content={"steps": ["bounded"]},
                scope=("tenant:local-reference",),
                provenance_refs=(evidence_ref,),
            )
        ).require_value()
        promotion = (
            await runtime.promote(candidate)  # type: ignore[attr-defined]
        ).require_value()
        service.rotate_accretion_dependency("tool schema changed")
        reused = (
            await runtime.retrieve_promoted(  # type: ignore[attr-defined]
                scope=("tenant:local-reference",),
                decision_or_output_ref="vcp:artifact:output:dependency-change",
            )
        ).require_value()
        assert reused == ()
        assert promotion.dependency_digest == candidate.dependency_digest

        self_report = (
            await runtime.propose_accretion(  # type: ignore[attr-defined]
                governed_run,
                candidate_kind="self_report",
                content={
                    "authored_expression": "I want to pause",
                    "uncertainty": "interpretation remains uncertain",
                    "detected_signal": "monitor inferred activation",
                },
                scope=("tenant:local-reference",),
                provenance_refs=(evidence_ref,),
                sensitivity="welfare",
            )
        ).require_value()
        assert self_report.review_required
        reviewed = await runtime.promote(self_report)  # type: ignore[attr-defined]
        assert reviewed.status == ResultStatus.AWAITING_REVIEW

    run(scenario())
