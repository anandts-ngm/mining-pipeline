"""Shallow, support-filtered geophysical footprints for surface-test design."""

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.spatial import KDTree


@dataclass
class _Model:
    name: str
    family: str
    xy: np.ndarray
    halfwidth: np.ndarray
    relative: np.ndarray
    tree: KDTree
    radius: float


class ShallowModelEvidence:
    def __init__(self, volumes, terrain, maximum_depth_m):
        self.models: list[_Model] = []
        for volume in volumes:
            centres = volume.centres
            depth = terrain(centres[:, 0], centres[:, 1]) - centres[:, 2]
            selected = np.flatnonzero(
                volume.valid & np.isfinite(volume.values) & (depth > 0) & (depth <= maximum_depth_m)
            )
            if not len(selected):
                continue
            # Actual cell bounds avoid extending support using a nearest-neighbour radius.
            bounds = np.array([volume.mesh.get_cell(int(i)).bounds for i in selected])
            xy = centres[selected, :2]
            halfwidth = np.c_[(bounds[:, 1] - bounds[:, 0]) / 2, (bounds[:, 3] - bounds[:, 2]) / 2]
            self.models.append(
                _Model(
                    volume.name,
                    volume.family,
                    xy,
                    halfwidth,
                    volume.values[selected] / volume.threshold,
                    KDTree(xy),
                    float(np.linalg.norm(halfwidth, axis=1).max()),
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
        for model in self.models:
            values, supported = np.zeros(len(xy)), np.zeros(len(xy), bool)
            for j, indices in enumerate(model.tree.query_ball_point(xy, model.radius)):
                if not len(indices):
                    continue
                inside = np.all(
                    np.abs(model.xy[indices] - xy[j]) <= model.halfwidth[indices] + 1e-7,
                    axis=1,
                )
                ids = np.asarray(indices)[inside]
                if len(ids):
                    supported[j] = True
                    values[j] = max(0.0, float(model.relative[ids].max()))
            if np.any(values >= 1):
                sources.add(model.name)
            family = model.family
            family_support[family] |= supported
            family_values[family] = np.maximum(family_values[family], values)
            alignment = 1.0
            if azimuth is not None and model.name in crossings:
                alignment = abs(np.cos(np.radians(azimuth - crossings[model.name])))
            strength = np.where(values >= 1, np.minimum(values, 1.5) / 1.5, 0) * alignment
            family_scores[family] = np.maximum(family_scores[family], strength)
        result: dict[str, Any] = {"geophysical_models": "; ".join(sorted(sources))}
        for family, values in family_values.items():
            result[family + "_support_fraction"] = float(family_support[family].mean())
            result[family + "_target_fraction"] = float((values >= 1).mean())
            result[family + "_strength"] = float(family_scores[family].mean())
        return result
