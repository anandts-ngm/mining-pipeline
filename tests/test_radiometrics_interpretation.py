"""Gamma-ray interpretation products: potassium deviation, F-parameter, ternary image, Cs-137."""

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from PIL import Image

from mining_pipeline.core.radiometrics import gridding, interpretation
from mining_pipeline.core.radiometrics.gridding import Frame, Grids
from mining_pipeline.products import radiometric_sheets

ROWS, COLUMNS = 20, 30


def _grids(k, eth, eu, *, levelled_k=None):
    """Grids whose estimate layers are the given arrays, with a 5% relative kriging sigma."""

    def layers(values):
        return {"estimate": values, "kriging_sigma": 0.05 * np.abs(values)}

    quantities = {"k_pct": layers(k), "eth_ppm": layers(eth), "eu_ppm": layers(eu)}
    if levelled_k is not None:
        # A levelled K grid beside its unlevelled one: products must use the unlevelled one.
        quantities["k_pct_unlevelled"] = quantities["k_pct"]
        quantities["k_pct"] = layers(levelled_k)
    return Grids(
        Frame(500000.0, 5100600.0, 20.0, COLUMNS, ROWS),
        quantities,
        gpd.GeoDataFrame({"block_id": []}, geometry=[], crs=32646),  # ty: ignore[no-matching-overload]
        np.full((ROWS, COLUMNS), "RAD-B01", dtype=object),
    )


def test_potassium_deviation_finds_potassium_the_thorium_does_not_predict():
    eth = np.linspace(8.0, 14.0, ROWS * COLUMNS).reshape(ROWS, COLUMNS)
    k = 0.15 * eth
    k[5:8, 10:14] *= 1.3
    eu = np.full((ROWS, COLUMNS), 3.0)

    deviation, facts = interpretation.potassium_deviation(_grids(k, eth, eu, levelled_k=k * 1.05))

    factor = facts["mean_k_over_mean_eth"]
    assert factor == pytest.approx(np.mean(k) / np.mean(eth))
    assert np.allclose(deviation["estimate"], k / (factor * eth) - 1)
    patch = deviation["estimate"][5:8, 10:14]
    outside = np.delete(
        deviation["estimate"].ravel(),
        np.ravel_multi_index(np.mgrid[5:8, 10:14].reshape(2, -1), (ROWS, COLUMNS)),
    )
    assert patch.min() > outside.max() + 0.25
    # The relative kriging sigmas of K and eTh (5% each) combine, scaled by 1 + K_d.
    assert np.allclose(deviation["sigma"], (1 + deviation["estimate"]) * np.hypot(0.05, 0.05))


def test_f_parameter_combines_three_unlevelled_grids():
    k = np.full((ROWS, COLUMNS), 2.0)
    eth = np.full((ROWS, COLUMNS), 10.0)
    eu = np.full((ROWS, COLUMNS), 3.0)
    eu[0, 0] = np.nan

    product = interpretation.f_parameter(_grids(k, eth, eu, levelled_k=k * 2))

    assert np.nanmax(np.abs(product["estimate"] - 0.6)) < 1e-12
    assert np.isnan(product["estimate"][0, 0])
    assert np.nanmax(np.abs(product["relative_sigma"] - np.sqrt(3) * 0.05)) < 1e-12


def test_the_ternary_image_stretches_each_channel_and_masks_missing_cells():
    rng = np.random.default_rng(0)
    k, eth, eu = (rng.uniform(1, 2, (ROWS, COLUMNS)) for _ in range(3))
    eth[3, 4] = np.nan

    image, limits = interpretation.ternary(_grids(k, eth, eu))

    assert image.shape == (ROWS, COLUMNS, 4) and image.dtype == np.uint8
    assert image[3, 4, 3] == 0 and (np.delete(image[..., 3].ravel(), 3 * COLUMNS + 4) == 255).all()
    assert limits["k_pct"]["low"] == pytest.approx(np.percentile(k, 2))
    top = np.unravel_index(np.argmax(k), k.shape)
    assert image[top][0] == 255


def test_cs137_is_averaged_per_cell_from_enough_records():
    frame = Frame(500010.0, 5100590.0, 20.0, COLUMNS, ROWS)
    records = pd.DataFrame(
        {
            "accepted": [True] * 7 + [False],
            "x": [500020.0, 500030.0, 500040.0, 500050.0, 500060.0, 500150.0, 500160.0, 500030.0],
            "y": [5100550.0] * 8,
            "cs137_bq_kg": [10.0, 12.0, 14.0, 16.0, 18.0, 5.0, 7.0, 1000.0],
        }
    )

    coarse, layers, summary = interpretation.cs137_context(records, frame, 100.0, 5)

    # The coarse frame is snapped to whole cells around the grid's frame.
    assert (coarse.west, coarse.north, coarse.cell_m) == (500000.0, 5100600.0, 100.0)
    assert layers["estimate"][0, 0] == pytest.approx(14.0)
    assert layers["records"][0, 0] == 5
    assert layers["standard_error"][0, 0] == pytest.approx(
        np.std([10, 12, 14, 16, 18], ddof=1) / 5**0.5
    )
    # Two records are too few for a cell, and rejected records never count.
    assert np.isnan(layers["estimate"][0, 1])
    assert summary["cells"] == 1


def test_interpretation_sheets_draw_a_signed_scale_an_image_and_a_coarser_frame(tmp_path):
    eth = np.linspace(8.0, 14.0, ROWS * COLUMNS).reshape(ROWS, COLUMNS)
    k = 0.15 * eth
    k[5:8, 10:14] *= 1.3
    grids = _grids(k, eth, np.full((ROWS, COLUMNS), 3.0))
    deviation, _facts = interpretation.potassium_deviation(grids)
    image, _limits = interpretation.ternary(grids)
    extra = [
        radiometric_sheets.Sheet(
            "k_deviation", "fraction", ["K_d."], values=deviation["estimate"], signed=True
        ),
        radiometric_sheets.Sheet(
            "ternary", "", ["Ternary."], image=image, legend=[("#ff0000", "Red: potassium")]
        ),
        radiometric_sheets.Sheet(
            "cs137",
            "Bq/kg",
            ["Cs."],
            values=np.full((2, 3), 12.0),
            extent=(500000.0, 500600.0, 5100400.0, 5100600.0),
        ),
    ]

    written = radiometric_sheets.write_map_sheets(
        tmp_path,
        "T",
        grids,
        {},
        boundary=None,
        dem_path=None,
        epsg=32646,
        tags={},
        project="Synthetic survey",
        extra=extra,
    )

    names = [path.name for path in written]
    assert names[-3:] == [
        "T_Radiometric_k_deviation.png",
        "T_Radiometric_ternary.png",
        "T_Radiometric_cs137.png",
    ]
    for path in written[-3:]:
        with Image.open(path) as sheet:
            assert sheet.size[0] > 2000


def test_every_combined_sigma_says_it_leaves_the_counting_correlation_out():
    """RAD-04: the ratio, K deviation and F parameter sigmas combine the grids' sigmas as if
    independent, and their tags say what that leaves out rather than present them as complete."""

    from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
    from mining_pipeline.engine.workflows import radiometrics as workflow

    tags = workflow._grid_tags({"quantities": {}}, RadiometricSettings())
    for name in (*gridding.RATIOS, "k_deviation", "f_parameter"):
        sigma = tags[name].get("relative_sigma") or tags[name]["sigma"]
        assert "as if independent" in sigma and "correlates the nuclides" in sigma, name


def _counting_grids(k, eth, eu, *, kriging=0.05, counting=0.04):
    """``_grids`` with a counting sigma inside each kriging sigma, as shares of the estimate."""

    grids = _grids(k, eth, eu)
    for layers in grids.layers.values():
        layers["kriging_sigma"] = kriging * np.abs(layers["estimate"])
        layers["counting_sigma"] = counting * np.abs(layers["estimate"])
    return grids


def test_a_ratio_s_sigma_takes_the_counting_correlation_of_its_nuclides_when_declared():
    """RAD-04 (review of 16 December 2026): the ratio sigmas treat the nuclides' counting
    errors as independent. With their correlation declared, the delta method's cross term
    -2 rho c_A c_B joins the relative variance of A/B (c the relative counting sigma): a
    perfect positive correlation of errors that are all counting cancels in the ratio, a
    perfect negative one doubles its sigma, and with none the sigma is what it was."""

    k = np.full((ROWS, COLUMNS), 2.0)
    eth = np.full((ROWS, COLUMNS), 10.0)
    eu = np.full((ROWS, COLUMNS), 3.0)
    alone = _counting_grids(k, eth, eu, kriging=0.05, counting=0.05)

    independent = gridding.ratios(alone)
    assert np.array_equal(
        gridding.ratios(alone, counting_correlation=None)["eu_eth_ratio"]["relative_sigma"],
        independent["eu_eth_ratio"]["relative_sigma"],
    )
    np.testing.assert_allclose(independent["eu_eth_ratio"]["relative_sigma"], np.hypot(0.05, 0.05))

    together = gridding.ratios(
        alone,
        counting_correlation={"eu_ppm/eth_ppm": 1.0, "k_pct/eth_ppm": 0.0, "eu_ppm/k_pct": 0.0},
    )
    # The variances cancel to rounding, whose root is about 1e-9.
    np.testing.assert_allclose(together["eu_eth_ratio"]["relative_sigma"], 0.0, atol=1e-8)
    np.testing.assert_allclose(together["k_eth_ratio"]["relative_sigma"], np.hypot(0.05, 0.05))
    opposed = gridding.ratios(
        alone,
        counting_correlation={"eth_ppm/eu_ppm": -1.0, "k_pct/eth_ppm": 0.0, "eu_ppm/k_pct": 0.0},
    )
    np.testing.assert_allclose(opposed["eu_eth_ratio"]["relative_sigma"], 0.10)

    # The pair a ratio needs must be declared once the correlation is.
    with pytest.raises(ValueError, match="k_pct/eth_ppm"):
        gridding.ratios(alone, counting_correlation={"eu_ppm/eth_ppm": -0.65})


def test_the_f_parameter_and_potassium_deviation_carry_the_declared_counting_correlation():
    """The cross terms of a product of powers, F = K eU / eTh and K_d + 1 = K / (f eTh), against
    a Monte Carlo of correlated counting errors."""

    k = np.full((ROWS, COLUMNS), 2.0)
    eth = np.full((ROWS, COLUMNS), 10.0)
    eu = np.full((ROWS, COLUMNS), 3.0)
    grids = _counting_grids(k, eth, eu, kriging=0.03, counting=0.02)
    rho = {"k_pct/eu_ppm": -0.41, "eu_ppm/eth_ppm": -0.65, "k_pct/eth_ppm": 0.1}

    order = ("k_pct", "eu_ppm", "eth_ppm")
    correlation = np.eye(3)
    for pair, value in rho.items():
        a, b = (order.index(name) for name in pair.split("/"))
        correlation[a, b] = correlation[b, a] = value
    # Each relative error: a counting part correlated between nuclides, the rest independent.
    rng = np.random.default_rng(7)
    draws = 400_000
    counting = rng.multivariate_normal(np.zeros(3), 0.02**2 * correlation, draws)
    other = rng.normal(0.0, np.sqrt(0.03**2 - 0.02**2), (draws, 3))
    relative = counting + other
    f_draws = (1 + relative[:, 0]) * (1 + relative[:, 1]) / (1 + relative[:, 2])
    kd_draws = (1 + relative[:, 0]) / (1 + relative[:, 2])

    f_parameter = interpretation.f_parameter(grids, counting_correlation=rho)
    assert f_parameter["relative_sigma"][0, 0] == pytest.approx(np.std(f_draws), rel=0.02)
    assert interpretation.f_parameter(grids)["relative_sigma"][0, 0] == pytest.approx(
        np.sqrt(3) * 0.03
    )
    deviation, _ = interpretation.potassium_deviation(grids, counting_correlation=rho)
    # K_d is zero over uniform grids, so its sigma is that of K / (f eTh).
    assert deviation["sigma"][0, 0] == pytest.approx(np.std(kd_draws), rel=0.02)
    plain, _ = interpretation.potassium_deviation(grids)
    assert plain["sigma"][0, 0] == pytest.approx(np.hypot(0.03, 0.03))


def test_a_declared_counting_correlation_names_two_ratio_nuclides_within_one_and_minus_one():
    from pydantic import ValidationError

    from mining_pipeline.core.radiometrics.contracts import RadiometricSettings

    assert RadiometricSettings().ratio_counting_correlation is None
    RadiometricSettings(ratio_counting_correlation={"eu_ppm/eth_ppm": -0.65})
    for wrong in ({"eu_ppm/eth_ppm": -1.2}, {"tc_cps/eth_ppm": 0.1}, {"eu_ppm": 0.1},
                  {"eu_ppm/eu_ppm": 0.5}, {"eu_ppm/eth_ppm": float("nan")}):  # fmt: skip
        with pytest.raises(ValidationError):
            RadiometricSettings(ratio_counting_correlation=wrong)
