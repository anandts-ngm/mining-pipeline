"""Read model cells and analytical tables without extrapolating their support."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.geochemistry import geochem


class UnsupportedVolumeError(ValueError):
    """The model is readable but has no cells meeting the requested evidence support."""


@dataclass
class Volume:
    name: str
    family: str
    mesh: Any
    quantity: str
    valid: np.ndarray
    threshold: float
    doi_available: bool
    source: Path
    doi_threshold: float | None = None
    normalized_rms: float | None = None
    fit_assessment: dict | None = None
    support_masks: dict[str, np.ndarray] | None = None

    @cached_property
    def centres(self):
        return self.mesh.cell_centers().points

    @cached_property
    def values(self):
        return np.asarray(self.mesh[self.quantity], float)

    @cached_property
    def cell_volumes(self):
        return np.asarray(self.mesh.compute_cell_sizes(length=False, area=False)["Volume"], float)

    def sample(self, points):
        indices = np.asarray(self.mesh.find_containing_cell(np.asarray(points, float)))
        indices = indices.reshape(-1)
        inside = indices >= 0
        safe = np.maximum(indices, 0)
        supported = inside & self.valid[safe]
        value = np.where(inside, self.values[safe], np.nan)
        return value, supported, indices


def read_volume(spec, *, terrain, settings, ip_lines=None):
    import pyvista as pv
    from shapely import distance, points

    path = Path(spec["path"])
    from mining_pipeline.core.drilling.model_quality import model_fit

    quality = model_fit(spec)
    fit = quality["normalized_rms"]
    if quality["status"] == "FIT_REJECTED":
        raise UnsupportedVolumeError(
            f"{spec['name']}: normalized data misfit {quality['fits']} fails the configured fit ceiling"
        )
    if quality["status"] == "FIT_UNKNOWN" and spec.get("require_measured_fit", False):
        raise UnsupportedVolumeError(f"{spec['name']}: measured inversion fit is unavailable")
    mesh = pv.read(path)
    mesh.translate((0, 0, float(spec.get("elevation_shift_m", 0))), inplace=True)
    centres = mesh.cell_centers().points
    depth = terrain(centres[:, 0], centres[:, 1]) - centres[:, 2]
    quantity = spec["quantity"]
    value = np.asarray(mesh[quantity], float)
    maximum_depth = min(
        settings.maximum_target_depth_m,
        float(spec.get("core_depth_m", settings.maximum_target_depth_m)),
    )
    support_masks = {
        "finite_value": np.isfinite(value),
        "below_surface": np.isfinite(depth) & (depth > 0),
        "within_depth_limit": np.isfinite(depth) & (depth <= maximum_depth),
    }
    valid = (
        support_masks["finite_value"]
        & support_masks["below_surface"]
        & support_masks["within_depth_limit"]
    )
    if spec.get("planning_area") is not None:
        from shapely import intersects_xy

        support_masks["within_planning_area"] = intersects_xy(
            spec["planning_area"], centres[:, 0], centres[:, 1]
        )
        valid &= support_masks["within_planning_area"]
    if "in_core" in mesh.cell_data:
        support_masks["within_model_core"] = np.asarray(mesh["in_core"], bool)
        valid &= support_masks["within_model_core"]
    else:
        # Bound padding by the model's configured depth and horizontal acquisition footprint.
        if spec.get("footprint") is not None:
            from shapely import intersects_xy

            support_masks["within_footprint"] = intersects_xy(
                spec["footprint"], centres[:, 0], centres[:, 1]
            )
            valid &= support_masks["within_footprint"]
    requested_doi = spec.get("doi_columns", [])
    missing_doi = set(requested_doi) - set(mesh.cell_data)
    if missing_doi:
        raise UnsupportedVolumeError(
            f"{spec['name']}: missing requested DOI arrays {sorted(missing_doi)}"
        )
    doi_columns = list(requested_doi)
    doi_threshold = float(spec.get("doi_threshold", settings.doi_threshold))
    for column in doi_columns:
        doi = np.asarray(mesh[column], float)
        support_masks[column + "_passes"] = np.isfinite(doi) & (doi <= doi_threshold)
        valid &= support_masks[column + "_passes"]
    if spec["family"] == "ip" and len(doi_columns) != 2:
        raise UnsupportedVolumeError("joint IP targeting requires both DC and conditional IP DOI")
    if "sensitivity" in mesh.cell_data:
        sensitivity = np.asarray(mesh["sensitivity"], float)
        finite = sensitivity[valid & np.isfinite(sensitivity) & (sensitivity > 0)]
        if not len(finite):
            raise UnsupportedVolumeError(f"no finite sensitivity in {path}")
        support_masks["sensitivity_passes"] = np.isfinite(sensitivity) & (
            sensitivity >= np.percentile(finite, 25)
        )
        valid &= support_masks["sensitivity_passes"]
    if ip_lines is not None and spec["family"] == "ip":
        support_masks["near_ip_line"] = (
            distance(points(centres[:, 0], centres[:, 1]), ip_lines) <= settings.ip_line_distance_m
        )
        valid &= support_masks["near_ip_line"]
    if not valid.any():
        raise UnsupportedVolumeError(f"no supported model cells in {path}")
    threshold = float(np.percentile(value[valid], settings.target_percentile))
    if threshold <= 0:
        raise UnsupportedVolumeError(f"nonpositive target threshold in {path}")
    return Volume(
        spec["name"],
        spec["family"],
        mesh,
        quantity,
        valid,
        threshold,
        bool(doi_columns),
        path,
        doi_threshold if doi_columns else None,
        fit,
        quality,
        support_masks,
    )


def read_geochemistry(specs, *, target_epsg):
    """Configured columns retain laboratory/pXRF identity, censoring and source units."""
    from mining_pipeline.core.datasets.tabular_normalization import normalize_table, table_frame

    rows = []
    for spec in specs:
        path = Path(spec["path"])
        data = normalize_table(
            path,
            family="geochemistry_declared_table",
            declaration={key: value for key, value in spec.items() if key != "path"},
            required_columns={spec["sample_id"], spec["easting"], spec["northing"]},
        )
        frame = table_frame(data)
        if int(spec["epsg"]) != target_epsg:
            from pyproj import Transformer

            transform = Transformer.from_crs(spec["epsg"], target_epsg, always_xy=True)
        else:
            transform = None
        routine = spec.get("routine_column")
        if routine:
            frame = frame[
                frame[routine]
                .astype(str)
                .str.casefold()
                .isin([s.casefold() for s in spec["routine_values"]])
            ]
        if spec.get("crs_column"):
            declared = frame[spec["crs_column"]].dropna().astype(str).unique()
            if any(v.upper() != f"EPSG:{spec['epsg']}" for v in declared):
                raise ValueError(f"conflicting geochemistry CRS in {path}")
        for record in frame.to_dict("records"):
            e, n = record[spec["easting"]], record[spec["northing"]]
            if pd.isna(e) or pd.isna(n):
                continue
            if transform:
                e, n = transform.transform(e, n)
            for element, columns in spec["elements"].items():
                for method in ("laboratory", "pxrf"):
                    column = columns.get(method)
                    if column is None:
                        continue
                    value = pd.to_numeric(pd.Series([record.get(column)]), errors="coerce").iloc[0]
                    raw_column = columns.get(
                        f"{method}_raw", columns.get("raw") if method == "laboratory" else None
                    )
                    raw = (
                        str(record.get(raw_column, record.get(column)))
                        if raw_column
                        else str(record.get(column))
                    )
                    raw = raw.strip()
                    censored = raw.startswith("<")
                    bound = pd.to_numeric(raw[1:].strip(), errors="coerce") if censored else np.nan
                    if not np.isfinite(value):
                        if not censored:
                            continue
                        value = bound
                    unit = columns.get(method + "_unit", columns["unit"])
                    factor = {"ppm": 1, "ppb": 0.001, "%": 10000}[unit]
                    rows.append(
                        {
                            "sample_id": str(record[spec["sample_id"]]),
                            "easting": float(e),
                            "northing": float(n),
                            "element": element,
                            "method": method,
                            "value": float(value),
                            "unit": unit,
                            "value_ppm": float(value) * factor,
                            "censored": censored,
                            "detection_limit_ppm": float(bound) * factor,
                            "over_limit": raw.startswith(">"),
                            "raw_value": raw,
                            "population": spec["name"],
                            "source": str(path),
                        }
                    )
    if not rows:
        raise ValueError("resolved geochemistry sources contained no located analytical values")
    tidy = pd.DataFrame(rows)
    key = ["sample_id", "element", "method"]
    duplicates = tidy[tidy.duplicated(key, keep=False)]
    for _, group in duplicates.groupby(key):
        if group[["easting", "northing", "value_ppm"]].drop_duplicates().shape[0] > 1:
            raise ValueError(
                "conflicting duplicate geochemistry measurements; resolve source selection"
            )
    tidy = tidy.drop_duplicates(key).reset_index(drop=True)
    tidy["anomalous"] = False
    thresholds = []
    # Instrument and laboratory populations have separate background distributions.
    for (population, method), subset in tidy.groupby(["population", "method"]):
        table = geochem.element_thresholds(subset)
        table["population"] = population
        table["method"] = method
        thresholds.append(table)
        for row in table.itertuples():
            if row.usable:
                mask = (
                    (tidy.population == population)
                    & (tidy.method == method)
                    & (tidy.element == row.element)
                )
                tidy.loc[mask, "anomalous"] = (~tidy.loc[mask, "censored"]) & (
                    tidy.loc[mask, "value_ppm"] > row.fence_ppm
                )
    return tidy, pd.concat(thresholds, ignore_index=True) if thresholds else pd.DataFrame()
