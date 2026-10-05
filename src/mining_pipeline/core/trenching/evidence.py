"""Shallow, support-filtered geophysical footprints for surface-test design."""

import json
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.spatial import KDTree
from shapely import covers, points, union_all
from shapely.geometry import Polygon


def _cell_footprint(cell):
    if not cell.is_linear:
        raise ValueError("trench support requires native linear cells")
    faces = []
    for face in cell.faces:
        surface = face.cast_to_polydata().triangulate()
        triangles = np.asarray(surface.faces).reshape(-1, 4)[:, 1:]
        faces.extend(Polygon(surface.points[triangle, :2]) for triangle in triangles)
    faces = [face for face in faces if face.area > 0]
    if not faces or any(not face.is_valid for face in faces):
        raise ValueError("native cell has no valid projected face footprint")
    return union_all(faces)


@dataclass
class _Model:
    name: str
    family: str
    xy: np.ndarray
    footprints: np.ndarray
    relative: np.ndarray
    tree: KDTree
    radius: float
    cell_ordinals: np.ndarray
    source_cell_ids: np.ndarray
    support_masks: dict[str, np.ndarray]
    qualification: dict
    scientific_metadata: dict
    unit: str | None


class ShallowModelEvidence:
    def __init__(self, volumes, terrain, maximum_depth_m):
        self.models: list[_Model] = []
        for volume in volumes:
            if not volume.decision_eligible:
                continue
            centres = volume.centres
            depth = terrain(centres[:, 0], centres[:, 1]) - centres[:, 2]
            selected = np.flatnonzero(
                volume.valid & np.isfinite(volume.values) & (depth > 0) & (depth <= maximum_depth_m)
            )
            if not len(selected):
                continue
            footprints = np.array(
                [_cell_footprint(volume.mesh.get_cell(int(i))) for i in selected], dtype=object
            )
            bounds = np.array([footprint.bounds for footprint in footprints])
            xy = centres[selected, :2]
            reach = np.maximum(np.abs(bounds[:, :2] - xy), np.abs(bounds[:, 2:] - xy))
            self.models.append(
                _Model(
                    volume.name,
                    volume.family,
                    xy,
                    footprints,
                    volume.values[selected] / volume.threshold,
                    KDTree(xy),
                    float(np.linalg.norm(reach, axis=1).max()),
                    selected,
                    np.asarray(volume.mesh.cell_data["original_cell_id"])[selected]
                    if "original_cell_id" in volume.mesh.cell_data
                    else selected,
                    {
                        name: np.asarray(mask, bool)[selected]
                        for name, mask in (volume.support_masks or {}).items()
                    },
                    volume.qualification or {},
                    volume.scientific_metadata or {},
                    volume.unit,
                )
            )

    def crossing_directions(self, centre, radius_m):
        result = []
        for model in self.models:
            near = model.tree.query_ball_point(centre, radius_m)
            indices = [i for i in near if model.relative[i] >= 1]
            if len(indices) < 3:
                continue
            xy = np.unique(model.xy[indices], axis=0)
            if len(xy) < 3:
                continue
            _, singular, axes = np.linalg.svd(xy - xy.mean(axis=0), full_matrices=False)
            if singular[0] <= 1.5 * max(singular[1], 1):
                continue
            bearing = float((np.degrees(np.arctan2(axes[0, 0], axes[0, 1])) + 90) % 180)
            result.append((model.name, bearing))
        return result

    def evaluate(self, xy, *, azimuth=None, crossings=None):
        crossings = crossings or {}
        family_values = {family: np.zeros(len(xy)) for family in ("ip", "magnetic")}
        family_support = {family: np.zeros(len(xy), bool) for family in family_values}
        family_scores = {family: np.zeros(len(xy)) for family in family_values}
        sources = set()
        provenance = []
        for model in self.models:
            values, supported = np.zeros(len(xy)), np.zeros(len(xy), bool)
            used_cells = set()
            for j, indices in enumerate(model.tree.query_ball_point(xy, model.radius)):
                if not len(indices):
                    continue
                inside = covers(model.footprints[indices], points(xy[j]))
                ids = np.asarray(indices)[inside]
                if len(ids):
                    used_cells.update(int(i) for i in ids)
                    supported[j] = True
                    values[j] = max(0.0, float(model.relative[ids].max()))
            if np.any(values >= 1):
                sources.add(model.name)
            if used_cells:
                used = np.array(sorted(used_cells), dtype=int)
                provenance.append(
                    {
                        "name": model.name,
                        "family": model.family,
                        "cell_ordinals": model.cell_ordinals[used].tolist(),
                        "source_cell_ids": model.source_cell_ids[used].tolist(),
                        "support_masks": {
                            name: mask[used].tolist() for name, mask in model.support_masks.items()
                        },
                        "qualification": model.qualification,
                        "scientific_metadata": model.scientific_metadata,
                        "unit": model.unit,
                        "geometry_authority": "native_model_cells",
                        "footprint_basis": "union of projected native linear cell faces",
                    }
                )
            family = model.family
            family_support[family] |= supported
            family_values[family] = np.maximum(family_values[family], values)
            alignment = 1.0
            if azimuth is not None and model.name in crossings:
                alignment = abs(np.cos(np.radians(azimuth - crossings[model.name])))
            strength = np.where(values >= 1, np.minimum(values, 1.5) / 1.5, 0) * alignment
            family_scores[family] = np.maximum(family_scores[family], strength)
        result: dict[str, Any] = {
            "geophysical_models": "; ".join(sorted(sources)),
            "model_evidence": json.dumps(provenance),
        }
        for family, values in family_values.items():
            result[family + "_support_fraction"] = float(family_support[family].mean())
            result[family + "_target_fraction"] = float((values >= 1).mean())
            result[family + "_strength"] = float(family_scores[family].mean())
        return result
