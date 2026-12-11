"""One processing standard for every licence: each licence's settings and each operation's
native specification start from it, and a document changes a standard value only by naming the
change and its reason."""

from __future__ import annotations

import json
from dataclasses import fields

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
    # A licence restating a standard value holds a copy that would hide a later change.
    same = {"ip_survey": {"inversion_settings": {"max_iterations": 100}}}
    with pytest.raises(ValueError, match="restates the processing standard's 100"):
        apply_processing_standard(same, STANDARD)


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
    spec = {"project": "X", "grid": {"basis": "own words"}}
    laid = lay_standard(spec, standard, label="specification")
    assert laid == {
        "project": "X",
        "percentile": 95.0,
        "grid": {"basis": "own words", "variogram": "spherical", "minimum_pairs": 30},
    }
    reasoned = {"grid": {"minimum_pairs": 20}, "standard_exceptions": {"grid.minimum_pairs": "few"}}
    once = lay_standard(reasoned, standard, label="specification")
    assert once["grid"]["minimum_pairs"] == 20
    assert once["standard_exceptions"] == {"grid.minimum_pairs": "few"}
    # A laid specification holds every standard value, so it is passed on, never laid again.
    with pytest.raises(ValueError, match="percentile restates"):
        lay_standard(once, standard, label="specification")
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
    _shipped(monkeypatch, {"area": {}, "area_basis": {}, "operations": {"op": section}})
    try:
        with pytest.raises(ValueError, match=r"without a basis: \['grid.lag'\]"):
            standard_module.processing_standard()
        section["basis"] = {"grid.cell": "x", "grid.lag": "y", "grid.other": "z"}
        _shipped(monkeypatch, {"area": {}, "area_basis": {}, "operations": {"op": section}})
        with pytest.raises(ValueError, match="does not hold"):
            standard_module.processing_standard()
    finally:
        standard_module.processing_standard.cache_clear()


def test_every_area_value_has_its_basis_beside_the_sections(monkeypatch):
    """The area sections are laid under every licence config, so their reasons stand outside
    them, by dotted path; a block's reason covers the values inside it."""

    area = {"ip_survey": {"inversion_settings": {"floor": 0.2, "bounds": {"low": 0.0}}}}
    try:
        _shipped(monkeypatch, {"area": area})
        with pytest.raises(ValueError, match="area_basis"):
            standard_module.processing_standard()
        basis = {"ip_survey.inversion_settings.floor": "Judgement: a floor."}
        _shipped(monkeypatch, {"area": area, "area_basis": basis})
        with pytest.raises(ValueError, match=r"area values without a basis: .*bounds\.low"):
            standard_module.processing_standard()
        basis["ip_survey.inversion_settings.bounds"] = "Physical limits."
        _shipped(monkeypatch, {"area": area, "area_basis": basis})
        assert standard_module.processing_standard()["area"] == area
        basis["ip_survey.inversion_settings.gone"] = "A value no longer there."
        _shipped(monkeypatch, {"area": area, "area_basis": basis})
        with pytest.raises(ValueError, match="does not hold"):
            standard_module.processing_standard()
    finally:
        standard_module.processing_standard.cache_clear()


def test_the_shipped_area_values_each_state_a_basis_and_label_their_judgements():
    standard = processing_standard()
    basis = standard["area_basis"]
    assert all(reason.strip() for reason in basis.values())
    # A value with no published source says so, so it can be found and replaced.
    assert basis["ip_survey.inversion_settings.doi_threshold"].startswith("Judgement: ")
    assert basis["magnetic_survey.inversion_settings.body_absolute_levels_si"].startswith(
        "Judgement: "
    )
    assert (
        "Li & Oldenburg 1996"
        in basis["magnetic_survey.inversion_settings.inversion_data_reference"]
    )
    assert basis["magnetic_survey.inversion_settings.inversion_blas_threads"].startswith(
        "Measured "
    )


def test_each_method_s_doi_level_is_its_one_definition_and_the_standard_holds_it():
    """A reader of a record that names no DOI level takes its method's one definition, which is
    the settings' default and the value the processing standard states with its basis."""

    from mining_pipeline.core.ip.contracts import InversionSettings
    from mining_pipeline.core.magnetics.contracts import CampaignSettings
    from mining_pipeline.core.sensitivity_doi import (
        ELECTRICAL_DOI_THRESHOLD,
        MAGNETIC_DOI_THRESHOLD,
    )

    area = processing_standard()["area"]
    magnetic = area["magnetic_survey"]["inversion_settings"]["doi_threshold"]
    electrical = area["ip_survey"]["inversion_settings"]["doi_threshold"]
    assert (magnetic, electrical) == (MAGNETIC_DOI_THRESHOLD, ELECTRICAL_DOI_THRESHOLD)
    assert InversionSettings().doi_threshold == ELECTRICAL_DOI_THRESHOLD
    assert {field.name: field.default for field in fields(CampaignSettings)}[
        "doi_threshold"
    ] == MAGNETIC_DOI_THRESHOLD
    assert MAGNETIC_DOI_THRESHOLD != ELECTRICAL_DOI_THRESHOLD


def test_the_shipped_operation_sections_load():
    operations = processing_standard()["operations"]
    assert operations
    for operation, section in operations.items():
        assert operation_standard(operation) == section["specification"]


def test_every_operation_section_sets_keys_its_specification_holds():
    from mining_pipeline.engine.phase_registry import operation_spec

    for operation, values in (
        (name, section["specification"])
        for name, section in processing_standard()["operations"].items()
    ):
        keys = {key.removesuffix("[]").removesuffix("?") for key in values}
        declared = operation_spec(operation).native_keys
        assert declared is None or keys <= declared, (operation, sorted(keys - declared))


def test_a_pending_value_is_checked_and_laid_under_nothing():
    pending = processing_standard()["pending"]
    assert pending["drilling.database-package"]["specification"] == {"plan_margin_m": 300.0}
    assert operation_standard("drilling.database-package") == {}
    spec = {"plan_margin_m": 250.0}
    assert standard_specification("drilling.database-package", spec) == spec


def test_a_satellite_threshold_with_no_published_source_says_it_is_a_judgement():
    operations = processing_standard()["operations"]
    systems = operations["interpretation.mineral-systems"]["basis"]
    mapping = operations["interpretation.geological-mapping"]["basis"]
    for basis in (
        systems["percentile"],
        systems["minimum_polygon_area_m2"],
        systems["minimum_valid_pixels"],
        systems["silica_trend"],
        mapping["spectral_percentile"],
        mapping["minimum_polygon_area_m2"],
    ):
        assert basis.startswith("Judgement: ")
    # The mapping's own percentiles differ from the standard's 95 and are named beside it.
    assert "75th" in mapping["spectral_percentile"] and "90th" in mapping["spectral_percentile"]


def test_the_decisions_stand_in_the_standard():
    operations = processing_standard()["operations"]
    assert operations["pxrf.process"]["specification"]["take_all_elements"] is True
    assert {
        operations[name]["specification"]["vegetation_ndvi"]
        for name in (
            "remote-sensing.process",
            "interpretation.geological-mapping",
            "interpretation.mineral-systems",
        )
    } == {0.3}
    terrain = operations["terrain.process"]["specification"]
    assert len(terrain["sources[]"]["derivatives"]) == 14
    assert terrain["boundary_buffer_m"] == 500.0 and terrain["tpi_radius_cells"] == 1
    assert operations["interpretation.scene"]["specification"]["elements"] == [
        "Cu", "Zn", "Pb", "Mo", "Au", "As", "Fe",
    ]  # fmt: skip
    # The owner's decision of 27 November 2026 ("lets show all 3d bodies by default"): every
    # magnetic level the view lists (those of 12 November) opens shown; the view's own default
    # is the standard's.
    from mining_pipeline.engine.workflows.interpretation_scene import SceneSpec

    shells = operations["interpretation.scene"]["specification"]["magnetic_shells"]
    assert shells == [
        {"quantity": "susceptibility", "level_si": 0.01},
        {"quantity": "susceptibility", "level_si": 0.05},
        {"quantity": "mvi_amplitude", "level_si": 0.01},
    ]
    default = SceneSpec.model_fields["magnetic_shells"].default
    assert [level.model_dump() for level in default] == shells
    basis = operations["interpretation.scene"]["basis"]["magnetic_shells"]
    assert "lets show all 3d bodies by default" in basis and "27 November 2026" in basis
    # The owner's decision of 11 December 2026: the satellite image opens shown on the ground,
    # and the view's own default is the standard's.
    assert operations["interpretation.scene"]["specification"]["satellite_image_shown"] is True
    assert SceneSpec.model_fields["satellite_image_shown"].default is True
    basis = operations["interpretation.scene"]["basis"]["satellite_image_shown"]
    assert "11 December 2026" in basis and "not data" in basis


def test_the_inversions_a_drill_calculation_reads_carry_their_posterior_and_it_reads_it():
    from mining_pipeline.core.ip.contracts import Settings3D, section_settings
    from mining_pipeline.core.magnetics.contracts import CampaignSettings

    standard = processing_standard()
    ip = standard["area"]["ip_survey"]
    # The 2.5-D sections, and the joint 3-D models, which lay their own controls over them.
    assert section_settings(ip["inversion_settings"]).posterior_sd is True
    assert Settings3D(**{**ip["inversion_settings"], **ip["volume_settings"]}).posterior_sd
    magnetic = CampaignSettings(
        target_epsg=32647, **standard["area"]["magnetic_survey"]["inversion_settings"]
    )
    # The scalar and MVI models of declared areas only, not of a run over a whole licence; the
    # MVI is the smooth Cartesian fit, the model whose posterior is estimated.
    assert magnetic.inversion_posterior_sd == "both"
    assert magnetic.inversion_posterior_scopes == "areas"
    assert magnetic.inversion_irls_iterations == 0
    drilling = standard["operations"]["drilling.calculate"]
    assert drilling["specification"]["geophysics"] == {"posterior": "information"}
    assert "Shafer" in drilling["basis"]["geophysics.posterior"]
