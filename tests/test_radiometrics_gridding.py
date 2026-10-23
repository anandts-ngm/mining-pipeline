"""Gamma-ray grids: kriging per block, blanking, carried uncertainties, validation and writing."""

import json

import numpy as np
import pytest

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


def _levelled(levels, *, seed):
    records = synthetic_survey(levels, seed=seed)
    lines, line_id = survey_lines_of(records, SETTINGS, 32646)
    records["line_id"] = line_id
    table = levelling.crossover_values(records, lines, SETTINGS)
    report = levelling.level(table, lines, SETTINGS)
    return levelling.apply(records, report, lines), lines, report, table


def _field(x, y, quantity):
    value = SURVEY_VALUES[gridding.GRIDDED[quantity][0].removesuffix("_levelled")]
    return value * (1 + 0.1 * np.sin(x / 150.0) * np.cos(y / 170.0))


def test_a_noise_free_field_is_recovered_inside_the_blanked_reach():
    records, lines, _report, _table = _levelled({}, seed=None)

    grids = gridding.grid(records, lines, None, SETTINGS)

    x, y = grids.frame.centres()
    estimate = grids.layers["k_pct"]["estimate"]
    covered = np.isfinite(estimate)
    assert covered.sum() > 500
    error = estimate[covered] / _field(x[covered], y[covered], "k_pct") - 1
    assert np.sqrt(np.mean(error**2)) < 0.01
    # Cells beyond every line's blanking distance stay empty.
    reach = grids.coverage.union_all()
    import shapely

    assert not np.isfinite(estimate[~shapely.contains_xy(reach, x, y)]).any()
    # Uncertainties are positive where there is an estimate, and K was not levelled here, so
    # it carries no level error.
    assert (grids.layers["k_pct"]["kriging_sigma"][covered] > 0).all()
    assert (grids.layers["k_pct"]["counting_sigma"][covered] > 0).all()
    assert (grids.layers["k_pct"]["level_sigma"][covered] == 0).all()
    both = set(grids.layers["k_pct"]["block"][covered])
    assert len(both) == 2


def test_levelled_quantities_carry_their_shared_flight_error_and_are_validated():
    rng = np.random.default_rng(5)
    flights = [f"P{index:02d}" for index in range(10)] + [f"T{index:02d}" for index in range(3)]
    truth = dict(zip(flights, rng.normal(0.0, 0.06, len(flights)), strict=True))
    records, lines, report, _table = _levelled(truth, seed=1)
    assert report["quantities"]["k"]["applied"]

    grids = gridding.grid(
        records, lines, None, SETTINGS.model_copy(update={"grid_validation": True})
    )

    level = grids.layers["k_pct"]["level_sigma"]
    covered = np.isfinite(grids.layers["k_pct"]["estimate"])
    assert (level[covered] > 0).all()
    assert (grids.layers["eu_ppm"]["level_sigma"][covered] == 0).all()
    block = next(record for record in grids.blocks.values() if record.get("gridded"))
    validation = block["quantities"]["k_pct"]["validation"]
    assert validation["method"] == "leave one line out"
    assert 0.5 < validation["rms_standardised_error"] < 2.0
    model = block["quantities"]["k_pct"]["model"]
    # The counting variance is taken out of the fitted nugget.
    assert model["nugget"] == pytest.approx(
        max(model["nugget_fitted"] - model["mean_counting_variance"], 0.0)
    )


def test_a_block_with_too_few_lines_is_reported_not_gridded():
    records = synthetic_survey({}, seed=None)
    lone = survey_flight("L00", [(5000.0, 0.0, 5000.0, 600.0)], start_ms=1_800_000_000_000.0)
    import pandas as pd

    records = pd.concat([records, lone], ignore_index=True)
    lines, line_id = survey_lines_of(records, SETTINGS, 32646)
    records["line_id"] = line_id
    table = levelling.crossover_values(records, lines, SETTINGS)
    report = levelling.level(table, lines, SETTINGS)
    levelled = levelling.apply(records, report, lines)

    grids = gridding.grid(levelled, lines, None, SETTINGS)

    lone_block = lines.loc[lines.recording == "L00", "block_id"].item()
    assert grids.blocks[lone_block] == {
        "gridded": False,
        "reason": "1 production lines, fewer than 3",
    }


def test_grids_are_written_as_tagged_cloud_optimised_geotiffs(tmp_path):
    import rasterio

    records, lines, _report, table = _levelled({}, seed=None)
    grids = gridding.grid(records, lines, None, SETTINGS)
    write_lines(tmp_path, "T", lines, table, 32646)

    written = write_grids(tmp_path, "T", grids, 32646, {"k_pct": {"unit": "%"}})

    assert len(written) == len(gridding.GRIDDED) * (len(gridding.LAYERS) + 1)
    with rasterio.open(tmp_path / "T_Phase11_Radiometric_k_pct_v01.tif") as dataset:
        values = dataset.read(1, masked=True)
        assert dataset.res == (20.0, 20.0) and dataset.crs.to_epsg() == 32646
        assert dataset.tags()["unit"] == "%" and dataset.tags()["layer"] == "estimate"
        assert np.ma.allclose(
            values, np.ma.masked_invalid(grids.layers["k_pct"]["estimate"]), atol=1e-5
        )
    with rasterio.open(tmp_path / "T_Phase11_Radiometric_k_pct_block_v01.tif") as dataset:
        codes = json.loads(dataset.tags()["block_codes"])
        assert set(codes) == set(grids.coverage.block_id)
    import pyogrio

    assert (
        "radiometric_coverage"
        in pyogrio.list_layers(tmp_path / "T_Phase11_Radiometric_Lines.gpkg")[:, 0]
    )
