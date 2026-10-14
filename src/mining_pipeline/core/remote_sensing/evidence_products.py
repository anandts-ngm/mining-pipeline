"""Declared, traceable satellite hypotheses for the existing evidence registration lifecycle."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.evidence import (
    EvidenceExecutionMode,
    EvidenceRole,
    PhaseEvidenceProduct,
)
from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
from mining_pipeline.core.datasets.run_artifacts import (
    canonical_relative_path,
    require_regular_file_under,
)
from mining_pipeline.core.remote_sensing import satellite_common as common
from mining_pipeline.core.remote_sensing.spectral_contract import read_spectral_processing

_TEXT = Annotated[str, Field(min_length=1)]
_FINITE = Annotated[float, Field(allow_inf_nan=False)]
_ELIGIBLE_QUANTITIES = {
    "spectral_index",
    "mineral_band_depth",
    "mineral_identification",
    "surface_emissivity",
}
_LIMITATIONS = (
    "Thresholded satellite pixels are declared mineral-system hypotheses, not confirmed minerals, assay grades or ore boundaries.",
    "All satellite products count as one remote-sensing evidence family; shared acquisitions cannot corroborate themselves.",
    "The score fraction is an explicitly declared heuristic, not a calibrated mineralisation probability.",
    "Missing, cloudy and masked pixels are unknown, not negative mineral evidence.",
)


class ScreeningRule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,80}$")]
    product_name: _TEXT
    scene_id: _TEXT | None = None
    band: int = Field(default=1, ge=1)
    operator: Literal["ge", "le", "between", "in"]
    threshold: _FINITE | None = None
    lower: _FINITE | None = None
    upper: _FINITE | None = None
    values: tuple[_FINITE, ...] = ()
    unit: _TEXT
    basis: _TEXT
    mineral_systems: Annotated[tuple[_TEXT, ...], Field(min_length=1)]
    score_fraction: float = Field(ge=0, le=1, allow_inf_nan=False)
    score_basis: _TEXT
    min_area_m2: float = Field(default=0, ge=0, allow_inf_nan=False)
    max_uncertainty: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _thresholds(self):
        if self.operator in {"ge", "le"} and self.threshold is None:
            raise ValueError("a directional screening rule needs a threshold")
        if self.operator == "between" and (
            self.lower is None or self.upper is None or self.lower > self.upper
        ):
            raise ValueError("a between rule needs an increasing lower/upper interval")
        if self.operator == "in" and not self.values:
            raise ValueError("a categorical rule needs explicit provider codes")
        if any(
            value.strip().casefold() in {"", "*", "any", "all", "unknown"}
            for value in self.mineral_systems
        ):
            raise ValueError("screening requires specific mineral-system hypotheses")
        if not self.basis.strip() or not self.score_basis.strip():
            raise ValueError("screening and score bases must be explicit")
        return self


def _record_at(record: dict, root: Path) -> dict:
    resolved = dict(record)
    for key in ("path", "contract"):
        resolved[key] = str(
            require_regular_file_under(
                root,
                root / canonical_relative_path(record[key]),
                description="satellite support source",
            )
        )
    return resolved


def _portable(record, root):
    result = dict(record)
    for key in ("path", "contract"):
        path = Path(record[key]).resolve()
        result[key] = path.relative_to(root).as_posix()
    return result


def _qualified(rule, record):
    if rule.scene_id is not None and record.get("scene_id") != rule.scene_id:
        raise ValueError("screening scene selector disagrees with the source acquisition")
    contract = common.verify_product(record)
    processing = read_spectral_processing(contract)
    if processing.output_quantity not in _ELIGIBLE_QUANTITIES:
        raise ValueError(f"{processing.output_quantity} is not a mineral-system screening quantity")
    if any(quantity.unit != rule.unit for quantity in contract.quantities):
        raise ValueError("screening threshold unit differs from the source contract")
    stages = {stage.name: stage.status for stage in processing.stages}
    if stages.get("quality_mask") not in {"applied", "provider_applied"}:
        raise ValueError("satellite hypothesis promotion requires applied pixel-quality screening")
    if stages.get("calibration") not in {"applied", "provider_applied"}:
        raise ValueError("satellite hypothesis promotion requires calibrated source quantities")
    if processing.output_quantity == "mineral_identification":
        if rule.operator != "in" or any(value != int(value) for value in rule.values):
            raise ValueError("mineral identifiers require explicit integer provider codes")
        if not contract.provenance.parameters.get("class_legend"):
            raise ValueError(
                "mineral identifiers cannot be screened without their provider taxonomy"
            )
    elif rule.operator == "in":
        raise ValueError("code membership is reserved for categorical mineral identification")
    contract.require_spatial(horizontal=True, support=True)
    return contract


def _select(values, rule):
    if rule.operator == "ge":
        return values >= rule.threshold
    if rule.operator == "le":
        return values <= rule.threshold
    if rule.operator == "between":
        return (values >= rule.lower) & (values <= rule.upper)
    return np.isin(values, rule.values)


def generate_support(products, rules, output_dir: Path, *, target_epsg: int, aoi=None) -> dict:
    """Polygonize explicit hypotheses over valid pixels and bind every rule and source byte.

    ``output_dir`` is the common campaign root containing the contracted products, so all
    references stay portable when the run is sealed or its delivery is moved.
    """
    import fiona
    import rasterio
    from pyproj import CRS, Transformer
    from rasterio.features import geometry_mask, shapes
    from shapely.geometry import mapping, shape
    from shapely.ops import transform as transform_geometry

    root = Path(output_dir).resolve()
    reference = CRS.from_epsg(target_epsg)
    if not reference.is_projected or any(
        axis.unit_conversion_factor != 1 for axis in reference.axis_info[:2]
    ):
        raise ValueError("support polygons require a projected CRS measured in metres")
    root.mkdir(parents=True, exist_ok=True)
    selected_rules = [ScreeningRule.model_validate_json(json.dumps(rule)) for rule in rules]
    if len({rule.id for rule in selected_rules}) != len(selected_rules):
        raise ValueError("satellite screening rule IDs must be unique")
    if aoi is not None and (aoi.crs is None or aoi.empty):
        raise ValueError("satellite screening AOI needs an explicit CRS and nonempty geometry")
    area = aoi.to_crs(target_epsg).geometry.union_all() if aoi is not None else None
    gpkg = root / "Satellite_Support.gpkg"
    if gpkg.exists():
        raise ValueError("satellite support output already exists; publish a new run")
    schema = {
        "geometry": "Unknown",
        "properties": {
            "qualification_id": "str",
            "rule_id": "str",
            "product_name": "str",
            "scene_id": "str",
            "family": "str",
            "acquisition_ids": "str",
            "mineral_systems": "str",
            "score_fraction": "float",
            "score_basis": "str",
            "qualification": "str",
        },
    }
    qualified = []
    with fiona.open(
        gpkg,
        "w",
        driver="GPKG",
        layer="remote_sensing_support",
        crs=reference.to_wkt(),
        schema=schema,
    ) as sink:
        for rule in selected_rules:
            matches = [
                record
                for record in products
                if record["name"] == rule.product_name
                and (rule.scene_id is None or record.get("scene_id") == rule.scene_id)
            ]
            if len(matches) != 1:
                raise ValueError(
                    f"screening rule {rule.id} must select exactly one product; "
                    "use scene_id with product_name to distinguish acquisitions"
                )
            record = matches[0]
            contract = _qualified(rule, record)
            source = _portable(record, root)
            rule_data = rule.model_dump(mode="json", exclude_none=True)
            identity = {
                "product_sha256": record["sha256"],
                "contract_sha256": record["contract_sha256"],
                "rule": rule_data,
            }
            qualification_id = sha256_value(identity)
            counts = {"aoi_grid_pixels": 0, "valid_pixels": 0, "selected_pixels": 0, "polygons": 0}
            mask_path = root / f"Satellite_Screen_{rule.id}.tif"
            with rasterio.open(record["path"]) as raster:
                if rule.band > raster.count:
                    raise ValueError("screening band is outside the source raster")
                project = Transformer.from_crs(raster.crs, reference, always_xy=True).transform
                inverse = Transformer.from_crs(reference, raster.crs, always_xy=True).transform
                raster_aoi = transform_geometry(inverse, area) if area is not None else None
                uncertainty = None
                if rule.max_uncertainty is not None:
                    declaration = contract.quantities[0].uncertainty
                    if declaration.field is None or declaration.unit != rule.unit:
                        raise ValueError(
                            "screening uncertainty ceiling needs a bound per-pixel uncertainty product"
                        )
                    bound = [
                        asset
                        for asset in contract.provenance.payloads
                        if declaration.field in {asset.name, asset.path}
                    ]
                    if len(bound) != 1 or bound[0].path is None:
                        raise ValueError(
                            "screening uncertainty is not bound as a canonical payload"
                        )
                    uncertainty_root = Path(record["contract"]).parent
                    uncertainty_path = require_regular_file_under(
                        uncertainty_root,
                        uncertainty_root / canonical_relative_path(bound[0].path),
                        description="satellite uncertainty",
                    )
                    uncertainty = rasterio.open(uncertainty_path)
                    if (
                        uncertainty.crs,
                        uncertainty.transform,
                        uncertainty.width,
                        uncertainty.height,
                    ) != (raster.crs, raster.transform, raster.width, raster.height):
                        uncertainty.close()
                        raise ValueError("screening uncertainty grid differs from the source")
                selection_mask = None
                try:
                    mask_profile = raster.profile.copy()
                    mask_profile.update(
                        count=1,
                        dtype="uint8",
                        nodata=0,
                        compress="deflate",
                        tiled=True,
                        blockxsize=256,
                        blockysize=256,
                    )
                    selection_mask = rasterio.open(mask_path, "w", **mask_profile)
                    for window in common.windows(raster.width, raster.height):
                        values = raster.read(rule.band, window=window, masked=True).astype(float)
                        transform = raster.window_transform(window)
                        inside = (
                            geometry_mask(
                                [mapping(raster_aoi)],
                                out_shape=values.shape,
                                transform=transform,
                                invert=True,
                            )
                            if raster_aoi is not None
                            else np.ones(values.shape, dtype=bool)
                        )
                        valid = (
                            ~np.ma.getmaskarray(values)
                            & np.isfinite(values.filled(np.nan))
                            & inside
                        )
                        if uncertainty is not None:
                            errors = uncertainty.read(rule.band, window=window, masked=True).astype(
                                float
                            )
                            valid &= (
                                ~np.ma.getmaskarray(errors)
                                & np.isfinite(errors.filled(np.nan))
                                & (errors.filled(np.inf) <= rule.max_uncertainty)
                                & (errors.filled(-1) >= 0)
                            )
                        selected = valid & _select(values.filled(np.nan), rule)
                        counts["aoi_grid_pixels"] += int(inside.sum())
                        counts["valid_pixels"] += int(valid.sum())
                        counts["selected_pixels"] += int(selected.sum())
                        selection_mask.write(
                            np.where(selected, 2, valid.astype("uint8")).astype("uint8"),
                            1,
                            window=window,
                        )
                    selection_mask.close()
                    with rasterio.open(mask_path) as mask_raster:
                        for geometry, value in shapes(
                            rasterio.band(mask_raster, 1),
                            mask=rasterio.band(mask_raster, 1),
                            transform=raster.transform,
                        ):
                            if value != 2:
                                continue
                            polygon = transform_geometry(project, shape(geometry))
                            if area is not None:
                                polygon = polygon.intersection(area)
                            if (
                                polygon.is_empty
                                or polygon.area <= 0
                                or polygon.area < rule.min_area_m2
                            ):
                                continue
                            sink.write(
                                {
                                    "geometry": mapping(polygon),
                                    "properties": {
                                        "qualification_id": qualification_id,
                                        "rule_id": rule.id,
                                        "product_name": rule.product_name,
                                        "scene_id": record.get("scene_id") or "",
                                        "family": "remote_sensing",
                                        "acquisition_ids": json.dumps(contract.acquisition_ids),
                                        "mineral_systems": json.dumps(rule.mineral_systems),
                                        "score_fraction": rule.score_fraction,
                                        "score_basis": rule.score_basis,
                                        "qualification": "Declared satellite hypothesis; not independent validation or ore proof",
                                    },
                                }
                            )
                            counts["polygons"] += 1
                finally:
                    if selection_mask is not None:
                        selection_mask.close()
                    if uncertainty is not None:
                        uncertainty.close()
            common.verify_product(record)
            qualified.append(
                {
                    "qualification_id": qualification_id,
                    **identity,
                    "source": source,
                    "acquisition_ids": list(contract.acquisition_ids),
                    "coverage": counts,
                    "mask": {
                        "path": mask_path.name,
                        "sha256": sha256_file(mask_path),
                        "values": {
                            "0": "unknown or outside AOI",
                            "1": "valid but criterion not met",
                            "2": "criterion met",
                        },
                    },
                }
            )
    document = {
        "format": "satellite-support/1",
        "target_epsg": target_epsg,
        "artifact": {
            "path": gpkg.name,
            "sha256": sha256_file(gpkg),
            "layer": "remote_sensing_support",
        },
        "rules": qualified,
        "limitations": list(_LIMITATIONS),
    }
    document["fingerprint"] = sha256_value(document)
    manifest = root / "Satellite_Support.json"
    manifest.write_text(json.dumps(document, indent=2, allow_nan=False), encoding="utf8")
    return {
        "manifest": str(manifest),
        "path": str(gpkg),
        "layer": "remote_sensing_support",
        "facts": document,
        "phase_evidence_products": [
            PhaseEvidenceProduct(
                relative_path=gpkg.name,
                layer_name="remote_sensing_support",
                evidence_role=EvidenceRole.ALTERATION_SUPPORT,
                eligible_phases=("03", "04"),
                eligible_modes=(
                    EvidenceExecutionMode.LEGACY_COMPARATOR,
                    EvidenceExecutionMode.SUPPORT_EVIDENCE,
                ),
                limitations=_LIMITATIONS,
                registration_reason="Declared satellite screening of verified physical products; all acquisitions remain one evidence family",
            )
        ],
    }


def load_support(manifest: Path, *, target_epsg: int):
    """Load polygons only when their geometry, rules and canonical source products still verify."""
    import geopandas as gpd

    manifest = Path(manifest)
    document = json.loads(manifest.read_text(encoding="utf8"))
    fingerprint = document.pop("fingerprint", None)
    if document.get("format") != "satellite-support/1" or fingerprint != sha256_value(document):
        raise ValueError("satellite support manifest identity is invalid")
    artifact = document["artifact"]
    path = require_regular_file_under(
        manifest.parent,
        manifest.parent / canonical_relative_path(artifact["path"]),
        description="satellite support polygons",
    )
    if sha256_file(path) != artifact["sha256"]:
        raise ValueError("satellite support geometry identity changed")
    policies = {}
    for item in document["rules"]:
        rule = ScreeningRule.model_validate_json(json.dumps(item["rule"]))
        source = _record_at(item["source"], manifest.parent)
        _qualified(rule, source)
        identity = {
            "product_sha256": source["sha256"],
            "contract_sha256": source["contract_sha256"],
            "rule": {
                key: value
                for key, value in rule.model_dump(mode="json").items()
                if key in item["rule"]
            },
        }
        if sha256_value(identity) != item["qualification_id"]:
            raise ValueError("satellite support rule disagrees with its source identity")
        mask = item["mask"]
        mask_path = require_regular_file_under(
            manifest.parent,
            manifest.parent / canonical_relative_path(mask["path"]),
            description="satellite support mask",
        )
        if sha256_file(mask_path) != mask["sha256"]:
            raise ValueError("satellite support mask identity changed")
        policies[item["qualification_id"]] = {**item, "rule": rule.model_dump(mode="json")}
    frame = gpd.read_file(path, layer=artifact["layer"])
    if frame.crs is None or frame.crs.to_epsg() != document["target_epsg"]:
        raise ValueError("satellite support CRS differs from its manifest")
    if not set(frame.qualification_id) <= set(policies):
        raise ValueError("satellite support row has no verified qualification")
    return frame.to_crs(target_epsg), policies
