"""Electrode geometry and survey construction shared by 2.5-D and 3-D inversion."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any, NamedTuple

import numpy as np

from .iris_binary import REMOTE_M

POLE_POLE_DEPTH_FRACTION = 0.35


def next_power_of_two(value: float, *, minimum: float) -> int:
    """Cell count for a mesh axis: ``value`` cells rounded up to a power of two."""

    return int(2 ** math.ceil(math.log2(max(value, minimum))))


def classify_array(frame) -> str:
    """pole-pole, pole-dipole, dipole-dipole or mixed, from which electrodes sit at infinity."""

    if frame is None or not len(frame):
        return "unknown"
    kinds = set()
    for remote_b, remote_n in zip(frame["remote_b"], frame["remote_n"], strict=True):
        if remote_b and remote_n:
            kinds.add("pole-pole")
        elif remote_b or remote_n:
            kinds.add("pole-dipole")
        else:
            kinds.add("dipole-dipole")
    return kinds.pop() if len(kinds) == 1 else "mixed"


def line_electrodes(frame) -> np.ndarray:
    """The distinct chainages of the grounded electrodes the readings use, remote ones left out."""

    electrodes = np.unique(
        np.concatenate(
            [
                frame["x_a"],
                frame["x_m"],
                frame.loc[~frame["remote_b"].astype(bool), "x_b"],
                frame.loc[~frame["remote_n"].astype(bool), "x_n"],
            ]
        )
    )
    return electrodes[np.abs(electrodes) < REMOTE_M]


def geometric_factor(frame, *, space: str = "half") -> np.ndarray:
    """k such that rho_a = k * V/I for each reading, with remote electrodes dropped."""

    factor = 2.0 * math.pi if space == "half" else 4.0 * math.pi
    out = np.empty(len(frame))
    for index, row in enumerate(frame.to_dict("records")):

        def distance(a, b, row=row):
            return math.sqrt(
                sum(
                    (row.get(f"{axis}_{a}", 0.0) - row.get(f"{axis}_{b}", 0.0)) ** 2
                    for axis in "xyz"
                )
            )

        terms = 1.0 / max(distance("m", "a"), 1e-6)
        if not row["remote_n"]:
            terms -= 1.0 / max(distance("n", "a"), 1e-6)
        if not row["remote_b"]:
            terms -= 1.0 / max(distance("m", "b"), 1e-6)
            if not row["remote_n"]:
                terms += 1.0 / max(distance("n", "b"), 1e-6)
        out[index] = factor / terms if terms != 0 else np.nan
    return out


def pseudo_positions(frame) -> tuple[np.ndarray, np.ndarray]:
    """Plotting position of each reading: midpoint of the active electrodes, depth from separation."""

    xa = frame["x_a"].to_numpy(float)
    xm = frame["x_m"].to_numpy(float)
    xb = np.where(frame["remote_b"], xa, frame["x_b"].to_numpy(float))
    xn = np.where(frame["remote_n"], xm, frame["x_n"].to_numpy(float))
    mid = ((xa + xb) / 2.0 + (xm + xn) / 2.0) / 2.0
    separation = np.abs((xm + xn) / 2.0 - (xa + xb) / 2.0)
    return mid, POLE_POLE_DEPTH_FRACTION * separation


def chainage_mapper(stations):
    """``(easting, northing, elevation)`` of any chainage along a station polyline."""

    frame = stations.sort_values("station_m")
    chain = frame["station_m"].to_numpy(float)
    east = frame["easting"].to_numpy(float)
    north = frame["northing"].to_numpy(float)
    if len(chain) < 2 or not np.isfinite(np.c_[chain, east, north]).all():
        raise ValueError("At least two finite, located stations are required")
    if (np.diff(chain) <= 0).any():
        raise ValueError("Station chainages must be unique and strictly increasing")
    elevation = (
        frame["elevation_m"].to_numpy(float)
        if "elevation_m" in frame
        else np.full(len(chain), np.nan)
    )

    def mapper(x):
        x = np.asarray(x, dtype=float)
        # Extrapolate linearly beyond the ends along the end bearings.
        e = np.interp(x, chain, east)
        n = np.interp(x, chain, north)
        if len(chain) > 1:
            for side, (i0, i1) in (("low", (0, 1)), ("high", (-2, -1))):
                de = (east[i1] - east[i0]) / (chain[i1] - chain[i0])
                dn = (north[i1] - north[i0]) / (chain[i1] - chain[i0])
                mask = x < chain[0] if side == "low" else x > chain[-1]
                anchor = 0 if side == "low" else -1
                e = np.where(mask, east[anchor] + de * (x - chain[anchor]), e)
                n = np.where(mask, north[anchor] + dn * (x - chain[anchor]), n)
        z = (
            np.interp(x, chain, elevation)
            if np.isfinite(elevation).any()
            else np.full_like(x, np.nan)
        )
        return e, n, z

    return mapper


def build_dc_survey(frame, locations):
    """Build pole/dipole and mixed arrays, returning the exact simulator row order."""
    from simpeg.electromagnetics.static import resistivity as dc

    groups: dict[tuple, list[int]] = {}
    for i, remote in enumerate(frame["remote_b"].to_numpy(bool)):
        key = (remote, *locations["a"][i], *(locations["b"][i] if not remote else ()))
        groups.setdefault(key, []).append(i)
    sources, order = [], []
    remote_n = frame["remote_n"].to_numpy(bool)
    for key, rows in groups.items():
        receivers = []
        for pole in (True, False):
            indices = np.asarray([i for i in rows if remote_n[i] == pole], dtype=int)
            if not len(indices):
                continue
            m = locations["m"][indices]
            # Electrode draping precedes the first solve; geometry stays fixed while
            # model iterations reuse the same receiver interpolation operators.
            receiver = (
                dc.receivers.Pole(m, data_type="volt", storeProjections=True)
                if pole
                else dc.receivers.Dipole(
                    m, locations["n"][indices], data_type="volt", storeProjections=True
                )
            )
            receivers.append(receiver)
            order.extend(indices.tolist())
        i = rows[0]
        source = (
            dc.sources.Pole(receivers, locations["a"][i])
            if key[0]
            else dc.sources.Dipole(receivers, locations["a"][i], locations["b"][i])
        )
        sources.append(source)
    return dc.Survey(sources), np.asarray(order, dtype=int)


def ip_survey_from(survey):
    """Preserve DC source/receiver geometry and order, changing only the measured quantity."""
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    sources = []
    for src in survey.source_list:
        receivers = []
        for rx in src.receiver_list:
            if isinstance(rx, dc.receivers.Dipole):
                receivers.append(
                    ip.receivers.Dipole(
                        *rx.locations, data_type="apparent_chargeability", storeProjections=True
                    )
                )
            else:
                receivers.append(
                    ip.receivers.Pole(
                        rx.locations, data_type="apparent_chargeability", storeProjections=True
                    )
                )
        if isinstance(src, dc.sources.Dipole):
            sources.append(ip.sources.Dipole(receivers, *src.location))
        else:
            sources.append(ip.sources.Pole(receivers, src.location))
    return ip.Survey(sources)


class DrapedReadings(NamedTuple):
    """Readings and their IP subset as surveys draped on one mesh's active topography."""

    readings: Any
    survey: Any
    #: Row of each survey datum in the readings that were supplied.
    order: np.ndarray
    ip_readings: Any
    ip_survey: Any
    #: Row of each IP datum in ``readings``.
    ip_indices: np.ndarray
    geometric_factors: np.ndarray
    background_rho: float
    notes: tuple[str, ...]


class DrapedChargeability(NamedTuple):
    """The readings of one chargeability fit as an IP survey draped on a mesh."""

    #: The readings in the survey's order.
    readings: Any
    survey: Any
    #: Row of each IP datum in the readings the survey was drawn from.
    indices: np.ndarray


def _drape(survey, mesh, active) -> None:
    """Stand ``survey``'s electrodes on the top of ``mesh``'s active cells, at their stations.

    Only the elevation changes. SimPEG's default also moves each electrode sideways over the
    centre of its cell, which changes the lengths of the dipoles the readings, their geometric
    factors and their uncertainties were worked out for: by a quarter on a line mesh, whose
    electrodes lie on cell faces, and by up to 0.7 of a cell on a 3-D mesh.
    """

    survey.drape_electrodes_on_topography(
        mesh, active, topo_cell_cutoff="top", shift_horizontal=False
    )


def drape_chargeability(
    frame, rows: np.ndarray, locations_of: Callable[[Any], dict[str, np.ndarray]], mesh, active
) -> DrapedChargeability:
    """The IP survey of ``frame``'s ``rows`` (a flag per row), draped on ``mesh``'s active
    topography. ``frame`` is in the DC survey's order, as ``drape_readings`` returns it, so the
    rows are located exactly as their DC rows were."""

    indices = np.flatnonzero(np.asarray(rows, dtype=bool))
    ip_frame = frame.iloc[indices].reset_index(drop=True)
    ip_dc_survey, ip_order = build_dc_survey(ip_frame, locations_of(ip_frame))
    if len(ip_frame):
        _drape(ip_dc_survey, mesh, active)
    return DrapedChargeability(
        ip_frame.iloc[ip_order].reset_index(drop=True),
        ip_survey_from(ip_dc_survey),
        indices[ip_order],
    )


def drape_readings(
    frame,
    locations_of: Callable[[Any], dict[str, np.ndarray]],
    mesh,
    active,
    *,
    factors_of: Callable[[Any], np.ndarray] = geometric_factor,
) -> DrapedReadings:
    """Build the DC and IP surveys in simulator row order and the background resistivity.

    ``locations_of`` maps a readings frame to each electrode's model coordinates row by row, so
    the IP subset is located exactly as its DC rows were.
    """

    survey, order = build_dc_survey(frame, locations_of(frame))
    _drape(survey, mesh, active)
    frame = frame.iloc[order].reset_index(drop=True)
    charge = drape_chargeability(frame, frame["use_ip"].to_numpy(bool), locations_of, mesh, active)
    k = factors_of(frame)
    rho_a = k * frame["r_ohm"].to_numpy(float)
    positive = rho_a > 0
    notes = (
        ()
        if positive.all()
        else (
            f"{int((~positive).sum())} reading(s) with a negative apparent resistivity kept as measured",
        )
    )
    return DrapedReadings(
        readings=frame,
        survey=survey,
        order=order,
        ip_readings=charge.readings,
        ip_survey=charge.survey,
        ip_indices=charge.indices,
        geometric_factors=k,
        background_rho=float(np.median(rho_a[positive])) if positive.any() else 100.0,
        notes=notes,
    )
