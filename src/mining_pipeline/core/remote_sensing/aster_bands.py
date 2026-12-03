"""ASTER's bands as the instrument specifies them, which the spectral processing, its contracts
and the thermal products share: each VNIR and SWIR band's exo-atmospheric solar irradiance,
the nominal passbands with their reference, and the sun's geometry a scene records."""

from __future__ import annotations

import math
from datetime import date

# Thome irradiances as tabulated in the SCP reference manual (W/m2/um).
ESUN = dict(
    zip(
        ("1", "2", "3N", "4", "5", "6", "7", "8", "9"),
        (1848.0, 1549.0, 1114.0, 225.4, 86.63, 81.85, 74.85, 66.49, 59.85),
        strict=True,
    )
)
BANDS = tuple(ESUN) + ("10", "11", "12", "13", "14")

# Nominal passbands are instrument specifications, not a measured scene spectrum.
WAVELENGTH_RANGES_UM = dict(
    zip(
        BANDS,
        (
            (0.52, 0.60),
            (0.63, 0.69),
            (0.78, 0.86),
            (1.600, 1.700),
            (2.145, 2.185),
            (2.185, 2.225),
            (2.235, 2.285),
            (2.295, 2.365),
            (2.360, 2.430),
            (8.125, 8.475),
            (8.475, 8.825),
            (8.925, 9.275),
            (10.25, 10.95),
            (10.95, 11.65),
        ),
        strict=True,
    )
)
WAVELENGTH_REFERENCE = {
    "title": "NASA/JPL ASTER Users Handbook, Version 2, Table 1",
    "url": "https://asterweb.jpl.nasa.gov/content/03_data/04_Documents/aster_user_guide_v2.pdf",
    "basis": "Nominal instrument passbands; not a per-scene spectral response or wavelength calibration",
}


def solar_geometry(metadata):
    elevation = float(metadata["SOLARDIRECTION"].split(",")[1])
    if not 0 < elevation <= 90:
        raise ValueError("ASTER solar elevation must be above the horizon")
    day = date.fromisoformat(metadata["CALENDARDATE"]).timetuple().tm_yday
    distance = 1 - 0.01672 * math.cos(math.radians(0.9856 * (day - 4)))
    return distance, math.sin(math.radians(elevation))
