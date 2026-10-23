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
freedom) and offsets fitted without each fold of crossovers lower the held-out misfit, pooled
over the folds. eU is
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
#: 68% profile-likelihood interval, about one standard deviation: chi-square(1) at 68.27%.
PROFILE_68 = 1.0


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
    table["block_id_b"] = table.line_b.map(block)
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


#: Below this, a crossover uncertainty counts as this, as ``survey_lines.solve_offsets`` takes it.
_UNCERTAINTY_FLOOR = 0.01


class _Likelihood:
    """Gaussian likelihood of crossover residuals given flight-level and spatial spreads.

    Residual = D o + e, with o ~ N(0, omega^2 I) over flights and e ~ N(0, R), R the diagonal of
    counting variance plus tau^2. The marginal covariance omega^2 D D' + R is handled through
    the flights' matrix A = D' R^-1 D + I / omega^2 (Woodbury), whose inverse is also the
    covariance of the flights' predicted offsets.
    """

    def __init__(self, residuals, counting, first, second):
        self.residuals = np.asarray(residuals, dtype=float)
        self.counting2 = np.asarray(counting, dtype=float) ** 2
        self.flights = sorted(set(first) | set(second))
        index = {flight: position for position, flight in enumerate(self.flights)}
        self.design = np.zeros((len(self.residuals), len(self.flights)))
        for row, (a, b) in enumerate(zip(first, second, strict=True)):
            self.design[row, index[a]] += 1.0
            self.design[row, index[b]] -= 1.0
        # Flight levels are seen only through crossovers joining two flights.
        self.identifiable = bool(np.any(self.design != 0))
        self.bound = 4.0 * (float(np.std(self.residuals)) or 1e-6) + float(
            np.sqrt(self.counting2.max())
        )

    def _variances(self, tau: float) -> np.ndarray:
        return np.maximum(self.counting2 + tau**2, _UNCERTAINTY_FLOOR**2)

    def negative_log(self, tau: float, omega: float) -> float:
        variances = self._variances(tau)
        weighted = self.residuals / variances
        value = float(np.sum(np.log(variances))) + float(self.residuals @ weighted)
        if omega > 0 and self.identifiable:
            precision = self.design.T @ (self.design / variances[:, None])
            matrix = precision + np.eye(len(self.flights)) / omega**2
            factor = linalg.cho_factor(matrix, lower=True, check_finite=False)
            projected = self.design.T @ weighted
            value += 2 * len(self.flights) * math.log(omega)
            value += 2.0 * float(np.sum(np.log(np.diag(factor[0]))))
            value -= float(projected @ linalg.cho_solve(factor, projected))
        return 0.5 * value

    def offset_covariance(self, tau: float, omega: float) -> np.ndarray:
        """The covariance of the flights' predicted-offset errors, A^-1, in ``flights`` order.

        Flights joined by crossovers are fitted together, so their errors are correlated; a
        grid drawing on several flights needs the whole matrix, not its diagonal.
        """

        variances = self._variances(tau)
        precision = self.design.T @ (self.design / variances[:, None])
        return np.linalg.inv(precision + np.eye(len(self.flights)) / omega**2)

    def _pair(self, which: str, held: float, free: float) -> tuple[float, float]:
        return (held, free) if which == "tau" else (free, held)

    def profile(self, which: str, held: float) -> _Fit:
        """The best fit with ``which`` (``tau`` or ``omega``) held at ``held``."""

        if which == "tau" and not self.identifiable:
            return _Fit(held, 0.0, self.negative_log(held, 0.0))
        found = optimize.minimize_scalar(
            lambda free: self.negative_log(*self._pair(which, held, free)),
            bounds=(0.0, self.bound),
            method="bounded",
        )
        tau, omega = self._pair(which, held, float(found.x))
        return _Fit(tau, omega, float(found.fun))

    def fit(self) -> _Fit:
        """Maximum-likelihood tau and omega; omega is zero when it cannot be identified."""

        if not self.identifiable:
            return self.profile("omega", 0.0)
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

    def interval(
        self, which: str, best: _Fit, *, drop: float = PROFILE_95
    ) -> tuple[float, float | None]:
        """Profile-likelihood interval of ``which`` where twice the log-likelihood drops by ``drop``
        (95 % by default); an upper end the data never reach is None."""

        value = best.tau if which == "tau" else best.omega

        def excess(candidate: float) -> float:
            return 2.0 * (self.profile(which, candidate).negative_log - best.negative_log) - drop

        low = 0.0
        if value > 0 and excess(0.0) > 0:
            low = float(optimize.brentq(excess, 0.0, value, xtol=1e-7))
        high_bound = max(value, 1e-4) * 2.0
        while excess(high_bound) < 0:
            if high_bound > 10.0:
                return low, None
            high_bound *= 2.0
        return low, float(optimize.brentq(excess, value, high_bound, xtol=1e-7))


def _between(table: pd.DataFrame) -> pd.DataFrame:
    return table[table.flight_a != table.flight_b]


def _likelihood(table: pd.DataFrame, unit: str) -> _Likelihood:
    return _Likelihood(
        table[f"residual_{unit}"],
        table[f"counting_uncertainty_{unit}"],
        table.flight_a,
        table.flight_b,
    )


def _offsets(table: pd.DataFrame, unit: str, tau: float, omega: float):
    """The offsets of the flights a crossover joins to another, and their errors' covariance.

    The offsets are the best linear unbiased predictions (``survey_lines.solve_offsets`` with
    ``prior_sigma`` = omega); they remove the flights' levels. The covariance is
    ``{"flights": [...], "matrix": [[...]]}``. A flight no crossover joins to another flight
    has neither.
    """

    between = _between(table)
    if between.empty or not omega:
        return {}, {}
    variances = np.maximum(
        between[f"counting_uncertainty_{unit}"].to_numpy(dtype=float) ** 2 + tau**2,
        _UNCERTAINTY_FLOOR**2,
    )
    offsets = survey_lines.solve_offsets(
        between.flight_a,
        between.flight_b,
        between[f"residual_{unit}"],
        np.sqrt(variances),
        prior_sigma=omega,
    )
    likelihood = _likelihood(between, unit)
    covariance = likelihood.offset_covariance(tau, omega)
    return offsets, {"flights": list(likelihood.flights), "matrix": covariance.tolist()}


def _standard_errors(covariance: dict) -> dict[str, float]:
    if not covariance:
        return {}
    errors = np.sqrt(np.diag(np.asarray(covariance["matrix"], dtype=float)))
    return {
        flight: float(value) for flight, value in zip(covariance["flights"], errors, strict=True)
    }


def _shifts(table: pd.DataFrame, offsets: dict[str, float]) -> np.ndarray:
    return np.array(
        [
            offsets.get(a, 0.0) - offsets.get(b, 0.0)
            for a, b in zip(table.flight_a, table.flight_b, strict=True)
        ],
        dtype=float,
    )


def _misfit(table, unit: str, tau: float, offsets: dict[str, float]) -> float:
    residual = table[f"residual_{unit}"].to_numpy(dtype=float) + _shifts(table, offsets)
    error = np.sqrt(table[f"counting_uncertainty_{unit}"].to_numpy(dtype=float) ** 2 + tau**2)
    return survey_lines.rms(residual / error)


def _held_out(table, unit: str, folds: int, seed: int) -> dict:
    """Pooled misfit of the between-flight crossovers, each scored by offsets fitted without its fold.

    Only crossovers joining two flights are folded and scored: a crossover within one flight is
    untouched by any offset, so it would only dilute the comparison. It still helps fit tau in
    every fold. Tau and omega are refitted in each fold.
    """

    between = np.flatnonzero((table.flight_a != table.flight_b).to_numpy())
    if len(between) < folds:
        return {"folds": 0, "scored": 0, "misfit_without": None, "misfit_with": None}
    rng = np.random.default_rng(seed)
    assignment = np.full(len(table), -1)
    assignment[between] = rng.permutation(np.arange(len(between)) % folds)
    without, with_offsets = [], []
    for fold in range(folds):
        train, test = table[assignment != fold], table[assignment == fold]
        best = _likelihood(train, unit).fit()
        offsets, _ = _offsets(train, unit, best.tau, best.omega)
        error = np.sqrt(
            test[f"counting_uncertainty_{unit}"].to_numpy(dtype=float) ** 2 + best.tau**2
        )
        residual = test[f"residual_{unit}"].to_numpy(dtype=float)
        without.append(residual / error)
        with_offsets.append((residual + _shifts(test, offsets)) / error)
    return {
        "folds": folds,
        "scored": len(between),
        "misfit_without": survey_lines.rms(np.concatenate(without)),
        "misfit_with": survey_lines.rms(np.concatenate(with_offsets)),
    }


def _verdicts(evidence: pd.DataFrame, lines, unit: str, settings) -> list[dict]:
    """Block verdicts, each block judged on its own crossovers and the flights that fly it.

    A crossover is evidence for the blocks of both its lines: one block for a tie, two for lines
    of different blocks, which tie the blocks together. A flight can fly lines of several
    blocks, so each block is judged on its own with the flights that fly it or meet its
    crossovers.
    """

    blocks = []
    for block_id in sorted(lines.block_id.astype(str).unique()):
        own = evidence[
            (evidence.block_id.astype(str) == block_id)
            | (evidence.block_id_b.astype(str) == block_id)
        ]
        flights = sorted(
            set(lines.loc[lines.block_id.astype(str) == block_id, "recording"])
            | set(own.line_a)
            | set(own.line_b)
        )
        frame = pd.DataFrame({"line_id": flights, "block_id": block_id})
        _status, records = survey_lines.levelling_verdicts(
            own,
            frame,
            unit=unit,
            uncertainty_factor=settings.levelling_tolerance_factor,
            uncertainty_terms=("counting", "spatial"),
        )
        blocks.extend(records)
    return blocks


def level(table: pd.DataFrame, lines, settings: RadiometricSettings) -> dict:
    """Assess and, where it helps, level each quantity by flight. Returns the levelling report.

    The report holds, per quantity, the fitted spreads with their intervals, the likelihood
    ratio, the held-out misfits, whether offsets are applied, the offsets with their standard
    errors and the block verdicts from ``survey_lines.levelling_verdicts``.
    """

    report: dict = {"flights": int(lines.recording.nunique()), "quantities": {}}
    for name, (_column, _sigma, scale, unit) in QUANTITIES.items():
        usable = table[np.isfinite(table[f"residual_{unit}"])].reset_index(drop=True)
        entry: dict = {"unit": unit, "scale": scale, "crossovers": len(usable)}
        if len(usable) < 3:
            entry.update({"applied": False, "reason": "fewer than three crossovers with values"})
            report["quantities"][name] = entry
            continue
        likelihood = _likelihood(usable, unit)
        best = likelihood.fit()
        tau = best.tau
        if likelihood.identifiable:
            omega = best.omega
            ratio = 2.0 * (likelihood.profile("omega", 0.0).negative_log - best.negative_log)
            omega_interval = likelihood.interval("omega", best)
            omega_interval_68 = likelihood.interval("omega", best, drop=PROFILE_68)
            held_out = _held_out(usable, unit, settings.levelling_folds, settings.seed)
            offsets, covariance = _offsets(usable, unit, tau, omega)
            errors = _standard_errors(covariance)
        else:
            omega, ratio, omega_interval, omega_interval_68 = None, None, None, None
            held_out = {"folds": 0, "scored": 0, "misfit_without": None, "misfit_with": None}
            offsets, errors, covariance = {}, {}, {}
        scored_with, scored_without = held_out["misfit_with"], held_out["misfit_without"]
        improves = (
            scored_with is not None and scored_without is not None and scored_with < scored_without
        )
        significant = ratio is not None and ratio > LIKELIHOOD_RATIO_5_PERCENT
        applied = name not in NOT_LEVELLED and significant and improves
        if name in NOT_LEVELLED:
            reason = (
                "eU is assessed, not levelled: without a radon measurement an eU level cannot be "
                "told from airborne radon"
            )
        elif ratio is None:
            reason = "flight levels not identifiable: no crossover joins two flights"
        elif applied:
            reason = "flight levels significant and pooled held-out misfit reduced"
        elif not significant:
            reason = "flight levels not significant"
        else:
            reason = "pooled held-out misfit not reduced"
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
        blocks = _verdicts(evidence, lines, unit, settings)
        entry.update(
            {
                "tau": tau,
                "tau_interval_95": likelihood.interval("tau", best),
                "omega": omega,
                "omega_interval_95": omega_interval,
                "omega_interval_68": omega_interval_68,
                "likelihood_ratio_omega_zero": ratio,
                "held_out": held_out,
                "misfit_before": _misfit(usable, unit, tau, {}),
                "misfit_after": _misfit(usable, unit, tau, used),
                "applied": applied,
                "reason": reason,
                "offsets": offsets,
                "offset_standard_errors": errors,
                "offset_covariance": covariance,
                "blocks": blocks,
                "verdict": survey_lines.campaign_level_verdict(blocks),
            }
        )
        report["quantities"][name] = entry
    return report


_COMMON = ("k", "eth", "tc")


def common_factor(
    report: dict, table: pd.DataFrame, records: pd.DataFrame, *, permutations: int, seed: int
) -> dict:
    """How the flights' predicted offsets agree across quantities, against what noise alone gives.

    The quantities' crossover residuals share windows, the ground mismatch between the windows
    and the onboard analysis's counting covariance, so their offsets correlate even without
    flight levels. The null keeps each crossover's residuals together and shuffles them among
    the crossovers joining two flights: the offsets predicted from shuffled residuals carry the
    shared noise but no flight structure. Each correlation is reported with the null's mean and
    the share of shuffles reaching it. The shuffle also breaks the correlation of the ground
    mismatch among crossovers that share a flight, so the null is too narrow where that mismatch
    dominates the residuals: for the pairs with the total count, whose counting noise is small.
    On forty synthetic surveys without flight levels, the K-eTh test fell at or under 5% in 2 of
    32, about its nominal rate, and the eTh-total-count test in 4 of 33. K with eTh is therefore
    the pair the evidence rests on (``evidence_pair``). Correlations with each flight's median footprint
    clearance and air density test for a height or density bias. A quantity whose flight levels
    are zero or unknown has no offsets and is left out.
    """

    quantities = [
        name
        for name in _COMMON
        if report["quantities"].get(name, {}).get("omega") and report["quantities"][name]["offsets"]
    ]
    result: dict = {"quantities": quantities, "evidence_pair": "k-eth"}
    if len(quantities) < 2:
        result["correlation"] = None
        return result
    units = {name: QUANTITIES[name][3] for name in quantities}
    between = _between(table)
    between = between[
        np.all([np.isfinite(between[f"residual_{unit}"]) for unit in units.values()], axis=0)
    ].reset_index(drop=True)
    entries = {name: report["quantities"][name] for name in quantities}

    def predicted(frame: pd.DataFrame) -> pd.DataFrame:
        columns = {}
        for name, unit in units.items():
            offsets, _ = _offsets(frame, unit, entries[name]["tau"], entries[name]["omega"])
            columns[name] = pd.Series(offsets, dtype=float)
        return pd.DataFrame(columns).dropna()

    def correlations(frame: pd.DataFrame) -> dict[tuple[str, str], float]:
        return {
            (a, b): _correlation(frame[a], frame[b])
            for index, a in enumerate(quantities)
            for b in quantities[index + 1 :]
        }

    observed_offsets = predicted(between)
    observed = correlations(observed_offsets)
    rng = np.random.default_rng(seed)
    residual_columns = [f"residual_{unit}" for unit in units.values()] + [
        f"counting_uncertainty_{unit}" for unit in units.values()
    ]
    null: dict[tuple[str, str], list[float]] = {pair: [] for pair in observed}
    for _ in range(permutations):
        order = rng.permutation(len(between))
        shuffled = between.copy()
        shuffled[residual_columns] = between[residual_columns].to_numpy()[order]
        for pair, value in correlations(predicted(shuffled)).items():
            null[pair].append(value)
    accepted = records[records.accepted.astype(bool)]
    flights = observed_offsets.index
    clearance = accepted.groupby("recording").footprint_clearance_m.median().reindex(flights)
    density = accepted.groupby("recording").air_density_kg_m3.median().reindex(flights)
    result.update(
        {
            "flights": len(observed_offsets),
            "permutations": permutations,
            "correlation": {
                f"{a}-{b}": _against_null(value, null[(a, b)]) for (a, b), value in observed.items()
            },
            "with_median_footprint_clearance": {
                name: _correlation(observed_offsets[name], clearance) for name in quantities
            },
            "with_median_air_density": {
                name: _correlation(observed_offsets[name], density) for name in quantities
            },
        }
    )
    return result


def _correlation(first: pd.Series, second: pd.Series) -> float:
    """Pearson correlation over the flights both carry; NaN when either does not vary."""

    both = pd.concat([first, second], axis=1).dropna()
    if len(both) < 3 or (both.std() <= 0).any():
        return float("nan")
    return float(np.corrcoef(both.iloc[:, 0], both.iloc[:, 1])[0, 1])


def _against_null(observed: float, null: list[float]) -> dict:
    finite = np.asarray([value for value in null if np.isfinite(value)])
    return {
        "observed": observed,
        "null_mean": float(finite.mean()) if finite.size else None,
        "null_shuffles": int(finite.size),
        "share_of_null_at_least_observed": float(np.mean(finite >= observed))
        if finite.size and np.isfinite(observed)
        else None,
    }


def apply(records: pd.DataFrame, report: dict, lines) -> pd.DataFrame:
    """Levelled copies of each quantity: ``<column>_levelled`` with its sigmas.

    A record takes its flight's offset only where its block passed levelling (accepted or partly
    accepted); a record off the lines follows the block its flight flew most of. It then
    carries the offset's standard error as a further sigma term
    (``<column>_levelled_sigma_level``), which enters its total sigma. That term is common to
    every record of the flight, so averaging records does not reduce it. Otherwise the record
    keeps its level as flown, with omega, the spread of flight levels, as its level sigma, and
    ``level_status_<quantity>`` says why: ``untied`` (its flight has no offset), ``rejected``
    or ``not levelled`` (its block's verdict), against ``levelled``. ``level_offset_<quantity>``
    is the offset applied, missing where none is. A quantity that is not levelled is copied
    unchanged, so later steps read one set of columns.
    """

    out = records.copy()
    line_block = dict(zip(lines.line_id, lines.block_id, strict=True))
    flown = lines.groupby(["recording", "block_id"]).length_m.sum().reset_index()
    flown = flown.sort_values(["recording", "length_m"], ascending=[True, False])
    main_block = flown.drop_duplicates("recording").set_index("recording").block_id
    block = out.line_id.map(line_block) if "line_id" in out else pd.Series(pd.NA, index=out.index)
    block = block.fillna(out.recording.map(main_block))
    passing = {survey_lines.LEVEL_ACCEPTED, survey_lines.LEVEL_PARTLY_ACCEPTED}
    for name, (column, _sigma, scale, _unit) in QUANTITIES.items():
        entry = report["quantities"].get(name, {})
        applied = bool(entry.get("applied"))
        offsets = entry.get("offsets", {}) if applied else {}
        errors = entry.get("offset_standard_errors", {}) if applied else {}
        verdict = block.map({item["block_id"]: item["verdict"] for item in entry.get("blocks", [])})
        known = out.recording.map(offsets).to_numpy(dtype=float)
        use = applied & verdict.isin(passing).to_numpy() & np.isfinite(known)
        out[f"level_offset_{name}"] = np.where(use, known, np.nan)
        if applied:
            out[f"level_status_{name}"] = np.select(
                [
                    use,
                    verdict.isin(passing).to_numpy() | verdict.isna().to_numpy(),
                    (verdict == survey_lines.LEVEL_REJECTED).to_numpy(),
                ],
                ["levelled", "untied", "rejected"],
                default="not levelled",
            )
        else:
            out[f"level_status_{name}"] = "not levelled"
        shift = np.where(use, known, 0.0)
        error = (
            np.where(
                use,
                out.recording.map(errors).to_numpy(dtype=float),
                float(entry.get("omega") or 0.0),
            )
            if applied
            else np.zeros(len(out))
        )
        values = out[column].to_numpy(dtype=float)
        if scale == "log":
            factor = np.exp(shift)
            levelled = values * factor
            level_sigma = np.abs(levelled) * error
            scaled = {
                suffix: out[f"{column}{suffix}"].to_numpy(dtype=float) * factor
                for suffix in _SIGMAS
            }
        else:
            levelled = values + shift
            level_sigma = error
            scaled = {suffix: out[f"{column}{suffix}"].to_numpy(dtype=float) for suffix in _SIGMAS}
        out[f"{column}_levelled"] = levelled
        out[f"{column}_levelled_sigma_counting"] = scaled["_sigma_counting"]
        out[f"{column}_levelled_sigma_counting_floor"] = scaled["_sigma_counting_floor"]
        out[f"{column}_levelled_sigma_height"] = scaled["_sigma_height"]
        out[f"{column}_levelled_sigma_level"] = level_sigma
        out[f"{column}_levelled_sigma"] = np.hypot(scaled["_sigma"], level_sigma)
    return out


_NAMES = {"k": "K", "eth": "eTh", "tc": "total count", "eu": "eU"}
_SIGMAS = ("_sigma_counting", "_sigma_counting_floor", "_sigma_height", "_sigma")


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
        "significant and offsets fitted without each fold of crossovers lower the held-out "
        "misfit, pooled over the folds. A record takes its flight's offset only where its block "
        "passed. eU is assessed, not levelled. Flights no crossover connects keep their levels "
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
