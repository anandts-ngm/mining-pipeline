"""One processing standard for every licence: each licence's settings start from it, and a
licence changes a standard value only by naming the change and its reason."""

from __future__ import annotations

import pytest

from mining_pipeline.config import (
    IpSurveyConfig,
    apply_processing_standard,
    processing_standard,
)

STANDARD = {"ip_survey": {"inversion_settings": {"max_iterations": 100, "doi": True}}}


def test_a_licence_starts_from_the_standard_and_adds_what_only_it_knows():
    licence = {
        "ip_survey": {"source_crs": 32647, "inversion_settings": {"excluded_injections": []}}
    }
    merged = apply_processing_standard(licence, STANDARD)
    assert merged["ip_survey"]["source_crs"] == 32647
    assert merged["ip_survey"]["inversion_settings"] == {
        "max_iterations": 100,
        "doi": True,
        "excluded_injections": [],
    }
    # A licence restating a standard value unchanged is no exception.
    same = {"ip_survey": {"inversion_settings": {"max_iterations": 100}}}
    assert (
        apply_processing_standard(same, STANDARD)["ip_survey"]["inversion_settings"][
            "max_iterations"
        ]
        == 100
    )


def test_a_licence_changes_a_standard_value_only_with_its_reason():
    changed = {"ip_survey": {"inversion_settings": {"max_iterations": 40}}}
    with pytest.raises(ValueError, match="ip_survey.inversion_settings.max_iterations is 40"):
        apply_processing_standard(changed, STANDARD)
    reasoned = {
        **changed,
        "standard_exceptions": {"ip_survey.inversion_settings.max_iterations": "memory"},
    }
    merged = apply_processing_standard(reasoned, STANDARD)
    assert merged["ip_survey"]["inversion_settings"]["max_iterations"] == 40
    blank = {**changed, "standard_exceptions": {"ip_survey.inversion_settings.max_iterations": " "}}
    with pytest.raises(ValueError, match="standard_exceptions"):
        apply_processing_standard(blank, STANDARD)
    # An exception that names no change is stale and refused, so it cannot hide a later one.
    stale = {"standard_exceptions": {"ip_survey.inversion_settings.doi": "kept from before"}}
    with pytest.raises(ValueError, match="does not change"):
        apply_processing_standard(stale, STANDARD)


def test_the_shipped_standard_is_valid_settings():
    """The standard holds settings the IP inversions accept: its 2.5-D controls and, over them,
    its 3-D standard."""

    area = processing_standard()["area"]
    ip = area["ip_survey"]
    survey = IpSurveyConfig(**ip)
    assert survey.inversion_settings["repeat_uncertainty"] is True
    assert survey.volume_settings["core_cell_m"] == 25.0
