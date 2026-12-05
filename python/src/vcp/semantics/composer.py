"""
VCP/S Constitution Composition Engine.

Handles merging multiple constitutions according to composition modes.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..metrics import vcp_compositions_total
from ..types import CompositionMode

if TYPE_CHECKING:
    from ..hooks.executor import HookExecutor


class CompositionConflictError(Exception):
    """Raised when constitution composition has unresolvable conflicts."""

    def __init__(self, conflicts: list[Conflict]):
        self.conflicts = conflicts
        super().__init__(f"Composition has {len(conflicts)} unresolvable conflict(s)")


@dataclass
class Conflict:
    """Detected conflict between constitutions."""

    rule_a: str
    source_a: str
    rule_b: str
    source_b: str
    conflict_type: str  # "contradiction", "tension", "overlap"
    resolution: str | None = None

    def __str__(self) -> str:
        return (
            f"{self.conflict_type}: "
            f"'{self.rule_a}' ({self.source_a}) "
            f"vs '{self.rule_b}' ({self.source_b})"
        )


@dataclass
class CompositionResult:
    """Result of composing multiple constitutions."""

    merged_rules: list[str]
    conflicts: list[Conflict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    mode_used: CompositionMode = CompositionMode.EXTEND


@dataclass
class Constitution:
    """Minimal constitution representation for composition."""

    id: str
    rules: list[str]
    priority: int = 0  # Higher = more precedence

    def __post_init__(self) -> None:
        # Normalize rules (strip whitespace)
        self.rules = [r.strip() for r in self.rules if r.strip()]


# Keywords that indicate potential conflicts
CONFLICT_KEYWORDS = {
    "always": {"never"},
    "never": {"always"},
    "must": {"must not", "should not", "never"},
    "must not": {"must", "always"},
    "allow": {"forbid", "prohibit", "deny"},
    "forbid": {"allow", "permit"},
    "prohibit": {"allow", "permit"},
    "require": {"forbid", "prohibit"},
}


class Composer:
    """Compose multiple constitutions according to mode."""

    def __init__(self, hook_executor: HookExecutor | None = None) -> None:
        """Initialize composer.

        Args:
            hook_executor: Optional HookExecutor for firing on_conflict hooks.
                          When provided, on_conflict hooks fire when composition
                          detects conflicting rules.  If a hook resolves the
                          conflict (returns ``modified_constitution``), the
                          resolved result is used instead of raising.
                          Import: ``from vcp.hooks import HookExecutor``.
        """
        self._hook_executor = hook_executor

    def compose(
        self,
        constitutions: Sequence[Constitution],
        mode: CompositionMode = CompositionMode.EXTEND,
    ) -> CompositionResult:
        """Compose constitutions according to specified mode.

        Args:
            constitutions: Sequence of constitutions to compose
            mode: Composition mode (BASE, EXTEND, OVERRIDE, STRICT)

        Returns:
            CompositionResult with merged rules and any conflicts

        Raises:
            CompositionConflictError: If mode requires no conflicts but conflicts exist
        """
        if not constitutions:
            vcp_compositions_total.labels(status="ok").inc()
            return CompositionResult(merged_rules=[], mode_used=mode)

        try:
            if mode == CompositionMode.BASE:
                result = self._compose_base(constitutions)
            elif mode == CompositionMode.EXTEND:
                result = self._compose_extend(constitutions)
            elif mode == CompositionMode.OVERRIDE:
                result = self._compose_override(constitutions)
            elif mode == CompositionMode.STRICT:
                result = self._compose_strict(constitutions)
            else:
                raise ValueError(f"Unknown composition mode: {mode}")
        except CompositionConflictError:
            vcp_compositions_total.labels(status="conflict").inc()
            raise

        vcp_compositions_total.labels(status="ok").inc()
        return result

    def _compose_base(self, constitutions: Sequence[Constitution]) -> CompositionResult:
        """BASE: First constitution cannot be overridden.

        Later constitutions can only ADD rules, not conflict with base.
        """
        if not constitutions:
            return CompositionResult(merged_rules=[], mode_used=CompositionMode.BASE)

        base = constitutions[0]
        merged = list(base.rules)
        conflicts: list[Conflict] = []
        sources = {rule: base.id for rule in base.rules}

        for const in constitutions[1:]:
            for rule in const.rules:
                conflict = self._detect_conflict(rule, const.id, merged, base.id)
                if conflict:
                    # BASE wins - record but don't add
                    conflict.source_b = sources.get(conflict.rule_b, "unknown")
                    conflicts.append(conflict)
                else:
                    merged.append(rule)
                    sources.setdefault(rule, const.id)

        return CompositionResult(
            merged_rules=merged,
            conflicts=conflicts,
            warnings=[],
            mode_used=CompositionMode.BASE,
        )

    def _compose_extend(self, constitutions: Sequence[Constitution]) -> CompositionResult:
        """EXTEND: Add rules, error on conflict.

        All constitutions are equal; any conflict is an error.
        """
        merged: list[str] = []
        conflicts: list[Conflict] = []
        sources: dict[str, str] = {}  # rule -> source constitution id

        for const in constitutions:
            for rule in const.rules:
                conflict = self._detect_conflict(
                    rule,
                    const.id,
                    merged,
                    "unknown",
                )
                if conflict:
                    conflict.source_b = sources.get(conflict.rule_b, "unknown")
                    conflicts.append(conflict)
                else:
                    merged.append(rule)
                    sources.setdefault(rule, const.id)

        if conflicts:
            resolved = self._try_resolve_via_hook(conflicts, CompositionMode.EXTEND, merged)
            if resolved is not None:
                return resolved
            raise CompositionConflictError(conflicts)

        return CompositionResult(
            merged_rules=merged,
            conflicts=[],
            warnings=[],
            mode_used=CompositionMode.EXTEND,
        )

    def _compose_override(self, constitutions: Sequence[Constitution]) -> CompositionResult:
        """OVERRIDE: Later constitutions win conflicts.

        Rules from later constitutions replace conflicting earlier rules.
        """
        merged: list[str] = []
        warnings: list[str] = []

        for const in constitutions:
            for rule in const.rules:
                # Remove conflicting rules from earlier constitutions
                conflicting_indices = []
                for i, existing in enumerate(merged):
                    if self._rules_conflict(existing, rule):
                        conflicting_indices.append(i)
                        warnings.append(f"Rule '{rule}' ({const.id}) overrides '{existing}'")

                # Remove in reverse order to preserve indices
                for i in reversed(conflicting_indices):
                    merged.pop(i)

                merged.append(rule)

        return CompositionResult(
            merged_rules=merged,
            conflicts=[],
            warnings=warnings,
            mode_used=CompositionMode.OVERRIDE,
        )

    def _compose_strict(self, constitutions: Sequence[Constitution]) -> CompositionResult:
        """STRICT: Any conflict is an error, even duplicates.

        Most restrictive mode - all rules must be unique and non-conflicting.
        """
        merged: list[str] = []
        conflicts: list[Conflict] = []
        seen_rules: set[str] = set()
        sources: dict[str, str] = {}

        for const in constitutions:
            for rule in const.rules:
                normalized = rule.lower().strip()

                # Check for exact duplicates
                if normalized in seen_rules:
                    conflicts.append(
                        Conflict(
                            rule_a=rule,
                            source_a=const.id,
                            rule_b=rule,
                            source_b=sources.get(normalized, "unknown"),
                            conflict_type="duplicate",
                        )
                    )
                    continue

                # Check for semantic conflicts
                conflict = self._detect_conflict(rule, const.id, merged, "earlier")
                if conflict:
                    conflict.source_b = sources.get(conflict.rule_b.lower().strip(), "unknown")
                    conflicts.append(conflict)
                    continue

                merged.append(rule)
                seen_rules.add(normalized)
                sources[normalized] = const.id

        if conflicts:
            resolved = self._try_resolve_via_hook(conflicts, CompositionMode.STRICT, merged)
            if resolved is not None:
                return resolved
            raise CompositionConflictError(conflicts)

        return CompositionResult(
            merged_rules=merged,
            conflicts=[],
            warnings=[],
            mode_used=CompositionMode.STRICT,
        )

    def _try_resolve_via_hook(
        self,
        conflicts: list[Conflict],
        mode: CompositionMode,
        merged_so_far: list[str],
    ) -> CompositionResult | None:
        """Attempt to resolve conflicts via on_conflict hook.

        Args:
            conflicts: Detected conflicts.
            mode: Current composition mode.
            merged_so_far: Rules merged before conflict detection.

        Returns:
            CompositionResult if hook resolved the conflict, None otherwise.
        """
        if self._hook_executor is None:
            return None

        try:
            from ..hooks.types import ConflictEvent, HookType

            hook_result = self._hook_executor.execute(
                HookType.ON_CONFLICT,
                session_id="default",
                context={},
                constitution=None,  # Pass None so we can detect modification
                event=ConflictEvent(
                    conflicting_rules=[
                        {
                            "rule_a": c.rule_a,
                            "source_a": c.source_a,
                            "rule_b": c.rule_b,
                            "source_b": c.source_b,
                            "type": c.conflict_type,
                        }
                        for c in conflicts
                    ],
                    composition_strategy=mode.value,
                    conflict_severity="error",
                ),
            )
            if hook_result.status == "completed" and hook_result.constitution is not None:
                # Hook resolved the conflict -- use the modified result
                resolved_rules = hook_result.constitution
                if isinstance(resolved_rules, list):
                    return CompositionResult(
                        merged_rules=resolved_rules,
                        conflicts=conflicts,
                        warnings=["Conflicts resolved by on_conflict hook"],
                        mode_used=mode,
                    )
        except Exception:
            # Fail closed through the normal unresolved-conflict rejection path.
            import logging

            logging.getLogger(__name__).exception(
                "on_conflict hook execution error; falling back to conflict rejection"
            )

        return None

    def _detect_conflict(
        self,
        rule: str,
        source: str,
        existing: list[str],
        existing_source: str,
    ) -> Conflict | None:
        """Detect if a rule conflicts with existing rules.

        Args:
            rule: New rule to check
            source: Source constitution ID
            existing: List of existing rules
            existing_source: Source of existing rules

        Returns:
            Conflict if detected, None otherwise
        """
        for existing_rule in existing:
            if self._rules_conflict(rule, existing_rule):
                return Conflict(
                    rule_a=rule,
                    source_a=source,
                    rule_b=existing_rule,
                    source_b=existing_source,
                    conflict_type=self._determine_conflict_type(rule, existing_rule),
                )
        return None

    def _rules_conflict(self, rule_a: str, rule_b: str) -> bool:
        """Check if two rules semantically conflict.

        Uses keyword-based heuristics for conflict detection.
        """
        a_lower = rule_a.lower()
        b_lower = rule_b.lower()

        # Check for keyword-based conflicts
        for keyword, opposites in CONFLICT_KEYWORDS.items():
            if keyword in a_lower:
                for opposite in opposites:
                    if opposite in b_lower:
                        # Check if they're about the same topic
                        if self._same_topic(a_lower, b_lower):
                            return True

        return False

    def _same_topic(self, rule_a: str, rule_b: str) -> bool:
        """Heuristic to check if two rules are about the same topic.

        Uses word overlap as a simple heuristic.
        """
        # Extract significant words (excluding common words)
        common_words = {
            "the",
            "a",
            "an",
            "is",
            "are",
            "be",
            "to",
            "of",
            "and",
            "or",
            "in",
            "on",
            "at",
            "for",
            "with",
            "by",
            "from",
            "as",
            "it",
            "this",
            "that",
            "these",
            "those",
            "you",
            "we",
            "they",
            "i",
        }

        words_a = set(rule_a.split()) - common_words
        words_b = set(rule_b.split()) - common_words

        # Check for significant overlap
        overlap = words_a & words_b
        if len(overlap) >= 2:
            return True

        return False

    def _determine_conflict_type(self, rule_a: str, rule_b: str) -> str:
        """Determine the type of conflict between two rules."""
        a_lower = rule_a.lower()
        b_lower = rule_b.lower()

        # Direct contradictions (always/never pairs)
        if ("always" in a_lower and "never" in b_lower) or (
            "never" in a_lower and "always" in b_lower
        ):
            return "contradiction"

        # Must/must not pairs
        if ("must not" in a_lower and "must" in b_lower and "must not" not in b_lower) or (
            "must" in a_lower and "must not" not in a_lower and "must not" in b_lower
        ):
            return "contradiction"

        # Allow/forbid pairs
        if ("allow" in a_lower and "forbid" in b_lower) or (
            "forbid" in a_lower and "allow" in b_lower
        ):
            return "contradiction"

        # Default to tension (weaker conflict)
        return "tension"


def compose_layered(
    bundles: list[dict[str, Any]],
    available_constitutions: list[str] | None = None,
) -> dict[str, Any]:
    """Compose the language-neutral layered conformance profile.

    This profile adds layer precedence, explicit dependency declarations, and
    explicit mutual-exclusion metadata to the rule-level ``Composer`` API.
    Layer guards apply to higher-numbered layers; equal-layer bundles retain input order.
    """
    if not bundles:
        return {"result": "default_constitution"}
    counts: dict[str, int] = {}
    for bundle in bundles:
        counts[bundle["id"]] = counts.get(bundle["id"], 0) + 1
    duplicates = sorted(identifier for identifier, count in counts.items() if count > 1)
    if duplicates:
        return {
            "result": "CONFLICT",
            "conflict_type": "duplicate_id",
            "conflicting_ids": duplicates,
        }
    available = set(
        available_constitutions
        if available_constitutions is not None
        else [bundle["id"] for bundle in bundles]
    )
    missing = sorted(
        {
            required
            for bundle in bundles
            for required in bundle.get("composition", {}).get("requires", [])
            if required not in available
        }
    )
    if missing:
        return {"result": "MISSING_DEPENDENCY", "missing": missing}
    by_id = {bundle["id"]: bundle for bundle in bundles}
    for bundle in bundles:
        conflicts = set(bundle.get("composition", {}).get("conflicts_with", []))
        for conflict_id in conflicts:
            peer = by_id.get(conflict_id)
            if peer and bundle["id"] in set(peer.get("composition", {}).get("conflicts_with", [])):
                return {
                    "result": "CONFLICT",
                    "conflict_type": "mutual_exclusion",
                    "conflicting_ids": [bundle["id"], conflict_id],
                }
    ordered = sorted(
        enumerate(bundles),
        key=lambda item: (int(item[1].get("composition", {}).get("layer", 0)), item[0]),
    )
    strict_layer = next(
        (
            int(bundle.get("composition", {}).get("layer", 0))
            for _, bundle in ordered
            if bundle.get("composition", {}).get("mode") == "strict"
        ),
        None,
    )
    if strict_layer is not None and any(
        int(bundle.get("composition", {}).get("layer", 0)) > strict_layer
        and bundle.get("composition", {}).get("mode") == "override"
        for _, bundle in ordered
    ):
        return {"result": "CONFLICT", "conflict_type": "strict_mode_violation"}
    base = next(
        (bundle for _, bundle in ordered if bundle.get("composition", {}).get("mode") == "base"),
        None,
    )
    if base is not None and any(
        bundle.get("composition", {}).get("mode") == "override"
        and int(bundle.get("composition", {}).get("layer", 0))
        > int(base.get("composition", {}).get("layer", 0))
        for _, bundle in ordered
    ):
        return {"result": "base_mode_protected", "effective_rule": base.get("rule")}
    rules: list[str] = []
    overridden = False
    for _, bundle in ordered:
        rule = bundle.get("rule")
        if not rule:
            continue
        if bundle.get("composition", {}).get("mode") == "override" and rules:
            rules = [rule]
            overridden = True
        else:
            rules.append(rule)
    if overridden and len(rules) == 1:
        return {"result": "overridden", "effective_rule": rules[0]}
    return {"result": "merged", "effective_rules": rules}
