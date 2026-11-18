"""The mineralisation's plane from measured veins, its alpha95, and the crossing weights it sets."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling import measured_plane as mp
from mining_pipeline.core.geology import orientation_statistics as stats
from tests.test_realisation_planning import _search_slab, _slab_model


def _attitudes(rows, kind="vein"):
    return pd.DataFrame(
        [
            {"measurement_id": f"M{n}", "type": kind, "dip_direction_deg": d, "dip_deg": dip,
             "easting": 100.0 * n, "northing": 0.0}
            for n, (d, dip) in enumerate(rows, start=1)
        ]
    )  # fmt: skip


def test_the_vein_fisher_mean_and_alpha95_on_known_data():
    # Three veins dipping 10 degrees towards 000, 120 and 240: their poles lie 10 degrees from
    # the vertical, evenly round it, so the mean plane is flat and R = 3 cos 10.
    measured = pd.concat(
        [_attitudes([(0.0, 10.0), (120.0, 10.0), (240.0, 10.0)]), _attitudes([(0, 80)], "fault")]
    )
    found = mp.measured_plane(measured, types=["vein"])
    n, r = 3, 3.0 * math.cos(math.radians(10.0))
    k = (n - 1) / (n - r)
    alpha95 = math.degrees(math.acos(1.0 - (n - r) / r * (20.0 ** (1.0 / (n - 1)) - 1.0)))
    assert found["count"] == 3 and found["measurements"] == ["M1", "M2", "M3"]
    assert found["dip_deg"] == pytest.approx(0.0, abs=1e-3)
    assert found["kappa"] == pytest.approx(k, rel=1e-3)
    assert found["alpha95_deg"] == pytest.approx(alpha95, abs=1e-3)
    assert alpha95 == pytest.approx(18.83, abs=0.01)
    assert found["spread_deg_median"] == pytest.approx(10.0, abs=0.01)


def test_a_tilted_vein_set_gives_its_mean_plane():
    # Planes scattered evenly 15 degrees about a plane dipping 40 towards 035.
    mean = stats.pole_vectors([35.0], [40.0])[0]
    first = np.cross(mean, [0.0, 0.0, 1.0])
    first /= np.linalg.norm(first)
    second = np.cross(mean, first)
    rows = []
    for turn in np.radians(np.arange(0.0, 360.0, 45.0)):
        pole = math.cos(math.radians(15.0)) * mean + math.sin(math.radians(15.0)) * (
            math.cos(turn) * first + math.sin(turn) * second
        )
        rows.append(stats.plane_from_pole(pole))
    found = mp.measured_plane(_attitudes(rows), types=["vein"])
    assert (found["dip_azimuth_deg"], found["dip_deg"]) == pytest.approx((35.0, 40.0), abs=0.01)
    assert found["spread_deg_median"] == pytest.approx(15.0, abs=0.01)
    # The poles cluster evenly about the mean: Woodcock's K says a cluster, not a girdle.
    assert found["woodcock_k"] > 1.0 or math.isinf(found["woodcock_k"])


def test_only_the_attitudes_inside_the_grid_count():
    measured = _attitudes([(0.0, 10.0), (120.0, 10.0), (240.0, 10.0), (90.0, 80.0)])
    found = mp.measured_plane(measured, types=["vein"], extent=(50.0, -10.0, 350.0, 10.0))
    assert found["measurements"] == ["M1", "M2", "M3"]
    with pytest.raises(ValueError, match="two or more"):
        mp.measured_plane(measured, types=["vein"], extent=(350.0, -10.0, 450.0, 10.0))


def test_drawn_planes_hold_alpha95_of_their_cone():
    declared = {"dip_azimuth_deg": 35.0, "dip_deg": 45.0, "alpha95_deg": 30.0}
    drawn = mp.plane_draws(declared, 20_000, seed=3)
    assert drawn is not None and (drawn[:, 2] >= 0).all()
    normal = stats.pole_vectors([35.0], [45.0])[0]
    normal = normal if normal[2] >= 0 else -normal
    angles = np.degrees(np.arccos(np.clip(drawn @ normal, -1.0, 1.0)))
    assert (angles <= 30.0).mean() == pytest.approx(0.95, abs=0.01)
    # No alpha95, or draws turned off, is one fixed plane.
    assert mp.plane_draws({"dip_azimuth_deg": 0.0, "dip_deg": 10.0}, 10) is None
    assert mp.plane_draws({**declared, "draws": False}, 10) is None


def test_a_measured_plane_is_resolved_with_its_record_and_basis():
    measured = _attitudes([(0.0, 10.0), (120.0, 10.0), (240.0, 10.0)])
    plane = {"measured": {"types": ["vein"]}, "basis": "Owner's choice.", "regions": ["TV01"]}
    resolved = mp.declared_plane(plane, measured=measured, extent=None)
    assert resolved is not None
    assert resolved["regions"] == ["TV01"] and resolved["draws"] is True
    assert resolved["basis"].startswith("Fisher (1953) mean of 3 measured vein attitudes")
    assert resolved["basis"].endswith("Owner's choice.")
    as_numbers = {"dip_azimuth_deg": 10.0, "dip_deg": 20.0, "basis": "map"}
    assert mp.declared_plane(as_numbers, measured=None, extent=None) == as_numbers
    with pytest.raises(ValueError, match="geology.structures"):
        mp.declared_plane(plane, measured=None, extent=None)


def test_the_crossing_weight_prefers_a_hole_crossing_the_declared_plane_at_a_high_angle():
    from mining_pipeline.core.drilling.planning import region_geometry
    from mining_pipeline.core.interpretation.target_model import target_regions

    model = _slab_model()
    regions, _ = target_regions(model, persistence_threshold=0.5, minimum_cells=4)
    # The slab dips 45 east; the declared plane is the same, measured with a 15-degree alpha95.
    declared = {"dip_azimuth_deg": 90.0, "dip_deg": 45.0, "alpha95_deg": 15.0, "basis": "veins"}
    region = dict(
        regions[0], geometry=region_geometry(model, "TV01", regions[0]["cells"], declared=declared)
    )
    geometry = region["geometry"]
    assert geometry.plane_draws is not None and geometry.plane_draws.shape == (model.count, 3)
    # The drawn planes spread about the declared one by their cone.
    assert 3.0 < geometry.plane_spread_deg_p50 < 15.0
    _, plain, _ = _search_slab(model, region)
    _, crossing, _ = _search_slab(model, region, crossing_weights=(0.5, 1.0, 2.0))
    assert plain.crossing_angle_deg.iloc[0] < 45.0
    best = crossing.iloc[0]
    assert best["crossing_angle_deg"] > 70.0
    # Its angle varies with the drawn planes; a hole down the plane would not cross it.
    assert best["crossing_angle_deg_p10"] < best["crossing_angle_deg_p90"]
    assert 0.0 < best["crossing_penalty"] < plain.crossing_penalty.iloc[0]
