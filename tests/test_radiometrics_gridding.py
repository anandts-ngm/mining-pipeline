"""Gamma-ray grids: kriging per block, blanking, carried uncertainties, validation and writing."""

import json

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import shapely
from shapely.geometry import LineString, box

from mining_pipeline.core import geostatistics
from mining_pipeline.core.radiometrics import gridding, levelling
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
from mining_pipeline.core.radiometrics.lines import survey_lines_of
from mining_pipeline.products.radiometrics import write_grids, write_lines
from tests.helpers.radiometrics import SURVEY_VALUES, survey_flight, synthetic_survey

SETTINGS = RadiometricSettings(
    variogram_max_distance_m=400.0,
    variogram_max_records=1500,
    bootstrap_samples=20,
    grid_validation=False,
)


def _levelled(levels, *, seed, records=None):
    records = synthetic_survey(levels, seed=seed) if records is None else records
    lines, line_id = survey_lines_of(records, SETTINGS, 32646)
    records["line_id"] = line_id
    table = levelling.crossover_values(records, lines, SETTINGS)
    report = levelling.level(table, lines, SETTINGS)
    return levelling.apply(records, report, lines), lines, report, table


def _field(x, y, quantity):
    value = SURVEY_VALUES[gridding.GRIDDED[quantity][0].removesuffix("_levelled")]
    return value * (1 + 0.1 * np.sin(x / 150.0) * np.cos(y / 170.0))


def _truth():
    rng = np.random.default_rng(5)
    flights = [f"P{index:02d}" for index in range(10)] + [f"T{index:02d}" for index in range(3)]
    return dict(zip(flights, rng.normal(0.0, 0.06, len(flights)), strict=True))


def test_a_noise_free_field_is_recovered_inside_the_blanked_reach():
    # Noise-free values state a negligible counting sigma: the nugget is held at or above the
    # stated counting variance, so stating noise the values lack would smooth the field.
    records = synthetic_survey({}, seed=None)
    for column in ("k_pct", "eu_ppm", "eth_ppm", "tc_cps_at_reference"):
        records[f"{column}_sigma_counting"] *= 1e-3
    records, lines, report, _table = _levelled({}, seed=None, records=records)

    grids = gridding.grid(records, lines, None, SETTINGS, report)

    x, y = grids.frame.centres()
    estimate = grids.layers["k_pct"]["estimate"]
    covered = np.isfinite(estimate)
    assert covered.sum() > 500
    error = estimate[covered] / _field(x[covered], y[covered], "k_pct") - 1
    assert np.sqrt(np.mean(error**2)) < 0.01
    # Cells beyond every line's blanking distance stay empty.
    reach = grids.coverage.union_all()
    assert not np.isfinite(estimate[~shapely.contains_xy(reach, x, y)]).any()
    layers = grids.layers["k_pct"]
    assert (layers["kriging_sigma"][covered] > 0).all()
    # The random counting error is inside the kriging sigma; the total adds the others.
    assert (layers["counting_sigma"][covered] <= layers["kriging_sigma"][covered] + 1e-12).all()
    assert layers["total_sigma"][covered] == pytest.approx(
        np.sqrt(
            layers["kriging_sigma"][covered] ** 2
            + layers["level_sigma"][covered] ** 2
            + layers["floor_sigma"][covered] ** 2
        )
    )
    assert set(grids.owner[covered]) == {"RAD-B01", "RAD-B02"}


def test_a_shared_counting_floor_is_carried_whole_not_averaged_down():
    records = synthetic_survey({}, seed=None)
    records["k_pct_sigma_counting_floor"] = 0.05
    records, lines, report, _table = _levelled({}, seed=None, records=records)

    grids = gridding.grid(records, lines, None, SETTINGS, report)

    floor = grids.layers["k_pct"]["floor_sigma"]
    covered = np.isfinite(floor)
    # Ordinary kriging weights sum to one, so an error every record shares passes whole.
    assert floor[covered] == pytest.approx(np.full(covered.sum(), 0.05))
    assert (grids.layers["eth_ppm"]["floor_sigma"][covered] == 0).all()


def test_level_errors_follow_the_offset_covariance_and_omega_where_unlevelled():
    part = pd.DataFrame(
        {
            "recording": ["A", "A", "B", "C", "C"],
            "k_pct_levelled": [1.0, 2.0, 1.5, 1.2, 1.1],
            "level_status_k": ["levelled", "levelled", "levelled", "untied", "rejected"],
        }
    )
    entry = {
        "scale": "log",
        "applied": True,
        "omega": 0.03,
        "offset_covariance": {"flights": ["A", "B"], "matrix": [[4e-4, 3e-4], [3e-4, 5e-4]]},
    }

    coefficient, groups, covariance, _basis = gridding.level_errors(
        part, "k_pct", "k_pct_levelled", entry
    )

    assert list(coefficient) == [1.0, 2.0, 1.5, 1.2, 1.1]
    assert list(groups) == ["A", "A", "B", "C|as flown", "C|as flown"]
    # The flights levelled together keep their correlated errors; a level kept as flown has the
    # spread of flight levels and no correlation.
    assert covariance.loc["A", "B"] == pytest.approx(3e-4)
    assert covariance.loc["C|as flown", "C|as flown"] == pytest.approx(0.03**2)
    assert covariance.loc["A", "C|as flown"] == 0.0
    unlevelled = {"scale": "additive", "applied": False, "omega_interval_95": [0.0, 0.09]}
    eu = part.assign(eu_ppm_levelled=3.0, level_status_eu="not levelled")
    coefficient, groups, covariance, basis = gridding.level_errors(
        eu, "eu_ppm", "eu_ppm_levelled", unlevelled
    )
    # A quantity that is not levelled carries the upper end of omega's interval, never zero.
    assert (coefficient == 1.0).all() and set(groups) == {"A|as flown", "B|as flown", "C|as flown"}
    assert np.diag(covariance.to_numpy()) == pytest.approx(np.full(3, 0.09**2))
    assert basis.startswith("not levelled")
    unknown = {"scale": "log", "applied": False, "omega_interval_95": None}
    assert gridding.level_errors(part, "k_pct", "k_pct_levelled", unknown).startswith(
        "flight levels not identifiable"
    )


def test_levelled_quantities_carry_level_errors_and_are_validated():
    records, lines, report, _table = _levelled(_truth(), seed=1)
    assert report["quantities"]["k"]["applied"]

    grids = gridding.grid(
        records, lines, None, SETTINGS.model_copy(update={"grid_validation": True}), report
    )

    covered = np.isfinite(grids.layers["k_pct"]["estimate"])
    assert (grids.layers["k_pct"]["level_sigma"][covered] > 0).all()
    # eU is never levelled, so its level sigma is the spread of flight levels it may carry.
    assert (grids.layers["eu_ppm"]["level_sigma"][covered] > 0).all()
    block = next(record for record in grids.blocks.values() if record.get("gridded"))
    k = block["quantities"]["k_pct"]
    assert k["validation"]["method"] == "leave one line out"
    assert 0.5 < k["validation"]["rms_standardised_error"] < 2.0
    assert k["level_sigma_basis"].startswith("offset covariance")
    # The fitted nugget never falls below the random counting variance it holds.
    assert k["model"]["nugget_fitted"] >= k["model"]["mean_random_counting_variance"] * (1 - 1e-9)


def test_a_nugget_holding_only_counting_noise_leaves_none_for_the_signal():
    rng = np.random.default_rng(2)
    xy = rng.uniform(0, 2000, (1500, 2))
    signal = np.sin(xy[:, 0] / 300.0) + np.cos(xy[:, 1] / 350.0)
    noise = 0.2
    values = 10 + signal + rng.normal(0.0, noise, len(xy))

    model, fitted = gridding.fit_model(
        xy, values, np.full(len(xy), noise**2), SETTINGS, np.random.default_rng(0)
    )

    assert fitted["mean_random_counting_variance"] == pytest.approx(noise**2)
    assert model.nugget < 0.25 * noise**2
    assert model.sill > 0.5


def test_where_block_reaches_overlap_each_cell_takes_the_block_with_the_nearest_line():
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["A", "B"]},
        geometry=[LineString([(0, 0), (0, 400)]), LineString([(100, 0), (100, 400)])],
    )
    reach = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["A", "B"]}, geometry=[box(-70, -70, 70, 470), box(30, -70, 170, 470)]
    )
    x, y = np.meshgrid(np.arange(-60.0, 170.0, 20.0), np.arange(10.0, 400.0, 40.0))

    owner = gridding.cell_owners(reach, lines, x, y)

    # In the overlap (30-70 m east) a cell goes to the block whose line is nearer.
    expected = np.where(np.abs(x) <= np.abs(x - 100), "A", "B")
    assert (owner == expected).all()


def test_the_licence_clips_the_reach_and_a_block_outside_it_is_reported():
    records, lines, report, _table = _levelled({}, seed=None)
    west_half = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(-100, -200, 300, 800)], crs="EPSG:32646"
    )

    clipped = gridding.grid(records, lines, west_half, SETTINGS, report)

    x, _y = clipped.frame.centres()
    covered = np.isfinite(clipped.layers["k_pct"]["estimate"])
    assert covered.any() and (x[covered] <= 300).all()
    far = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(10000, 10000, 10100, 10100)], crs="EPSG:32646"
    )
    outside = gridding.grid(records, lines, far, SETTINGS, report)
    assert all(
        record == {"gridded": False, "reason": "no cell inside the licence"}
        for record in outside.blocks.values()
        if record.get("reason") != "1 production lines, fewer than 3"
    )


def test_a_block_with_too_many_records_is_refused_with_the_memory_it_would_need():
    records, lines, report, _table = _levelled({}, seed=None)

    with pytest.raises(ValueError, match="grid_max_block_records .* GiB"):
        gridding.grid(
            records,
            lines,
            None,
            SETTINGS.model_copy(update={"grid_max_block_records": 100}),
            report,
        )


def test_a_block_with_too_few_lines_is_reported_not_gridded():
    lone = survey_flight("L00", [(5000.0, 0.0, 5000.0, 600.0)], start_ms=1_800_000_000_000.0)
    records, lines, report, _table = _levelled(
        {}, seed=None, records=pd.concat([synthetic_survey({}, seed=None), lone], ignore_index=True)
    )

    grids = gridding.grid(records, lines, None, SETTINGS, report)

    lone_block = lines.loc[lines.recording == "L00", "block_id"].item()
    assert grids.blocks[lone_block] == {
        "gridded": False,
        "reason": "1 production lines, fewer than 3",
    }


def test_grids_are_written_as_tagged_cloud_optimised_geotiffs(tmp_path):
    import pyogrio
    import rasterio

    records, lines, report, table = _levelled({}, seed=None)
    grids = gridding.grid(records, lines, None, SETTINGS, report)
    write_lines(tmp_path, "T", lines, table, 32646)

    written = write_grids(tmp_path, "T", grids, 32646, {"k_pct": {"unit": "%"}})

    assert len(written) == len(gridding.GRIDDED) * len(gridding.LAYERS) + 1
    with rasterio.open(tmp_path / "T_Phase11_Radiometric_k_pct_v01.tif") as dataset:
        values = dataset.read(1, masked=True)
        assert dataset.transform == grids.frame.transform()
        assert (dataset.transform.c, dataset.transform.f) == (grids.frame.west, grids.frame.north)
        assert dataset.crs.to_epsg() == 32646
        assert dataset.tags()["unit"] == "%" and dataset.tags()["layer"] == "estimate"
        assert np.ma.allclose(
            values, np.ma.masked_invalid(grids.layers["k_pct"]["estimate"]), atol=1e-5
        )
    with rasterio.open(tmp_path / "T_Phase11_Radiometric_block_v01.tif") as dataset:
        codes = json.loads(dataset.tags()["block_codes"])
        assert set(codes) == set(grids.coverage.block_id)
        # Overviews take the nearest code, so every overview value is a block's code.
        overview = dataset.read(1, out_shape=(dataset.height // 4, dataset.width // 4), masked=True)
        assert set(np.unique(overview.compressed())) <= set(codes.values())
    assert (
        "radiometric_coverage"
        in pyogrio.list_layers(tmp_path / "T_Phase11_Radiometric_Lines.gpkg")[:, 0]
    )


def test_kriging_of_a_block_matches_the_shared_kriging_directly():
    records, lines, report, _table = _levelled(_truth(), seed=1)
    grids = gridding.grid(records, lines, None, SETTINGS, report)
    block = "RAD-B01"
    model_record = grids.blocks[block]["quantities"]["k_pct"]["model"]
    model = geostatistics.CovarianceModel(
        "spherical", model_record["sill"], model_record["range_m"], model_record["nugget"]
    )
    on_block = records.line_id.map(dict(zip(lines.line_id, lines.block_id, strict=True))).eq(block)
    part = records[on_block & records.accepted]
    x, y = grids.frame.centres()
    cells = grids.owner == block
    direct = geostatistics.krige(
        part[["x", "y"]].to_numpy(),
        part.k_pct_levelled.to_numpy(),
        np.column_stack((x[cells], y[cells])),
        model,
        error_variance=part.k_pct_levelled_sigma_counting.to_numpy() ** 2,
    )
    assert grids.layers["k_pct"]["estimate"][cells] == pytest.approx(direct.estimate)
