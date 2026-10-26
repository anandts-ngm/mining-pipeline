"""Correcting digitised positions with independently located control points.

Positions read off a scanned map inherit every error of the map: its original survey, its
georeference, its datum. Where some of the same features were later located in the field, the
pairs (map position, field position) measure that error directly. A translation, or a
four-parameter similarity (Helmert) transform when the pairs support it, carries the correction
to the features that were never field-located.

The uncertainty of a corrected position is taken from leave-one-out prediction errors: each
control point is predicted from the transform fitted without it, and the spread of those
errors, per axis, is the scatter a non-control feature should expect. It includes the field
positions' own error, the map's local distortions and any misidentified control, which is why
it is preferred to the fit residuals.

One or two control points still fix a translation, but leave-one-out cannot judge it. Its
uncertainty then rests on a declared scatter: how far, per axis, a control's map-to-field
offset strays from the offset common to the whole map, the quantity leave-one-out measures
where there are enough controls. Two controls show that scatter once, which is enough to
reveal a declared value that is too small but not enough to replace it, so the larger of the
two is used.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

import numpy as np

__all__ = ["PlanarCorrection", "controls_to_judge", "fit_planar_correction"]

Model = Literal["translation", "similarity"]


def controls_to_judge(model: Model) -> int:
    """Control points leave-one-out needs: one more than the model needs to leave redundancy."""

    return 3 if model == "translation" else 4


def _design(source: np.ndarray, model: Model):
    if model == "translation":
        return None
    x, y = source[:, 0], source[:, 1]
    ones, zeros = np.ones(len(x)), np.zeros(len(x))
    # Helmert: X = a x - b y + tx, Y = b x + a y + ty, about the source centroid.
    return np.vstack((np.column_stack((x, -y, ones, zeros)), np.column_stack((y, x, zeros, ones))))


def _fit(source, target, model: Model):
    if model == "translation":
        return np.mean(target - source, axis=0)
    design = _design(source, model)
    assert design is not None
    solution, *_ = np.linalg.lstsq(design, np.r_[target[:, 0], target[:, 1]], rcond=None)
    return solution


def _apply(parameters, points, model: Model):
    if model == "translation":
        return points + parameters
    a, b, tx, ty = parameters
    x, y = points[:, 0], points[:, 1]
    return np.column_stack((a * x - b * y + tx, b * x + a * y + ty))


@dataclass(frozen=True)
class PlanarCorrection:
    model: Model
    parameters: tuple[float, ...]
    origin: tuple[float, float]
    controls: int
    residual_rms_m: tuple[float, float]
    #: Per-axis expected error of a corrected position that was not itself a control point:
    #: the spread of leave-one-out prediction errors, or, where the controls are too few for
    #: leave-one-out, the declared scatter widened for the error of the fitted offset (NaN
    #: where no scatter was declared).
    prediction_sd_m: tuple[float, float]
    #: NaN where the controls are too few for leave-one-out.
    loo_rms_m: float
    #: The per-axis scatter ``prediction_sd_m`` rests on where leave-one-out could not judge
    #: the correction: the declared scatter, or the controls' own where it is larger. None
    #: where leave-one-out judged it.
    scatter_sd_m: tuple[float, float] | None = None

    @property
    def judged(self) -> bool:
        return self.scatter_sd_m is None

    def apply(self, points) -> np.ndarray:
        centred = np.atleast_2d(np.asarray(points, dtype=float)) - np.asarray(self.origin)
        return _apply(np.asarray(self.parameters), centred, self.model) + np.asarray(self.origin)


def _pair(values) -> tuple[float, float]:
    return (float(values[0]), float(values[1]))


def fit_planar_correction(
    source, target, *, model: Model = "translation", scatter_sd_m: float | None = None
) -> PlanarCorrection:
    """Fit ``target ~ T(source)`` by least squares and judge it by leave-one-out prediction.

    A similarity needs :func:`controls_to_judge` control points. A translation is also fitted
    from fewer, down to one; its ``prediction_sd_m`` then comes from ``scatter_sd_m``, raised
    to the controls' own scatter where two of them show a larger one, and widened by
    ``sqrt(1 + 1/n)``: a corrected position carries its own scatter and the error of an offset
    averaged from only ``n`` controls. ``scatter_sd_m`` is ignored where leave-one-out can
    judge the correction.
    """

    src = np.asarray(source, dtype=float)
    dst = np.asarray(target, dtype=float)
    if src.shape != dst.shape or src.ndim != 2 or src.shape[1] != 2:
        raise ValueError("control points are matched (n, 2) source and target arrays")
    if not (np.isfinite(src).all() and np.isfinite(dst).all()):
        raise ValueError("control points must be finite")
    judged = len(src) >= controls_to_judge(model)
    if not judged and model != "translation":
        raise ValueError(
            f"a {model} correction needs at least {controls_to_judge(model)} control points"
        )
    if len(src) == 0:
        raise ValueError("a translation correction needs at least one control point")
    origin = src.mean(axis=0)
    centred_src, centred_dst = src - origin, dst - origin
    parameters = _fit(centred_src, centred_dst, model)
    residual = _apply(parameters, centred_src, model) - centred_dst
    scatter = None
    if judged:
        errors = np.empty_like(residual)
        for index in range(len(src)):
            keep = np.arange(len(src)) != index
            held = _fit(centred_src[keep], centred_dst[keep], model)
            errors[index] = (
                _apply(held, centred_src[index : index + 1], model)[0] - centred_dst[index]
            )
        prediction = np.sqrt(np.mean(errors**2, axis=0))
        loo_rms = float(np.sqrt(np.mean(np.sum(errors**2, axis=1))))
    else:
        spread = _scatter(residual, scatter_sd_m)
        prediction = spread * math.sqrt(1.0 + 1.0 / len(src))
        loo_rms = math.nan
        scatter = _pair(spread)
    return PlanarCorrection(
        model=model,
        parameters=tuple(float(v) for v in np.atleast_1d(parameters)),
        origin=(float(origin[0]), float(origin[1])),
        controls=len(src),
        residual_rms_m=_pair(np.sqrt(np.mean(residual**2, axis=0))),
        prediction_sd_m=_pair(prediction),
        loo_rms_m=loo_rms,
        scatter_sd_m=scatter,
    )


def _scatter(residual: np.ndarray, declared: float | None) -> np.ndarray:
    if declared is None:
        return np.full(2, math.nan)
    if len(residual) < 2:
        return np.full(2, float(declared))
    measured = np.sqrt(np.sum(residual**2, axis=0) / (len(residual) - 1))
    return np.maximum(float(declared), measured)
