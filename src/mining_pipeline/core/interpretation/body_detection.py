"""Whether the readings rule out a target body where a model cannot say what the ground is.

Below an inversion's depth of investigation its values come from the regularisation, not from
the readings, so the drill calculation commits nothing there. The readings can still say what
the ground is not. A body strong enough to be a target there would add its own signature to the
readings, and where that signature would stand clear of everything else the readings vary by,
its absence rules the body out.

Everything else is the readings' background: a trend (a levelling offset, a regional slope, a
layered chargeability) and a stationary Matern field with noise around it. The field's
smoothness, strength and ranges and the noise's scale are fitted to the readings themselves by
restricted maximum likelihood (REML), so the test assumes no more about the rest of the ground
than the readings show. A body's contrast is then estimated by generalised least squares against
that background with the trend profiled out, and its information (one over its variance) says
how well the readings could see it.

The hypothesis that the body is at least a given contrast is weighed by its likelihood relative
to the best-supported contrast (Shafer 1976, ch. 11; Denoeux 2014), the belief against it being
one minus that ratio. A body is an excess over its background, so the contrasts weighed are
those from none upwards (:func:`excluded_share`); a body of unknown direction may point any way
(:func:`vector_excluded_share`). Ground the readings cannot see gives every contrast nearly the
same likelihood, so nothing is committed there. Nothing is ever committed for a body: a
signature like one may come from elsewhere in the ground.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from mining_pipeline.core.interpretation.body_test_cache import BodyTestCache

__all__ = [
    "FIT_READINGS",
    "MATERN_SMOOTHNESS",
    "Background",
    "BodyBound",
    "excluded_share",
    "fit_background",
    "matern",
    "vector_excluded_share",
]

#: Matern smoothness values REML chooses between: exponential (0.5), once (1.5) and twice (2.5)
#: differentiable. Potential fields are smooth, chargeability pseudo-sections less so; the
#: readings decide.
MATERN_SMOOTHNESS = (0.5, 1.5, 2.5)
#: Readings the background is fitted to, taken evenly along the survey order. The covariance is
#: a few parameters, and a thousand readings fix them about as well as all of them do, at a
#: small part of the cost of factorising every reading's covariance at every step.
FIT_READINGS = 1000
#: Readings the bodies are tested against, taken evenly along the survey order when a block holds
#: more. The test factorises the covariance of every reading it uses, so its memory grows with
#: the square of their number: 6,000 readings take about 0.3 GB per matrix, 20,000 take 3.2 GB.
#: Fewer readings carry less information, so a body is ruled out less readily.
TEST_READINGS = 6000


def matern(scaled_distance, smoothness: float) -> np.ndarray:
    """Matern correlation at distances already divided by the range."""

    r = np.asarray(scaled_distance, dtype=float)
    if smoothness == 0.5:
        return np.exp(-r)
    if smoothness == 1.5:
        q = np.sqrt(3.0) * r
        return (1.0 + q) * np.exp(-q)
    if smoothness == 2.5:
        q = np.sqrt(5.0) * r
        return (1.0 + q + q * q / 3.0) * np.exp(-q)
    raise ValueError(f"Matern smoothness must be one of {MATERN_SMOOTHNESS}")


def _scaled_distance(first: np.ndarray, second: np.ndarray, ranges: np.ndarray) -> np.ndarray:
    # One axis at a time, so no (first, second, axes) array is ever held.
    total = np.zeros((len(first), len(second)))
    for axis, length in enumerate(np.broadcast_to(ranges, first.shape[1:])):
        step = (first[:, axis, None] - second[None, :, axis]) / length
        total += step * step
    return np.sqrt(total)


@dataclass(frozen=True, eq=False)
class Background:
    """The readings' background, fitted by REML, ready to test bodies against.

    ``noise_scale`` multiplies each reading's stated uncertainty, ``sill`` is the standard
    deviation of the Matern field in the readings' units and ``ranges_m`` its range along each
    coordinate (one value: the same along every axis). ``factor`` is the lower Cholesky factor of
    every reading's covariance, ``trend`` an orthonormal basis of the whitened trend and
    ``residual`` the whitened readings with the trend projected out.
    """

    smoothness: float
    noise_scale: float
    sill: float
    ranges_m: tuple[float, ...]
    fitted_readings: int
    readings: int
    rows: np.ndarray
    factor: np.ndarray
    trend: np.ndarray
    residual: np.ndarray

    def record(self) -> dict[str, Any]:
        return {
            "covariance": "trend + Matern field + scaled reading uncertainty, fitted by REML",
            "smoothness": self.smoothness,
            "noise_scale": self.noise_scale,
            "sill": self.sill,
            "ranges_m": list(self.ranges_m),
            "fitted_readings": self.fitted_readings,
            "readings": self.readings,
            "tested_readings": len(self.rows),
        }

    def estimates(self, responses: np.ndarray, *, chunk: int = 2000):
        """Each body's estimated contrast and its information.

        ``responses`` is (readings, bodies) for bodies whose signature is known up to its size,
        or (readings, bodies, k) for bodies with ``k`` unknown components (a magnetisation of
        unknown direction). Returns the estimates, (bodies,) or (bodies, k), and the
        information, (bodies,) or (bodies, k, k).
        """

        from scipy.linalg import solve_triangular

        g = np.asarray(responses, dtype=float)
        if len(g) != self.readings:
            raise ValueError(f"responses cover {len(g)} readings, the background {self.readings}")
        g = g[self.rows]
        vector = g.ndim == 3
        count = g.shape[1]
        k = g.shape[2] if vector else 1
        estimate = np.zeros((count, k))
        information = np.zeros((count, k, k))
        for start in range(0, count, chunk):
            block = g[:, start : start + chunk].reshape(g.shape[0], -1)
            whitened = solve_triangular(self.factor, block, lower=True, check_finite=False)
            whitened -= self.trend @ (self.trend.T @ whitened)
            whitened = whitened.reshape(g.shape[0], -1, k)
            info = np.einsum("nbi,nbj->bij", whitened, whitened)
            score = np.einsum("nbi,n->bi", whitened, self.residual)
            # A direction the readings cannot see has no information, and no estimate along it.
            estimate[start : start + chunk] = np.einsum(
                "bij,bj->bi", np.linalg.pinv(info, hermitian=True), score
            )
            information[start : start + chunk] = info
        if vector:
            return estimate, information
        return estimate[:, 0], information[:, 0, 0]


def fit_background(
    coordinates,
    observed,
    uncertainty,
    trend,
    *,
    anisotropic: bool = False,
    fit_readings: int = FIT_READINGS,
    test_readings: int = TEST_READINGS,
    cache: BodyTestCache | None = None,
) -> Background:
    """The readings' background: REML over every :data:`MATERN_SMOOTHNESS`, the likeliest kept.

    ``coordinates`` (readings, axes) place each reading, ``uncertainty`` is its stated standard
    deviation and ``trend`` (readings, terms) the trend's design matrix. With ``anisotropic``
    the field has its own range along each axis (a pseudo-section's chainage and pseudo-depth).
    With ``cache`` (a drill calculation's :class:`BodyTestCache`) the REML fit is kept by a
    digest of everything it reads and reused for the same readings; the covariance of the
    tested readings is factorised again, as a new fit factorises it.
    """

    from scipy import linalg

    xyz = np.asarray(coordinates, dtype=float)
    d = np.asarray(observed, dtype=float)
    sd = np.asarray(uncertainty, dtype=float)
    design = np.asarray(trend, dtype=float)
    if xyz.ndim != 2 or len(xyz) != len(d) or len(sd) != len(d) or len(design) != len(d):
        raise ValueError("coordinates, readings, uncertainties and trend must share their rows")
    if not (np.isfinite(d).all() and np.isfinite(sd).all() and (sd > 0).all()):
        raise ValueError("every reading needs a finite value and a positive uncertainty")
    if len(d) <= design.shape[1] + 3:
        raise ValueError("too few readings to fit a background")

    def fit() -> tuple[float, np.ndarray, int]:
        return _covariance(xyz, d, sd, design, anisotropic=anisotropic, fit_readings=fit_readings)

    if cache is None:
        smoothness, theta, fitted = fit()
    else:
        from mining_pipeline.core.interpretation.body_test_cache import digest

        key = digest(xyz, d, sd, design, bool(anisotropic), int(fit_readings))
        smoothness, theta, fitted = cache.remember(("background covariance", key), fit)
    noise_scale = float(np.exp(theta[0] / 2.0))
    sill = float(np.exp(theta[1] / 2.0))
    ranges = np.exp(theta[2:])
    rows = np.unique(np.linspace(0, len(d) - 1, min(len(d), int(test_readings))).astype(int))
    xt = xyz[rows]
    full = np.diag((noise_scale * sd[rows]) ** 2) + sill**2 * matern(
        _scaled_distance(xt, xt, ranges if anisotropic else np.full(xyz.shape[1], ranges[0])),
        smoothness,
    )
    factor = linalg.cholesky(full, lower=True, check_finite=False, overwrite_a=True)
    del full
    whitened_trend = linalg.solve_triangular(factor, design[rows], lower=True, check_finite=False)
    basis, _ = np.linalg.qr(whitened_trend)
    whitened = linalg.solve_triangular(factor, d[rows], lower=True, check_finite=False)
    residual = whitened - basis @ (basis.T @ whitened)
    return Background(
        smoothness=smoothness,
        noise_scale=noise_scale,
        sill=sill,
        ranges_m=tuple(float(v) for v in ranges),
        fitted_readings=fitted,
        readings=len(d),
        rows=rows,
        factor=factor,
        trend=basis,
        residual=residual,
    )


def _covariance(
    xyz: np.ndarray,
    d: np.ndarray,
    sd: np.ndarray,
    design: np.ndarray,
    *,
    anisotropic: bool,
    fit_readings: int,
) -> tuple[float, np.ndarray, int]:
    """REML's choice of covariance for :func:`fit_background`: its smoothness, its logarithms
    of the noise scale squared, the sill squared and the ranges, and the readings it fitted."""

    from scipy import linalg, optimize

    picked = np.unique(np.linspace(0, len(d) - 1, min(len(d), int(fit_readings))).astype(int))
    xs, ds, ss, xs_trend = xyz[picked], d[picked], sd[picked], design[picked]
    extent = np.maximum(np.ptp(xyz, axis=0), 1.0)
    span = extent if anisotropic else np.array([float(np.linalg.norm(extent))])
    # Distances along each axis are fixed; only the ranges dividing them change.
    offsets = xs[:, None, :] - xs[None, :, :]
    variance = max(float(np.var(ds)), float(np.median(ss)) ** 2, 1e-12)

    def correlation(log_ranges, smoothness):
        ranges = np.exp(log_ranges)
        if anisotropic:
            scaled = offsets / ranges
            r = np.sqrt(np.einsum("ijk,ijk->ij", scaled, scaled))
        else:
            r = np.sqrt(np.einsum("ijk,ijk->ij", offsets, offsets)) / ranges[0]
        return matern(r, smoothness)

    def objective(theta, smoothness):
        log_noise, log_sill, *log_ranges = theta
        covariance = np.diag(np.exp(log_noise) * ss**2) + np.exp(log_sill) * correlation(
            np.asarray(log_ranges), smoothness
        )
        try:
            factor = linalg.cho_factor(covariance, lower=True, check_finite=False)
        except linalg.LinAlgError:
            return 1e30
        solved_trend = linalg.cho_solve(factor, xs_trend, check_finite=False)
        normal = xs_trend.T @ solved_trend
        sign, log_normal = np.linalg.slogdet(normal)
        if sign <= 0:
            return 1e30
        coefficients = np.linalg.solve(normal, solved_trend.T @ ds)
        left = ds - xs_trend @ coefficients
        quadratic = left @ linalg.cho_solve(factor, left, check_finite=False)
        return float(2.0 * np.log(np.diag(factor[0])).sum() + log_normal + quadratic)

    bounds = [(np.log(1e-2), np.log(1e2)), (np.log(1e-6 * variance), np.log(1e2 * variance))]
    bounds += [(np.log(1.0), np.log(10.0 * float(length))) for length in span]
    best: tuple[float, float, np.ndarray] | None = None
    for smoothness in MATERN_SMOOTHNESS:
        for share in (0.05, 0.25):
            start = np.r_[0.0, np.log(variance), np.log(np.maximum(share * span, 2.0))]
            fit = optimize.minimize(
                objective, start, args=(smoothness,), method="L-BFGS-B", bounds=bounds
            )
            if best is None or fit.fun < best[0]:
                best = (float(fit.fun), smoothness, np.asarray(fit.x))
    assert best is not None
    _, smoothness, theta = best
    theta.setflags(write=False)
    return smoothness, theta, len(picked)


def excluded_share(contrast, estimate, information) -> np.ndarray:
    """Belief that a body's excess over the background is below ``contrast``.

    A body is an excess: the contrast lies in ``[0, inf)``, and the alternative to a target body
    is a weaker one or none, never a deficit. The plausibility of an excess of at least
    ``contrast`` is its best likelihood over the best likelihood of any excess, so with ``z_c``
    and ``z_0`` the standard errors by which ``contrast`` and zero lie above the estimate (zero
    where they lie below it) the belief against is ``1 - exp(-(z_c^2 - z_0^2) / 2)``. Readings
    that cannot see the body give it a large standard error and commit nothing, even where they
    happen to fall below the background; a contrast at or below zero is never ruled out.
    """

    contrast = np.asarray(contrast, float)
    estimate = np.asarray(estimate, float)
    root = np.sqrt(np.maximum(np.asarray(information, float), 0.0))
    above = np.maximum(contrast - estimate, 0.0) * root
    floor = np.maximum(-estimate, 0.0) * root
    share = -np.expm1(-0.5 * (above * above - floor * floor))
    return np.where(contrast > 0, np.maximum(share, 0.0), 0.0)


def vector_excluded_share(amplitude, estimate, information, *, steps: int = 80) -> np.ndarray:
    """Belief that a body of unknown direction is weaker than ``amplitude``.

    The body is excluded only as far as every direction is: ``z^2`` is the smallest
    ``(a - e)' F (a - e)`` over contrasts ``a`` with ``|a| >= amplitude``, for the estimate ``e``
    and information ``F`` (bodies, k) and (bodies, k, k). An estimate already that strong gives
    zero. Otherwise the closest contrast lies on the sphere, at ``a = (F - mu I)^-1 F e`` for the
    multiplier ``mu`` in ``[0, f_min)`` that puts it there (More & Sorensen 1983), found by
    bisection; where even ``mu -> f_min`` falls short, the rest of the length goes along the
    least-seen direction.
    """

    e = np.asarray(estimate, dtype=float)
    f = np.asarray(information, dtype=float)
    target = np.broadcast_to(np.asarray(amplitude, dtype=float), e.shape[:1]).copy()
    values, vectors = np.linalg.eigh(f)
    values = np.maximum(values, 0.0)
    b = np.einsum("bji,bj->bi", vectors, e)
    norm_e = np.linalg.norm(e, axis=1)
    out = np.zeros(len(e))
    open_ = (target > norm_e) & (target > 0)
    if not open_.any():
        return out
    fv, bv, a_len = values[open_], b[open_], target[open_]
    smallest = fv[:, 0]

    def lengths(mu):
        denominator = fv - mu[:, None]
        with np.errstate(divide="ignore", invalid="ignore"):
            a = np.where(denominator > 0, fv * bv / denominator, 0.0)
        return a, np.linalg.norm(a, axis=1)

    low = np.zeros(len(fv))
    high = smallest * (1.0 - 1e-12)
    for _ in range(steps):
        mid = (low + high) / 2.0
        _, length = lengths(mid)
        short = length < a_len
        low = np.where(short, mid, low)
        high = np.where(short, high, mid)
    a, length = lengths(high)
    hard = length < a_len * (1.0 - 1e-9)
    if hard.any():
        rest = a[hard].copy()
        rest[:, 0] = 0.0
        missing = np.sqrt(np.maximum(a_len[hard] ** 2 - (rest**2).sum(axis=1), 0.0))
        rest[:, 0] = np.where(bv[hard, 0] < 0, -missing, missing)
        a[hard] = rest
    z2 = np.einsum("bi,bi->b", fv, (a - bv) ** 2)
    out[open_] = -np.expm1(-0.5 * np.maximum(z2, 0.0))
    return out


@dataclass(frozen=True, eq=False)
class BodyBound:
    """What the readings say about a target body in the cells a member cannot see.

    ``cells`` are flat grid indices, none of them supported by the member. ``background`` is the
    member's typical value there (its median where it can see), which the body's contrast is
    measured from. ``estimate`` and ``information`` come from :meth:`Background.estimates`, for
    one body per cell; with a vector estimate the body's direction is unknown and its strength is
    the length of the contrast. ``absolute`` turns a threshold on the member's own scale into
    each cell's value on the scale of the readings (an IP member is read as ranks within its
    line); without it the two scales are the same.
    """

    cells: np.ndarray
    background: np.ndarray
    estimate: np.ndarray
    information: np.ndarray
    absolute: Callable[[float], np.ndarray] | None = None

    def __post_init__(self) -> None:
        count = len(self.cells)
        if len(self.background) != count or len(self.estimate) != count:
            raise ValueError("a body bound needs one background and estimate per cell")
        if len(self.information) != count:
            raise ValueError("a body bound needs one information per cell")

    def against(self, threshold: float) -> np.ndarray:
        """Per cell, the belief that the ground there is below ``threshold``."""

        limit = (
            np.full(len(self.cells), float(threshold))
            if self.absolute is None
            else np.asarray(self.absolute(threshold), dtype=float)
        )
        contrast = limit - np.asarray(self.background, dtype=float)
        if np.asarray(self.estimate).ndim == 2:
            return vector_excluded_share(contrast, self.estimate, self.information)
        return excluded_share(contrast, self.estimate, self.information)
