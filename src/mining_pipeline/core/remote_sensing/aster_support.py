"""Phase and workflow adapter for calibrated, source-bound ASTER support products."""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

import geopandas as gpd
from pyproj import CRS

from mining_pipeline.core import toolchain
from mining_pipeline.core.datasets import normalized_data, scientific_contract
from mining_pipeline.core.datasets.directory_transaction import install_directory
from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
from mining_pipeline.core.datasets.run_artifacts import (
    canonical_relative_path,
    has_symlink_component,
    require_regular_file_under,
)
from mining_pipeline.core.remote_sensing import (
    aster_products,
    aster_spectral,
    gpu,
    satellite_common,
    spectral_contract,
)
from mining_pipeline.core.spatial import raster_writers, vector_io
from mining_pipeline.strict_json import load_json

RECORD = "ASTER_Support_Processing.json"
ADAPTER = "mining_pipeline.core.remote_sensing.aster_support"


def select_products(products=None, *, profile="essentials"):
    return aster_spectral.select_products(products, profile=profile)


@dataclass(frozen=True)
class AsterSupportResult:
    raster_outputs: tuple[Path, ...]
    polygon_file: Path
    record_path: Path
    n_targets: int
    stats_rows: tuple[dict[str, Any], ...]
    metadata: dict[str, Any]
    cache_reused: bool
    consuming_processing_run_id: str | None = None
    fingerprint: str = ""
    generation_sha256: str = ""


def _validate_destination(output: Path) -> None:
    if not output.exists():
        return
    if not output.is_dir():
        raise ValueError("ASTER output is not an owned product directory")
    paths = {path.relative_to(output).as_posix() for path in output.rglob("*") if path.is_file()}
    if not paths:
        return
    try:
        record = require_regular_file_under(
            output, output / RECORD, description="ASTER owner record"
        )
        metadata = load_json(record, label="ASTER owner record")
        if not isinstance(metadata, dict) or metadata.get("adapter") != ADAPTER:
            raise ValueError("missing ASTER adapter identity")
        metadata = cast(dict[str, Any], metadata)
        owned = {RECORD}
        for item in metadata["payloads"]:
            relative = canonical_relative_path(item["path"])
            path = output / relative
            if has_symlink_component(path) or not path.resolve().is_relative_to(output.resolve()):
                raise ValueError("ASTER owned payload escapes its directory")
            if path.exists():
                require_regular_file_under(output, path, description="ASTER owned payload")
            owned.add(relative)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError("ASTER destination is unowned; preserve unrelated files") from exc
    if paths - owned:
        raise ValueError("ASTER destination contains unrelated untracked files")


def _load(
    output: Path, fingerprint: str, *, cache_reused: bool, consuming_run_id: str | None = None
) -> AsterSupportResult:
    record = require_regular_file_under(
        output, output / RECORD, description="ASTER processing record"
    )
    metadata = load_json(record, label="ASTER processing record")
    if not isinstance(metadata, dict):
        raise ValueError("ASTER processing record must be an object")
    metadata = cast(dict[str, Any], metadata)
    if metadata.get("format_version") != "1.0.0" or metadata.get("fingerprint") != fingerprint:
        raise ValueError("ASTER support dependencies changed")
    if metadata.get("adapter") != ADAPTER or metadata.get("generation_sha256") != sha256_value(
        {key: value for key, value in metadata.items() if key != "generation_sha256"}
    ):
        raise ValueError("ASTER processing record integrity changed")
    if sha256_value(metadata["dependencies"]) != fingerprint:
        raise ValueError("ASTER dependency record changed")
    for item in metadata["payloads"]:
        path = require_regular_file_under(
            output, output / item["path"], description="ASTER support payload"
        )
        if sha256_file(path) != item["sha256"]:
            raise ValueError("ASTER support payload changed")
    if "canonical_source_manifest" not in metadata["scene"]:
        raise ValueError(
            "Legacy ASTER products require regeneration through the canonical spectral adapter"
        )
    aster_spectral.verify_scientific_contracts(output, metadata["scene"])
    return AsterSupportResult(
        tuple(output / item["path"] for item in metadata["products"]),
        output / metadata["polygon_path"],
        record,
        metadata["polygons"],
        tuple(metadata["scene"]["statistics"]),
        metadata,
        cache_reused,
        consuming_run_id,
        fingerprint=fingerprint,
        generation_sha256=metadata["generation_sha256"],
    )


def verify_result(result: AsterSupportResult) -> AsterSupportResult:
    """Verify native products against the generation captured by their producer."""
    if not result.fingerprint or not result.generation_sha256:
        raise ValueError("ASTER producer descriptor lacks a captured generation")
    loaded = _load(
        result.record_path.parent,
        result.fingerprint,
        cache_reused=result.cache_reused,
        consuming_run_id=result.consuming_processing_run_id,
    )
    if loaded.generation_sha256 != result.generation_sha256 or loaded.metadata != result.metadata:
        raise ValueError("ASTER processing record changed after production")
    if (
        loaded.record_path != result.record_path
        or loaded.polygon_file != result.polygon_file
        or loaded.raster_outputs != result.raster_outputs
    ):
        raise ValueError("ASTER producer product paths changed")
    return loaded


def process_configured_scene(
    source, output, aoi, *, configuration, source_run_id: str, processing_run_id: str
) -> AsterSupportResult:
    """Resolve the typed project options at the existing source-bound adapter boundary."""
    from mining_pipeline.config import AsterProcessingConfig

    settings = getattr(configuration, "aster_processing", AsterProcessingConfig())
    return process_support_scene(
        source,
        output,
        aoi,
        target_epsg=configuration.target_epsg,
        data_prefix=configuration.data_prefix,
        source_run_id=source_run_id,
        processing_run_id=processing_run_id,
        **settings.model_dump(),
    )


def process_support_scene(
    source: Path,
    output: Path,
    aoi: gpd.GeoDataFrame,
    *,
    target_epsg: int,
    data_prefix: str,
    source_run_id: str,
    processing_run_id: str,
    percentile: float = 95.0,
    min_area_m2: float = 20000.0,
    corrected_products: tuple[dict[str, Any], ...] = (),
    spectral_backend: str = "auto",
    gpu_memory_budget_bytes: int = 64 * 1024**2,
    gpu_device_ordinal: int = 0,
    products=None,
) -> AsterSupportResult:
    """Reuse the calibrated native-telescope method and install its verified outputs together."""
    if has_symlink_component(Path(output)):
        raise ValueError("ASTER output directory cannot use a symlink")
    source, output = Path(source).resolve(), Path(output).resolve()
    input_paths = (
        source,
        *(
            Path(band["path"]).resolve()
            for product in corrected_products
            for band in product["bands"].values()
        ),
        *(
            Path(product["valid_mask"]).resolve()
            for product in corrected_products
            if product.get("valid_mask")
        ),
    )
    if any(path.is_relative_to(output) for path in input_paths):
        raise ValueError("ASTER output directory contains a raw input")
    _validate_destination(output)
    if aoi is None or aoi.crs is None:
        raise ValueError("ASTER analysis boundary must declare a CRS")
    target = CRS.from_epsg(target_epsg)
    if not target.is_projected or any(
        axis.unit_conversion_factor != 1.0 for axis in target.axis_info[:2]
    ):
        raise ValueError("ASTER analysis CRS must use projected metres")
    if not source_run_id.strip() or not processing_run_id.strip() or not data_prefix.strip():
        raise ValueError("ASTER processing requires source, run and product identities")
    if Path(data_prefix).name != data_prefix or any(
        character in data_prefix for character in "/\\:"
    ):
        raise ValueError("ASTER data prefix must be one path component")
    projected = aoi.to_crs(target)
    if projected.empty or projected.geometry.isna().any() or not projected.geometry.is_valid.all():
        raise ValueError("ASTER analysis boundary is empty or invalid")
    geometry = projected.geometry.union_all()
    if geometry.is_empty or geometry.area <= 0:
        raise ValueError("ASTER analysis boundary requires positive polygon area")
    source_hash = sha256_file(source)
    corrected_files = []
    for product in corrected_products:
        paths = [Path(band["path"]) for band in product["bands"].values()]
        if product.get("valid_mask"):
            paths.append(Path(product["valid_mask"]))
        corrected_files.extend(
            {"path": str(path.resolve()), "sha256": sha256_file(path)} for path in paths
        )
    executables = tuple(
        path for path in (toolchain.find_gdalinfo(), toolchain.find_gdalwarp()) if path is not None
    )
    dependencies = {
        "requested_products": list(products) if products is not None else None,
        "source_sha256": source_hash,
        "source_run_id": source_run_id,
        "source_bytes": source.stat().st_size,
        "analysis_boundary_wkb": geometry.normalize().wkb_hex,
        "target_epsg": target_epsg,
        "data_prefix": data_prefix,
        "percentile": percentile,
        "min_area_m2": min_area_m2,
        "corrected_products": corrected_products,
        "corrected_files": corrected_files,
        "spectral_backend": spectral_backend,
        "gpu_memory_budget_bytes": gpu_memory_budget_bytes,
        "gpu_device_ordinal": gpu_device_ordinal,
        "execution_policy": gpu.execution_policy(
            spectral_backend, device_ordinal=gpu_device_ordinal
        ),
        "software": {
            package: version(package) for package in ("numpy", "rasterio", "geopandas", "pyproj")
        },
        "reader_code": {
            Path(module.__file__).name: sha256_file(Path(module.__file__))
            for module in (
                aster_spectral,
                aster_products,
                raster_writers,
                vector_io,
                normalized_data,
                scientific_contract,
                gpu,
                satellite_common,
                spectral_contract,
            )
        },
        "adapter_code_sha256": sha256_file(Path(__file__)),
        "executables": [{"path": str(path), "sha256": sha256_file(path)} for path in executables],
    }
    dependencies = json.loads(json.dumps(dependencies, allow_nan=False))
    fingerprint = sha256_value(dependencies)
    if (output / RECORD).is_file():
        try:
            return _load(output, fingerprint, cache_reused=True, consuming_run_id=processing_run_id)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="aster-support-", dir=output.parent) as temporary:
        staging = Path(temporary) / "products"
        staging.mkdir()
        products, polygons, scene = aster_spectral.process_scene(
            source,
            staging,
            geometry,
            epsg=target_epsg,
            percentile=percentile,
            min_area_m2=min_area_m2,
            corrected_products=corrected_products,
            spectral_backend=spectral_backend,
            gpu_memory_budget_bytes=gpu_memory_budget_bytes,
            gpu_device_ordinal=gpu_device_ordinal,
            products=products,
        )
        polygon_path = (
            staging
            / f"{data_prefix}_ASTER_High_Alteration_Support_Polygons_EPSG{target_epsg}_v01.gpkg"
        )
        vector_io.write_layer(polygons, polygon_path, layer="aster_high_alteration_support")
        portable_products = []
        for item in products:
            path = require_regular_file_under(
                staging, Path(item["path"]), description="ASTER calibrated raster"
            )
            portable_products.append(dict(item, path=path.relative_to(staging).as_posix()))
        payloads = [
            {"path": path.relative_to(staging).as_posix(), "sha256": sha256_file(path)}
            for path in sorted(staging.rglob("*"))
            if path.is_file()
        ]
        if sha256_file(source) != source_hash or any(
            sha256_file(Path(item["path"])) != item["sha256"] for item in corrected_files
        ):
            raise ValueError("ASTER inputs changed during processing")
        metadata = {
            "format_version": "1.0.0",
            "adapter": ADAPTER,
            "fingerprint": fingerprint,
            "source": str(source),
            "source_run_id": source_run_id,
            "processing_run_id": processing_run_id,
            "dependencies": dependencies,
            "scene": scene,
            "products": portable_products,
            "payloads": payloads,
            "polygon_path": polygon_path.name,
            "polygons": len(polygons),
            "scientific_use": "support-evidence-only",
            "limitation": "Calibrated spectral hypotheses with heuristic screening; no field mineral identification, ore, grade or independent evidence probabilities",
        }
        metadata = json.loads(json.dumps(metadata, allow_nan=False))
        metadata["generation_sha256"] = sha256_value(metadata)
        (staging / RECORD).write_text(
            json.dumps(metadata, indent=2, allow_nan=False), encoding="utf-8"
        )
        install_directory(
            staging,
            output,
            lambda directory: _load(directory, fingerprint, cache_reused=False),
            validate_destination=_validate_destination,
        )
    return _load(output, fingerprint, cache_reused=False, consuming_run_id=processing_run_id)
