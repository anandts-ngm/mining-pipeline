"""Canonical elevation products retain surface model, calibration, datum and source support."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import rasterio
from pyproj import CRS

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.run_artifacts import (
    canonical_relative_path,
    require_regular_file_under,
)
from mining_pipeline.core.datasets.scientific_contract import (
    HashedAsset,
    OriginalRecordLocator,
    QualityDeclaration,
    QuantityDeclaration,
    ScientificDatasetContract,
    ScientificPrerequisiteError,
    ScientificProvenance,
    SpatialDeclaration,
    canonical_parameters,
)
from mining_pipeline.core.methodology import DemProcessingProfile
from mining_pipeline.strict_json import load_json

PRODUCTS = {
    "COPERNICUS_GLO30": ("DSM", "EGM2008"),
    "GEDTM30": ("estimated_DTM", "EGM2008"),
    "ALOS_AW3D30": ("DSM", "EGM96"),
}


def _vertical_datum(value):
    aliases = {
        "EGM08": "EGM2008",
        "EGM2008": "EGM2008",
        "EGM2008/EPSG:3855": "EGM2008",
        "EGM2008 / EPSG:3855": "EGM2008",
        "EPSG:3855": "EGM2008",
        "EGM96": "EGM96",
        "EGM96/EPSG:5773": "EGM96",
        "EPSG:5773": "EGM96",
    }
    return aliases.get(str(value).strip(), value)


def canonical_vertical_datum(value) -> str:
    """A vertical datum's one name (``EGM2008`` for EGM08 or EPSG:3855, ``EGM96`` for
    EPSG:5773), else the value as given, trimmed, so two declarations can be compared."""

    return str(_vertical_datum(str(value).strip()))


#: What records say of a vertical reference nobody recorded: the normalised tables write
#: ``unspecified`` where a source gives none.
UNKNOWN_VERTICAL_DATUMS = frozenset({"", "none", "null", "unknown", "unrecorded", "unspecified"})


def known_vertical_datum(value) -> str | None:
    """A recorded vertical datum's one name (:func:`canonical_vertical_datum`), or None where
    the record names none (missing, or one of :data:`UNKNOWN_VERTICAL_DATUMS`)."""

    if value is None or str(value).strip().casefold() in UNKNOWN_VERTICAL_DATUMS:
        return None
    return canonical_vertical_datum(value)


def declared_vertical_datum(path: Path) -> str | None:
    """The vertical datum a terrain raster's source declaration states (``EGM2008`` for GEDTM30
    and Copernicus GLO-30), or ``None`` where it carries no declaration, so a product drawn on it
    can name what its heights are measured from."""

    sidecar = source_metadata_path(Path(path))
    if not sidecar.is_file():
        return None
    metadata = load_json(sidecar, label="terrain source declaration")
    datum = metadata.get("vertical_datum") if isinstance(metadata, dict) else None
    return str(_vertical_datum(datum)) if datum else None


def contract_path(path: Path) -> Path:
    return Path(str(path) + ".terrain.json")


def source_metadata_path(path: Path) -> Path:
    return Path(str(path) + ".terrain-source.json")


def source_files(source: Path) -> tuple[Path, ...]:
    """Archive exactly declared sibling source assets even when processing is unsupported."""
    source = Path(source)
    require_regular_file_under(source.parent, source, description="terrain source")
    sidecar = source_metadata_path(source)
    if not sidecar.is_file():
        return (source,)
    require_regular_file_under(source.parent, sidecar, description="terrain source declaration")
    metadata = load_json(sidecar, label="terrain source declaration")
    if not isinstance(metadata, dict):
        raise ValueError("terrain source declaration must be an object")
    files = [source, sidecar]
    for item in cast(dict[str, Any], metadata).get("related_assets", ()):
        relative = canonical_relative_path(item["path"])
        if len(Path(relative).parts) != 1:
            raise ValueError("terrain related assets must be declared sibling files")
        path = require_regular_file_under(
            source.parent, source.parent / relative, description="terrain related source"
        )
        if sha256_file(path) != item["sha256"]:
            raise ValueError(f"terrain related source changed: {path.name}")
        files.append(path)
    return tuple(dict.fromkeys(files))


def _reject_retired(identity) -> None:
    if "palsar" in str(identity).casefold():
        raise ScientificPrerequisiteError(
            "PALSAR terrain support is retired from active processing; preserve immutable "
            "source files and select GLO30, GEDTM30 or AW3D30 with verified declarations."
        )


def validate_terrain_source(dataset) -> None:
    """Refuse a raster as a source of heights unless it may give them.

    Every reader of ground heights calls this. A raster with a terrain contract must declare
    elevation as its quantity: a derivative (a position index, relief or hillshade) can carry a
    valid contract, a payload hash that matches and a unit of metres, and still hold differences
    with no datum and no zero, so a matching unit alone is no evidence of a height. A raster
    without a contract (a contractor's or legacy elevation file) is taken on its declared unit.
    """

    _reject_retired(dataset.name)
    tags = dataset.tags()
    _reject_retired(
        {
            key: tags.get(key)
            for key in ("terrain_product_id", "product_id", "source_raster_contract")
        }
    )
    path = Path(dataset.name)
    declaration = source_metadata_path(path)
    if declaration.is_file():
        _validate_source_status(load_json(declaration, label="terrain source declaration"))
    if contract_path(path).is_file():
        contract = read_terrain_contract(path)
        quantity = contract.quantities[0].name if contract is not None else None
        if quantity != "elevation":
            raise ScientificPrerequisiteError(
                f"{path.name} holds {quantity}, not elevation, so it gives no ground height"
            )
    elif tags.get("terrain_product_id"):
        raise ScientificPrerequisiteError("Typed terrain raster is missing its canonical contract")


def _validate_source_status(metadata):
    _reject_retired(metadata.get("product_id"))
    if metadata.get("calibration_status") == "conflict":
        raise ScientificPrerequisiteError(
            f"Terrain calibration conflict: {metadata.get('calibration_basis', 'provider and raster scaling disagree')}"
        )
    if metadata.get("access_use_status") == "pending":
        raise ScientificPrerequisiteError(
            f"Terrain source use remains pending: {metadata.get('access_use_basis', 'provider use prerequisite is unresolved')}"
        )


def _source_declaration(source, profile, supplied):
    sidecar = source_metadata_path(source)
    metadata = (
        supplied
        if supplied is not None
        else load_json(sidecar, label="terrain source declaration")
        if sidecar.is_file()
        else {}
    )
    if not isinstance(metadata, dict):
        raise ValueError("terrain source declaration must be an object")
    _reject_retired(metadata.get("product_id", profile.profile_id))
    _validate_source_status(metadata)
    if profile.product_id in PRODUCTS:
        required = {
            "product_id": profile.product_id,
            "surface_type": profile.surface_type,
            "vertical_datum": profile.vertical_datum,
            "elevation_unit": "m",
            "native_resolution_m": 30.0,
        }
        if any(metadata.get(key) != value for key, value in required.items()):
            raise ScientificPrerequisiteError(
                "Global terrain product requires a matching source declaration for product, surface model, units, datum and support"
            )
        if not metadata.get("product_version") or not metadata.get("source_record_locator"):
            raise ScientificPrerequisiteError(
                "Global terrain source version and original record locator are required"
            )
    return metadata, sidecar


def _save(path, contract):
    atomic_bytes(contract_path(path), (contract.model_dump_json(indent=2) + "\n").encode("utf8"))
    return contract


def bind_terrain_product(
    source: Path,
    processed: Path,
    *,
    profile: DemProcessingProfile,
    source_metadata: dict | None = None,
    processing_parameters: dict | None = None,
    processing_sources: tuple[Path, ...] = (),
) -> ScientificDatasetContract:
    source, processed = Path(source), Path(processed)
    if source.resolve() == processed.resolve():
        raise ValueError("Canonical terrain publication must preserve the original raster")
    _reject_retired(source.name)
    metadata, sidecar = _source_declaration(source, profile, source_metadata)
    assets = [HashedAsset(name="source_elevation", sha256=sha256_file(source), path=str(source))]
    assets.extend(
        HashedAsset(
            name=f"processing:{index}:{path.name}", sha256=sha256_file(path), path=str(path)
        )
        for index, path in enumerate(processing_sources)
    )
    if sidecar.is_file():
        assets.append(
            HashedAsset(name="source_declaration", sha256=sha256_file(sidecar), path=str(sidecar))
        )
    for index, item in enumerate(metadata.get("related_assets", ())):
        path = Path(item["path"])
        path = path if path.is_absolute() else sidecar.parent / path
        if sha256_file(path) != item["sha256"]:
            raise ValueError(f"terrain related source changed: {path.name}")
        assets.append(
            HashedAsset(
                name=f"related:{index}:{item['role']}", sha256=item["sha256"], path=str(path)
            )
        )
    with rasterio.open(source) as original, rasterio.open(processed) as output:
        if original.crs is None or output.crs is None or original.count != 1 or output.count != 1:
            raise ScientificPrerequisiteError(
                "Terrain requires one elevation band and declared source/output CRS"
            )
        crs = CRS(output.crs)
        if not crs.is_projected or any(
            axis.unit_conversion_factor != 1 for axis in crs.axis_info[:2]
        ):
            raise ScientificPrerequisiteError("Terrain processing grid must use projected metres")
        declared_unit = metadata.get("elevation_unit") or original.units[0]
        if declared_unit and declared_unit not in {"m", "metre", "meter", "metres", "meters"}:
            raise ScientificPrerequisiteError(
                "Terrain adapter requires elevation in metres; convert declared non-metre heights explicitly"
            )
        if (
            profile.product_id in PRODUCTS
            and original.units[0]
            and original.units[0] not in {"m", "metre", "meter", "metres", "meters"}
        ):
            raise ScientificPrerequisiteError(
                "Terrain raster units conflict with its source declaration"
            )
        source_datum = original.tags().get("vertical_datum", original.tags().get("VERTICAL_DATUM"))
        if (
            source_datum
            and profile.vertical_datum != "unknown"
            and _vertical_datum(source_datum) != profile.vertical_datum
        ):
            raise ScientificPrerequisiteError(
                "Terrain source vertical datum conflicts with its product declaration"
            )
        source_grid = {
            "crs": original.crs.to_wkt(),
            "transform": list(original.transform),
            "shape": [original.height, original.width],
            "resolution": list(original.res),
        }
        output_grid = {
            "crs": output.crs.to_wkt(),
            "transform": list(output.transform),
            "shape": [output.height, output.width],
            "resolution": list(output.res),
        }
        scale, offset = float(output.scales[0]), float(output.offsets[0])
        source_scale, source_offset = float(original.scales[0]), float(original.offsets[0])
        if any(key in metadata for key in ("calibration_scale", "calibration_offset")) and (
            metadata.get("calibration_scale"),
            metadata.get("calibration_offset"),
        ) != (source_scale, source_offset):
            raise ScientificPrerequisiteError(
                "Terrain source calibration conflicts with its declared scale and offset"
            )
        if (scale, offset) != (source_scale, source_offset):
            raise ScientificPrerequisiteError(
                "Terrain reprojection changed stored-value calibration without an explicit physical conversion"
            )
        product = {
            "product_id": profile.product_id,
            "product_version": metadata.get("product_version"),
            "surface_type": profile.surface_type,
            "vertical_datum": profile.vertical_datum,
            "native_resolution_m": profile.native_resolution_m,
            "source_metadata": metadata,
            "source_grid": source_grid,
            "processing_grid": output_grid,
            "processing_profile_id": profile.profile_id,
        }
        contract = ScientificDatasetContract(
            family="terrain_elevation",
            representation="raster",
            evidence_kind="model_prediction"
            if profile.surface_type == "estimated_DTM"
            else "derived",
            quantities=(
                QuantityDeclaration(
                    name="elevation",
                    unit="m",
                    source_unit=declared_unit or None,
                    calibration_scale=scale,
                    calibration_offset=offset,
                    calibration_applied=False,
                ),
            ),
            spatial=SpatialDeclaration(
                source_crs=original.crs.to_wkt(),
                processing_crs=output.crs.to_wkt(),
                coordinate_convention="projected easting,northing; raster affine retained",
                horizontal_unit="m",
                vertical_unit="m",
                source_vertical_datum=None
                if profile.vertical_datum == "unknown"
                else profile.vertical_datum,
                processing_vertical_datum=None
                if profile.vertical_datum == "unknown"
                else profile.vertical_datum,
                native_resolution=(profile.native_resolution_m,) * 2
                if profile.native_resolution_m
                else (),
                support_kind="grid",
            ),
            quality=QualityDeclaration(
                validity_fields=("raster_mask", "finite_elevation"),
                support_fields=(
                    "terrain_product.native_resolution_m",
                    "terrain_product.processing_grid",
                ),
                support_status="recorded" if profile.native_resolution_m else "unrecorded",
                decision_qualification="diagnostic_only",
                data_validation="conditional",
                limitations=(
                    profile.source_qualification,
                    "Products retain separate vertical datums and are not averaged. DSM elevations are not surveyed ground; estimated DTM is modelled ground. Native resolution is nominal support, not positional accuracy.",
                    "Source validity is retained; supplied provider masks and uncertainty assets remain separately identified and do not constitute an independently validated error bound.",
                ),
            ),
            original_record_locators=(
                OriginalRecordLocator(
                    table="source_raster",
                    fields=("source_sha256", "band", "row", "column"),
                    basis=str(
                        metadata.get(
                            "source_record_locator",
                            "Source band 1 and zero-based original pixel indices",
                        )
                    ),
                ),
            ),
            acquisition_ids=(f"{profile.product_id}:{assets[0].sha256}",),
            provenance=ScientificProvenance(
                source_id=assets[0].sha256,
                source_components=tuple(assets),
                payloads=(
                    HashedAsset(
                        name="elevation", sha256=sha256_file(processed), path=processed.name
                    ),
                ),
                reader_code=(
                    HashedAsset(name=Path(__file__).name, sha256=sha256_file(Path(__file__))),
                ),
                parameters_json=canonical_parameters(
                    {
                        "terrain_product": product,
                        "resampling": "Source grid reprojected by the established raster adapter; no vertical transformation",
                        "elevation_unit_status": "declared"
                        if declared_unit
                        else "assumed_metres_legacy_generic",
                        **({"processing": processing_parameters} if processing_parameters else {}),
                    }
                ),
            ),
        )
    return _save(processed, contract)


def read_terrain_contract(
    path: Path, *, verify_payload: bool = True
) -> ScientificDatasetContract | None:
    path = Path(path)
    _reject_retired(path.name)
    sidecar = contract_path(path)
    if not sidecar.is_file():
        return None
    contract = ScientificDatasetContract.model_validate_json(sidecar.read_text(encoding="utf8"))
    product = contract.provenance.parameters.get("terrain_product")
    if not isinstance(product, dict):
        raise ScientificPrerequisiteError("Terrain canonical product declaration is missing")
    _reject_retired(product.get("product_id"))
    expected = PRODUCTS.get(product.get("product_id"))
    if expected and (
        (product.get("surface_type"), product.get("vertical_datum")) != expected
        or product.get("native_resolution_m") != 30.0
    ):
        raise ScientificPrerequisiteError("Terrain product scientific identity is inconsistent")
    _validate_source_status(product.get("source_metadata", {}))
    if len(contract.quantities) != 1:
        raise ScientificPrerequisiteError("Terrain payload requires one physical quantity")
    quantity = contract.quantities[0]
    required_units = {
        "elevation": "m",
        "slope_angle": "degree",
        "aspect_angle": "degree",
        "hillshade_intensity": "1",
        "terrain_ruggedness": "m",
        "topographic_position_index": "m",
        "local_relief": "m",
        "terrain_roughness": "m",
        "profile_curvature": "1/m",
        "plan_curvature": "1/m",
        "flow_accumulation": "cell",
    }
    if required_units.get(quantity.name) != quantity.unit:
        raise ScientificPrerequisiteError("Terrain quantity and physical unit disagree")
    if quantity.name == "elevation" and (
        contract.spatial.vertical_unit != "m"
        or contract.spatial.processing_vertical_datum
        != (None if product.get("vertical_datum") == "unknown" else product.get("vertical_datum"))
    ):
        raise ScientificPrerequisiteError(
            "Terrain elevation datum differs from its source declaration"
        )
    if expected and contract.spatial.native_resolution != (30.0, 30.0):
        raise ScientificPrerequisiteError(
            "Terrain native support differs from its declared product"
        )
    with rasterio.open(path) as dataset:
        if (
            dataset.count != 1
            or dataset.crs is None
            or CRS(dataset.crs) != CRS.from_user_input(contract.spatial.processing_crs)
        ):
            raise ScientificPrerequisiteError(
                "Terrain grid differs from its canonical spatial declaration"
            )
        if quantity.name == "elevation":
            grid = product.get("processing_grid", {})
            if grid.get("transform") != list(dataset.transform) or grid.get("shape") != [
                dataset.height,
                dataset.width,
            ]:
                raise ScientificPrerequisiteError(
                    "Terrain grid differs from its recorded processing grid"
                )
            if (quantity.calibration_scale, quantity.calibration_offset) != (
                float(dataset.scales[0]),
                float(dataset.offsets[0]),
            ) or quantity.calibration_applied:
                raise ScientificPrerequisiteError(
                    "Terrain stored-value calibration differs from its raster"
                )
        elif dataset.units[0] and dataset.units[0] != quantity.unit:
            raise ScientificPrerequisiteError("Terrain derivative unit differs from its raster")
    if verify_payload and not any(
        asset.path == path.name and asset.sha256 == sha256_file(path)
        for asset in contract.provenance.payloads
    ):
        raise ValueError("Terrain canonical raster payload changed")
    return contract


def derivative_quantity(key: str) -> str:
    return (
        "hillshade_intensity"
        if key.startswith("hillshade")
        else "local_relief"
        if key.startswith("lrm_")
        else {
            "slope": "slope_angle",
            "aspect": "aspect_angle",
            "tri": "terrain_ruggedness",
            "tpi": "topographic_position_index",
            "roughness": "terrain_roughness",
            "profile_curvature": "profile_curvature",
            "plan_curvature": "plan_curvature",
            "flow": "flow_accumulation",
        }[key]
    )


def bind_terrain_derivative(
    parent: Path, derived: Path, *, quantity: str, method: str
) -> ScientificDatasetContract:
    contract = read_terrain_contract(parent)
    if contract is None:
        raise ScientificPrerequisiteError(
            "Terrain derivatives require a canonical elevation parent"
        )
    with rasterio.open(derived) as dataset:
        if dataset.crs is None or CRS(dataset.crs) != CRS.from_user_input(
            contract.spatial.processing_crs
        ):
            raise ScientificPrerequisiteError(
                "Terrain derivative CRS differs from its elevation parent"
            )
        unit = dataset.units[0] or "1"
        spatial = contract.spatial.model_copy(
            update={
                "processing_crs": dataset.crs.to_wkt(),
                "vertical_unit": None,
                "processing_vertical_datum": None,
            }
        )
    return _save(
        derived,
        contract.model_copy(
            update={
                "family": "terrain_derivative",
                "quantities": (QuantityDeclaration(name=quantity, unit=unit),),
                "spatial": spatial,
                "provenance": contract.provenance.model_copy(
                    update={
                        "payloads": (
                            HashedAsset(
                                name=quantity, path=Path(derived).name, sha256=sha256_file(derived)
                            ),
                        ),
                        "parameters_json": canonical_parameters(
                            {
                                **contract.provenance.parameters,
                                "parent_contract_sha256": contract.fingerprint(),
                                "parent_elevation_sha256": sha256_file(parent),
                                "method": method,
                            }
                        ),
                    }
                ),
            }
        ),
    )
