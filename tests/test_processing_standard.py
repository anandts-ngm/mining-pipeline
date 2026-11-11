"""One processing standard for every licence: each licence's settings and each operation's
native specification start from it, and a document changes a standard value only by naming the
change and its reason."""

from __future__ import annotations

import json

import pytest

from mining_pipeline.config import (
    IpSurveyConfig,
    apply_processing_standard,
    processing_standard,
)
from mining_pipeline.core import processing_standard as standard_module
from mining_pipeline.core.processing_standard import (
    lay_standard,
    operation_standard,
    standard_specification,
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


def test_a_specification_is_laid_mapping_by_mapping_and_lists_are_compared_whole():
    standard = {"percentile": 95.0, "grid": {"variogram": "spherical", "minimum_pairs": 30}}
    spec = {"project": "X", "grid": {"basis": "own words"}, "percentile": 95}
    laid = lay_standard(spec, standard, label="specification")
    assert laid == {
        "project": "X",
        "percentile": 95,
        "grid": {"basis": "own words", "variogram": "spherical", "minimum_pairs": 30},
    }
    # Laying the result again gives it back, with its exceptions, so every reader may lay it.
    reasoned = {"grid": {"minimum_pairs": 20}, "standard_exceptions": {"grid.minimum_pairs": "few"}}
    once = lay_standard(reasoned, standard, label="specification")
    assert lay_standard(once, standard, label="specification") == once
    assert once["grid"]["minimum_pairs"] == 20
    with pytest.raises(ValueError, match="grid.minimum_pairs is 20"):
        lay_standard({"grid": {"minimum_pairs": 20}}, standard, label="specification")
    lists = {"levels": [0.01, 0.02]}
    with pytest.raises(ValueError, match="levels is"):
        lay_standard({"levels": [0.01]}, lists, label="specification")
    # A block the standard sets cannot be switched off without a reason either.
    with pytest.raises(ValueError, match="grid is None"):
        lay_standard({"grid": None}, standard, label="specification")


def test_a_setting_of_every_item_is_laid_under_each_and_an_item_is_named_by_its_id():
    standard = {"populations[]": {"tolerance_m": 10}}
    spec: dict = {"populations": [{"id": "soil"}, {"id": "rock", "tolerance_m": 25}, "x"]}
    with pytest.raises(ValueError, match=r"populations\[rock\]\.tolerance_m is 25"):
        lay_standard(spec, standard, label="specification")
    spec["standard_exceptions"] = {"populations[rock].tolerance_m": "a handheld GPS"}
    laid = lay_standard(spec, standard, label="specification")
    assert laid["populations"] == [
        {"id": "soil", "tolerance_m": 10},
        {"id": "rock", "tolerance_m": 25},
        "x",
    ]
    # Without the list there is nothing to lay it under.
    assert lay_standard({}, standard, label="specification") == {}


def test_an_optional_block_takes_the_standard_only_where_the_document_switches_it_on():
    standard = {"lineaments?": {"min_length_m": 500.0}}
    assert lay_standard({}, standard, label="specification") == {}
    laid = lay_standard({"lineaments": {"source": "dem"}}, standard, label="specification")
    assert laid == {"lineaments": {"source": "dem", "min_length_m": 500.0}}
    with pytest.raises(ValueError, match="lineaments.min_length_m is 250"):
        lay_standard({"lineaments": {"min_length_m": 250}}, standard, label="specification")


def test_an_operation_the_standard_holds_nothing_for_takes_no_exception():
    assert operation_standard("no.such-operation") == {}
    assert standard_specification("no.such-operation", {"a": 1}) == {"a": 1}
    with pytest.raises(ValueError, match="does not change"):
        standard_specification("no.such-operation", {"standard_exceptions": {"a": "why"}})


def _shipped(monkeypatch, document):
    payload = json.dumps(document).encode("utf8")
    monkeypatch.setattr(standard_module, "methodology_resource_bytes", lambda name: payload)
    standard_module.processing_standard.cache_clear()


def test_every_value_of_an_operation_section_has_its_basis(monkeypatch):
    section = {"specification": {"grid": {"cell": 1.0, "lag": 2.0}}, "basis": {"grid.cell": "x"}}
    _shipped(monkeypatch, {"area": {}, "operations": {"op": section}})
    try:
        with pytest.raises(ValueError, match=r"without a basis: \['grid.lag'\]"):
            standard_module.processing_standard()
        section["basis"] = {"grid.cell": "x", "grid.lag": "y", "grid.other": "z"}
        _shipped(monkeypatch, {"area": {}, "operations": {"op": section}})
        with pytest.raises(ValueError, match="does not hold"):
            standard_module.processing_standard()
    finally:
        standard_module.processing_standard.cache_clear()


def test_the_shipped_operation_sections_load():
    operations = processing_standard()["operations"]
    assert operations
    for operation, section in operations.items():
        assert operation_standard(operation) == section["specification"]
