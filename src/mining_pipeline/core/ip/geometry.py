"""Electrode geometry and survey construction shared by 2.5-D and 3-D inversion."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any, NamedTuple

import numpy as np

from .iris_binary import REMOTE_M

POLE_POLE_DEPTH_FRACTION = 0.35
#: The readings' column holding each one's geometric factor with its remote electrodes at their
#: declared places over the factor with them at infinity, written where a line placed one.
REMOTE_RATIO_COLUMN = "remote_geometric_ratio"


def next_power_of_two(value: float, *, minimum: float) -> int:
    """Cell count for a mesh axis: ``value`` cells rounded up to a power of two."""

    return int(2 ** math.ceil(math.log2(max(value, minimum))))


def classify_array(frame) -> str:
    """pole-pole, pole-dipole, dipole-dipole or mixed, from which electrodes stand off the line."""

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


def remote_located(frame, end: str) -> np.ndarray:
    """The readings whose remote electrode ``end`` (``b`` or ``n``) stands at a position its line
    declared (``place_remote_electrodes``); none in a frame no declaration was placed in."""

    column = f"remote_{end}_located"
    if column not in frame:
        return np.zeros(len(frame), dtype=bool)
    return frame[column].fillna(False).to_numpy(bool)


def remote_distance_column(current: str, potential: str) -> str:
    """The column holding the true distance between a reading's ``current`` electrode (``a`` or
    ``b``) and its ``potential`` electrode (``m`` or ``n``) where one of them is a placed remote
    electrode."""

    return f"distance_{current}{potential}_m"


def geometric_factor(
    frame, *, space: str = "half", remotes_at_infinity: bool = False
) -> np.ndarray:
    """k such that rho_a = k * V/I for each reading.

    A remote electrode with no declared position is taken to lie at infinity, so its terms are
    dropped. One its line placed (``place_remote_electrodes``) keeps its terms, 1/BM and 1/BN
    for a remote B, at its true distances to the reading's other electrodes. The frame carries
    those distances (``remote_distance_column``) because a section's coordinates are chainages
    along its line, which cannot say where an electrode off the line stands.
    ``remotes_at_infinity`` drops every remote electrode's terms, placed or not: the factor the
    readings would have were their remotes at infinity.
    """

    factor = 2.0 * math.pi if space == "half" else 4.0 * math.pi
    none = np.zeros(len(frame), dtype=bool)
    placed = {end: none if remotes_at_infinity else remote_located(frame, end) for end in "bn"}
    out = np.empty(len(frame))
    for index, row in enumerate(frame.to_dict("records")):
        absent = {end: bool(row[f"remote_{end}"]) and not placed[end][index] for end in "bn"}

        def distance(current, potential, row=row, index=index):
            if (current == "b" and placed["b"][index]) or (potential == "n" and placed["n"][index]):
                return float(row[remote_distance_column(current, potential)])
            return math.sqrt(
                sum(
                    (row.get(f"{axis}_{current}", 0.0) - row.get(f"{axis}_{potential}", 0.0)) ** 2
                    for axis in "xyz"
                )
            )

        terms = 1.0 / max(distance("a", "m"), 1e-6)
        if not absent["n"]:
            terms -= 1.0 / max(distance("a", "n"), 1e-6)
        if not absent["b"]:
            terms -= 1.0 / max(distance("b", "m"), 1e-6)
            if not absent["n"]:
                terms += 1.0 / max(distance("b", "n"), 1e-6)
        out[index] = factor / terms if terms != 0 else np.nan
    return out


class PlacedRemotes(NamedTuple):
    """A line's remote electrodes as its readings were placed (``place_remote_electrodes``)."""

    #: Each placed electrode (``b``, ``n``) as its easting, northing and modelled elevation.
    positions: dict[str, np.ndarray]
    #: Each remote electrode the readings use (``b``, ``n``), placed or not: how many readings
    #: use it, whether it is placed and, where it is, its declared position and basis, the
    #: elevation it is modelled at and how far it stands from the readings' other electrodes.
    record: dict[str, dict[str, Any]]


def place_remote_electrodes(
    frame, declared, positions: dict[str, np.ndarray], *, line_id: str, terrain_of=None
) -> PlacedRemotes:
    """Place a line's declared remote electrodes among its readings.

    ``declared`` is the line's ``contracts.RemoteElectrodes`` in the project's CRS, or ``None``.
    ``positions`` gives, for each end (``a``, ``b``, ``m``, ``n``), the easting, northing and
    ground elevation of that electrode in every reading, as the line's stations place its
    chainage; the rows of a remote end are not read. A placed electrode stands on the terrain
    at its position, as the line's other electrodes do, where ``terrain_of`` knows the ground
    there, and else at its declared elevation.

    For a line with a declaration, ``frame`` gains ``remote_<end>_located``, marking the readings
    that use the placed electrode, and the true distance from it to each of the reading's other
    electrodes (``remote_distance_column``), which ``geometric_factor`` reads. A declared
    electrode no reading of the line uses is refused instead of doing nothing, since the
    declaration then describes another line.
    """

    remote = {end: frame[f"remote_{end}"].to_numpy(bool) for end in "bn"}
    placed: dict[str, np.ndarray] = {}
    record: dict[str, dict[str, Any]] = {}
    for end in "bn":
        electrode = getattr(declared, end) if declared is not None else None
        if electrode is None:
            if remote[end].any():
                record[end] = {"readings": int(remote[end].sum()), "placed": False}
            continue
        if not remote[end].any():
            raise ValueError(
                f"{line_id}: a position is declared for remote electrode {end.upper()}, but no "
                f"reading of the line has its {end.upper()} off the line"
            )
        ground = float("nan")
        if terrain_of is not None:
            at = terrain_of(np.array([electrode.easting]), np.array([electrode.northing]))
            ground = float(np.asarray(at, dtype=float)[0])
        on_terrain = math.isfinite(ground)
        height = ground if on_terrain else electrode.elevation_m
        placed[end] = np.array([electrode.easting, electrode.northing, height])
        record[end] = {
            "readings": int(remote[end].sum()),
            "placed": True,
            **electrode.record(),
            "modelled_elevation_m": height,
            "modelled_elevation_source": "terrain" if on_terrain else "declared elevation",
        }
    if declared is None:
        return PlacedRemotes({}, record)
    located = {end: remote[end] & (end in placed) for end in "bn"}
    for end in "bn":
        frame[f"remote_{end}_located"] = located[end]
    none = np.zeros(len(frame), dtype=bool)

    def position(end):
        mapped = np.asarray(positions[end], dtype=float)
        return np.where(located[end][:, None], placed[end], mapped) if end in placed else mapped

    reach: dict[str, list[np.ndarray]] = {end: [] for end in placed}
    for current, potential in (("a", "n"), ("b", "m"), ("b", "n")):
        first = located["b"] if current == "b" else none
        second = located["n"] if potential == "n" else none
        # The other electrode of the pair must stand somewhere too: on the line or placed.
        known = ~((remote["b"] & ~located["b"]) if current == "b" else none)
        known &= ~((remote["n"] & ~located["n"]) if potential == "n" else none)
        rows = (first | second) & known
        if not rows.any():
            continue
        distance = np.linalg.norm(position(current) - position(potential), axis=1)
        frame[remote_distance_column(current, potential)] = np.where(rows, distance, np.nan)
        for end, used in (("b", first & known), ("n", second & known)):
            if used.any():
                reach[end].append(distance[used])
    for end, distances in reach.items():
        if distances:
            joined = np.concatenate(distances)
            record[end]["distance_to_electrodes_m"] = [float(joined.min()), float(joined.max())]
    return PlacedRemotes(placed, record)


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


def _left_out(frame, end: str, place_remotes: bool) -> np.ndarray:
    """The readings whose electrode ``end`` the survey holds no electrode for."""

    remote = frame[f"remote_{end}"].to_numpy(bool)
    return remote & ~remote_located(frame, end) if place_remotes else remote


def build_dc_survey(frame, locations, *, place_remotes: bool = False):
    """Build pole/dipole and mixed arrays, returning the exact simulator row order.

    A remote electrode is left out of the survey, which models a pole in its place: the
    electrode at infinity. With ``place_remotes``, a remote electrode whose position its line
    declared (``place_remote_electrodes``) is an electrode of the survey like any other, at
    ``locations``. A 3-D mesh can hold it; a section cannot, its plane being the line's.
    """
    from simpeg.electromagnetics.static import resistivity as dc

    groups: dict[tuple, list[int]] = {}
    for i, remote in enumerate(_left_out(frame, "b", place_remotes)):
        key = (remote, *locations["a"][i], *(locations["b"][i] if not remote else ()))
        groups.setdefault(key, []).append(i)
    sources, order = [], []
    remote_n = _left_out(frame, "n", place_remotes)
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
    frame,
    rows: np.ndarray,
    locations_of: Callable[[Any], dict[str, np.ndarray]],
    mesh,
    active,
    *,
    place_remotes: bool = False,
) -> DrapedChargeability:
    """The IP survey of ``frame``'s ``rows`` (a flag per row), draped on ``mesh``'s active
    topography. ``frame`` is in the DC survey's order, as ``drape_readings`` returns it, so the
    rows are located exactly as their DC rows were; ``place_remotes`` as ``build_dc_survey``
    takes it."""

    indices = np.flatnonzero(np.asarray(rows, dtype=bool))
    ip_frame = frame.iloc[indices].reset_index(drop=True)
    ip_dc_survey, ip_order = build_dc_survey(
        ip_frame, locations_of(ip_frame), place_remotes=place_remotes
    )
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
    place_remotes: bool = False,
) -> DrapedReadings:
    """Build the DC and IP surveys in simulator row order and the background resistivity.

    ``locations_of`` maps a readings frame to each electrode's model coordinates row by row, so
    the IP subset is located exactly as its DC rows were. ``place_remotes`` puts the remote
    electrodes whose positions were declared in both surveys (``build_dc_survey``).
    """

    survey, order = build_dc_survey(frame, locations_of(frame), place_remotes=place_remotes)
    _drape(survey, mesh, active)
    frame = frame.iloc[order].reset_index(drop=True)
    charge = drape_chargeability(
        frame,
        frame["use_ip"].to_numpy(bool),
        locations_of,
        mesh,
        active,
        place_remotes=place_remotes,
    )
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
