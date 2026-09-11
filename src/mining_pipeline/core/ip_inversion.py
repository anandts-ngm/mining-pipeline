"""2.5-D DC resistivity and induced-polarisation inversion of an acquired line with SimPEG.

The contractor's inverted sections arrive as pictures; the receiver's raw file arrives beside
them. That file is the record: every reading with its four electrode positions, the measured
voltage and current, the instrument's apparent resistivity, the decay windows and the total
chargeability. This module reads it, builds the survey the electrodes describe (poles at
infinity included), inverts resistivity first and chargeability second on a topography-following
mesh, estimates the depth of investigation from a pair of reference models, and writes the
models and the fit as tables and layers the sheets, the scene and the project can read.

The equivalent of Res2DInv, then, with the fit shown rather than asserted. Chargeability is
carried in the instrument's mV/V and inverted as a dimensionless fraction (mV/V divided by
1000); the sheets say so.
"""

from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

IP_INVERSION_SUFFIX = "_Phase11_IP_Inversion"
LINE_LAYER = "ip_inversion_line"
ZONE_LAYER = "ip_chargeable_zone"
CELL_LAYER = "ip_model_cell"
#: An electrode coordinate at or beyond this is the receiver's marker for infinity.
REMOTE_M = 9.0e4
#: Median depth of investigation of a pole-pole pair, as a fraction of its separation.
POLE_POLE_DEPTH_FRACTION = 0.35
#: DOI index above which a cell is drawn hatched: the two reference models disagree there.
DOI_DISPLAY_THRESHOLD = 0.4
CAVEAT = (
    "SimPEG 2.5-D inversion of the receiver's raw readings: smooth (L2) resistivity, then "
    "chargeability with the resistivity fixed; chargeability in the instrument's mV/V, inverted "
    "as a fraction (mV/V / 1000). Depth of investigation from two reference models; cells above "
    "the DOI threshold are drawn hatched. Provisional geophysical support, not production-accepted."
)


@dataclass(frozen=True)
class InversionSettings:
    #: Core cell size as a fraction of the electrode spacing.
    cell_fraction: float = 0.25
    #: Modelled depth below the lowest electrode as a fraction of the largest separation.
    depth_fraction: float = 0.7
    min_depth_m: float = 150.0
    padding_m: float = 1500.0
    dc_relative_error: float = 0.05
    dc_noise_floor_fraction: float = 0.02
    #: The receiver reports a repeatability figure per reading (``q``), so the error model
    #: is per datum rather than one number for the line. A flat 10% + 1 mV/V on a 4-12 mV/V
    #: line is twenty times the instrument's own q and reaches target misfit on the first
    #: Gauss-Newton step, which returns the most heavily damped model that fits.
    ip_relative_error: float = 0.03
    ip_noise_floor_mv_v: float = 0.2
    max_iterations: int = 20
    doi_reference_factor: float = 3.0
    doi_threshold: float = DOI_DISPLAY_THRESHOLD
    #: A cell is "chargeable" above this many mV/V, or above the model's P90 if that is higher.
    chargeable_min_mv_v: float = 8.0


@dataclass(frozen=True)
class LineInversion:
    """One inverted line: readings with fit, model cells, zones and what the run recorded."""

    line_id: str
    array: str
    readings: Any
    cells: Any
    zones: Any
    metadata: dict[str, Any]
    notes: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class IpInversionSupport:
    lines: tuple[LineInversion, ...]
    geopackage: Path | None = None
    outputs: tuple[Path, ...] = ()

    @property
    def is_empty(self) -> bool:
        return not self.lines


# --------------------------------------------------------------------------- receiver file


_HEADER = struct.Struct("<I c 1024s")
_RECORD = struct.Struct("<h h f f h h 4f 4f 4f f f f f f f 20f 20f")
_EXTRA1 = struct.Struct("<B B H 12s f f f f")
_EXTRA2 = struct.Struct("<f f f f")
_EXTRA3 = struct.Struct("<2f")


def read_elrec_bin(path: Path):
    """Readings from an IRIS Syscal / Elrec Pro binary file, as the instrument stored them.

    Returns ``(metadata, frame)``: instrument and time from the header, then one row per
    reading with electrode positions (``x_a`` … ``z_n``), ``vp_mv``, ``iab_ma``,
    ``r_ohm`` (V/I), ``rho_a_instrument_ohm_m``, ``m_mv_v`` (total chargeability), ``q`` (the
    instrument's deviation), self-potential, delay and the decay windows as JSON. The layout
    follows the format documented by the reda project (IRIS binary version 2).
    """

    import pandas as pd

    raw = Path(path).read_bytes()
    if len(raw) < _HEADER.size:
        raise ValueError(f"{path} is too short to be a receiver file")
    version, syscal_type, comment = _HEADER.unpack_from(raw, 0)
    text = comment.split(b"\x00")[0].decode("latin-1", "replace").strip()
    parts = [p.strip() for p in comment.decode("latin-1", "replace").split("\x00") if p.strip()]
    metadata = {
        "instrument": parts[0] if parts else text,
        "acquired": parts[1].removeprefix("at ").strip() if len(parts) > 1 else "",
        "format_version": int(version),
        "device_type": int.from_bytes(syscal_type, "big"),
    }
    offset = _HEADER.size
    rows = []
    while offset + _RECORD.size <= len(raw):
        values = _RECORD.unpack_from(raw, offset)
        offset += _RECORD.size
        array_type, more, mtime, mdelay, type_xyz, _skip = values[:6]
        if type_xyz != 1:
            raise ValueError(f"{path.name}: unsupported electrode coordinate type {type_xyz}")
        xs, ys, zs = values[6:10], values[10:14], values[14:18]
        sp, vp, iab, rho, m, q = values[18:24]
        tm = values[24:44]
        mx = values[44:64]
        row: dict[str, Any] = {
            "array_type": int(array_type),
            "mtime_ms": float(mtime),
            "mdelay_ms": float(mdelay),
            "x_a": xs[0],
            "x_b": xs[1],
            "x_m": xs[2],
            "x_n": xs[3],
            "y_a": ys[0],
            "y_b": ys[1],
            "y_m": ys[2],
            "y_n": ys[3],
            "z_a": zs[0],
            "z_b": zs[1],
            "z_m": zs[2],
            "z_n": zs[3],
            "sp_mv": float(sp),
            "vp_mv": float(vp),
            "iab_ma": float(iab),
            "rho_a_instrument_ohm_m": float(rho),
            "m_mv_v": float(m),
            "q": float(q),
            "windows_ms": json.dumps([round(float(v), 3) for v in tm]),
            "window_m_mv_v": json.dumps([round(float(v), 4) for v in mx]),
        }
        if more > 0:
            channel, flags, number, _name, lat, lon, stacks, rs_check = _EXTRA1.unpack_from(
                raw, offset
            )
            offset += _EXTRA1.size
            row.update(
                {
                    "measurement_num": int(number),
                    "channel": int(channel & 0x0F),
                    "overload": bool(flags & 0x08),
                    "stacks": float(stacks),
                    "rs_check": float(rs_check),
                    "latitude": float(lat),
                    "longitude": float(lon),
                }
            )
        if more >= 2:
            vab, bat_tx, bat_rx, temperature = _EXTRA2.unpack_from(raw, offset)
            offset += _EXTRA2.size
            row.update(
                {
                    "vab_v": float(vab),
                    "battery_tx_v": float(bat_tx),
                    "battery_rx_v": float(bat_rx),
                    "temperature_c": float(temperature),
                }
            )
        if more == 3:
            offset += _EXTRA3.size
        rows.append(row)
    frame = pd.DataFrame(rows)
    if frame.empty:
        raise ValueError(f"{path.name} holds no readings")
    frame["remote_b"] = frame["x_b"].abs() >= REMOTE_M
    frame["remote_n"] = frame["x_n"].abs() >= REMOTE_M
    frame["r_ohm"] = frame["vp_mv"] / frame["iab_ma"]  # mV / mA = ohm
    frame.insert(0, "reading", np.arange(1, len(frame) + 1))
    return metadata, frame


#: A curve is treated as physical when at least this fraction of its window-to-window steps
#: fall. Real decays are not perfectly monotonic - late windows are small and noisy - so the
#: threshold sits well below 1.0; both Nergui Undur lines median 0.95.
MONOTONE_FRACTION_FLOOR = 0.5


def decay_diagnostics(frame):
    """Per-reading decay-curve QC: whether each chargeability rests on a physical decay.

    The receiver records a chargeability per time window - twenty 80 ms windows after a
    240 ms delay on these lines - and the pipeline has until now used only the integrated
    value, discarding the shape it came from. That shape is the standard check: a real
    chargeability falls from the first window to the last, while a flat or rising curve is
    electrode coupling, a saturated receiver or a cable fault, and reads identically in the
    single number. Without it a chargeable zone cannot be told from an artefact.

    Returns one row per reading with the fraction of steps that fall, the early and late
    window means, their ratio, and the two conditions that disqualify a curve outright - a
    negative window and a curve that ends higher than it began.
    """

    import numpy as np
    import pandas as pd

    if frame is None or not len(frame) or "window_m_mv_v" not in frame:
        return pd.DataFrame(
            columns=[
                "reading",
                "windows",
                "monotone_fraction",
                "early_mv_v",
                "late_mv_v",
                "decay_ratio",
                "has_negative_window",
                "rises",
                "physical",
            ]
        )
    # Each curve is assessed at its own length. Truncating every reading to the shortest one
    # in the file would compute a twenty-window decay from two windows, collapsing its ratio
    # toward 1.0 and turning a clean decay into a borderline call; and one blank window cell
    # would make the stack ragged and lose the diagnostic for every other reading.
    curves = [_windows(value) for value in frame["window_m_mv_v"]]
    if not any(len(curve) >= 2 for curve in curves):
        raise ValueError("decay windows are absent or too short to assess")
    rows = []
    for curve in curves:
        values = np.asarray(curve, dtype=float)
        if values.size < 2:
            # A reading whose windows are missing or unreadable is reported as unassessable
            # rather than dropped: the count of readings has to keep matching the file.
            rows.append((values.size, np.nan, np.nan, np.nan, np.nan, False, False, False))
            continue
        steps = np.diff(values)
        span = max(1, min(3, values.size // 2))
        early = float(values[:span].mean())
        late = float(values[-span:].mean())
        monotone = float((steps <= 0).sum() / steps.size)
        negative = bool((values < 0).any())
        rises = bool(late > early)
        rows.append(
            (
                int(values.size),
                monotone,
                early,
                late,
                float(early / late) if late != 0 else np.nan,
                negative,
                rises,
                (not negative) and (not rises) and monotone >= MONOTONE_FRACTION_FLOOR,
            )
        )
    columns = (
        "windows",
        "monotone_fraction",
        "early_mv_v",
        "late_mv_v",
        "decay_ratio",
        "has_negative_window",
        "rises",
        "physical",
    )
    table = pd.DataFrame(rows, columns=list(columns))
    table.insert(0, "reading", list(frame.get("reading", pd.RangeIndex(len(frame)))))
    return table


def _windows(value) -> list[float]:
    """The receiver's per-window chargeabilities, however they were carried.

    ``read_elrec_bin`` serialises them as JSON so the frame stays writable to parquet, so a
    reader that has been through a round trip holds text where the parser held floats.
    """

    if isinstance(value, str):
        try:
            return [float(v) for v in json.loads(value)]
        except (TypeError, ValueError):
            return []
    try:
        return [float(v) for v in value]
    except TypeError:
        return []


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
        ax, az = row["x_a"], row["z_a"]
        mx, mz = row["x_m"], row["z_m"]
        terms = 1.0 / max(math.hypot(mx - ax, mz - az), 1e-6)
        if not row["remote_n"]:
            terms -= 1.0 / max(math.hypot(row["x_n"] - ax, row["z_n"] - az), 1e-6)
        if not row["remote_b"]:
            terms -= 1.0 / max(math.hypot(mx - row["x_b"], mz - row["z_b"]), 1e-6)
            if not row["remote_n"]:
                terms += 1.0 / max(
                    math.hypot(row["x_n"] - row["x_b"], row["z_n"] - row["z_b"]), 1e-6
                )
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


# --------------------------------------------------------------------------- inversion


def _next_power_of_two(value: float) -> int:
    return int(2 ** math.ceil(math.log2(max(value, 2.0))))


def _ip_standard_deviation(frame, eta_obs, settings):
    """Per-datum chargeability uncertainty, as a fraction, from the receiver's own q.

    ``q`` is the spread the instrument saw across its stacks for that reading, in mV/V. It tells
    a quiet datum from a noisy one, which one number for the whole line cannot, and on ZN-L1 the
    strong readings are the quiet ones. It is not the whole error - geometry, electrode contact
    and the 2.5-D approximation are outside it - so it is used above a floor, never below.
    """

    relative = settings.ip_relative_error * np.abs(eta_obs)
    floor = settings.ip_noise_floor_mv_v / 1000.0
    if "q" in frame:
        q = np.abs(frame["q"].to_numpy(float)) / 1000.0
        q = np.where(np.isfinite(q), q, floor)
    else:
        q = np.full(np.shape(eta_obs), floor)
    return relative + np.maximum(q, floor)


def invert_line(
    readings,
    topography,
    *,
    line_id: str,
    settings: InversionSettings = InversionSettings(),
    station_spacing_m: float | None = None,
) -> LineInversion:
    """Invert one line's readings on a topography-following 2-D tree mesh.

    ``topography`` is an ``(n, 2)`` array of chainage and elevation along the line, covering at
    least the electrodes. Returns the fitted readings, the model cells within the core and the
    chargeable zones the model contains.
    """

    import pandas as pd
    from discretize import TreeMesh
    from discretize.utils import active_from_xyz, refine_tree_xyz
    from simpeg import (
        data,
        data_misfit,
        directives,
        inverse_problem,
        inversion,
        maps,
        optimization,
        regularization,
    )
    from simpeg.electromagnetics.static import induced_polarization as ip
    from simpeg.electromagnetics.static import resistivity as dc

    frame = readings.copy().reset_index(drop=True)
    frame = frame[np.isfinite(frame["r_ohm"]) & (frame["iab_ma"] > 0)].reset_index(drop=True)
    notes: list[str] = []
    dropped = len(readings) - len(frame)
    if dropped:
        notes.append(f"{dropped} reading(s) without a finite voltage/current ratio dropped")
    array = classify_array(frame)
    electrodes = np.unique(
        np.concatenate(
            [
                frame["x_a"],
                frame["x_m"],
                frame.loc[~frame["remote_b"], "x_b"],
                frame.loc[~frame["remote_n"], "x_n"],
            ]
        )
    )
    electrodes = electrodes[np.abs(electrodes) < REMOTE_M]
    spacing = float(
        station_spacing_m
        or (np.median(np.diff(np.sort(electrodes))) if len(electrodes) > 1 else 50.0)
    )
    topo = np.asarray(topography, dtype=float)
    topo = topo[np.argsort(topo[:, 0])]
    ground_of = lambda x: np.interp(x, topo[:, 0], topo[:, 1])  # noqa: E731

    xa, xm = frame["x_a"].to_numpy(float), frame["x_m"].to_numpy(float)
    xb = np.where(frame["remote_b"], np.nan, frame["x_b"].to_numpy(float))
    xn = np.where(frame["remote_n"], np.nan, frame["x_n"].to_numpy(float))
    separation = np.abs(np.nanmean(np.c_[xm, xn], axis=1) - np.nanmean(np.c_[xa, xb], axis=1))
    depth = max(settings.min_depth_m, settings.depth_fraction * float(separation.max()))
    cell = max(spacing * settings.cell_fraction, 1.0)
    x_min, x_max = float(electrodes.min()), float(electrodes.max())
    z_top = float(ground_of(electrodes).max()) + 2 * cell
    z_bottom = float(ground_of(electrodes).min()) - depth - settings.padding_m
    nx = _next_power_of_two((x_max - x_min + 2 * settings.padding_m) / cell)
    nz = _next_power_of_two((z_top - z_bottom) / cell)
    origin = [
        x_min - settings.padding_m - ((nx * cell) - (x_max - x_min + 2 * settings.padding_m)) / 2.0,
        z_top - nz * cell,
    ]
    mesh = TreeMesh([[(cell, nx)], [(cell, nz)]], origin=origin, diagonal_balance=True)
    pad_x = np.arange(origin[0], origin[0] + nx * cell + cell, cell)
    topo_full = np.c_[pad_x, ground_of(np.clip(pad_x, topo[0, 0], topo[-1, 0]))]
    mesh = refine_tree_xyz(
        mesh, topo_full, octree_levels=[2, 2, 2, 2], method="surface", finalize=False
    )
    mesh = refine_tree_xyz(
        mesh,
        np.c_[electrodes, ground_of(electrodes)],
        octree_levels=[6, 6, 4],
        method="radial",
        finalize=False,
    )
    mesh.finalize()
    active = active_from_xyz(mesh, topo_full)
    n_active = int(active.sum())

    # Survey: one source per distinct current configuration, poles where an electrode is remote.
    sources = []
    order: list[int] = []
    key_columns = ["x_a", "x_b", "remote_b"]
    for _key, group in frame.groupby(key_columns, sort=False):
        rows = group.index.to_numpy()
        za = float(ground_of(group["x_a"].iloc[0]))
        m_locs = np.c_[group["x_m"].to_numpy(float), ground_of(group["x_m"].to_numpy(float))]
        if bool(group["remote_n"].iloc[0]):
            rx = dc.receivers.Pole(m_locs, data_type="volt")
        else:
            n_locs = np.c_[group["x_n"].to_numpy(float), ground_of(group["x_n"].to_numpy(float))]
            rx = dc.receivers.Dipole(m_locs, n_locs, data_type="volt")
        a_loc = np.r_[float(group["x_a"].iloc[0]), za]
        if bool(group["remote_b"].iloc[0]):
            src = dc.sources.Pole([rx], a_loc)
        else:
            b_loc = np.r_[float(group["x_b"].iloc[0]), float(ground_of(group["x_b"].iloc[0]))]
            src = dc.sources.Dipole([rx], a_loc, b_loc)
        sources.append(src)
        order.extend(rows.tolist())
    survey = dc.Survey(sources)
    survey.drape_electrodes_on_topography(mesh, active, option="top")
    frame = frame.iloc[order].reset_index(drop=True)
    dobs = frame["r_ohm"].to_numpy(float)
    k = geometric_factor(frame)
    rho_a = k * dobs
    positive = rho_a > 0
    if not positive.all():
        notes.append(
            f"{int((~positive).sum())} reading(s) with a negative apparent resistivity kept as measured"
        )
    background_rho = float(np.median(rho_a[positive])) if positive.any() else 100.0

    active_map = maps.InjectActiveCells(mesh, active, 1e-8)
    exp_map = maps.ExpMap(nP=n_active)
    sim = dc.Simulation2DNodal(mesh, survey=survey, sigmaMap=active_map * exp_map, storeJ=True)
    floor = settings.dc_noise_floor_fraction * float(np.median(np.abs(dobs)))
    dc_data = data.Data(
        survey, dobs=dobs, relative_error=settings.dc_relative_error, noise_floor=floor
    )

    def run_dc(reference_rho: float):
        m0 = np.log(np.full(n_active, 1.0 / reference_rho))
        dmis = data_misfit.L2DataMisfit(data=dc_data, simulation=sim)
        reg = regularization.WeightedLeastSquares(
            mesh, active_cells=active, reference_model=m0, alpha_s=1e-2, alpha_x=1.0, alpha_y=1.0
        )
        opt = optimization.ProjectedGNCG(
            maxIter=settings.max_iterations,
            lower=np.log(1e-5),
            upper=np.log(10.0),
            maxIterLS=20,
            maxIterCG=30,
            tolCG=1e-4,
            tolG=1e-6,
            tolX=1e-8,
            tolF=1e-8,
            eps=1e-10,
        )
        problem = inverse_problem.BaseInvProblem(dmis, reg, opt)
        history = directives.SaveOutputEveryIteration(save_txt=False)
        runner = inversion.BaseInversion(
            problem,
            directiveList=[
                directives.UpdateSensitivityWeights(threshold_value=0.05),
                directives.BetaEstimate_ByEig(beta0_ratio=100.0),
                directives.BetaSchedule(coolingFactor=2.0, coolingRate=1),
                directives.TargetMisfit(chifact=1.0),
                history,
            ],
        )
        model = runner.run(m0)
        return model, float(dmis(model)), _history(history), int(opt.iter)

    m_dc, phi_d_dc, dc_history, dc_iterations = run_dc(background_rho)
    sigma = np.exp(m_dc)
    predicted_r = sim.dpred(m_dc)
    jacobian = np.asarray(sim.getJ(m_dc))
    sensitivity_dc = np.sqrt(np.sum(jacobian**2, axis=0))
    # Depth of investigation: the same data fitted from two references, one each side of the
    # background; where the two models still agree the data decided the value.
    m_low, _p1, _h1, _i1 = run_dc(background_rho / settings.doi_reference_factor)
    m_high, _p2, _h2, _i2 = run_dc(background_rho * settings.doi_reference_factor)
    doi = np.clip(
        np.abs(m_low - m_high) / abs(math.log(settings.doi_reference_factor**2)), 0.0, 1.0
    )

    # IP: chargeability with the resistivity fixed, as a fraction of the instrument's mV/V.
    # The IP data are apparent chargeabilities (secondary over primary potential), so the IP
    # receivers must say so; a survey copied from the DC one would predict secondary volts.
    ip_sources = []
    for src in survey.source_list:
        ip_receivers = []
        for rx in src.receiver_list:
            if isinstance(rx, dc.receivers.Dipole):
                ip_receivers.append(
                    ip.receivers.Dipole(
                        rx.locations[0], rx.locations[1], data_type="apparent_chargeability"
                    )
                )
            else:
                ip_receivers.append(
                    ip.receivers.Pole(rx.locations, data_type="apparent_chargeability")
                )
        if isinstance(src, dc.sources.Dipole):
            ip_sources.append(ip.sources.Dipole(ip_receivers, src.location[0], src.location[1]))
        else:
            ip_sources.append(ip.sources.Pole(ip_receivers, src.location))
    ip_survey = ip.Survey(ip_sources)
    eta_obs = frame["m_mv_v"].to_numpy(float) / 1000.0
    eta_background = float(np.clip(np.median(eta_obs[np.isfinite(eta_obs)]), 1e-4, 0.5))
    eta_upper = float(np.clip(5.0 * np.nanmax(np.abs(eta_obs)), 0.02, 0.5))
    sim_ip = ip.Simulation2DNodal(
        mesh, survey=ip_survey, sigma=active_map * sigma, etaMap=active_map, storeJ=True
    )
    eta_std = _ip_standard_deviation(frame, eta_obs, settings)
    ip_data = data.Data(ip_survey, dobs=eta_obs, standard_deviation=eta_std)
    dmis_ip = data_misfit.L2DataMisfit(data=ip_data, simulation=sim_ip)
    reg_ip = regularization.WeightedLeastSquares(
        mesh,
        active_cells=active,
        reference_model=np.full(n_active, eta_background),
        alpha_s=1e-2,
        alpha_x=1.0,
        alpha_y=1.0,
    )
    opt_ip = optimization.ProjectedGNCG(
        maxIter=settings.max_iterations,
        lower=0.0,
        upper=eta_upper,
        maxIterLS=20,
        maxIterCG=30,
        tolCG=1e-4,
        tolG=1e-8,
        tolX=1e-10,
        tolF=1e-10,
        eps=1e-12,
    )
    history_ip = directives.SaveOutputEveryIteration(save_txt=False)
    runner_ip = inversion.BaseInversion(
        inverse_problem.BaseInvProblem(dmis_ip, reg_ip, opt_ip),
        directiveList=[
            directives.UpdateSensitivityWeights(threshold_value=0.1),
            directives.BetaEstimate_ByEig(beta0_ratio=100.0),
            directives.BetaSchedule(coolingFactor=2.0, coolingRate=1),
            directives.TargetMisfit(chifact=1.0),
            history_ip,
        ],
    )
    eta = runner_ip.run(np.full(n_active, eta_background))
    predicted_eta = sim_ip.dpred(eta)
    jacobian_ip = np.asarray(sim_ip.getJ(eta))
    sensitivity_ip = np.sqrt(np.sum(jacobian_ip**2, axis=0))

    # Readings with their fit and plotting positions.
    frame["k_geometric"] = k
    frame["rho_a_ohm_m"] = rho_a
    frame["r_predicted_ohm"] = predicted_r
    frame["rho_a_predicted_ohm_m"] = k * predicted_r
    frame["r_uncertainty_ohm"] = settings.dc_relative_error * np.abs(dobs) + floor
    frame["dc_normalised_residual"] = (dobs - predicted_r) / frame["r_uncertainty_ohm"]
    frame["m_predicted_mv_v"] = predicted_eta * 1000.0
    frame["m_uncertainty_mv_v"] = eta_std * 1000.0
    frame["ip_normalised_residual"] = (frame["m_mv_v"] - frame["m_predicted_mv_v"]) / frame[
        "m_uncertainty_mv_v"
    ]
    pseudo_x, pseudo_depth = pseudo_positions(frame)
    frame["pseudo_x_m"] = pseudo_x
    frame["pseudo_depth_m"] = pseudo_depth
    frame["pseudo_elevation_m"] = ground_of(pseudo_x) - pseudo_depth
    frame["separation_m"] = (
        separation[order] if len(separation) == len(order) else np.abs(xm - xa)[order]
    )
    frame.insert(0, "line_id", line_id)

    # Model cells inside the core: under the line, down to the modelled depth.
    centres = mesh.cell_centers[active]
    widths = mesh.h_gridded[active]
    ground = ground_of(centres[:, 0])
    in_core = (
        (centres[:, 0] >= x_min - 2 * spacing)
        & (centres[:, 0] <= x_max + 2 * spacing)
        & (centres[:, 1] >= ground - depth)
    )
    cells = pd.DataFrame(
        {
            "line_id": line_id,
            "along_m": centres[:, 0],
            "elevation_m": centres[:, 1],
            "depth_m": ground - centres[:, 1],
            "cell_m": widths[:, 0],
            "resistivity_ohm_m": 1.0 / sigma,
            "conductivity_s_m": sigma,
            "chargeability_mv_v": eta * 1000.0,
            "sensitivity_dc": sensitivity_dc,
            "sensitivity_ip": sensitivity_ip,
            "doi_index": doi,
            "in_core": in_core,
        }
    )
    cells = cells[in_core].reset_index(drop=True)
    zones, threshold = chargeable_zones(cells, settings)
    dc_rms = float(np.sqrt(np.mean(frame["dc_normalised_residual"] ** 2)))
    ip_rms = float(np.sqrt(np.mean(frame["ip_normalised_residual"] ** 2)))
    constrained = (
        float(np.mean(cells["doi_index"] <= settings.doi_threshold)) if len(cells) else float("nan")
    )
    metadata = {
        "line_id": line_id,
        "array": array,
        "readings": int(len(frame)),
        "electrodes": int(len(electrodes)),
        "electrode_spacing_m": spacing,
        "max_separation_m": float(separation.max()),
        "mesh": {
            "type": "TreeMesh 2D",
            "cells": int(mesh.nC),
            "active_cells": n_active,
            "core_cell_m": cell,
            "depth_m": depth,
            "padding_m": settings.padding_m,
        },
        "dc": {
            "data": "V/I (ohm) from the receiver file",
            "uncertainty": f"{settings.dc_relative_error:.0%} relative + {floor:.4g} ohm floor",
            "background_resistivity_ohm_m": background_rho,
            "iterations": dc_iterations,
            "phi_d": phi_d_dc,
            "target_phi_d": int(len(frame)),
            "normalised_rms": dc_rms,
            "rms_log10_rho_a": float(
                np.sqrt(
                    np.mean(
                        (np.log10(np.abs(rho_a)) - np.log10(np.abs(frame["rho_a_predicted_ohm_m"])))
                        ** 2
                    )
                )
            ),
            "history": dc_history,
            "regularisation": "WeightedLeastSquares (L2), alpha_s 0.01, reference = background, sensitivity weighted",
        },
        "ip": {
            "data": "total chargeability M (mV/V) / 1000, resistivity fixed at the DC model",
            "uncertainty": (
                f"{settings.ip_relative_error:.0%} relative + per-datum q above a "
                f"{settings.ip_noise_floor_mv_v:g} mV/V floor"
            ),
            "uncertainty_mv_v_median": float(np.median(eta_std) * 1000.0),
            "iterations": int(opt_ip.iter),
            "phi_d": float(dmis_ip(eta)),
            "target_phi_d": int(len(frame)),
            "normalised_rms": ip_rms,
            "history": _history(history_ip),
            "bounds": f"0 <= eta <= {eta_upper:.3g} (five times the largest apparent value)",
            "reference_mv_v": eta_background * 1000.0,
        },
        "depth_of_investigation": {
            "method": f"two smooth resistivity inversions with reference models background/{settings.doi_reference_factor:g} and background x {settings.doi_reference_factor:g}; index = |ln s1 - ln s2| / |ln ref1 - ln ref2|, clipped to [0, 1]",
            "threshold": settings.doi_threshold,
            "constrained_fraction_of_core": constrained,
        },
        "chargeable_zones": {"threshold_mv_v": threshold, "count": int(len(zones))},
        "caveat": CAVEAT,
        "notes": notes,
    }
    return LineInversion(
        line_id=line_id,
        array=array,
        readings=frame,
        cells=cells,
        zones=zones,
        metadata=metadata,
        notes=tuple(notes),
    )


def _history(directive) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for name in ("beta", "phi_d", "phi_m"):
        values = getattr(directive, name, None)
        try:
            out[name] = [float(v) for v in (values or [])]
        except (TypeError, ValueError):
            out[name] = []
    return out


def chargeable_zones(cells, settings: InversionSettings = InversionSettings()):
    """Connected runs of chargeable, data-constrained cells along the line, as a table.

    A zone is a contiguous stretch of chainage whose column holds at least one cell above the
    threshold and inside the depth of investigation; its depth range is that of those cells.
    """

    import pandas as pd

    if cells is None or not len(cells):
        return pd.DataFrame(), float("nan")
    good = cells[cells["doi_index"] <= settings.doi_threshold]
    values = good["chargeability_mv_v"].to_numpy(float) if len(good) else np.array([])
    threshold = (
        float(max(settings.chargeable_min_mv_v, np.percentile(values, 90)))
        if values.size
        else settings.chargeable_min_mv_v
    )
    hot = good[good["chargeability_mv_v"] >= threshold]
    if not len(hot):
        return pd.DataFrame(), threshold
    step = float(cells["cell_m"].min())
    columns = np.round(hot["along_m"].to_numpy(float) / step).astype(int)
    order = np.argsort(columns)
    columns = columns[order]
    hot = hot.iloc[order]
    breaks = np.flatnonzero(np.diff(columns) > 2) + 1
    rows = []
    for index, group_index in enumerate(np.split(np.arange(len(hot)), breaks)):
        group = hot.iloc[group_index]
        rows.append(
            {
                "zone_id": f"{cells['line_id'].iloc[0]}-IP{index + 1:02d}",
                "line_id": cells["line_id"].iloc[0],
                "along_from_m": float(group["along_m"].min() - group["cell_m"].max() / 2.0),
                "along_to_m": float(group["along_m"].max() + group["cell_m"].max() / 2.0),
                "depth_from_m": float(group["depth_m"].min() - group["cell_m"].max() / 2.0),
                "depth_to_m": float(group["depth_m"].max() + group["cell_m"].max() / 2.0),
                "chargeability_max_mv_v": float(group["chargeability_mv_v"].max()),
                "chargeability_mean_mv_v": float(group["chargeability_mv_v"].mean()),
                "resistivity_median_ohm_m": float(group["resistivity_ohm_m"].median()),
                "cells": int(len(group)),
                "threshold_mv_v": threshold,
            }
        )
    return pd.DataFrame(rows), threshold


# --------------------------------------------------------------------------- products


def chainage_mapper(stations):
    """``(easting, northing, elevation)`` of any chainage along a station polyline."""

    frame = stations.sort_values("station_m")
    chain = frame["station_m"].to_numpy(float)
    east = frame["easting"].to_numpy(float)
    north = frame["northing"].to_numpy(float)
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


def invert_delivered_lines(
    ip_support,
    output_dir: Path,
    *,
    data_prefix: str,
    target_epsg: int,
    settings: InversionSettings = InversionSettings(),
    terrain_of=None,
) -> IpInversionSupport | None:
    """Invert every delivered line whose receiver file is readable; write the products."""

    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import LineString, Polygon

    from mining_pipeline.core import vector_io

    if ip_support is None or not len(ip_support.lines):
        return None
    output_dir = Path(output_dir)
    results: list[LineInversion] = []
    outputs: list[Path] = []
    line_rows = []
    zone_frames = []
    cell_frames = []
    for line in ip_support.lines.to_dict("records"):
        line_id = str(line["line_id"])
        folder = Path(str(line.get("source_folder") or ""))
        raw_files = sorted(folder.glob(f"{line_id}*.bin")) if folder.is_dir() else []
        if not raw_files:
            continue
        stations = ip_support.stations[ip_support.stations["line_id"] == line_id]
        if len(stations) < 2:
            continue
        try:
            metadata, readings = read_elrec_bin(raw_files[0])
        except (OSError, ValueError, struct.error):
            continue
        mapper = chainage_mapper(stations)
        chain = stations.sort_values("station_m")["station_m"].to_numpy(float)
        ground = stations.sort_values("station_m")["elevation_m"].to_numpy(float)
        if not np.isfinite(ground).all():
            electrode_z = readings.groupby("x_a")["z_a"].first()
            ground = np.interp(
                chain, electrode_z.index.to_numpy(float), electrode_z.to_numpy(float)
            )
        if terrain_of is not None:
            e, n, _z = mapper(chain)
            sampled = np.asarray(terrain_of(e, n), dtype=float)
            ground = np.where(np.isfinite(sampled), sampled, ground)
        pad = np.arange(
            chain[0] - settings.padding_m - 200.0, chain[-1] + settings.padding_m + 200.0, 25.0
        )
        topo = np.c_[pad, np.interp(pad, chain, ground)]
        result = invert_line(
            readings,
            topo,
            line_id=line_id,
            settings=settings,
            station_spacing_m=float(line.get("electrode_spacing_m") or 0) or None,
        )
        result.metadata["instrument"] = metadata
        result.metadata["source_file"] = raw_files[0].name
        results.append(result)
        stem = output_dir / f"{data_prefix}{IP_INVERSION_SUFFIX}_{_token(line_id)}"
        e, n, _z = mapper(result.cells["along_m"].to_numpy(float))
        result.cells["easting"], result.cells["northing"] = e, n
        cells = result.cells
        cells.to_parquet(f"{stem}_Model_v01.parquet", index=False)
        e, n, _z = mapper(result.readings["pseudo_x_m"].to_numpy(float))
        result.readings["pseudo_easting"], result.readings["pseudo_northing"] = e, n
        readings_out = result.readings
        readings_out.to_parquet(f"{stem}_Data_v01.parquet", index=False)
        Path(f"{stem}_Metadata_v01.json").write_text(
            json.dumps(result.metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        outputs.extend(
            Path(p)
            for p in (
                f"{stem}_Model_v01.parquet",
                f"{stem}_Data_v01.parquet",
                f"{stem}_Metadata_v01.json",
            )
        )
        cell_frames.append(
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                cells,
                geometry=gpd.points_from_xy(cells["easting"], cells["northing"]),
                crs=f"EPSG:{target_epsg}",
            )
        )
        if len(result.zones):
            half = float(line.get("electrode_spacing_m") or 50.0) / 2.0
            geometries = []
            for zone in result.zones.to_dict("records"):
                xs = np.array([zone["along_from_m"], zone["along_to_m"]])
                ze, zn, _ = mapper(xs)
                dx, dy = ze[1] - ze[0], zn[1] - zn[0]
                length = math.hypot(dx, dy) or 1.0
                ox, oy = -dy / length * half, dx / length * half
                geometries.append(
                    Polygon(
                        [
                            (ze[0] + ox, zn[0] + oy),
                            (ze[1] + ox, zn[1] + oy),
                            (ze[1] - ox, zn[1] - oy),
                            (ze[0] - ox, zn[0] - oy),
                        ]
                    )
                )
            zones = result.zones
            centre_e, centre_n, _ = mapper((zones["along_from_m"] + zones["along_to_m"]) / 2.0)
            zones["easting"], zones["northing"] = centre_e, centre_n
            zone_frames.append(
                gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                    zones, geometry=geometries, crs=f"EPSG:{target_epsg}"
                )
            )
        line_rows.append(
            {
                "line_id": line_id,
                "array": result.array,
                "readings": result.metadata["readings"],
                "dc_normalised_rms": result.metadata["dc"]["normalised_rms"],
                "ip_normalised_rms": result.metadata["ip"]["normalised_rms"],
                "depth_m": result.metadata["mesh"]["depth_m"],
                "doi_constrained_fraction": result.metadata["depth_of_investigation"][
                    "constrained_fraction_of_core"
                ],
                "chargeable_zones": int(len(result.zones)),
                "chargeable_threshold_mv_v": result.metadata["chargeable_zones"]["threshold_mv_v"],
                "geometry": LineString(list(zip(*mapper(chain)[:2], strict=True))),
            }
        )
    if not results:
        return None
    package = output_dir / f"{data_prefix}{IP_INVERSION_SUFFIX}_v01.gpkg"
    package.unlink(missing_ok=True)
    vector_io.write_layer(
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            pd.DataFrame(line_rows), geometry="geometry", crs=f"EPSG:{target_epsg}"
        ),
        package,
        LINE_LAYER,
    )
    if zone_frames:
        vector_io.write_layer(
            gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                pd.concat(zone_frames, ignore_index=True),
                geometry="geometry",
                crs=f"EPSG:{target_epsg}",
            ),
            package,
            ZONE_LAYER,
        )
    vector_io.write_layer(
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            pd.concat(cell_frames, ignore_index=True),
            geometry="geometry",
            crs=f"EPSG:{target_epsg}",
        ),
        package,
        CELL_LAYER,
    )
    outputs.append(package)
    return IpInversionSupport(lines=tuple(results), geopackage=package, outputs=tuple(outputs))


def _token(text: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in text).strip("_")


def load_ip_inversion(directory: Path, prefix: str) -> IpInversionSupport | None:
    """The inverted lines written beside a campaign, or None."""

    import geopandas as gpd
    import pandas as pd

    directory = Path(directory)
    package = directory / f"{prefix}{IP_INVERSION_SUFFIX}_v01.gpkg"
    if not package.is_file():
        return None
    lines = []
    for metadata_path in sorted(
        directory.glob(f"{prefix}{IP_INVERSION_SUFFIX}_*_Metadata_v01.json")
    ):
        stem = str(metadata_path).removesuffix("_Metadata_v01.json")
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            readings = pd.read_parquet(f"{stem}_Data_v01.parquet")
            cells = pd.read_parquet(f"{stem}_Model_v01.parquet")
        except (OSError, ValueError):
            continue
        zones = pd.DataFrame()
        try:
            import fiona

            if ZONE_LAYER in fiona.listlayers(package):
                all_zones = gpd.read_file(package, layer=ZONE_LAYER)
                zones = all_zones[all_zones["line_id"] == metadata.get("line_id")]
        except Exception:  # noqa: BLE001
            zones = pd.DataFrame()
        lines.append(
            LineInversion(
                line_id=str(metadata.get("line_id", "")),
                array=str(metadata.get("array", "")),
                readings=readings,
                cells=cells,
                zones=zones,
                metadata=metadata,
                notes=tuple(metadata.get("notes", [])),
            )
        )
    if not lines:
        return None
    return IpInversionSupport(lines=tuple(lines), geopackage=package, outputs=(package,))
