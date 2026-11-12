"""Electrodes are modelled where the stations are, on the 2.5-D line mesh and the 3-D mesh."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip.contracts import InversionSettings
from mining_pipeline.core.ip.geometry import drape_readings, geometric_factor
from mining_pipeline.core.ip.inversion_2d import section_mesh

SPACING = 50.0
GROUND = 800.0


def _dipole_dipole_line(electrodes: int) -> pd.DataFrame:
    """Dipole-dipole readings of one-spacing dipoles, n = 1 to 4, on a line of ``electrodes``."""

    stations = np.arange(electrodes) * SPACING
    rows = []
    for a in range(electrodes - 3):
        for n in range(1, 5):
            m = a + 1 + n
            if m + 1 >= electrodes:
                break
            rows.append(
                {
                    "x_a": stations[a],
                    "x_b": stations[a + 1],
                    "x_m": stations[m],
                    "x_n": stations[m + 1],
                }
            )
    frame = pd.DataFrame(rows)
    frame["remote_b"] = False
    frame["remote_n"] = False
    frame["r_ohm"] = 1.0
    frame["use_ip"] = True
    return frame


def _draped(electrodes: int):
    frame = _dipole_dipole_line(electrodes)
    topography = np.c_[np.arange(-2000.0, 2500.0, 25.0), np.full(180, GROUND)]
    section = section_mesh(frame, topography, InversionSettings(), spacing=SPACING)
    return section, drape_readings(frame, section.locations, section.mesh, section.active)


# An odd count puts an electrode at the line's midpoint, the one a shift to the nearest cell
# centre moved the opposite way from all the others.
@pytest.mark.parametrize("electrodes", [9, 10])
def test_a_draped_line_keeps_every_electrode_at_its_station(electrodes):
    _section, draped = _draped(electrodes)
    survey, readings = draped.survey, draped.readings
    for end, modelled in zip(
        "abmn",
        (survey.locations_a, survey.locations_b, survey.locations_m, survey.locations_n),
        strict=True,
    ):
        assert modelled[:, 0] == pytest.approx(readings[f"x_{end}"].to_numpy(float), abs=1e-9)
    ip_survey, ip_readings = draped.ip_survey, draped.ip_readings
    assert ip_survey.locations_a[:, 0] == pytest.approx(ip_readings["x_a"].to_numpy(float))
    assert ip_survey.locations_n[:, 0] == pytest.approx(ip_readings["x_n"].to_numpy(float))


def test_uniform_ground_reads_its_own_resistivity_through_the_line_mesh():
    from simpeg import maps
    from simpeg.electromagnetics.static import resistivity as dc

    section, draped = _draped(9)
    mesh, active = section.mesh, section.active
    resistivity = 200.0
    conductivity = np.where(active, 1.0 / resistivity, 1e-8)
    volts = dc.Simulation2DNodal(mesh, survey=draped.survey, sigmaMap=maps.IdentityMap(mesh)).dpred(
        conductivity
    )
    apparent = geometric_factor(draped.readings) * volts
    # Every reading, the midpoint electrode's among them: an electrode moved an eighth of a
    # spacing made its neighbouring dipoles 25 % long and short, and these read 0.6 to 2.1 times
    # the ground's resistivity.
    assert apparent / resistivity == pytest.approx(1.0, abs=0.05)
