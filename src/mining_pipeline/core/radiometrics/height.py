"""How onboard gamma-ray values fall with clearance, measured in the survey itself, and their normalisation.

There are no calibration-flight attenuation coefficients for this instrument, so the response is
measured twice in the data:
- **Repeated passes.** Records in one ground cell flown at different clearances share their
  ground, so their spread in log value against clearance is the response. This is the applied
  estimate, fitted only inside the normalisation window.
- **Climbs.** Take-offs and landings rise vertically over one spot, so the readings above the
  spot, relative to the reading on the ground there, are the response at each height. They are
  reported as a check; a pad's own composition makes them less general.

The response has two terms, fitted jointly. The footprint clearance is the laser range averaged
along the track over the detector's footprint; its change moves the whole patch of ground the
detector sees. The local relief is the laser range less that average: a gully or knoll under the
laser, which moves only the nearest ground and so changes the count less per metre. On the 2026
Artsat survey the laser range alone gave slopes below the climbs (total count 0.0048 against
0.0057 per metre), while the footprint term agreed with them. The local term there was small:
clear of zero only for the total count, and smaller still on stricter record sets. It is fitted
and carried with its uncertainty rather than assumed away.

Heights are scaled to the survey's reference air density (from pressure and housing temperature)
before fitting, so a coefficient reads "per metre at this survey's typical air"; its STP
equivalent is reported beside it. Values are normalised to the reference clearance, with no
local relief, by an exponential law inside the window only. The coefficients' uncertainties (the
footprint one never below a declared floor) are carried into each value's uncertainty.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

#: Specific gas constant of dry air, J/(kg K).
_R_DRY_AIR = 287.05
#: A 5-95 % bootstrap interval spans this many standard deviations either side of a normal
#: estimate; half its width over this is the coefficient's one-sigma uncertainty.
_Z90 = 1.6448536269514722


def air_density(pressure_hpa, temperature_c) -> np.ndarray:
    """Dry-air density in kg/m3 from pressure and temperature."""

    return (
        np.asarray(pressure_hpa, dtype=float)
        * 100.0
        / (_R_DRY_AIR * (np.asarray(temperature_c, dtype=float) + 273.15))
    )


#: Dry-air density at STP (0 degC, 1013.25 hPa).
STP_DENSITY = float(air_density(1013.25, 0.0))


@dataclass(frozen=True)
class HeightResponse:
    """The fitted response of one quantity, in per metre at the reference air density."""

    quantity: str
    #: Footprint-clearance coefficient.
    mu_per_m: float
    mu_interval: tuple[float, float]
    mu_stp_per_m: float
    #: Local-relief coefficient (laser range less footprint clearance); zero when not fitted.
    mu_local_per_m: float
    mu_local_interval: tuple[float, float]
    delta_mu_local_per_m: float
    climb_mu_per_m: float
    climb_mu_interval: tuple[float, float]
    #: The one-sigma uncertainty carried into normalised values: the largest of the declared
    #: floor, the fit's bootstrap sigma and the disagreement between the repeated-pass and climb
    #: fits.
    delta_mu_per_m: float
    basis: str
    cells: int = 0
    cell_records: int = 0
    within_cell_variance_explained: float = float("nan")
    climbs: int = 0
    #: Mean climb readings relative to the ground below, by clearance bin, against the fitted law.
    climb_bins: tuple[dict, ...] = ()

    def as_dict(self) -> dict:
        """Plain values, with an unknown number (a fit that could not be made) as None."""

        return _known(asdict(self))


def _known(value):
    if isinstance(value, float):
        return value if np.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _known(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_known(item) for item in value]
    return value


def _slope(log_values: np.ndarray, heights: np.ndarray, groups: np.ndarray) -> float:
    frame = pd.DataFrame({"v": log_values, "h": heights, "g": groups})
    centred_v = frame.v - frame.groupby("g").v.transform("mean")
    centred_h = frame.h - frame.groupby("g").h.transform("mean")
    denominator = float(np.sum(centred_h**2))
    return float(-np.sum(centred_v * centred_h) / denominator) if denominator > 0 else float("nan")


def _bootstrap(log_values, heights, groups, *, samples: int, seed: int) -> tuple[float, float]:
    unique = np.unique(groups)
    if len(unique) < 3 or samples <= 0:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    members = {group: np.flatnonzero(groups == group) for group in unique}
    slopes = []
    for _ in range(samples):
        picked = rng.choice(unique, len(unique))
        index = np.concatenate([members[group] for group in picked])
        relabel = np.repeat(np.arange(len(picked)), [len(members[group]) for group in picked])
        slopes.append(_slope(log_values[index], heights[index], relabel))
    return (float(np.nanpercentile(slopes, 5)), float(np.nanpercentile(slopes, 95)))


def _within_cell(values: np.ndarray, groups: np.ndarray) -> np.ndarray:
    frame = pd.DataFrame({"v": values, "g": groups})
    return (frame.v - frame.groupby("g").v.transform("mean")).to_numpy()


def _joint(log_values, columns, groups) -> np.ndarray:
    """Coefficients (positive for a fall with height) of log value on the height terms, within cells."""

    y = _within_cell(log_values, groups)
    x = np.column_stack([_within_cell(column, groups) for column in columns])
    return -np.linalg.lstsq(x, y, rcond=None)[0]


def repeated_pass_fit(
    records: pd.DataFrame,
    value: str,
    *,
    cell_m: float,
    min_records: int,
    min_passes: int,
    min_spread_m: float,
    samples: int,
    seed: int,
) -> dict:
    """The response of log value to footprint clearance and to local relief, within ground cells.

    Records of one ground cell share their ground, so their spread in log value against height
    is the response. Two heights enter jointly: the footprint clearance
    (``equivalent_clearance_m``), whose change moves the whole patch the detector sees, and the
    local relief (``local_relief_m``, the laser range less the footprint clearance), a feature
    under the laser that moves only the nearest ground. A cell counts when its records reach
    ``min_records``, come from at least ``min_passes`` passes and their laser ranges span at
    least ``min_spread_m``. A pass is a run of a recording's records, in time, inside the cell:
    one pass over relief changes the ground as well as the height, so it is not a repeat.
    """

    usable = records[np.isfinite(records[value]) & (records[value] > 0)]
    local = (
        usable.local_relief_m.to_numpy(dtype=float)
        if "local_relief_m" in usable
        else np.zeros(len(usable))
    )
    usable = usable.assign(local_relief_m=local, laser_m=usable.equivalent_clearance_m + local)
    cells = (
        np.floor(usable.x / cell_m).astype(np.int64).astype(str)
        + "_"
        + np.floor(usable.y / cell_m).astype(np.int64).astype(str)
    )
    grouped = usable.assign(cell=cells.to_numpy()).sort_values(
        ["recording", "centre_time_ms"], kind="stable"
    )
    entered = (grouped.cell != grouped.cell.shift()) | (
        grouped.recording != grouped.recording.shift()
    )
    grouped = grouped.assign(traverse=entered.cumsum())
    stats = grouped.groupby("cell").agg(
        size=("laser_m", "size"),
        low=("laser_m", "min"),
        high=("laser_m", "max"),
        passes=("traverse", "nunique"),
    )
    keep = stats[
        (stats["size"] >= min_records)
        & (stats["passes"] >= min_passes)
        & ((stats["high"] - stats["low"]) >= min_spread_m)
    ].index
    chosen = grouped[grouped.cell.isin(keep) & np.isfinite(grouped.equivalent_clearance_m)]
    empty = {
        "mu": float("nan"),
        "interval": (float("nan"), float("nan")),
        "mu_local": float("nan"),
        "local_interval": (float("nan"), float("nan")),
        "cells": 0,
        "records": 0,
    }
    if chosen.empty:
        return empty
    log_values = np.log(chosen[value].to_numpy(dtype=float))
    groups = chosen.cell.to_numpy()
    columns = [chosen.equivalent_clearance_m.to_numpy(dtype=float)]
    # Without local relief inside the cells (a smooth flight, or no laser detail) only the
    # footprint term can be fitted.
    with_local = (
        float(np.sum(_within_cell(chosen.local_relief_m.to_numpy(dtype=float), groups) ** 2)) > 0
    )
    if with_local:
        columns.append(chosen.local_relief_m.to_numpy(dtype=float))
    coefficients = _joint(log_values, columns, groups)
    centred = _within_cell(log_values, groups)
    predicted = sum(
        -c * _within_cell(column, groups) for c, column in zip(coefficients, columns, strict=True)
    )
    intervals = [(float("nan"), float("nan"))] * len(columns)
    unique = np.unique(groups)
    if samples > 0 and len(unique) >= 3:
        rng = np.random.default_rng(seed)
        members = {group: np.flatnonzero(groups == group) for group in unique}
        draws = []
        for _ in range(samples):
            picked = rng.choice(unique, len(unique))
            index = np.concatenate([members[group] for group in picked])
            relabel = np.repeat(np.arange(len(picked)), [len(members[group]) for group in picked])
            draws.append(_joint(log_values[index], [column[index] for column in columns], relabel))
        low, high = np.nanpercentile(np.array(draws), [5, 95], axis=0)
        intervals = [(float(a), float(b)) for a, b in zip(low, high, strict=True)]
    return {
        "mu": float(coefficients[0]),
        "interval": intervals[0],
        "mu_local": float(coefficients[1]) if with_local else float("nan"),
        "local_interval": intervals[1] if with_local else (float("nan"), float("nan")),
        "cells": int(chosen.cell.nunique()),
        "records": len(chosen),
        # The share of the within-cell spread of log values the fitted law accounts for.
        "variance_explained": float(1 - np.sum((centred - predicted) ** 2) / np.sum(centred**2)),
    }


def climbs(
    records: pd.DataFrame, *, radius_m: float, ground_clearance_m: float = 0.8
) -> pd.DataFrame:
    """Readings above each take-off or landing spot, with the spot's on-ground reading.

    A spot is the median position of a run of at least three positioned on-ground records. The
    airborne records just after the run that stay within ``radius_m`` of the spot are its
    take-off; those just before it, its landing. Each record joins at most one climb, so a
    recording that takes off from and lands on the same pad gives two climbs, each against the
    ground reading taken next to it in time.
    """

    rows = []
    for recording, group in records.groupby("recording", sort=False):
        group = group.sort_values("centre_time_ms")
        x, y = group.x.to_numpy(dtype=float), group.y.to_numpy(dtype=float)
        on_ground = (group.clearance_m.to_numpy(dtype=float) < ground_clearance_m) & np.isfinite(x)
        index = np.flatnonzero(on_ground)
        runs = [
            part
            for part in np.split(index, np.flatnonzero(np.diff(index) > 1) + 1)
            if len(part) >= 3
        ]
        taken = np.zeros(len(group), dtype=bool)
        for number, run in enumerate(runs):
            spot = group.iloc[run]
            near = np.hypot(x - np.median(x[run]), y - np.median(y[run])) <= radius_m
            airborne_near = near & ~on_ground
            for label, step, edge in (("landing", -1, run[0]), ("takeoff", 1, run[-1])):
                picked = []
                position = edge + step
                while 0 <= position < len(group) and airborne_near[position]:
                    if not taken[position]:
                        picked.append(position)
                    position += step
                if not picked:
                    continue
                taken[picked] = True
                climb = group.iloc[sorted(picked)].copy()
                climb["climb"] = f"{recording}:{label}:{number}"
                for column in ("k40_bq_kg", "u238_bq_kg", "th232_bq_kg", "tc_cps"):
                    climb[f"{column}_ground"] = float(spot[column].mean())
                rows.append(climb)
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()


def climb_fit(
    climb_records: pd.DataFrame,
    value: str,
    *,
    window_m: tuple[float, float],
    samples: int,
    seed: int,
) -> dict:
    if climb_records.empty:
        return {"mu": float("nan"), "interval": (float("nan"), float("nan")), "climbs": 0}
    inside = climb_records[
        climb_records.clearance_m.between(*window_m)
        & np.isfinite(climb_records.equivalent_clearance_m)
        & (climb_records[value] > 0)
        & (climb_records[f"{value}_ground"] > 0)
    ]
    if inside.climb.nunique() < 3:
        return {
            "mu": float("nan"),
            "interval": (float("nan"), float("nan")),
            "climbs": int(inside.climb.nunique()),
        }
    log_values = np.log(
        inside[value].to_numpy(dtype=float) / inside[f"{value}_ground"].to_numpy(dtype=float)
    )
    heights = inside.equivalent_clearance_m.to_numpy(dtype=float)
    groups = inside.climb.to_numpy()
    return {
        "mu": _slope(log_values, heights, groups),
        "interval": _bootstrap(log_values, heights, groups, samples=samples, seed=seed),
        "climbs": int(inside.climb.nunique()),
    }


def climb_bins(
    climb_records: pd.DataFrame, value: str, mu: float, reference_m: float
) -> tuple[dict, ...]:
    """Mean climb readings relative to the ground, by clearance bin, beside the fitted law.

    The law is anchored on the climbs' own mean at the reference bin, so the comparison shows
    the shape of the response, not the pads' difference from their surroundings.
    """

    if climb_records.empty:
        return ()
    usable = climb_records[(climb_records[value] > 0) & (climb_records[f"{value}_ground"] > 0)]
    relative = usable[value] / usable[f"{value}_ground"]
    edges = [0.8, 6, 12, 18, 24, 30, 40, 60]
    bins = pd.cut(usable.clearance_m, edges)
    table = relative.groupby(bins, observed=True).agg(["mean", "sem", "size"])
    heights = usable.equivalent_clearance_m.groupby(bins, observed=True).mean()
    if table.empty:
        return ()
    anchor_bin = min(table.index, key=lambda item: abs(item.mid - reference_m))
    anchor = float(table.loc[anchor_bin, "mean"]) / float(
        np.exp(-mu * (heights[anchor_bin] - reference_m))
    )
    return tuple(
        {
            "clearance_m": f"{interval.left:g}-{interval.right:g}",
            "mean_equivalent_clearance_m": float(heights[interval]),
            "relative_to_ground": float(row["mean"]),
            "standard_error": float(row["sem"]) if np.isfinite(row["sem"]) else None,
            "records": int(row["size"]),
            "fitted_law": float(anchor * np.exp(-mu * (heights[interval] - reference_m))),
        }
        for interval, row in table.iterrows()
    )


def response(
    quantity: str,
    fit: dict,
    climb: dict,
    *,
    floor_per_m: float,
    reference_density: float,
    bins: tuple[dict, ...] = (),
    declared_stp: float | None = None,
) -> HeightResponse:
    """The applied coefficient: declared, else repeated passes, else climbs, else none.

    A declared coefficient is per metre at STP and is scaled to the reference air density.
    Interval half-widths enter the uncertainty as one sigma.
    """

    low, high = fit["interval"]
    mu_local = fit.get("mu_local", float("nan"))
    local_low, local_high = fit.get("local_interval", (float("nan"), float("nan")))
    if declared_stp is not None:
        mu = float(declared_stp) * reference_density / STP_DENSITY
        basis = (
            "declared at STP in the campaign settings and scaled to the reference air density; "
            "fits reported beside it"
        )
    elif np.isfinite(fit["mu"]):
        mu = fit["mu"]
        basis = (
            "repeated passes over the same ground cells inside the normalisation window; "
            "climbs reported as a check"
        )
    elif np.isfinite(climb["mu"]):
        mu, (low, high) = climb["mu"], climb["interval"]
        basis = (
            "climbs over take-off and landing spots; no ground cell was crossed at enough heights"
        )
        mu_local = float("nan")
    else:
        mu, basis = float("nan"), "no repeated passes or climbs to fit; height not normalised"
    spread = [floor_per_m]
    if np.isfinite(low) and np.isfinite(high):
        spread.append((high - low) / (2 * _Z90))
    for other in (fit["mu"], climb["mu"]):
        if np.isfinite(other) and np.isfinite(mu):
            spread.append(abs(other - mu))
    return HeightResponse(
        quantity=quantity,
        mu_per_m=float(mu),
        mu_interval=(float(low), float(high)),
        mu_stp_per_m=float(mu * STP_DENSITY / reference_density),
        mu_local_per_m=float(mu_local) if np.isfinite(mu_local) else 0.0,
        mu_local_interval=(float(local_low), float(local_high)),
        delta_mu_local_per_m=float((local_high - local_low) / (2 * _Z90))
        if np.isfinite(local_low) and np.isfinite(local_high)
        else 0.0,
        climb_mu_per_m=float(climb["mu"]),
        climb_mu_interval=(float(climb["interval"][0]), float(climb["interval"][1])),
        delta_mu_per_m=float(max(spread)),
        basis=basis,
        cells=int(fit.get("cells", 0)),
        cell_records=int(fit.get("records", 0)),
        within_cell_variance_explained=float(fit.get("variance_explained", float("nan"))),
        climbs=int(climb.get("climbs", 0)),
        climb_bins=bins,
    )


def normalise(
    values: np.ndarray,
    sigma: np.ndarray,
    equivalent_clearance_m: np.ndarray,
    *,
    mu: float,
    delta_mu: float,
    reference_m: float,
    clearance_sigma_m: np.ndarray | float,
    local_relief_m: np.ndarray | float = 0.0,
    mu_local: float = 0.0,
    delta_mu_local: float = 0.0,
) -> dict[str, np.ndarray]:
    """Values at the reference clearance with no local relief, and each uncertainty component.

    factor = exp(mu (h - h_ref) + mu_local r), where r is the local relief. The counting sigma
    scales with the factor. The height term is the value times the factor times, in quadrature:
    the footprint coefficient's uncertainty over (h - h_ref), the local coefficient's over r, and
    the clearance uncertainty over mu. All are in the value's unit.
    """

    offset = equivalent_clearance_m - reference_m
    relief = np.asarray(local_relief_m, dtype=float)
    factor = np.exp(mu * offset + mu_local * relief)
    corrected = values * factor
    counting = sigma * factor
    relative = np.sqrt(
        (delta_mu * offset) ** 2
        + (delta_mu_local * relief) ** 2
        + (mu * np.asarray(clearance_sigma_m)) ** 2
    )
    height = np.abs(corrected) * relative
    return {
        "factor": factor,
        "value": corrected,
        "sigma_counting": counting,
        "sigma_height": height,
        "sigma": np.hypot(counting, height),
    }
