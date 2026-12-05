"""Regression cases for finite competence metadata and decay arithmetic."""

import math

import pytest

from vcp.types import (
    CompetenceClaim,
    CompetenceCriterion,
    CompetenceMeasurementBasis,
    CompetenceProfile,
    apply_decay,
)


def claim(**overrides):
    values = dict(
        domain="general",
        criterion=CompetenceCriterion.EPISTEMIC,
        score=0.8,
        measurement_basis=CompetenceMeasurementBasis.ASSESSED,
    )
    values.update(overrides)
    return CompetenceClaim(**values)


@pytest.mark.parametrize("field", ["score", "confidence"])
@pytest.mark.parametrize("invalid", [math.nan, math.inf, -math.inf, -0.1, 1.1, True, "0.8"])
def test_claim_rejects_invalid_unit_interval_fields(field, invalid):
    with pytest.raises(ValueError, match=field):
        claim(**{field: invalid})


@pytest.mark.parametrize("invalid", [-1, math.nan, math.inf, True, "0.1"])
def test_claim_rejects_invalid_decay_rate(invalid):
    with pytest.raises(ValueError, match="decay_rate"):
        claim(decay_rate=invalid)


@pytest.mark.parametrize("invalid", [-1, 1.0, True, None])
def test_claim_and_decay_reject_invalid_evidence_count(invalid):
    with pytest.raises(ValueError, match="evidence_count"):
        claim(evidence_count=invalid)
    with pytest.raises(ValueError, match="evidence_count"):
        apply_decay(0.8, 0, evidence_count=invalid)


@pytest.mark.parametrize("invalid", [math.nan, math.inf, -1, 1.1, True, "0.5"])
def test_requirement_predicate_fails_closed_on_invalid_numbers(invalid):
    assessment = claim()
    profile = CompetenceProfile(claims=[assessment])
    assert not profile.meets_requirements({"EPISTEMIC": invalid})
    assessment.score = invalid
    assert not profile.meets_requirements({"EPISTEMIC": 0.5})


@pytest.mark.parametrize("field", ["score", "days_elapsed", "decay_rate"])
@pytest.mark.parametrize("invalid", [math.nan, math.inf, -1, True, "0.5", 10**1000])
def test_decay_validates_before_zero_day_early_return(field, invalid):
    values = dict(score=0.8, days_elapsed=0, decay_rate=0.003)
    values[field] = invalid
    with pytest.raises(ValueError, match=field):
        apply_decay(**values)


def test_valid_boundaries_and_decay_remain_supported():
    assert claim(score=0, confidence=1, decay_rate=2).score == 0
    assert apply_decay(0, 0) == 0
    assert apply_decay(1, 0) == 1
    assert 0.5 < apply_decay(0.8, 100) < 0.8
    assert 0.2 < apply_decay(0.2, 100) < 0.5
    profile = CompetenceProfile(claims=[claim(score=1)])
    assert profile.meets_requirements({"EPISTEMIC": 1})
    assert profile.meets_requirements({})
    assert not profile.meets_requirements({"unknown": 0})
