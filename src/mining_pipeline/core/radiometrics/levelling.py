"""Flight levelling of gamma-ray values from crossovers, applied only where it is shown to help.

A crossover compares two lines where they cross: the mean of each line's accepted, height-
normalised records within ``crossover_half_window_records`` of the crossing. K, eTh and the total
count are compared on the log scale, where a gain-like level error (soil moisture, a height or
density bias, a background change) is an offset, and eU additively.

The levelled unit is the flight (recording): a level change that is not geological comes from
what changes between flights, and a flight's lines share it. Two things besides counting noise
separate the two means at a crossover. The flights' levels differ, and the two lines' windows
cover different ground around the crossing. Both are measured in the crossovers themselves: the
crossover residual is modelled as the difference of two flight offsets, Gaussian with spread
omega, plus an error with the counting variance and a spatial variance tau squared. Omega and
tau are fitted by maximum likelihood, with the offsets integrated out, and reported with
profile-likelihood intervals. The offsets applied are their best linear unbiased predictions
(``survey_lines.solve_offsets`` with ``prior_sigma``), which stay near zero for a flight that few
or noisy crossovers measure.

A quantity is levelled only when the flight levels are significant (the likelihood ratio for
omega = 0 above the 5 % point of the 50:50 mixture of chi-square with 0 and 1 degrees of
freedom) and offsets fitted without a fold of crossovers bring that fold's misfit down. eU is
assessed but never levelled: without a radon measurement, an eU level difference between flights
cannot be told from a change in airborne radon.
"""

from __future__ import annotations

import math
from typing import NamedTuple

import numpy as np
import pandas as pd
from scipy import linalg, optimize
from shapely import STRtree

from mining_pipeline.core import survey_lines
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings

#: Levelled quantity -> (record column, its counting sigma column, scale, levelling unit).
QUANTITIES = {
    "k": ("k_pct", "k_pct_sigma_counting", "log", "k_ln"),
    "eth": ("eth_ppm", "eth_ppm_sigma_counting", "log", "eth_ln"),
    "tc": ("tc_cps_at_reference", "tc_cps_at_reference_sigma_counting", "log", "tc_ln"),
    "eu": ("eu_ppm", "eu_ppm_sigma_counting", "additive", "eu_ppm"),
}
NOT_LEVELLED = frozenset({"eu"})
#: 5 % point of the 50:50 mixture of chi-square(0) and chi-square(1): the null omega = 0 lies on
#: the boundary of the parameter space.
LIKELIHOOD_RATIO_5_PERCENT = 2.705543454095404
#: 95 % profile-likelihood interval: twice the log-likelihood drop of chi-square(1) at 95 %.
PROFILE_95 = 3.841458820694124


def crossings(records: pd.DataFrame, lines) -> pd.DataFrame:
    """Every crossing of a tie with its block's production lines, and of lines of different blocks.

    ``records`` are the records on lines (``line_id``). Ties cross their own block's production
    lines (``survey_lines.tie_crossings``); lines of different blocks cross wherever they meet,
    which joins blocks flown in different directions over the same ground.
    """

    on_lines = records[records.line_id.notna()]
    ties = survey_lines.tie_crossings(
        on_lines, lines, x_column="x", y_column="y", time_column="centre_time_ms"
    )
    rows = [
        {
            "line_a": item.line_id,
            "line_b": item.tie_id,
            "kind": "tie",
            "x": item.x,
            "y": item.y,
            "position_a": item.line_position,
            "position_b": item.tie_position,
            "distance_a_m": item.line_distance_m,
            "distance_b_m": item.tie_distance_m,
        }
        for item in ties.itertuples()
    ]
    tracks = {}
    for line_id, part in on_lines.groupby("line_id", sort=False):
        part = part.sort_values("centre_time_ms", kind="stable")
        tracks[line_id] = survey_lines.Track(part.x, part.y)
    geometries = lines.geometry.to_numpy()
    tree = STRtree(geometries)
    identifiers = lines.line_id.to_numpy()
    blocks = lines.block_id.to_numpy()
    for left, geometry in enumerate(geometries):
        for right in tree.query(geometry, predicate="intersects"):
            right = int(right)
            if right <= left or blocks[left] == blocks[right]:
                continue
            for crossing in survey_lines.track_crossings(
                tracks[identifiers[left]], tracks[identifiers[right]]
            ):
                rows.append(
                    {
                        "line_a": identifiers[left],
                        "line_b": identifiers[right],
                        "kind": "block",
                        "x": crossing.x,
                        "y": crossing.y,
                        "position_a": crossing.first.position,
                        "position_b": crossing.second.position,
                        "distance_a_m": crossing.first.distance_m,
                        "distance_b_m": crossing.second.distance_m,
                    }
                )
    columns = [
        "line_a",
        "line_b",
        "kind",
        "x",
        "y",
        "position_a",
        "position_b",
        "distance_a_m",
        "distance_b_m",
    ]
    return pd.DataFrame(rows, columns=columns)


def crossover_values(records: pd.DataFrame, lines, settings: RadiometricSettings) -> pd.DataFrame:
    """Crossings with each quantity's residual and counting uncertainty in its levelling unit.

    Each side is the mean of the line's accepted records within ``crossover_half_window_records``
    of the crossing, in the line's time order; a side with fewer than ``crossover_min_records``
    leaves the crossover without values. On the log scale the residual is the difference of the
    logs of the two means, so a record at or below zero is averaged, not dropped.

    A window reaches at most halfway to the next crossing on its line, so no record serves two
    crossovers. A tie crosses production lines a line spacing apart, and windows wider than
    that would share most of their records; their errors would then be correlated, and the
    flight-level fit, which takes crossover errors as independent, would read that correlation
    as levels of the flights the tie crosses.
    """

    table = crossings(records, lines)
    flight = dict(zip(lines.line_id, lines.recording, strict=True))
    block = dict(zip(lines.line_id, lines.block_id, strict=True))
    table["flight_a"] = table.line_a.map(flight)
    table["flight_b"] = table.line_b.map(flight)
    table["block_id"] = table.line_a.map(block)
    ordered = {
        line_id: part.sort_values("centre_time_ms", kind="stable")
        for line_id, part in records[records.line_id.notna()].groupby("line_id", sort=False)
    }
    centres = pd.concat(
        [
            pd.DataFrame({"line_id": table.line_a, "centre": table.position_a.round()}),
            pd.DataFrame({"line_id": table.line_b, "centre": table.position_b.round()}),
        ]
    )
    on_line = {
        line_id: np.sort(part.centre.to_numpy(dtype=float))
        for line_id, part in centres.groupby("line_id", sort=False)
    }

    def side(line_id, position):
        part = ordered[line_id]
        centre = int(round(position))
        others = on_line[line_id]
        gaps = np.abs(others - centre)
        # The crossing itself is among the line's crossings once; a second crossing at the same
        # record leaves no room for either window.
        nearest = np.sort(gaps)[1] if len(gaps) > 1 else np.inf
        half = int(min(settings.crossover_half_window_records, (nearest - 1) // 2))
        if half < 0:
            return part.iloc[:0]
        window = part.iloc[max(0, centre - half) : centre + half + 1]
        return window[window.accepted.to_numpy(dtype=bool)]

    sides = [
        (side(a, pa), side(b, pb))
        for a, b, pa, pb in zip(
            table.line_a, table.line_b, table.position_a, table.position_b, strict=True
        )
    ]
    table["records_a"] = [len(a) for a, _ in sides]
    table["records_b"] = [len(b) for _, b in sides]
    enough = (table.records_a >= settings.crossover_min_records) & (
        table.records_b >= settings.crossover_min_records
    )
    for column, sigma, scale, unit in QUANTITIES.values():
        residual = np.full(len(table), np.nan)
        counting = np.full(len(table), np.nan)
        for row, (a, b) in enumerate(sides):
            if not enough.iloc[row]:
                continue
            mean_a, mean_b = float(a[column].mean()), float(b[column].mean())
            sigma_a = float(np.sqrt(np.sum(a[sigma].to_numpy(dtype=float) ** 2))) / len(a)
            sigma_b = float(np.sqrt(np.sum(b[sigma].to_numpy(dtype=float) ** 2))) / len(b)
            if scale == "additive":
                residual[row] = mean_a - mean_b
                counting[row] = math.hypot(sigma_a, sigma_b)
            elif mean_a > 0 and mean_b > 0:
                residual[row] = math.log(mean_a) - math.log(mean_b)
                counting[row] = math.hypot(sigma_a / mean_a, sigma_b / mean_b)
        table[f"residual_{unit}"] = residual
        table[f"counting_uncertainty_{unit}"] = counting
    return table


class _Fit(NamedTuple):
    tau: float
    omega: float
    negative_log: float


class _Likelihood:
    """Gaussian likelihood of crossover residuals given flight-level and spatial spreads."""

    def __init__(self, residuals, counting, first, second):
        self.residuals = np.asarray(residuals, dtype=float)
        self.counting2 = np.asarray(counting, dtype=float) ** 2
        flights = sorted(set(first) | set(second))
        index = {flight: position for position, flight in enumerate(flights)}
        design = np.zeros((len(self.residuals), len(flights)))
        for row, (a, b) in enumerate(zip(first, second, strict=True)):
            design[row, index[a]] += 1.0
            design[row, index[b]] -= 1.0
        self.gram = design @ design.T
        self.bound = 4.0 * (float(np.std(self.residuals)) or 1e-6) + float(
            np.sqrt(self.counting2.max())
        )

    def negative_log(self, tau: float, omega: float) -> float:
        covariance = omega**2 * self.gram + np.diag(self.counting2 + tau**2)
        factor = linalg.cho_factor(covariance, lower=True, check_finite=False)
        logdet = 2.0 * float(np.sum(np.log(np.diag(factor[0]))))
        quadratic = float(self.residuals @ linalg.cho_solve(factor, self.residuals))
        return 0.5 * (logdet + quadratic)

    def _pair(self, which: str, held: float, free: float) -> tuple[float, float]:
        return (held, free) if which == "tau" else (free, held)

    def profile(self, which: str, held: float) -> _Fit:
        """The best fit with ``which`` (``tau`` or ``omega``) held at ``held``."""

        found = optimize.minimize_scalar(
            lambda free: self.negative_log(*self._pair(which, held, free)),
            bounds=(0.0, self.bound),
            method="bounded",
        )
        tau, omega = self._pair(which, held, float(found.x))
        return _Fit(tau, omega, float(found.fun))

    def fit(self) -> _Fit:
        """Maximum-likelihood tau and omega."""

        start = 0.5 * float(np.std(self.residuals))
        found = optimize.minimize(
            lambda value: self.negative_log(abs(value[0]), abs(value[1])),
            (start, start),
            method="Nelder-Mead",
            options={"xatol": 1e-6, "fatol": 1e-9, "maxiter": 4000},
        )
        # Nelder-Mead can stall short of a boundary, so a fit with either spread at zero is
        # compared too.
        candidates = [
            _Fit(abs(float(found.x[0])), abs(float(found.x[1])), float(found.fun)),
            self.profile("tau", 0.0),
            self.profile("omega", 0.0),
        ]
        return min(candidates, key=lambda item: item.negative_log)

    def interval(self, which: str, best: _Fit) -> tuple[float, float]:
        """95 % profile-likelihood interval of ``which`` (``tau`` or ``omega``)."""

        value = best.tau if which == "tau" else best.omega

        def excess(candidate: float) -> float:
            return (
                2.0 * (self.profile(which, candidate).negative_log - best.negative_log) - PROFILE_95
            )

        low = 0.0
        if value > 0 and excess(0.0) > 0:
            low = float(optimize.brentq(excess, 0.0, value, xtol=1e-7))
        high_bound = max(value, 1e-4) * 2.0
        while excess(high_bound) < 0 and high_bound < 10.0:
            high_bound *= 2.0
        high = float(optimize.brentq(excess, value, high_bound, xtol=1e-7))
        return low, high


def _shrunk_offsets(table, unit: str, tau: float, omega: float) -> dict[str, float]:
    between = table[table.flight_a != table.flight_b]
    if between.empty or omega <= 0:
        return {}
    uncertainty = np.sqrt(
        between[f"counting_uncertainty_{unit}"].to_numpy(dtype=float) ** 2 + tau**2
    )
    return survey_lines.solve_offsets(
        between.flight_a,
        between.flight_b,
        between[f"residual_{unit}"],
        uncertainty,
        prior_sigma=omega,
    )


def _misfit(table, unit: str, tau: float, offsets: dict[str, float]) -> float:
    residual = table[f"residual_{unit}"].to_numpy(dtype=float) + np.array(
        [
            offsets.get(a, 0.0) - offsets.get(b, 0.0)
            for a, b in zip(table.flight_a, table.flight_b, strict=True)
        ]
    )
    error = np.sqrt(table[f"counting_uncertainty_{unit}"].to_numpy(dtype=float) ** 2 + tau**2)
    return survey_lines.rms(residual / error)


def _held_out(table, unit: str, folds: int, seed: int) -> dict:
    """Misfit of each fold of crossovers with and without offsets fitted on the other folds."""

    rng = np.random.default_rng(seed)
    assignment = rng.permutation(np.arange(len(table)) % folds)
    without, with_offsets = [], []
    for fold in range(folds):
        train, test = table[assignment != fold], table[assignment == fold]
        if test.empty or len(train) < 3:
            continue
        fit = _Likelihood(
            train[f"residual_{unit}"],
            train[f"counting_uncertainty_{unit}"],
            train.flight_a,
            train.flight_b,
        ).fit()
        offsets = _shrunk_offsets(train, unit, fit.tau, fit.omega)
        error = np.sqrt(
            test[f"counting_uncertainty_{unit}"].to_numpy(dtype=float) ** 2 + fit.tau**2
        )
        residual = test[f"residual_{unit}"].to_numpy(dtype=float)
        shift = np.array(
            [
                offsets.get(a, 0.0) - offsets.get(b, 0.0)
                for a, b in zip(test.flight_a, test.flight_b, strict=True)
            ]
        )
        without.append(residual / error)
        with_offsets.append((residual + shift) / error)
    if not without:
        return {"folds": 0, "misfit_without": None, "misfit_with": None}
    return {
        "folds": folds,
        "misfit_without": survey_lines.rms(np.concatenate(without)),
        "misfit_with": survey_lines.rms(np.concatenate(with_offsets)),
    }


def flight_frame(lines) -> pd.DataFrame:
    """One row per flight with lines: ``line_id`` (the flight) and the block it flew most of."""

    longest = lines.groupby(["recording", "block_id"]).length_m.sum().reset_index()
    longest = longest.sort_values(["recording", "length_m"], ascending=[True, False])
    first = longest.drop_duplicates("recording")
    return pd.DataFrame(
        {"line_id": first.recording.to_numpy(), "block_id": first.block_id.to_numpy()}
    )


def level(table: pd.DataFrame, lines, settings: RadiometricSettings) -> dict:
    """Assess and, where it helps, level each quantity by flight. Returns the levelling report.

    The report holds, per quantity, the fitted spreads with their intervals, the likelihood
    ratio, the held-out misfits, whether offsets are applied, the offsets and the block verdicts
    from ``survey_lines.levelling_verdicts``.
    """

    flights = flight_frame(lines)
    report: dict = {"flights": len(flights), "quantities": {}}
    for name, (_column, _sigma, scale, unit) in QUANTITIES.items():
        usable = table[np.isfinite(table[f"residual_{unit}"])].reset_index(drop=True)
        entry: dict = {"unit": unit, "scale": scale, "crossovers": len(usable)}
        if len(usable) < 3:
            entry.update({"applied": False, "reason": "fewer than three crossovers with values"})
            report["quantities"][name] = entry
            continue
        likelihood = _Likelihood(
            usable[f"residual_{unit}"],
            usable[f"counting_uncertainty_{unit}"],
            usable.flight_a,
            usable.flight_b,
        )
        best = likelihood.fit()
        tau, omega = best.tau, best.omega
        ratio = 2.0 * (likelihood.profile("omega", 0.0).negative_log - best.negative_log)
        held_out = _held_out(usable, unit, settings.levelling_folds, settings.seed)
        offsets = _shrunk_offsets(usable, unit, tau, omega)
        improves = (
            held_out["misfit_with"] is not None
            and held_out["misfit_with"] < held_out["misfit_without"]
        )
        applied = name not in NOT_LEVELLED and ratio > LIKELIHOOD_RATIO_5_PERCENT and improves
        reason = (
            "eU is assessed, not levelled: without a radon measurement an eU level cannot be "
            "told from airborne radon"
            if name in NOT_LEVELLED
            else "flight levels significant and held-out misfit reduced"
            if applied
            else "flight levels not significant"
            if ratio <= LIKELIHOOD_RATIO_5_PERCENT
            else "held-out misfit not reduced"
        )
        used = offsets if applied else {}
        evidence = usable.assign(
            line_a=usable.flight_a,
            line_b=usable.flight_b,
            **{
                f"spatial_uncertainty_{unit}": tau,
                f"uncertainty_{unit}": np.sqrt(
                    usable[f"counting_uncertainty_{unit}"] ** 2 + tau**2
                ),
            },
        )
        evidence[f"residual_after_{unit}"] = survey_lines.crossover_residuals_after(
            evidence, used, residual_column=f"residual_{unit}"
        )
        _status, blocks = survey_lines.levelling_verdicts(
            evidence,
            flights,
            unit=unit,
            uncertainty_factor=settings.levelling_tolerance_factor,
            uncertainty_terms=("counting", "spatial"),
        )
        entry.update(
            {
                "tau": tau,
                "tau_interval_95": likelihood.interval("tau", best),
                "omega": omega,
                "omega_interval_95": likelihood.interval("omega", best),
                "likelihood_ratio_omega_zero": ratio,
                "held_out": held_out,
                "misfit_before": _misfit(usable, unit, tau, {}),
                "misfit_after": _misfit(usable, unit, tau, used),
                "applied": applied,
                "reason": reason,
                "offsets": offsets,
                "blocks": blocks,
                "verdict": survey_lines.campaign_level_verdict(blocks),
            }
        )
        report["quantities"][name] = entry
    return report


def common_factor(report: dict, records: pd.DataFrame) -> dict:
    """How the flights' fitted offsets agree across quantities and follow clearance and air.

    A level shared by K, eTh and the total count, and following a flight's clearance or air
    density, points to a height or density bias that belongs in the height normalisation rather
    than in levelling.
    """

    accepted = records[records.accepted.astype(bool)]
    per_flight = pd.DataFrame(
        {
            name: pd.Series(entry.get("offsets", {}), dtype=float)
            for name, entry in report["quantities"].items()
            if name not in NOT_LEVELLED
        }
    )
    per_flight["median_footprint_clearance_m"] = accepted.groupby(
        "recording"
    ).footprint_clearance_m.median()
    per_flight["median_air_density_kg_m3"] = accepted.groupby(
        "recording"
    ).air_density_kg_m3.median()
    per_flight = per_flight.dropna()
    if len(per_flight) < 3:
        return {"flights": len(per_flight), "correlation": None}
    correlation = per_flight.corr()
    return {
        "flights": len(per_flight),
        "correlation": {
            row: {column: float(correlation.loc[row, column]) for column in correlation.columns}
            for row in correlation.index
        },
    }


def apply(records: pd.DataFrame, report: dict) -> pd.DataFrame:
    """Levelled copies of each quantity: ``<column>_levelled`` with its scaled sigmas.

    A quantity that is not levelled is copied unchanged, so later steps read one set of columns.
    """

    out = records.copy()
    for name, (column, _sigma, scale, _unit) in QUANTITIES.items():
        entry = report["quantities"].get(name, {})
        offsets = entry.get("offsets", {}) if entry.get("applied") else {}
        shift = out.recording.map(offsets).fillna(0.0).to_numpy(dtype=float)
        out[f"level_offset_{name}"] = shift
        factor = np.exp(shift) if scale == "log" else None
        for suffix in ("", "_sigma_counting", "_sigma_height", "_sigma"):
            values = out[f"{column}{suffix}"].to_numpy(dtype=float)
            if factor is not None:
                levelled = values * factor
            else:
                levelled = values + shift if suffix == "" else values
            out[f"{column}_levelled{suffix}"] = levelled
    return out


_NAMES = {"k": "K", "eth": "eTh", "tc": "total count", "eu": "eU"}


def ledger_entry(report: dict, settings: RadiometricSettings) -> dict:
    """The corrections ledger's levelling step, from the levelling report."""

    quantities = report["quantities"]
    applied = [_NAMES[name] for name, entry in quantities.items() if entry.get("applied")]
    return {
        "step": "levelling",
        "state": ("applied by flight for " + ", ".join(applied))
        if applied
        else "assessed, not applied",
        "basis": "Each flight carries one offset, fitted to crossovers of ties with their block's "
        "production lines and of lines of different blocks. A crossover compares the means of "
        f"the accepted records within {settings.crossover_half_window_records} records of the "
        "crossing on each line: on the log scale for K, eTh and total count, additively for eU. "
        "The flight-level and spatial spreads are fitted by maximum likelihood, and the offsets "
        "applied are their best linear unbiased predictions, only where the flight levels are "
        "significant and offsets fitted without each fold of crossovers reduce that fold's "
        "misfit. eU is assessed, not levelled. Flights no crossover connects keep their levels "
        "as flown.",
        "parameters": {
            name: {
                key: entry.get(key)
                for key in (
                    "applied",
                    "reason",
                    "tau",
                    "omega",
                    "likelihood_ratio_omega_zero",
                    "held_out",
                    "verdict",
                )
            }
            for name, entry in quantities.items()
        },
    }
