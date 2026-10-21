"""The checked-in drill calculation specifications are consistent before any input is read.

A drill calculation runs for hours on inputs that may not exist yet, so the choices that can be
checked from the specification alone are checked here: its keys, its search settings, the
grade model against the downhole groups, and every declared sensitivity variant.
"""

import json
from pathlib import Path

import pytest

from mining_pipeline.core.drilling.contracts import TrajectorySearch
from mining_pipeline.core.drilling.hole_evidence import method_precedence
from mining_pipeline.core.geostatistics import Anisotropy
from mining_pipeline.core.interpretation.geophysical_members import MEMBER_DOI_CHOICES
from mining_pipeline.engine.workflows.drill_targeting import _with_overrides, variant_rebuilds
from mining_pipeline.engine.workflows.operations import _NATIVE_SPEC_KEYS

SPECS = sorted((Path(__file__).resolve().parents[1] / "config" / "drilling").glob("*.json"))


@pytest.mark.parametrize("path", SPECS, ids=[path.stem for path in SPECS])
def test_a_drill_specification_is_consistent(path):
    spec = json.loads(path.read_text(encoding="utf-8"))
    assert set(spec) <= _NATIVE_SPEC_KEYS["drilling.calculate"]
    TrajectorySearch(**{k: v for k, v in spec["designs"]["search"].items() if k != "basis"})
    window = spec["grid"]["extent"].get("window")
    if window:
        xmin, ymin, xmax, ymax = window["bounds"]
        assert xmin < xmax and ymin < ymax
    downhole = spec["targets"]["sources"]["downhole"]
    assert downhole["elements"], "outcome intervals and blind tests are scored on these levels"
    # Which of a sample's analyses counts is declared, not left to column order.
    method_precedence(spec["holes"]["historical"]["analyses"])
    for recent in spec["holes"].get("recent", []):
        if recent.get("core_pxrf"):
            # Each reading stands for the core halfway to its neighbours, up to this spacing.
            assert "pxrf_support_m" not in recent
            assert recent["pxrf_maximum_spacing_m"] > 0
    panels = spec.get("structure", {}).get("trench_panels")
    if panels:
        assert {"path", "layer", "text_columns", "zones", "depth_m", "position_sd_m"} <= set(panels)
        assert panels["maximum_residual_m"] > 0
        assert set(panels["zones"]) & set(spec["structure"]["trench_zones"])
    if "grade_model" in spec:
        grade = spec["grade_model"]
        assert "grade_model" in spec["targets"]["sources"]
        read_twice = {
            name
            for name, sources in downhole["groups"].items()
            if set(sources) & set(grade["sources"])
        }
        assert not read_twice, "one survey cannot corroborate itself"
        for element in grade["elements"].values():
            assert element["target_cutoff"] in element["cutoffs"]
        orientation = grade["anisotropy"]
        ranges = orientation["ranges_m"]
        Anisotropy(
            orientation["dip_azimuth_deg"],
            orientation["dip_deg"],
            orientation.get("pitch_deg", 0.0),
            ranges[1] / ranges[0],
            ranges[2] / ranges[0],
        )
        assert 0.0 <= grade["variogram"]["nugget"] < 1.0
        assert 0.0 < grade.get("informed_relative_variance", 0.75) < 1.0
    assert spec["geophysics"]["ip"].get("member_doi", "member_sensitivity") in MEMBER_DOI_CHOICES
    for variant in spec.get("sensitivity", {}).get("variants", []):
        changed = _with_overrides(spec, variant["overrides"])
        variant_rebuilds(variant["overrides"])
        assert changed["geophysics"]["ip"].get("member_doi", "member_sensitivity") in (
            MEMBER_DOI_CHOICES
        )


def test_the_zn_l5_target_plane_is_the_grade_continuity_plane():
    # Grade intervals report their crossing angle to the grade model's plane and designs to
    # the declared target plane; one structural reading must give both, or a hole would be
    # ranked on one angle and reported on another.
    spec = json.loads(
        next(path for path in SPECS if path.stem == "nergui_undur_zn_l5_targeting").read_text(
            encoding="utf-8"
        )
    )
    plane = spec["designs"]["geometry"]["plane"]
    orientation = spec["grade_model"]["anisotropy"]
    assert plane["dip_azimuth_deg"] == orientation["dip_azimuth_deg"]
    assert plane["dip_deg"] == orientation["dip_deg"]
    # The study judges IP members by the chargeability pair and tests the other two choices beside it.
    assert spec["geophysics"]["ip"]["member_doi"] == "base_judged_ip"
    switched = sorted(
        variant["overrides"]["geophysics.ip.member_doi"]
        for variant in spec["sensitivity"]["variants"]
        if "geophysics.ip.member_doi" in variant["overrides"]
    )
    assert switched == ["base_judged", "member_sensitivity"]
