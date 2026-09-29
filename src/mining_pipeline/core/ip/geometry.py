"""Electrode geometry and survey construction shared by 2.5-D and 3-D inversion."""

from __future__ import annotations

import math

import numpy as np

POLE_POLE_DEPTH_FRACTION = 0.35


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
