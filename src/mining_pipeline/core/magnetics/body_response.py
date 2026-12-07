"""The total-field signature a compact body would leave in a block's inverted readings.

A block's inversion writes the readings it fitted (``{scope}_{Scalar|MVI}_Data_Residuals_v01``,
at the receiver positions it used) and the inducing field it assumed
(``{scope}_Inversion_Metadata_v01.json``) beside its models. A cube body's total-field anomaly
at those positions is the analytic prism field (Nagy et al. 2000, through choclo) projected on
the inducing field's direction, the same physics the inversion fits.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import NamedTuple

import numpy as np

__all__ = ["BlockReadings", "block_files", "block_readings", "cube_anomalies", "field_direction"]

#: Tesla to nanotesla: choclo returns the field in tesla.
NANOTESLA = 1e9


def block_files(model_path, kind: str) -> tuple[Path, Path]:
    """The fitted readings and the inversion record written beside a block's model."""

    folder = Path(model_path).parent
    scope = folder.name
    label = {"scalar": "Scalar", "mvi": "MVI"}[kind]
    return (
        folder / f"{scope}_{label}_Data_Residuals_v01.parquet",
        folder / f"{scope}_Inversion_Metadata_v01.json",
    )


class MagneticReadings(NamedTuple):
    """What a block's model was fitted to, as its run wrote it (:func:`fitted_readings`): the
    readings with the field the model predicts at them and the inversion's record
    (:func:`block_files`), and the run's gridded measured field, its one residual total-field
    grid (``*_residual_tmi_v01.tif``), none where the run holds no such grid or more than one."""

    readings: Path
    record: Path
    grid: Path | None


def fitted_readings(model_path, kind: str) -> MagneticReadings:
    """The readings, record and gridded field (:class:`MagneticReadings`) of a block's model."""

    readings, record = block_files(model_path, kind)
    # The model lies in its run's inversion/<scope> folder, beside which the run's grids lie.
    grids = sorted(Path(model_path).parents[2].glob("*_residual_tmi_v01.tif"))
    return MagneticReadings(readings, record, grids[0] if len(grids) == 1 else None)


@dataclass(frozen=True, eq=False)
class BlockReadings:
    """One block's inverted readings: receiver positions (n, 3), values and uncertainties in nT,
    and the inducing field (inclination and grid declination in degrees, strength in A/m)."""

    receivers: np.ndarray
    observed_nt: np.ndarray
    uncertainty_nt: np.ndarray
    inclination_deg: float
    declination_deg: float
    field_a_per_m: float


def block_readings(model_path, kind: str) -> BlockReadings:
    """The readings a block's ``kind`` (``scalar`` or ``mvi``) model was fitted to."""

    import pandas as pd

    readings_path, metadata_path = block_files(model_path, kind)
    table = pd.read_parquet(
        readings_path,
        columns=["easting_m", "northing_m", "gps_altitude_m", "observed_nt", "uncertainty_nt"],
    )
    table = table[np.isfinite(table.to_numpy(float)).all(axis=1)]
    field = json.loads(metadata_path.read_text(encoding="utf-8"))["inducing_field"]
    return BlockReadings(
        receivers=table[["easting_m", "northing_m", "gps_altitude_m"]].to_numpy(float),
        observed_nt=table.observed_nt.to_numpy(float),
        uncertainty_nt=table.uncertainty_nt.to_numpy(float),
        inclination_deg=float(field["inclination_deg"]),
        declination_deg=float(field["declination_deg"]),
        field_a_per_m=float(field["h_a_per_m"]),
    )


def field_direction(inclination_deg: float, declination_deg: float) -> np.ndarray:
    """Unit vector (east, north, up) of a field dipping ``inclination_deg`` below horizontal."""

    inclination, declination = np.radians(inclination_deg), np.radians(declination_deg)
    return np.array(
        [
            np.cos(inclination) * np.sin(declination),
            np.cos(inclination) * np.cos(declination),
            -np.sin(inclination),
        ]
    )


@cache
def _kernel():
    from typing import cast

    import numba
    from choclo.prism import magnetic_field

    # numba.prange is declared as a class but is a range at run time (as in tiling.py).
    prange = cast(Callable[[int], range], numba.prange)

    @numba.njit(parallel=True, cache=False)
    def anomalies(receivers, centres, half, tops, magnetisations, direction):
        out = np.empty((receivers.shape[0], centres.shape[0], magnetisations.shape[0]))
        for body in prange(centres.shape[0]):
            west, east = centres[body, 0] - half, centres[body, 0] + half
            south, north = centres[body, 1] - half, centres[body, 1] + half
            bottom = centres[body, 2] - half
            top = min(centres[body, 2] + half, tops[body])
            for reading in range(receivers.shape[0]):
                for k in range(magnetisations.shape[0]):
                    be, bn, bu = magnetic_field(
                        receivers[reading, 0],
                        receivers[reading, 1],
                        receivers[reading, 2],
                        west,
                        east,
                        south,
                        north,
                        bottom,
                        top,
                        magnetisations[k, 0],
                        magnetisations[k, 1],
                        magnetisations[k, 2],
                    )
                    out[reading, body, k] = (
                        be * direction[0] + bn * direction[1] + bu * direction[2]
                    ) * NANOTESLA
        return out

    return anomalies


def cube_anomalies(
    readings: BlockReadings, centres, size_m: float, *, tops=None, vector: bool = False
):
    """Total-field anomaly (nT) of a cube of unit susceptibility at each centre.

    The cube is ``size_m`` on a side, cut off at ``tops`` (each body's ground surface) where
    given, so a body near the surface never reaches the air the readings were taken in.
    Magnetised along the inducing field (``vector`` false) the result is (readings, bodies);
    with ``vector`` it is (readings, bodies, 3), one column per unit effective susceptibility
    along east, north and up, for a magnetisation of unknown direction such as remanence.
    """

    direction = field_direction(readings.inclination_deg, readings.declination_deg)
    strength = readings.field_a_per_m
    magnetisations = strength * (np.eye(3) if vector else direction[None, :])
    centres = np.ascontiguousarray(np.asarray(centres, dtype=float).reshape(-1, 3))
    out = _kernel()(
        np.ascontiguousarray(readings.receivers, dtype=float),
        centres,
        float(size_m) / 2.0,
        np.ascontiguousarray(
            np.full(len(centres), np.inf) if tops is None else np.asarray(tops, dtype=float)
        ),
        np.ascontiguousarray(magnetisations),
        np.ascontiguousarray(direction),
    )
    return out if vector else out[:, :, 0]
