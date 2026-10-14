"""Canonical spectral fixtures shared by evidence and phase integration tests."""

from __future__ import annotations

import numpy as np
from rasterio.transform import from_origin

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.scientific_contract import UncertaintyDeclaration
from mining_pipeline.core.remote_sensing.satellite_common import publish_product
from mining_pipeline.core.remote_sensing.spectral_contract import (
    SpectralBand,
    SpectralProcessing,
    SpectralStage,
)
from tests.helpers.rasters import write_raster


def spectral_feature(
    root,
    *,
    epsg=32649,
    screened=True,
    quantity="spectral_index",
    values=None,
    uncertainty_values=None,
    unit="1",
):
    root.mkdir(parents=True, exist_ok=True)
    values = np.array([[0.8, -9999], [0.2, 0.9]], dtype="float32") if values is None else values
    source = root / "raw.tif"
    raster = root / "feature.tif"
    write_raster(
        source,
        values=values,
        indexes=1,
        count=1,
        width=values.shape[1],
        height=values.shape[0],
        crs=f"EPSG:{epsg}",
        transform=from_origin(0, 100, 50, 50),
        dtype="float32",
        nodata=-9999,
    )
    raster.write_bytes(source.read_bytes())
    processing = SpectralProcessing(
        sensor="Test",
        source_product="Calibrated test feature",
        output_quantity=quantity,
        bands=(
            SpectralBand(
                band_id="B1",
                region="SWIR",
                radiometric_quantity="surface_reflectance",
                source_asset_sha256=sha256_file(source),
                source_record_locator="band=1",
                native_resolution_m=50.0,
            ),
        ),
        stages=(
            SpectralStage(
                name="calibration", status="applied", basis="Identity-scaled physical fixture"
            ),
            SpectralStage(
                name="quality_mask",
                status="applied" if screened else "not_applied",
                basis="Explicit synthetic valid-pixel mask",
            ),
        ),
        method="Synthetic analytical feature",
        limitations=("Not a mineral identification",),
    )
    uncertainty = None
    companions = ()
    if uncertainty_values is not None:
        uncertainty_path = root / "uncertainty.tif"
        write_raster(
            uncertainty_path,
            values=np.asarray(uncertainty_values, dtype="float32"),
            indexes=1,
            count=1,
            width=values.shape[1],
            height=values.shape[0],
            crs=f"EPSG:{epsg}",
            transform=from_origin(0, 100, 50, 50),
            dtype="float32",
            nodata=-9999,
        )
        uncertainty = UncertaintyDeclaration(
            kind="standard_deviation",
            unit=unit,
            field=uncertainty_path.name,
            basis="Declared test standard deviation",
        )
        companions = (uncertainty_path,)
    return publish_product(
        raster,
        processing=processing,
        sources=[source],
        name="feature",
        unit=unit,
        native_resolution_m=50,
        parameters={},
        evidence_role="spectral_feature",
        uncertainty=uncertainty,
        additional_payloads=companions,
    )


def screening_rule(**updates):
    return {
        "id": "surface_hypothesis",
        "product_name": "feature",
        "operator": "ge",
        "threshold": 0.5,
        "unit": "1",
        "basis": "Declared feature test threshold",
        "mineral_systems": ["skarn"],
        "score_fraction": 0.8,
        "score_basis": "Explicit test heuristic; not a probability",
        **updates,
    }
