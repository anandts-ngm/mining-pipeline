"""How well each geological scenario's magnetic field explains a magnetic survey's readings.

Each scenario of the geology ensemble fills the ground with its rock units. Give unit ``u`` a
susceptibility ``chi_u`` and the anomalous field at the readings is linear in them,

    d = A_s chi + H b + e,      A_s = G F_s,

where ``G`` is the scalar (induced) forward operator a sealed magnetic inversion built for the
scope (``core/magnetics/sealed_scope.py``: its mesh, tiles, binned readings and receiver
heights), ``F_s`` the share of each of the scope's cells that scenario ``s`` gives each unit, ``H``
a regional level or plane with coefficients ``b``, and ``e`` the readings' error with the run's
own standard deviations (``C_d`` diagonal). No susceptibility is measured at these licences, so
each unit's prior is the published range for its rock class (``susceptibility_si`` of the
``geology.magnetic_likelihood`` block, laid from the processing standard). A susceptibility is
positive and right-skewed, close to log-normal; the prior used is the Gaussian with the same mean
and variance (moment matching), so the likelihood marginalised over the susceptibilities is
closed-form:

    d | s ~ N(A_s mu, A_s Sigma A_s' + C_d)

with ``b`` marginalised under a flat prior. A log-normal prior has no closed form, and only the
first two moments of the predicted field enter a Gaussian likelihood, which the moment match keeps
exactly; the price is that the Gaussian puts prior weight on negative susceptibility, which no
rock has, so a scenario whose fitted susceptibility is negative is reported. A flat prior on the
regional terms leaves the marginal likelihood improper, but every scenario shares the same terms,
so the constant cancels between scenarios and their ratios are defined (Berger, Pericchi and
Varshavsky 1998, Sankhya A 60, 307-321). Ground no geological model describes (outside the model's
block, below its base or beyond the map's reach) is one more unit, ``unmodelled``, whose prior is
the even mixture of the classes the specification declares.

The posterior of the susceptibilities and regional terms in each scenario is Gaussian too: its
mean is each unit's fitted susceptibility, recorded with its standard deviation. The marginal is
computed through the small posterior precision (Woodbury's identity), never the readings' full
covariance, so a scenario costs a few milliseconds once ``A_s`` is known.
"""

from __future__ import annotations

import glob
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

__all__ = [
    "METHOD_BASIS",
    "UNMODELLED",
    "Marginal",
    "VoxelUnits",
    "class_prior",
    "magnetic_likelihood",
    "marginal_log_likelihood",
    "regional_columns",
    "source_paths",
    "unit_fractions",
    "unit_priors",
]

#: What a run records of how each scenario's magnetic likelihood was made.
METHOD_BASIS = (
    "Each scenario's field at the readings is linear in its units' susceptibilities, "
    "d = G F chi, with G the scalar (induced) operator the sealed inversion built for the scope "
    "(its mesh, tiles, binned readings and receiver heights) and F the share of each cell the "
    "scenario gives each unit. Each unit's prior is its rock class's published range "
    "(susceptibility_si), taken as the Gaussian with the same mean and variance as the "
    "positive, skewed distribution the range describes (moment matching), so the likelihood "
    "marginalised over the susceptibilities is closed-form, N(G F mu, G F Sigma F' G' + C_d), "
    "with C_d the run's own reading uncertainties; a regional level or plane is marginalised "
    "under a flat prior, shared by every scenario so that their ratios are defined (Berger, "
    "Pericchi and Varshavsky 1998, Sankhya A 60, 307-321). Ground no geological model "
    "describes is one more unit whose prior is the even mixture of the declared classes. Only "
    "the induced field is modelled, as the scalar inversion models it: remanence is misfit"
)

#: The name of the unit standing for ground no geological model describes.
UNMODELLED = "unmodelled"
#: The regional terms a block may declare.
REGIONAL = ("level", "plane")
#: The keys of a laid ``geology.magnetic_likelihood`` block.
BLOCK_KEYS = frozenset({"models", "basis", "regional", "susceptibility_si"})
#: A magnetic cell's rock is read at points this share of a geological cell apart, so every
#: geological cell under it is read at least once.
POINT_SPACING_CELLS = 0.5
#: At most this many points along each axis of one magnetic cell. Cells wider than the spacing
#: times this are padding cells far from the readings, whose rock is read more coarsely.
MAXIMUM_POINTS_PER_AXIS = 8
#: An operator whose prediction of the run's own model differs from the run's recorded one by
#: more than this share of the readings' median uncertainty (RMS) is reported as not the
#: inversion's.
OPERATOR_TOLERANCE = 0.1


def class_prior(rows: Sequence[Mapping[str, Any]]) -> tuple[float, float]:
    """The prior mean and variance (SI) of one rock class from its published rows.

    Each row gives a published range and average. The row's distribution takes the average as
    its mean and a quarter of the range as its standard deviation, the range read as about four
    standard deviations wide; a class of several rows is their even mixture, moment matched.
    """

    if not rows:
        raise ValueError("a rock class needs at least one published row")
    means, variances = [], []
    for row in rows:
        low, high = (float(value) for value in row["range_si"])
        average = float(row["average_si"])
        if not 0.0 <= low <= average <= high or high <= low:
            raise ValueError(f"{row.get('rock', 'a row')}: its average lies outside its range")
        means.append(average)
        variances.append(((high - low) / 4.0) ** 2)
    return _mixture(np.asarray(means), np.asarray(variances))


def _mixture(means: np.ndarray, variances: np.ndarray) -> tuple[float, float]:
    mean = float(means.mean())
    return mean, float((variances + means**2).mean() - mean**2)


def unit_priors(
    unit_classes: Sequence[str | None],
    class_names: Sequence[str],
    table: Mapping[str, Sequence[Mapping[str, Any]]],
) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """The prior mean and variance of each unit's susceptibility, then the unmodelled unit's,
    and the class each was taken from.

    ``unit_classes`` names each unit's rock class, ``None`` for a unit no class takes. Every
    class the specification declares needs a row in ``table``. The unmodelled unit, and a unit
    no class takes, takes the even mixture of the declared classes.
    """

    missing = sorted(set(class_names) - set(table))
    if missing:
        raise ValueError(
            "geology.magnetic_likelihood.susceptibility_si has no published range for "
            f"{', '.join(missing)}; declare one with its source"
        )
    by_class = {name: class_prior(table[name]) for name in class_names}
    mixture = _mixture(
        np.array([by_class[name][0] for name in class_names]),
        np.array([by_class[name][1] for name in class_names]),
    )
    taken = [name if name is not None and name in by_class else UNMODELLED for name in unit_classes]
    priors = [by_class.get(name, mixture) for name in taken] + [mixture]
    return (
        np.array([mean for mean, _ in priors]),
        np.array([variance for _, variance in priors]),
        [*taken, UNMODELLED],
    )


def regional_columns(xy, kind: str) -> np.ndarray:
    """The regional terms' columns at ``xy`` (n, 2): a level, or a level and a plane whose
    gradients are per kilometre from the readings' centre."""

    if kind not in REGIONAL:
        raise ValueError(f"regional must be one of {REGIONAL}, not {kind!r}")
    points = np.asarray(xy, dtype=float)
    columns = [np.ones(len(points))]
    if kind == "plane":
        centred = (points - points.mean(axis=0)) / 1000.0
        columns.extend((centred[:, 0], centred[:, 1]))
    return np.column_stack(columns)


@dataclass(frozen=True)
class Marginal:
    """One scenario's marginal log-likelihood (nats) and its Gaussian posterior: each unit's
    fitted susceptibility and its standard deviation (SI), the regional terms' means and the
    readings' normalised RMS about the fitted prediction."""

    log_likelihood: float
    fitted: np.ndarray
    fitted_sd: np.ndarray
    regional: np.ndarray
    normalised_rms: float


def marginal_log_likelihood(design, observed, sd, mean, variance, regional=None) -> Marginal:
    """``log p(d)`` for ``d = A chi + H b + e`` with ``chi ~ N(mean, diag(variance))``, a flat
    prior on ``b`` and ``e ~ N(0, diag(sd^2))``.

    ``design`` is ``A`` (n, k) and ``regional`` ``H`` (n, m) or ``None``. With ``theta = (chi,
    b)``, ``B = [A H]``, ``W = C_d^-1`` and ``Q = B' W B + diag(Sigma^-1, 0)``, the posterior of
    ``theta`` is ``N(theta_hat, Q^-1)`` and

        log p(d) = -1/2 [ (n - m) log 2 pi + log|C_d| + log|Sigma| + log|Q|
                          + (d - B theta_hat)' W (d - B theta_hat)
                          + (chi_hat - mean)' Sigma^-1 (chi_hat - mean) ].

    With ``m`` regional terms the constant of their flat prior is left out; it is the same for
    every scenario that shares them.
    """

    from scipy.linalg import cho_factor, cho_solve

    a = np.asarray(design, dtype=float)
    d = np.asarray(observed, dtype=float)
    s = np.asarray(sd, dtype=float)
    mu = np.asarray(mean, dtype=float)
    var = np.asarray(variance, dtype=float)
    h = np.zeros((len(d), 0)) if regional is None else np.asarray(regional, dtype=float)
    n, k = a.shape
    if len(d) != n or len(s) != n or len(h) != n or len(mu) != k or len(var) != k:
        raise ValueError("the design, readings, regional terms and priors do not align")
    if (s <= 0).any() or (var <= 0).any():
        raise ValueError("standard deviations and prior variances must be positive")
    b = np.hstack([a, h])
    w = 1.0 / s**2
    precision = (b.T * w) @ b
    precision[np.arange(k), np.arange(k)] += 1.0 / var
    right = (b.T * w) @ d
    right[:k] += mu / var
    # Scaling to a unit diagonal keeps the Cholesky factor accurate where nanotesla per SI and
    # nanotesla per kilometre differ by orders of magnitude.
    scale = 1.0 / np.sqrt(np.diag(precision))
    factor = cho_factor(precision * scale[:, None] * scale[None, :], lower=True)
    theta = scale * cho_solve(factor, scale * right)
    covariance = scale[:, None] * cho_solve(factor, np.diag(scale))
    log_det = 2.0 * float(np.log(np.diag(factor[0])).sum()) - 2.0 * float(np.log(scale).sum())
    residual = d - b @ theta
    shift = theta[:k] - mu
    quadratic = float(residual @ (w * residual)) + float(shift @ (shift / var))
    log_likelihood = -0.5 * (
        (n - h.shape[1]) * math.log(2.0 * math.pi)
        + float(np.log(s**2).sum())
        + float(np.log(var).sum())
        + log_det
        + quadratic
    )
    return Marginal(
        log_likelihood=log_likelihood,
        fitted=theta[:k],
        fitted_sd=np.sqrt(np.diag(covariance)[:k]),
        regional=theta[k:],
        normalised_rms=float(np.sqrt(np.mean((residual / s) ** 2))),
    )


@dataclass(frozen=True)
class VoxelUnits:
    """The geological models' units on their voxel block, as the magnetic cells read them.

    ``locate`` gives each point's voxel (flat index) or -1 where no model describes its rock:
    outside the block, below its base or beyond the map's reach. A point above the block's
    ground, where a magnetic cell's coarser ground still holds rock, takes the rock at the top of
    its voxel column. ``units(s, located)`` is the unit index scenario ``s`` puts in each located
    voxel, -1 where it puts none.
    """

    locate: Callable[[np.ndarray], np.ndarray]
    units: Callable[[int, np.ndarray], np.ndarray]
    scenarios: int
    cell_m: float
    bounds: tuple[float, float, float, float, float, float]


def _cell_points(centres: np.ndarray, sizes: np.ndarray, spacing: float):
    """Points spread evenly through each cell, ``spacing`` apart at most (up to
    ``MAXIMUM_POINTS_PER_AXIS`` along an axis), and the cell each belongs to."""

    counts = np.clip(np.ceil(sizes / spacing - 1e-9), 1, MAXIMUM_POINTS_PER_AXIS).astype(int)
    points, owners = [np.zeros((0, 3))], [np.zeros(0, dtype=np.int64)]
    for shape in np.unique(counts, axis=0):
        cells = np.flatnonzero((counts == shape).all(axis=1))
        offsets = np.stack(
            np.meshgrid(*[(np.arange(c) + 0.5) / c - 0.5 for c in shape], indexing="ij"), axis=-1
        ).reshape(-1, 3)
        points.append(
            (centres[cells, None, :] + offsets[None, :, :] * sizes[cells, None, :]).reshape(-1, 3)
        )
        owners.append(np.repeat(cells, len(offsets)))
    return np.concatenate(points), np.concatenate(owners)


def unit_fractions(centres, sizes, voxels: VoxelUnits, units: int):
    """The share of each magnetic cell each scenario gives each unit, as one sparse matrix
    (cells, scenarios x (units + 1)): scenario ``s``'s block of columns holds the units in order
    and then the unmodelled ground. Every cell's shares in one scenario sum to one."""

    from scipy import sparse

    centres = np.asarray(centres, dtype=float)
    sizes = np.asarray(sizes, dtype=float)
    count = len(centres)
    width = units + 1
    x0, x1, y0, y1, z0, z1 = voxels.bounds
    low, high = centres - sizes / 2.0, centres + sizes / 2.0
    # A cell clear of the voxel block is all unmodelled ground; only the others are read.
    near = np.flatnonzero(
        (high[:, 0] > x0)
        & (low[:, 0] < x1)
        & (high[:, 1] > y0)
        & (low[:, 1] < y1)
        & (high[:, 2] > z0)
        & (low[:, 2] < z1)
    )
    clear = np.setdiff1d(np.arange(count), near)
    points, owner = _cell_points(centres[near], sizes[near], POINT_SPACING_CELLS * voxels.cell_m)
    located = voxels.locate(points)
    share = 1.0 / np.bincount(owner, minlength=len(near))[owner]
    blocks = []
    for scenario in range(voxels.scenarios):
        unit = np.where(located >= 0, voxels.units(scenario, located), -1)
        column = np.where((unit >= 0) & (unit < units), unit, units)
        shares = np.bincount(
            owner * width + column, weights=share, minlength=len(near) * width
        ).reshape(len(near), width)
        rows, columns = np.nonzero(shares)
        blocks.append(
            sparse.csr_matrix(
                (
                    np.concatenate([shares[rows, columns], np.ones(len(clear))]),
                    (
                        np.concatenate([near[rows], clear]),
                        np.concatenate([columns, np.full(len(clear), units)]),
                    ),
                ),
                shape=(count, width),
            )
        )
    return sparse.hstack(blocks, format="csr")


@dataclass
class _Scope:
    """One scope's readings and every scenario's design matrix on them."""

    record: dict[str, Any]
    observed: np.ndarray = field(default_factory=lambda: np.zeros(0))
    sd: np.ndarray = field(default_factory=lambda: np.zeros(0))
    regional: np.ndarray = field(default_factory=lambda: np.zeros((0, 0)))
    design: np.ndarray = field(default_factory=lambda: np.zeros((0, 0)))


def source_paths(block: Mapping[str, Any] | None, resolve) -> list[Path]:
    """The files a ``geology.magnetic_likelihood`` block reads, so a run binds them: each scalar
    model it names with the readings and record beside it. A pattern that matches nothing is
    returned as it is, so the run is refused for a missing input instead of leaving the readings
    out unnoticed."""

    from mining_pipeline.core.magnetics.body_response import block_files

    found: list[Path] = []
    for pattern in (block or {}).get("models", []):
        models = sorted(glob.glob(str(resolve(pattern))))
        found.extend(Path(path) for path in models or [str(resolve(pattern))])
        for path in models:
            found.extend(block_files(path, "scalar"))
    return found


def _read_scopes(block: Mapping[str, Any], resolve, voxels: VoxelUnits, units: int, notes):
    from scipy import sparse

    from mining_pipeline.core.magnetics.sealed_scope import (
        operator_check,
        read_scope,
        scope_response,
    )

    paths = [
        path for pattern in block["models"] for path in sorted(glob.glob(str(resolve(pattern))))
    ]
    if not paths:
        raise FileNotFoundError(
            f"geology.magnetic_likelihood.models matches no scalar model: {block['models']}"
        )
    scopes = []
    for path in paths:
        scope = read_scope(path)
        record: dict[str, Any] = {
            "model": str(path),
            "scope": scope.name,
            "decision_use": scope.support.decision_use,
            "decision_basis": scope.support.decision_basis,
            "readings": len(scope.observed),
        }
        if not scope.support.eligible:
            record["read"] = False
            notes.append(
                f"Magnetic likelihood: {scope.name}'s run records its scalar model as "
                f"{scope.support.decision_use} ({scope.support.decision_basis}), so its readings "
                "do not weigh the geological models"
            )
            scopes.append(_Scope(record))
            continue
        fractions = unit_fractions(scope.centres, scope.sizes, voxels, units)
        columns = sparse.hstack(
            [fractions, sparse.csr_matrix(scope.susceptibility.reshape(-1, 1))], format="csr"
        )
        response, tiles = scope_response(scope, columns)
        check = operator_check(scope, response[:, -1])
        record.update(read=True, tiles=tiles, operator_check=check)
        if check["rms_difference_nt"] > OPERATOR_TOLERANCE * check["median_uncertainty_nt"]:
            notes.append(
                f"Magnetic likelihood: the operator rebuilt for {scope.name} predicts its run's "
                f"own model {check['rms_difference_nt']:.1f} nT RMS from the run's recorded "
                f"prediction, more than {OPERATOR_TOLERANCE:.0%} of the readings' median "
                f"uncertainty ({check['median_uncertainty_nt']:.1f} nT): it may not be the "
                "inversion's operator"
            )
        scopes.append(
            _Scope(
                record,
                observed=scope.observed,
                sd=scope.uncertainty,
                regional=regional_columns(scope.receivers[:, :2], str(block["regional"])),
                design=response[:, :-1],
            )
        )
    return scopes


def magnetic_likelihood(
    block: Mapping[str, Any],
    *,
    resolve: Callable[[Any], Any],
    voxels: VoxelUnits,
    units: Sequence[str],
    unit_classes: Sequence[str | None],
    class_names: Sequence[str],
    notes: list[str],
) -> dict[str, Any]:
    """Every scenario's magnetic marginal log-likelihood over the readings of the scopes the
    ``geology.magnetic_likelihood`` block names, with its fitted susceptibilities.

    Only a scope whose run records its scalar model as eligible for decisions
    (``model_quality.magnetic_model_support``) is read; one recorded as diagnostic only adds
    nothing, and the notes say so. Scopes read together share the units' susceptibilities, each
    with its own regional terms. Where no scope is read, ``log_likelihood`` is ``None``.
    """

    unknown = sorted(set(block) - BLOCK_KEYS)
    if unknown:
        raise ValueError(f"geology.magnetic_likelihood has unknown keys: {unknown}")
    from scipy.linalg import block_diag

    mean, variance, taken = unit_priors(unit_classes, class_names, block["susceptibility_si"])
    unclassified = [
        unit for unit, name in zip(units, taken[:-1], strict=True) if name == UNMODELLED
    ]
    if unclassified:
        notes.append(
            "Magnetic likelihood: no rock class takes "
            + ", ".join(unclassified)
            + ", so each takes the prior of the unmodelled ground"
        )
    scopes = _read_scopes(block, resolve, voxels, len(units), notes)
    read = [scope for scope in scopes if scope.record.get("read")]
    found: dict[str, Any] = {
        "scopes": [scope.record for scope in scopes],
        "units": [*units, UNMODELLED],
        "unit_classes": taken,
        "prior_mean_si": mean.tolist(),
        "prior_sd_si": np.sqrt(variance).tolist(),
        "regional": str(block["regional"]),
        "log_likelihood": None,
    }
    if not read:
        notes.append(
            "Magnetic likelihood: no magnetic scope named is eligible for decisions, so the "
            "readings weigh no geological model"
        )
        return found
    width = len(units) + 1
    observed = np.concatenate([scope.observed for scope in read])
    sd = np.concatenate([scope.sd for scope in read])
    regional = block_diag(*[scope.regional for scope in read])
    results = []
    for scenario in range(voxels.scenarios):
        design = np.vstack(
            [scope.design[:, scenario * width : (scenario + 1) * width] for scope in read]
        )
        results.append(marginal_log_likelihood(design, observed, sd, mean, variance, regional))
    found.update(
        log_likelihood=np.array([result.log_likelihood for result in results]),
        fitted_si=np.array([result.fitted for result in results]),
        fitted_sd_si=np.array([result.fitted_sd for result in results]),
        regional_terms=np.array([result.regional for result in results]),
        normalised_rms=np.array([result.normalised_rms for result in results]),
        readings=len(observed),
    )
    return found
