"""Read model cells and analytical tables without extrapolating their support."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property
from math import fsum
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.geochemistry import geochem
from mining_pipeline.core.model_support import DECISION_ELIGIBLE, DIAGNOSTIC_ONLY, ModelSupport


def declared_contract(spec):
    """Read the coordinator's canonical contract without interpreting a renderer manifest."""
    from mining_pipeline.core.datasets.scientific_contract import ScientificDatasetContract

    value = spec.get("dataset_manifest")
    if value is None:
        return None
    if isinstance(value, ScientificDatasetContract):
        return value
    if isinstance(value, (str, Path)):
        return ScientificDatasetContract.model_validate_json(
            Path(value).read_text(encoding="utf-8")
        )
    return ScientificDatasetContract.model_validate_json(json.dumps(value))


class UnsupportedVolumeError(ValueError):
    """The model is readable but has no cells meeting the requested evidence support."""


def _binary_cell_mask(mesh, field, name):
    mask = np.asarray(mesh.cell_data[field])
    if mask.shape != (mesh.n_cells,) or not np.isin(mask, [0, 1]).all():
        raise UnsupportedVolumeError(
            f"{name}: declared cell mask {field} must contain finite binary values"
        )
    return mask.astype(bool)


def planning_records(frame):
    """Retain legacy declared observations while respecting every explicit exclusion."""
    if "decision_use" not in frame:
        return frame
    return frame[frame.decision_use.isin((DECISION_ELIGIBLE, "legacy_declared_observation"))]


def volume_percentile(values, cell_volumes, percentile):
    """Inverse CDF of piecewise constant cell values, weighted by physical volume."""
    values, weights = np.asarray(values, float), np.asarray(cell_volumes, float)
    if values.ndim != 1 or weights.shape != values.shape or not values.size:
        raise ValueError("volume percentile requires nonempty matching cell arrays")
    if not np.isfinite(values).all() or not np.isfinite(weights).all() or (weights <= 0).any():
        raise ValueError("volume percentile requires finite values and positive cell volumes")
    if not np.isfinite(percentile) or not 0 <= percentile <= 100:
        raise ValueError("percentile must be finite and between 0 and 100")
    order = np.argsort(values, kind="stable")
    sorted_values, sorted_weights = values[order], weights[order]
    starts = np.r_[0, np.flatnonzero(np.diff(sorted_values)) + 1]
    ends = np.r_[starts[1:], len(values)]
    masses = [fsum(sorted_weights[a:b]) for a, b in zip(starts, ends, strict=True)]
    cumulative = np.cumsum(masses)
    # A quantile exactly on a volume boundary stays in the lower region despite roundoff.
    target = np.nextafter(float(percentile) / 100 * fsum(masses), -np.inf)
    index = min(int(np.searchsorted(cumulative, target, side="left")), len(starts) - 1)
    return float(sorted_values[starts[index]])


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
    qualification: dict | None = None
    scientific_metadata: dict | None = None
    unit: str | None = None

    @property
    def decision_eligible(self):
        return ModelSupport.from_fields(self.qualification or {}).eligible

    def percentile(self, percentile):
        return volume_percentile(self.values[self.valid], self.cell_volumes[self.valid], percentile)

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


def read_volume(spec: dict[str, Any], *, terrain, settings, ip_lines=None):
    import pyvista as pv
    from shapely import distance, points

    path = Path(spec["path"])
    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.drilling.model_quality import model_fit

    source_digest = sha256_file(path)
    quality = model_fit(spec)
    contract = declared_contract(spec)
    if contract is not None:
        from mining_pipeline.core.datasets.scientific_contract import ScientificPrerequisiteError

        if contract.representation != "mesh" or contract.evidence_kind != "model_prediction":
            raise UnsupportedVolumeError(f"{spec['name']}: canonical input is not a model mesh")
        if source_digest not in {asset.sha256 for asset in contract.provenance.payloads}:
            raise UnsupportedVolumeError(f"{spec['name']}: canonical model payload hash differs")
        quantity_declaration = next(
            (
                item
                for item in contract.quantities
                if item.field == spec["quantity"] or item.name == spec["quantity"]
            ),
            None,
        )
        if quantity_declaration is None:
            raise UnsupportedVolumeError(f"{spec['name']}: canonical model quantity is absent")
        try:
            contract.require_decision_support()
            contract.require_spatial(horizontal=True, vertical=True, support=True)
            contract.require_quantity(
                quantity_declaration.name,
                unit=spec.get("unit"),
                calibrated=quantity_declaration.calibration_scale is not None,
            )
        except ScientificPrerequisiteError as exc:
            raise UnsupportedVolumeError(
                f"{spec['name']}: canonical model is diagnostic; {exc}"
            ) from exc
        from pyproj import CRS

        model_crs = CRS.from_user_input(contract.spatial.processing_crs)
        if (
            contract.spatial.horizontal_unit != "m"
            or contract.spatial.vertical_unit != "m"
            or not model_crs.is_projected
            or any(axis.unit_conversion_factor != 1 for axis in model_crs.axis_info[:2])
            or contract.spatial.support_kind != "cell"
        ):
            raise UnsupportedVolumeError(
                f"{spec['name']}: planning requires projected metre coordinates, metre elevations and cell support"
            )
        if spec.get("processing_crs") and CRS.from_user_input(
            contract.spatial.processing_crs
        ) != CRS.from_user_input(spec["processing_crs"]):
            raise UnsupportedVolumeError(
                f"{spec['name']}: canonical model CRS differs from planning CRS"
            )
        spec = dict(
            spec,
            unit=quantity_declaration.unit,
            source_crs=contract.spatial.source_crs,
            processing_crs=contract.spatial.processing_crs,
            vertical_datum=contract.spatial.processing_vertical_datum,
            acquisition_ids=list(contract.acquisition_ids),
            uncertainty=quantity_declaration.uncertainty.model_dump(mode="json"),
            native_support=contract.spatial.model_dump(mode="json"),
            dataset_manifest=contract.model_dump(mode="json"),
        )
    recorded_support = spec.get("qualification")
    if recorded_support is None and "decision_use" in spec:
        recorded_support = spec
    if recorded_support is not None and not isinstance(recorded_support, Mapping):
        raise UnsupportedVolumeError(f"{spec['name']}: model qualification must be a mapping")
    if recorded_support is not None and not ModelSupport.from_fields(recorded_support).eligible:
        support = ModelSupport.from_fields(recorded_support)
        raise UnsupportedVolumeError(f"{spec['name']}: diagnostic model; {support.decision_basis}")
    source_support = quality.get("source_model_support")
    if source_support is not None:
        support = ModelSupport.from_fields(source_support)
        if not support.eligible:
            raise UnsupportedVolumeError(
                f"{spec['name']}: source diagnostic model; {support.decision_basis}"
            )
        if recorded_support is None:
            recorded_support = source_support
        else:
            recorded_support = {
                **recorded_support,
                "decision_basis": ModelSupport.from_fields(recorded_support).decision_basis
                + " Source qualification: "
                + support.decision_basis,
            }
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
    if quantity not in mesh.cell_data:
        raise UnsupportedVolumeError(
            f"{spec['name']}: planning requires a cell-associated quantity {quantity}"
        )
    value = np.asarray(mesh.cell_data[quantity], float)
    if value.shape != (mesh.n_cells,):
        raise UnsupportedVolumeError(
            f"{spec['name']}: planning requires one scalar value per model cell"
        )
    cell_volumes = np.asarray(mesh.compute_cell_sizes(length=False, area=False)["Volume"], float)
    if not np.isfinite(cell_volumes).all() or (cell_volumes <= 0).any():
        raise UnsupportedVolumeError(
            f"{spec['name']}: model requires positive finite 3D cell volumes"
        )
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
    if contract is not None:
        for field in dict.fromkeys(
            (*contract.quality.validity_fields, *contract.quality.support_fields)
        ):
            if field not in mesh.cell_data:
                raise UnsupportedVolumeError(
                    f"{spec['name']}: declared cell support/validity mask {field} is absent"
                )
            support_masks[field] = _binary_cell_mask(mesh, field, spec["name"])
            valid &= support_masks[field]
    if spec.get("planning_area") is not None:
        from shapely import intersects_xy

        support_masks["within_planning_area"] = intersects_xy(
            spec["planning_area"], centres[:, 0], centres[:, 1]
        )
        valid &= support_masks["within_planning_area"]
    if "in_core" in mesh.cell_data:
        support_masks["within_model_core"] = _binary_cell_mask(mesh, "in_core", spec["name"])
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
    recorded_threshold = spec.get("doi_threshold", settings.doi_threshold)
    try:
        doi_threshold = float(recorded_threshold)
    except (TypeError, ValueError, OverflowError) as exc:
        raise UnsupportedVolumeError(
            f"{spec['name']}: DOI threshold must be finite and between 0 and 1"
        ) from exc
    if (
        isinstance(recorded_threshold, (bool, np.bool_))
        or not np.isfinite(doi_threshold)
        or not 0 <= doi_threshold <= 1
    ):
        raise UnsupportedVolumeError(
            f"{spec['name']}: DOI threshold must be finite and between 0 and 1"
        )
    for column in doi_columns:
        doi = np.asarray(mesh.cell_data[column], float)
        if doi.shape != (mesh.n_cells,):
            raise UnsupportedVolumeError(
                f"{spec['name']}: DOI array {column} must contain one scalar per model cell"
            )
        support_masks[column + "_passes"] = np.isfinite(doi) & (doi >= 0) & (doi <= doi_threshold)
        valid &= support_masks[column + "_passes"]
    if spec["family"] == "ip" and (
        len(doi_columns) != 2 or set(doi_columns) != {"doi_dc_index", "doi_ip_index"}
    ):
        raise UnsupportedVolumeError("joint IP targeting requires both DC and conditional IP DOI")
    if "sensitivity" in mesh.cell_data:
        sensitivity = np.asarray(mesh["sensitivity"], float)
        selected = valid & np.isfinite(sensitivity) & (sensitivity > 0)
        if not selected.any():
            raise UnsupportedVolumeError(f"no finite sensitivity in {path}")
        cutoff = volume_percentile(sensitivity[selected], cell_volumes[selected], 25)
        support_masks["sensitivity_passes"] = np.isfinite(sensitivity) & (sensitivity >= cutoff)
        valid &= support_masks["sensitivity_passes"]
    if ip_lines is not None and spec["family"] == "ip":
        support_masks["near_ip_line"] = (
            distance(points(centres[:, 0], centres[:, 1]), ip_lines) <= settings.ip_line_distance_m
        )
        valid &= support_masks["near_ip_line"]
    if not valid.any():
        raise UnsupportedVolumeError(f"no supported model cells in {path}")
    threshold = volume_percentile(value[valid], cell_volumes[valid], settings.target_percentile)
    if threshold <= 0:
        raise UnsupportedVolumeError(f"nonpositive target threshold in {path}")
    support = (
        ModelSupport.from_fields(recorded_support)
        if recorded_support is not None
        else ModelSupport(
            fit_status=quality["status"],
            doi_state="passes_requested_cell_masks" if doi_columns else "not_requested",
            decision_use=DECISION_ELIGIBLE
            if quality["status"] == "FIT_ACCEPTED"
            else DIAGNOSTIC_ONLY,
            decision_basis=(
                "Measured fit passes the configured ceiling; only cells passing the recorded support masks may contribute."
                if quality["status"] == "FIT_ACCEPTED"
                else "Measured fit is unknown; model is available for diagnostic inspection only."
            ),
        )
    )
    if sha256_file(path) != source_digest:
        raise UnsupportedVolumeError(f"{spec['name']}: model payload changed during consumption")

    scientific_metadata = dict(spec.get("scientific_metadata", {}))
    declared_unit = spec.get("unit", scientific_metadata.get("unit"))
    scientific_metadata.update(
        source_path=str(path.resolve()),
        source_sha256=source_digest,
        role="model_prediction",
        quantity=quantity,
        unit=declared_unit,
        source_crs=spec.get("source_crs", spec.get("epsg", scientific_metadata.get("source_crs"))),
        processing_crs=spec.get(
            "processing_crs", spec.get("epsg", scientific_metadata.get("processing_crs"))
        ),
        vertical_datum=spec.get(
            "vertical_datum", scientific_metadata.get("vertical_datum", "unknown")
        ),
        elevation_shift_m=float(spec.get("elevation_shift_m", 0)),
        acquisition_id=spec.get("acquisition_id", scientific_metadata.get("acquisition_id")),
        acquisition_ids=spec.get("acquisition_ids", scientific_metadata.get("acquisition_ids", [])),
        evidence_family_id=spec.get(
            "evidence_family_id", scientific_metadata.get("evidence_family_id", spec["family"])
        ),
        uncertainty=spec.get(
            "uncertainty", scientific_metadata.get("uncertainty", {"state": "unknown"})
        ),
        native_support=spec.get(
            "native_support",
            scientific_metadata.get("native_support", {"geometry": "native_model_cells"}),
        ),
        dataset_manifest=spec.get("dataset_manifest", scientific_metadata.get("dataset_manifest")),
        threshold_basis="physical-volume-weighted inverse CDF of supported cells",
    )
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
        support.fields(),
        scientific_metadata,
        declared_unit,
    )


def _normalize_analytical_table(path, declaration):
    from mining_pipeline.core.datasets.normalized_data import normalize, require_columns
    from mining_pipeline.core.datasets.tabular_normalization import normalize_table
    from mining_pipeline.core.drilling import normalization

    required = {declaration[key] for key in ("sample_id", "easting", "northing")}
    if path.suffix.casefold() != ".csv":
        return normalize_table(
            path,
            family="geochemistry_declared_table",
            declaration=declaration,
            required_columns=required,
        )

    def read():
        records = normalization.read_identifier_csv(path, identifiers=[declaration["sample_id"]])
        return {"records": records}, {
            "declaration": declaration,
            "source_crs_wkt": None,
            "geometry_column": None,
            "geometry_encoding": None,
            "vertical_reference": declaration.get("vertical_reference", "unspecified"),
        }

    def validate(data):
        require_columns(data.tables["records"], required, data.family)
        if data.metadata.get("declaration") != declaration:
            raise ValueError("geochemistry source declaration changed")

    return normalize(
        path,
        family="geochemistry_declared_table",
        reader=read,
        validator=validate,
        code_paths=[Path(__file__), Path(normalization.__file__)],
        parameters=declaration,
    )


def _horizontal_unit_matches(crs, unit):
    from pyproj.database import get_units_map

    if unit is None or len(crs.axis_info) < 2:
        return False
    declared = unit.casefold()
    category = "linear" if crs.is_projected else "angular"
    factors = [
        item.conv_factor
        for item in get_units_map().values()
        if item.category == category
        and item.conv_factor is not None
        and declared in (item.name.casefold(), (item.proj_short_name or "").casefold())
    ]
    return any(
        all(
            np.isclose(axis.unit_conversion_factor, factor, rtol=1e-12, atol=0)
            for axis in crs.axis_info[:2]
        )
        for factor in factors
    )


def read_geochemistry(specs, *, target_epsg):
    """Configured columns retain laboratory/pXRF identity, censoring and source units."""
    from mining_pipeline.core.datasets.scientific_contract import (
        OriginalRecordLocator,
        QualityDeclaration,
        QuantityDeclaration,
        ScientificDeclaration,
        SpatialDeclaration,
    )
    from mining_pipeline.core.datasets.tabular_normalization import table_frame
    from mining_pipeline.core.geochemistry.units import PPM_PER_UNIT

    rows, contracts, diagnostics = [], [], []
    for spec in specs:
        path = Path(spec["path"])
        declaration = {
            key: value for key, value in spec.items() if key not in {"path", "dataset_manifest"}
        }
        data = _normalize_analytical_table(path, declaration)
        frame = table_frame(data)
        provenance_frame = data.frame_with_provenance("records")
        frame["_source_id"] = provenance_frame["_source_id"].to_numpy()
        frame["_source_record"] = provenance_frame["_source_record"].to_numpy()
        for column in (spec["easting"], spec["northing"]):
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
        missing_channels = [
            (element, method, columns[method])
            for element, columns in spec["elements"].items()
            for method in ("laboratory", "pxrf")
            if columns.get(method) and columns[method] not in frame
        ]
        for element, method, column in missing_channels:
            diagnostics.append(
                {
                    "source": str(path),
                    "population": spec["name"],
                    "element": element,
                    "method": method,
                    "reason": f"Configured analytical channel {column} is absent; no values invented",
                }
            )
        from pyproj import CRS

        source_crs = CRS.from_epsg(int(spec["epsg"]))
        locator_columns = tuple(spec.get("original_record_locator_columns", [spec["sample_id"]]))
        if set(locator_columns) - set(frame):
            raise ValueError(f"original geochemistry locator fields are absent in {path}")
        contract = declared_contract(spec)
        if contract is None:
            contract = data.scientific_contract(
                ScientificDeclaration(
                    family=data.family,
                    representation="table",
                    evidence_kind="observation",
                    quantities=tuple(
                        QuantityDeclaration(
                            name=f"{element}:{method}",
                            field=columns[method],
                            table="records",
                            unit=columns.get(method + "_unit", columns["unit"]),
                        )
                        for element, columns in spec["elements"].items()
                        for method in ("laboratory", "pxrf")
                        if columns.get(method) and columns[method] in frame
                    ),
                    spatial=SpatialDeclaration(
                        source_crs=f"EPSG:{spec['epsg']}",
                        processing_crs=f"EPSG:{spec['epsg']}",
                        coordinate_convention="easting,northing; always XY",
                        horizontal_unit="m"
                        if source_crs.is_projected
                        and source_crs.axis_info[0].unit_conversion_factor == 1
                        else source_crs.axis_info[0].unit_name,
                        support_kind="point",
                    ),
                    quality=QualityDeclaration(
                        support_status="recorded",
                        decision_qualification="eligible",
                        limitations=(
                            "Declared located analytical data; adapter does not establish independent analytical validation or pXRF calibration.",
                            "Right-censored results are lower bounds, excluded from background fitting; a positive anomaly requires the known bound to exceed the exact/left-censored population fence.",
                            *(
                                f"Configured {element}:{method} channel {column} is absent"
                                for element, method, column in missing_channels
                            ),
                        ),
                    ),
                    original_record_locators=(
                        OriginalRecordLocator(
                            table="records",
                            fields=locator_columns,
                            basis="Supplied source fields; transport ordinal is separate and is not an original raw row number.",
                        ),
                    ),
                    acquisition_ids=tuple(spec.get("acquisition_ids", [])),
                )
            )
        if contract.evidence_kind not in (
            "observation",
            "derived",
        ) or contract.representation not in ("table", "vector"):
            raise ValueError(f"{path}: canonical geochemistry must be observed analytical data")
        if contract.provenance.source_id != data.manifest["dependency"]["source_id"]:
            raise ValueError(f"{path}: canonical geochemistry source identity differs")
        consumed_payloads = {name: item["sha256"] for name, item in data.manifest["tables"].items()}
        if {item.name: item.sha256 for item in contract.provenance.payloads} != consumed_payloads:
            raise ValueError(f"{path}: canonical geochemistry payload differs from consumed table")
        contract.require_spatial(horizontal=True, support=True)
        if CRS.from_user_input(contract.spatial.processing_crs) != source_crs:
            raise ValueError(
                f"{path}: canonical geochemistry CRS differs from declared source coordinates"
            )
        if not _horizontal_unit_matches(source_crs, contract.spatial.horizontal_unit):
            raise ValueError(f"{path}: canonical horizontal unit differs from source CRS axes")
        contracts.append(contract.model_dump(mode="json"))
        mask_fields = tuple(
            dict.fromkeys((*contract.quality.validity_fields, *contract.quality.support_fields))
        )
        for field in mask_fields:
            if field not in frame or not frame[field].isin([0, 1]).all():
                raise ValueError(f"{path}: declared analytical mask {field} requires binary values")
        qaqc_fields = tuple(dict.fromkeys((*spec.get("qaqc_columns", []), *mask_fields)))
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
                    if column is None or column not in frame:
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
                    over_limit = raw.startswith(">")
                    bound = (
                        pd.to_numeric(raw[1:].strip(), errors="coerce")
                        if censored or over_limit
                        else np.nan
                    )
                    value_basis = "reported_numeric" if np.isfinite(value) else "unrecorded"
                    if not np.isfinite(value):
                        value = bound if np.isfinite(bound) else np.nan
                        if np.isfinite(bound):
                            value_basis = "left_censor_bound" if censored else "right_censor_bound"
                    unit = columns.get(method + "_unit", columns["unit"])
                    declared_quantity = next(
                        (q for q in contract.quantities if q.field == column), None
                    )
                    if declared_quantity is None:
                        raise ValueError(
                            f"{path}: canonical analytical quantity is absent for {column}"
                        )
                    contract.require_quantity(
                        declared_quantity.name,
                        unit=unit,
                        calibrated=declared_quantity.calibration_scale is not None,
                    )
                    factor = PPM_PER_UNIT.get(str(unit).strip().casefold())
                    if factor is None:
                        raise ValueError(
                            f"{path}: {element} {method} unit {unit!r} has no declared ppm conversion"
                        )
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
                            "value_basis": value_basis,
                            "censored": censored,
                            "detection_limit_ppm": float(bound) * factor if censored else np.nan,
                            "lower_bound_ppm": float(bound) * factor if over_limit else np.nan,
                            "upper_bound_ppm": float(bound) * factor if censored else np.nan,
                            "over_limit": over_limit,
                            "raw_value": raw,
                            "population": spec["name"],
                            "source": str(path),
                            "source_id": record["_source_id"],
                            "source_record_ordinal": int(record["_source_record"]),
                            "original_record_locator": json.dumps(
                                {key: record[key] for key in locator_columns}
                            ),
                            "qaqc": json.dumps({key: record.get(key) for key in qaqc_fields}),
                            "acquisition_ids": json.dumps(list(contract.acquisition_ids)),
                            "source_contract_fingerprint": contract.fingerprint(),
                            "source_crs": contract.spatial.source_crs,
                            "processing_crs": f"EPSG:{target_epsg}",
                            "uncertainty": json.dumps(
                                declared_quantity.uncertainty.model_dump(mode="json")
                            ),
                            "evidence_role": contract.evidence_kind,
                            "decision_use": (
                                record.get(
                                    spec.get("decision_use_column", "decision_use"),
                                    spec.get("decision_use", DECISION_ELIGIBLE),
                                )
                                if contract.quality.decision_qualification == DECISION_ELIGIBLE
                                and all(record[field] == 1 for field in mask_fields)
                                else DIAGNOSTIC_ONLY
                            ),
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
    tidy = tidy.drop_duplicates(
        [*key, "source_id", "source_record_ordinal", "source_contract_fingerprint"]
    ).reset_index(drop=True)
    tidy.attrs["scientific_contracts"] = contracts
    tidy.attrs["source_diagnostics"] = diagnostics
    tidy["anomalous"] = False
    tidy["anomaly_basis"] = "not_assessed"
    thresholds = []
    # Instrument and laboratory populations have separate background distributions.
    for (population, method), subset in tidy.groupby(["population", "method"]):
        supported = planning_records(subset)
        background = supported[~supported.over_limit].drop_duplicates(
            [*key, "easting", "northing", "value_ppm", "censored", "detection_limit_ppm"]
        )
        if background.empty:
            continue
        table = geochem.element_thresholds(background)
        table["population"] = population
        table["method"] = method
        thresholds.append(table)
        for row in table.itertuples():
            if row.usable:
                mask = (
                    (tidy.population == population)
                    & (tidy.method == method)
                    & (tidy.element == row.element)
                    & tidy.decision_use.isin((DECISION_ELIGIBLE, "legacy_declared_observation"))
                )
                block = tidy.loc[mask]
                lower_proves_anomaly = block.over_limit & (block.lower_bound_ppm > row.fence_ppm)
                tidy.loc[mask, "anomalous"] = lower_proves_anomaly | (
                    ~block.censored & ~block.over_limit & (block.value_ppm > row.fence_ppm)
                )
                tidy.loc[mask, "anomaly_basis"] = np.select(
                    [
                        lower_proves_anomaly,
                        block.over_limit,
                        block.censored,
                        np.isfinite(block.value_ppm),
                    ],
                    [
                        "lower_bound_exceeds_background_fence",
                        "right_censored_anomaly_unresolved",
                        "left_censored",
                        "exact_value_compared_with_background_fence",
                    ],
                    default="unresolved",
                )
    return tidy, pd.concat(thresholds, ignore_index=True) if thresholds else pd.DataFrame()
