"""Magnetisation units and the inducing-field geometry shared by inversion, bodies and sheets.

The inversions solve for effective susceptibility (SI): magnetisation divided by the inducing
field strength H. Components along and across the inducing field describe geometry; they do
not separate induced and remanent magnetisation without independent rock measurements.
"""

from __future__ import annotations

import math

import numpy as np

MU0 = 4.0e-7 * math.pi


def field_h_a_per_m(field_nt: float) -> float:
    """Inducing field strength H in A/m from the total field in nT (B = mu0 H)."""

    return float(field_nt) * 1.0e-9 / MU0


def magnetisation_a_per_m(chi_si, field_nt: float):
    """Magnetisation in A/m for an effective susceptibility (SI) in the given field."""

    return np.asarray(chi_si, dtype=float) * field_h_a_per_m(field_nt)


def si_and_a_per_m(chi_si: float, field_nt: float | None) -> str:
    """One label with both conventions, e.g. ``0.0133 SI (0.63 A/m)``."""

    if field_nt is None or not math.isfinite(float(field_nt)) or float(field_nt) <= 0:
        return f"{chi_si:.4g} SI"
    return f"{chi_si:.4g} SI ({float(magnetisation_a_per_m(chi_si, field_nt)):.3g} A/m)"


def field_unit_vector(inclination_deg: float, declination_deg: float) -> np.ndarray:
    """Unit vector of the inducing field in (east, north, up); inclination positive downward."""

    inclination = math.radians(float(inclination_deg))
    declination = math.radians(float(declination_deg))
    return np.array(
        [
            math.cos(inclination) * math.sin(declination),
            math.cos(inclination) * math.cos(declination),
            -math.sin(inclination),
        ],
        dtype=float,
    )


def vector_products(
    vector: np.ndarray, field_nt: float, inclination_deg: float, declination_deg: float
) -> dict[str, np.ndarray]:
    """Per-cell products of a vector magnetisation model in (east, north, up) SI components.

    ``parallel_si`` is the signed projection on the inducing field (negative means the cell is
    magnetised against the field), ``perpendicular_si`` the magnitude perpendicular to it,
    ``angle_to_field_deg`` the angle between the two, ``transverse_ratio`` the ratio of
    across-field to along-field magnetisation, capped at 99. This geometric ratio is not the
    Koenigsberger ratio: remanence may itself be parallel to the inducing field.
    """

    vector = np.asarray(vector, dtype=float).reshape(-1, 3)
    unit = field_unit_vector(inclination_deg, declination_deg)
    amplitude = np.linalg.norm(vector, axis=1)
    parallel = vector @ unit
    across = vector - np.outer(parallel, unit)
    perpendicular = np.linalg.norm(across, axis=1)
    safe = np.where(amplitude > 0, amplitude, np.nan)
    cosine = np.clip(parallel / safe, -1.0, 1.0)
    angle = np.degrees(np.arccos(cosine))
    horizontal = np.hypot(vector[:, 0], vector[:, 1])
    inclination = np.degrees(
        np.arctan2(-vector[:, 2], np.where(horizontal > 0, horizontal, np.nan))
    )
    inclination = np.where(horizontal > 0, inclination, np.where(vector[:, 2] < 0, 90.0, -90.0))
    declination = np.degrees(np.arctan2(vector[:, 0], vector[:, 1])) % 360.0
    inclination = np.where(amplitude > 0, inclination, np.nan)
    declination = np.where(amplitude > 0, declination, np.nan)
    denominator = np.maximum(np.abs(parallel), 1e-6 * np.nanmax(amplitude, initial=0.0))
    ratio = np.clip(
        np.divide(
            perpendicular, denominator, out=np.full_like(amplitude, np.nan), where=denominator > 0
        ),
        0,
        99.0,
    )
    return {
        "amplitude_si": amplitude,
        "parallel_si": parallel,
        "perpendicular_si": perpendicular,
        "angle_to_field_deg": angle,
        "inclination_deg": inclination,
        "declination_deg": declination,
        "amplitude_a_per_m": magnetisation_a_per_m(amplitude, field_nt),
        "transverse_ratio": np.where(np.isfinite(angle), ratio, np.nan),
    }


def mean_direction(vectors: np.ndarray) -> tuple[float, float, np.ndarray] | None:
    """Mean magnetisation direction of a set of vectors: (inclination, declination, mean vector)."""

    vectors = np.asarray(vectors, dtype=float).reshape(-1, 3)
    vectors = vectors[np.isfinite(vectors).all(axis=1)]
    if not len(vectors):
        return None
    mean = vectors.mean(axis=0)
    norm = float(np.linalg.norm(mean))
    if norm <= 0:
        return None
    horizontal = math.hypot(mean[0], mean[1])
    inclination = (
        math.degrees(math.atan2(-mean[2], horizontal))
        if horizontal > 0
        else (90.0 if mean[2] < 0 else -90.0)
    )
    declination = math.degrees(math.atan2(mean[0], mean[1])) % 360.0
    return inclination, declination, mean
