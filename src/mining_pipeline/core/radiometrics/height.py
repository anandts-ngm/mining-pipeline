"""How onboard gamma-ray values fall with clearance, measured in the survey itself, and their normalisation.

There are no calibration-flight attenuation coefficients for this instrument, so the response is
measured twice in the data:
- **Repeated passes.** Records in one ground cell flown at different clearances share their
  ground, so their spread in log value against clearance is the response. This is the applied
  estimate, fitted only inside the normalisation window.
- **Climbs.** Take-offs and landings rise vertically over one spot, so the readings above the
  spot, relative to the reading on the ground there, are the response at each height. They are
  reported as a check; a pad's own composition makes them less general.

Clearances are scaled to the survey's reference air density (from pressure and housing
temperature) before fitting, so a coefficient reads "per metre at this survey's typical air"; its
STP equivalent is reported beside it. Values are normalised to the reference clearance with an
exponential law inside the window only, and the coefficient's uncertainty (never below a declared
floor) is carried into each value's uncertainty.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

#: Specific gas constant of dry air, J/(kg K), and the air density at STP (0 degC, 1013.25 hPa).
_R_DRY_AIR = 287.05
STP_DENSITY = 1.2929


def air_density(pressure_hpa, temperature_c) -> np.ndarray:
    """Dry-air density in kg/m3 from pressure and temperature."""

    return (
        np.asarray(pressure_hpa, dtype=float)
        * 100.0
        / (_R_DRY_AIR * (np.asarray(temperature_c, dtype=float) + 273.15))
    )


@dataclass(frozen=True)
class HeightResponse:
    """The fitted response of one quantity, in per metre at the reference air density."""

    quantity: str
    mu_per_m: float
    mu_interval: tuple[float, float]
    mu_stp_per_m: float
    climb_mu_per_m: float
    climb_mu_interval: tuple[float, float]
    #: The uncertainty carried into normalised values: the largest of the declared floor, the
    #: fit's interval half-width and the disagreement between the repeated-pass and climb fits.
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


def repeated_pass_fit(
    records: pd.DataFrame,
    value: str,
    *,
    cell_m: float,
    min_records: int,
    min_spread_m: float,
    samples: int,
    seed: int,
) -> dict:
    """The log slope against equivalent clearance within ground cells crossed at different heights."""

    usable = records[np.isfinite(records[value]) & (records[value] > 0)]
    cells = (
        np.floor(usable.x / cell_m).astype(np.int64).astype(str)
        + "_"
        + np.floor(usable.y / cell_m).astype(np.int64).astype(str)
    )
    grouped = usable.assign(cell=cells.to_numpy())
    stats = grouped.groupby("cell").equivalent_clearance_m.agg(["size", "min", "max"])
    keep = stats[
        (stats["size"] >= min_records) & ((stats["max"] - stats["min"]) >= min_spread_m)
    ].index
    chosen = grouped[grouped.cell.isin(keep)]
    if chosen.empty:
        return {
            "mu": float("nan"),
            "interval": (float("nan"), float("nan")),
            "cells": 0,
            "records": 0,
        }
    log_values = np.log(chosen[value].to_numpy(dtype=float))
    heights = chosen.equivalent_clearance_m.to_numpy(dtype=float)
    groups = chosen.cell.to_numpy()
    mu = _slope(log_values, heights, groups)
    frame = pd.DataFrame({"v": log_values, "h": heights, "g": groups})
    centred_v = (frame.v - frame.groupby("g").v.transform("mean")).to_numpy()
    centred_h = (frame.h - frame.groupby("g").h.transform("mean")).to_numpy()
    return {
        "mu": mu,
        "interval": _bootstrap(log_values, heights, groups, samples=samples, seed=seed),
        "cells": int(chosen.cell.nunique()),
        "records": len(chosen),
        # The share of the within-cell spread of log values the fitted law accounts for.
        "variance_explained": float(
            1 - np.sum((centred_v + mu * centred_h) ** 2) / np.sum(centred_v**2)
        ),
    }


def climbs(
    records: pd.DataFrame, *, radius_m: float, ground_clearance_m: float = 0.8
) -> pd.DataFrame:
    """Readings above each take-off or landing spot, with the spot's on-ground reading.

    A spot is the median position of a recording's first or last run of on-ground records.
    Readings within ``radius_m`` horizontally of it and above the ground are its climb.
    """

    rows = []
    for recording, group in records.groupby("recording", sort=False):
        group = group.sort_values("centre_time_ms")
        on_ground = (group.clearance_m < ground_clearance_m).to_numpy()
        positioned = np.isfinite(group.x.to_numpy()) & np.isfinite(group.clearance_m.to_numpy())
        if not (on_ground & positioned).any():
            continue
        runs = []
        index = np.flatnonzero(on_ground & positioned)
        breaks = np.flatnonzero(np.diff(index) > 1)
        for part in np.split(index, breaks + 1):
            if len(part) >= 3:
                runs.append(part)
        ends = (
            [("takeoff", runs[0]), ("landing", runs[-1])]
            if len(runs) > 1
            else [("takeoff", run) for run in runs]
        )
        for label, run in ends:
            spot = group.iloc[run]
            sx, sy = float(spot.x.median()), float(spot.y.median())
            near = np.hypot(group.x - sx, group.y - sy) <= radius_m
            above = near & (group.clearance_m >= ground_clearance_m)
            climb = group[above].copy()
            if climb.empty:
                continue
            climb["climb"] = f"{recording}:{label}"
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
    declared: float | None = None,
) -> HeightResponse:
    """The applied coefficient: declared, else repeated passes, else climbs, else none."""

    low, high = fit["interval"]
    if declared is not None:
        mu, basis = float(declared), "declared in the campaign settings; fits reported beside it"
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
    else:
        mu, basis = float("nan"), "no repeated passes or climbs to fit; height not normalised"
    spread = [floor_per_m]
    if np.isfinite(low) and np.isfinite(high):
        spread.append((high - low) / 2)
    for other in (fit["mu"], climb["mu"]):
        if np.isfinite(other) and np.isfinite(mu):
            spread.append(abs(other - mu))
    return HeightResponse(
        quantity=quantity,
        mu_per_m=float(mu),
        mu_interval=(float(low), float(high)),
        mu_stp_per_m=float(mu * STP_DENSITY / reference_density),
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
) -> dict[str, np.ndarray]:
    """Values at the reference clearance and each uncertainty component, all in the value's unit.

    factor = exp(mu (h - h_ref)). The counting sigma scales with the factor; the height term is
    the value times the factor times the coefficient's uncertainty over (h - h_ref) and the
    clearance uncertainty over mu, added in quadrature.
    """

    offset = equivalent_clearance_m - reference_m
    factor = np.exp(mu * offset)
    corrected = values * factor
    counting = sigma * factor
    height = np.abs(corrected) * np.hypot(delta_mu * offset, mu * np.asarray(clearance_sigma_m))
    return {
        "factor": factor,
        "value": corrected,
        "sigma_counting": counting,
        "sigma_height": height,
        "sigma": np.hypot(counting, height),
    }
