"""Declared small terrain products exercising actual canonical publication."""

from pathlib import Path

import numpy as np
from rasterio.transform import from_origin

from mining_pipeline.core.methodology import DemProcessingProfile
from mining_pipeline.core.terrain.global_dem import bind_terrain_derivative, bind_terrain_product
from tests.helpers.rasters import write_raster


def terrain_products(directory: Path, *, product_id="COPERNICUS_GLO30", prefix="current"):
    directory.mkdir(parents=True, exist_ok=True)
    datum = "EGM96" if product_id == "ALOS_AW3D30" else "EGM2008"
    surface = "estimated_DTM" if product_id == "GEDTM30" else "DSM"
    source = directory / f"{prefix}_source.tif"
    elevation = directory / f"{prefix}_height.tif"
    slope = directory / f"{prefix}_angle.tif"
    hillshade = directory / f"{prefix}_shade.tif"
    for path, values, unit in (
        (source, np.arange(16).reshape(4, 4) + 1200, "m"),
        (elevation, np.arange(16).reshape(4, 4) + 1200, "m"),
        (slope, np.full((4, 4), 12), "degree"),
        (hillshade, np.full((4, 4), 110), "1"),
    ):
        write_raster(
            path,
            values.astype("float32"),
            crs=32647,
            transform=from_origin(300000, 5100000, 30, 30),
            units=unit,
        )
    profile = DemProcessingProfile(
        profile_id=f"{prefix}-support-v1",
        product_id=product_id,
        surface_type=surface,
        native_resolution_m=30,
        nominal_resolution_m=30,
        vertical_datum=datum,
        clip_buffer_m=1000,
        raster_derivatives=True,
        vector_hydrology=False,
        sink_treatment="not-applied",
        rationale="Constructed declared product fixture",
    )
    bind_terrain_product(
        source,
        elevation,
        profile=profile,
        source_metadata={
            "product_id": product_id,
            "surface_type": surface,
            "vertical_datum": datum,
            "elevation_unit": "m",
            "native_resolution_m": 30.0,
            "product_version": "synthetic-1",
            "source_record_locator": "original band1,row,column",
        },
    )
    bind_terrain_derivative(
        elevation, slope, quantity="slope_angle", method="synthetic12degree slope"
    )
    bind_terrain_derivative(
        elevation,
        hillshade,
        quantity="hillshade_intensity",
        method="synthetic315degree illumination",
    )
    return elevation, slope, hillshade
