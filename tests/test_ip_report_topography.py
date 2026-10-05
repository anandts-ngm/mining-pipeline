"""Reported model depths remain tied to modeled terrain, not survey elevation."""

from __future__ import annotations

import re

import pandas as pd
import pytest

from mining_pipeline.core.ip.contracts import IpInversionSupport, LineInversion
from mining_pipeline.products.magnetic_atlas_qc import ip_inversion_pages


def _section(*, slope: float = 0.0, recorded_depth: bool = True):
    cells = pd.DataFrame(
        {
            "along_m": [0.0, 0.0, 100.0, 100.0],
            "elevation_m": [95.0, 75.0, 95.0 + slope, 75.0 + slope],
            "depth_m": [5.0, 25.0, 5.0, 25.0],
            "cell_m": [10.0] * 4,
            "resistivity_ohm_m": [100.0, 200.0, 100.0, 200.0],
            "chargeability_mv_v": [1.0, 10.0, 1.0, 10.0],
        }
    )
    if not recorded_depth:
        cells = cells.drop(columns="depth_m")
    readings = pd.DataFrame(
        {
            "pseudo_x_m": [25.0, 75.0],
            "pseudo_depth_m": [10.0, 10.0],
            "rho_a_ohm_m": [100.0, 200.0],
            "rho_a_predicted_ohm_m": [100.0, 200.0],
            "dc_normalised_residual": [0.0, 0.0],
            "m_mv_v": [1.0, 10.0],
            "m_predicted_mv_v": [1.0, 10.0],
            "ip_normalised_residual": [0.0, 0.0],
        }
    )
    zones = pd.DataFrame(
        {
            "along_from_m": [0.0],
            "along_to_m": [100.0],
            "depth_from_m": [10.0],
            "depth_to_m": [20.0],
        }
    )
    line = LineInversion("L1", "pole-pole", readings, cells, zones, {})
    stations = pd.DataFrame(
        {
            "line_id": ["L1", "L1"],
            "station_m": [0.0, 100.0],
            "easting": [500_000.0, 500_100.0],
            "northing": [5_000_000.0, 5_000_000.0],
            "elevation_m": [120.0, 120.0 + slope],
        }
    )
    return IpInversionSupport((line,)), stations


def _zone_vertices(content: str):
    commands = content.split("0.95 0.95 0.2 RG", 1)[1].split("[] 0 d", 1)[0]
    rectangles = re.findall(r"([-\d.]+) ([-\d.]+) ([-\d.]+) ([-\d.]+) re S", commands)
    if rectangles:
        x, y, w, h = map(float, rectangles[0])
        return {(x, y), (x + w, y), (x, y + h), (x + w, y + h)}
    return {(float(x), float(y)) for x, y in re.findall(r"([-\d.]+) ([-\d.]+) [ml]", commands)}


@pytest.mark.parametrize("with_stations", [True, False])
def test_report_zone_depths_use_saved_model_surface(with_stations):
    support, stations = _section()
    model_before = support.lines[0].cells.copy(deep=True)
    zone_before = support.lines[0].zones.copy(deep=True)
    page = ip_inversion_pages(
        support, "literal terrain", 1, stations=stations if with_stations else None
    )[1]
    # RL 70-135 includes the RL 120 station markers plus 15 m headroom;
    # without stations the RL limits are 70-120. Chainage spans -5..105.
    # Model ground is RL 100: the 10-20 m zone is RL 90-80 in either viewport.
    expected = (
        {(82.73, 376.00), (537.27, 376.00), (82.73, 344.00), (537.27, 344.00)}
        if with_stations
        else {(82.73, 395.20), (537.27, 395.20), (82.73, 353.60), (537.27, 353.60)}
    )
    for actual, wanted in zip(sorted(_zone_vertices(page.content)), sorted(expected), strict=True):
        assert actual == pytest.approx(wanted, abs=0.02)
    pd.testing.assert_frame_equal(support.lines[0].cells, model_before)
    pd.testing.assert_frame_equal(support.lines[0].zones, zone_before)


def test_report_discloses_model_surface_and_preserves_station_heights():
    support, stations = _section()
    source_before = stations.copy(deep=True)
    page = ip_inversion_pages(support, "literal terrain", 1, stations=stations)[1]
    assert "modeled surface" in page.content
    assert "survey station elevations" in page.content
    assert "electrodes" not in page.content
    # Survey RL 120 remains visible at its own elevation, while model ground RL 100 is lower.
    assert "82.73 408.00 m" in page.content
    assert "81.53 470.80 2.4 2.4 re f" in page.content
    pd.testing.assert_frame_equal(stations, source_before)


def test_report_zone_envelope_follows_sloped_model_surface():
    support, stations = _section(slope=10.0)
    page = ip_inversion_pages(support, "sloped terrain", 1, stations=stations)[1]
    # RL limits 70-145 include RL 130 stations plus 15 m headroom.
    # Model ground rises RL 100 -> 110; 208/75 page units represent one metre.
    expected = {(82.73, 367.47), (537.27, 395.20), (82.73, 339.73), (537.27, 367.47)}
    for actual, wanted in zip(sorted(_zone_vertices(page.content)), sorted(expected), strict=True):
        assert actual == pytest.approx(wanted, abs=0.02)


def test_report_does_not_invent_model_ground_for_legacy_cells_without_depth():
    support, stations = _section(recorded_depth=False)
    page = ip_inversion_pages(support, "legacy terrain", 1, stations=stations)[1]
    assert _zone_vertices(page.content) == set()
    assert "modeled surface unavailable" in page.content
