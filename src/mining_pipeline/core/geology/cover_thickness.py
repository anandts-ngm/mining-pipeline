"""The cover's thickness under the ground: an assumed taper under the mapped cover, corrected
towards the drill logs.

The geological model (``geological_model.build_geological_model``) lays the cover as a layer
from the ground down to this thickness, with the bedrock beneath it. A log whose cover reaches
its first classified rock without a break places the cover's base and pins the thickness there.
A log that only brackets the base (it starts below the collar, skips a stretch, reaches its rock
through an interval it cannot classify, or ends in cover; ``geological_model.hole_summary``)
pins nothing under the method of record. Under ``cover_brackets`` ``censored`` (audit STR-11,
an alternative the owner has not approved) each bracket is an inequality: the cover is at least
as thick as the unbroken cover the log reached and at most as thick as the depth of its first
rock, each at the place on the hole's path where it was logged. The thickness is then the
smoothest field, in the kriging's own norm, that honours the pins and the brackets
(:func:`_honour_brackets`; kriging with inequality constraints, Dubrule and Kostov 1986).
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING

import numpy as np

from mining_pipeline.core.geostatistics import wendland

if TYPE_CHECKING:
    from mining_pipeline.core.geology.geological_model import ModelSettings

__all__ = ["CoverModel", "bracket_states", "cover_model"]


@dataclass(frozen=True)
class CoverModel:
    """Cover thickness: an assumed taper under the mapped cover, corrected towards the logs.

    Cover is a layer under the ground rather than its own implicit surface. A thin surficial
    unit modelled as a surface, pinned at zero on high and low edges alike, comes out as a
    smoothed terrain that puts cover on the hills and none in the valleys.

    The baseline is zero at the mapped cover edge and grows one metre per ``cover_taper`` metres
    inward up to ``cover_thickness_m``. Each logged hole contributes its residual (logged minus
    baseline at the hole); the residuals are simple-kriged with a compact Wendland kernel of
    radius ``log_influence_m``. A qualified solve honours each accepted location, blends holes
    and fades continuously to the baseline at the radius. Contradictory colocated records are
    retained but withheld from constraints. Independent neighbouring observations are preserved;
    excessive covariance conditioning or interpolation-weight amplification makes their estimate
    unqualified. This is a numerical assessment, not a measured log uncertainty. Solver-only
    fallback to the mapped baseline remains explicitly unsupported within the affected influence.
    """

    bodies: tuple
    pins: np.ndarray  # (n, 3): easting, northing, residual in metres
    settings: ModelSettings
    observations: tuple[dict, ...] = ()
    withheld_pins: np.ndarray = field(default_factory=lambda: np.zeros((0, 3)))
    issues: tuple[dict, ...] = ()
    #: (m, 4): easting, northing, and the least and greatest cover thickness in metres a log
    #: brackets there (NaN where that side is open); only under ``cover_brackets`` censored.
    bounds: np.ndarray = field(default_factory=lambda: np.zeros((0, 4)))

    @cached_property
    def constraints(self) -> np.ndarray:
        """The residuals the correction honours exactly: the pins, and each bracket that the
        smoothest field honouring them all holds at one of its bounds. Without brackets this is
        the pins themselves, so the method of record is computed as before."""

        if not len(self.bounds):
            return self.pins
        return _honour_brackets(self)

    def baseline_at(self, eastings, northings) -> np.ndarray:
        import shapely

        x = np.asarray(eastings, dtype=float).ravel()
        y = np.asarray(northings, dtype=float).ravel()
        thickness = np.zeros(x.shape)
        for body in self.bodies:
            inside = shapely.contains_xy(body, x, y)
            if not inside.any():
                continue
            edge = shapely.distance(body.boundary, shapely.points(x[inside], y[inside]))
            thickness[inside] = np.maximum(
                thickness[inside],
                np.minimum(self.settings.cover_thickness_m, edge / self.settings.cover_taper),
            )
        return thickness

    def _kernel(self, x, y, pins) -> np.ndarray:
        distance = np.hypot(x[:, None] - pins[None, :, 0], y[:, None] - pins[None, :, 1])
        return wendland(distance, self.settings.log_influence_m)

    def _system(self, pins) -> np.ndarray:
        return self._kernel(pins[:, 0], pins[:, 1], pins)

    @cached_property
    def condition_number(self) -> float:
        held = self.constraints
        return float(np.linalg.cond(self._system(held))) if len(held) else 1.0

    @cached_property
    def _inverse(self) -> np.ndarray | None:
        if (
            not math.isfinite(self.condition_number)
            or self.condition_number > self.settings.log_condition_limit
        ):
            return None
        held = self.constraints
        return (
            np.linalg.solve(self._system(held), np.eye(len(held)))
            if len(held)
            else np.zeros((0, 0))
        )

    def _correction(self, x, y, pins) -> np.ndarray:
        if not len(pins):
            return np.zeros(x.shape)
        if pins is self.constraints:
            if self._inverse is None:
                return np.zeros(x.shape)
            weights = self._inverse @ pins[:, 2]
        else:
            system = self._system(pins)
            condition = float(np.linalg.cond(system))
            if not math.isfinite(condition) or condition > self.settings.log_condition_limit:
                return np.zeros(x.shape)
            weights = np.linalg.solve(system, pins[:, 2])
        return self._kernel(x, y, pins) @ weights

    def thickness_at(self, eastings, northings) -> np.ndarray:
        x = np.asarray(eastings, dtype=float).ravel()
        y = np.asarray(northings, dtype=float).ravel()
        return np.maximum(self.baseline_at(x, y) + self._correction(x, y, self.constraints), 0.0)

    def support_at(self, eastings, northings) -> np.ndarray:
        """Qualified normalized covariance support, not physical measurement confidence."""

        x = np.asarray(eastings, dtype=float).ravel()
        y = np.asarray(northings, dtype=float).ravel()
        if not len(self.constraints) or self._inverse is None:
            return np.zeros(x.shape)
        k = self._kernel(x, y, self.constraints)
        solved = self._inverse @ k.T
        return np.clip(np.sum(k.T * solved, axis=0), 0.0, 1.0) * self.qualified_at(x, y)

    def qualified_at(self, eastings, northings) -> np.ndarray:
        """No decision support where a constraint conflict or unstable interpolation reaches."""

        x = np.asarray(eastings, dtype=float).ravel()
        y = np.asarray(northings, dtype=float).ravel()
        qualified = np.isfinite(x) & np.isfinite(y)
        if len(self.withheld_pins):
            qualified &= ~np.any(self._kernel(x, y, self.withheld_pins) > 0, axis=1)
        if len(self.constraints):
            k = self._kernel(x, y, self.constraints)
            if self._inverse is None:
                qualified &= ~np.any(k > 0, axis=1)
            else:
                # L1 interpolation weights bound amplification of an error in any input log.
                # This limit withholds support; it never clips a predicted physical thickness.
                weights = k @ self._inverse
                qualified &= (
                    np.sum(np.abs(weights), axis=1) <= self.settings.log_amplification_limit
                )
                raw = self.baseline_at(x, y) + weights @ self.constraints[:, 2]
                qualified &= raw >= -1e-7
        return qualified

    def held_out_at_pins(self) -> np.ndarray:
        """Each hole's cover predicted from the baseline and every other hole, never itself
        (and every bracket, which the hole's own log does not set)."""

        out = np.zeros(len(self.pins))
        for index in range(len(self.pins)):
            others = np.delete(self.pins, index, axis=0)
            x, y = self.pins[index : index + 1, 0], self.pins[index : index + 1, 1]
            without = dataclasses.replace(self, pins=others)
            out[index] = (
                float(without.thickness_at(x, y)[0])
                if without.qualified_at(x, y)[0]
                else float("nan")
            )
        return out

    def held_out_by_hole(self) -> dict[str, float]:
        held_out = self.held_out_at_pins()
        lookup = {
            (float(pin[0]), float(pin[1])): value
            for pin, value in zip(self.pins, held_out, strict=True)
        }
        return {
            str(row["hole_id"]): float(lookup.get((row["easting"], row["northing"]), float("nan")))
            for row in self.observations
        }


#: How near a bound a bracket's solved thickness must lie to be held there, and how far beyond a
#: bound the solved field may lie before the bracket is reported as not honoured, in metres:
#: far below any depth a log records (judgement), and far above the solve's rounding.
BRACKET_TOLERANCE_M = 1e-6


def _honour_brackets(model: CoverModel) -> np.ndarray:
    """The pins and the brackets held at a bound, as residual pins (easting, northing, metres).

    The correction is the dual kriging interpolant ``k(x)' K^-1 f`` of its values ``f`` at the
    data, so among all interpolants of the pins it is the one of least norm ``f' K^-1 f``.
    Honouring the brackets as well, the values ``f_b`` at the bracketed places minimise that
    norm with the pins fixed, which is ``(f_b - f*)' C^-1 (f_b - f*)``, with ``f*`` the kriging
    of the pins at those places and ``C`` its conditional covariance, inside the brackets: a
    least-squares problem in bounded variables, solved exactly by BVLS (Stark and Parker 1995;
    ``scipy.optimize.lsq_linear``). A bracket whose solved value lies at a bound is held there
    as a pin; the others lie inside their brackets by themselves (Dubrule and Kostov 1986). A
    bracket the pins already fix (at a pinned place) or that contradicts itself is left out of
    the solve, and :func:`bracket_states` reports whether it holds.
    """

    from scipy.optimize import lsq_linear

    pins, bounds = model.pins, _merged(model.bounds)
    x, y = bounds[:, 0], bounds[:, 1]
    baseline = model.baseline_at(x, y)
    low = np.where(np.isfinite(bounds[:, 2]), bounds[:, 2] - baseline, -np.inf)
    high = np.where(np.isfinite(bounds[:, 3]), bounds[:, 3] - baseline, np.inf)
    k_bb = model._kernel(x, y, bounds)
    if len(pins):
        k_be = model._kernel(x, y, pins)
        solved = np.linalg.solve(model._system(pins), np.column_stack([pins[:, 2], k_be.T]))
        expected = k_be @ solved[:, 0]
        covariance = k_bb - k_be @ solved[:, 1:]
    else:
        expected, covariance = np.zeros(len(bounds)), k_bb
    free = (np.diag(covariance) > 1e-9) & (low <= high)
    # A bracket that places the base exactly is a pin; BVLS needs each lower bound below its
    # upper one.
    high = np.where(free & (high - low < BRACKET_TOLERANCE_M), low + BRACKET_TOLERANCE_M, high)
    if not free.any():
        return pins
    part = np.ix_(free, free)
    try:
        root = np.linalg.cholesky((covariance[part] + covariance[part].T) / 2)
    except np.linalg.LinAlgError:
        return pins
    whiten = np.linalg.solve(root, np.eye(int(free.sum())))
    values = lsq_linear(
        whiten, whiten @ expected[free], bounds=(low[free], high[free]), method="bvls"
    ).x
    at_low = np.abs(values - low[free]) <= BRACKET_TOLERANCE_M
    held = at_low | (np.abs(values - high[free]) <= BRACKET_TOLERANCE_M)
    at = np.where(at_low, low[free], high[free])
    placed = np.column_stack([x[free][held], y[free][held], at[held]])
    return np.vstack([pins, placed])


def _merged(bounds: np.ndarray) -> np.ndarray:
    """The brackets at one place as one: the greater least and the smaller greatest thickness."""

    places: dict[tuple[float, float], tuple[float, float]] = {}
    for x, y, low, high in bounds:
        least, greatest = places.get((float(x), float(y)), (math.nan, math.nan))
        places[(float(x), float(y))] = (np.fmax(least, low), np.fmin(greatest, high))
    rows = [(x, y, low, high) for (x, y), (low, high) in places.items()]
    return np.asarray(rows, dtype=float).reshape(-1, 4)


def bracket_states(model: CoverModel) -> list[dict]:
    """Each bracket with the thickness the model gives there and whether it holds."""

    rows = []
    for x, y, low, high in model.bounds:
        value = float(model.thickness_at([x], [y])[0])
        holds = (not math.isfinite(low) or value >= low - BRACKET_TOLERANCE_M * 10) and (
            not math.isfinite(high) or value <= high + BRACKET_TOLERANCE_M * 10
        )
        rows.append(
            {
                "easting": float(x),
                "northing": float(y),
                "least_m": float(low) if math.isfinite(low) else None,
                "greatest_m": float(high) if math.isfinite(high) else None,
                "modelled_m": value,
                "honoured": bool(holds),
            }
        )
    return rows


def _pinning(drill_summary, settings: ModelSettings):
    """The holes whose logs constrain the cover: a ground elevation and a recognised bedrock,
    and under ``cover_brackets`` censored also a log that reached cover without a break."""

    if drill_summary is None or not len(drill_summary):
        return drill_summary.iloc[0:0] if drill_summary is not None else None
    grounded = np.isfinite(drill_summary["ground_m"].astype(float))
    known = drill_summary["bedrock_class"] != "unknown"
    if settings.cover_brackets == "censored":
        known |= drill_summary["cover_floor_m"].astype(float) > 0
    return drill_summary[grounded & known]


def _brackets(row: dict) -> list[tuple[float, float, float, float]]:
    """A bracketed log's least cover where its unbroken cover ends and greatest cover where its
    first rock lies, each at its place on the hole's path (``geological_model.cover_bracket``),
    as rows of :attr:`CoverModel.bounds`."""

    found = []
    floor = float(row["cover_floor_m"])
    if math.isfinite(floor) and floor > 0:
        place = float(row["cover_floor_easting"]), float(row["cover_floor_northing"])
        found.append((*place, floor, math.nan))
    ceiling = float(row["cover_ceiling_m"])
    if math.isfinite(ceiling) and ceiling >= 0:
        found.append((float(row["easting"]), float(row["northing"]), math.nan, ceiling))
    return found


def cover_model(cover_units, polygons, drill_summary, settings: ModelSettings):
    """The :class:`CoverModel` of the mapped cover units and the holes that log them."""

    bodies = tuple(
        polygons.loc[polygons["code"] == unit.code, "geometry"].iloc[0]
        for unit in cover_units
        if (polygons["code"] == unit.code).any()
    )
    model = CoverModel(bodies=bodies, pins=np.zeros((0, 3)), settings=settings)
    pinned = _pinning(drill_summary, settings)
    if pinned is None or not len(pinned):
        return model
    groups: dict[tuple[float, float], list[dict]] = {}
    observations = []
    issues = []
    invalid_positions = []
    bounds: list[tuple[float, float, float, float]] = []
    for index, row in enumerate(pinned.to_dict("records")):
        x, y, depth = float(row["easting"]), float(row["northing"]), float(row["cover_thickness_m"])
        record = {
            "hole_id": str(row.get("hole_id", index)),
            "easting": x if math.isfinite(x) else None,
            "northing": y if math.isfinite(y) else None,
            "logged_cover_m": depth if math.isfinite(depth) else None,
            "state": "accepted",
        }
        observations.append(record)
        if row.get("cover_contact", "logged") != "logged":
            # The log brackets the cover's base without placing it: it pins nothing, and under
            # cover_brackets censored bounds the thickness from below, above or both.
            record["state"] = "withheld_bracketed_contact"
            record["logged_cover_m"] = None
            record["cover_bracket_along_hole_m"] = [
                float(row["cover_min_m"]),
                float(row["cover_max_m"]),
            ]
            found = _brackets(row) if settings.cover_brackets == "censored" else []
            if found:
                record["state"] = "censored_bracket"
                record["cover_bracket_m"] = [
                    next((b[2] for b in found if math.isfinite(b[2])), None),
                    next((b[3] for b in found if math.isfinite(b[3])), None),
                ]
                bounds.extend(found)
            continue
        if not all(math.isfinite(v) for v in (x, y, depth)) or depth < 0:
            record["state"] = "withheld_invalid_values"
            issues.append({"kind": "invalid_log_values", "hole_ids": [record["hole_id"]]})
            if math.isfinite(x) and math.isfinite(y):
                invalid_positions.append((x, y, 0.0))
            continue
        groups.setdefault((x, y), []).append(record)
    accepted, withheld = [], list(invalid_positions)
    for (x, y), records in groups.items():
        values = [record["logged_cover_m"] for record in records]
        tolerance = np.finfo(float).eps * max(1.0, *map(abs, values)) * 8
        residual = values[0] - float(model.baseline_at([x], [y])[0])
        if max(values) - min(values) > tolerance:
            withheld.append((x, y, residual))
            for record in records:
                record["state"] = "withheld_conflict"
            issues.append(
                {
                    "kind": "conflicting_colocated_logs",
                    "easting": x,
                    "northing": y,
                    "hole_ids": [record["hole_id"] for record in records],
                    "logged_cover_m": values,
                }
            )
        else:
            accepted.append((x, y, residual))
    result = dataclasses.replace(
        model,
        pins=np.asarray(accepted, dtype=float).reshape(-1, 3),
        withheld_pins=np.asarray(withheld, dtype=float).reshape(-1, 3),
        observations=tuple(observations),
        issues=tuple(issues),
        bounds=np.asarray(bounds, dtype=float).reshape(-1, 4),
    )
    if result._inverse is None:
        for record in observations:
            if record["state"] == "accepted":
                record["state"] = "withheld_unstable_covariance"
        issue = {
            "kind": "ill_conditioned_covariance",
            "condition_number": result.condition_number
            if math.isfinite(result.condition_number)
            else None,
            "limit": settings.log_condition_limit,
            "basis": "mapped baseline used for numerical processing; correction influence is unqualified",
        }
        result = dataclasses.replace(result, issues=(*result.issues, issue))
    return result
