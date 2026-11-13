"""A fit that cannot reach its misfit target takes its trade-off at the corner of its L-curve,
instead of halving it until the model is held by the data alone; and a section's chargeable
threshold leaves out the cells held at the chargeability ceiling."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip import section_products
from mining_pipeline.core.ip.contracts import InversionSettings
from mining_pipeline.core.ip.solvers import l_curve_corner


def test_the_corner_is_where_the_misfit_stops_paying_for_the_model():
    """Halving the trade-off first buys a large drop in misfit for little model norm, then
    little misfit for a large model norm; the corner lies at the turn."""

    k = np.arange(12)
    betas = list(1.0 / 2.0**k)
    phi_d = list(np.where(k < 6, 10_000.0 / 3.0**k, 10_000.0 / 3.0**6 * 0.95 ** (k - 6)))
    phi_m = list(np.where(k < 6, 10.0 * 1.1**k, 10.0 * 1.1**6 * 3.0 ** (k - 6)))
    corner = l_curve_corner(betas, phi_d, phi_m)
    assert corner is not None
    index, beta = corner
    assert index == 6 and beta == pytest.approx(1.0 / 64.0)
    assert l_curve_corner(betas[:2], phi_d[:2], phi_m[:2]) is None
    # Iterations without a usable misfit or model norm are left out, not taken as the corner.
    assert l_curve_corner([1.0, 0.5, 0.25], [10.0, 0.0, 5.0], [1.0, 2.0, 3.0]) is None


def test_only_a_fit_on_the_flat_arm_takes_the_corner():
    """A fit whose misfit still falls as fast as its model grows was cut short and keeps its
    model; one whose misfit no longer falls cannot reach its target."""

    from mining_pipeline.core.ip.solvers import l_curve_flat

    still_falling = ([400.0, 200.0, 100.0, 50.0], [1.0, 1.5, 2.2, 3.3])
    flat = ([120.0, 119.0, 118.5, 118.2], [1.0, 3.0, 9.0, 27.0])
    assert not l_curve_flat(*still_falling)
    assert l_curve_flat(*flat)
    assert not l_curve_flat([120.0, 119.0], [1.0, 3.0])


def test_a_path_that_has_yet_to_fall_has_turned_no_corner():
    """A trade-off still too large for the data to move the model gives a flat path as well:
    the model norm grows from nothing while the misfit has yet to fall. Only a path that fell
    and then went flat has passed its corner."""

    from mining_pipeline.core.ip.solvers import l_curve_flat, l_curve_turned

    not_yet = ([1000.0, 999.0, 998.0, 996.0, 993.0], [1e-6, 4e-6, 1.6e-5, 6.4e-5, 2.6e-4])
    turned = (
        [1000.0, 300.0, 90.0, 30.0, 12.0, 11.5, 11.3, 11.2, 11.15],
        [1.0, 1.3, 1.7, 2.2, 2.9, 9.0, 27.0, 81.0, 243.0],
    )
    assert l_curve_flat(*not_yet) and not l_curve_turned(*not_yet)
    assert l_curve_flat(*turned) and l_curve_turned(*turned)


def test_the_corner_ignores_iterates_that_coincide_and_the_turn_out_of_a_stalled_start():
    """Once the trade-off no longer holds the model, successive iterates coincide, and three
    nearly coincident points have an unbounded curvature; and a path leaving a trade-off too
    large to move its model turns the other way. Neither is the corner."""

    betas = [1.0 / 2.0**k for k in range(12)]
    phi_d = [1000.0, 999.0, 300.0, 90.0, 30.0, 12.0, 11.5, 11.3, 11.3001, 11.3002, 11.3003, 11.2]
    phi_m = [1e-4, 1.0, 1.3, 1.7, 2.2, 2.9, 9.0, 27.0, 27.0001, 27.0002, 27.0003, 81.0]
    corner = l_curve_corner(betas, phi_d, phi_m)
    assert corner is not None
    index, beta = corner
    assert index == 5 and beta == pytest.approx(betas[5])


def test_a_fit_that_cannot_reach_its_target_takes_the_corner(tmp_path):
    """Readings given far less uncertainty than their noise cannot be fitted to it; the fit is
    then made at its L-curve corner, a trade-off well above where the halving ended, and its
    record says why."""

    import geopandas as gpd
    from shapely.geometry import LineString, Point

    from mining_pipeline.core.ip import workflow
    from tests.test_ip_inversion import EPSG, _synthetic_line

    folder, xe, ze, _topo = _synthetic_line(tmp_path)
    stations = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "line_id": "T1",
            "station_m": xe,
            "easting": 600_000.0 + xe,
            "northing": 5_000_000.0 + 0.0 * xe,
            "elevation_m": ze,
        },
        geometry=[Point(600_000.0 + x, 5_000_000.0) for x in xe],
        crs=f"EPSG:{EPSG}",
    )
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["T1"], "electrode_spacing_m": [25.0], "source_folder": [str(folder)]},
        geometry=[LineString([(600_000.0, 5_000_000.0), (600_400.0, 5_000_000.0)])],
        crs=f"EPSG:{EPSG}",
    )
    support = type("Support", (), {"lines": lines, "stations": stations})()
    out = tmp_path / "deliverables"
    out.mkdir()
    settings = InversionSettings(
        padding_m=400.0, max_iterations=20, min_depth_m=120.0, doi=False,
        dc_relative_error=0.0005, dc_noise_floor_fraction=0.0001,
    )  # fmt: skip
    result = workflow.invert_delivered_lines(
        support, out, data_prefix="XV_Test", target_epsg=EPSG, settings=settings
    )
    assert result is not None
    dc = result.lines[0].metadata["dc"]
    trade_off = dc["trade_off"]
    assert trade_off["rule"] == "l_curve_corner"
    assert "stopped falling above its target after 20 cooling iterations" in trade_off["reason"]
    cooled = trade_off["cooled"]["beta"]
    assert len(cooled) == 20 and trade_off["corner_iteration"] < 19
    assert trade_off["beta"] > min(cooled)
    assert dc["beta"] == pytest.approx(trade_off["beta"])
    assert dc["status"] != "FIT_TARGET_REACHED"


def test_a_sections_threshold_leaves_out_the_cells_held_at_the_ceiling():
    cells = pd.DataFrame(
        {
            "chargeability_mv_v": [500.0, 500.0, 500.0, 10.0, 12.0, 11.0],
            "cell_m": 25.0,
            "doi_index": 0.1,
        }
    )
    settings = InversionSettings(chargeable_min_mv_v=8.0)
    threshold = section_products.chargeable_threshold(cells, settings)
    # Nine tenths of the area of the three cells left lie at or below the highest of them.
    assert threshold == pytest.approx(12.0)
