"""A block's line spacing, blanking and equivalent-source depth follow each line's own spacing."""

from __future__ import annotations

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString, Point, box

from mining_pipeline.core import survey_lines
from mining_pipeline.core.magnetics import equivalent_sources, processing
from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.core.magnetics.processing import LineDetectionSettings


def _lines(rows):
    records = [
        {
            "line_id": f"L{index:02d}",
            "block_id": "MAG-B01",
            "line_role": "production",
            "azimuth_deg": 90.0,
            "length_m": x1 - x0,
            "geometry": LineString([(x0, y), (x1, y)]),
        }
        for index, (x0, x1, y) in enumerate(rows)
    ]
    return gpd.GeoDataFrame(records, crs=32649)  # ty: ignore[no-matching-overload]


def _spacing_by_line(lines):
    return dict(zip(lines["line_id"], survey_lines.line_spacings(lines), strict=True))


def test_areas_of_different_spacing_side_by_side_keep_their_own_spacing_and_blanking():
    """Side by side along the axis, a 100 m area and a 50 m area interleave in cross-coordinate
    order; sorted together they read as a 50 m survey and the 100 m area would be striped."""

    wide = [(0.0, 1_000.0, float(y)) for y in range(0, 501, 100)]
    close = [(1_100.0, 2_100.0, float(y)) for y in range(0, 501, 50)]
    lines = _lines(wide + close)

    blanked, blanking = survey_lines.assign_blanking(lines, configured_m=None, floor_m=35.0)

    spacing = blanked.set_index("line_id")["line_spacing_m"]
    np.testing.assert_allclose(spacing.iloc[: len(wide)], 100.0)
    np.testing.assert_allclose(spacing.iloc[len(wide) :], 50.0)
    np.testing.assert_allclose(blanked["blanking_distance_m"].iloc[: len(wide)], 70.0)
    np.testing.assert_allclose(blanked["blanking_distance_m"].iloc[len(wide) :], 35.0)
    record = blanking["MAG-B01"]
    assert record["line_spacing_min_m"] == pytest.approx(50.0)
    assert record["line_spacing_max_m"] == pytest.approx(100.0)
    assert record["blanking_distance_max_m"] == pytest.approx(70.0)
    assert "each production line's own spacing (50-100 m" in record["blanking_basis"]

    coverage, _gaps = processing._coverage_layers(
        blanked,
        box(-500, -500, 3_000, 1_000),
        LineDetectionSettings(target_epsg=32649, line_buffer_m=35.0),
        blanking,
    )
    outline = coverage.geometry.iloc[0]
    assert outline.contains(Point(500, 50)) and outline.contains(Point(1_600, 25))
    assert coverage["buffer_m"].iloc[0] == pytest.approx(70.0)


def test_a_partial_infill_a_missing_line_and_a_repeat_do_not_set_a_lines_spacing():
    base = [(0.0, 2_000.0, float(y)) for y in (0, 100, 200, 300, 500, 600)]
    infill = [(0.0, 800.0, 50.0), (0.0, 800.0, 150.0)]
    repeat = [(0.0, 2_000.0, -3.0)]
    lines = _lines(base + infill + repeat)

    spacing = _spacing_by_line(lines)

    # The base lines keep 100 m where the infill does not reach, so their blanking still meets
    # between them there; the infill lines have 50 m.
    for line_id in ("L00", "L01", "L02"):
        assert spacing[line_id] == pytest.approx(100.0)
    assert spacing["L06"] == pytest.approx(50.0) and spacing["L07"] == pytest.approx(50.0)
    # The lines beside the missing line at 400 m keep 100 m, so the gap stays a gap.
    assert spacing["L03"] == pytest.approx(100.0) and spacing["L04"] == pytest.approx(100.0)
    # The edge line flown again 3 m outside it is a repeat, not a 3 m spacing.
    assert spacing["L08"] == pytest.approx(103.0)
    blanked, blanking = survey_lines.assign_blanking(lines, configured_m=None, floor_m=35.0)
    coverage, _gaps = processing._coverage_layers(
        blanked,
        box(-500, -500, 3_000, 1_000),
        LineDetectionSettings(target_epsg=32649, line_buffer_m=35.0),
        blanking,
    )
    outline = coverage.geometry.iloc[0]
    assert outline.contains(Point(1_500, 50)) and not outline.contains(Point(1_000, 400))


def test_a_line_flown_off_the_block_axis_keeps_its_perpendicular_spacing():
    rows = []
    for index, y in enumerate(range(0, 401, 100)):
        rows.append(
            {
                "line_id": f"L{index}",
                "block_id": "MAG-B01",
                "azimuth_deg": 98.0,
                "length_m": 1_500.0,
                "geometry": LineString([(0, y), (1_500, y)]),
            }
        )
    lines = gpd.GeoDataFrame(rows, crs=32649)  # ty: ignore[no-matching-overload]

    np.testing.assert_allclose(survey_lines.line_spacings(lines), 100.0, rtol=1e-6)
    assert survey_lines.measured_line_spacing(lines)["MAG-B01"] == pytest.approx(100.0)


def test_equivalent_sources_sit_one_own_line_spacing_below_each_reading():
    settings = CampaignSettings(target_epsg=32649)
    airborne = _lines([(0.0, 1_000.0, 0.0), (0.0, 1_000.0, 500.0)]).assign(
        line_spacing_m=[100.0, 25.0]
    )
    ground = _lines([(5_000.0, 6_000.0, 0.0)]).assign(line_spacing_m=[10.0])
    scale = equivalent_sources.source_depth_scale(
        {"airborne": airborne, "ground": ground}, 50.0, settings
    )
    assert scale is not None
    rng = np.random.default_rng(3)
    reduced = pd.DataFrame(
        {
            "easting_m": [200.0, 700.0, 300.0, 800.0, 5_500.0, 5_600.0],
            "northing_m": [5.0, -5.0, 495.0, 505.0, 0.0, 10.0],
            "altitude_m": 1_030.0,
            "field_nt": rng.normal(size=6),
            "source": ["airborne"] * 4 + ["ground"] * 2,
        }
    )
    depths = equivalent_sources.source_depths(reduced, 50.0, scale)
    # 100 m and 25 m lines; the ground line's 10 m is raised to the 20 m shallowest depth.
    np.testing.assert_allclose(depths, [100.0, 100.0, 25.0, 25.0, 20.0, 20.0])

    gridder = equivalent_sources._fit_sources(reduced, settings, depth=50.0, depth_scale=scale)
    np.testing.assert_allclose(gridder.points_[2], 1_030.0 - depths)
    np.testing.assert_allclose(equivalent_sources.source_depths(reduced, 50.0), 50.0)
    assert equivalent_sources.source_depth_scale({"": airborne}, None, settings) is None
