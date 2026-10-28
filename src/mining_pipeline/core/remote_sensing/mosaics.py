"""Explicit first-valid composites of compatible, verified satellite evidence products."""

from __future__ import annotations

import math
import re
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import rasterio
from pyproj import CRS
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds

from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
from mining_pipeline.core.datasets.scientific_contract import (
    HashedAsset,
    QuantityDeclaration,
    ScientificProvenance,
    SoftwareVersion,
    canonical_parameters,
)
from mining_pipeline.core.remote_sensing.satellite_common import resolve_path, verify_product
from mining_pipeline.core.remote_sensing.spectral_contract import (
    SpectralStage,
    bind_spectral_processing,
    read_spectral_processing,
)
from mining_pipeline.core.spatial.raster_writers import merge_rasters, warp_source, write_cog


def _product_family(contract, spectral):
    if contract.family != "landsat_collection2_l2":
        return spectral.source_product
    match = re.fullmatch(
        r"(LC0[89])_(L2(?:SP|SR))_\d{6}_\d{8}_\d{8}_(02)_(T[12])", spectral.source_product
    )
    if match is None:
        raise ValueError("Landsat mosaic source lacks a recognized Collection 2 Level-2 identity")
    # Path/row and acquisition/processing dates identify scenes, not distinct measurands.
    # Keep the spacecraft, processing level, collection and geometric quality tier separate.
    return "_".join(match.groups())


def _compatible(contracts):
    processing = [read_spectral_processing(contract) for contract in contracts]
    signatures = []
    for contract, spectral in zip(contracts, processing, strict=True):
        if len(contract.quantities) != 1:
            raise ValueError("satellite mosaics require one explicit physical quantity")
        stages = {stage.name: stage.status for stage in spectral.stages}
        if spectral.output_quantity not in {"quality_flags", "observation_count"} and any(
            stages.get(name) not in {"applied", "provider_applied"}
            for name in ("calibration", "quality_mask")
        ):
            raise ValueError(
                "mosaic science inputs require established calibration and quality screening"
            )
        signature = {
            "sensor": spectral.sensor,
            "product": _product_family(contract, spectral),
            "version": spectral.processing_version,
            "quantity": spectral.output_quantity,
            "unit": contract.quantities[0].unit,
            "formula": spectral.formula,
            "method": spectral.method,
            "bands": [
                {
                    key: value
                    for key, value in band.model_dump(mode="json").items()
                    if key
                    not in {
                        "source_asset_sha256",
                        "source_record_locator",
                        "source_resolution_m",
                        "source_resolution_basis",
                    }
                }
                for band in spectral.bands
            ],
            "calibration": contract.provenance.parameters.get("calibration"),
            "quantity_calibration": {
                key: getattr(contract.quantities[0], key)
                for key in (
                    "source_unit",
                    "calibration_scale",
                    "calibration_offset",
                    "calibration_applied",
                )
            },
            "category_schema": contract.provenance.parameters.get("category_schema"),
            "class_legend": contract.provenance.parameters.get("class_legend"),
            "evidence_role": contract.provenance.parameters.get("evidence_role"),
        }
        if spectral.output_quantity == "mineral_identification" and not (
            signature["category_schema"] or signature["class_legend"]
        ):
            raise ValueError("mineral-category mosaics require a verified common provider taxonomy")
        signatures.append(signature)
    if any(value != signatures[0] for value in signatures[1:]):
        raise ValueError(
            "mosaic inputs differ in sensor, product, physical quantity, bands, calibration or formula"
        )
    return processing


def _grid(readers, definition):
    crs = CRS.from_user_input(definition["target_crs"])
    if not crs.is_projected or any(axis.unit_conversion_factor != 1 for axis in crs.axis_info[:2]):
        raise ValueError("mosaic target_crs must be projected in metres for resolution_m")
    resolution = float(definition["resolution_m"])
    if not math.isfinite(resolution) or resolution <= 0:
        raise ValueError("mosaic resolution_m must be finite and positive")
    if definition.get("bounds") is not None:
        bounds = tuple(map(float, definition["bounds"]))
    else:
        footprints = [
            transform_bounds(reader.crs, crs, *reader.bounds, densify_pts=21) for reader in readers
        ]
        bounds = (
            min(b[0] for b in footprints),
            min(b[1] for b in footprints),
            max(b[2] for b in footprints),
            max(b[3] for b in footprints),
        )
    if (
        len(bounds) != 4
        or not all(math.isfinite(value) for value in bounds)
        or bounds[0] >= bounds[2]
        or bounds[1] >= bounds[3]
    ):
        raise ValueError("mosaic bounds must be increasing finite target-CRS coordinates")
    left, bottom, right, top = bounds
    return (
        crs,
        from_origin(left, top, resolution, resolution),
        math.ceil((right - left) / resolution),
        math.ceil((top - bottom) / resolution),
    )


def _pixels_supplied(warped, height: int, rows: int = 512) -> list[int]:
    """How many output pixels each input supplies under first_valid, in the declared order.

    An input whose every pixel is masked, or covered by an earlier input, supplies none: it is
    present in the run but adds no observation to the mosaic.
    """

    from rasterio.windows import Window

    counts = [0] * len(warped)
    for start in range(0, height, rows):
        window = Window.from_slices((start, min(start + rows, height)), (0, warped[0].width))
        filled = None
        for k, source in enumerate(warped):
            valid = np.isfinite(source.read(1, window=window))
            new = valid if filled is None else valid & ~filled
            counts[k] += int(new.sum())
            filled = valid if filled is None else filled | valid
    return counts


def _contract(path, selected, contracts, processing, definition, supplied):
    first = contracts[0]
    spectral = processing[0]
    qualification = (
        "First valid pixel in the declared input order; acquisitions are a temporal composite, "
        "not a single-date observation or an average. This replaces its parent representation "
        "and supplies no additional independent evidence vote. Output spacing does not improve "
        "native support. Parent uncertainty rasters remain in their original grids; no mosaic "
        "uncertainty or improved confidence is inferred."
    )
    limitations = tuple(
        dict.fromkeys(
            [*(item for record in processing for item in record.limitations), qualification]
        )
    )
    bands = {}
    for record in processing:
        for band in record.bands:
            bands[(band.source_asset_sha256, band.source_record_locator, band.band_id)] = band
    stages = tuple(stage for stage in spectral.stages if stage.name != "alignment") + (
        SpectralStage(
            name="alignment",
            status="applied",
            basis=f"First-valid mosaic; {definition.get('resampling', 'nearest')} resampling; {definition['basis']}",
        ),
    )
    spectral = spectral.model_copy(
        update={
            "bands": tuple(bands.values()),
            "stages": stages,
            "acquisition_time": None,
            "method": f"First-valid temporal mosaic of {spectral.method}",
            "limitations": limitations,
        }
    )
    identities = {}
    for contract in contracts:
        for asset in contract.provenance.source_components:
            identities[(asset.sha256, asset.path)] = asset
    for record in selected:
        for field, digest in (("path", "sha256"), ("contract", "contract_sha256")):
            identities[(record[digest], record[field])] = HashedAsset(
                name=field, path=record[field], sha256=record[digest]
            )
    sources = tuple(
        HashedAsset(name=f"source-{index:04}", path=asset.path, sha256=asset.sha256)
        for index, asset in enumerate(identities.values())
    )
    with rasterio.open(path) as raster:
        grid = {
            "crs": raster.crs.to_wkt(),
            "transform": list(raster.transform)[:6],
            "width": raster.width,
            "height": raster.height,
            "count": raster.count,
        }
    support = max(
        float(definition["resolution_m"]),
        *(value for contract in contracts for value in contract.spatial.native_resolution),
    )
    parents = [
        {
            "scene_id": record["scene_id"],
            "name": record["name"],
            "sha256": record["sha256"],
            "contract_sha256": record["contract_sha256"],
            "acquisition_time": value.acquisition_time,
            "source_product": value.source_product,
            "pixels_supplied": count,
        }
        for record, value, count in zip(selected, processing, supplied, strict=True)
    ]
    parameters = {
        "grid": grid,
        "evidence_role": selected[0]["evidence_role"],
        "mosaic": definition,
        "parent_products": parents,
        "combination_rule": "alternative_representation_not_independent_evidence",
        "category_schema": first.provenance.parameters.get("category_schema"),
        "class_legend": first.provenance.parameters.get("class_legend"),
        "quality_mask_status": "applied",
        "calibration": first.provenance.parameters.get("calibration"),
    }
    result = first.model_copy(
        update={
            "evidence_kind": "derived",
            "quantities": (
                QuantityDeclaration(name=definition["id"], unit=first.quantities[0].unit),
            ),
            "spatial": first.spatial.model_copy(
                update={
                    "source_crs": None,
                    "processing_crs": grid["crs"],
                    "horizontal_unit": "metre",
                    "native_resolution": (support, support),
                }
            ),
            "quality": first.quality.model_copy(
                update={"limitations": limitations, "decision_qualification": "diagnostic_only"}
            ),
            "acquisition_ids": tuple(
                dict.fromkeys(value for contract in contracts for value in contract.acquisition_ids)
            ),
            "provenance": ScientificProvenance(
                source_id=sha256_value({asset.name: asset.sha256 for asset in sources}),
                source_components=sources,
                payloads=(HashedAsset(name=path.name, path=path.name, sha256=sha256_file(path)),),
                reader_code=(
                    HashedAsset(name=Path(__file__).name, sha256=sha256_file(Path(__file__))),
                ),
                software=(SoftwareVersion(name="rasterio", version=rasterio.__version__),),
                parameters_json=canonical_parameters(parameters),
            ),
        }
    )
    result = bind_spectral_processing(result, spectral)
    sidecar = path.with_suffix(".contract.json")
    sidecar.write_text(result.model_dump_json(indent=2), encoding="utf8")
    return {
        "path": str(path),
        "contract": str(sidecar),
        "sha256": sha256_file(path),
        "contract_sha256": sha256_file(sidecar),
        "name": definition["id"],
        "sensor": spectral.sensor,
        "scene_id": f"mosaic:{definition['id']}",
        "quantity": spectral.output_quantity,
        "evidence_role": selected[0]["evidence_role"],
        "parent_products": parents,
        "combination_rule": "alternative_representation_not_independent_evidence",
        "qualification": qualification,
    }


def build_mosaics(
    products: list[dict], definitions: list[dict], output_dir: Path, *, base: Path
) -> list[dict]:
    """Merge only explicitly selected compatible products, retaining their declared priority."""
    indexed = {}
    for item in products:
        key = item["scene_id"], item["name"]
        if key in indexed:
            raise ValueError("satellite product scene_id/name is ambiguous")
        indexed[key] = {
            **item,
            "path": str(resolve_path(item["path"], base=base)),
            "contract": str(resolve_path(item["contract"], base=base)),
        }
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for definition in definitions:
        identifier = definition.get("id", "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", identifier):
            raise ValueError("mosaic id must be a safe nonempty identifier")
        if (
            definition.get("method") != "first_valid"
            or not str(definition.get("basis", "")).strip()
        ):
            raise ValueError("mosaics require explicit first_valid method and a priority basis")
        keys = [(item["scene_id"], item["name"]) for item in definition["inputs"]]
        if not keys or len(set(keys)) != len(keys):
            raise ValueError("mosaic inputs must be a nonempty unique ordered selection")
        if any(key not in indexed for key in keys):
            raise ValueError("mosaic selection names an unavailable product")
        selected = [indexed[key] for key in keys]
        contracts = [verify_product(record) for record in selected]
        processing = _compatible(contracts)
        categorical = processing[0].output_quantity in {
            "quality_flags",
            "mineral_identification",
            "observation_count",
        }
        resampling = definition.get("resampling", "nearest")
        if resampling not in {"nearest", "bilinear"} or categorical and resampling != "nearest":
            raise ValueError(
                "categorical mosaics require nearest resampling; continuous mosaics allow nearest or bilinear"
            )
        path = output_dir / f"{identifier}.tif"
        if path.exists() or path.with_suffix(".contract.json").exists():
            raise ValueError("mosaic output exists; use a new id or directory")
        with TemporaryDirectory(dir=output_dir) as scratch, ExitStack() as stack:
            readers = [stack.enter_context(rasterio.open(record["path"])) for record in selected]
            if any(
                reader.count != 1 or reader.scales != (1.0,) or reader.offsets != (0.0,)
                for reader in readers
            ):
                raise ValueError("mosaics require normalized single-band physical rasters")
            crs, transform, width, height = _grid(readers, definition)
            warped = [
                stack.enter_context(
                    WarpedVRT(
                        stack.enter_context(warp_source(reader)),
                        crs=crs,
                        transform=transform,
                        width=width,
                        height=height,
                        resampling=getattr(Resampling, resampling),
                        dtype="float64",
                        nodata=float("nan"),
                        warp_mem_limit=64,
                    )
                )
                for reader in readers
            ]
            supplied = _pixels_supplied(warped, height)
            merged = Path(scratch) / "mosaic.tif"
            merge_rasters(
                warped,
                merged,
                mem_limit=64,
                dst_kwds={
                    "driver": "GTiff",
                    "tiled": True,
                    "blockxsize": 256,
                    "blockysize": 256,
                    "compress": "DEFLATE",
                },
            )
            write_cog(merged, path, compress="DEFLATE", num_threads="2")
        for record in selected:
            verify_product(record)
        result = _contract(path, selected, contracts, processing, definition, supplied)
        verify_product(result)
        results.append(result)
    return results
