"""Scientific metadata and decision-support handoffs across magnetic products."""

from __future__ import annotations

import json
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point

from mining_pipeline.core.body_model_support import body_model_support
from mining_pipeline.core.interpretation import magnetic_followup as followup
from mining_pipeline.core.magnetics.contracts import (
    CampaignInputs,
    CampaignSettings,
    MagneticCampaignError,
)
from mining_pipeline.core.magnetics.corrections import parse_base_files
from mining_pipeline.core.magnetics.normalization import normalize_campaign
from mining_pipeline.products.magnetics import write_ground_rasters


def _raw():
    return pd.DataFrame(
        {
            "Counter": [1, 2],
            "Date": ["2025/11/02"] * 2,
            "Time": ["04:00:00", "04:00:01"],
            "Latitude": [49.2] * 2,
            "Longitude": [113.5] * 2,
            "Mag": [58000.0, 58001.0],
            "MagValid": [1] * 2,
            "Altitude": [1500.0] * 2,
            "LocationSource": ["G"] * 2,
        }
    )


@pytest.mark.parametrize("within_source", [False, True])
@pytest.mark.parametrize(
    "column,values", [("uncertainty_nt", (1.0, 50.0)), ("HeightOverEllipsoid", (-20.0, -100.0))]
)
def test_same_reading_scientific_metadata_conflict_is_explicit(
    tmp_path, within_source, column, values
):
    one, two = (_raw().assign(**{column: value}) for value in values)
    first, second = tmp_path / "a.csv", tmp_path / "b.csv"
    if within_source:
        pd.concat([one, two], ignore_index=True).to_csv(first, index=False)
        paths = (first,)
    else:
        one.to_csv(first, index=False)
        two.to_csv(second, index=False)
        paths = (first, second)
    with pytest.raises(MagneticCampaignError, match="metadata conflict"):
        normalize_campaign(CampaignInputs(tmp_path, paths), ())


@pytest.mark.parametrize("rich_first", [False, True])
@pytest.mark.parametrize("within_source", [False, True])
def test_duplicate_enrichment_retains_one_reading_with_both_metadata_fields(
    tmp_path, rich_first, within_source
):
    first, second = tmp_path / "a.csv", tmp_path / "b.csv"
    plain, rich = _raw(), _raw().assign(uncertainty_nt=17.0, HeightOverEllipsoid=-21.0)
    one, two = (rich, plain) if rich_first else (plain, rich)
    if within_source:
        pd.concat([one, two], ignore_index=True).to_csv(first, index=False)
        paths = (first,)
    else:
        one.to_csv(first, index=False)
        two.to_csv(second, index=False)
        paths = (first, second)
    campaign = normalize_campaign(CampaignInputs(tmp_path, paths), ())
    retained = pd.concat([source.observations for source in campaign.sources])
    assert len(retained) == 2
    assert retained.measurement_uncertainty_nt.eq(17.0).all()
    assert retained.geoid_separation_m.eq(-21.0).all()
    if not rich_first:
        assert campaign.records[0]["metadata_enrichments"]


def test_repeated_exports_keep_original_duplicate_accounting_and_enrichment(tmp_path):
    native, exported = tmp_path / "native.csv", tmp_path / "export.csv"
    raw = _raw()
    rich = raw.assign(uncertainty_nt=17.0, HeightOverEllipsoid=-21.0)
    added = rich.iloc[[1]].assign(Counter=3, Time="04:00:02", Mag=58002.0)
    raw.to_csv(native, index=False)
    pd.concat([rich, rich.iloc[[0]], added, added], ignore_index=True).to_csv(exported, index=False)
    campaign = normalize_campaign(CampaignInputs(tmp_path, (native, exported)), ())
    record = campaign.records[1]
    assert record["rows"] == 5
    assert record["native_duplicates"] == 3
    assert record["point_duplicates"] == 1
    assert record["new_rows"] == 1
    assert sum(record[key] for key in ("native_duplicates", "point_duplicates", "new_rows")) == 5
    assert campaign.sources[0].observations.measurement_uncertainty_nt.eq(17.0).all()
    assert campaign.sources[0].observations.geoid_separation_m.eq(-21.0).all()
    assert campaign.records[0]["metadata_enrichments"]


@pytest.mark.parametrize("content", ["", 'timestamp_utc,mag_nt\n"unclosed,59000\n'])
def test_malformed_base_format_keeps_valid_sources_and_reports_rejection(tmp_path, content):
    good, bad = tmp_path / "valid_base.csv", tmp_path / "bad_base.csv"
    pd.DataFrame(
        {
            "timestamp_utc": [
                "2026-09-01T00:00:00Z",
                "2026-09-01T00:00:01Z",
                "2026-09-01T00:00:02Z",
            ],
            "mag_nt": [59000.0, 59001.0, 59002.0],
        }
    ).to_csv(good, index=False)
    bad.write_text(content, encoding="utf8")
    result = parse_base_files((bad, good))
    assert result.mag_nt.tolist() == [59000.0, 59001.0, 59002.0]
    assert result.attrs["base_rejected_sources"][0]["reason"]
    with pytest.raises(MagneticCampaignError, match="no base magnetometer file could be read"):
        parse_base_files((bad,))


def test_base_permission_failure_is_not_treated_as_a_format_gap(tmp_path, monkeypatch):
    source = tmp_path / "base.csv"
    source.write_text("timestamp_utc,mag_nt\n2026-09-01T00:00:00Z,59000\n", encoding="utf8")

    def denied(*_args, **_kwargs):
        raise PermissionError("source read denied")

    monkeypatch.setattr(pd, "read_csv", denied)
    with pytest.raises(PermissionError, match="source read denied"):
        parse_base_files((source,))


@pytest.mark.parametrize(
    "stage,coverage", [("QA_VALID", 0.0), ("QA_VALID", 0.5), ("BASE_CORRECTED", 1.0)]
)
def test_ground_cog_correction_history_matches_derived_result(tmp_path, stage, coverage):
    ground = SimpleNamespace(
        grids={"residual_tmi": np.arange(16.0).reshape(4, 4)},
        transform=from_origin(500000, 5400000, 10, 10),
        metrics={
            "stage": stage,
            "base_coverage_fraction": coverage,
            "grid_prediction_height_m": 1200.0,
        },
    )
    outputs = write_ground_rasters(
        tmp_path, "TEST", 32649, ground, CampaignSettings(target_epsg=32649)
    )
    with rasterio.open(outputs[0]) as raster:
        assert raster.crs.to_epsg() == 32649
        assert raster.tags()["processing_stage"] == stage
        assert float(raster.tags()["base_coverage_fraction"]) == coverage


def _body_package(tmp_path, status=None, quantity="susceptibility"):
    scope = tmp_path / "inversion" / "block_B01"
    scope.mkdir(parents=True)
    if status is not None:
        metadata = {
            "scope": "block_B01",
            "base_cell_m": 25.0,
            "model_quality": {"scalar": {"status": status}, "mvi": {"status": status}},
            "depth_of_investigation": {"status": "ESTIMATED"},
        }
        (scope / "block_B01_Inversion_Metadata_v01.json").write_text(
            json.dumps(metadata), encoding="utf8"
        )
    row = {
        "body": "test_core",
        "part": 1,
        "quantity": quantity,
        "percentile": 97.0,
        "face_count": 500,
        "scope": "block_B01",
        "depth_to_top_m": 60.0,
        "strike_length_m": 400.0,
        "across_strike_width_m": 100.0,
        "vertical_extent_m": 200.0,
        "top_easting_m": 1000.0,
        "top_northing_m": 1000.0,
        "centroid_easting_m": 1000.0,
        "centroid_northing_m": 1000.0,
        "centroid_elevation_m": 1550.0,
        "ground_elevation_m": 1700.0,
        "strike_azimuth_deg": 0.0,
    }
    package = scope / "block_B01_Inversion_Bodies_v01.gpkg"
    gpd.GeoDataFrame([{**row, "geometry": Point(1000, 1000)}], crs=32649).to_file(  # ty: ignore[no-matching-overload]
        package, layer="inversion_body_parts"
    )
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {
                "body": "test_core",
                "ply": "absent.ply",
                "doi_constrained_fraction": 1.0,
                "geometry": Point(1000, 1000),
            }
        ],
        crs=32649,
    ).to_file(package, layer="inversion_bodies")


@pytest.mark.parametrize(
    "status", [None, "ITERATION_LIMIT", "MISFIT_ABOVE_TARGET", "FIT_TARGET_REACHED"]
)
@pytest.mark.parametrize("quantity", ["susceptibility", "mvi_amplitude"])
def test_legacy_body_metadata_controls_planning_and_preserves_diagnostics(
    tmp_path, status, quantity
):
    _body_package(tmp_path, status, quantity)
    parts = followup.load_parts(tmp_path)
    assert len(parts) == 1
    expected = "eligible" if status == "FIT_TARGET_REACHED" else "diagnostic_only"
    assert parts.iloc[0].decision_use == expected
    assert parts.iloc[0].fit_status
    collars, notes = followup.propose_collars(parts, None, crs=32649)
    assert len(collars) == int(expected == "eligible")
    if expected == "diagnostic_only":
        assert any("diagnostic" in note for note in notes)
    else:
        assert collars.iloc[0].drill_readiness == "HOLD"
    halo = parts.assign(percentile=90.0, depth_to_top_m=5.0)
    picks = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"rank": [1], "anomaly_id": ["P1"]}, geometry=[Point(1000, 1000)], crs=32649
    )
    trenches, _ = followup.propose_trenches(picks, halo, None)
    assert bool(len(trenches)) == (expected == "eligible")


@pytest.mark.parametrize("cap", [0, 1, 3, 39])
def test_api_observation_cap_matches_scientifically_supported_minimum(cap):
    with pytest.raises(MagneticCampaignError, match="at least 40"):
        CampaignSettings(target_epsg=32649, max_inversion_observations=cap)


@pytest.mark.parametrize("cap", [float("nan"), float("inf"), 40.5, 40.0, "40"])
def test_api_observation_budget_requires_a_finite_integer(cap):
    with pytest.raises(MagneticCampaignError, match="integer"):
        CampaignSettings(target_epsg=32649, max_inversion_observations=cap)


@pytest.mark.parametrize("cap", [40, np.int64(40)])
def test_python_and_numpy_integer_observation_budgets_are_supported(cap):
    settings = CampaignSettings(target_epsg=32649, max_inversion_observations=cap)
    assert settings.max_inversion_observations == 40


def test_planning_rejects_a_bare_eligible_flag_without_model_qualification(tmp_path):
    _body_package(tmp_path, "FIT_TARGET_REACHED")
    parts = followup.load_parts(tmp_path).drop(columns=["fit_status", "doi_state"])
    collars, notes = followup.propose_collars(parts, None, crs=32649)
    assert collars.empty
    assert any("unrecorded" in note.lower() for note in notes)


def test_sensitivity_budget_spills_busy_ram_without_changing_precision(monkeypatch):
    from mining_pipeline.core import resource_budget
    from mining_pipeline.core.magnetics.solvers import sensitivity_storage

    monkeypatch.setattr(resource_budget, "total_memory_bytes", lambda: 16 * 2**30)
    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 1 * 2**30)
    busy = sensitivity_storage(10_000, 100_000)
    monkeypatch.setattr(resource_budget, "available_memory_bytes", lambda: 12 * 2**30)
    free = sensitivity_storage(10_000, 100_000)
    assert busy["sensitivity_storage"] == "disk"
    assert free["sensitivity_storage"] == "ram"
    assert busy["sensitivity_dtype"] == free["sensitivity_dtype"] == "float32"
    assert busy["available_physical_memory_gib"] == 1.0
    assert free["available_physical_memory_gib"] == 12.0
    assert busy["sensitivity_kernel_exceeds_available_memory"]
    assert not free["sensitivity_kernel_exceeds_available_memory"]
    assert "excludes" in busy["sensitivity_memory_estimate_scope"]


def test_body_exports_preserve_separate_scalar_and_vector_qualification(tmp_path):
    from mining_pipeline.core.magnetics import bodies

    axis = np.arange(-90.0, 100.0, 20.0)
    xx, yy, zz = np.meshgrid(axis, axis, axis - 150.0)
    centres = np.column_stack((xx.ravel(), yy.ravel(), zz.ravel()))
    amplitude = np.exp(-np.sum((centres - [0.0, 0.0, -150.0]) ** 2, axis=1) / 5000.0) * 0.05
    metadata = {
        "model_quality": {
            "scalar": {"status": "ITERATION_LIMIT"},
            "mvi": {"status": "FIT_TARGET_REACHED"},
        },
        "depth_of_investigation": {"status": "ESTIMATED"},
    }
    quantities = {"susceptibility": amplitude, "mvi_amplitude": amplitude}
    bodies.write_scope_bodies(
        centres=centres,
        widths=np.full_like(centres, 20.0),
        quantities=quantities,
        output_dir=tmp_path,
        scope="S",
        cell=20.0,
        epsg=32649,
        terrain_of=lambda x, y: np.zeros(len(x)),
        model_support={quantity: body_model_support(metadata, quantity) for quantity in quantities},
    )
    for layer in ("inversion_bodies", "inversion_body_parts"):
        frame = gpd.read_file(tmp_path / "S_Inversion_Bodies_v01.gpkg", layer=layer)
        assert set(frame.loc[frame.quantity.eq("susceptibility"), "decision_use"]) == {
            "diagnostic_only"
        }
        assert set(frame.loc[frame.quantity.eq("mvi_amplitude"), "decision_use"]) == {"eligible"}
        assert frame.decision_basis.notna().all()
    manifest = json.loads((tmp_path / "S_Inversion_Bodies_v01.json").read_text(encoding="utf8"))
    assert manifest["model_support"]["susceptibility"]["decision_use"] == "diagnostic_only"
    assert manifest["model_support"]["mvi_amplitude"]["doi_state"] == "not_estimated"
