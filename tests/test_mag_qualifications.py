"""Magnetic and IP products carry the qualifications that say what each number can mean."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from affine import Affine
from shapely.geometry import LineString, box

from mining_pipeline.core.interpretation import target_geometry as tg
from mining_pipeline.core.magnetics import anomalies, interpretation
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from tests.helpers.rasters import write_raster as _write_test_raster

EPSG = 32649


def test_an_explicit_dem_offset_without_a_stated_basis_is_refused(tmp_path):
    from mining_pipeline.engine.workflows.magnetics import process_campaign

    boundary = gpd.GeoDataFrame(geometry=[box(0, 0, 10, 10)], crs=EPSG)  # ty: ignore[no-matching-overload]
    common: dict[str, Any] = {
        "source_root": tmp_path,
        "output_dir": tmp_path / "out",
        "cache_root": tmp_path / "cache",
        "project_name": "Test",
        "data_prefix": "Test",
        "target_epsg": EPSG,
        "boundary": boundary,
        "dem_path": None,
        "run_id": "offset-basis",
    }
    with pytest.raises(MagneticCampaignError, match="basis"):
        process_campaign(
            **common, settings=CampaignSettings(target_epsg=EPSG, dem_vertical_offset_m=4.0)
        )
    # With its basis stated, the offset is accepted and the run fails only for want of data.
    with pytest.raises(MagneticCampaignError) as raised:
        process_campaign(
            **common,
            settings=CampaignSettings(
                target_epsg=EPSG,
                dem_vertical_offset_m=4.0,
                dem_vertical_offset_basis="surveyed benchmark comparison, 12 points",
            ),
        )
    assert "basis" not in str(raised.value)


@pytest.mark.parametrize("workflow", ["airborne", "ground"])
def test_every_grid_states_its_common_prediction_surface(tmp_path, workflow):
    from mining_pipeline.products import magnetics

    grids = {"residual_tmi": np.arange(16.0).reshape(4, 4)}
    transform = Affine(10, 0, 685_500, 0, -10, 5_452_400)
    settings = CampaignSettings(target_epsg=EPSG)
    if workflow == "airborne":
        state = SimpleNamespace(
            status=SimpleNamespace(value="PROVISIONAL_NON_SCORING"),
            stage=SimpleNamespace(value="QA_VALID"),
            metrics={"prediction_height_m": 1950.0},
        )
        outputs = magnetics.write_rasters(tmp_path, "test", EPSG, grids, transform, state, settings)
    else:
        ground = SimpleNamespace(
            grids=grids,
            transform=transform,
            metrics={"stage": "QA_VALID", "base_coverage_fraction": 0.0},
        )
        outputs = magnetics.write_ground_rasters(tmp_path, "test", EPSG, ground, settings)
    assert outputs
    for path in outputs:
        with rasterio.open(path) as dataset:
            caveat = dataset.tags().get("prediction_surface_caveat", "")
        assert caveat == interpretation.PREDICTION_SURFACE_CAVEAT
    assert "shortest" in caveat and "wavelength" in caveat and "above every reading" in caveat


def _airborne_lines():
    """Five north-south lines 40 m apart, flown 30 m up, with a broad unflown patch to the east."""

    eastings, northings = np.meshgrid(np.arange(5) * 40.0, np.arange(0.0, 400.0, 5.0))
    east = 500_000.0 + eastings.ravel()
    north = 5_500_000.0 + northings.ravel()
    field = 80.0 * np.exp(-(((east - 500_080.0) ** 2 + (north - 5_500_200.0) ** 2) / 60.0**2))
    return pd.DataFrame(
        {
            "easting_m": east,
            "northing_m": north,
            "gps_altitude_m": 1830.0,
            "levelled_nt": field,
        }
    )


def test_the_merged_field_marks_and_counts_what_it_interpolated(tmp_path):
    from mining_pipeline.products import magnetic_maps
    from mining_pipeline.products import magnetics as magnetic_products

    settings = CampaignSettings(target_epsg=EPSG, grid_spacing_m=10.0)
    # The render area runs 400 m east of the last line: that ground was never flown.
    area = box(499_990.0, 5_499_990.0, 500_560.0, 5_500_400.0)
    merged = interpretation.build_merged_field(
        _airborne_lines(), None, area, settings, nominal_spacing_m=40.0
    )
    metrics = merged["metrics"]
    beyond = np.isfinite(merged["distance_m"]) & (
        merged["distance_m"] > metrics["merged_inferred_beyond_m"]
    )
    assert 0.0 < metrics["merged_inferred_fraction"] < 1.0
    assert metrics["merged_inferred_fraction"] == pytest.approx(beyond.sum() / merged["mask"].sum())
    assert metrics["merged_inferred_marked_fraction"] == pytest.approx(
        merged["inferred"].sum() / merged["mask"].sum()
    )
    assert "interpolated rather than measured" in metrics["merged_inferred_note"]
    assert metrics["merged_prediction_surface_caveat"] == interpretation.PREDICTION_SURFACE_CAVEAT

    mask_path, distance_path = magnetic_maps.write_merged_support_rasters(
        tmp_path, "Test", EPSG, merged
    )
    with rasterio.open(mask_path) as dataset:
        mask = dataset.read(1, masked=True)
        tags = dataset.tags()
        assert dataset.transform == merged["transform"] and dataset.crs.to_epsg() == EPSG
    # Painted cells are exactly the interpolated patches; everything else is left blank.
    np.testing.assert_array_equal(~np.ma.getmaskarray(mask), np.flipud(merged["inferred"]))
    assert set(np.unique(mask.compressed())) == {1}
    assert "interpolated rather than measured" in tags["meaning"]
    with rasterio.open(distance_path) as dataset:
        distance = dataset.read(1, masked=True)
    np.testing.assert_allclose(
        distance.filled(np.nan), np.flipud(merged["distance_m"]).astype("float32"), equal_nan=True
    )
    layers = magnetic_products._merged_support_qgis_layers(tmp_path / "Test.qgz", tmp_path, "Test")
    assert [layer.visible for layer in layers] == [True, False]
    assert "interpolated" in layers[0].name.casefold()


def test_merged_derivatives_say_how_the_outline_was_filled_for_the_transform(tmp_path):
    from rasterio.transform import from_origin

    from mining_pipeline.engine.workflows.merged_field import write_merged_field_derivatives

    source = tmp_path / "inputs"
    source.mkdir()
    values = np.full((16, 16), 5.0, dtype="float32")
    values[:3, :5] = -9999
    _write_test_raster(
        source / "Test_Phase11_Magnetic_Merged_residual_tmi_v01.tif",
        width=16,
        height=16,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(500_000, 5_500_000, 10, 10),
        nodata=-9999,
        values=values,
        indexes=1,
    )
    (source / "Test_Phase11_Magnetic_Campaign_Manifest_v01.json").write_text(
        json.dumps({"metrics": {"merged_gap_cells": 3, "merged_inferred_fraction": 0.25}})
    )
    result = write_merged_field_derivatives(
        source, tmp_path / "outputs", data_prefix="Test", upward_heights_m=(25.0,)
    )
    document = json.loads(result.document.read_text(encoding="utf-8"))
    assert document["transform_fill"]["cells_filled"] == 15
    assert "field mean" in document["transform_fill"]["method"]
    assert any("3 cell(s) inside the merged outline" in item for item in document["qualifications"])
    with rasterio.open(result.grids[0]) as dataset:
        tags = dataset.tags()
    assert "field mean" in tags["TRANSFORM_FILL"]
    assert tags["MERGE_INFERRED_FRACTION"] == "0.25"


def _bump_grid():
    xx, yy = np.meshgrid(np.arange(60) * 10.0, np.arange(60) * 10.0)
    return {
        "residual_tmi": 300.0 * np.exp(-(((xx - 300.0) ** 2 + (yy - 300.0) ** 2) / 50.0**2)),
    }, Affine(10.0, 0.0, 500_000.0, 0.0, -10.0, 5_500_600.0)


def test_picks_say_they_have_no_depth_thickness_or_volume(tmp_path):
    from mining_pipeline.products import magnetic_maps

    assert "no depth, thickness or volume" in anomalies.INTERPRETATION_CAVEAT
    grids, transform = _bump_grid()
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(500_000.0, 5_500_000.0, 500_600.0, 5_500_600.0)], crs=EPSG
    )
    picks = anomalies.pick_anomalies(grids, transform, boundary, epsg=EPSG)
    assert len(picks)
    assert picks["qualification"].eq(anomalies.INTERPRETATION_CAVEAT).all()
    csv = pd.read_csv(magnetic_maps.write_anomaly_csv(tmp_path, "Test", picks))
    assert csv["qualification"].eq(anomalies.INTERPRETATION_CAVEAT).all()
    summary = anomalies.pick_summary(picks, grids)
    assert summary["anomaly_pick_qualification"] == anomalies.INTERPRETATION_CAVEAT
    empty = anomalies.pick_anomalies(
        {"residual_tmi": np.zeros((5, 5))}, transform, boundary, epsg=EPSG
    )
    assert "qualification" in empty.columns


def _report_text(path, facts) -> str:
    from pypdf import PdfReader

    from mining_pipeline.products import scientific_report

    scientific_report.write_run_report(
        path,
        project_name="Test",
        run_id="caveats",
        epsg=EPSG,
        phases=[],
        artifacts=[],
        facts=facts,
    )
    text = "\n".join(page.extract_text() for page in PdfReader(path).pages)
    # The base PDF font encodes an apostrophe as a right single quote, so text extraction
    # returns it as one.
    return " ".join(text.replace("’", "'").split())


def test_the_campaign_pick_caveat_is_a_report_bullet_only_when_picks_exist(tmp_path):
    grids, transform = _bump_grid()
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(500_000.0, 5_500_000.0, 500_600.0, 5_500_600.0)], crs=EPSG
    )
    picked = anomalies.pick_anomalies(grids, transform, boundary, epsg=EPSG)
    flat = {"residual_tmi": np.zeros((5, 5))}
    empty = anomalies.pick_anomalies(flat, transform, boundary, epsg=EPSG)
    assert len(picked) and not len(empty)
    for name, metrics, bullets in (
        ("picked", anomalies.pick_summary(picked, grids), 1),
        ("empty", anomalies.pick_summary(empty, flat), 0),
    ):
        text = _report_text(
            tmp_path / f"{name}.pdf",
            [{"title": "Phase 11: Magnetic campaign", "result": {"metrics": metrics}}],
        )
        assert text.count(f"- {anomalies.INTERPRETATION_CAVEAT}") == bullets


def test_area_target_facts_carry_the_pick_caveat(tmp_path):
    from mining_pipeline.engine.workflows import target_reports

    campaign = tmp_path / "own"
    campaign.mkdir()
    pd.DataFrame(
        [{"anomaly_id": "AN-001", "easting_m": 500_300.0, "northing_m": 5_500_300.0}]
    ).to_csv(campaign / f"Test{target_reports.PICKS_SUFFIX}", index=False)
    geometry = tmp_path / "geometry.json"
    geometry.write_text(json.dumps({"bodies": [], "ip_zones": [], "overlaps": []}))
    result = target_reports.write_target_facts(
        geometry,
        tmp_path / "deliverables",
        tmp_path / "reports",
        facts=target_reports.AreaFacts(
            areas=(("north", "North"),), block_area={}, own_campaigns={"north": campaign}
        ),
        data_prefix="Test",
        project_title="Test",
        licence_name="Licence",
    )
    document = json.loads(result.read_text(encoding="utf-8"))
    for record in document["areas"]:
        assert record["anomaly_picks"]
        assert anomalies.INTERPRETATION_CAVEAT in record["qualifications"]
    text = _report_text(
        tmp_path / "report.pdf", [{"title": "Phase 11: Target facts", "result": document}]
    )
    assert text.count(f"- {anomalies.INTERPRETATION_CAVEAT}") == 1


def test_the_merged_field_caveats_reach_the_report_from_the_operation_facts(tmp_path):
    from mining_pipeline.engine.workflows.merged_field import write_merged_field_derivatives
    from mining_pipeline.engine.workflows.operations import _result_facts
    from mining_pipeline.products import magnetic_maps

    settings = CampaignSettings(target_epsg=EPSG, grid_spacing_m=10.0)
    area = box(499_990.0, 5_499_990.0, 500_560.0, 5_500_400.0)
    merged = interpretation.build_merged_field(
        _airborne_lines(), None, area, settings, nominal_spacing_m=40.0
    )
    campaign = tmp_path / "campaign"
    campaign.mkdir()
    magnetic_maps.write_merged_raster(campaign, "Test", EPSG, merged)
    (campaign / "Test_Phase11_Magnetic_Campaign_Manifest_v01.json").write_text(
        json.dumps({"metrics": merged["metrics"]}), encoding="utf-8"
    )
    output = tmp_path / "scientific"
    result = write_merged_field_derivatives(
        campaign, output, data_prefix="Test", upward_heights_m=(25.0,)
    )
    note = merged["metrics"]["merged_inferred_note"]
    assert "interpolated rather than measured" in note
    recorded = json.loads(result.document.read_text(encoding="utf-8"))["qualifications"]
    assert result.qualifications == tuple(recorded)
    assert note in result.qualifications
    text = _report_text(
        tmp_path / "report.pdf",
        [
            {
                "title": "Phase 11: Merged field",
                "result": _result_facts("interpretation.merged-field", result, output),
            }
        ],
    )
    assert text.count(f"- {note}") == 1
    assert text.count(f"- {interpretation.PREDICTION_SURFACE_CAVEAT}") == 1


def test_a_body_states_what_its_depth_to_top_means():
    grid = np.zeros((6, 8, 8))
    grid[3:6, 2:5, 2:5] = 1.0
    found = tg.volume_targets(
        grid,
        origin=(0.0, 0.0, 0.0),
        cell=25.0,
        level=0.5,
        quantity="susceptibility",
        unit="SI",
        source="synthetic",
        level_basis="fixture",
    )
    assert found
    meaning = found[0].depth_to_top_meaning
    assert "crosses the threshold" in meaning and "0 m" in meaning and "not that rock" in meaning
    assert (
        tg.SectionTarget(
            target_id="L1-IP01", source="s", line_id="L1", quantity="q", unit="u"
        ).depth_to_top_meaning
        == meaning
    )


@pytest.mark.parametrize(
    ("agreeing", "line_y", "relation"),
    [
        ({"T1"}, 5_000_100.0, "on_line"),
        (set(), 5_000_140.0, "beside_line"),
        (set(), 5_000_600.0, "between_lines"),
    ],
)
def test_an_ip3d_body_says_whether_it_rests_on_a_measured_line(agreeing, line_y, relation):
    lines = {"T1": LineString([(600_000.0, line_y), (600_300.0, line_y)])}
    found, distance, note = tg.ip_line_relation(
        (600_100.0, 5_000_100.0), agreeing_lines=agreeing, lines=lines, reach_m=75.0
    )
    assert found == relation
    assert distance == pytest.approx(abs(line_y - 5_000_100.0))
    assert "T1" in note
    if relation == "between_lines":
        assert "regularisation" in note


def _volume_scope(scope, name: str, quantity: str, metadata: dict, *, hot_value: float):
    import pyvista as pv

    scope.mkdir(parents=True)
    grid = pv.ImageData(
        dimensions=(9, 9, 5), spacing=(25.0, 25.0, 25.0), origin=(600_000.0, 5_000_000.0, 600.0)
    )
    centres = np.asarray(grid.cell_centers().points, dtype=float)
    i, j, k = (np.floor((centres[:, a] - grid.origin[a]) / 25.0).astype(int) for a in range(3))
    hot = (i >= 2) & (i < 6) & (j >= 2) & (j < 6) & (k >= 1) & (k < 3)
    values = hot_value / 10.0 + 1e-4 * np.arange(len(centres))
    values[hot] = hot_value + 1e-4 * np.arange(int(hot.sum()))
    grid.cell_data[quantity] = values
    grid.cell_data["depth_below_surface_m"] = 700.0 - centres[:, 2]
    grid.cell_data["sensitivity"] = np.ones(len(centres))
    grid.cell_data["doi_index"] = np.full(len(centres), 0.1)
    grid.cell_data["in_core"] = np.ones(len(centres))
    grid.cast_to_unstructured_grid().save(str(scope / f"{scope.name}_{name}_v01.vtu"))
    (scope / f"{scope.name}_Inversion_Metadata_v01.json").write_text(
        json.dumps(metadata), encoding="utf-8"
    )


def _stations(line_id: str, northing: float) -> dict:
    return {
        "line_id": line_id,
        "electrode_spacing_m": 25.0,
        "stations": [
            {"station_m": float(s), "easting": 600_000.0 + s, "northing": northing}
            for s in range(0, 301, 25)
        ],
    }


@pytest.mark.parametrize(
    ("northing", "relation"), [(5_000_100.0, "beside_line"), (5_000_700.0, "between_lines")]
)
def test_target_table_qualifies_scalar_and_joint_ip_bodies(tmp_path, project, northing, relation):
    from pypdf import PdfReader

    from mining_pipeline.core.interpretation import target_table
    from mining_pipeline.engine.publication.deliverables import export_run
    from mining_pipeline.pipeline import run_pipeline

    root = tmp_path / "campaign"
    _volume_scope(
        root / "inversion" / "block_B01",
        "Scalar_Susceptibility_Model",
        "susceptibility_si",
        {
            "mesh": {"depth_core_m": 250.0},
            "depth_of_investigation": {"status": "ESTIMATED", "threshold": 0.2},
            "model_quality": {"scalar": {"status": "FIT_TARGET_REACHED"}},
            "scalar_assumption": "induced magnetization parallel to IGRF-14",
        },
        hot_value=0.05,
    )
    pair = {"usable": True, "method": "reference pair"}
    _volume_scope(
        root / "inversion" / "IP_3D",
        "Chargeability_Model",
        "chargeability_mv_v",
        {
            "dc": {"status": "FIT_TARGET_REACHED", "normalised_rms": 1.0},
            "ip": {"status": "FIT_TARGET_REACHED", "normalised_rms": 1.0},
            "settings": {"doi": True},
            "depth_of_investigation": {"dc": pair, "ip": pair, "threshold": 0.4},
            "depth_core_m": 300.0,
            "electrode_spacing_m": 25.0,
            "lines": [_stations("T1", northing)],
            "chargeable_threshold_mv_v": 5.0,
        },
        hot_value=10.0,
    )
    result = target_table.write_target_table(
        root, tmp_path / "derived", data_prefix="Test", epsg=EPSG
    )
    document = json.loads(result.document.read_text(encoding="utf-8"))
    bodies = {row["target_id"]: row for row in document["bodies"]}
    scalar = [row for key, row in bodies.items() if "-SCALAR-" in key]
    joint = [row for key, row in bodies.items() if key.startswith("IP3D-")]
    assert scalar and joint
    for row in scalar:
        text = " ".join(row["qualification"])
        assert "induced magnetization parallel to IGRF-14" in text
        assert "trust the MVI body" in text
        assert row["ip_line_relation"] == ""
    for row in joint:
        assert row["ip_line_relation"] == relation
        assert row["ip_line_distance_m"] == pytest.approx(abs(northing - 5_000_100.0), abs=13.0)
        assert "T1" in row["ip_line_relation_note"]
        if relation == "between_lines":
            assert any("regularisation" in item for item in row["qualification"])
    assert "between_lines" in document["ip_3d_note"]
    table = pd.read_csv(result.output_dir / "Test_Target_Geometry_3D_Bodies.csv")
    scalar_rows = table[table.target_id.str.contains("-SCALAR-")]
    assert all("trust the MVI body" in json.loads(text)[0] for text in scalar_rows.qualification)
    assert set(table.loc[table.target_id.str.startswith("IP3D-"), "ip_line_relation"]) == {relation}

    config, register, _work = project
    config = config.model_copy(update={"crs": config.crs.model_copy(update={"target_epsg": EPSG})})
    spec = tmp_path / "interpretation.json"
    spec.write_text(json.dumps({"inputs": {"campaign": str(root)}}), encoding="utf8")
    run = run_pipeline(
        config,
        register,
        workflow="interpretation.target-table",
        spec=spec,
        run_id="ip3d-qualifications",
        dry_run=False,
    )
    assert not run.error, run.error
    destination = export_run(config, run.run_id, tmp_path / "delivery")
    text = " ".join(
        " ".join(
            page.extract_text() for page in PdfReader(destination / "report.pdf").pages
        ).split()
    )
    for row in joint:
        assert row["target_id"] in text
    assert f"IP line relation {relation}" in text
    if relation == "between_lines":
        assert "Between IP lines the joint inversion is regularisation" in text
    else:
        assert "Between IP lines the joint inversion is regularisation" not in text
