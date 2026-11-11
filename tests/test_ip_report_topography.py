"""Reported model depths remain tied to modeled terrain, not survey elevation."""

from __future__ import annotations

import re

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.products.inversion_figures import ip_inversion_pages
from tests.helpers.ip import _section


def test_ip_comparison_masks_nonpositive_resistivity_without_changing_measurements(monkeypatch):
    from mining_pipeline.products import inversion_figures

    support, stations = _section()
    line = support.lines[0]
    line.readings["rho_a_ohm_m"] = [-100.0, 100.0]
    line.readings["rho_a_predicted_ohm_m"] = [0.0, 1000.0]
    original = line.readings.copy(deep=True)
    captured = []
    render = inversion_figures._pseudo_image

    def capture(x, depth, values, ramp, vmin, vmax, dx, dz):
        captured.append((values.copy(), ramp, vmin, vmax))
        return render(x, depth, values, ramp, vmin, vmax, dx, dz)

    monkeypatch.setattr(inversion_figures, "_pseudo_image", capture)
    page = ip_inversion_pages(support, "literal electrical measurements", 1, stations=stations)[0]
    assert np.isnan(captured[0][0][0]) and np.isnan(captured[1][0][0])
    assert captured[0][0][1] == 2.0 and captured[1][0][1] == 3.0
    assert captured[0][1:] == captured[1][1:]
    assert captured[2][2:] == (-3.0, 3.0)
    assert "Nonpositive apparent resistivity" in page.content
    pd.testing.assert_frame_equal(original, line.readings)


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
    # Model ground is RL 100: the 10-20 m zone is RL 90-80 in either viewport. The section is
    # at true scale, the smaller of the two scales its box allows: 208 page units over 65 m
    # (3.2 a metre) with stations and over 50 m (4.16) without, against 500 over 110 m, so the
    # zone's ends at chainage 0 and 100 lie 5 and 105 metres right of the box's left edge, 60.
    expected = (
        {(76.00, 376.00), (396.00, 376.00), (76.00, 344.00), (396.00, 344.00)}
        if with_stations
        else {(80.80, 395.20), (496.80, 395.20), (80.80, 353.60), (496.80, 353.60)}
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
    # Survey RL 120 remains visible at its own elevation, while model ground RL 100 is lower;
    # at true scale (3.2 page units a metre) chainage 0 lies 16 units right of the box's edge.
    assert "76.00 408.00 m" in page.content
    assert "74.80 470.80 2.4 2.4 re f" in page.content
    pd.testing.assert_frame_equal(stations, source_before)


def test_report_zone_envelope_follows_sloped_model_surface():
    support, stations = _section(slope=10.0)
    page = ip_inversion_pages(support, "sloped terrain", 1, stations=stations)[1]
    # RL limits 70-145 include RL 130 stations plus 15 m headroom.
    # Model ground rises RL 100 -> 110; 208/75 page units represent one metre, along the line as
    # in depth, so chainage 0 and 100 lie 13.87 and 291.20 units right of the box's edge.
    expected = {(73.87, 367.47), (351.20, 395.20), (73.87, 339.73), (351.20, 367.47)}
    for actual, wanted in zip(sorted(_zone_vertices(page.content)), sorted(expected), strict=True):
        assert actual == pytest.approx(wanted, abs=0.02)


def test_report_does_not_invent_model_ground_for_legacy_cells_without_depth():
    support, stations = _section(recorded_depth=False)
    page = ip_inversion_pages(support, "legacy terrain", 1, stations=stations)[1]
    assert _zone_vertices(page.content) == set()
    assert "modeled surface unavailable" in page.content
