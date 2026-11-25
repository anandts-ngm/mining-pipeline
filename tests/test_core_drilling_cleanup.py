"""Hole directions and rig envelopes keep their meaning."""

from __future__ import annotations

import math

import numpy as np
import pytest

from mining_pipeline.core.drilling.contracts import Rig
from mining_pipeline.core.drilling.planning import directions


def test_rig_envelope_uses_rope_and_downhole_length():
    rig = Rig("rig", {"HQ": 800, "NQ": 1300}, 1200)
    assert rig.limit("NQ") == 1200
    assert rig.accepts("HQ", 60, 800)
    assert not rig.accepts("NQ", 60, 1250)
    # The rig takes the processing standard's flattest hole, 60 degrees, where its file says none.
    assert not rig.accepts("HQ", 45, 200)
    assert not rig.accepts("UNKNOWN", 60, 200)
    np.testing.assert_allclose(directions(90, 60) * 200, [100, 0, -np.sqrt(3) * 100], atol=1e-9)


@pytest.mark.parametrize(
    ("inclination", "azimuth", "expected"),
    [
        (90.0, 0.0, (0.0, 0.0, -100.0)),
        (45.0, 90.0, (100 / math.sqrt(2), 0.0, -100 / math.sqrt(2))),
        (math.degrees(math.atan2(4, 3)), 0.0, (0.0, 60.0, -80.0)),
        (0.0, 180.0, (0.0, -100.0, 0.0)),
        (60.0, 270.0, (-50.0, 0.0, -100 * math.sqrt(3) / 2)),
    ],
)
def test_hole_directions_match_analytical_geometry(inclination, azimuth, expected):
    np.testing.assert_allclose(directions(azimuth, inclination) * 100.0, expected, atol=1e-9)
