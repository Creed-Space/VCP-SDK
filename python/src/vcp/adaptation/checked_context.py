"""Additive structural checked context profile; legacy APIs remain unchanged.

This profile normalizes semantic tokens. It never rewrites original signed bytes.
See docs/context/CHECKED_CONTEXT_PROFILE.md for its deliberate scope limits.
"""

from __future__ import annotations

import re

from .context import PersonalState, PersonalStateDimension, SituationalDimension, VCPContext

_MAX_SCALARS = 8192
_CATEGORY = re.compile(r"[a-z][a-z_]{0,63}")
_WIRE_PERSONAL = re.compile(r"([a-z][a-z_]{0,63})(?::([1-5]))?")
# Independent, immutable canonical vocabulary, pinned to the checked profile.
_SITUATIONAL = (
    ('time', SituationalDimension.TIME, '⏰', ('☀️', '🌅', '🌆', '🌙')),
    ('space', SituationalDimension.SPACE, '📍', ('🏡', '🏢', '🏥', '🏫', '🚗')),
    ('company', SituationalDimension.COMPANY, '👥', ('👔', '👤', '👥', '👨\u200d👩\u200d👧', '👶')),
    ('culture', SituationalDimension.CULTURE, '🌍', ('🌐', '🎩', '📢', '🔇', '😎')),
    ('occasion', SituationalDimension.OCCASION, '🎭', ('➖', '🎂', '💼', '😢', '🚨')),
    ('environment', SituationalDimension.ENVIRONMENT, '🌡️', ('☀️', '🔇', '🔊', '🥵', '🥶')),
    ('agency', SituationalDimension.AGENCY, '🔷', ('👑', '📋', '🔐', '🤝')),
    ('constraints', SituationalDimension.CONSTRAINTS, '🔶', ('⏱️', '○', '⚖️', '💸')),
    ('system_context', SituationalDimension.SYSTEM_CONTEXT, '📡', ('🔒', '🔴', '🟡', '🟢', '🧪')),
    ('embodiment', SituationalDimension.EMBODIMENT, '🧍', ('✋', '📦', '🚶', '🛑', '🪑')),
    ('proximity', SituationalDimension.PROXIMITY, '↔️', ('🌐', '🏠', '👆', '👣', '🤏')),
    ('relationship', SituationalDimension.RELATIONSHIP, '🪢', ()),
    ('formality', SituationalDimension.FORMALITY, '🎩', ('🎓', '🏛️', '💼', '😎')),
)
_PERSONAL = (
    ('cognitive_state', PersonalStateDimension.COGNITIVE_STATE, '🧠'),
    ('emotional_tone', PersonalStateDimension.EMOTIONAL_TONE, '💭'),
    ('energy_level', PersonalStateDimension.ENERGY_LEVEL, '🔋'),
    ('perceived_urgency', PersonalStateDimension.PERCEIVED_URGENCY, '⚡'),
    ('body_signals', PersonalStateDimension.BODY_SIGNALS, '🩺'),
)

def _scalar_text(value: object, *, wire: bool = False) -> str:
    if type(value) is not str:
        raise ValueError("context text must be a string")
    if wire and len(value) > _MAX_SCALARS:
        raise ValueError("context wire exceeds 8192 Unicode scalars")
    for char in value:
        code = ord(char)
        if (code < 0x20 or code == 0x7F or 0xD800 <= code <= 0xDFFF
                or code in (0x20, 0xA0, 0x1680, 0x2028, 0x2029, 0x202F, 0x205F,
                            0x3000, 0xFEFF) or 0x2000 <= code <= 0x200A):
            raise ValueError("context text contains a forbidden scalar")
    return value


def _tokens(raw: str, vocabulary: tuple[str, ...]) -> list[str] | None:
    aliases = tuple(sorted(
        ((alias, token) for token in vocabulary
         for alias in dict.fromkeys((token, token.replace("\ufe0f", "")))),
        key=lambda item: len(item[0]), reverse=True,
    ))
    result: list[str] = []
    cursor = 0
    while cursor < len(raw):
        match = next(((alias, token) for alias, token in aliases
                      if raw.startswith(alias, cursor)), None)
        if match is None:
            return None
        alias, token = match
        result.append(token)
        cursor += len(alias)
    return result


def _items(value: object, name: str, vocabulary: tuple[str, ...]) -> list[str]:
    if type(value) is not list:
        raise ValueError("situational values must be arrays")
    if not value:
        return []
    result: list[str] = []
    for item in value:
        raw = _scalar_text(item)
        if not raw or "|" in raw or "‖" in raw:
            raise ValueError("situational values must be nonempty and separator-free")
        if name == "relationship":
            if len(value) != 1 or raw.count(":") != 1 or not all(raw.split(":")):
                raise ValueError("relationship requires one nonempty tie:function value")
            return [raw]
        recognized = _tokens(raw, vocabulary)
        if len(value) > 1 and (recognized is None or len(recognized) != 1):
            raise ValueError("multiple values must each be one known vocabulary token")
        result.extend(recognized if recognized is not None else [raw])
    return result


def _record(value: object, allowed: tuple[str, ...]) -> dict:
    if type(value) is not dict or any(type(key) is not str or key not in allowed
                                      for key in value):
        raise ValueError("context requires an object with only known fields")
    return value


def _state(value: object, intensity: object) -> PersonalState:
    raw = _scalar_text(value)
    if _CATEGORY.fullmatch(raw) is None:
        raise ValueError("personal value must match [a-z][a-z_]{0,63}")
    if intensity is not None:
        if type(intensity) not in (int, float) or not 1 <= intensity <= 5:
            raise ValueError("personal intensity must be an integral number from 1 to 5")
        if int(intensity) != intensity:
            raise ValueError("personal intensity must be integral")
        intensity = int(intensity)
    return PersonalState(value=raw, intensity=intensity)


def _canonical_wire(context: VCPContext) -> str:
    situational = "|".join(symbol + "".join(context.situational[dimension])
                           for _, dimension, symbol, _ in _SITUATIONAL
                           if dimension in context.situational)
    personal = "|".join(
        symbol + context.personal[dimension].value
        + (":" + str(context.personal[dimension].intensity)
           if context.personal[dimension].intensity is not None else "")
        for _, dimension, symbol in _PERSONAL if dimension in context.personal
    )
    return _scalar_text(situational + ("‖" + personal if personal else ""), wire=True)


def _finish(situational: dict, personal: dict) -> VCPContext:
    context = VCPContext(situational=situational, personal=personal)
    # All successful ingestion paths must also satisfy the canonical output bound.
    _canonical_wire(context)
    return context


def context_from_json_checked(data: object) -> VCPContext:
    """Validate a parsed nested object, copy it and normalize its semantic tokens.

    Duplicate raw JSON member names cannot be detected after parsing.
    """
    source = _record(data, ("situational", "personal"))
    sit = _record(source.get("situational", {}), tuple(row[0] for row in _SITUATIONAL))
    per = _record(source.get("personal", {}), tuple(row[0] for row in _PERSONAL))
    situational = {}
    personal = {}
    for name, dimension, _, vocabulary in _SITUATIONAL:
        if name in sit:
            items = _items(sit[name], name, vocabulary)
            if items:
                situational[dimension] = items
    for name, dimension, _ in _PERSONAL:
        if name in per:
            entry = _record(per[name], ("value", "intensity"))
            if "value" not in entry:
                raise ValueError("personal value is required")
            personal[dimension] = _state(entry["value"], entry.get("intensity"))
    return _finish(situational, personal)


def encode_context_checked(context: VCPContext) -> str:
    """Revalidate mutable context content and emit canonical checked wire text."""
    if not isinstance(context, VCPContext):
        raise ValueError("expected VCPContext")
    if type(context.situational) is not dict or type(context.personal) is not dict:
        raise ValueError("context bands must be dictionaries")
    situational = {}
    personal = {}
    for dimension, items in context.situational.items():
        row = next((row for row in _SITUATIONAL if dimension is row[1]), None)
        if row is None:
            raise ValueError("unknown situational dimension")
        situational[row[0]] = items
    for dimension, state in context.personal.items():
        row = next((row for row in _PERSONAL if dimension is row[1]), None)
        if row is None or not isinstance(state, PersonalState):
            raise ValueError("unknown personal dimension or invalid state")
        personal[row[0]] = {"value": state.value, "intensity": state.intensity}
    normalized = context_from_json_checked({"situational": situational, "personal": personal})
    return _canonical_wire(normalized)


def decode_context_checked(encoded: str) -> VCPContext:
    """Strictly decode checked wire text without altering the input bytes."""
    wire = _scalar_text(encoded, wire=True)
    if wire.count("‖") > 1:
        raise ValueError("at most one personal separator is allowed")
    if "‖" in wire:
        sit_wire, per_wire = wire.split("‖")
        if not per_wire:
            raise ValueError("personal band must be nonempty when present")
    else:
        sit_wire, per_wire = wire, ""
    situational = {}
    personal = {}
    markers = tuple(sorted(
        ((alias, name) for name, _, symbol, _ in _SITUATIONAL
         for alias in dict.fromkeys((symbol, symbol.replace("\ufe0f", "")))),
        key=lambda item: len(item[0]), reverse=True,
    ))
    for part in sit_wire.split("|") if sit_wire else ():
        match = next(((marker, name) for marker, name in markers
                      if part.startswith(marker)), None)
        if match is None:
            raise ValueError("unknown or empty situational segment")
        marker, name = match
        if name in situational:
            raise ValueError("repeated situational dimension")
        situational[name] = [part[len(marker):]]
    for part in per_wire.split("|") if per_wire else ():
        match = next(((symbol, name) for name, _, symbol in _PERSONAL
                      if part.startswith(symbol)), None)
        if match is None:
            raise ValueError("unknown or empty personal segment")
        marker, name = match
        raw = _WIRE_PERSONAL.fullmatch(part[len(marker):])
        if raw is None or name in personal:
            raise ValueError("malformed or repeated personal dimension")
        personal[name] = {"value": raw[1],
                          "intensity": int(raw[2]) if raw[2] is not None else None}
    return context_from_json_checked({"situational": situational, "personal": personal})
