"""Deliver georeferenced photogrammetry previews without reading their masters."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from pathlib import Path

from mining_pipeline.core.spatial import raster_writers, vrt_mosaic
from mining_pipeline.core.terrain import drone_survey
from mining_pipeline.products import qgis_project


def verify_preview_copy(source: Path, destination: Path) -> int:
    import numpy as np
    import rasterio

    valid_pixels = 0
    with rasterio.open(source) as original, rasterio.open(destination) as delivered:
        if (
            original.crs != delivered.crs
            or original.transform != delivered.transform
            or original.shape != delivered.shape
        ):
            raise drone_survey.Phase05DataError("preview compression changed the source grid")
        for _, window in delivered.block_windows(1):
            expected = original.dataset_mask(window=window)
            actual = delivered.dataset_mask(window=window)
            if not np.array_equal(expected, actual):
                raise drone_survey.Phase05DataError("preview compression changed the validity mask")
            valid_pixels += int(np.count_nonzero(actual))
    if valid_pixels == 0:
        raise drone_survey.Phase05DataError("compressed preview has no valid coverage")
    return valid_pixels


def inspect_sources(
    sources: Mapping[str, Path], *, target_epsg: int
) -> dict[str, drone_survey.RasterMetadata]:
    import rasterio

    if not sources:
        raise drone_survey.Phase05DataError("no photogrammetry previews configured")
    inspected = {}
    for name, path in sources.items():
        if not path.is_file():
            raise drone_survey.Phase05DataError(f"configured ortho preview is missing: {path}")
        asset = drone_survey.inspect_raster(path, path.parent)
        if asset.open_status != "pass" or asset.epsg != target_epsg:
            raise drone_survey.Phase05DataError(
                f"ortho preview must open in EPSG:{target_epsg}: {path}: "
                f"{asset.error or asset.epsg}"
            )
        with rasterio.open(path) as dataset:
            if (
                dataset.driver != "GTiff"
                or dataset.count not in (3, 4)
                or any(dtype != "uint8" for dtype in dataset.dtypes)
            ):
                raise drone_survey.Phase05DataError(
                    f"preview must be an RGB(A) byte GeoTIFF: {path}"
                )
            if not any(
                dataset.dataset_mask(window=window).any() for _, window in dataset.block_windows(1)
            ):
                raise drone_survey.Phase05DataError(f"ortho preview has no valid coverage: {path}")
        inspected[name] = asset
    return inspected


def write_products(
    sources: Mapping[str, Path],
    destinations: Mapping[str, Path],
    inventory_path: Path,
    *,
    target_epsg: int,
    compress: str = "JPEG",
    quality: int = 90,
) -> dict[str, drone_survey.MosaicResult]:
    """Keep each camera's grid and footprint; the first source is the primary context layer."""
    import rasterio

    inspected = inspect_sources(sources, target_epsg=target_epsg)
    if set(sources) != set(destinations):
        raise ValueError("every preview needs exactly one output destination")
    source_paths = {path.resolve() for path in sources.values()}
    output_paths = [*(path.resolve() for path in destinations.values()), inventory_path.resolve()]
    if source_paths.intersection(output_paths) or len(set(output_paths)) != len(output_paths):
        raise ValueError("preview destinations must be distinct from each other and the sources")
    products = {}
    records = []
    for name, asset in inspected.items():
        destination = destinations[name]
        with asset.path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        with rasterio.open(asset.path) as dataset:
            tags = dataset.tags()
        raster_writers.write_cog(
            asset.path,
            destination,
            compress=compress,
            quality=quality if compress == "JPEG" else None,
            overview_resampling="AVERAGE",
        )
        result = drone_survey.inspect_raster(destination, destination.parent)
        if result.open_status != "pass" or result.epsg != target_epsg:
            raise drone_survey.Phase05DataError(f"unusable preview output: {destination}")
        valid_pixels = verify_preview_copy(asset.path, destination)
        products[name] = drone_survey.MosaicResult(
            raster=result,
            source_count=1,
            source_resolution_m=asset.x_resolution,
            output_resolution_m=result.x_resolution,
            resampled=False,
        )
        records.append(
            {
                "name": name,
                "source": str(asset.path),
                "source_sha256": digest,
                "source_bytes": asset.size_bytes,
                "source_tags": tags,
                "output": destination.name,
                "output_bytes": result.size_bytes,
                "resolution_m": [result.x_resolution, result.y_resolution],
                "bounds": result.bounds,
                "width": result.width,
                "height": result.height,
                "valid_pixels": valid_pixels,
                "grid_and_mask_verified": True,
            }
        )
    inventory_path.parent.mkdir(parents=True, exist_ok=True)
    inventory_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "source_kind": "photogrammetry_preview",
                "compression": compress,
                "quality": quality if compress == "JPEG" else None,
                "limitations": [
                    "Viewing products at the producer preview resolution; not master imagery.",
                    "Preview destriping can alter linear features; terrain interpretations use the DTM.",
                    "Each source retains its own footprint; partial coverage is not a full survey.",
                ],
                "sources": records,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return products


def qgis_layers(
    products: Mapping[str, drone_survey.MosaicResult],
    project_directory: Path,
    *,
    visible: bool = True,
) -> list[qgis_project.QgzLayer]:
    return [
        qgis_project.QgzLayer(
            f"{name} photogrammetry preview ({product.output_resolution_m:g} m)",
            Path(os.path.relpath(product.raster.path, project_directory)).as_posix(),
            "Raster",
            provider="gdal",
            group="Imagery previews",
            visible=visible,
            raster_style=qgis_project.rgb_style(),
        )
        for name, product in reversed(list(products.items()))
    ]


def write_package(
    sources: Mapping[str, Path],
    destination: Path,
    *,
    target_epsg: int,
    prefix: str,
    compress: str = "JPEG",
    quality: int = 90,
) -> tuple[Path, ...]:
    """Run the Phase 05 imagery operation independently of LiDAR acquisition."""
    destinations = {
        name: destination / f"{prefix}_Drone_Orthomosaic_{name}_EPSG{target_epsg}_v01.tif"
        for name in sources
    }
    inventory = destination / f"{prefix}_Drone_Preview_Sources.json"
    products = write_products(
        sources,
        destinations,
        inventory,
        target_epsg=target_epsg,
        compress=compress,
        quality=quality,
    )
    outputs = [inventory]
    for product in products.values():
        path = product.raster.path
        vrt = path.with_suffix(".vrt")
        vrt_mosaic.build_vrt_mosaic((path,), vrt)
        outputs.extend((path, vrt))
    project = destination / f"{prefix}_Drone_Previews.qgz"
    primary = next(iter(products.values())).raster
    qgis_project.write_layered_qgz(
        project,
        epsg=target_epsg,
        title=f"{prefix} Phase 05 imagery previews",
        layers=qgis_layers(products, destination),
        initial_extent=qgis_project.QgzExtent(*primary.bounds),
    )
    return (*outputs, project)
