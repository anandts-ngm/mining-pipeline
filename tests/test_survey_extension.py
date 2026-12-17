"""Open survey edges, the extension margin, extension lines and a survey's own throughput, on
synthetic grids, footprints and flights with known answers."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest
from rasterio.transform import from_origin
from shapely.geometry import LineString, Polygon, box

from mining_pipeline.core import survey_lines
from mining_pipeline.core.magnetics import survey_extension as se


def _vertical_dipole_bz(x, z):
    return (2.0 * z**2 - x**2) / (x**2 + z**2) ** 2.5


def test_margin_is_where_a_vertical_dipoles_vertical_field_changes_sign():
    for depth in (5.0, 30.0, 84.0, 250.0):
        margin = se.extension_margin_m(depth)
        assert margin == pytest.approx(math.sqrt(2.0) * depth)
        assert _vertical_dipole_bz(0.999 * margin, depth) > 0
        assert _vertical_dipole_bz(1.001 * margin, depth) < 0
        # Beyond the margin the tail stays under 2 % of the peak: the lobe a source leaves has closed.
        tail = np.abs(_vertical_dipole_bz(np.linspace(margin, 20 * depth, 2000), depth))
        assert tail.max() < 0.02 * _vertical_dipole_bz(0.0, depth)


def test_margin_refuses_a_negative_or_missing_depth():
    for bad in (-1.0, math.nan, math.inf):
        with pytest.raises(ValueError):
            se.extension_margin_m(bad)
    assert se.extension_margin_m(0.0) == 0.0


def _cells(target, xs, ys, depth=20.0, cell=25.0):
    return pd.DataFrame(
        {
            "target": target,
            "easting": np.asarray(xs, float),
            "northing": np.asarray(ys, float),
            "depth_m": depth,
            "cell_m": cell,
        }
    )


def test_a_body_at_the_east_edge_is_open_eastward_and_a_centred_body_is_closed():
    footprint = box(0, 0, 1000, 1000)
    east = _cells("east", [962.5, 987.5, 962.5, 987.5], [487.5, 487.5, 512.5, 512.5], depth=40.0)
    centre = _cells("centre", [487.5, 512.5], [500.0, 500.0])
    found = {b.target: b for b in se.open_bodies(pd.concat([east, centre]), footprint)}

    # Only the outer column (centres 12.5 m from the edge) lies within one cell width of it; the
    # inner column, 37.5 m in, is closed off by the outer one.
    assert found["east"].is_open and found["east"].edge_cells == 2
    assert found["east"].edge_share == pytest.approx(0.5)
    assert found["east"].outward_bearing_deg == pytest.approx(90.0, abs=1e-6)
    assert found["east"].edge_top_m == pytest.approx(27.5)
    assert found["east"].edge_base_m == pytest.approx(52.5)
    # The boundary within 25 m of the two edge cells: from 487.5 - sqrt(25^2 - 12.5^2) to
    # 512.5 + sqrt(25^2 - 12.5^2).
    assert found["east"].edge_length_m == pytest.approx(
        25.0 + 2 * math.sqrt(25**2 - 12.5**2), abs=1.0
    )
    assert not found["centre"].is_open
    assert found["centre"].outward_bearing_deg is None and found["centre"].edge_share == 0.0


def test_a_body_on_two_edges_opens_towards_both():
    # One cell nearest the east edge and one nearest the south edge, equally far from each.
    footprint = box(0, 0, 1000, 1000)
    corner = _cells("corner", [987.5, 900.0], [100.0, 12.5])
    (body,) = se.open_bodies(corner, footprint)
    assert body.is_open and body.edge_cells == 2
    assert body.outward_bearing_deg == pytest.approx(135.0, abs=1e-6)


def test_open_bodies_needs_cell_widths_and_a_polygon():
    cells = _cells("x", [10.0], [10.0]).drop(columns="cell_m")
    with pytest.raises(ValueError, match="cell_m"):
        se.open_bodies(cells, box(0, 0, 100, 100))
    (body,) = se.open_bodies(cells, box(0, 0, 100, 100), cell_m=25.0)
    assert body.is_open
    with pytest.raises(ValueError):
        se.open_bodies(_cells("x", [10.0], [10.0]), LineString([(0, 0), (1, 1)]))


def _grid(values_of, size=1000.0, cell=10.0):
    n = int(size / cell)
    centres = (np.arange(n) + 0.5) * cell
    x, y = np.meshgrid(centres, size - centres)
    return values_of(x, y), from_origin(0.0, size, cell, cell)


def test_a_grid_rising_east_opens_only_the_east_edge():
    values, transform = _grid(lambda x, y: x / 10.0)
    coverage = box(0, 0, 1000, 1000)
    profile = se.edge_profile(values, transform, coverage, step_m=10.0, inward_m=100.0)
    is_open = (profile.edge_value >= 50.0) & profile.rising
    stretches = se.open_stretches(profile, is_open, step_m=10.0)

    assert len(stretches) == 1
    row = stretches.iloc[0]
    assert row.outward_bearing_deg == pytest.approx(90.0, abs=1.0)
    assert row.length_m == pytest.approx(1000.0, abs=20.0)
    assert row.start_easting == pytest.approx(1000.0) and row.end_easting == pytest.approx(1000.0)
    # Every point on the north and south edges faces outward, none of them is rising.
    north = profile[np.isclose(profile.northing, 1000.0) & (profile.easting < 990)]
    assert not north.rising.any() and north.faces_outside.all()


def test_a_central_peak_opens_no_edge():
    values, transform = _grid(lambda x, y: 100.0 * np.exp(-((x - 500) ** 2 + (y - 500) ** 2) / 2e4))
    profile = se.edge_profile(values, transform, box(0, 0, 1000, 1000), step_m=10.0, inward_m=100.0)
    assert not profile.rising.any()
    stretches = se.open_stretches(profile, profile.rising.to_numpy(), step_m=10.0)
    assert stretches.empty


def test_an_open_run_across_the_rings_start_is_one_stretch():
    # The ring of a box starts at its first corner; a peak on that corner opens a run on both
    # sides of the ring's start, which must come back as one stretch, not two.
    values, transform = _grid(lambda x, y: 100.0 * np.exp(-((x - 1000) ** 2 + y**2) / 2e4))
    coverage = box(0, 0, 1000, 1000)
    profile = se.edge_profile(values, transform, coverage, step_m=10.0, inward_m=100.0)
    assert (profile.easting.iloc[0], profile.northing.iloc[0]) == pytest.approx((1000.0, 0.0))
    is_open = (profile.edge_value >= 5.0).to_numpy()
    assert is_open[0] and is_open[-1] and not is_open.all()
    stretches = se.open_stretches(profile, is_open, step_m=10.0)
    assert len(stretches) == 1
    assert stretches.points.iloc[0] == int(is_open.sum())


def test_a_notch_between_lines_does_not_face_unflown_ground():
    # Two flown strips 60 m apart: the gap between them is infill, not ground beyond the survey.
    coverage = box(0, 0, 1000, 200).union(box(0, 260, 1000, 460))
    values, transform = _grid(lambda x, y: np.ones_like(x))
    profile = se.edge_profile(values, transform, coverage, step_m=10.0, inward_m=100.0)
    gap = profile[(profile.northing > 199) & (profile.northing < 261) & (profile.easting > 20)]
    gap = gap[(gap.easting < 980)]
    assert len(gap) and not gap.faces_outside.any()
    outer = profile[
        np.isclose(profile.northing, 0.0) & (profile.easting > 20) & (profile.easting < 980)
    ]
    assert len(outer) and outer.faces_outside.all()
    assert set(profile.ring) == {0, 1}


def test_open_stretches_keeps_two_rings_of_equal_length_apart():
    coverage = box(0, 0, 400, 400).union(box(1000, 0, 1400, 400))
    values, transform = _grid(lambda x, y: np.ones_like(x), size=1500.0)
    profile = se.edge_profile(values, transform, coverage, step_m=10.0, inward_m=50.0)
    stretches = se.open_stretches(profile, np.ones(len(profile), bool), step_m=10.0)
    assert len(stretches) == 2
    with pytest.raises(ValueError):
        se.open_stretches(profile, np.ones(3, bool), step_m=10.0)


def test_parallel_lines_continue_the_old_lines_grid():
    area = box(0, 0, 1000, 1000)
    lines = survey_lines.parallel_lines(area, azimuth_deg=90.0, spacing_m=100.0, origin=(0.0, 50.0))
    assert len(lines) == 10
    assert sorted(round(line.coords[0][1], 6) for line in lines) == [
        50.0 + 100 * k for k in range(10)
    ]
    assert all(line.length == pytest.approx(1000.0) for line in lines)

    shifted = survey_lines.parallel_lines(
        area, azimuth_deg=90.0, spacing_m=100.0, origin=(-5000.0, 1030.0)
    )
    assert sorted(round(line.coords[0][1], 6) for line in shifted) == [
        30.0 + 100 * k for k in range(10)
    ]


def test_parallel_lines_at_an_angle_cover_the_area_at_the_spacing():
    area = box(0, 0, 1000, 1000)
    azimuth = 75.0
    lines = survey_lines.parallel_lines(
        area, azimuth_deg=azimuth, spacing_m=100.0, origin=(500.0, 500.0)
    )
    theta = math.radians(azimuth)
    across = np.array([math.cos(theta), -math.sin(theta)])
    offsets = sorted(
        float(np.asarray(line.coords[0]) @ across - np.array([500.0, 500.0]) @ across)
        for line in lines
    )
    assert np.allclose(np.diff(offsets), 100.0)
    for line in lines:
        (x0, y0), (x1, y1) = line.coords
        assert math.degrees(math.atan2(x1 - x0, y1 - y0)) % 180.0 == pytest.approx(azimuth)
        assert area.buffer(1e-6).contains(line)
    # The total length is the area over the spacing, within one line's worth at the corners.
    total = sum(line.length for line in lines)
    assert total == pytest.approx(area.area / 100.0, rel=0.1)


def test_parallel_lines_split_over_a_hole_and_drop_short_pieces():
    area = box(0, 0, 1000, 300).difference(box(400, 100, 600, 200))
    lines = survey_lines.parallel_lines(
        area, azimuth_deg=90.0, spacing_m=100.0, origin=(0.0, 150.0)
    )
    middle = [line for line in lines if math.isclose(line.coords[0][1], 150.0)]
    assert len(middle) == 2 and all(line.length == pytest.approx(400.0) for line in middle)
    assert survey_lines.parallel_lines(
        area, azimuth_deg=90.0, spacing_m=100.0, origin=(0, 150), minimum_length_m=500.0
    ) == [
        line
        for line in survey_lines.parallel_lines(
            area, azimuth_deg=90.0, spacing_m=100.0, origin=(0, 150)
        )
        if line.length >= 500.0
    ]
    assert (
        survey_lines.parallel_lines(Polygon(), azimuth_deg=0.0, spacing_m=100.0, origin=(0, 0))
        == []
    )
    with pytest.raises(ValueError):
        survey_lines.parallel_lines(area, azimuth_deg=0.0, spacing_m=0.0, origin=(0, 0))


def test_throughput_counts_flights_days_and_rates_from_the_lines():
    lines = pd.DataFrame(
        {
            "flight": ["F1", "F1", "F2", "F3", "F3", "F4"],
            "start_utc": [
                "2026-12-04T03:00:00+00:00",
                "2026-12-04 03:20:00+00:00",
                "2026-12-04T05:00:00+00:00",
                "2026-12-05T02:00:00+00:00",
                "2026-12-05T02:30:00+00:00",
                "2026-12-05T04:00:00+00:00",
            ],
            "length_m": [1000.0, 1000.0, 3000.0, 2000.0, 2000.0, 1000.0],
        }
    )
    throughput = se.flight_throughput(lines)
    assert throughput.flights == 4 and throughput.flying_days == 2
    assert throughput.line_km == pytest.approx(10.0)
    assert throughput.km_per_flight_median == pytest.approx(2.5)
    assert throughput.km_per_flight_range == (1.0, 4.0)
    assert throughput.flights_per_day_median == 2.0
    assert throughput.km_per_day_median == pytest.approx(5.0)
    assert throughput.flights_for(5.0) == 2 and throughput.flights_for(5.01) == 3
    assert throughput.days_for(2) == 1 and throughput.days_for(3) == 2
    with pytest.raises(ValueError):
        se.flight_throughput(lines.iloc[:0])


def test_a_flight_spanning_midnight_counts_on_its_first_day():
    lines = pd.DataFrame(
        {
            "flight": ["F1", "F1"],
            "start_utc": ["2026-12-04T23:50:00+00:00", "2026-12-05T00:10:00+00:00"],
            "length_m": [500.0, 500.0],
        }
    )
    assert se.flight_throughput(lines).flying_days == 1


def test_sampling_a_grid_outside_it_or_in_a_blank_gives_nan():
    values = np.array([[1.0, np.nan], [3.0, 4.0]])
    transform = from_origin(0.0, 20.0, 10.0, 10.0)
    got = se._sample(
        values, transform, np.array([5.0, 15.0, 5.0, 25.0]), np.array([15.0, 15.0, 5.0, 5.0])
    )
    assert got[0] == 1.0 and math.isnan(got[1]) and got[2] == 3.0 and math.isnan(got[3])
