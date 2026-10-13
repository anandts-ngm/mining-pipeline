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
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np

__all__ = ["PlanarCorrection", "fit_planar_correction"]

Model = Literal["translation", "similarity"]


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
    #: Per-axis spread of leave-one-out prediction errors: the expected error of a corrected
    #: position that was not itself a control point.
    prediction_sd_m: tuple[float, float]
    loo_rms_m: float

    def apply(self, points) -> np.ndarray:
        centred = np.atleast_2d(np.asarray(points, dtype=float)) - np.asarray(self.origin)
        return _apply(np.asarray(self.parameters), centred, self.model) + np.asarray(self.origin)

    @property
    def translation_m(self) -> tuple[float, float]:
        if self.model == "translation":
            return (float(self.parameters[0]), float(self.parameters[1]))
        return (float(self.parameters[2]), float(self.parameters[3]))


def _pair(values) -> tuple[float, float]:
    return (float(values[0]), float(values[1]))


def fit_planar_correction(source, target, *, model: Model = "translation") -> PlanarCorrection:
    """Fit ``target ~ T(source)`` by least squares and judge it by leave-one-out prediction.

    A similarity needs at least three control points to leave any redundancy after removing
    one; a translation needs two.
    """

    src = np.asarray(source, dtype=float)
    dst = np.asarray(target, dtype=float)
    if src.shape != dst.shape or src.ndim != 2 or src.shape[1] != 2:
        raise ValueError("control points are matched (n, 2) source and target arrays")
    if not (np.isfinite(src).all() and np.isfinite(dst).all()):
        raise ValueError("control points must be finite")
    minimum = 2 if model == "translation" else 3
    if len(src) < minimum + 1:
        raise ValueError(f"a {model} correction needs at least {minimum + 1} control points")
    origin = src.mean(axis=0)
    centred_src, centred_dst = src - origin, dst - origin
    parameters = _fit(centred_src, centred_dst, model)
    residual = _apply(parameters, centred_src, model) - centred_dst
    errors = np.empty_like(residual)
    for index in range(len(src)):
        keep = np.arange(len(src)) != index
        held = _fit(centred_src[keep], centred_dst[keep], model)
        errors[index] = _apply(held, centred_src[index : index + 1], model)[0] - centred_dst[index]
    return PlanarCorrection(
        model=model,
        parameters=tuple(float(v) for v in np.atleast_1d(parameters)),
        origin=(float(origin[0]), float(origin[1])),
        controls=len(src),
        residual_rms_m=_pair(np.sqrt(np.mean(residual**2, axis=0))),
        prediction_sd_m=_pair(np.sqrt(np.mean(errors**2, axis=0))),
        loo_rms_m=float(np.sqrt(np.mean(np.sum(errors**2, axis=1)))),
    )
