"""Gamma-ray map sheets and the uncertainty a sheet says to judge an anomaly by."""

import numpy as np
import pytest
from PIL import Image

from mining_pipeline.core.radiometrics import gridding, levelling
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
from mining_pipeline.core.radiometrics.lines import survey_lines_of
from mining_pipeline.products import radiometric_sheets
from tests.helpers.radiometrics import synthetic_survey

SETTINGS = RadiometricSettings(
    variogram_max_distance_m=400.0,
    variogram_max_records=1500,
    bootstrap_samples=20,
    grid_validation=True,
)
LEVELS = {"P00": 0.05, "P03": -0.04, "P06": 0.03}


@pytest.fixture(scope="module")
def gridded():
    records = synthetic_survey(LEVELS, seed=2)
    lines, line_id = survey_lines_of(records, SETTINGS, 32646)
    records["line_id"] = line_id
    report = levelling.level(levelling.crossover_values(records, lines, SETTINGS), lines, SETTINGS)
    records = levelling.apply(records, report, lines)
    grids = gridding.grid(
        records,
        lines,
        None,
        SETTINGS,
        report,
        {**gridding.GRIDDED, **gridding.unlevelled_inputs(records)},
    )
    return grids, gridding.ratios(grids), report


def test_anomaly_sigma_leaves_out_the_floor_the_total_keeps(gridded):
    grids, ratios, _report = gridded
    for quantity in gridding.GRIDDED:
        layers = grids.layers[quantity]
        covered = np.isfinite(layers["total_sigma"])
        assert covered.sum() > 500
        expected = np.hypot(layers["kriging_sigma"], layers["level_sigma"])
        assert np.allclose(layers["anomaly_sigma"][covered], expected[covered])
        assert (layers["anomaly_sigma"][covered] <= layers["total_sigma"][covered]).all()
        # The floor is one error shared by a block, so it is the whole difference between them.
        assert np.allclose(
            layers["total_sigma"][covered] ** 2 - layers["anomaly_sigma"][covered] ** 2,
            layers["floor_sigma"][covered] ** 2,
        )
    # A ratio's relative sigma holds the two grids' kriging sigmas alone; a quantity that was not
    # levelled has no separate unlevelled grid.
    k = grids.layers.get("k_pct_unlevelled", grids.layers["k_pct"])
    eth = grids.layers.get("eth_ppm_unlevelled", grids.layers["eth_ppm"])
    ratio = ratios["k_eth_ratio"]
    covered = np.isfinite(ratio["relative_sigma"])
    expected = np.hypot(k["kriging_sigma"] / k["estimate"], eth["kriging_sigma"] / eth["estimate"])
    assert np.allclose(ratio["relative_sigma"][covered], expected[covered])


def test_median_relative_sigmas_are_shares_of_the_estimate():
    layers = {
        "estimate": np.array([[2.0, 4.0], [np.nan, 1.0]]),
        "total_sigma": np.array([[0.2, 0.4], [0.3, np.nan]]),
    }
    assert gridding.median_relative_sigmas(layers) == {"total_sigma": pytest.approx(0.1)}


def test_a_quantity_sheet_says_which_sigma_judges_an_anomaly(gridded):
    grids, _ratios, _report = gridded
    agreement = [
        {
            "blocks": ["RAD-B01", "RAD-B02"],
            "pairs": 40,
            "lines": 4,
            "quantities": {"eu_ppm": {"median_ratio": 1.03, "interval_95": [0.9, 1.2]}},
        }
    ]
    tag = {"levelling": "not levelled", "qualifier": "radon-uncorrected; context only"}

    notes = radiometric_sheets.quantity_notes(
        "eu_ppm", grids.layers["eu_ppm"], tag, grids.blocks, agreement
    )

    text = " ".join(notes)
    assert notes[0] == "Levelling: not levelled."
    assert "Radon-uncorrected; context only." in notes
    assert "Comparing places: median uncertainty" in text and "anomaly_sigma" in text
    assert "total_sigma" in text and "the floor cancels between places" in text
    assert "against the total sigma" in text
    assert "Shared ground: RAD-B01 over RAD-B02 median ratio 1.03, 95% 0.90-1.20" in text


def test_a_ratio_sheet_names_its_unlevelled_pair(gridded):
    _grids, ratios, _report = gridded

    notes = radiometric_sheets.ratio_notes("eu_eth_ratio", ratios["eu_eth_ratio"], {})

    assert notes[0].startswith("From the unlevelled pair: Equivalent uranium (eU) over")
    assert "counting floors and shared flight levels cancel" in notes[-1]


def test_every_quantity_and_ratio_gets_a_sheet_with_or_without_terrain(gridded, tmp_path):
    import rasterio
    from rasterio.transform import from_origin

    grids, ratios, _report = gridded
    names = [*gridding.GRIDDED, *gridding.RATIOS]
    frame = grids.frame
    dem = tmp_path / "dem.tif"
    rows, columns = 60, 60
    west, north = frame.west - 200.0, frame.north + 200.0
    cell = (frame.columns * frame.cell_m + 400.0) / columns
    elevation = 900 + 30 * np.sin(np.arange(columns) / 6.0)[None, :] * np.ones((rows, 1))
    with rasterio.open(
        dem,
        "w",
        driver="GTiff",
        height=rows,
        width=columns,
        count=1,
        dtype="float32",
        crs="EPSG:32646",
        transform=from_origin(west, north, cell, cell),
    ) as dataset:
        dataset.write(elevation.astype("float32"), 1)

    for name, dem_path in (("with", dem), ("without", None)):
        written = radiometric_sheets.write_map_sheets(
            tmp_path / name,
            "T",
            grids,
            ratios,
            boundary=None,
            dem_path=dem_path,
            epsg=32646,
            tags={},
            title="Synthetic survey",
        )

        assert [path.name for path in written] == [f"T_Radiometric_{item}.png" for item in names]
        for path in written:
            with Image.open(path) as image:
                assert image.size[0] > 2000 and image.size[1] > 1500
