"""How far each 2.5-D IP section's model reaches into the 3-D bodies: the section's finite
cells, whether they carry the world coordinates and cell size a comparison needs, and how many
of their centres, supported and above the line's threshold, fall inside each body's voxels."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from mining_pipeline.core.interpretation.target_geometry import VolumeTarget


def finite_section_model_cells(cells) -> np.ndarray:
    """Finite values in the section plane, independent of world geometry or a DOI vote."""
    required = ("along_m", "elevation_m", "chargeability_mv_v")
    missing = [name for name in required if name not in cells]
    if missing:
        raise ValueError(f"The section model has no required column(s): {', '.join(missing)}")
    values = np.column_stack([np.asarray(cells[name], dtype=float) for name in required])
    return np.isfinite(values).all(axis=1)


def finite_section_threshold(value) -> float | None:
    """A finite stored positive-assessment threshold, without replacing missing values."""
    try:
        threshold = float(value)
    except TypeError, ValueError:
        return None
    return threshold if math.isfinite(threshold) else None


def section_model_geometry_complete(cells, finite: np.ndarray) -> bool:
    """Whether every finite section value has recorded world coordinates and cell size.

    Legacy sections may retain values without these declarations. The section extractor's
    fallback cell size cannot establish the recovered model's physical spatial support.
    """
    required = ("easting", "northing", "elevation_m", "cell_m")
    if any(name not in cells for name in required):
        return False
    values = np.column_stack([np.asarray(cells[name], dtype=float) for name in required])[finite]
    return bool(np.isfinite(values).all() and (values[:, 3] > 0).all())


def section_model_coverage(
    volume: Sequence[VolumeTarget],
    *,
    masks: dict[str, np.ndarray],
    origin,
    cell: float,
    shape,
    line_models: dict[str, Any],
    line_facts: Sequence[dict],
    comparison_crs: str,
) -> list[dict]:
    """Assess full section models in body voxels, independently of extracted positive zones.

    Counts are model-cell centres in the half-open body voxel set, not an intersection volume
    or a field-survey footprint. Unknown or mismatched coordinate declarations abstain.
    """
    from pyproj import CRS

    lower = np.asarray(origin, dtype=float)
    upper = lower + cell * np.asarray(shape[::-1])
    found = []
    for body in volume:
        mask = masks.get(body.target_id)
        if mask is None:
            continue
        for fact in line_facts:
            model = line_models.get(fact["line_id"])
            threshold = finite_section_threshold(fact.get("threshold_mv_v"))
            record = {
                **fact,
                "volume_target_id": body.target_id,
                "volume_decision_use": body.decision_use or "not_assessed",
                "comparison_crs": comparison_crs,
                "spatial_assessment": "unassessed",
                "model_cells_inside_body": None,
                "supported_cells_inside_body": None,
                "above_threshold_cells_inside_body": None,
                "supported_above_threshold_cells_inside_body": None,
                "qualifying_overlap_count": 0 if threshold is not None else None,
                "basis": "Finite model-cell centres in the body voxel set; no section width or shared volume is assumed.",
            }
            if model is None:
                if fact.get("processing_status") == "ambiguous":
                    record["spatial_assessment_basis"] = (
                        "Ambiguous line identity prevents model/body association."
                    )
                    found.append(record)
                continue
            finite = finite_section_model_cells(model)
            if (
                fact.get("crs") is None
                or CRS(fact["crs"]) != CRS(comparison_crs)
                or not section_model_geometry_complete(model, finite)
            ):
                record["spatial_assessment_basis"] = (
                    "World coordinates, model cell size or compatible CRS are incomplete; "
                    "finite section-plane values do not establish a complete model/body domain."
                )
                found.append(record)
                continue
            points = np.column_stack(
                [
                    np.asarray(model[name], dtype=float)
                    for name in ("easting", "northing", "elevation_m")
                ]
            )
            bounded = finite & np.all(points >= lower, axis=1) & np.all(points < upper, axis=1)
            inside = np.zeros(len(model), dtype=bool)
            ix, iy, iz = np.floor((points[bounded] - lower) / cell).astype(np.intp).T
            inside[bounded] = mask[iz, iy, ix]
            supported = inside & np.asarray(
                model.get("decision_supported", np.zeros(len(model))), dtype=bool
            )
            positive = (
                inside & (np.asarray(model["chargeability_mv_v"], dtype=float) >= threshold)
                if threshold is not None
                else None
            )
            record.update(
                spatial_assessment="assessed",
                model_cells_inside_body=int(inside.sum()),
                supported_cells_inside_body=int(supported.sum()),
                above_threshold_cells_inside_body=int(positive.sum())
                if positive is not None
                else None,
                supported_above_threshold_cells_inside_body=int((positive & supported).sum())
                if positive is not None
                else None,
            )
            found.append(record)
    return found
