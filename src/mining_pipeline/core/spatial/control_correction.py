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

A declared scatter stands for what too few controls cannot show: how far, per axis, one
feature's map-to-field offset strays from the offset common to the whole map, the quantity
leave-one-out measures where there are enough controls. A corrected position carries that
scatter and the error of an offset averaged from n controls, scatter / sqrt(n), so
scatter * sqrt(1 + 1/n) in all. One or two control points still fix a translation, but
leave-one-out cannot judge it, so its uncertainty rests on the declaration alone; two
controls show their own scatter once, which can reveal a declared value that is too small
but not replace it, so the larger is used. Three controls that happen to agree make a small
leave-one-out spread from very little evidence, so where a scatter is declared it stays the
floor of the prediction however many controls there are, decided on each axis by itself.

The same floor holds for a similarity. Its source coordinates are centred on the controls,
so its fitted offset at that centre is the mean of the n controls' offsets, with the error
scatter / sqrt(n), and is independent of its fitted rotation and scale. A corrected position
therefore errs by at least scatter * sqrt(1 + 1/n) under either model, and the offset's part
of it is common to every corrected position. A similarity's rotation and scale add an error
that grows away from the controls' centre; the floor leaves it out, and only leave-one-out
measures it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

import numpy as np

__all__ = ["PlanarCorrection", "PredictionCase", "controls_to_judge", "fit_planar_correction"]

Model = Literal["translation", "similarity"]
#: What set a correction's prediction (:attr:`PlanarCorrection.case`).
PredictionCase = Literal["leave_one_out", "floored", "too_few_controls"]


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
    #: the spread of leave-one-out prediction errors, raised to the declared scatter times
    #: sqrt(1 + 1/n) where a scatter is declared, or that alone where the controls are too few
    #: for leave-one-out (NaN where no scatter was declared).
    prediction_sd_m: tuple[float, float]
    #: NaN where the controls are too few for leave-one-out.
    loo_rms_m: float
    #: The per-axis scatter of one position about the shared offset that ``prediction_sd_m``
    #: was checked against: the declared scatter, or, with too few controls for leave-one-out,
    #: the controls' own where it is larger. None where no scatter was declared and
    #: leave-one-out alone set the prediction.
    scatter_sd_m: tuple[float, float] | None = None
    #: Per-axis spread of the leave-one-out prediction errors; None where the controls are too
    #: few for leave-one-out.
    loo_sd_m: tuple[float, float] | None = None
    #: The scatter the fit was given, before the controls' own could raise it; None where none
    #: was declared.
    declared_sd_m: float | None = None

    @property
    def judged(self) -> bool:
        return self.loo_sd_m is not None

    @property
    def declared_axes(self) -> tuple[bool, bool]:
        """Per axis (east, north), whether the declared scatter, not leave-one-out, set
        ``prediction_sd_m``: both where the controls are too few for leave-one-out, and on a
        judged correction each axis where the widened declared scatter exceeds the
        leave-one-out spread."""

        if self.loo_sd_m is None:
            return (True, True)
        east, north = (
            prediction != measured
            for prediction, measured in zip(self.prediction_sd_m, self.loo_sd_m, strict=True)
        )
        return (east, north)

    @property
    def case(self) -> PredictionCase:
        """What set ``prediction_sd_m``.

        ``leave_one_out`` where leave-one-out set it on both axes; ``floored`` where it judged
        the correction but the declared scatter raised :attr:`declared_axes`; and
        ``too_few_controls`` where leave-one-out cannot judge the correction, so the declared
        scatter, raised to the controls' own on :attr:`raised_by_controls`, set both axes.
        """

        if not self.judged:
            return "too_few_controls"
        return "floored" if any(self.declared_axes) else "leave_one_out"

    @property
    def rests_on_declaration(self) -> bool:
        """Whether a declared scatter, not leave-one-out, set ``prediction_sd_m`` on an axis."""

        return self.case != "leave_one_out"

    @property
    def raised_by_controls(self) -> tuple[bool, bool]:
        """Per axis, whether controls too few for leave-one-out showed a scatter of their own
        larger than the declared one, which then took its place."""

        if self.judged or self.scatter_sd_m is None or self.declared_sd_m is None:
            return (False, False)
        east, north = (own > self.declared_sd_m for own in self.scatter_sd_m)
        return (east, north)

    @property
    def shared_sd_m(self) -> tuple[float, float]:
        """Per-axis error of the fitted offset itself, which every corrected position shares.

        On an axis where the prediction rests on a declared scatter it is
        scatter * sqrt(1 + 1/n), of which scatter / sqrt(n), the prediction / sqrt(n + 1), is
        the error of the offset averaged from the n controls: a translation's offset, or a
        similarity's offset at the controls' centre. On an axis where leave-one-out set the
        prediction it is zero, and that measured spread is drawn for each hole on its own.
        """

        root = math.sqrt(self.controls + 1.0)
        east, north = (
            prediction / root if declared else 0.0
            for prediction, declared in zip(self.prediction_sd_m, self.declared_axes, strict=True)
        )
        return (east, north)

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
    ``sqrt(1 + 1/n)``. Where leave-one-out can judge the correction, of either model, a
    declared ``scatter_sd_m`` widened the same way is the floor of its prediction on each axis.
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
    widening = math.sqrt(1.0 + 1.0 / len(src))
    scatter = loo_sd = None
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
        loo_sd = _pair(prediction)
        if scatter_sd_m is not None:
            scatter = (float(scatter_sd_m), float(scatter_sd_m))
            prediction = np.maximum(prediction, np.asarray(scatter) * widening)
    else:
        spread = _scatter(residual, scatter_sd_m)
        prediction = spread * widening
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
        loo_sd_m=loo_sd,
        declared_sd_m=None if scatter_sd_m is None else float(scatter_sd_m),
    )


def _scatter(residual: np.ndarray, declared: float | None) -> np.ndarray:
    if declared is None:
        return np.full(2, math.nan)
    if len(residual) < 2:
        return np.full(2, float(declared))
    measured = np.sqrt(np.sum(residual**2, axis=0) / (len(residual) - 1))
    return np.maximum(float(declared), measured)
