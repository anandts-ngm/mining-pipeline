"""Measured attitudes in place of the geological model's assumed contact dips.

The geological model sets one orientation per stretch of mapped contact, from the contact's trend
and an assumed dip (``geological_model.derive_orientations``). Where attitudes measured in the
field or on a map (``core.geology.structures``) lie within ``measured_orientation_radius_m`` of
such a point, their mean replaces the assumed attitude there. Only the types that describe the
modelled surface count: bedding and mapped contacts by default for layered units, and only
contacts for an intrusion, whose bedding belongs to the rock it cuts, not to its own margin.

GemPy reads an orientation as a gradient pointing into the younger side of the surface, and a
measured plane says nothing about which side that is. The assumed orientation already does (up
for layered units, into the body for an intrusion), so the measured normal takes the sign that
agrees with it. Every orientation records whether it is ``measured`` or ``assumed`` and, when
measured, the attitudes it was taken from.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from mining_pipeline.core.geology import orientation_statistics as stats

__all__ = [
    "MEASURED",
    "MEASURED_KEY_COLUMNS",
    "measured_identity",
    "measured_unchanged",
    "orientation_record",
    "replace_assumed",
]

#: The ``source`` and ``orientation_kind`` of an orientation taken from measured attitudes.
MEASURED = "measured"
ASSUMED = "assumed"


def replace_assumed(orientations, measured, units: dict[str, Any], settings):
    """``orientations`` with each point that has measured attitudes of an admissible type within
    the radius set to their mean, and ``orientation_kind`` and ``measurements`` on every row.

    ``measured`` holds ``easting``, ``northing``, ``type``, ``dip_direction_deg``, ``dip_deg``
    and ``measurement_id`` (``structures.read_measurements``); ``units`` maps unit codes to the
    model's units.
    """

    if not len(orientations):
        return orientations
    frame = orientations.assign(orientation_kind=ASSUMED, measurements="")
    if measured is None or not len(measured):
        return frame
    radius = settings.measured_orientation_radius_m
    xy = measured[["easting", "northing"]].to_numpy(float)
    types = measured["type"].astype(str).to_numpy()
    for index, row in frame.iterrows():
        unit = units[row["unit"]]
        admissible = (
            settings.measured_intrusive_types
            if unit.kind == "intrusive"
            else settings.measured_orientation_types
        )
        distance = np.hypot(xy[:, 0] - row["easting"], xy[:, 1] - row["northing"])
        near = (distance <= radius) & np.isin(types, admissible)
        if not near.any():
            continue
        chosen = measured[near]
        mean = stats.fisher_mean(stats.pole_vectors(chosen["dip_direction_deg"], chosen["dip_deg"]))
        normal = stats.line_vectors(mean.trend, mean.plunge)[0]
        assumed = np.array([row["pole_x"], row["pole_y"], row["pole_z"]], float)
        if float(normal @ assumed) < 0:
            normal = -normal
        up = normal if normal[2] >= 0 else -normal
        dip = math.degrees(math.acos(max(-1.0, min(1.0, float(up[2])))))
        direction = math.degrees(math.atan2(up[0], up[1])) % 360.0
        ids = ", ".join(chosen["measurement_id"].astype(str))
        kinds = ", ".join(sorted(set(chosen["type"].astype(str))))
        frame.loc[index, ["pole_x", "pole_y", "pole_z"]] = normal
        frame.loc[index, ["dip_deg", "dip_azimuth_deg"]] = (dip, direction)
        frame.loc[index, "basis"] = (
            f"measured: mean of {len(chosen)} {kinds} attitude(s) within {radius:g} m, "
            f"{dip:.0f} deg dip towards {direction:03.0f}; side of the assumed orientation"
        )
        frame.loc[index, ["source", "orientation_kind", "measurements"]] = (MEASURED, MEASURED, ids)
    return frame


def orientation_record(orientations, measured, settings) -> dict[str, Any]:
    """The manifest's account of where the model's orientations came from."""

    used = (
        int((orientations["orientation_kind"] == MEASURED).sum())
        if len(orientations) and "orientation_kind" in orientations
        else 0
    )
    basis = "derived from contact trends with assumed dips"
    if used:
        basis = (
            f"{used} of {len(orientations)} from the mean of measured attitudes within "
            f"{settings.measured_orientation_radius_m:g} m, the rest {basis}"
        )
    elif measured is None or not len(measured):
        basis += "; no structural measurement was supplied"
    else:
        basis += "; no supplied measurement lies near a modelled contact"
    return {
        "orientation_basis": basis,
        "measured_orientations": {
            **measured_identity(measured, settings),
            "orientations_measured": used,
        },
    }


#: The columns of a measured attitude that decide the orientations taken from it.
MEASURED_KEY_COLUMNS = (
    "measurement_id",
    "type",
    "easting",
    "northing",
    "dip_direction_deg",
    "dip_deg",
)


def measured_identity(measured, settings) -> dict[str, Any]:
    """What a model's measured orientations depend on: the attitudes, by a SHA-256 of the columns
    that decide them, and the settings that choose which attitudes count."""

    import hashlib

    supplied = 0 if measured is None else int(len(measured))
    digest = None
    if supplied:
        table = measured.loc[:, list(MEASURED_KEY_COLUMNS)]
        table = table.sort_values(list(MEASURED_KEY_COLUMNS)).reset_index(drop=True)
        digest = hashlib.sha256(table.to_csv(index=False).encode("utf-8")).hexdigest()
    return {
        "supplied": supplied,
        "sha256": digest,
        "radius_m": settings.measured_orientation_radius_m,
        "types": list(settings.measured_orientation_types),
        "intrusive_types": list(settings.measured_intrusive_types),
    }


def measured_unchanged(manifest: dict[str, Any], measured, settings) -> bool:
    """Whether a saved model was built on these measured attitudes and settings. A model built
    without any is current while none is supplied, whatever its manifest predates."""

    recorded = manifest.get("measured_orientations", {})
    if measured is None or not len(measured):
        return recorded.get("supplied", 0) == 0
    current = measured_identity(measured, settings)
    return all(recorded.get(name) == value for name, value in current.items())
