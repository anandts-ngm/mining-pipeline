"""The scientific contracts of an ASTER scene's products: the source-band inventory published
before any calibrated payload is read (``canonical_sources``), each product's spectral
declaration, the contracts published beside the products (``publish_scientific_contracts``)
and the check that a scene's products still match them (``verify_scientific_contracts``)."""

from __future__ import annotations

import json
import math
from importlib.metadata import version
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio
from pyproj import CRS

from mining_pipeline.core.datasets import normalized_data, scientific_contract
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.run_artifacts import require_regular_file_under
from mining_pipeline.core.datasets.scientific_contract import (
    HashedAsset,
    OriginalRecordLocator,
    QualityDeclaration,
    QuantityDeclaration,
    ScientificDatasetContract,
    ScientificDeclaration,
    SoftwareVersion,
    SpatialDeclaration,
    canonical_parameters,
    contract_from_normalized,
)
from mining_pipeline.core.remote_sensing import aster_products, gpu, spectral_contract
from mining_pipeline.core.remote_sensing.aster_bands import (
    ESUN,
    WAVELENGTH_RANGES_UM,
    WAVELENGTH_REFERENCE,
    solar_geometry,
)
from mining_pipeline.core.remote_sensing.spectral_contract import (
    SpectralBand,
    SpectralProcessing,
    SpectralStage,
    bind_spectral_processing,
    require_spectral_processing,
)


def canonical_sources(hdf, output, products, scene):
    """Publish the source-band inventory before consuming calibrated spectral payloads."""
    if sha256_file(hdf) != scene["source_sha256"]:
        raise ValueError("ASTER original source changed before canonical publication")
    records = {}
    product_metadata = {}
    for product in products:
        with rasterio.open(product["path"]) as dataset:
            tags = dataset.tags(1)
            product_metadata[Path(product["path"]).name] = (tags, dataset.crs, dataset.units)
        for band, record in json.loads(tags["source_band_provenance"]).items():
            telescope = "VNIR" if band in ("1", "2", "3N") else "SWIR" if band in ESUN else "TIR"
            locator = record.get("source_record_locator", f"{telescope}_Swath:ImageData{band}")
            key = (record["source_sha256"], locator, band)
            calibration = record.get("calibration", record)
            records[key] = {
                "source_asset": record.get("source_asset", hdf.name),
                "source_asset_sha256": record["source_sha256"],
                "source_record_locator": locator,
                "source_pixel_locator": record.get(
                    "source_pixel_locator", "original source row,column; zero-based raster indices"
                ),
                "band_id": band,
                "telescope": telescope,
                "source_quantity": record.get("source_quantity", "stored_surface_product"),
                "source_unit": record.get("source_unit", "stored_value"),
                "calibration_json": json.dumps(calibration, sort_keys=True),
                "source_grid_json": json.dumps(record.get("source_grid"), sort_keys=True),
                "native_sensor_sampling_m": float(
                    15 if telescope == "VNIR" else 30 if telescope == "SWIR" else 90
                ),
                "wavelength_lower_um": WAVELENGTH_RANGES_UM[band][0],
                "wavelength_upper_um": WAVELENGTH_RANGES_UM[band][1],
            }
    source_records = pd.DataFrame([records[key] for key in sorted(records)])
    parameters = {
        "acquisition_date": scene["acquisition_date"],
        "source_bands": source_records.to_dict(orient="records"),
        "wavelength_reference": WAVELENGTH_REFERENCE,
        "access_use_terms": {
            "status": "unrecorded",
            "basis": "No source access/use terms supplied",
        },
        "execution_policy": scene["execution_policy"],
        "external_tools": scene["external_tools"],
    }

    def validate(data):
        frame = data.frame("source_bands")
        normalized_data.require_columns(frame, set(source_records.columns), "source_bands")
        if not frame.equals(source_records.reset_index(drop=True)):
            raise ValueError("ASTER canonical source-band inventory differs from the adapter")

    data = normalized_data.normalize(
        hdf,
        family="aster_scene_sources",
        reader=lambda: ({"source_bands": source_records}, parameters),
        validator=validate,
        code_paths=[
            Path(__file__),
            Path(scientific_contract.__file__),
            Path(aster_products.__file__),
            Path(gpu.__file__),
            Path(spectral_contract.__file__),
            Path(__file__).parents[1] / "spatial" / "raster_writers.py",
        ],
        parameters=parameters,
        cache_root=output / "canonical",
    )
    locators = (
        OriginalRecordLocator(
            table="source_bands",
            fields=("source_asset_sha256", "source_record_locator", "band_id"),
            basis="Original hashed HDF swath/ImageData member or supplied raster band; original pixel indices remain in the immutable source. Warped pixels are derived support, not original pixel observations.",
        ),
    )
    source_contract = contract_from_normalized(
        data,
        ScientificDeclaration(
            family=data.family,
            representation="table",
            evidence_kind="derived",
            quantities=(
                QuantityDeclaration(
                    name="nominal_wavelength_lower",
                    field="wavelength_lower_um",
                    table="source_bands",
                    unit="um",
                ),
                QuantityDeclaration(
                    name="nominal_wavelength_upper",
                    field="wavelength_upper_um",
                    table="source_bands",
                    unit="um",
                ),
                QuantityDeclaration(
                    name="nominal_sensor_sampling",
                    field="native_sensor_sampling_m",
                    table="source_bands",
                    unit="m",
                ),
            ),
            original_record_locators=locators,
            acquisition_ids=(f"ASTER:{scene['source_sha256']}:{scene['acquisition_date']}",),
            quality=QualityDeclaration(
                decision_qualification="diagnostic_only",
                data_validation="conditional",
                limitations=(WAVELENGTH_REFERENCE["basis"],),
            ),
        ),
    )
    source_assets = tuple(
        HashedAsset(
            name=f"source:{index}:{row['source_asset']}", sha256=str(row["source_asset_sha256"])
        )
        for index, row in enumerate(
            {row["source_asset_sha256"]: row for row in records.values()}.values()
        )
    )
    mask_hashes = {
        record["valid_mask_sha256"]
        for tags, _, _ in product_metadata.values()
        for record in json.loads(tags["source_band_provenance"]).values()
        if record.get("valid_mask_sha256")
    }
    source_assets += tuple(
        HashedAsset(name=f"provider_valid_mask:{index}", sha256=digest)
        for index, digest in enumerate(sorted(mask_hashes))
    )
    source_contract = source_contract.model_copy(
        update={
            "provenance": source_contract.provenance.model_copy(
                update={
                    "source_components": source_assets,
                    "software": (
                        *source_contract.provenance.software,
                        SoftwareVersion(name="rasterio", version=version("rasterio")),
                    ),
                }
            )
        }
    )
    return data, source_contract


def _source_resolution(record):
    grid = record.get("source_grid")
    if not grid:
        return None
    crs = CRS.from_user_input(grid["crs_wkt"])
    if not crs.is_projected:
        return None
    return tuple(
        float(spacing * axis.unit_conversion_factor)
        for spacing, axis in zip(grid["resolution"], crs.axis_info[:2], strict=True)
    )


def _spectral_declaration(tags):
    records = json.loads(tags["source_band_provenance"])
    quantity = tags["quantity"]
    bands = []
    for band, record in records.items():
        region = "VNIR" if band in ("1", "2", "3N") else "SWIR" if band in ESUN else "TIR"
        physical = (
            quantity
            if quantity
            in {
                "at_sensor_radiance",
                "toa_reflectance",
                "surface_reflectance",
                "surface_emissivity",
            }
            else "surface_reflectance"
            if record["product"] in {"AST_07", "AST_07XT"}
            else "at_sensor_radiance"
            if region == "TIR"
            else "toa_reflectance"
        )
        bands.append(
            SpectralBand(
                band_id=band,
                region=region,
                radiometric_quantity=physical,
                source_asset_sha256=record["source_sha256"],
                source_record_locator=record["source_record_locator"],
                wavelength_range_um=WAVELENGTH_RANGES_UM[band],
                wavelength_basis=WAVELENGTH_REFERENCE["title"]
                + "; "
                + WAVELENGTH_REFERENCE["basis"],
                native_resolution_m=float(
                    15 if region == "VNIR" else 30 if region == "SWIR" else 90
                ),
                source_resolution_m=_source_resolution(record),
                source_resolution_basis="Supplied source raster grid spacing converted from projected CRS axis units to metres. Reprojection cannot create finer original support."
                if _source_resolution(record) is not None
                else "Metric support of supplied geographic source grid is unrecorded; nominal sensor sampling is not its resampled grid support."
                if record.get("source_grid")
                else None,
            )
        )
    corrected = {record["product"] for record in records.values()} - {"ASTER L1B"}
    return SpectralProcessing(
        sensor="ASTER",
        source_product=", ".join(sorted({record["product"] for record in records.values()})),
        acquisition_time=tags["acquisition_date"],
        processing_version="shared-spectral-1",
        output_quantity=quantity,
        bands=tuple(bands),
        stages=(
            SpectralStage(
                name="calibration",
                status="applied",
                basis="Scene radiance coefficients and optical solar geometry, or declared provider scale/offset; per-band calibration retained in the canonical source inventory.",
            ),
            SpectralStage(name="quality_mask", status="applied", basis=tags["quality_screening"]),
            SpectralStage(
                name="alignment",
                status="applied",
                basis="L1B nearest-neighbour reprojection at native telescope sampling; supplied surface products use average resampling. Original support and source grids remain recorded.",
            ),
            SpectralStage(
                name="atmospheric_correction",
                status="provider_applied"
                if corrected
                and all(record["product"] != "ASTER L1B" for record in records.values())
                else "not_applied",
                basis="Declared provider surface products: " + ", ".join(sorted(corrected))
                if corrected
                else "At-sensor radiance or TOA reflectance; no atmospheric correction applied.",
            ),
            SpectralStage(
                name="terrain_illumination_correction",
                status="unrecorded" if corrected else "not_applied",
                basis="No terrain illumination correction is established by the supplied declarations.",
            ),
            SpectralStage(
                name="emissivity_retrieval",
                status="provider_applied"
                if quantity == "surface_emissivity"
                else "not_applied"
                if any(band.region == "TIR" for band in bands)
                else "not_applicable",
                basis="AST_05 provider emissivity; separate from radiance-based indices."
                if quantity == "surface_emissivity"
                else "No emissivity retrieval; radiance-based thermal indices retain at-sensor radiance.",
            ),
        ),
        method="ASTER calibrated native-telescope reconnaissance",
        formula=tags["formula"] or None,
        limitations=(tags["limitation"], tags["support_basis"], tags["quality_screening"]),
    )


def publish_scientific_contracts(hdf, output, products, scene, *, canonical=None):
    """Bind calibrated and derived products to the same canonical source generation."""
    data, source_contract = canonical or canonical_sources(hdf, output, products, scene)
    product_metadata = {}
    for product in products:
        with rasterio.open(product["path"]) as dataset:
            product_metadata[Path(product["path"]).name] = (
                dataset.tags(1),
                dataset.crs,
                dataset.units,
            )
    locators = source_contract.original_record_locators
    qa = output / "ASTER_VNIR_QA_Bits.tif"
    qa_asset = HashedAsset(name="ASTER_VNIR_QA_Bits", sha256=sha256_file(qa), path=qa.name)
    for product in products:
        path = Path(product["path"])
        tags, crs, units = product_metadata[path.name]
        provenance = json.loads(tags["source_band_provenance"])
        source_grids = [
            record.get("source_grid", {}).get("crs_wkt") for record in provenance.values()
        ]
        source_crs = source_grids[0] if source_grids and len(set(source_grids)) == 1 else None
        quantity = tags["quantity"]
        processing = _spectral_declaration(tags)
        support_known = all(
            not record.get("source_grid") or _source_resolution(record) is not None
            for record in provenance.values()
        )
        support_resolution = max(
            [float(tags["native_sensor_resolution_m"])]
            + [spacing for band in processing.bands for spacing in band.source_resolution_m or ()]
        )
        linear = quantity in {
            "at_sensor_radiance",
            "toa_reflectance",
            "surface_reflectance",
            "surface_emissivity",
        }
        calibration = json.loads(tags["source_calibration"])
        scale, offset = None, None
        if linear:
            coefficients = next(iter(calibration.values()))
            scale = float(coefficients.get("slope", coefficients.get("scale")))
            offset = float(coefficients["offset"])
            if quantity == "toa_reflectance":
                band = next(iter(calibration))
                distance, elevation_sine = solar_geometry(
                    {
                        "SOLARDIRECTION": scene["solar_direction"],
                        "CALENDARDATE": scene["acquisition_date"],
                    }
                )
                factor = math.pi * distance**2 / (ESUN[band] * elevation_sine)
                scale, offset = scale * factor, offset * factor
        raster_asset = HashedAsset(name=path.stem, sha256=sha256_file(path), path=path.name)
        if any(asset.path is None for asset in source_contract.provenance.payloads):
            raise ValueError("ASTER canonical source payload lacks a relative path")
        payloads = tuple(
            asset.model_copy(
                update={"path": (data.directory / str(asset.path)).relative_to(output).as_posix()}
            )
            for asset in source_contract.provenance.payloads
        ) + (raster_asset,)
        if "QA" in tags["quality_screening"] and path != qa:
            payloads += (qa_asset,)
        contract = ScientificDatasetContract(
            family="aster_calibrated_support",
            representation="image" if quantity == "display_rgb" else "raster",
            evidence_kind="derived",
            quantities=(
                QuantityDeclaration(
                    name=quantity,
                    unit=units[0],
                    source_unit="DN"
                    if quantity in {"at_sensor_radiance", "toa_reflectance"}
                    else "stored_value"
                    if linear
                    else None,
                    calibration_scale=scale,
                    calibration_offset=offset,
                    calibration_applied=linear,
                ),
            ),
            spatial=SpatialDeclaration(
                source_crs=source_crs,
                processing_crs=crs.to_wkt(),
                coordinate_convention="projected x,y; raster affine retained; original source pixel locators kept separately",
                horizontal_unit="m",
                native_resolution=(support_resolution,) * 2 if support_known else (),
                support_kind="image" if quantity == "display_rgb" else "grid",
            ),
            quality=QualityDeclaration(
                validity_fields=("raster_mask",),
                support_fields=(
                    "source_native_sensor_sampling_m",
                    "processing_grid_resolution_m",
                    "spectral_processing.bands.source_resolution_m",
                ),
                support_status="recorded" if support_known else "unrecorded",
                decision_qualification="diagnostic_only",
                data_validation="conditional",
                limitations=(
                    tags["support_basis"],
                    tags["quality_screening"],
                    tags["limitation"],
                    "Contract spatial support uses the coarsest nominal sensor sampling or known supplied raster spacing; nominal instrument sampling remains separate in each spectral band."
                    if support_known
                    else "Metric support of a supplied geographic source raster is unrecorded.",
                ),
            ),
            original_record_locators=locators,
            acquisition_ids=source_contract.acquisition_ids,
            provenance=source_contract.provenance.model_copy(
                update={
                    "payloads": payloads,
                    "parameters_json": canonical_parameters(
                        {
                            **source_contract.provenance.parameters,
                            "product": path.name,
                            "product_metadata": tags,
                            "swir_available": scene["swir_available"],
                            "radiometric_uncertainty": "unrecorded",
                            "processing_crs_wkt": crs.to_wkt(),
                        }
                    ),
                }
            ),
        )
        contract = bind_spectral_processing(contract, processing)
        product["scientific_contract"] = contract.model_dump(mode="json")
        product["scientific_contract_sha256"] = contract.fingerprint()
    return {
        "canonical_source_manifest": (data.directory / "dataset.json")
        .relative_to(output)
        .as_posix(),
        "source_scientific_contract": source_contract.model_dump(mode="json"),
        "source_scientific_contract_sha256": source_contract.fingerprint(),
        "products": [dict(product, path=Path(product["path"]).name) for product in products],
        "wavelength_reference": WAVELENGTH_REFERENCE,
        "access_use_terms": source_contract.provenance.parameters["access_use_terms"],
    }


def verify_scientific_contracts(output, scene):
    """Verify canonical locators, typed meanings and bound payloads before cache reuse."""
    output = Path(output)
    manifest = require_regular_file_under(
        output,
        output / scene["canonical_source_manifest"],
        description="ASTER canonical source manifest",
    )
    data = normalized_data.load_dataset(manifest.parent, family="aster_scene_sources")
    source = ScientificDatasetContract.model_validate_json(
        json.dumps(scene["source_scientific_contract"])
    )
    if source.fingerprint() != scene["source_scientific_contract_sha256"] or (
        source.provenance.source_id != data.manifest["dependency"]["source_id"]
    ):
        raise ValueError("ASTER canonical source scientific contract changed")
    for product in scene["products"]:
        contract = ScientificDatasetContract.model_validate_json(
            json.dumps(product["scientific_contract"])
        )
        if contract.fingerprint() != product["scientific_contract_sha256"] or (
            contract.provenance.source_id != source.provenance.source_id
            or contract.acquisition_ids != source.acquisition_ids
            or contract.provenance.normalization_dependency_sha256
            != source.provenance.normalization_dependency_sha256
        ):
            raise ValueError("ASTER product scientific contract changed")
        processing = require_spectral_processing(contract)
        for asset in contract.provenance.payloads:
            if asset.path is None:
                raise ValueError("ASTER scientific payload lacks a relative path")
            path = require_regular_file_under(
                output, output / asset.path, description="ASTER scientifically bound payload"
            )
            if sha256_file(path) != asset.sha256:
                raise ValueError("ASTER scientific payload integrity changed")
        raster_path = require_regular_file_under(
            output, output / product["path"], description="ASTER spectral raster"
        )
        with rasterio.open(raster_path) as raster:
            if processing != _spectral_declaration(raster.tags(1)):
                raise ValueError(
                    "ASTER spectral declaration differs from its bound raster metadata"
                )


def canonical_index_bands(products, expected_bands):
    selected = {}
    for product in products:
        contract = ScientificDatasetContract.model_validate_json(
            json.dumps(product["scientific_contract"])
        )
        quantity = contract.quantities[0].name
        if quantity not in {"at_sensor_radiance", "toa_reflectance", "surface_reflectance"}:
            continue
        processing = require_spectral_processing(
            contract, output_quantities=(quantity,), input_quantities=(quantity,), screened=True
        )
        band = processing.bands[0]
        if band.region != "TIR" and quantity == "at_sensor_radiance":
            continue
        if band.band_id in selected and quantity != "surface_reflectance":
            continue
        selected[band.band_id] = (product, contract)
    if set(selected) != set(expected_bands):
        raise ValueError(
            "ASTER canonical calibrated band set differs from the available sensor bands"
        )
    result = {}
    for band, (product, contract) in selected.items():
        path = Path(product["path"])
        asset = next(asset for asset in contract.provenance.payloads if asset.path == path.name)
        if sha256_file(path) != asset.sha256:
            raise ValueError("ASTER calibrated payload changed before spectral processing")
        with rasterio.open(path) as dataset:
            result[band] = dataset.read(1, masked=True).astype("float32").filled(np.nan)
    return result
