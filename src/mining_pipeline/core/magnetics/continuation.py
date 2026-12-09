"""A fit's readings continued upward first, through the equivalent sources the grids are made of.

A walked sensor 2 m above the ground reads wavelengths of a few metres from the rock just
below it, and lines about 90 m apart can follow none shorter than twice their spacing across
them. A fit to those readings explains what each line alone saw with susceptibility under that
line alone, and the model shows the lines. Continued upward by a height ``dh``, a wavelength
``L`` keeps ``exp(-2 pi dh / L)`` of its amplitude (Blakely 1995, the upward-continuation
filter): from a 2 m sensor to half a 90 m line spacing, 0.22 of a 180 m wavelength and 0.05 of
a 90 m one, so what the lines could not sample between them is mostly gone from what is fitted.

The continuation is the grids' own (``interpretation``): Harmonica equivalent sources fitted
to the scope's readings reduced to the grid cell, at their own heights, at the depth the grids
take for the scope's line spacing (``equivalent_source_depth``), with a parameter search where
the campaign asks for one. Each inversion bin is replaced by the sources' field at its mean
position, the terrain under it plus the height; the readings were taken along a draped path,
so the continuation is to a draped surface and not a level one.

Continuation makes no information, so each continued bin carries three errors in quadrature.
Its readings' own uncertainty, since base and level errors shift a whole line and do not fade
with height. The sources' misfit to its readings, continued by the same height along each line:
what the sources could not reproduce is unknown between the lines, and a profile's along-line
wavenumber is never larger than the full one, so the along-line filter ``exp(-|k_x| dh)``
keeps at least as much of each wavelength as the field's own ``exp(-|k| dh)`` and the continued
misfit is overstated rather than understated. And the leave-one-line-out error of the continued
field: each of up to ``lolo_max_lines`` lines is withheld in turn, the sources fitted to the
others, and their field at the withheld line's bins compared with that of the sources fitted to
every line. Withholding a line doubles the gap there and takes away the readings right under the
bins it is compared at, so this error too stands for a sparser survey than the one fitted. The
position and representation terms of a fit at the readings' height (``numerical_inversion.
_prepare_block_averaged``) do not apply: the continued field is evaluated at the bin's own
position and is smooth across a bin.
"""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np

from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError

#: The prepared terms a fit at the readings' own height carries and a continued fit does not.
READING_HEIGHT_TERMS = ("position_uncertainty", "representation_uncertainty", "bin_gradient_nt_m")


def continuation_height(settings: CampaignSettings, line_spacing_m) -> tuple[float, str]:
    """The height above the terrain a fit continues its readings to, and where it came from."""

    if settings.inversion_continuation_height_m is not None:
        return float(settings.inversion_continuation_height_m), "inversion_continuation_height_m"
    spacings = settings.inversion_continuation_line_spacings
    if spacings is None:
        raise MagneticCampaignError("no continuation height is set")
    if line_spacing_m is None or not math.isfinite(float(line_spacing_m)) or line_spacing_m <= 0:
        raise MagneticCampaignError(
            "a continuation height in line spacings needs the scope's measured line spacing"
        )
    return float(spacings) * float(line_spacing_m), (
        f"inversion_continuation_line_spacings {float(spacings):g} times the scope's line "
        f"spacing of {float(line_spacing_m):.1f} m"
    )


def continue_readings(
    frame,
    prepared: dict,
    settings: CampaignSettings,
    *,
    line_spacing_m,
    reference: Callable[[np.ndarray], dict],
) -> dict:
    """``prepared`` (block-averaged bins) with each bin replaced by the continued field.

    ``reference(field)`` gives the level removed from the continued field, the same rule the
    bins at the readings' height follow (``numerical_inversion._data_reference``).
    """

    import pandas as pd

    from mining_pipeline.core.magnetics.equivalent_sources import (
        MIN_REDUCED_READINGS_FOR_GRID,
        _block_reduce,
        _cv_metrics,
        _fit_sources,
        _leave_one_line_out,
        equivalent_source_depth,
        select_equivalent_source_parameters,
    )

    if "bin_size_m" not in prepared:
        raise MagneticCampaignError("readings are continued bin by bin; these are not binned")
    height, basis = continuation_height(settings, line_spacing_m)
    clearance = float(np.median(prepared["locations"][:, 2] - prepared["topography"][:, 2]))
    if height <= clearance:
        raise MagneticCampaignError(
            f"a continuation to {height:.1f} m above the terrain is not upward from readings "
            f"a median {clearance:.1f} m above it"
        )
    field = frame["levelled_nt"].to_numpy(float)
    centre = float(np.nanmedian(field))
    # Each reading at the elevation the fit gives it (``gps_altitude_m``; for a walked block
    # the terrain plus the sensor height), so the height is measured from the fit's own terrain.
    readings = pd.DataFrame(
        {
            "easting_m": frame.geometry.x.to_numpy(float),
            "northing_m": frame.geometry.y.to_numpy(float),
            "gps_altitude_m": frame["gps_altitude_m"].to_numpy(float),
            # Sources fit a field about zero; a constant would need sources without end.
            "levelled_nt": field - centre,
            "line_id": frame["line_id"].to_numpy(),
        }
    )
    reduced = _block_reduce(readings, "levelled_nt", settings.grid_spacing_m)
    if len(reduced) < MIN_REDUCED_READINGS_FOR_GRID:
        raise MagneticCampaignError(
            f"{len(reduced)} reduced readings are too few to continue (minimum "
            f"{MIN_REDUCED_READINGS_FOR_GRID})"
        )
    if settings.equivalent_source_parameter_search:
        parameters, selection, _validation = select_equivalent_source_parameters(
            readings, "levelled_nt", settings, line_spacing_m
        )
    else:
        parameters = {"depth": equivalent_source_depth(settings, line_spacing_m), "damping": 1.0}
        selection = {"status": "FIXED_PARAMETERS", "selected": parameters}
    sources = _fit_sources(reduced, settings, **parameters)
    bins = np.asarray(prepared["topography"], dtype=float)
    target = (bins[:, 0], bins[:, 1], bins[:, 2] + height)
    continued = np.asarray(sources.predict(target), dtype=float)

    # The misfit at every reading, from the sources' field at the reading itself.
    at_readings = np.asarray(
        sources.predict(
            tuple(readings[name].to_numpy(float) for name in ("easting_m", "northing_m"))
            + (readings["gps_altitude_m"].to_numpy(float),)
        ),
        dtype=float,
    )
    misfit = readings["levelled_nt"].to_numpy(float) - at_readings
    misfit = np.where(np.isfinite(misfit), misfit, 0.0)
    continued_misfit = continued_along_lines(frame, misfit, height - clearance)
    misfit_bins = _rms_by_bin(continued_misfit, prepared["source_row_to_observation"], len(bins))

    bin_lines = frame["line_id"].to_numpy()[np.asarray(prepared["indices"], dtype=int)]

    def continued_difference(held_out, line_id) -> dict:
        rows = bin_lines == line_id
        if not rows.any():
            return {}
        without = np.asarray(held_out.predict(tuple(axis[rows] for axis in target)), dtype=float)
        return {
            "continued_bins": int(rows.sum()),
            "continued_rmse_nt": float(np.sqrt(np.mean(np.square(without - continued[rows])))),
        }

    lines = _leave_one_line_out(
        readings,
        "levelled_nt",
        settings,
        also=continued_difference,
        depth=parameters["depth"],
        damping=parameters["damping"],
    )
    counted = [row for row in lines if row.get("continued_bins")]
    if not counted:
        raise MagneticCampaignError(
            "no line could be withheld to measure the continued field's error"
        )
    weights = np.array([row["continued_bins"] for row in counted], dtype=float)
    lolo = float(
        np.sqrt(np.average([row["continued_rmse_nt"] ** 2 for row in counted], weights=weights))
    )
    reading = np.asarray(
        prepared.get(
            "reading_uncertainty",
            np.full(len(continued), float(settings.inversion_noise_floor_nt or 1.0)),
        ),
        dtype=float,
    )
    uncertainty = np.sqrt(reading**2 + misfit_bins**2 + lolo**2)
    field_nt = continued + centre
    level = reference(field_nt)
    at_height = _cv_metrics(lines)
    record = {
        "height_m": height,
        "height_basis": basis,
        "surface": "the mean terrain under each bin's readings plus the height, at the bin's "
        "mean position",
        "reading_clearance_median_m": clearance,
        "equivalent_sources": {
            "method": "Harmonica equivalent sources fitted to the readings reduced to "
            f"{settings.grid_spacing_m:g} m cells at their own heights, as the grids are made",
            "references": "Dampney (1969) Geophysics 34:39-53; Soler & Uieda (2021) Geophys. "
            "J. Int. 227:1768-1783; continuation filter: Blakely (1995)",
            "depth_m": float(parameters["depth"]),
            "damping": float(parameters["damping"]),
            "depth_basis": "equivalent_source_depth for the scope's line spacing: at least the "
            "line spacing and two grid cells; one depth for the whole scope",
            "parameter_selection": selection,
            "reduced_readings": len(reduced),
            "misfit_rmse_nt": float(np.sqrt(np.mean(np.square(misfit)))),
            "misfit_continued_rmse_nt": float(np.sqrt(np.mean(np.square(continued_misfit)))),
            "misfit_basis": "each reading's misfit to the sources' field, continued by the "
            "height less the readings' clearance along its own line, an overstatement of the "
            "misfit's continuation",
        },
        "leave_one_line_out": {
            "lines": len(counted),
            "continued_rmse_nt": lolo,
            "continued_basis": "per withheld line, the RMS over its bins of the continued field "
            "of sources fitted without it less that of sources fitted to every line; the gap "
            "is doubled where a line is withheld, so the error stands for a sparser survey",
            "reading_height_rmse_nt": at_height.get("lolo_rmse_nt"),
            "reading_height_skill": at_height.get("lolo_skill"),
            "reading_height_basis": "the same withheld lines' readings predicted at their own "
            "height, the grids' leave-one-line-out check",
        },
        "uncertainty_nt": {
            "terms": "sqrt(reading^2 + continued bin misfit^2 + continued leave-one-line-out^2)",
            "reading_median": float(np.median(reading)),
            "bin_misfit_median": float(np.median(misfit_bins)),
            "bin_misfit_p95": float(np.percentile(misfit_bins, 95)),
            "leave_one_line_out": lolo,
            "fit_median": float(np.median(uncertainty)),
            "fit_p95": float(np.percentile(uncertainty, 95)),
        },
        "continued_field_level_nt": centre,
    }
    kept = {key: value for key, value in prepared.items() if key not in READING_HEIGHT_TERMS}
    return {
        **kept,
        "locations": np.column_stack(target),
        "observed": field_nt - level["level_nt"],
        "removed_median_nt": level["level_nt"],
        "data_reference": level,
        "uncertainty": uncertainty,
        "reading_uncertainty": reading,
        "continuation_misfit_uncertainty": misfit_bins,
        "continuation_lolo_uncertainty": np.full(len(continued), lolo),
        "error_model": {
            "terms": record["uncertainty_nt"]["terms"]
            + ", the reading term at least the noise floor",
            "noise_floor_nt": settings.inversion_noise_floor_nt,
            "basis": "readings continued upward (continuation.py); position and representation "
            "errors at the readings' height do not apply to the continued field",
        },
        "selection": f"{prepared['selection']}; each bin replaced by the field continued to "
        f"{height:.1f} m above the terrain under it",
        "continuation": record,
    }


def continued_along_lines(frame, values: np.ndarray, height: float) -> np.ndarray:
    """``values`` at each reading continued ``height`` upward along its own line.

    A line's readings are taken in time order (``timestamp_utc``, else as stored), resampled at
    their median spacing along the path, padded by mirroring three heights each end and
    filtered by ``exp(-|k| height)`` (Blakely 1995). A line of fewer than four readings, or of
    no length, keeps its values: nothing is taken from what cannot be filtered.
    """

    result = np.array(values, dtype=float, copy=True)
    x = frame.geometry.x.to_numpy(float)
    y = frame.geometry.y.to_numpy(float)
    times = frame["timestamp_utc"].to_numpy() if "timestamp_utc" in frame else None
    for rows in frame.groupby("line_id", sort=False).indices.values():
        rows = np.asarray(rows)
        if times is not None:
            rows = rows[np.argsort(times[rows], kind="stable")]
        along = np.concatenate(([0.0], np.cumsum(np.hypot(np.diff(x[rows]), np.diff(y[rows])))))
        result[rows] = _continued_profile(along, result[rows], height)
    return result


def _continued_profile(along: np.ndarray, values: np.ndarray, height: float) -> np.ndarray:
    steps = np.diff(along)
    steps = steps[steps > 0]
    if len(values) < 4 or not len(steps) or along[-1] <= 0:
        return values
    step = float(np.median(steps))
    grid = np.arange(0.0, along[-1] + step, step)
    sampled = np.interp(grid, along, values)
    pad = int(math.ceil(3.0 * height / step))
    padded = np.pad(sampled, pad, mode="symmetric")
    wavenumber = 2.0 * np.pi * np.fft.rfftfreq(len(padded), step)
    filtered = np.fft.irfft(np.fft.rfft(padded) * np.exp(-wavenumber * height), len(padded))
    return np.interp(along, grid, filtered[pad : pad + len(grid)])


def _rms_by_bin(values: np.ndarray, membership, bins: int) -> np.ndarray:
    """The RMS of the readings' ``values`` in each bin, ``membership`` giving each reading's."""

    membership = np.asarray(membership, dtype=np.int64)
    kept = membership >= 0
    counts = np.bincount(membership[kept], minlength=bins)
    squares = np.bincount(membership[kept], weights=np.square(values[kept]), minlength=bins)
    fallback = float(np.mean(np.square(values[kept]))) if kept.any() else 0.0
    return np.sqrt(np.where(counts > 0, squares / np.maximum(counts, 1), fallback))
