"""Checked-profile source tests, sharing semantic goldens across SDK languages."""

import json
from pathlib import Path

import pytest

from vcp.adaptation import (
    PersonalState,
    PersonalStateDimension as P,
    SituationalDimension as S,
    VCPContext,
    context_from_json_checked,
    decode_context_checked,
    encode_context_checked,
)

_GOLDENS = json.loads(
    (Path(__file__).resolve().parents[4] / "testdata" / "checked_context_profile.json")
    .read_text(encoding="utf-8")
)


def _projection(context):
    # Test-only semantic comparison, independent of the legacy JSON serializer.
    return {
        "situational": {dim._name: list(items) for dim, items in context.situational.items()},
        "personal": {
            dim._name: {"value": state.value,
                        **({"intensity": state.intensity} if state.intensity is not None else {})}
            for dim, state in context.personal.items()
        },
    }


@pytest.mark.parametrize("case", _GOLDENS["valid"], ids=lambda case: case["id"])
def test_shared_valid_objects_and_wire(case):
    context = context_from_json_checked(case["input"])
    assert _projection(context) == case["normalized"]
    assert encode_context_checked(context) == case["wire"]
    decoded = decode_context_checked(case["wire"])
    assert _projection(decoded) == case["normalized"]
    assert encode_context_checked(decoded) == case["wire"]


@pytest.mark.parametrize("case", _GOLDENS["valid_wire"], ids=lambda case: case["id"])
def test_shared_wire_normalization(case):
    context = decode_context_checked(case["wire"])
    assert _projection(context) == case["normalized"]
    assert encode_context_checked(context) == case["canonical_wire"]


@pytest.mark.parametrize("wire", _GOLDENS["invalid_wire"])
def test_shared_invalid_wire(wire):
    with pytest.raises(ValueError):
        decode_context_checked(wire)


@pytest.mark.parametrize("data", _GOLDENS["invalid_objects"])
def test_shared_invalid_objects(data):
    with pytest.raises(ValueError):
        context_from_json_checked(data)


@pytest.mark.parametrize("case", _GOLDENS["generated_boundary_cases"], ids=lambda case: case["id"])
def test_shared_generated_boundaries(case):
    wire = case["wire_prefix"] + case["repeated_input_token"] * case["repeat"]
    with pytest.raises(ValueError):
        decode_context_checked(wire)
    with pytest.raises(ValueError):
        context_from_json_checked({"situational": {"time": [wire[1:]]}})
    context = VCPContext(situational={S.TIME: [wire[1:]]})
    with pytest.raises(ValueError):
        encode_context_checked(context)


@pytest.mark.parametrize("length", [8192, 8193])
def test_astral_scalar_wire_and_output_bounds(length):
    wire = "📍" + "🦄" * (length - 1)
    source = {"situational": {"space": [wire[1:]]}}
    if length == 8192:
        assert encode_context_checked(decode_context_checked(wire)) == wire
        assert encode_context_checked(context_from_json_checked(source)) == wire
    else:
        with pytest.raises(ValueError):
            decode_context_checked(wire)
        with pytest.raises(ValueError):
            context_from_json_checked(source)
        with pytest.raises(ValueError):
            encode_context_checked(VCPContext(situational={S.SPACE: [wire[1:]]}))


@pytest.mark.parametrize("code", [*range(0x20), 0x7F, 0x20, 0xA0, 0x1680,
                                  *range(0x2000, 0x200B), 0x2028, 0x2029,
                                  0x202F, 0x205F, 0x3000, 0xFEFF, 0xD800, 0xDFFF])
def test_explicit_forbidden_scalars(code):
    value = "x" + chr(code)
    with pytest.raises(ValueError):
        decode_context_checked("📍" + value)
    with pytest.raises(ValueError):
        context_from_json_checked({"situational": {"space": [value]}})
    with pytest.raises(ValueError):
        encode_context_checked(VCPContext(situational={S.SPACE: [value]}))


def test_aliases_known_sequences_and_opaque_payloads():
    context = context_from_json_checked({"situational": {
        "time": ["☀🌙"], "constraints": ["⏱", "⚖"], "space": ["🏡custom"],
    }})
    assert context.situational[S.TIME] == ["☀️", "🌙"]
    assert context.situational[S.CONSTRAINTS] == ["⏱️", "⚖️"]
    assert context.situational[S.SPACE] == ["🏡custom"]
    assert encode_context_checked(context) == "⏰☀️🌙|📍🏡custom|🔶⏱️⚖️"
    with pytest.raises(ValueError):
        context_from_json_checked({"situational": {"time": ["🌅🌙", "🌅"]}})


def test_nested_ingestion_owns_its_data_and_encode_does_not_mutate():
    source = {"situational": {"time": ["☀"], "relationship": []},
              "personal": {"cognitive_state": {"value": "focused", "intensity": 1.0}}}
    context = context_from_json_checked(source)
    source["situational"]["time"].append("🌙")
    source["personal"]["cognitive_state"]["value"] = "calm"
    assert context.situational == {S.TIME: ["☀️"]}
    assert context.personal[P.COGNITIVE_STATE] == PersonalState("focused", 1)
    context.situational[S.TIME] = ["☀"]
    assert encode_context_checked(context) == "⏰☀️‖🧠focused:1"
    assert context.situational[S.TIME] == ["☀"]
    assert source["situational"]["relationship"] == []


@pytest.mark.parametrize("bad", [None, [], "", 1, True])
def test_wrong_entrypoint_types_are_value_errors(bad):
    with pytest.raises(ValueError):
        encode_context_checked(bad)
    if type(bad) is not str:
        with pytest.raises(ValueError):
            decode_context_checked(bad)


@pytest.mark.parametrize("bad", ["custom", "", "a|b", "a‖b", "🌅🌙"])
def test_encoder_revalidates_mutated_arrays(bad):
    context = VCPContext()
    context.situational[S.TIME] = [bad, "🌅"]
    with pytest.raises(ValueError):
        encode_context_checked(context)


@pytest.mark.parametrize("value", ["family", ":social", "family:", "a:b:c"])
def test_encoder_revalidates_mutated_relationship(value):
    context = VCPContext()
    context.situational[S.RELATIONSHIP] = [value]
    with pytest.raises(ValueError):
        encode_context_checked(context)


def test_encoder_revalidates_mutated_bands_and_legacy_personal_value():
    context = VCPContext()
    context.situational["time"] = ["🌅"]
    with pytest.raises(ValueError):
        encode_context_checked(context)
    context.situational = {}
    context.personal[P.COGNITIVE_STATE] = PersonalState("extended:qualifier")
    with pytest.raises(ValueError):
        encode_context_checked(context)
    context.personal = []
    with pytest.raises(ValueError):
        encode_context_checked(context)


@pytest.mark.parametrize("wire", ["‖🧠focused|🧠calm", "‖🧠focused:1:2", "‖🧠Focused",
                                  "‖🧠a" + "_" * 64, "⏰🌅‖🧠focused‖💭calm"])
def test_personal_lexical_and_duplicate_boundaries(wire):
    with pytest.raises(ValueError):
        decode_context_checked(wire)


def test_open_personal_categories_and_unspecified_intensity():
    context = context_from_json_checked({"personal": {"body_signals": {"value": "custom_state"}}})
    assert context.personal[P.BODY_SIGNALS].intensity is None
    assert encode_context_checked(context) == "‖🩺custom_state"
