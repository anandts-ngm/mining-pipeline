"""The terrain-aware gamma-ray inversion: kernel, attenuation calibration, fits and posterior.

The synthetic surveys are small (hundreds of readings, a few thousand cells) so each fit takes a
second or two.
"""

import dataclasses
import math

import numpy as np
import pandas as pd
import pytest
import shapely
from scipy import sparse

from mining_pipeline.core.radiometrics import (
    gridding,
    inversion,
    inversion_checks,
    inversion_fit,
    inversion_readings,
    inversion_uncertainty,
    levelling,
)
from mining_pipeline.core.radiometrics import terrain_kernel as tk
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
from mining_pipeline.core.radiometrics.lines import survey_lines_of
from tests.helpers.radiometrics import synthetic_survey

MU = 0.0026
CELL = 15.0
RADIUS = 200.0
CLEARANCE = 30.0
SETTINGS = RadiometricSettings(inversion_kernel_radius_m=RADIUS, inversion_beta0_ratio=10.0)


def _grid_survey(half: float, spacing: float, step: float = 12.0):
    xs = np.arange(-half, half + 1e-6, step)
    ys = np.arange(-half, half + 1e-6, spacing)
    x, y = (value.ravel() for value in np.meshgrid(xs, ys))
    return x, y


def _flat(x, y):
    frame = tk.frame_around(x, y, CELL, RADIUS + CELL)
    return tk.flat_surface(frame, tk.cells_within(frame, x, y, RADIUS))


def _fit_profile_width(position, profile, edge=120.0):
    """Full width at half maximum of a profile's peak above its background, interpolated."""

    keep = np.isfinite(profile)
    position, profile = position[keep], profile[keep]
    base = np.median(profile[np.abs(position) > edge])
    fine = np.linspace(-edge, edge, 2401)
    values = np.interp(fine, position, profile)
    above = fine[values >= base + 0.5 * (values.max() - base)]
    return above.max() - above.min(), base


def test_the_kernel_reads_one_at_the_calibration_height_over_a_flat_plane():
    frame = tk.frame_around(np.array([0.0]), np.array([0.0]), 0.1, 10.5)
    plane = tk.flat_surface(frame, np.ones((frame.rows, frame.columns), dtype=bool))
    kernel = tk.kernel(
        plane,
        np.array([0.03]),
        np.array([0.02]),
        np.array([0.8]),
        mu_per_m=MU,
        radius_m=10.0,
        calibration_height_m=0.8,
        occlusion=False,
    )
    # Within 10 m the plane gives all but the flux from beyond, which the radius takes off.
    expected = tk.relative_response(0.8, MU, radius_m=10.0, calibration_height_m=0.8)
    assert kernel.matrices[0].sum() == pytest.approx(expected, rel=1e-4)
    # The divisor is 2 pi times the flat-plane integral h * int_h^inf exp(-mu r) / r^2 dr.
    from scipy import integrate

    tail, _error = integrate.quad(lambda r: np.exp(-MU * r) / r**2, 0.8, np.inf)
    assert tk.calibration_scale(MU, 0.8) == pytest.approx(2 * np.pi * 0.8 * tail, rel=1e-8)


@pytest.mark.parametrize("height", [15.0, 30.0, 45.0])
def test_survey_heights_follow_the_e2_law_wherever_the_detector_sits_in_its_cell(height):
    rng = np.random.default_rng(0)
    x, y = rng.uniform(-CELL, CELL, 20), rng.uniform(-CELL, CELL, 20)
    frame = tk.frame_around(np.array([0.0]), np.array([0.0]), CELL, 300.0 + 2 * CELL)
    plane = tk.flat_surface(frame, np.ones((frame.rows, frame.columns), dtype=bool))
    kernel = tk.kernel(
        plane,
        x,
        y,
        np.full(20, height),
        mu_per_m=MU,
        radius_m=300.0,
        calibration_height_m=0.8,
        occlusion=False,
    )
    sums = np.asarray(kernel.matrices[0].sum(axis=1)).ravel()
    expected = tk.relative_response(height, MU, radius_m=300.0, calibration_height_m=0.8)
    # Facets near the detector are averaged over points on them; one value at the centre of the
    # cell below a detector at 15 m would be wrong by about a quarter.
    assert np.abs(sums / expected - 1).max() < 0.01
    assert np.ptp(sums) / expected < 0.002


def test_terrain_hides_ground_behind_a_ridge_and_slopes_facing_away():
    frame = tk.frame_around(np.array([-300.0, 300.0]), np.array([-60.0, 60.0]), 10.0, 0.0)
    cx, _cy = frame.centres()
    # A 60 m wall-like ridge between x = -10 and x = 10, flat ground either side.
    elevation = np.clip(60.0 - 6.0 * np.abs(cx), 0.0, None)
    active = np.ones(elevation.shape, dtype=bool)
    ground = tk.surface(frame, elevation, active)
    detector = (np.array([-150.0]), np.array([0.0]), np.array([20.0]))
    seen = tk.kernel(ground, *detector, mu_per_m=MU, radius_m=400.0, calibration_height_m=0.8)
    blind = tk.kernel(
        ground, *detector, mu_per_m=MU, radius_m=400.0, calibration_height_m=0.8, occlusion=False
    )
    weight = ground.to_grid(np.asarray(seen.matrices[0].todense()).ravel())
    open_weight = ground.to_grid(np.asarray(blind.matrices[0].todense()).ravel())
    behind = (cx > 40) & (cx < 200) & (np.abs(_cy) < 30)
    in_front = (cx < -40) & (cx > -250) & (np.abs(_cy) < 30)
    assert np.all(weight[behind] == 0) and np.all(open_weight[behind] > 0)
    assert np.all(weight[in_front] > 0)
    # The ridge's far flank faces away from the detector and sends nothing even without hiding.
    far_flank = (cx > 1) & (cx < 9)
    assert np.all(open_weight[far_flank] == 0)
    assert seen.hidden_share > 0 and blind.facing_away_share > 0


def _repeated_passes(true_mu: float):
    """Four flights east along one line at 15, 25, 35 and 45 m over a slope, each 40 m ground
    cell with its own uniform level, read through the terrain kernel at ``true_mu``."""

    frames = []
    for number, clearance in enumerate((15.0, 25.0, 35.0, 45.0)):
        x = np.arange(0.0, 600.0, 12.0) + 3.0 * number
        frames.append(
            pd.DataFrame(
                {
                    "recording": f"F{number}",
                    "centre_time_ms": 1e7 * number + 3000.0 * np.arange(len(x)),
                    "x": x,
                    "y": 5.0,
                    "along_track_m": x,
                    "horizontal_speed_m_s": 4.0,
                    "heading_deg": 90.0,
                    "spectra_in_window": 3,
                    "clearance_m": clearance,
                    "equivalent_clearance_m": clearance,
                    "air_density_kg_m3": 0.95,
                    "accepted": True,
                }
            )
        )
    records = pd.concat(frames, ignore_index=True)
    frame = tk.frame_around(records.x, records.y, CELL, 300.0 + CELL)
    cx, _cy = frame.centres()
    terrain = tk.surface(frame, 0.05 * cx, np.ones(cx.shape, dtype=bool))
    elevation = pd.Series(
        terrain.sample(records.x, records.y) + records.clearance_m, index=records.index
    )
    x, y, z = inversion_readings.track_positions(records, records, elevation)
    sums = np.asarray(
        tk.kernel(terrain, x, y, z, mu_per_m=true_mu, radius_m=300.0, calibration_height_m=0.8)
        .matrices[0]
        .sum(axis=1)
    ).ravel()
    level = 1.0 + 0.2 * np.sin(np.floor(records.x / 40.0))
    for column in ("k40_bq_kg", "th232_bq_kg", "tc_cps"):
        records[column] = 100.0 * level * sums
    return records, terrain, elevation


def test_the_attenuation_is_recovered_from_repeated_passes_through_the_terrain_kernel():
    true_mu = 0.0035
    records, terrain, elevation = _repeated_passes(true_mu)
    settings = RadiometricSettings(bootstrap_samples=20)

    fitted = inversion.pass_attenuation(records, terrain, elevation, 0.95, settings)

    for quantity in ("k_pct", "eth_ppm", "tc_cps"):
        entry = fitted[quantity]
        assert entry["mu_per_m"] == pytest.approx(true_mu, rel=0.03)
        assert entry["cells"] == 15 and entry["within_cell_variance_explained"] > 0.99
        assert entry["exponential_equivalent_at_reference_per_m"] > entry["mu_per_m"]
    # With passes the applied attenuation is theirs; U-238 lies between K-40 and Th-232, and
    # the climbs (none here) are only a check.
    applied = inversion._attenuation(fitted, pd.DataFrame(), 0.95, settings, None)
    assert applied["k_pct"]["mu_per_m"] == fitted["k_pct"]["mu_per_m"]
    assert applied["k_pct"]["basis"].startswith("repeated passes")
    assert applied["eu_ppm"]["mu_per_m"] == pytest.approx(true_mu, rel=0.03)
    assert applied["k_pct"]["climbs"]["mu_per_m"] is None
    assert applied["k_pct"]["kernel_radius_m"] == 300.0


def test_without_repeated_passes_the_climbs_give_the_attenuation():
    settings = RadiometricSettings(bootstrap_samples=0)
    applied = inversion._attenuation(
        {"k_pct": {"mu_per_m": None}}, pd.DataFrame(), 0.95, settings, None
    )
    assert applied["k_pct"]["basis"].startswith("climbs")
    assert applied["k_pct"]["mu_per_m"] is None and "eu_ppm" not in applied


def test_the_attenuation_is_recovered_from_synthetic_climbs():
    rng = np.random.default_rng(4)
    rows = []
    true_mu = 0.0031
    for climb in range(8):
        pad = 500.0 * np.exp(rng.normal(0, 0.1))
        # The ground around the pad differs from the pad by up to about a tenth.
        surroundings = pad * np.exp(rng.normal(0, 0.1))
        heights = np.linspace(6.0, 48.0, 15)
        density = 0.95 + rng.normal(0, 0.01, len(heights))
        ratio = density / 0.95
        values = surroundings * tk.relative_response(
            heights,
            true_mu * ratio,
            radius_m=300.0,
            calibration_height_m=0.8,
            calibration_mu_per_m=true_mu,
        )
        values *= np.exp(rng.normal(0, 0.01, len(heights)))
        rows.append(
            pd.DataFrame(
                {
                    "climb": f"c{climb}",
                    "x": 100.0 * climb,
                    "y": 50.0,
                    "clearance_m": heights,
                    "air_density_kg_m3": density,
                    "k40_bq_kg": values,
                    "k40_bq_kg_ground": pad,
                }
            )
        )
    fitted = tk.calibrate_attenuation(
        pd.concat(rows, ignore_index=True),
        "k40_bq_kg",
        window_m=(8.0, 45.0),
        reference_density=0.95,
        radius_m=300.0,
        calibration_height_m=0.8,
        reference_clearance_m=30.0,
        samples=50,
        seed=0,
    )
    assert fitted["mu_per_m"] == pytest.approx(true_mu, rel=0.1)
    low, high = fitted["interval"]
    assert low < true_mu < high
    # Each climb keeps its own level, so the pads' difference from their surroundings is
    # reported, not fitted into the attenuation.
    assert 0.03 < fitted["pad_to_surroundings"]["spread_ln"] < 0.25
    assert fitted["exponential_equivalent_at_reference_per_m"] > fitted["mu_per_m"]
    # Each pad is listed where it is, with its level at the attenuation asked for: a larger
    # attenuation makes the readings aloft stand for more ground.
    assert [(pad["x"], pad["y"]) for pad in fitted["pads"]] == [(100.0 * c, 50.0) for c in range(8)]
    steeper = tk.calibrate_attenuation(
        pd.concat(rows, ignore_index=True),
        "k40_bq_kg",
        window_m=(8.0, 45.0),
        reference_density=0.95,
        radius_m=300.0,
        calibration_height_m=0.8,
        reference_clearance_m=30.0,
        samples=0,
        seed=0,
        levels_at=2 * true_mu,
    )
    assert steeper["mu_per_m"] == pytest.approx(fitted["mu_per_m"])
    assert all(
        high["ln_surroundings_over_pad"] > low["ln_surroundings_over_pad"]
        for high, low in zip(steeper["pads"], fitted["pads"], strict=True)
    )


def _passes(**mu):
    return {
        quantity: {"mu_per_m": value, "interval": [0.8 * value, 1.2 * value]}
        for quantity, value in mu.items()
    }


def test_each_applied_attenuation_names_its_source_and_no_note_calls_a_borrowed_one_fitted():
    """RAD-05: repeated passes, climbs and interpolation are told apart in the record, the run's
    limitations, the raster tags and the sheet notes."""

    from mining_pipeline.engine.workflows import radiometrics as workflow
    from mining_pipeline.products.radiometric_inversion import layer_notes

    settings = RadiometricSettings(bootstrap_samples=0)
    applied = inversion._attenuation(
        _passes(k_pct=0.0035, eth_ppm=0.0011, tc_cps=0.0019), pd.DataFrame(), 0.95, settings, None
    )
    assert {quantity: entry["source"] for quantity, entry in applied.items()} == {
        "k_pct": "repeated_passes",
        "eth_ppm": "repeated_passes",
        "tc_cps": "repeated_passes",
        "eu_ppm": "interpolated",
    }
    weight = inversion.U_FROM_K_WEIGHT
    assert applied["eu_ppm"]["derived_from"] == [
        {"quantity": "k_pct", "weight": pytest.approx(weight), "source": "repeated_passes"},
        {"quantity": "eth_ppm", "weight": pytest.approx(1 - weight), "source": "repeated_passes"},
    ]

    sentence = next(line for line in inversion.limitations(applied) if "By quantity" in line)
    sources = sentence.split("By quantity: ")[1].split(". Where")[0]
    assert "climbs" not in sources
    assert "eu_ppm interpolated" in sources and "k_pct fitted on repeated passes" in sources

    eu = layer_notes("eu_ppm", "estimate", {}, applied["eu_ppm"], {})
    k = layer_notes("k_pct", "estimate", {}, applied["k_pct"], {})
    assert not any("climbs" in note for note in eu)
    assert any("interpolated" in note and "repeated passes" in note for note in eu)
    assert any("repeated passes" in note for note in k)
    unrecorded = layer_notes("k_pct", "estimate", {}, {"mu_per_m": 0.003}, {})
    assert any("source not recorded" in note for note in unrecorded)

    report = {
        "quantities": {
            quantity: {
                "inverted": True,
                "unit": "ppm",
                "terrain_fit": {"beta": 1.0, "misfit_over_target": 1.0},
            }
            for quantity in ("eu_ppm", "k_pct")
        },
        "attenuation": applied,
    }
    tags = workflow._inversion_tags(report, RadiometricSettings(), {})
    assert tags["eu_ppm"]["attenuation_source"] == "interpolated"
    assert "interpolated" in tags["eu_ppm"]["method"]
    assert "repeated passes" not in tags["eu_ppm"]["method"].split("interpolated")[0]
    assert tags["k_pct"]["attenuation_source"] == "repeated_passes"

    climbs_only = inversion._attenuation(
        _passes(eth_ppm=0.0011), pd.DataFrame(), 0.95, settings, None
    )
    assert climbs_only["k_pct"]["source"] == "none" and climbs_only["k_pct"]["mu_per_m"] is None
    assert "eu_ppm" not in climbs_only


def _three_pad_climbs():
    """Three climbs over pads of unequal levels with unequal numbers of readings aloft, every
    reading aloft exactly twice its own pad's reading at its height bin's factor."""

    factor = {13.0: 0.9, 20.0: 0.8, 27.0: 0.7}
    rows = []
    for climb, (pad, repeats) in enumerate(((100.0, 1), (300.0, 2), (900.0, 3))):
        heights = np.repeat(list(factor), repeats)
        rows.append(
            pd.DataFrame(
                {
                    "climb": f"c{climb}",
                    "x": 100.0 * climb,
                    "y": 0.0,
                    "clearance_m": heights,
                    "air_density_kg_m3": 0.95 * (1 + 0.05 * climb),
                    "k40_bq_kg": [pad * factor[height] for height in heights],
                    "k40_bq_kg_ground": pad,
                }
            )
        )
    return pd.concat(rows, ignore_index=True), factor


def _calibrated(records):
    return tk.calibrate_attenuation(
        records,
        "k40_bq_kg",
        window_m=(8.0, 45.0),
        reference_density=0.95,
        radius_m=300.0,
        calibration_height_m=0.8,
        reference_clearance_m=30.0,
        samples=0,
        seed=0,
        levels_at=0.003,
    )


def test_each_climb_reading_is_compared_with_its_own_pad():
    """RAD-01: a reading aloft divided by its own climb's on-ground reading, not by whichever
    record shares the climb's ordinal."""

    records, factor = _three_pad_climbs()
    bins = {entry["clearance_m"]: entry for entry in _calibrated(records)["bins"]}
    for low, expected in ((12, 0.9), (18, 0.8), (24, 0.7)):
        chosen = next(entry for key, entry in bins.items() if key.startswith(f"{low:g}-"))
        assert chosen["records"] == 6
        assert chosen["measured_relative_to_ground"] == pytest.approx(expected, rel=1e-12)
    assert set(factor) == {13.0, 20.0, 27.0}


def test_the_climb_check_does_not_depend_on_the_order_of_its_records():
    """RAD-01 and RAD-06: reordering the climbs and their readings changes no pad and no bin."""

    records, _factor = _three_pad_climbs()
    before = _calibrated(records)
    after = _calibrated(records.iloc[::-1].reset_index(drop=True))
    assert after["mu_per_m"] == pytest.approx(before["mu_per_m"], rel=1e-9)
    pads = {pad["climb"]: pad["ln_surroundings_over_pad"] for pad in before["pads"]}
    assert {pad["climb"]: pad["ln_surroundings_over_pad"] for pad in after["pads"]} == (
        pytest.approx(pads, rel=1e-9, abs=1e-12)
    )
    for first, second in zip(before["bins"], after["bins"], strict=True):
        assert first == pytest.approx(second, rel=1e-9)


def test_the_climb_bins_show_the_kernel_at_the_attenuation_their_pads_are_levelled_at():
    """RAD-01: the kernel column and the pads describe one attenuation, the one asked for."""

    records, _factor = _three_pad_climbs()
    fitted = _calibrated(records)
    pads = {pad["climb"]: pad["ln_surroundings_over_pad"] for pad in fitted["pads"]}
    inside = records[records.clearance_m.between(8.0, 45.0)]
    for entry in fitted["bins"]:
        low, high = (float(edge) for edge in entry["clearance_m"].split("-"))
        chosen = inside[(inside.clearance_m >= low) & (inside.clearance_m < high)]
        kernel = tk.relative_response(
            chosen.clearance_m.to_numpy(),
            0.003 * chosen.air_density_kg_m3.to_numpy() / 0.95,
            radius_m=300.0,
            calibration_height_m=0.8,
            calibration_mu_per_m=0.003,
        )
        expected = np.mean(kernel * np.exp(chosen.climb.map(pads).to_numpy()))
        assert entry["kernel_mu_per_m"] == 0.003
        assert entry["kernel_relative_to_ground"] == pytest.approx(expected, rel=1e-12)


def test_a_reading_relative_response_does_not_depend_on_its_neighbours():
    """RAD-06: each reading's response against the calibration atmosphere named, whatever reading
    comes first; one reading alone gives the same value as in any vector."""

    heights = np.array([12.0, 30.0])
    mu = np.array([0.002, 0.004])
    kwargs = {"radius_m": 300.0, "calibration_height_m": 0.8, "calibration_mu_per_m": 0.003}
    forward = tk.relative_response(heights, mu, **kwargs)
    backward = tk.relative_response(heights[::-1], mu[::-1], **kwargs)[::-1]
    assert forward == pytest.approx(backward, rel=1e-14)
    alone = [float(tk.relative_response(h, m, **kwargs)) for h, m in zip(heights, mu, strict=True)]
    assert forward == pytest.approx(alone, rel=1e-14)
    expected = tk.flat_response(heights, mu, 300.0) / tk.flat_response(0.8, 0.003)
    assert forward == pytest.approx(expected, rel=1e-14)
    # A scalar attenuation is its own calibration atmosphere, as the kernel divides by it.
    assert float(tk.relative_response(30.0, 0.003, radius_m=300.0, calibration_height_m=0.8)) == (
        pytest.approx(float(tk.flat_response(30.0, 0.003, 300.0) / tk.flat_response(0.8, 0.003)))
    )
    # Several attenuations with no calibration atmosphere named are refused, not read as the
    # first one's.
    with pytest.raises(ValueError, match="calibration"):
        tk.relative_response(heights, mu, radius_m=300.0, calibration_height_m=0.8)


@pytest.fixture(scope="module")
def valley_and_ridge():
    """Uniform ground of one over sine valleys and ridges 400 m apart and 60 m deep, flown
    draped at 30 m on lines 40 m apart, with 2% counting noise."""

    x, y = _grid_survey(250.0, 40.0)
    frame = tk.frame_around(x, y, CELL, RADIUS + CELL)
    cx, cy = frame.centres()
    relief = 30.0 * np.sin(2 * np.pi * cx / 400.0)
    active = tk.cells_within(frame, x, y, RADIUS)
    ground = tk.surface(frame, relief, active)
    terrain = tk.kernel(
        ground,
        x,
        y,
        ground.sample(x, y) + CLEARANCE,
        mu_per_m=MU,
        radius_m=RADIUS,
        calibration_height_m=0.8,
    ).matrices[0]
    level = tk.flat_surface(frame, active)
    flat = tk.kernel(
        level,
        x,
        y,
        np.full(len(x), CLEARANCE),
        mu_per_m=MU,
        radius_m=RADIUS,
        calibration_height_m=0.8,
        occlusion=False,
    ).matrices[0]
    clean = terrain @ np.ones(ground.cells)
    sigma = 0.02 * clean
    observed = clean + sigma * np.random.default_rng(1).standard_normal(len(clean))
    fits = {
        name: ground.to_grid(
            inversion_fit.fit(
                inversion_fit.Operator(matrix), observed, sigma, surface, SETTINGS, reference=0.8
            ).model
        )
        for name, matrix, surface in (("terrain", terrain, ground), ("flat", flat, level))
    }
    inner = (np.abs(cx) < 150) & (np.abs(cy) < 150)
    return fits, relief, inner, clean


def test_uniform_ground_over_valleys_and_ridges_is_recovered_flat_by_the_terrain_fit(
    valley_and_ridge,
):
    fits, relief, inner, clean = valley_and_ridge
    # The readings themselves swing with the terrain: valleys read high, ridges low.
    assert np.ptp(clean) / np.median(clean) > 0.3
    terrain = fits["terrain"][inner]
    low, high = np.percentile(terrain, [5, 95])
    assert low > 0.97 and high < 1.03
    valley = fits["terrain"][inner & (relief < -24)]
    ridge = fits["terrain"][inner & (relief > 24)]
    assert abs(np.median(valley) - np.median(ridge)) < 0.02


def test_the_flat_earth_fit_reads_valleys_high_and_ridges_low(valley_and_ridge):
    fits, relief, inner, _clean = valley_and_ridge
    valley = np.median(fits["flat"][inner & (relief < -24)])
    ridge = np.median(fits["flat"][inner & (relief > 24)])
    assert valley > 1.15 and ridge < 0.85


def test_terrain_and_flat_earth_fits_agree_on_flat_ground():
    x, y = _grid_survey(200.0, 40.0)
    level = _flat(x, y)
    as_terrain = tk.surface(level.frame, np.zeros(level.active.shape), level.active)
    z = np.full(len(x), CLEARANCE)
    first = tk.kernel(as_terrain, x, y, z, mu_per_m=MU, radius_m=RADIUS, calibration_height_m=0.8)
    second = tk.kernel(
        level, x, y, z, mu_per_m=MU, radius_m=RADIUS, calibration_height_m=0.8, occlusion=False
    )
    assert abs(first.matrices[0] - second.matrices[0]).max() == 0
    cx, _ = level.frame.centres()
    truth = np.ones(level.cells)
    truth[level.number[level.active & (np.abs(cx) < 40)]] = 1.5
    clean = first.matrices[0] @ truth
    sigma = 0.02 * clean
    observed = clean + sigma * np.random.default_rng(2).standard_normal(len(clean))
    models = [
        inversion_fit.fit(
            inversion_fit.Operator(kernel.matrices[0]),
            observed,
            sigma,
            surface,
            SETTINGS,
            reference=1.0,
        ).model
        for kernel, surface in ((first, as_terrain), (second, level))
    ]
    assert np.allclose(models[0], models[1], rtol=1e-6, atol=1e-9)


def test_a_narrow_strip_is_resolved_to_a_width_set_by_noise_and_keeps_its_excess():
    """A 30 m strip under lines crossing it 40 m apart at 30 m: the readings show it 65 m wide.
    The fit narrows it towards its true width, less so as counting noise grows (Billings et al.
    2003), and keeps the strip's integrated excess."""

    x, y = _grid_survey(300.0, 40.0)
    level = _flat(x, y)
    cx, cy = level.frame.centres()
    matrix = tk.kernel(
        level,
        x,
        y,
        np.full(len(x), CLEARANCE),
        mu_per_m=MU,
        radius_m=RADIUS,
        calibration_height_m=0.8,
        occlusion=False,
    ).matrices[0]
    truth = np.ones(level.cells)
    truth[level.number[level.active & (np.abs(cx) < 15)]] = 2.0
    clean = matrix @ truth
    line = np.isclose(y, -20.0)
    data_width, _ = _fit_profile_width(x[line], clean[line])
    assert 55.0 < data_width < 75.0
    widths = []
    for noise in (0.005, 0.02):
        sigma = noise * clean
        observed = clean + sigma * np.random.default_rng(3).standard_normal(len(clean))
        model = level.to_grid(
            inversion_fit.fit(
                inversion_fit.Operator(matrix), observed, sigma, level, SETTINGS, reference=1.0
            ).model
        )
        rows = np.abs(cy[:, 0]) < 150
        profile = np.nanmean(model[rows], axis=0)
        width, base = _fit_profile_width(cx[0], profile)
        inside = np.isfinite(profile) & (np.abs(cx[0]) < 100)
        excess = np.sum(profile[inside] - base) * CELL
        assert excess == pytest.approx(30.0, rel=0.1)
        widths.append(width)
    assert 30.0 <= widths[0] < widths[1] < data_width


def test_probing_matches_the_exact_posterior_diagonals():
    x, y = _grid_survey(120.0, 40.0)
    settings = RadiometricSettings(
        inversion_kernel_radius_m=100.0,
        inversion_probe_spacing_cells=10,
        inversion_beta0_ratio=10.0,
    )
    frame = tk.frame_around(x, y, CELL, 100.0 + CELL)
    level = tk.flat_surface(frame, tk.cells_within(frame, x, y, 100.0))
    matrix = tk.kernel(
        level,
        x,
        y,
        np.full(len(x), CLEARANCE),
        mu_per_m=MU,
        radius_m=100.0,
        calibration_height_m=0.8,
        occlusion=False,
    ).matrices[0]
    clean = matrix @ np.ones(level.cells)
    sigma = 0.03 * clean
    observed = clean + sigma * np.random.default_rng(5).standard_normal(len(clean))
    result = inversion_fit.fit(
        inversion_fit.Operator(matrix), observed, sigma, level, settings, reference=1.0
    )
    cx, cy = frame.centres()
    probed = np.zeros(level.cells, dtype=bool)
    probed[level.number[level.active & (np.abs(cx) < 90) & (np.abs(cy) < 90)]] = True
    # Two flights, the readings west of x = 0 in one; their levels correlate.
    flights = (x > 0).astype(np.int64)
    flight_levels = inversion_uncertainty.LevelErrors(
        clean, flights, np.array([[4e-4, 1e-4], [1e-4, 9e-4]]), "two flights"
    )
    sampled = np.array([3, 40, 77])
    posterior = inversion_uncertainty.posterior(
        inversion_fit.Operator(matrix),
        sigma,
        0.01 * clean,
        result,
        level,
        settings,
        probe_cells=probed,
        check_cells=np.flatnonzero(probed)[:3],
        level=flight_levels,
        predictive_readings=sampled,
    )
    dense = matrix.toarray()
    data_term = dense.T @ (dense / sigma[:, None] ** 2)
    system = data_term + 0.5 * result.beta * result.hessian.toarray()
    # The system must be half the Hessian of the objective SimPEG minimises, misfit plus beta
    # times regularisation, each evaluated by SimPEG itself. For a quadratic f the polarisation
    # identity f(u + v) - f(u) - f(v) + f(0) = u'(Hessian)v checks that without the code's own
    # factors.
    from simpeg import data, data_misfit

    run = inversion_fit._run(
        inversion_fit.Operator(matrix),
        observed,
        sigma,
        level,
        settings,
        reference=1.0,
        beta=result.beta,
        start=result.model,
        max_iterations=1,
    )
    simulation = inversion_fit._simulation(inversion_fit.Operator(matrix), level.cells)
    misfit = data_misfit.L2DataMisfit(
        data=data.Data(simulation.survey, dobs=observed, standard_deviation=sigma),
        simulation=simulation,
    )

    def objective(model):
        return misfit(model) + result.beta * run["regulariser"](model)

    rng = np.random.default_rng(11)
    u, v = rng.standard_normal(level.cells), rng.standard_normal(level.cells)
    zero = np.zeros(level.cells)
    polarised = objective(u + v) - objective(u) - objective(v) + objective(zero)
    assert u @ (2 * system) @ v == pytest.approx(polarised, rel=1e-6)
    inverse = np.linalg.inv(system)
    exact_sigma = np.sqrt(np.diag(inverse))
    exact_resolution = np.diag(inverse @ data_term)
    assert np.allclose(posterior.sigma[probed], exact_sigma[probed], rtol=0.02)
    assert np.allclose(posterior.resolution[probed], exact_resolution[probed], rtol=0.05, atol=2e-3)
    assert np.isnan(posterior.sigma[~probed]).all()
    floor = inverse @ (dense.T @ (0.01 * clean / sigma**2))
    assert np.allclose(posterior.floor_sigma, np.abs(floor), rtol=1e-3, atol=1e-6)
    checks = posterior.report["checks_against_exact_solves"]
    assert checks["sigma_relative_error_max_abs"] < 0.02
    # The noise's part, A^-1 B A^-1, by its own probes with the coarse part exact.
    exact_noise = np.sqrt(np.diag(inverse @ data_term @ inverse))
    assert np.allclose(posterior.noise_sigma[probed], exact_noise[probed], rtol=0.03)
    assert np.all(posterior.noise_sigma[probed] < posterior.sigma[probed])
    assert checks["noise_sigma_relative_error_max_abs"] < 0.03
    # The flights' level errors carried through the fit: L L' with L = A^-1 G'W'W E.
    levels = flight_levels.in_readings()
    assert levels @ levels.T == pytest.approx(
        np.outer(clean, clean) * flight_levels.covariance[np.ix_(flights, flights)]
    )
    carried = inverse @ (dense.T @ (levels / sigma[:, None] ** 2))
    assert posterior.level_sigma == pytest.approx(np.sqrt(np.sum(carried**2, axis=1)), rel=1e-3)
    # A reading's prediction: g'A^-1 g, its noise part, and its level error less the prediction's.
    rows = dense[sampled]
    assert posterior.predictive.posterior.to_numpy() == pytest.approx(
        np.einsum("ij,jk,ik->i", rows, inverse, rows), rel=1e-3
    )
    assert posterior.predictive.noise.to_numpy() == pytest.approx(
        np.einsum("ij,jk,ik->i", rows, inverse @ data_term @ inverse, rows), rel=1e-3
    )
    left = levels[sampled] - rows @ carried
    assert posterior.predictive.level.to_numpy() == pytest.approx(np.sum(left**2, axis=1), rel=1e-3)


def test_the_attenuation_scale_a_block_shares_goes_only_into_the_total():
    frame = gridding.Frame(0.0, 30.0, 15.0, 4, 2)
    ground = tk.flat_surface(frame, np.ones((2, 4), dtype=bool))
    cells = ground.cells
    spread = inversion_uncertainty.Posterior(
        sigma=np.full(cells, 0.3),
        noise_sigma=np.full(cells, 0.2),
        resolution=np.full(cells, 0.5),
        floor_sigma=np.full(cells, 0.1),
        level_sigma=np.full(cells, 0.4),
        predictive=pd.DataFrame(),
        report={},
    )
    # Two blocks, west and east; each cell's relative change between the attenuation's 5% and
    # 95% fits, in model order (south row first).
    relative = np.array([0.02, 0.04, 0.10, 0.10, 0.03, 0.04, 0.10, 0.10])
    blocks = np.array([["W", "W", "E", "E"], ["W", "W", "E", "E"]], dtype=object)
    model = np.full(cells, 10.0)

    layers, report = inversion_uncertainty.sigma_layers(
        ground, spread, relative, model, blocks, np.ones((2, 4), dtype=bool)
    )

    assert report["attenuation_shared_relative_by_block"] == {"E": 0.10, "W": 0.035}
    grid = ground.to_grid(relative)
    local = np.sqrt(np.maximum(grid**2 - np.where(blocks == "W", 0.035, 0.10) ** 2, 0)) * 10
    assert layers["attenuation_sigma"] == pytest.approx(grid * 10)
    assert layers["anomaly_sigma"] == pytest.approx(np.sqrt(0.3**2 + 0.4**2 + local**2))
    # Where every cell of a block moves by the same share, it cancels between places.
    assert layers["anomaly_sigma"][:, 2:] == pytest.approx(0.5)
    shared = np.where(blocks == "W", 0.35, 1.0)
    assert layers["total_sigma"] == pytest.approx(
        np.sqrt(layers["anomaly_sigma"] ** 2 + 0.1**2 + shared**2)
    )
    unknown = dataclasses.replace(spread, level_sigma=None)
    assert np.isnan(
        inversion_uncertainty.sigma_layers(
            ground, unknown, relative, model, blocks, np.ones((2, 4), dtype=bool)
        )[0]["anomaly_sigma"]
    ).all()


def test_coverage_counts_held_out_errors_within_each_sigma():
    rng = np.random.default_rng(0)
    readings = 4000
    counting = np.full(readings, 1.0)
    fit_sigma = np.full(readings, 1.2)
    # The prediction's own error adds 0.9 in quadrature to the reading's.
    errors = rng.normal(0.0, np.hypot(1.2, 0.9), readings)
    data = inversion_readings.Readings(
        pd.DataFrame(index=range(readings)), np.ones(readings), fit_sigma, counting, np.zeros(1)
    )
    predictive = pd.DataFrame(
        {
            "reading": np.arange(0, readings, 2),
            "posterior": 0.81,
            "noise": 0.25,
            "level": np.nan,
        }
    )
    blocks = np.where(np.arange(readings) < readings / 2, "B1", "B2")

    coverage = inversion_uncertainty.predictive_coverage(errors, data, predictive, blocks)

    every = coverage["all"]
    assert every["readings"] == readings // 2
    assert every["fit_and_posterior"]["within_1_sigma"] == pytest.approx(0.683, abs=0.03)
    assert every["fit_and_posterior"]["within_1_96_sigma"] == pytest.approx(0.95, abs=0.015)
    assert every["fit_and_posterior"]["rms_standardised"] == pytest.approx(1.0, abs=0.05)
    assert every["counting"]["rms_standardised"] > every["fit"]["rms_standardised"] > 1.1
    assert set(coverage["blocks"]) == {"B1", "B2"}


def test_folds_keep_each_line_whole():
    lines = np.repeat([f"RAD-L{index:03d}" for index in range(23)], 7)
    folds = inversion_fit.line_folds(lines, 5, seed=0)
    for line in np.unique(lines):
        assert len(set(folds[lines == line])) == 1
    assert set(folds) == set(range(5))


def test_the_default_run_does_not_invert():
    assert RadiometricSettings().terrain_inversion is False
    with pytest.raises(ValueError, match="inversion_folds"):
        RadiometricSettings(inversion_folds=1)


def _with_onboard_values(records: pd.DataFrame) -> pd.DataFrame:
    """The synthetic survey's at-reference values as onboard values flown at 30 m."""

    out = records.copy()
    out["segment"] = "S01"
    out["k40_bq_kg"] = out.k_pct * 313.0
    out["k40_sigma_bq_kg"] = out.k_pct_sigma_counting * 313.0
    out["k40_height_factor"] = 1.0
    out["u238_bq_kg"] = out.eu_ppm * 12.35
    out["th232_bq_kg"] = out.eth_ppm * 4.06
    out["tc_cps"] = out.tc_cps_at_reference
    return out


def _climbs(pads, *, mu, start_ms):
    """A take-off from each pad: on-ground readings, then a vertical climb over the pad."""

    frames = []
    for number, (x, y, value) in enumerate(pads):
        heights = np.r_[np.full(4, 0.3), np.linspace(6.0, 45.0, 12)]
        ratio = np.where(
            heights < 1.0,
            1.0,
            tk.relative_response(heights, mu, radius_m=150.0, calibration_height_m=0.8),
        )
        frames.append(
            pd.DataFrame(
                {
                    "recording": f"C{number:02d}",
                    "export": "C",
                    "segment": "S01",
                    "centre_time_ms": start_ms + 3000.0 * np.arange(len(heights)) + 1e7 * number,
                    "x": x,
                    "y": y,
                    "clearance_m": heights,
                    "air_density_kg_m3": 0.95,
                    "horizontal_speed_m_s": 0.0,
                    "along_track_m": 0.0,
                    "accepted": False,
                    "k40_bq_kg": value * 313.0 * ratio,
                    "k40_sigma_bq_kg": 0.02 * value * 313.0,
                    "u238_bq_kg": 37.0 * ratio,
                    "th232_bq_kg": 40.0 * ratio,
                    "tc_cps": 200.0 * ratio,
                }
            )
        )
    return pd.concat(frames, ignore_index=True)


@pytest.fixture(scope="module")
def surveyed(tmp_path_factory):
    import rasterio
    from rasterio.transform import from_origin

    settings = RadiometricSettings(
        variogram_max_distance_m=400.0,
        variogram_max_records=1500,
        bootstrap_samples=20,
        inversion_quantities=("k_pct",),
        inversion_cell_m=20.0,
        inversion_kernel_radius_m=150.0,
        inversion_folds=2,
        inversion_probe_spacing_cells=4,
        inversion_probe_checks=2,
        inversion_beta0_ratio=10.0,
    )
    records = _with_onboard_values(synthetic_survey({}, seed=2))
    lines, line_id = survey_lines_of(records, settings, 32646)
    records["line_id"] = line_id
    records["block_id"] = records.line_id.map(dict(zip(lines.line_id, lines.block_id, strict=True)))
    report = levelling.level(levelling.crossover_values(records, lines, settings), lines, settings)
    records = levelling.apply(records, report, lines)
    grids = gridding.grid(records, lines, None, settings, report)
    climbs = _climbs(
        [
            (200.0, 300.0, 1.9),
            (400.0, 150.0, 2.1),
            (600.0, 450.0, 1.8),
            (100.0, 100.0, 2.0),
            (300.0, 500.0, 1.7),
            (500.0, 300.0, 2.0),
            (700.0, 100.0, 1.9),
            (250.0, 200.0, 2.2),
        ],
        mu=MU,
        start_ms=1_800_000_000_000.0,
    )
    records = pd.concat([records, climbs], ignore_index=True)
    records["accepted"] = records.accepted.fillna(False).astype(bool)
    # The receiver reads 3 m above the detector, with a metre of noise between readings.
    records["orthometric_height_m"] = (
        1800.0
        + 0.05 * records.x
        + records.clearance_m
        + 3.0
        + np.random.default_rng(7).normal(0.0, 1.0, len(records))
    )
    # Terrain in decimetres with a 0.1 scale, as GEDTM30 stores it.
    folder = tmp_path_factory.mktemp("terrain")
    dem = folder / "dem.tif"
    west, north, cell = -400.0, 1000.0, 10.0
    columns, rows = 160, 140
    xs = west + (np.arange(columns) + 0.5) * cell
    elevation = 1800.0 + 0.05 * xs[None, :] + np.zeros((rows, 1))
    with rasterio.open(
        dem,
        "w",
        driver="GTiff",
        width=columns,
        height=rows,
        count=1,
        dtype="int32",
        crs="EPSG:32646",
        transform=from_origin(west, north, cell, cell),
        nodata=-2147483648,
    ) as dataset:
        dataset.write(np.round(elevation * 10).astype("int32"), 1)
        dataset.scales = (0.1,)
        dataset.offsets = (0.0,)
    result = inversion.invert_survey(
        records,
        grids,
        settings,
        dem_path=dem,
        epsg=32646,
        reference_density=0.95,
        variance_floors={"S01": {"k40_bq_kg": 25.0}},
        levelling=report,
    )
    return result, grids, records, dem


def test_a_survey_inverts_into_published_layers_with_its_checks(surveyed):
    result, grids, _records, _dem = surveyed
    layers = result.layers["k_pct"]
    assert set(layers) == set(inversion.LAYERS)
    x, y = result.frame.centres()
    inside = shapely.contains_xy(grids.coverage.union_all(), x, y)
    assert np.isfinite(layers["estimate"][inside]).mean() > 0.95
    assert not np.isfinite(layers["estimate"][~inside]).any()
    entry = result.report["quantities"]["k_pct"]
    assert entry["inverted"]
    assert 0.9 < entry["terrain_fit"]["misfit_over_target"] < 1.11
    # The climbs were made with the kernel's own law, so the calibration finds it.
    assert result.report["attenuation"]["k_pct"]["mu_per_m"] == pytest.approx(MU, rel=0.15)
    # Ground values sit above the values read at 30 m, by about the kernel's response there.
    ratio = entry["medians_in_reach"]["estimate"] / entry["data"]["median_value_as_flown"]
    assert ratio == pytest.approx(
        1 / entry["kernel"]["flat_relative_response_at_reference"], rel=0.1
    )
    # The synthetic readings scatter beyond counting by more than the declared floor, so none of
    # it is left shared (core/radiometrics/noise).
    assert entry["data"]["consecutive_excess"]["survey"]["pairs"] > 100
    assert entry["data"]["median_relative_floor_sigma"] == 0
    blocks = entry["leave_lines_out"]["blocks"]
    assert blocks and all(
        set(record) >= {"terrain_inversion", "flat_inversion", "stage2_kriging", "passed"}
        for record in blocks.values()
    )
    # The sigmas carry the synthetic survey's flight levels, and are checked at sampled readings.
    assert entry["uncertainty"]["level_basis"].startswith("not levelled, per flight")
    assert np.nanmedian(layers["level_sigma"]) > 0
    inside_layers = {name: values[inside] for name, values in layers.items()}
    assert (
        np.nanmedian(inside_layers["noise_sigma"])
        < np.nanmedian(inside_layers["posterior_sigma"])
        <= np.nanmedian(inside_layers["anomaly_sigma"])
        <= np.nanmedian(inside_layers["total_sigma"])
    )
    coverage = entry["leave_lines_out"]["coverage"]["all"]
    assert coverage["readings"] > 100
    assert 0.5 < coverage["fit_posterior_and_level"]["within_1_sigma"] < 0.9
    spots = entry["take_off_spots"]
    assert set(spots) == {"terrain", "flat_earth", "stage2_before"}
    assert spots["terrain"]["sites"] and spots["terrain"]["climbs"] >= 6
    assert set(result.report["acceptance"]) >= {"leave_lines_out", "take_off_spots"}
    assert all(record["terrain_minus_kriging"]["verdict"] is not None for record in blocks.values())
    assert "shared" in entry["leave_lines_out"]["folds"]


def test_the_inversion_layers_are_written_and_drawn(surveyed, tmp_path):
    import rasterio

    from mining_pipeline.products.radiometric_inversion import (
        inversion_grid_name,
        write_inversion_grids,
        write_inversion_sheets,
    )

    result, grids, _records, dem = surveyed
    tags = {"k_pct": {"quantity": "k_pct", "unit": "%", "values": "relative"}}
    written = write_inversion_grids(tmp_path, "TEST", result, 32646, tags)
    assert len(written) == len(inversion.LAYERS)
    with rasterio.open(tmp_path / inversion_grid_name("TEST", "k_pct", "terrain_effect")) as data:
        assert data.tags()["layer"] == "terrain_effect" and data.tags()["layer_unit"] == "ratio"
    sheets = write_inversion_sheets(
        tmp_path,
        "TEST",
        result,
        boundary=None,
        reach=grids.coverage.union_all(),
        dem_path=dem,
        epsg=32646,
        tags=tags,
        project="Test",
    )
    assert {path.stem.rsplit("_", 1)[-1] for path in sheets} >= {"estimate", "effect", "after"}
    assert all(path.stat().st_size > 10_000 for path in sheets)


def _one_flight(readings=200, *, seed=0):
    """A flight east along y = 0 at 4 m/s over a gentle ridge, readings 3 s and 12 m apart."""

    rng = np.random.default_rng(seed)
    x = 12.0 * np.arange(readings)
    frame = tk.frame_around(x, np.zeros(readings), CELL, 100.0)
    cx, _cy = frame.centres()
    relief = 1800.0 + 20.0 * np.sin(cx / 400.0)
    ground = tk.surface(frame, relief, np.ones(relief.shape, dtype=bool))
    terrain = ground.sample(x, np.zeros(readings))
    # The detector flies a smooth path about 30 m up; the laser sees it with 1.5 m of jitter.
    truth = terrain + 30.0 + 3.0 * np.sin(x / 700.0)
    records = pd.DataFrame(
        {
            "recording": "F1",
            "centre_time_ms": 3000.0 * np.arange(readings),
            "x": x,
            "y": 0.0,
            "along_track_m": x,
            "horizontal_speed_m_s": 4.0,
            "heading_deg": 90.0,
            "spectra_in_window": 3,
            "clearance_m": truth - terrain + rng.normal(0.0, 1.5, readings),
        }
    )
    return records, ground, truth, rng


def test_the_gnss_height_keeps_its_shape_and_takes_its_level_from_terrain_and_laser():
    records, ground, truth, rng = _one_flight()
    x = records.x.to_numpy()
    # The receiver reads 4 m high, drifts by 6 m over the flight, has 0.2 m of noise and one
    # spike.
    gnss = truth + 4.0 + 6.0 * x / x.max() + rng.normal(0.0, 0.2, len(x))
    gnss[50] += 80.0
    records["orthometric_height_m"] = gnss
    settings = RadiometricSettings(inversion_detector_height="gnss")

    heights = inversion_readings.detector_elevation(records, ground, settings, records.index)

    inner = slice(10, -10)
    error = heights.elevation.to_numpy() - truth
    laser_error = ground.sample(x, records.y.to_numpy()) + records.clearance_m.to_numpy() - truth
    # The drift and the receiver's offset are taken out over the footprint, and the laser's
    # jitter averaged over its nine readings (to about a third); the spike is screened and the
    # track mean stands in for it.
    rms = float(np.sqrt(np.mean(error[inner] ** 2)))
    assert rms < 0.7 and rms < 0.45 * float(np.sqrt(np.mean(laser_error[inner] ** 2)))
    assert heights.report["gnss"]["screened_spikes"] == 1
    assert heights.report["gnss"]["track_mean_stand_ins"] == 1
    track = inversion_readings.detector_elevation(
        records, ground, RadiometricSettings(inversion_detector_height="track_mean"), records.index
    )
    assert track.report["model"] == "track_mean" and "gnss" not in track.report
    with pytest.raises(ValueError, match="GNSS heights"):
        inversion_readings.detector_elevation(
            records.drop(columns="orthometric_height_m"), ground, settings, records.index
        )


def test_a_reading_is_taken_at_its_three_spectra_along_the_track():
    records, ground, truth, _rng = _one_flight(20)
    elevation = pd.Series(truth, index=records.index)
    readings = records.iloc[[5, 6]].assign(heading_deg=[90.0, 0.0])

    x, y, z = inversion_readings.track_positions(readings, records, elevation)

    # At 4 m/s the spectra one second either side of the centre sit 4 m along the heading.
    assert x[0] == pytest.approx(records.x.iloc[5] + np.array([-4.0, 0.0, 4.0]))
    assert y[0] == pytest.approx(np.zeros(3))
    assert y[1] == pytest.approx(np.array([-4.0, 0.0, 4.0]))
    # The elevation is the record's own at the centre and interpolated in time either side.
    assert z[0, 1] == pytest.approx(truth[5])
    assert z[0, 2] == pytest.approx(truth[5] + (truth[6] - truth[5]) / 3)


def test_a_reading_of_several_positions_is_the_mean_of_their_rows():
    frame = tk.frame_around(np.array([0.0]), np.array([0.0]), CELL, 240.0)
    cx, cy = frame.centres()
    # A ridge across the track, so some cells hide from one position and not another.
    relief = 40.0 * np.exp(-(((cx - 60.0) / 30.0) ** 2))
    ground = tk.surface(frame, relief, np.ones(relief.shape, dtype=bool))
    x, y = np.array([[-40.0, 0.0, 40.0]]), np.zeros((1, 3))
    z = ground.sample(x, y) + 25.0

    def kernel(*position):
        return tk.kernel(ground, *position, mu_per_m=MU, radius_m=200.0, calibration_height_m=0.8)

    together = kernel(x, y, z)
    apart = kernel(x.ravel(), y.ravel(), z.ravel())

    mean = np.asarray(apart.matrices[0].mean(axis=0)).ravel()
    assert np.asarray(together.matrices[0].todense()).ravel() == pytest.approx(mean, abs=1e-15)
    # Cells within the radius of any position are in the row: more than any one position sees.
    assert together.matrices[0].nnz > max(np.diff(apart.matrices[0].indptr))
    assert 0 < together.hidden_share == pytest.approx(apart.hidden_share)


def test_kernel_matrices_are_sparse_rows_of_cells_within_the_radius():
    x, y = np.array([0.0, 50.0]), np.array([0.0, 0.0])
    level = _flat(x, y)
    matrix = tk.kernel(
        level,
        x,
        y,
        np.full(2, CLEARANCE),
        mu_per_m=[MU, 2 * MU],
        radius_m=RADIUS,
        calibration_height_m=0.8,
        occlusion=False,
    ).matrices
    assert len(matrix) == 2 and all(sparse.isspmatrix_csr(item) for item in matrix)
    assert matrix[0].nnz == matrix[1].nnz
    # More attenuation, less flux at 30 m, relative to the calibration height.
    assert matrix[1].sum() < matrix[0].sum()


def test_the_workflow_needs_the_terrain_to_invert_and_tags_eu_as_context(tmp_path):
    from types import SimpleNamespace

    from mining_pipeline.engine.workflows import radiometrics as workflow

    with pytest.raises(ValueError, match="registered ground terrain"):
        workflow._invert(
            tmp_path,
            "TEST",
            pd.DataFrame(),
            SimpleNamespace(layers={"k_pct": {}}),
            RadiometricSettings(terrain_inversion=True),
            processed=None,
            variance_floors={},
            boundary=None,
            dem_path=None,
            target_epsg=32646,
            grid_tags={},
            project="Test",
        )
    report = {
        "quantities": {
            "eu_ppm": {
                "inverted": True,
                "unit": "ppm",
                "terrain_fit": {"beta": 1.0, "misfit_over_target": 1.0},
            },
            "k_pct": {"inverted": False},
        },
        "attenuation": {"eu_ppm": {"mu_per_m": 0.003}},
    }
    tags = workflow._inversion_tags(
        report, RadiometricSettings(), {"eu_ppm": {"qualifier": "radon-uncorrected; context only"}}
    )
    assert set(tags) == {"eu_ppm"}
    assert tags["eu_ppm"]["qualifier"] == "radon-uncorrected; context only"
    assert "relative" in tags["eu_ppm"]["values"]


def _grids(frame=None, layers=None, blocks=None):
    """Stage 2 grids holding only what a test reads."""

    import geopandas as gpd

    from mining_pipeline.core.radiometrics.gridding import Frame, Grids

    return Grids(
        frame or Frame(0.0, 0.0, 20.0, 0, 0),
        layers or {},
        gpd.GeoDataFrame(geometry=[], crs=32646),  # ty: ignore[no-matching-overload]
        np.empty((0, 0), dtype=object),
        blocks or {},
    )


def _lines_frame(lines=4, readings=120, *, seed=0):
    """Readings 3 s and 12 m apart on east-west lines 40 m apart, one flight a line."""

    rng = np.random.default_rng(seed)
    index = np.arange(readings)
    frames = []
    for line in range(lines):
        frames.append(
            pd.DataFrame(
                {
                    "recording": f"F{line}",
                    "segment": "S01",
                    "line_id": f"L{line}",
                    "block_id": "B1",
                    "accepted": True,
                    "x": index * 12.0,
                    "y": line * 40.0,
                    "centre_time_ms": 1e7 * line + 3000.0 * index,
                }
            )
        )
    frame = pd.concat(frames, ignore_index=True)
    return frame, rng


def test_readings_are_as_flown_with_the_flight_gain_and_the_noise_model():
    from mining_pipeline.core.radiometrics import noise

    frame, rng = _lines_frame()
    ground = 40.0 + 4.0 * np.sin(frame.x / 300.0)
    frame["th232_bq_kg"] = ground + 6.0 * rng.standard_normal(len(frame))
    frame["th232_sigma_bq_kg"] = 6.0
    frame["level_offset_eth"] = np.where(frame.recording == "F1", 0.05, np.nan)
    frame["u238_bq_kg"] = 30.0 + 5.0 * rng.standard_normal(len(frame))
    frame["u238_sigma_bq_kg"] = 5.0
    frame["level_offset_eu"] = np.nan
    floors = {"S01": {"th232_bq_kg": 9.0, "u238_bq_kg": 4.0}}
    settings = RadiometricSettings()

    eth = inversion_readings.readings(frame, "eth_ppm", settings, floors)
    gain = np.where(frame.recording == "F1", np.exp(0.05), 1.0)
    assert eth.observed == pytest.approx(frame.th232_bq_kg / 4.06 * gain)
    counting = np.sqrt(36.0 - 9.0) / 4.06 * gain
    assert eth.counting == pytest.approx(counting)
    excess = noise.consecutive_excess(
        frame.line_id, frame.centre_time_ms, eth.observed, counting, blocks=frame.block_id
    )
    assert eth.sigma == pytest.approx(np.sqrt(counting**2 + excess.variance))
    assert eth.floor == pytest.approx(noise.shared_floor(3.0 / 4.06 * gain, excess.variance))
    eu = inversion_readings.readings(frame, "eu_ppm", settings, floors)
    # eU's offsets are additive and never applied.
    assert eu.observed == pytest.approx(frame.u238_bq_kg / 12.35)


def test_the_kriging_rescore_divides_by_each_reading_height_factor():
    from mining_pipeline.core import geostatistics
    from mining_pipeline.core.radiometrics import gridding

    frame, rng = _lines_frame(lines=6, readings=60)
    normalised = 1.5 + 0.2 * np.sin(frame.x / 150.0) + 0.05 * rng.standard_normal(len(frame))
    frame["k_pct_levelled"] = normalised
    frame["k_pct_levelled_sigma_counting"] = 0.05
    frame["k_pct_levelled_sigma_counting_floor"] = 0.0
    frame["k40_height_factor"] = rng.uniform(0.7, 1.3, len(frame))
    model = {"sill": 0.02, "range_m": 400.0, "nugget": 0.0}
    grids = _grids(blocks={"B1": {"gridded": True, "quantities": {"k_pct": {"model": model}}}})
    folds = inversion_fit.line_folds(frame.line_id.to_numpy(), 3, seed=0)
    flown = normalised / frame.k40_height_factor.to_numpy()
    data = inversion_readings.Readings(
        frame, flown, np.full(len(frame), 0.05), np.full(len(frame), 0.05), np.zeros(len(frame))
    )

    predicted = inversion_checks.kriging_held_out(data, "k_pct", folds, grids)

    errors = gridding.block_errors(frame, "k_pct_levelled")
    direct = geostatistics.cross_validate(
        frame[["x", "y"]].to_numpy(),
        normalised,
        geostatistics.CovarianceModel("spherical", 0.02, 400.0, 0.0),
        groups=folds,
        error_variance=errors.random_variance,
    ).predicted.to_numpy()
    assert predicted == pytest.approx(direct / frame.k40_height_factor.to_numpy())


def test_a_site_is_judged_against_the_climbs_at_the_other_sites():
    level = _flat(np.array([0.0, 100.0]), np.array([0.0, 100.0]))
    estimate = np.full(level.active.shape, 2.0)
    sigma = np.full(level.active.shape, 0.1)
    spots = pd.DataFrame(
        {
            "site": [1, 2, 3],
            "x": [20.0, 50.0, 80.0],
            "y": [20.0, 50.0, 80.0],
            "visits": [2, 1, 3],
            # Pads read 14% above their surroundings on the climbs: the first is typical, the
            # second 40% beyond that, the third 5% below its surroundings.
            "value": [2.0 * 1.14, 2.0 * 1.14 * 1.4, 2.0 * 0.95],
            "sigma": [0.01, 0.01, 0.01],
            "visit_positions": [[[20.0, 20.0], [22.0, 21.0]], [[50.0, 50.0]], [[80.0, 80.0]]],
        }
    )
    # Eight climbs at pads far from the sites, and two over the second site's own pad, which
    # read the pad 40% above its surroundings: left out, the second site is judged by the rest.
    spread = np.array([-0.1, -0.05, 0.0, 0.05, 0.1, -0.08, 0.08, 0.0])
    pads = [
        {"x": 400.0 + 30 * k, "y": 400.0, "ln_surroundings_over_pad": -math.log(1.14) + value}
        for k, value in enumerate(spread)
    ] + [
        {"x": 50.0, "y": 52.0, "ln_surroundings_over_pad": -math.log(1.14 * 1.4)},
        {"x": 51.0, "y": 49.0, "ln_surroundings_over_pad": -math.log(1.14 * 1.4)},
    ]

    result = inversion_checks.compare_spots(spots, level, estimate, sigma, level.active, pads)

    assert [site["other_climbs"] for site in result["sites"]] == [10, 8, 10]
    assert [site["agrees"] for site in result["sites"]] == [True, False, True]
    assert result["judged"] == 3 and result["agreeing"] == 2 and result["passed"] is False
    # Without a sigma of its own (the flat-earth and Stage 2 surfaces) the band is the climbs'.
    bare = inversion_checks.compare_spots(spots, level, estimate, None, level.active, pads)
    assert bare["sites"][0]["allowed_ln"] < result["sites"][0]["allowed_ln"]
    too_few = inversion_checks.compare_spots(spots, level, estimate, sigma, level.active, pads[:4])
    assert too_few["passed"] is None


def test_take_off_sites_have_a_capped_diameter_and_the_flight_level():
    rows = []
    # Spots 10 m apart in a chain: single linkage would join all three into one site.
    for number, (x, offset) in enumerate(((0.0, 0.05), (10.0, 0.05), (20.0, np.nan))):
        rows.append(
            pd.DataFrame(
                {
                    "recording": f"R{number}",
                    "segment": "S01",
                    "centre_time_ms": 3000.0 * np.arange(4),
                    "x": x,
                    "y": 0.0,
                    "clearance_m": 0.3,
                    "th232_bq_kg": 40.6,
                    "th232_sigma_bq_kg": 4.06,
                    "level_offset_eth": offset,
                }
            )
        )
    records = pd.concat(rows, ignore_index=True)

    sites = inversion_checks.take_off_spots(records, "eth_ppm", RadiometricSettings(), None)

    assert sorted(sites.visits) == [1, 2]
    joined = sites[sites.visits == 2].iloc[0]
    # The pads take their flight's level factor, as the airborne readings do.
    assert joined.value == pytest.approx(10.0 * math.exp(0.05))
    assert sites[sites.visits == 1].iloc[0].value == pytest.approx(10.0)
    assert len(joined.visit_positions) == 2


def test_the_pass_rule_resamples_lines_and_says_when_it_cannot_tell():
    rng = np.random.default_rng(0)
    lines = np.repeat(np.arange(40), 50)
    observed = 10.0 + rng.normal(0, 1, len(lines))
    near = observed + rng.normal(0, 1.0, len(lines))
    far = observed + rng.normal(0, 1.5, len(lines))
    twin = observed + rng.normal(0, 1.0, len(lines))

    def verdict(first, second):
        return inversion_checks.paired_bootstrap(
            observed, first, second, lines, samples=200, seed=0
        )

    better = verdict(near, far)
    assert better["verdict"] == "better" and better["interval_90"][1] < 0
    assert better["difference_pct_of_mean"] == pytest.approx(-5.0, abs=1.0)
    assert verdict(far, near)["verdict"] == "worse"
    assert verdict(near, twin)["verdict"] == "indistinguishable"
    assert better["lines"] == 40


def test_the_pass_rule_keeps_its_sign_below_a_negative_mean_and_names_an_unresolved_difference():
    """RAD-03: the difference is scaled by the size of the readings' mean, so readings with a
    negative mean do not turn a worse fit into a better one; an interval across zero is
    unresolved, not shown no worse; with no draws nothing is tested."""

    rng = np.random.default_rng(0)
    lines = np.repeat(np.arange(40), 50)
    observed = -10.0 + rng.normal(0, 1, len(lines))
    near = observed + rng.normal(0, 1.0, len(lines))
    far = observed + rng.normal(0, 1.5, len(lines))
    twin = observed + rng.normal(0, 1.0, len(lines))

    def compared(first, second, **kwargs):
        return inversion_checks.paired_bootstrap(
            observed, first, second, lines, samples=200, seed=0, **kwargs
        )

    worse = compared(far, near)
    assert worse["verdict"] == "worse" and worse["outcome"] == "worse"
    assert worse["difference_pct_of_mean"] == pytest.approx(5.0, abs=1.0)
    assert compared(near, far)["outcome"] == "better"
    tied = compared(twin, near)
    assert tied["verdict"] == "indistinguishable" and tied["outcome"] == "unresolved"
    assert tied["non_inferiority_margin_pct"] is None and tied["non_inferiority_shown"] is None
    # Four operational states, none of them merged into another: shown better passes, shown
    # worse fails, and an unresolved or untested block is neither passed nor failed (review of
    # 16 December 2026: without a margin an unresolved block had been recorded as passed).
    assert inversion_checks.block_passed(worse) is False
    assert inversion_checks.block_passed(compared(near, far)) is True
    assert inversion_checks.block_passed(tied) is None
    untested = inversion_checks.paired_bootstrap(observed, near, twin, lines, samples=0, seed=0)
    assert untested["outcome"] == "not_tested" and untested["verdict"] is None
    assert inversion_checks.block_passed(untested) is None
    assert "neither passes nor fails" in inversion_checks.leave_lines_out_rule(None)
    assert "neither passes nor fails" in inversion_checks.leave_lines_out_rule(0.3)

    # A non-inferiority margin, off unless a specification names one, passes a block only where
    # the interval's upper end lies below it.
    wide = compared(twin, near, margin_pct=10.0)
    assert wide["outcome"] == "within_margin" and wide["non_inferiority_shown"] is True
    assert inversion_checks.block_passed(wide) is True
    narrow = compared(twin, near, margin_pct=0.3)
    assert narrow["outcome"] == "unresolved" and narrow["non_inferiority_shown"] is False
    assert inversion_checks.block_passed(narrow) is None
    assert compared(near, far, margin_pct=0.3)["outcome"] == "better"

    scores = inversion_checks.held_out_scores(
        observed, far, np.ones(len(lines)), np.ones(len(lines))
    )
    assert scores["rms_error_relative_to_mean"] == pytest.approx(1.5 / 10.0, rel=0.1)


def test_readings_inside_another_block_reach_are_counted():
    import geopandas as gpd
    from shapely.geometry import box

    frame = pd.DataFrame(
        {"x": [5.0, 15.0, 25.0, 15.0], "y": 5.0, "block_id": ["B1", "B1", "B2", "B2"]}
    )
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["B1", "B2"]}, geometry=[box(0, 0, 20, 10), box(10, 0, 30, 10)]
    )

    overlap = inversion_checks.block_overlap(frame, coverage)

    assert overlap == {
        "B1": {"readings": 2, "inside_reach_of": {"B2": 1}},
        "B2": {"readings": 2, "inside_reach_of": {"B1": 1}},
    }


def test_the_before_layer_samples_the_stage2_cell_under_each_inversion_cell():
    from mining_pipeline.core.radiometrics.gridding import Frame

    stage2 = Frame(0.0, 100.0, 20.0, 5, 5)
    estimate = np.arange(25, dtype=float).reshape(5, 5)
    grids = _grids(stage2, {"k_pct": {"estimate": estimate}})
    target = Frame(0.0, 100.0, 15.0, 6, 6)
    sampled = inversion._stage2_on(grids, "k_pct", target)
    # Inversion cell centres at 7.5, 22.5, ... 82.5 m fall in Stage 2 cells 0, 1, 1, 2, 3, 4.
    holding = np.array([0, 1, 1, 2, 3, 4])
    assert sampled == pytest.approx(estimate[np.ix_(holding, holding)])
    assert np.isnan(inversion._stage2_on(grids, "eth_ppm", target)).all()


def test_the_coarse_basis_sums_to_one_and_holds_every_plane():
    x, y = _grid_survey(150.0, 40.0)
    level = _flat(x, y)
    basis = inversion_uncertainty.coarse_basis(level, 6)
    assert np.asarray(basis.sum(axis=1)).ravel() == pytest.approx(np.ones(level.cells))
    rows, columns = np.nonzero(level.active)
    plane = np.empty(level.cells)
    plane[level.number[rows, columns]] = 3.0 + 0.2 * rows - 0.7 * columns
    weights, *_ = np.linalg.lstsq(basis.toarray(), plane, rcond=None)
    assert basis @ weights == pytest.approx(plane, abs=1e-8)
