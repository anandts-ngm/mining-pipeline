"""Unit, qualifier and control identity survive geochemical processing."""

from types import SimpleNamespace
from typing import Any

import geopandas as gpd
import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import assay_lab, pxrf, pxrf_readers, qc_controls
from mining_pipeline.core.interpretation import fractionation
from mining_pipeline.core.qaqc import Decision
from mining_pipeline.phases.phase07_rock_chip_sampling import Phase07RockChipSampling
from mining_pipeline.phases.phase08_orientation_geochem import Phase08OrientationGeochem
from mining_pipeline.phases.phase09_soil_grid import Phase09SoilGrid


def test_vanta_declared_units_scale_values_errors_and_limits(tmp_path):
    source = tmp_path / "units.csv"
    pd.DataFrame(
        {
            "Units": ["PPM", "%", "PPB", "wt.%"],
            "Cu Concentration": [1.0, 1.0, 1.0, 1.0],
            "Cu Error1s": [0.1, 0.1, 0.1, 0.1],
        }
    ).to_csv(source, index=False)
    result = pxrf_readers.read_vanta_export(source).results
    assert result.concentration_ppm.tolist() == pytest.approx([1.0, 10_000, 0.001, 10_000])
    assert result.error_1s_ppm.tolist() == pytest.approx([0.1, 1000, 0.0001, 1000])
    assert result.detection_limit_ppm.tolist() == pytest.approx([0.3, 3000, 0.0003, 3000])


def test_vanta_rejects_an_unknown_declared_concentration_unit(tmp_path):
    source = tmp_path / "unknown-unit.csv"
    pd.DataFrame({"Units": ["counts"], "Cu Concentration": [1], "Cu Error1s": [0.1]}).to_csv(
        source, index=False
    )
    with pytest.raises(pxrf.PXRFError, match="unit"):
        pxrf_readers.read_vanta_export(source)


@pytest.mark.parametrize("dialect", ["raw", "processed"])
def test_numeric_nondetect_qualifier_preserves_the_reported_limit(tmp_path, dialect):
    source = tmp_path / f"{dialect}.csv"
    values = ["<5", "< 1.5e1", "<LOD", None, "2.0"]
    frame = (
        pd.DataFrame({"Cu Concentration": values, "Cu Error1s": [10.0] * 5})
        if dialect == "raw"
        else pd.DataFrame({"Sample_ID": [f"S{i}" for i in range(5)], "Cu_ppm": values})
    )
    frame.to_csv(source, index=False)
    reader = (
        pxrf_readers.read_vanta_export if dialect == "raw" else pxrf_readers.read_screening_workbook
    )
    results = reader(source).results
    assert results.censored.tolist() == [True, True, True, False, False]
    assert results.missing.tolist() == [False, False, False, True, False]
    assert results.detection_limit_ppm.iloc[:2].tolist() == pytest.approx([5.0, 15.0])
    assert results.concentration_ppm.iloc[:4].isna().all()
    assert results.concentration_ppm.iloc[4] == 2.0
    if dialect == "raw":
        assert results.detection_limit_ppm.iloc[2] == 30.0
    else:
        assert pd.isna(results.detection_limit_ppm.iloc[2])


def test_assay_scientific_notation_preserves_values_and_qualifiers(tmp_path):
    source = tmp_path / "UB123456.csv"
    source.write_text(
        '"UB123456 3 42"\nReceived 1-Jan-26,\nReported 2-Jan-26,\n'
        '"batch","Cu","Au","Fe"\n"METHOD","ICP","FA","ICP"\n'
        '"LDETECTION","0.5","0.1","0.01"\n'
        '"UDETECTION","10000","1000","50"\n"UNITS","PPM","PPB","%"\n'
        '"S1",1.5E3,<2.5e1,>+1.2E0\n"S2",+.5,1.,.25\n',
        encoding="cp1252",
    )
    results = assay_lab.read_sgs_certificate(source).results.set_index(["sample_id", "element"])
    assert results.loc[("S1", "Cu"), "value_ppm"] == 1500.0
    assert results.loc[("S1", "Au"), "value_ppm"] == pytest.approx(0.025)
    assert results.loc[("S1", "Au"), "censored"]
    assert results.loc[("S1", "Fe"), "value_ppm"] == 12_000.0
    assert results.loc[("S1", "Fe"), "over_limit"]
    assert not results.not_analysed.any()


def test_crm_insertions_cannot_cancel_opposite_failures():
    certified = (qc_controls.CertifiedValue("STD", "Cu", 100, None, 98, 102, None),)
    measured = pd.DataFrame(
        {
            "sample_id": ["LOW", "HIGH"],
            "code": ["STD"] * 2,
            "element": ["Cu"] * 2,
            "value_ppm": [50.0, 150.0],
        }
    )
    assessment = qc_controls.crm_assessment(measured, certified)
    assert len(assessment) == 2
    assert assessment.verdict.tolist() == ["FAIL", "FAIL"]
    assert assessment.sample_id.tolist() == ["LOW", "HIGH"]
    assert assessment.readings.tolist() == [1, 1]


def test_crm_uses_the_certified_asymmetric_window():
    certified = (qc_controls.CertifiedValue("STD", "Cu", 100, None, 97, 102, None),)
    measured = pd.DataFrame({"code": ["STD"], "element": ["Cu"], "value_ppm": [97.1]})
    assert qc_controls.crm_assessment(measured, certified).verdict.tolist() == ["PASS"]


@pytest.mark.parametrize("phase_number", [7, 8, 9])
def test_declared_field_samples_stay_in_ground_observation_layers(tmp_path, phase_number):
    journal = pd.DataFrame(
        {
            "sample_id": ["PRIMARY", "ROUTINE", "UNLABELLED", "STANDARD"],
            "control_kind": ["field", "field", "unknown", "crm"],
            "easting": [500000.0, 500001.0, 500002.0, 500003.0],
            "northing": [5100000.0] * 4,
            "regolith": [None] * 4,
            "line_id": [None] * 4,
            "station_id": ["A", "B", "C", "D"],
        }
    )
    ctx: Any = SimpleNamespace(
        config=SimpleNamespace(target_epsg=32649),
        data_name=lambda description, **kwargs: f"{description}.{kwargs['ext']}",
    )
    if phase_number == 7:
        per_sample = journal[["sample_id"]].assign(in_submission=True, has_certificate=True)
        path = Phase07RockChipSampling()._write_sampling_gpkg(ctx, tmp_path, journal, per_sample)
        layer = "rockchip_sample_point"
    elif phase_number == 8:
        path = Phase08OrientationGeochem()._write_soil_gpkg(ctx, tmp_path, journal, None)
        layer = "soil_sample_point"
    else:
        points = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            journal, geometry=gpd.points_from_xy(journal.easting, journal.northing), crs=32649
        )
        path = Phase09SoilGrid()._write_points_gpkg(ctx, tmp_path, points)
        layer = "soil_sample_point"
    assert set(gpd.read_file(path, layer=layer).sample_id) == {"PRIMARY", "ROUTINE", "UNLABELLED"}
    assert gpd.read_file(path, layer="qaqc_sample_point").sample_id.tolist() == ["STANDARD"]


@pytest.mark.parametrize(
    ("numerator_state", "denominator_state", "bound"),
    [
        ("exact", "exact", None),
        ("left", "exact", "upper"),
        ("right", "exact", "lower"),
        ("exact", "left", "lower"),
        ("exact", "right", "upper"),
        ("left", "right", "upper"),
        ("right", "left", "lower"),
        ("left", "left", "indeterminate"),
        ("right", "right", "indeterminate"),
    ],
)
def test_fractionation_respects_both_censor_directions(numerator_state, denominator_state, bound):
    results = pd.DataFrame(
        [
            {
                "sample_id": "S1",
                "analyte": element,
                "element": element,
                "method": "IC40A",
                "value_ppm": value,
                "censored": state == "left",
                "over_limit": state == "right",
                "not_analysed": False,
            }
            for element, value, state in [
                ("Nb", 5.0, numerator_state),
                ("Ta", 1.0, denominator_state),
            ]
        ]
    )
    table = fractionation.fractionation_table(results)
    row = table.loc["S1"]
    assert bool(row.Nb_Ta_measured) == (bound is None)
    if bound is None:
        assert pd.isna(row.Nb_Ta_bound)
    else:
        assert row.Nb_Ta_bound == bound
    if bound == "indeterminate":
        assert pd.isna(row.Nb_Ta)
    else:
        assert row.Nb_Ta == 5.0
    screen = fractionation.screen_pegmatites(results)
    assert screen.summary["Nb_Ta"]["fertile_count"] == int(bound is None)
    assert screen.indicator_max_ppm["Nb"] == (5.0 if numerator_state == "exact" else None)


def test_missing_and_bounded_crm_insertions_remain_identifiable():
    certified = (qc_controls.CertifiedValue("STD", "Cu", 100, None, 98, 102, None),)
    measured = pd.DataFrame(
        {
            "sample_id": ["MISSING", "UPPER", "LOWER"],
            "code": ["STD"] * 3,
            "element": ["Cu"] * 3,
            "value_ppm": [None, 100.0, 100.0],
            "censored": [False, True, False],
            "over_limit": [False, False, True],
        }
    )
    assessment = qc_controls.crm_assessment(measured, certified)
    assert assessment.sample_id.tolist() == ["MISSING", "UPPER", "LOWER"]
    assert assessment.verdict.tolist() == ["UNASSESSABLE"] * 3


def test_fractionation_needs_a_declared_method_between_a_screen_and_its_reassay():
    results = pd.DataFrame(
        {
            "sample_id": ["S1"] * 3,
            "analyte": ["Nb", "Nb", "Ta"],
            "element": ["Nb", "Nb", "Ta"],
            "method": ["IC40A", "XRF75", "IC40A"],
            "value_ppm": [5.0, 100.0, 1.0],
            "censored": [False] * 3,
            "over_limit": [True, False, False],
            "not_analysed": [False] * 3,
        }
    )
    screen = fractionation.screen_pegmatites(results)
    assert "Nb_Ta" not in screen.table
    assert "Nb_Ta" not in screen.summary


def test_fractionation_missing_analyte_cannot_borrow_a_qualifier_from_another_row():
    results = pd.DataFrame(
        {
            "sample_id": ["S1"] * 3,
            "analyte": ["Nb", "Nb", "Ta"],
            "element": ["Nb", "Nb", "Ta"],
            "method": ["IC40A"] * 3,
            "value_ppm": [None, 5.0, 1.0],
            "censored": [False, True, False],
            "over_limit": [False] * 3,
            "not_analysed": [True, False, False],
        }
    )
    screen = fractionation.screen_pegmatites(results)
    assert screen.table.loc["S1", "Nb_Ta_bound"] == "upper"
    assert not screen.table.loc["S1", "Nb_Ta_measured"]


def test_vanta_scales_a_reported_percent_detection_limit(tmp_path):
    source = tmp_path / "percent-limit.csv"
    pd.DataFrame({"Units": ["%"], "Cu Concentration": ["<1.5e-4"], "Cu Error1s": [0.01]}).to_csv(
        source, index=False
    )
    result = pxrf_readers.read_vanta_export(source).results.iloc[0]
    assert result.detection_limit_ppm == pytest.approx(1.5)
    assert result.error_1s_ppm == 100.0
    assert result.censored and not result.missing


@pytest.mark.parametrize("phase_number", [8, 9])
@pytest.mark.parametrize("verdict", ["PASS", "WARNING", "FAIL", "UNASSESSABLE", "NOT_CERTIFIED"])
def test_crm_gate_requires_acceptable_individual_verdicts(phase_number, verdict):
    assessment = pd.DataFrame({"code": ["STD"], "element": ["Cu"], "verdict": [verdict]})
    ctx: Any = SimpleNamespace(dry_run=False)
    if phase_number == 8:
        phase = Phase08OrientationGeochem()
        phase._crm_lab = assessment
        report = phase.qaqc(ctx)
        name = "Laboratory CRM recovery assessed"
    else:
        grid_phase = Phase09SoilGrid()
        grid_phase._crm = assessment
        report = grid_phase.qaqc(ctx)
        name = "CRM performance assessed"
    item = next(item for item in report.items if item.item == name)
    expected = {"PASS": Decision.PASS, "FAIL": Decision.FAIL}.get(verdict, Decision.PENDING)
    assert item.decision == expected
