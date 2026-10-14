"""Measure usable spectral coverage inside a declared area, independently of scene cloud totals."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import rasterio
from rasterio.errors import WindowError
from rasterio.features import geometry_mask, geometry_window
from rasterio.windows import Window

from mining_pipeline.core.remote_sensing.satellite_common import verify_product, windows
from mining_pipeline.core.remote_sensing.spectral_contract import read_spectral_processing


def area_coverage(products: list[dict], boundary) -> list[dict]:
    if boundary.crs is None or boundary.empty:
        raise ValueError("coverage area must declare a CRS and contain a geometry")
    rows = []
    for record in products:
        contract = verify_product(record)
        spectral = read_spectral_processing(contract)
        screened = any(
            stage.name == "quality_mask" and stage.status in {"applied", "provider_applied"}
            for stage in spectral.stages
        )
        analytical = spectral.output_quantity not in {"quality_flags", "display_rgb"}
        with rasterio.open(Path(record["path"])) as source:
            geometries = list(boundary.to_crs(source.crs).geometry)
            valid = 0
            observed = 0
            denominator = 0
            if (
                spectral.output_quantity in {"surface_reflectance", "reflectance_uncertainty"}
                and len(spectral.bands) == source.count
            ):
                indexes = [
                    i
                    for i, band in enumerate(spectral.bands, 1)
                    if band.role == "science" and not band.bad_band
                ]
            else:
                indexes = list(range(1, source.count + 1))
            try:
                area = geometry_window(source, geometries)
            except WindowError:
                area = None
            if area is not None:
                for local in windows(int(area.width), int(area.height)):
                    window = Window.from_slices(
                        (area.row_off + local.row_off, area.row_off + local.row_off + local.height),
                        (area.col_off + local.col_off, area.col_off + local.col_off + local.width),
                    )
                    inside = geometry_mask(
                        geometries,
                        (int(window.height), int(window.width)),
                        source.window_transform(window),
                        invert=True,
                    )
                    if not inside.any():
                        continue
                    denominator += int(inside.sum())
                    if not indexes:
                        continue
                    values = source.read(indexes=indexes, window=window, masked=True)
                    usable = ~np.ma.getmaskarray(values) & np.isfinite(values.data)
                    valid += int((inside & usable.all(axis=0)).sum())
                    observed += int((inside & usable.any(axis=0)).sum())
        rows.append(
            {
                "scene_id": record.get("scene_id"),
                "product": record["name"],
                "quantity": record["quantity"],
                "area_pixels_in_raster_extent": denominator,
                "quality_screening_applied": screened,
                "valid_all_declared_good_bands": valid,
                "valid_any_declared_good_band": observed,
                "usable_all_declared_good_bands": valid if screened and analytical else None,
                "usable_any_declared_good_band": observed if screened and analytical else None,
                "usable_fraction_of_overlap": valid / denominator
                if denominator and screened and analytical
                else None,
                "basis": "Pixel-centre AOI intersection and finite unmasked values; globally bad bands excluded. Fraction covers the raster/AOI overlap, not parts of the AOI outside this raster. A spectral feature can require additional bands or screening.",
            }
        )
    return rows
