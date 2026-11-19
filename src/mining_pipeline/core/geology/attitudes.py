"""The structure types and azimuth conventions every reader of planar attitudes shares.

A plane is kept as the grid dip direction and dip of the project's coordinate system. A compass
reads magnetic north and a map is drawn on grid north, so a reader turns each recorded azimuth by
what its source declares it was measured from (:func:`azimuth_correction`). The structure
declaration (``structures``) and the trench logs (``trench_logs``) both read attitudes this way.
"""

from __future__ import annotations

from typing import Literal

import numpy as np

__all__ = [
    "FABRIC_TYPES",
    "TYPES",
    "AzimuthReference",
    "StructureType",
    "azimuth_correction",
    "grid_convergence",
    "plane_strike",
]

#: The structure types a declaration may name. ``undifferentiated`` is an attitude whose source
#: does not say what structure it is, such as a dip symbol digitised from an old map.
TYPES = ("bedding", "foliation", "fault", "joint", "vein", "dyke", "contact", "undifferentiated")
StructureType = Literal[
    "bedding", "foliation", "fault", "joint", "vein", "dyke", "contact", "undifferentiated"
]
#: The planar fabrics whose poles a fold bends onto a girdle.
FABRIC_TYPES = ("bedding", "foliation")
AzimuthReference = Literal["grid", "true", "magnetic"]


def plane_strike(dip_direction) -> np.ndarray:
    """The right-hand-rule strike of planes dipping towards ``dip_direction``."""

    return (np.asarray(dip_direction, float) - 90.0) % 360.0


def grid_convergence(eastings, northings, epsg: int) -> np.ndarray:
    """The angle from true north to grid north at each point, degrees clockwise: a true azimuth
    less this is a grid azimuth."""

    from pyproj import Geod, Transformer

    eastings = np.asarray(eastings, float)
    northings = np.asarray(northings, float)
    if not eastings.size:
        return np.zeros(0)
    to_lonlat = Transformer.from_crs(epsg, 4326, always_xy=True)
    lon, lat = to_lonlat.transform(eastings, northings)
    lon_n, lat_n = to_lonlat.transform(eastings, northings + 1000.0)
    forward, _back, _distance = Geod(ellps="WGS84").inv(lon, lat, lon_n, lat_n)
    return np.asarray(forward, float)


def azimuth_correction(
    reference: AzimuthReference, declination_deg: float | None, eastings, northings, epsg: int
) -> np.ndarray:
    """What is added to an azimuth recorded against ``reference`` at each point to measure it
    from grid north: nothing for grid azimuths, the grid convergence taken off a true one, and
    the declination (east positive) added to a magnetic one first."""

    eastings = np.asarray(eastings, float)
    if reference == "grid":
        return np.zeros(eastings.shape)
    declination = float(declination_deg or 0.0) if reference == "magnetic" else 0.0
    return declination - grid_convergence(eastings, northings, epsg)
