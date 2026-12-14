"""Per-cell standard deviations from the linearised posterior of a regularised inversion.

A fit minimises ``phi = phi_d + beta phi_m``, with ``phi_d = ||W_d (F(m) - d)||^2`` (each reading
divided by its standard deviation) and ``phi_m = ||W_m (m - m_ref)||^2``. Read as a Bayesian
problem, ``exp(-phi_d / 2)`` is the likelihood of Gaussian reading errors and
``exp(-beta phi_m / 2)`` a Gaussian prior, and the posterior about the final model is Gaussian
with covariance ``C = (H + P)^-1`` once the forward operator is linearised there (the Laplace
or Gauss-Newton approximation; Tarantola 2005, ch. 3; Aster, Borchers & Thurber, *Parameter
Estimation and Inverse Problems*, ch. 11): ``H = J^T W_d^T W_d J`` the data term and
``P = beta W_m^T W_m`` the prior's precision. SimPEG's Hessian of ``phi`` is twice ``H + P``.

``C`` is never formed: a model has 10^4 to 10^6 cells. Its diagonal is taken from the low-rank
form of Flath et al. (2011, *SIAM J. Sci. Comput.* 33, 407-432) and Bui-Thanh et al. (2013,
*SIAM J. Sci. Comput.* 35, A2494-A2523). The readings constrain only a few directions of the
model beyond the prior: the generalized eigenvectors of ``H v = lambda P v`` with large
``lambda``, at most one per reading. With ``r`` of them, P-orthonormal in ``V``,

    ``C = P^-1 - V diag(lambda / (1 + lambda)) V^T``,

exact where the neglected eigenvalues are zero. They are found by a randomized range finder
in the ``P`` inner product (Halko, Martinsson & Tropp 2011; Saibaba, Lee & Kitanidis 2016,
*Numer. Linear Algebra Appl.* 23, 314-339): blocks of random directions are mapped by
``P^-1 H``, made P-orthonormal, and the Rayleigh-Ritz pairs of the space they span give
``V``. Blocks are added until a block's largest Rayleigh quotient falls under
``eigenvalue_floor``, or the rank reaches ``max_rank``. A neglected direction lowers no variance
by more than its eigenvalue times the cell's prior variance (the eigenvectors are complete in
the ``P`` inner product, so their squares sum to the prior variance), which bounds the error of
stopping there.

Conjugate-gradient probing of ``C`` was tried first and abandoned: where the trade-off is small
beside the data's weight (a synthetic 2.5-D chargeability fit cooled to a trade-off of 2e-4) ``H + P`` spans
ten orders of magnitude, and after 2000 iterations the solves, preconditioned by the diagonal or
by ``P`` itself, were still wrong by most of their size. The low-rank form needs no solve with
``H + P``: only products with ``H`` and solves with ``P``, which is sparse and factorised once.

The prior's own variances, the diagonal of ``P^-1``, are taken by probing (Tang & Saad 2012,
*Numer. Linear Algebra Appl.* 19, 485-501): the cells are coloured so that two cells of one
colour lie at least ``period_cells - 1`` of the smallest cells apart along some axis, and one
solve with ``P``'s factor per colour, its cells given random signs and scaled by the square
root of ``P``'s diagonal, returns each cell's variance plus random-signed covariances with the
far cells of its colour, which the smoothing prior makes small. The solves are sparse
substitutions, so the colours can be many. Each cell's posterior variance is its prior variance
less the data's share, which the kept directions give exactly. Where the readings pin a cell
(leave it under ``SUBTRACTED_SHARE`` of its prior variance) the prior's probing error would be
enlarged by the prior's variance over the posterior's, so that cell's prior variance is solved
exactly instead.

The estimate's own error is measured, not assumed. ``check_cells`` cells are drawn from the
assessed population and solved again as a reference: the prior's variance by one solve with
``P``, the posterior's by preconditioned conjugate gradients on ``H + P`` with the low-rank
inverse itself as the preconditioner, which leaves only the neglected directions to solve. Their
errors are recorded, and the check says whether it verifies anything (``verification``): only
where every reference solve converged. A reference stopped short is not the cell's variance, so
its error measures are not the estimate's; and a converged sample shows the error's typical
size, not its largest over the grid.

The estimate is the one its settings give, whatever the machine. The kept directions may take
at most a share of the memory free when it starts (``MEMORY_SHARE``); an estimate that would
need more is refused (``PosteriorRefused``), never computed at a lower rank, which would make a
variance depend on what other processes held.

The prior is the regularisation, and every record says what that means. Where the readings
see a cell weakly its posterior standard deviation is the prior's, which is set by the
trade-off and the regularisation's weights: a choice made for a stable fit (the discrepancy
principle picks the trade-off), not knowledge of the ground. A weakly regularised fit then
gives standard deviations no rock has: the synthetic chargeability section cooled to a
trade-off of 2e-4, as fits were before 3 December 2026, gave 8 to 150 V/V against a ceiling of
0.5, where its smoothest fit at the target (``core/trade_off.py``) gives 22 to 58 mV/V against
one of 500. A record says where the prior is wider than the bounds (``prior_scale``). The ratio of the posterior to the prior standard deviation
(``SpreadEstimate.ratio``) does not carry the prior's scale: 1 where the readings add nothing,
towards 0 where they fix the cell.

Also ignored, and recorded: the forward operator's curvature beyond the final model (a DC fit
is nonlinear in log conductivity), and for a sparse (IRLS) fit that its lp-norm prior is not
Gaussian (the posterior is that of the reweighted least squares at the fit's final weights).

Cells held at a bound (the caller's rule, the one its models' ``*_at_bound`` fields use) are
conditioned on: the projected Gauss-Newton solver fixes them while it moves the others (its
reduced Hessian), so the posterior is that of the free cells with the held ones at their bound,
and a held cell has no standard deviation (NaN). Its true posterior is cut off at the bound,
which a Gaussian about the bound does not describe. A cell at a floor of zero is not held under
that rule (zero is the physical floor of susceptibility and chargeability): it keeps the spread
of the unbounded Gaussian, half of which lies below zero, which says how much the readings would
let it hold.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from time import perf_counter
from typing import Any, NamedTuple

import numpy as np

__all__ = [
    "MEMORY_SHARE",
    "METHOD",
    "NormalOperator",
    "RATIO_READING",
    "PosteriorRefused",
    "PosteriorSettings",
    "SpreadEstimate",
    "conjugate_gradients",
    "posterior_spread",
    "prior_scale",
    "probe_colours",
    "simpeg_normal_operator",
    "spread_summary",
    "verification",
]

METHOD = (
    "linearised (Laplace, Gauss-Newton) posterior at the final model: the diagonal of "
    "(J^T W_d^T W_d J + beta W_m^T W_m)^-1 with the fit's own data weights, regularisation, "
    "sensitivity weights and trade-off (Tarantola 2005; Aster, Borchers & Thurber), as the "
    "prior covariance less the low-rank update of the data's generalized eigenvectors (Flath et "
    "al. 2011; Bui-Thanh et al. 2013) found by a randomized range finder in the prior's inner "
    "product (Saibaba, Lee & Kitanidis 2016), the prior's variances by coloured probing (Tang & "
    "Saad 2012), its error measured on exactly solved cells"
)

#: What a ratio field says, as every record states it.
RATIO_READING = (
    "the posterior standard deviation over the regularisation's own read as a prior: how far the "
    "readings narrow the prior, 1 where they add nothing, towards 0 where they fix the value; it "
    "does not carry the prior's absolute scale, though a stronger prior is narrowed less"
)

IGNORES = (
    "the forward operator's nonlinearity beyond the final model",
    "that the regularisation read as a prior (smoothness, smallness, sensitivity weighting and "
    "trade-off) is a choice made for a stable fit, not knowledge of the ground: where the "
    "readings see a cell weakly its standard deviation is that prior's",
    "the bounds: cells held at one are fixed at it and have no standard deviation, and a cell "
    "at a floor of zero keeps the spread of the unbounded Gaussian, half of it below zero",
    "error in the readings' uncertainties, which scale the data's part of every variance",
)


@dataclass(frozen=True)
class PosteriorSettings:
    """How the posterior's diagonal is estimated.

    ``eigenvalue_floor``: directions of the data term whose eigenvalue relative to the prior
    falls under it are neglected, each lowering no variance by more than that fraction of the
    cell's prior variance. Judgement: 0.001.

    ``max_rank`` caps the directions kept, and with them the memory, ``max_rank`` vectors of
    the model's size; ``block`` directions are drawn at a time, two products with the data
    term each. Judgement: 2000 directions are 800 MB on 50,000 cells.

    ``period_cells`` sets the colouring of the probes: two cells probed together lie at least
    ``period_cells - 1`` of the smallest cells apart along some axis, at ``period_cells``
    squared (a section) or cubed (a volume) probes, each a sparse solve and a product with the
    kept directions, none with the data term. Judgement, from the 800-cell problem of the tests
    (60 readings 2 m above 10 m cells, smoothing over one cell): a period of 4 leaves an error
    of the standard deviation of 2.1 % root mean square and 14 % at most, 6 leaves 0.8 % and
    6.6 %, 8 leaves 0.07 % and 1.1 %.

    ``exact_cells``: at most so many cells the readings pin have their prior block solved
    exactly, one sparse solve each. Judgement: 5000.

    ``check_cells`` cells are solved exactly to measure the estimate's error, by conjugate
    gradients to ``relative_tolerance`` in the energy norm, at most ``max_iterations`` each.
    The error is uneven, a few cells carrying most of it, so a sample of 16 (judgement) shows
    its typical size and can miss its largest.
    """

    eigenvalue_floor: float = 1e-3
    max_rank: int = 2000
    block: int = 32
    period_cells: int = 8
    exact_cells: int = 5000
    check_cells: int = 16
    relative_tolerance: float = 1e-6
    max_iterations: int = 200
    seed: int = 0

    def __post_init__(self):
        if not 0 < self.eigenvalue_floor < 1:
            raise ValueError("eigenvalue_floor must lie between zero and one")
        if not 0 < self.relative_tolerance < 1:
            raise ValueError("relative_tolerance must lie between zero and one")
        if type(self.period_cells) is not int or self.period_cells < 2:
            raise ValueError("period_cells must be a whole number of cells, 2 or more")
        for name in ("check_cells", "exact_cells"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a whole number, 0 or more")
        for name in ("max_rank", "block", "max_iterations"):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive whole number")
        if type(self.seed) is not int:
            raise ValueError("seed must be a whole number")

    def record(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SpreadEstimate:
    """The posterior and prior covariance of each cell's parameters and how they were found.

    ``blocks`` holds, per cell, the posterior covariance of its ``components`` parameters with
    each other, shape ``(cells, components, components)``, and ``prior`` the prior's: a scalar
    model's variance is ``blocks[:, 0, 0]``. A held cell's blocks are NaN.
    """

    blocks: np.ndarray
    prior: np.ndarray
    record: dict[str, Any]

    @property
    def variance(self) -> np.ndarray:
        """Each parameter's posterior variance, in the operator's parameter order."""

        return np.concatenate([self.blocks[:, a, a] for a in range(self.blocks.shape[1])])

    @property
    def standard_deviation(self) -> np.ndarray:
        return np.sqrt(self.variance)

    @property
    def ratio(self) -> np.ndarray:
        """Each parameter's posterior standard deviation over its prior's: 1 where the
        readings add nothing to the regularisation, towards 0 where they fix the value."""

        return self.standard_deviation / self.prior_standard_deviation

    @property
    def prior_standard_deviation(self) -> np.ndarray:
        """Each parameter's standard deviation under the regularisation read as a prior."""

        return np.sqrt(np.concatenate([self.prior[:, a, a] for a in range(self.prior.shape[1])]))


class PosteriorRefused(MemoryError):
    """An estimate whose kept directions would take more memory than it may: refused rather
    than computed at a lower rank than its settings ask for."""


class NormalOperator(NamedTuple):
    """A fit's objective over two near its final model: its data term and its prior."""

    #: Multiplies an ``(n, k)`` block by the data term ``J^T W_d^T W_d J``.
    data: Callable[[np.ndarray], np.ndarray]
    #: The data term's diagonal, or one at least as large (taken without a Huber misfit's
    #: curvature weights, which are at most one).
    data_diagonal: np.ndarray
    #: The regularisation term ``beta W_m^T W_m``, sparse: the prior's precision.
    prior: Any


def probe_colours(centres, cell, period: int) -> np.ndarray:
    """A colour for each cell such that two cells of one colour lie at least ``period - 1``
    smallest cells apart along some axis.

    A cell's index along an axis is the number of smallest cells (``cell``, one width or one
    per axis) between the lowest centre and its own. Two different cells of a tensor mesh or
    of an octree whose cells are whole multiples of the smallest differ in that index along
    some axis, since their centres are at least one smallest cell apart there; the colour is
    the index along each axis modulo ``period``, so two cells sharing it differ by a whole
    multiple of ``period`` along some axis.
    """

    centres = np.asarray(centres, dtype=float)
    widths = np.broadcast_to(np.asarray(cell, dtype=float), (centres.shape[1],))
    index = np.floor((centres - centres.min(axis=0)) / widths + 1e-6).astype(np.int64)
    colour = np.zeros(len(centres), dtype=np.int64)
    for axis in range(centres.shape[1]):
        colour = colour * period + index[:, axis] % period
    return colour


#: The iterations over which a conjugate-gradient solve's error is estimated (Strakos & Tichy
#: 2002 use a few; judgement).
ERROR_DELAY = 4


def conjugate_gradients(
    apply: Callable[[np.ndarray], np.ndarray],
    rhs: np.ndarray,
    precondition: Callable[[np.ndarray], np.ndarray],
    *,
    relative_tolerance: float,
    max_iterations: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Solve ``A X = rhs`` column by column with preconditioned conjugate gradients.

    The columns are independent solves run in step, so ``apply`` (``A``) and ``precondition``
    (the inverse of a symmetric positive definite approximation of ``A``) are called once per
    iteration with the columns still being solved, as an ``(n, k)`` block. Returns the
    solutions, each column's iterations and its estimated error relative to its solution.

    A solve stops on its error in the energy norm ``||x - x_k||_A``, estimated after Strakos &
    Tichy (2002, *ETNA* 13, 56-80): each step adds ``alpha_k r_k^T z_k`` to ``||x_k||_A^2``, and
    the steps of the last ``ERROR_DELAY`` iterations bound the error of the iterate before them
    from below, an estimate that holds in floating point. A residual would not serve: where
    ``A`` spans ten orders of magnitude the residual stalls at rounding times the largest
    eigenvalue, a fifth of the right-hand side on the synthetic chargeability fit.
    """

    rhs = np.asarray(rhs, dtype=float)
    columns = rhs.shape[1]
    solution = np.zeros_like(rhs)
    residual = rhs.copy()
    direction = np.asarray(precondition(residual), dtype=float).reshape(rhs.shape)
    rz = np.sum(residual * direction, axis=0)
    iterations = np.zeros(columns, dtype=int)
    relative = np.where(rz > 0, 1.0, 0.0)
    energy = np.zeros(columns)
    recent = np.zeros((ERROR_DELAY, columns))
    running = np.flatnonzero(rz > 0)
    for _ in range(max_iterations):
        if not len(running):
            break
        product = np.asarray(apply(direction[:, running]), dtype=float)
        curvature = np.sum(direction[:, running] * product, axis=0)
        step = rz[running] / curvature
        solution[:, running] += step * direction[:, running]
        residual[:, running] -= step * product
        iterations[running] += 1
        gained = step * rz[running]
        energy[running] += gained
        recent[iterations[running] % ERROR_DELAY, running] = gained
        relative[running] = np.sqrt(recent[:, running].sum(axis=0) / energy[running])
        preconditioned = np.asarray(precondition(residual[:, running]), dtype=float).reshape(
            len(rhs), len(running)
        )
        updated = np.sum(residual[:, running] * preconditioned, axis=0)
        direction[:, running] = preconditioned + (updated / rz[running]) * direction[:, running]
        rz[running] = updated
        going = (iterations[running] < ERROR_DELAY) | (relative[running] > relative_tolerance)
        running = running[going & (updated > 0)]
    return solution, iterations, relative


def posterior_spread(
    operator: NormalOperator,
    centres: np.ndarray,
    cell,
    *,
    components: int = 1,
    held: np.ndarray | None = None,
    population: np.ndarray | None = None,
    settings: PosteriorSettings = PosteriorSettings(),
    solver: Any = None,
    memory_bytes: float | None = None,
) -> SpreadEstimate:
    """The posterior and prior covariance blocks of each cell, ``(H + P)^-1`` and ``P^-1`` for
    ``operator``'s data term ``H`` and prior ``P``.

    The ``n = cells x components`` parameters are ordered component by component, as SimPEG
    orders a vector model. ``centres`` and ``cell`` place the cells for the colouring.
    ``held`` marks the cells fixed at a bound, conditioned on and left NaN; ``population`` the
    cells the check is drawn from (the assessed core), every free cell by default. ``solver``
    is the pymatsolver class that factorises ``P`` (SciPy's LU by default). ``memory_bytes``
    is the most the kept directions may take: an estimate that needs more is refused
    (``PosteriorRefused``), so memory never changes the rank and with it the variances.
    """

    import scipy.sparse as sp

    started = perf_counter()
    centres = np.asarray(centres, dtype=float)
    cells = len(centres)
    count = cells * components
    held_cells = np.zeros(cells, bool) if held is None else np.asarray(held, bool)
    free = np.tile(~held_cells, components)
    rng = np.random.default_rng(settings.seed)
    counts = {"data_products": 0, "prior_solves": 0}

    # The held parameters are fixed: both terms act on the free ones alone, and the prior is
    # the identity on the held ones so its factor stays regular; nothing reaches them.
    kept = sp.diags(free.astype(float))
    prior = sp.csr_matrix(kept @ sp.csr_matrix(operator.prior, dtype=float) @ kept)
    prior = sp.csr_matrix(0.5 * (prior + prior.T) + sp.diags((~free).astype(float)))
    if prior.shape != (count, count):
        raise ValueError("the prior must hold one row per parameter")
    data_diagonal = np.where(free, np.asarray(operator.data_diagonal, dtype=float), 0.0)
    if solver is None:
        from pymatsolver import SolverLU as solver
    factor = solver(prior)

    def data(block):
        counts["data_products"] += block.shape[1]
        return np.asarray(operator.data(block * free[:, None]), dtype=float) * free[:, None]

    def prior_solve(block):
        counts["prior_solves"] += block.shape[1]
        return np.asarray(factor * np.asarray(block, dtype=float)).reshape(block.shape)

    basis, share, rank_record = _data_directions(
        data, prior, prior_solve, count, settings, rng, memory_bytes
    )
    rank_record["rank_cap"] = {
        "settings": settings.max_rank,
        "used": settings.max_rank,
        "memory_bytes": memory_bytes,
        "memory": MEMORY_RULE,
    }

    def posterior(block):
        return prior_solve(block) - basis.dot(share @ basis.transpose_dot(block))

    colours = probe_colours(centres, cell, settings.period_cells)
    signs = rng.choice((-1.0, 1.0), size=count)
    probe = _Probes(colours, signs, held_cells, components, settings.block)
    prior_diagonal = prior.diagonal()
    prior_blocks = probe.blocks(prior_solve, prior_diagonal)
    # The posterior block is the prior's less the data's share, which the kept directions give
    # exactly. The prior's probing error is small, its correlations being short, but it is
    # enlarged by the prior's variance over the posterior's. Where the readings leave less than
    # ``SUBTRACTED_SHARE`` of the prior's variance (cells they pin, beside the electrodes or
    # under the sensors) the prior's block is solved exactly instead, up to ``exact_cells``
    # cells, the most pinned first; past that the posterior is probed directly, scaled by the
    # full Hessian's diagonal so that a pinned cell does not take a weakly seen cell's
    # covariance as its own (on a synthetic chargeability section that left up to 15 % error).
    reduction = _low_rank_blocks(basis, share, cells, components)
    kept_share = np.min(
        [1.0 - reduction[:, a, a] / prior_blocks[:, a, a] for a in range(components)], axis=0
    )
    pinned = np.flatnonzero((kept_share < SUBTRACTED_SHARE) & ~held_cells)
    pinned = pinned[np.argsort(kept_share[pinned])]
    exact = pinned[: settings.exact_cells]
    prior_blocks[exact] = _exact_blocks(prior_solve, exact, cells, components, settings.block)
    blocks = prior_blocks - reduction
    probed = pinned[settings.exact_cells :]
    if len(probed):
        direct = probe.blocks(posterior, prior_diagonal + data_diagonal)
        blocks[probed] = direct[probed]
    # Readings can only narrow a variance, so an estimate the probing put above the prior's
    # takes the prior's, and none falls under the reciprocal of the full Hessian's diagonal.
    floor = (1.0 / (prior_diagonal + data_diagonal)).reshape(components, cells).T
    for a in range(components):
        blocks[:, a, a] = np.clip(blocks[:, a, a], floor[:, a], prior_blocks[:, a, a])
    check = _check(
        prior,
        data,
        prior_solve,
        posterior,
        (prior_blocks, blocks),
        held_cells,
        population,
        settings,
        rng,
    )
    blocks[held_cells] = np.nan
    prior_blocks[held_cells] = np.nan
    record = {
        "method": METHOD,
        "settings": settings.record(),
        "parameters": count,
        "components": components,
        "held_cells_excluded": int(held_cells.sum()),
        "data_directions": rank_record,
        "probes": {
            "colours": int(len(np.unique(colours[~held_cells]))),
            "per_estimate": len(probe.probes),
            "period_cells": settings.period_cells,
            "scaled_by": "the square root of the diagonal of the prior (prior variances) and of "
            "the full Hessian (posterior variances), each variance floored at its reciprocal",
            "pinned_cells": len(pinned),
            "pinned_share": SUBTRACTED_SHARE,
            "pinned_prior_solved_exactly": len(exact),
            "pinned_posterior_probed_directly": len(probed),
        },
        "data_products": counts["data_products"],
        "prior_solves": counts["prior_solves"],
        "check": check,
        "ignores": list(IGNORES),
        "elapsed_seconds": perf_counter() - started,
    }
    return SpreadEstimate(blocks, prior_blocks, record)


def _exact_blocks(prior_solve, chosen, cells, components, batch) -> np.ndarray:
    """The prior covariance blocks of the ``chosen`` cells, one solve with ``P`` per parameter,
    ``batch`` cells at a time."""

    blocks = np.zeros((len(chosen), components, components))
    for start in range(0, len(chosen), batch):
        part = chosen[start : start + batch]
        rows = np.concatenate([a * cells + part for a in range(components)])
        unit = np.zeros((cells * components, len(rows)))
        unit[rows, np.arange(len(rows))] = 1.0
        solution = prior_solve(unit)
        for a in range(components):
            for b in range(components):
                columns = a * len(part) + np.arange(len(part))
                blocks[start : start + len(part), b, a] = solution[b * cells + part, columns]
    return 0.5 * (blocks + np.swapaxes(blocks, 1, 2))


class _Probes:
    """Coloured probes with random signs, and the covariance blocks they give of an operator.

    Each probe is scaled by the square root of a diagonal the operator's inverse is close to;
    its reciprocal is a lower bound on each variance (for a positive definite matrix
    ``C_ii >= 1 / A_ii``), which floors the estimates."""

    def __init__(self, colours, signs, held, components, block):
        self.cells = len(colours)
        self.components = components
        self.signs = signs
        self.block = block
        self.probes = [
            (component, np.flatnonzero((colours == colour) & ~held))
            for component in range(components)
            for colour in np.unique(colours[~held])
        ]

    def blocks(self, apply, diagonal) -> np.ndarray:
        cells, components = self.cells, self.components
        scale = np.sqrt(diagonal)
        blocks = np.zeros((cells, components, components))
        for start in range(0, len(self.probes), self.block):
            batch = self.probes[start : start + self.block]
            rhs = np.zeros((cells * components, len(batch)))
            for column, (component, members) in enumerate(batch):
                rows = component * cells + members
                rhs[rows, column] = self.signs[rows] * scale[rows]
            solution = apply(rhs)
            for column, (component, members) in enumerate(batch):
                rows = component * cells + members
                weight = self.signs[rows] / scale[rows]
                for other in range(components):
                    blocks[members, other, component] = (
                        solution[other * cells + members, column] * weight
                    )
        blocks = 0.5 * (blocks + np.swapaxes(blocks, 1, 2))
        floor = (1.0 / diagonal).reshape(components, cells).T
        for a in range(components):
            blocks[:, a, a] = np.maximum(blocks[:, a, a], floor[:, a])
        return blocks


class _Basis:
    """A P-orthonormal basis kept as the blocks it was found in. Joining them into one array
    would copy the whole basis at every block, twice its memory at the end."""

    def __init__(self, count: int):
        self.count = count
        self.blocks: list[np.ndarray] = []

    @property
    def width(self) -> int:
        return sum(block.shape[1] for block in self.blocks)

    def append(self, block: np.ndarray) -> None:
        self.blocks.append(np.ascontiguousarray(block))

    def transpose_dot(self, values: np.ndarray) -> np.ndarray:
        if not self.blocks:
            return np.zeros((0,) + values.shape[1:])
        return np.vstack([block.T @ values for block in self.blocks])

    def dot(self, values: np.ndarray) -> np.ndarray:
        result = np.zeros((self.count,) + values.shape[1:])
        start = 0
        for block in self.blocks:
            result += block @ values[start : start + block.shape[1]]
            start += block.shape[1]
        return result

    def rows(self, index: np.ndarray) -> np.ndarray:
        if not self.blocks:
            return np.zeros((len(index), 0))
        return np.hstack([block[index] for block in self.blocks])


def _low_rank_blocks(basis, share, cells, components, rows=4096) -> np.ndarray:
    """Each cell's block of ``Q M Q^T``, ``rows`` cells at a time."""

    blocks = np.zeros((cells, components, components))
    for start in range(0, cells, rows):
        part = np.arange(start, min(start + rows, cells))
        parts = [basis.rows(a * cells + part) for a in range(components)]
        mapped = [values @ share for values in parts]
        for a in range(components):
            for b in range(components):
                blocks[part, a, b] = np.sum(mapped[a] * parts[b], axis=1)
    return blocks


def _data_directions(data, prior, prior_solve, count, settings, rng, memory_bytes=None):
    """The data term's generalized eigen-directions relative to the prior: a P-orthonormal
    basis ``Q`` of the space they span and the small matrix ``M`` such that the data's share of
    the posterior covariance is ``Q M Q^T`` (``M = R diag(lambda / (1 + lambda)) R^T`` for the
    Rayleigh-Ritz rotation ``R``), their eigenvalues, largest first, and the record of how they
    were found. The eigenvectors ``Q R`` are never formed, which would double the memory. A
    basis that would outgrow ``memory_bytes`` is refused (``PosteriorRefused``)."""

    basis = _Basis(count)
    projected = np.zeros((0, 0))
    last = np.inf
    blocks = 0
    while basis.width < settings.max_rank:
        width = min(settings.block, settings.max_rank - basis.width)
        needed = 8.0 * count * (basis.width + width)
        if memory_bytes is not None and needed > memory_bytes:
            raise PosteriorRefused(
                f"the linearised posterior is refused: {basis.width + width} of at most "
                f"{settings.max_rank} directions of {count} parameters need {needed / 2**30:.2f} "
                f"GiB, over the {memory_bytes / 2**30:.2f} GiB it may take; a lower rank would "
                "make the estimate depend on the memory free, so set a lower posterior rank "
                "(a numerical setting the run records) or estimate it where the memory is free"
            )
        trial = prior_solve(data(rng.standard_normal((count, width))))
        added = _p_orthonormal(trial, basis, prior)
        blocks += 1
        if not added.shape[1]:
            # The data term's range is spanned: every reading's direction is in the basis.
            last = 0.0
            break
        mapped = data(added)
        cross = basis.transpose_dot(mapped)
        own = added.T @ mapped
        size = basis.width
        grown = np.zeros((size + added.shape[1],) * 2)
        grown[:size, :size] = projected
        grown[:size, size:] = cross
        grown[size:, :size] = cross.T
        grown[size:, size:] = 0.5 * (own + own.T)
        projected = grown
        basis.append(added)
        last = float(np.linalg.eigvalsh(0.5 * (own + own.T)).max())
        if last < settings.eigenvalue_floor:
            break
    if not basis.width:
        return basis, np.zeros((0, 0)), {"rank": 0, "blocks": blocks}
    values, rotation = np.linalg.eigh(projected)
    order = np.argsort(values)[::-1]
    values, rotation = np.maximum(values[order], 0.0), rotation[:, order]
    # Directions under the floor are neglected like those never found: a kernel held in single
    # precision leaves rounding of about 1e-14 of the largest eigenvalue in the basis beyond the
    # readings' range.
    kept = values >= settings.eigenvalue_floor
    capped = basis.width >= settings.max_rank and last >= settings.eigenvalue_floor
    rotation, values = rotation[:, kept], values[kept]
    share = (rotation * (values / (1.0 + values))) @ rotation.T
    if not len(values):
        return basis, share, {"rank": 0, "basis": basis.width, "blocks": blocks}
    return (
        basis,
        share,
        {
            "rank": int(len(values)),
            "basis": basis.width,
            "blocks": blocks,
            "largest_eigenvalue": float(values[0]),
            "smallest_kept_eigenvalue": float(values[-1]),
            "last_block_largest_eigenvalue": float(last),
            "above_one": int((values > 1.0).sum()),
            # The trace of the data's share of the posterior: how many directions the readings
            # set rather than the prior (the degrees of freedom for signal; Tarantola 2005).
            "degrees_of_freedom_for_signal": float(np.sum(values / (1.0 + values))),
            "stopped": "rank cap" if capped else "eigenvalue floor or the data's full range",
        },
    )


#: The share of the memory available when a posterior starts that its kept directions may take
#: (``posterior_spread(memory_bytes=...)``, as the callers pass it). Judgement: a quarter leaves
#: the rest to the fit's own state, which the posterior runs beside. An execution limit only:
#: past it the estimate is refused, never made at a lower rank (``MEMORY_RULE``).
MEMORY_SHARE = 0.25
MEMORY_RULE = (
    "the memory free when the estimate started bounds the kept directions; an estimate needing "
    "more is refused, never computed at a lower rank, so the rank is the settings' alone"
)


#: The share of a cell's prior variance under which the readings pin it: its posterior is the
#: prior's less the data's share, and the prior's probing error is enlarged by the reciprocal of
#: the share, so under it the prior's block is solved exactly (``posterior_spread``). Judgement.
SUBTRACTED_SHARE = 0.05


#: The share of a trial direction's squared length that must remain once the basis is taken
#: out for it to count as new. Rounding leaves about 1e-32 of it (1e-16 of its length) in a
#: direction the basis already spans; a true direction leaves its eigenvalue's share of the
#: largest, squared, and the eigenvalues of a weakly regularised fit span ten orders of
#: magnitude (a synthetic 2.5-D chargeability fit: 1.9e10 to 2). At 1e-10 that fit lost 15 of
#: its 81 directions and its standard deviations were 13 % low; judgement: 1e-24.
NEW_DIRECTION = 1e-24
#: The share of a block's largest squared norm under which its Gram matrix's eigenvalues are
#: rounding (about 1e-16 of the largest). Judgement.
BLOCK_ROUNDING = 1e-12


def _p_orthonormal(trial, basis, prior):
    """``trial``'s columns made orthonormal in the ``P`` inner product and to ``basis``, by two
    passes of projection and a Cholesky factorisation of their Gram matrix; columns that add
    no new direction are dropped: those left with less than ``NEW_DIRECTION`` of the largest
    column's squared norm once the basis is taken out, which is rounding once the basis spans
    the data term's range, and those under ``BLOCK_ROUNDING`` of the block's largest, which
    its Gram matrix cannot resolve. A direction so dropped stays in the next block's trial
    directions and is found there, once the larger ones are in the basis."""

    before = float(np.max(np.sum(trial * (prior @ trial), axis=0)))
    for _ in range(2):
        trial = trial - basis.dot(basis.transpose_dot(prior @ trial))
    gram = trial.T @ (prior @ trial)
    gram = 0.5 * (gram + gram.T)
    values, rotation = np.linalg.eigh(gram)
    keep = (values > before * NEW_DIRECTION) & (values > values.max() * BLOCK_ROUNDING)
    if not keep.any():
        return np.zeros((trial.shape[0], 0))
    whitened = trial @ (rotation[:, keep] / np.sqrt(values[keep]))
    # One more pass against the basis, after which the new columns are P-orthonormal to it
    # and among themselves to rounding.
    whitened = whitened - basis.dot(basis.transpose_dot(prior @ whitened))
    gram = whitened.T @ (prior @ whitened)
    lower = np.linalg.cholesky(0.5 * (gram + gram.T))
    return np.linalg.solve(lower, whitened.T).T


def _check(prior, data, prior_solve, posterior, estimates, held, population, settings, rng):
    """The estimate's error on cells solved exactly. Each checked cell's prior variance comes
    from a solve with ``P``, its low-rank posterior variance from the low-rank inverse applied
    to its unit vector, and its full posterior variance from conjugate gradients on ``H + P``
    preconditioned by that inverse, which leaves only the neglected directions to solve. The
    probing error is the estimate against the low-rank value, the rank's error the low-rank
    value against the full one."""

    prior_blocks, blocks = estimates
    cells, components = blocks.shape[:2]
    pool = np.flatnonzero(~held if population is None else (np.asarray(population, bool) & ~held))
    wanted = min(settings.check_cells, len(pool) * components)
    if not wanted:
        return {"cells": 0, "reason": "no cells were checked"}
    drawn = rng.choice(len(pool) * components, wanted, replace=False)
    chosen = [(int(pool[k % len(pool)]), int(k // len(pool))) for k in drawn]
    rows = np.array([a * cells + i for i, a in chosen])
    columns = np.arange(len(chosen))
    unit = np.zeros((cells * components, len(chosen)))
    unit[rows, columns] = 1.0
    prior_exact = prior_solve(unit)[rows, columns]
    low_rank_exact = posterior(unit)[rows, columns]
    solution, iterations, relative = conjugate_gradients(
        lambda block: data(block) + prior @ block,
        unit,
        posterior,
        relative_tolerance=settings.relative_tolerance,
        max_iterations=settings.max_iterations,
    )
    exact = solution[rows, columns]
    prior_estimate = np.array([prior_blocks[i, a, a] for i, a in chosen])
    estimate = np.array([blocks[i, a, a] for i, a in chosen])

    def errors(values, truth):
        relative_sd = np.sqrt(np.maximum(values, 0.0) / truth) - 1.0
        return float(np.sqrt(np.mean(relative_sd**2))), float(np.abs(relative_sd).max())

    total, worst = errors(estimate, exact)
    probing, _ = errors(estimate, low_rank_exact)
    rank, _ = errors(low_rank_exact, exact)
    prior_error, _ = errors(prior_estimate, prior_exact)
    record = {
        "cells": len(chosen),
        "drawn_from": "the assessed core" if population is not None else "every free cell",
        "rms_relative_error_sd": total,
        "max_abs_relative_error_sd": worst,
        "probing_rms_relative_error_sd": probing,
        "rank_rms_relative_error_sd": rank,
        "prior_rms_relative_error_sd": prior_error,
        "solves": {
            "iterations_median": float(np.median(iterations)),
            "iterations_max": int(iterations.max()),
            "unconverged": int((relative > settings.relative_tolerance).sum()),
            "largest_relative_error": float(relative.max()),
            "error_measure": "energy norm of the error relative to the solution's, after "
            "Strakos & Tichy (2002)",
        },
        "basis": "each checked cell solved again as a reference: its prior variance by a solve "
        "with the prior's factor, its posterior variance by conjugate gradients on the full "
        "Hessian preconditioned by the low-rank inverse, to the relative tolerance in at most "
        "max_iterations; a solve that stopped short (solves.unconverged) is no reference",
    }
    return {**record, **verification(record)}


def verification(check: Mapping[str, Any] | None) -> dict[str, Any]:
    """Whether an estimate's check (its record's ``check``) verifies it: only where cells were
    checked and every reference solve converged. A record written before the check said so is
    read from its counts."""

    if not check or not check.get("cells"):
        return {"verified": False, "status": "not checked"}
    cells = int(check["cells"])
    unconverged = (check.get("solves") or {}).get("unconverged")
    if unconverged is None:
        return {"verified": False, "status": "not verified: the check recorded no solve counts"}
    if unconverged:
        return {
            "verified": False,
            "status": f"not verified: {int(unconverged)} of {cells} reference solves did not "
            "converge, so the error measured against them is not the estimate's",
        }
    return {
        "verified": True,
        "status": f"verified on {cells} sampled cells, every reference solve converged; a "
        "sample shows the error's typical size, not its largest over the model",
    }


def simpeg_normal_operator(problem, model) -> NormalOperator:
    """The data term and prior of a SimPEG inverse problem's objective at ``model``, each half
    of its share of SimPEG's Hessian.

    The terms are the ones SimPEG's solver uses (``BaseInvProblem.evalFunction``): the data
    misfit's Gauss-Newton term with its weights (a Huber misfit's curvature weights included)
    and the trade-off times the regularisation's, with the sensitivity and IRLS weights the
    problem holds. They are built here rather than by ``evalFunction``, which would overwrite
    the misfit and model norm a fit's record reads from its problem.
    """

    model = np.asarray(model, dtype=float)
    fields = problem.getFields(model, store=False, deleteWarmstart=False)
    # A Jacobian stored on disk in row blocks (``ip.sensitivities``) takes a whole block of
    # directions per pass, so the disk is read once for all of them rather than once each.
    blockwise = hasattr(problem.dmisfit, "_normal_product") and hasattr(
        problem.dmisfit.simulation, "JtWJvec"
    )

    def data(block):
        block = np.asarray(block, dtype=float)
        if blockwise:
            return np.asarray(problem.dmisfit.deriv2(model, block, f=fields)) / 2.0
        return (
            np.column_stack(
                [
                    problem.dmisfit.deriv2(model, block[:, k], f=fields)
                    for k in range(block.shape[1])
                ]
            )
            / 2.0
        )

    diagonal = np.zeros(model.size)
    for misfit in getattr(problem.dmisfit, "objfcts", [problem.dmisfit]):
        simulation = misfit.simulation
        if hasattr(simulation, "getJtJdiag"):
            diagonal += np.asarray(simulation.getJtJdiag(model, W=misfit.W), dtype=float)
        else:
            jacobian = np.asarray(simulation.getJ(model))
            diagonal += np.sum(np.asarray(misfit.W @ jacobian) ** 2, axis=0)
    return NormalOperator(data, diagonal, 0.5 * float(problem.beta) * problem.reg.deriv2(model))


def spread_summary(values, ground) -> dict:
    """The 10th, 50th and 90th percentiles of ``values`` over the ``ground`` cells that have
    one."""

    values = np.asarray(values, dtype=float)
    inside = np.asarray(ground, bool) & np.isfinite(values)
    if not inside.any():
        return {"cells": 0}
    p10, p50, p90 = np.percentile(values[inside], [10, 50, 90])
    return {"cells": int(inside.sum()), "p10": float(p10), "median": float(p50), "p90": float(p90)}


def prior_scale(prior_sd, ground, span: float) -> dict:
    """How wide the regularisation is as a prior over ``ground``, against ``span``, the width of
    the bounds the fit was given, all in the field's unit.

    A prior wider than the bounds allows values no fit may take, so where the readings see a
    cell weakly its standard deviation describes the trade-off, not the ground: the synthetic
    2.5-D chargeability section of the tests, cooled to a trade-off of 2e-4, allowed about 90 V/V
    a cell against a ceiling of 0.5. The ratio field is then the one to read."""

    span = float(span)
    summary = spread_summary(prior_sd, ground)
    wider = bool(summary.get("cells")) and summary["median"] > span
    return {
        "core_prior_sd": summary,
        "bounds_span": float(span),
        "prior_wider_than_bounds": wider,
        **(
            {
                "reading": "the regularisation read as a prior is wider than the bounds: where "
                "the readings see a cell weakly its standard deviation describes the trade-off, "
                "not the ground; read the ratio field"
            }
            if wider
            else {}
        ),
    }
