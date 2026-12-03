"""Calibrated L1B spectral reconnaissance at each ASTER telescope's resolution."""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
from datetime import date
from functools import partial
from importlib.metadata import version
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
from pyproj import CRS
from rasterio.features import geometry_mask, shapes
from rasterio.warp import Resampling, reproject
from shapely.geometry import shape

from mining_pipeline.core import toolchain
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
from mining_pipeline.core.remote_sensing.spectral_contract import (
    SpectralBand,
    SpectralProcessing,
    SpectralStage,
    bind_spectral_processing,
    require_spectral_processing,
)
from mining_pipeline.core.spatial.raster_writers import write_cog, write_index_raster

# Thome irradiances as tabulated in the SCP reference manual (W/m2/um).
ESUN = dict(
    zip(
        ("1", "2", "3N", "4", "5", "6", "7", "8", "9"),
        (1848.0, 1549.0, 1114.0, 225.4, 86.63, 81.85, 74.85, 66.49, 59.85),
        strict=True,
    )
)
BANDS = tuple(ESUN) + ("10", "11", "12", "13", "14")
INDEX_BANDS = {
    "VNIR_Ferric_Proxy": ("1", "2"),
    "SWIR_AlOH_Proxy": ("5", "6", "7"),
    "SWIR_Argillic_Proxy": ("4", "5", "6"),
    "SWIR_MgOH_Carbonate_Proxy": ("7", "8", "9"),
    # Ninomiya (2003) mineral indices: alunite 2.17 um, kaolinite 2.165/2.205 um doublet and calcite
    # 2.33 um, each a product of two band ratios so one broad band cannot carry it alone.
    "SWIR_Alunite_Index": ("5", "7", "8"),
    "SWIR_Kaolinite_Index": ("4", "5", "6", "8"),
    "SWIR_Calcite_Index": ("6", "8", "9"),
    "TIR_Quartz_Index": ("10", "11", "12"),
    "TIR_Carbonate_Index": ("13", "14"),
    "TIR_Mafic_Index": ("12", "13", "14"),
}
ESSENTIAL_PRODUCTS = ("VNIR_Ferric_Proxy", "ASTER_VNIR_QA_Bits", "ASTER_VNIR_RGB")
#: The count of ferric, hydroxyl and quartz responses on the thermal grid, written only where a
#: scene holds a thermal cell with every telescope valid (``process_scene``).
COINCIDENCE = "ASTER_Coincident_Spectral_Groups"


def select_products(products=None, *, profile="essentials"):
    from mining_pipeline.core.remote_sensing.satellite_common import select_products as choose

    if products is None and profile == "all":
        return None
    available = (
        *INDEX_BANDS,
        "ASTER_VNIR_QA_Bits",
        "VNIR_NDVI",
        COINCIDENCE,
        *(f"ASTER_{group}_RGB" for group in ("VNIR", "SWIR", "TIR")),
        *(f"ASTER_B{band}_Radiance" for band in BANDS),
        *(f"ASTER_B{band}_TOA_Reflectance" for band in ESUN),
        *(f"ASTER_B{band}_Surface_Reflectance" for band in ESUN),
        *(f"ASTER_B{band}_Surface_Emissivity" for band in BANDS if band not in ESUN),
    )
    spec = {"product_profile": profile}
    if products is not None:
        spec["products"] = list(products)
    selected = choose(spec, available, ESSENTIAL_PRODUCTS)
    return tuple(name for name in available if name in selected)


# Nominal passbands are instrument specifications, not a measured scene spectrum.
WAVELENGTH_RANGES_UM = dict(
    zip(
        BANDS,
        (
            (0.52, 0.60),
            (0.63, 0.69),
            (0.78, 0.86),
            (1.600, 1.700),
            (2.145, 2.185),
            (2.185, 2.225),
            (2.235, 2.285),
            (2.295, 2.365),
            (2.360, 2.430),
            (8.125, 8.475),
            (8.475, 8.825),
            (8.925, 9.275),
            (10.25, 10.95),
            (10.95, 11.65),
        ),
        strict=True,
    )
)
WAVELENGTH_REFERENCE = {
    "title": "NASA/JPL ASTER Users Handbook, Version 2, Table 1",
    "url": "https://asterweb.jpl.nasa.gov/content/03_data/04_Documents/aster_user_guide_v2.pdf",
    "basis": "Nominal instrument passbands; not a per-scene spectral response or wavelength calibration",
}
#: The NDVI above which a VNIR pixel is flagged as vegetation (QA bit 2) and left out of every
#: index, where the specification states none (the processing standard does).
VEGETATION_NDVI = 0.35
QA_BITS = {
    "1": "fill/invalid",
    "2": f"NDVI > {VEGETATION_NDVI:g}",
    "4": "water heuristic",
    "8": "dark/shadow NIR < 0.08",
    "16": "bright cloud/snow heuristic",
}
REFERENCES = [
    {
        "title": "ASTER L1 radiometry and metadata",
        "url": "https://unit.aist.go.jp/igg/rs-rg/ASTERSciWeb_AIST/en/documnts/users_guide/part1/pdf/Part2_5.1E.pdf",
    },
    {
        "title": "SCP: ASTER solar irradiances and TOA conversion",
        "url": "https://semiautomaticclassificationmanual-v5.readthedocs.io/en/latest/remote_sensing.html",
    },
    {
        "title": "Ninomiya et al. 2005: ASTER radiance-based lithologic indices",
        "url": "https://doi.org/10.1016/j.rse.2005.06.009",
    },
    {
        "title": "ASTER alteration band-depth indicators",
        "url": "https://www.sciencedirect.com/science/article/pii/S016913681630573X",
    },
]
# Under the NASA/JPL ASTER SWIR alert (https://asterweb.jpl.nasa.gov/swir-alert.asp) the SWIR
# detectors warmed from May 2007: scenes acquired through January 2008 can show anomalous
# saturation and striping, and SWIR acquired from April 2008 onwards is unusable. The first
# window keeps its SWIR products but every one of them carries the qualification; the second
# never reads SWIR at all.
SWIR_FAILURE_DATE = date(2008, 4, 1)
SWIR_SATURATION_ADVISORY = (date(2007, 5, 1), date(2008, 1, 31))
SWIR_SATURATION_QUALIFICATION = (
    "ASTER SWIR acquired May 2007-January 2008 falls in the instrument saturation advisory "
    "interval (warm detectors: anomalous saturation and striping); SWIR responses require "
    "source-specific scene quality evidence before use"
)
_SWIR_BANDS = frozenset(("4", "5", "6", "7", "8", "9"))


def swir_saturation_advisory(acquisition: date) -> bool:
    """Whether SWIR from this acquisition date is usable only with scene quality evidence."""
    start, end = SWIR_SATURATION_ADVISORY
    return start <= acquisition <= end


def calibrate(dn, band, metadata):
    """Use scene coefficients, including offset; reject fill and saturated DN before ratios."""
    slope, offset = float(metadata["INCL" + band]), float(metadata["OFFSET" + band])
    if not np.isfinite([slope, offset]).all() or slope <= 0:
        raise ValueError(f"invalid radiometric coefficients for band {band}")
    saturated = 255 if band in ESUN else 4095
    radiance = np.where((dn > 1) & (dn < saturated), dn * slope + offset, np.nan)
    return np.where(radiance > 0, radiance, np.nan).astype("float32")


def _solar_geometry(metadata):
    elevation = float(metadata["SOLARDIRECTION"].split(",")[1])
    if not 0 < elevation <= 90:
        raise ValueError("ASTER solar elevation must be above the horizon")
    day = date.fromisoformat(metadata["CALENDARDATE"]).timetuple().tm_yday
    distance = 1 - 0.01672 * math.cos(math.radians(0.9856 * (day - 4)))
    return distance, math.sin(math.radians(elevation))


def toa_reflectance(radiance, band, metadata):
    distance, elevation_sine = _solar_geometry(metadata)
    return (radiance * math.pi * distance**2 / (ESUN[band] * elevation_sine)).astype("float32")


def ratio(a, b, *, array_module=np):
    with np.errstate(invalid="ignore", divide="ignore"):
        return array_module.where(
            (b > 0) & array_module.isfinite(a), a / b, array_module.nan
        ).astype("float32")


def spectral_indices(bands, *, array_module=np, telescopes=("VNIR", "SWIR", "TIR"), products=None):
    """Independent telescope grids; TIR ratios use radiance, VNIR/SWIR use TOA reflectance."""
    b = bands

    def quotient(a, denominator):
        return ratio(a, denominator, array_module=array_module)

    definitions = {
        "VNIR_Ferric_Proxy": lambda: (quotient(b["2"], b["1"]), "R2/R1", "VNIR"),
        "SWIR_AlOH_Proxy": lambda: (
            quotient(b["5"] + b["7"], 2 * b["6"]),
            "(R5+R7)/(2*R6)",
            "SWIR",
        ),
        "SWIR_Argillic_Proxy": lambda: (
            quotient(b["4"] + b["6"], 2 * b["5"]),
            "(R4+R6)/(2*R5)",
            "SWIR",
        ),
        "SWIR_MgOH_Carbonate_Proxy": lambda: (
            quotient(b["7"] + b["9"], 2 * b["8"]),
            "(R7+R9)/(2*R8)",
            "SWIR",
        ),
        "SWIR_Alunite_Index": lambda: (
            quotient(b["7"] * b["7"], b["5"] * b["8"]),
            "(R7/R5)*(R7/R8)",
            "SWIR",
        ),
        "SWIR_Kaolinite_Index": lambda: (
            quotient(b["4"] * b["8"], b["5"] * b["6"]),
            "(R4/R5)*(R8/R6)",
            "SWIR",
        ),
        "SWIR_Calcite_Index": lambda: (
            quotient(b["6"] * b["9"], b["8"] * b["8"]),
            "(R6/R8)*(R9/R8)",
            "SWIR",
        ),
        "TIR_Quartz_Index": lambda: (
            quotient(b["11"] ** 2, b["10"] * b["12"]),
            "L11^2/(L10*L12)",
            "TIR",
        ),
        "TIR_Carbonate_Index": lambda: (quotient(b["13"], b["14"]), "L13/L14", "TIR"),
        "TIR_Mafic_Index": lambda: (
            quotient(b["12"] * b["14"] ** 3, b["13"] ** 4),
            "L12*L14^3/L13^4",
            "TIR",
        ),
    }
    selected = products
    if selected is None:
        selected = (
            "VNIR_Ferric_Proxy",
            "TIR_Quartz_Index",
            "TIR_Carbonate_Index",
            "TIR_Mafic_Index",
            *(
                name
                for name in INDEX_BANDS
                if name.startswith("SWIR")
                and all(band in b for band in ("4", "5", "6", "7", "8", "9"))
            ),
        )
    return {name: definitions[name]() for name in selected if name.split("_", 1)[0] in telescopes}


def resample(array, source_profile, target_profile, method=Resampling.average):
    result = np.full((target_profile["height"], target_profile["width"]), np.nan, dtype="float32")
    reproject(
        array.astype("float32"),
        result,
        src_transform=source_profile["transform"],
        src_crs=source_profile["crs"],
        dst_transform=target_profile["transform"],
        dst_crs=target_profile["crs"],
        src_nodata=np.nan,
        dst_nodata=np.nan,
        resampling=method,
    )
    return result


def _canonical_sources(hdf, output, products, scene):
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


def _publish_scientific_contracts(hdf, output, products, scene, *, canonical=None):
    """Bind calibrated and derived products to the same canonical source generation."""
    data, source_contract = canonical or _canonical_sources(hdf, output, products, scene)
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
                distance, elevation_sine = _solar_geometry(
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


def _canonical_index_bands(products, expected_bands):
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


def _coincident_groups(masks, bands, valid, profiles, swir_available):
    """The count of ferric, hydroxyl and quartz responses on the thermal grid, NaN where a cell
    lacks a valid group, and ``None``; or, where no cell holds every group valid, ``None`` and
    why. ``masks`` are each index's anomalous pixels, ``valid`` each telescope's screened
    cells."""

    # Optical groups remain one evidence family. Thermal contributes at its native 90 m scale.
    v, t = profiles["VNIR"], profiles["TIR"]
    ferric = resample(masks["VNIR_Ferric_Proxy"].astype("float32"), v, t) >= 0.25
    hydroxyl = (
        (
            resample(
                np.any(np.stack([masks[k] for k in masks if k.startswith("SWIR")]), axis=0).astype(
                    "float32"
                ),
                profiles["SWIR"],
                t,
            )
            >= 0.25
        )
        if swir_available
        else np.zeros(ferric.shape, bool)
    )
    quartz = masks["TIR_Quartz_Index"]
    thermal_valid = valid["TIR"] & np.all(
        np.stack([np.isfinite(bands[b]) for b in BANDS if b not in ESUN]), axis=0
    )
    all_valid = thermal_valid.copy()
    counts = f"{int(thermal_valid.sum())} hold valid TIR bands under screened VNIR"
    if swir_available:
        swir_valid = (
            resample(
                np.all(
                    np.stack([np.isfinite(bands[b]) for b in ("4", "5", "6", "7", "8", "9")]),
                    axis=0,
                ).astype("float32"),
                profiles["SWIR"],
                t,
            )
            >= 0.999
        )
        all_valid &= swir_valid
        counts += f" and {int(swir_valid.sum())} are wholly covered by valid SWIR bands, none of them both"
    if not all_valid.any():
        # The groups can be valid on different ground. Nergui Undur's 5 August 2005 scene
        # covers the licence in every telescope, but the VNIR screen passes whole only 20 of
        # its thermal cells, and each of those holds SWIR pixels of band 4, 5 or 6 that
        # calibration masked as fill or saturated. Each group's own products stand, so the
        # scene is processed without the count rather than refused.
        return None, (
            f"No {abs(t['transform'].a):g} m thermal cell of the analysis boundary holds every "
            f"band group valid: {counts}. The ferric, hydroxyl and quartz responses cannot be "
            f"counted together anywhere, so {COINCIDENCE} is not written; each group's own "
            "products are."
        )
    support = ferric.astype("float32") + hydroxyl + quartz
    support[~all_valid] = np.nan
    return support, None


def process_scene(
    hdf: Path,
    output: Path,
    aoi,
    *,
    epsg: int,
    percentile=95.0,
    min_area_m2=20000.0,
    corrected_products=(),
    spectral_backend="auto",
    gpu_memory_budget_bytes=64 * 1024**2,
    gpu_device_ordinal=0,
    products=None,
    vegetation_ndvi=VEGETATION_NDVI,
):
    """Read all 14 nadir bands, calibrate, screen and polygonise relative spectral responses;
    a VNIR pixel whose NDVI exceeds ``vegetation_ndvi`` is vegetation and screened out."""

    qa_bits = {**QA_BITS, "2": f"NDVI > {vegetation_ndvi:g}"}
    if not 50 < percentile < 100 or min_area_m2 <= 0:
        raise ValueError("invalid spectral anomaly percentile or minimum area")
    hdf, output = Path(hdf), Path(output)
    output.mkdir(parents=True, exist_ok=True)
    info, warp = toolchain.find_gdalinfo(), toolchain.find_gdalwarp()
    if info is None or warp is None:
        raise ValueError("ASTER requires an installed HDF4-enabled GDAL toolchain")
    raw = subprocess.run(
        [str(info), "-json", str(hdf)],
        capture_output=True,
        text=True,
        check=True,
        env=toolchain.subprocess_environment(info),
    )
    metadata = json.loads(raw.stdout)["metadata"][""]
    acquisition = date.fromisoformat(metadata["CALENDARDATE"])
    swir_available = acquisition < SWIR_FAILURE_DATE
    swir_advisory = swir_saturation_advisory(acquisition)
    bounds = np.asarray(aoi.bounds)
    bounds[:2] = np.floor(bounds[:2] / 90) * 90
    bounds[2:] = np.ceil(bounds[2:] / 90) * 90
    requested = select_products(products, profile="all")
    coincidence = requested is None or COINCIDENCE in requested
    indices_requested = (
        tuple(
            name
            for name in INDEX_BANDS
            if (coincidence or name in requested)
            and (swir_available or not name.startswith("SWIR"))
        )
        if requested is not None
        else None
    )
    required_bands = set(BANDS) if coincidence else {"1", "2", "3N"}
    if requested is not None:
        rgb_bands = {"VNIR": ("1", "2", "3N"), "SWIR": ("4", "6", "8"), "TIR": ("10", "11", "12")}
        for name in requested:
            required_bands.update(INDEX_BANDS.get(name, ()))
            match = re.fullmatch(r"ASTER_B(\d+N?)_.*", name)
            if match:
                required_bands.add(match[1])
            if name.endswith("_RGB"):
                required_bands.update(rgb_bands[name.split("_")[1]])
        if required_bands & _SWIR_BANDS and not swir_available and not coincidence:
            from mining_pipeline.core.remote_sensing.satellite_common import NoUsableData

            raise NoUsableData("Requested ASTER SWIR products are unavailable after March 2008")
    bands, profiles, products, calibration = {}, {}, [], {}
    with hdf.open("rb") as handle:
        source_hash = hashlib.file_digest(handle, "sha256").hexdigest()
    band_sources = {}

    def scientific_metadata(
        profile,
        *,
        quantity,
        formula,
        basis,
        source_bands,
        screening,
        source_records=None,
    ):
        records = (
            source_records
            if source_records is not None
            else {band: band_sources[band] for band in source_bands}
        )
        native = {
            band: 15 if band in ("1", "2", "3N") else 30 if band in ESUN else 90
            for band in source_bands
        }
        return {
            "sensor": "ASTER",
            "quantity": quantity,
            "formula": formula,
            "radiometric_basis": basis,
            "source_sha256": source_hash,
            "source_asset": hdf.name,
            "acquisition_date": metadata["CALENDARDATE"],
            "source_band_ids": json.dumps(source_bands),
            "source_wavelength_ranges_um": json.dumps(
                {band: WAVELENGTH_RANGES_UM[band] for band in source_bands}, sort_keys=True
            ),
            "wavelength_reference": json.dumps(WAVELENGTH_REFERENCE, sort_keys=True),
            "source_calibration": json.dumps(
                {band: records[band].get("calibration", records[band]) for band in source_bands},
                sort_keys=True,
            ),
            "source_band_provenance": json.dumps(records, sort_keys=True),
            "calibration_reference": json.dumps(
                {
                    "L1B_radiometry": REFERENCES[0],
                    "TOA_conversion": REFERENCES[1],
                    "declared_surface_products": {
                        band: {key: record[key] for key in ("product", "version", "source_sha256")}
                        for band, record in records.items()
                        if "version" in record
                    },
                },
                sort_keys=True,
            ),
            "solar_direction": metadata["SOLARDIRECTION"],
            "solar_irradiance": json.dumps(
                {band: ESUN[band] for band in source_bands if band in ESUN}, sort_keys=True
            ),
            "native_sensor_resolution_m": str(max(native.values())),
            "source_native_sensor_sampling_m": json.dumps(native, sort_keys=True),
            "processing_grid_resolution_m": json.dumps(
                [abs(profile["transform"].a), abs(profile["transform"].e)]
            ),
            "processing_parameters": json.dumps(
                {"anomaly_percentile": percentile, "minimum_polygon_area_m2": min_area_m2},
                sort_keys=True,
            ),
            "support_basis": "Nominal sensor sampling; supplied surface-product source grids are separately recorded. Reprojection does not establish subpixel registration or independent finer support.",
            "quality_screening": screening,
            "qa_bits": json.dumps(qa_bits, sort_keys=True),
            "decision_use": "display_only"
            if quantity == "display_rgb"
            else "quality_only"
            if quantity == "quality_flags"
            else "support_evidence_only",
            "uncertainty_status": "unrecorded",
            "field_validation": "unrecorded",
            "limitation": "Calibrated spectral hypotheses; groups are correlated and do not establish mineral identity, grade or ore viability."
            + (
                f" {SWIR_SATURATION_QUALIFICATION}."
                if swir_advisory and _SWIR_BANDS.intersection(source_bands)
                else ""
            ),
        }

    # Why an index has no pixel left, once the VNIR screen is known: an empty index would
    # otherwise name only itself, when it is the screen that emptied it.
    screen_note = ""

    def write(
        name,
        array,
        profile,
        *,
        group,
        formula="",
        units="ratio",
        visible=False,
        quantity="spectral_index",
        basis,
        source_bands,
        screening,
        source_records=None,
    ):
        tags = scientific_metadata(
            profile,
            quantity=quantity,
            formula=formula,
            basis=basis,
            source_bands=source_bands,
            screening=screening,
            source_records=source_records,
        )
        path = write_index_raster(
            array.astype("float32"),
            profile,
            output / f"{name}.tif",
            unit=units if quantity == "at_sensor_radiance" else "1",
            description=name.replace("_", " "),
            metadata=tags,
        )
        finite = array[np.isfinite(array)]
        if not finite.size:
            from mining_pipeline.core.remote_sensing.satellite_common import NoUsableData

            raise NoUsableData(f"ASTER product has no valid pixels: {name}{screen_note}")
        low, high = np.percentile(finite, [2, 98])
        products.append(
            {
                "path": str(path),
                "name": name.replace("_", " "),
                "group": group,
                "formula": formula,
                "units": units,
                "minimum": float(low),
                "maximum": float(max(high, low + 1e-6)),
                "visible": visible,
                "pixel_m": abs(profile["transform"].a),
                "valid_pixels": int(finite.size),
            }
        )
        return path

    for band in BANDS:
        if band not in required_bands:
            continue
        telescope = "VNIR" if band in ("1", "2", "3N") else "SWIR" if band in ESUN else "TIR"
        if telescope == "SWIR" and not swir_available:
            continue
        resolution = {"VNIR": 15, "SWIR": 30, "TIR": 90}[telescope]
        src = f'HDF4_EOS:EOS_SWATH:"{hdf}":{telescope}_Swath:ImageData{band}'
        temporary = output / f"_DN_{band}.tif"
        cmd = [
            str(warp),
            "-overwrite",
            "-t_srs",
            f"EPSG:{epsg}",
            "-tr",
            str(resolution),
            str(resolution),
            "-te",
            *map(str, bounds),
            "-r",
            "near",
            "-srcnodata",
            "0",
            "-dstnodata",
            "0",
            "-co",
            "COMPRESS=DEFLATE",
            src,
            str(temporary),
        ]
        subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=True,
            env=toolchain.subprocess_environment(warp),
        )
        with rasterio.open(temporary) as ds:
            profile = ds.profile.copy()
            radiance = calibrate(ds.read(1).astype("float32"), band, metadata)
        inside = geometry_mask(
            [aoi], out_shape=radiance.shape, transform=profile["transform"], invert=True
        )
        radiance[~inside] = np.nan
        profiles[telescope] = profile
        calibration[band] = {
            "slope": float(metadata["INCL" + band]),
            "offset": float(metadata["OFFSET" + band]),
            "units": "W/m2/sr/um",
            "gain": next(
                (
                    v
                    for k, v in metadata.items()
                    if k.startswith("GAIN.") and v.split(",")[0].strip().lstrip("0") == band
                ),
                "fixed TIR" if telescope == "TIR" else "unrecorded",
            ),
            "pixel_m": resolution,
        }
        band_sources[band] = {
            "product": "ASTER L1B",
            "source_asset": hdf.name,
            "source_sha256": source_hash,
            "source_record_locator": f"{telescope}_Swath:ImageData{band}",
            "source_pixel_locator": "original subdataset row,column; zero-based raster indices",
            "calibration": calibration[band],
            "source_quantity": "digital_number",
            "source_unit": "DN",
        }
        if requested is None or band not in ESUN or f"ASTER_B{band}_Radiance" in requested:
            write(
                f"ASTER_B{band}_Radiance",
                radiance,
                profile,
                group="ASTER calibrated bands",
                units="W/m2/sr/um",
                quantity="at_sensor_radiance",
                formula="L=DN*slope+offset",
                basis="at_sensor_radiance",
                source_bands=(band,),
                screening="source fill/saturation, positive radiance and analysis boundary",
            )
        bands[band] = toa_reflectance(radiance, band, metadata) if band in ESUN else radiance
        if band in ESUN:
            write(
                f"ASTER_B{band}_TOA_Reflectance",
                bands[band],
                profile,
                group="ASTER calibrated bands",
                units="TOA reflectance",
                quantity="toa_reflectance",
                formula="rho_TOA=pi*L*d^2/(ESUN*sin(solar_elevation))",
                basis="toa_reflectance",
                source_bands=(band,),
                screening="source fill/saturation, positive radiance and analysis boundary",
            )
        temporary.unlink()
    from mining_pipeline.core.remote_sensing.aster_products import read_products

    corrected, corrected_provenance = read_products(
        [product for product in corrected_products if set(product["bands"]) & required_bands],
        profiles,
        acquisition_date=metadata["CALENDARDATE"],
    )
    corrected_sources = {}
    for item in corrected_provenance:
        config = next(
            product["bands"][item["band"]]
            for product in corrected_products
            if item["band"] in product["bands"]
        )
        with rasterio.open(config["path"]) as source:
            if source.crs is None:
                raise ValueError("corrected ASTER source grid has no declared CRS")
            corrected_sources[item["band"]] = {
                **item,
                "source_asset": Path(config["path"]).name,
                "source_record_locator": f"raster_band:{int(config.get('index', 1))}",
                "source_pixel_locator": "original source raster row,column; zero-based raster indices",
                "source_quantity": "stored_surface_product",
                "source_unit": "stored_value",
                "source_grid": {
                    "crs_wkt": source.crs.to_wkt(),
                    "resolution": list(source.res),
                    "axis_unit": "degree" if source.crs.is_geographic else source.crs.linear_units,
                },
            }
    for band, values in corrected.items():
        telescope = "VNIR" if band in ("1", "2", "3N") else "SWIR" if band in ESUN else "TIR"
        inside = geometry_mask(
            [aoi], out_shape=values.shape, transform=profiles[telescope]["transform"], invert=True
        )
        values = np.where(inside, values, np.nan)
        kind = "Surface_Reflectance" if band in ESUN else "Surface_Emissivity"
        write(
            f"ASTER_B{band}_{kind}",
            values,
            profiles[telescope],
            group="ASTER corrected surface products",
            units=kind.lower().replace("_", " "),
            quantity=kind.lower(),
            formula="physical_value=stored_value*declared_scale+declared_offset",
            basis=kind.lower(),
            source_bands=(band,),
            screening="declared valid range, provider mask and analysis boundary",
            source_records={band: corrected_sources[band]},
        )
        if band in ESUN:
            bands[band] = values
            band_sources[band] = corrected_sources[band]
    for telescope, channels in [
        ("VNIR", ("3N", "2", "1")),
        ("SWIR", ("4", "6", "8")),
        ("TIR", ("12", "11", "10")),
    ]:
        if requested is not None and f"ASTER_{telescope}_RGB" not in requested:
            continue
        if not all(b in bands for b in channels):
            continue
        arrays = [bands[b] for b in channels]
        valid_rgb = np.all(np.stack([np.isfinite(a) for a in arrays]), axis=0)
        rgb = []
        limits = []
        for a in arrays:
            low, high = np.percentile(a[valid_rgb], [2, 98])
            limits.append([float(low), float(high)])
            rgb.append(
                np.where(
                    valid_rgb,
                    np.clip(np.nan_to_num((a - low) / max(high - low, 1e-6)) * 254 + 1, 1, 255),
                    0,
                ).astype("uint8")
            )
        profile = profiles[telescope].copy()
        profile.update(driver="GTiff", count=3, dtype="uint8", nodata=0)
        temporary = output / f"_{telescope}_RGB.tif"
        destination = output / f"ASTER_{telescope}_RGB.tif"
        with rasterio.open(temporary, "w", **profile) as ds:
            ds.write(np.stack(rgb))
            basis = (
                "surface_reflectance"
                if any(band in corrected for band in channels) and telescope != "TIR"
                else "toa_reflectance"
                if telescope != "TIR"
                else "at_sensor_radiance"
            )
            tags = scientific_metadata(
                profile,
                quantity="display_rgb",
                formula="per-channel 2nd-to-98th-percentile stretch",
                basis=basis,
                source_bands=channels,
                screening="finite source channels and analysis boundary",
            )
            tags["display_encoding"] = (
                "codes 1-255 are stretched display intensities, not physical spectral values; code 0 is NoData"
            )
            ds.update_tags(**tags)
            for index, band in enumerate(channels, 1):
                ds.set_band_unit(index, "display_code")
                ds.set_band_description(index, f"Display channel from ASTER band {band}")
                ds.update_tags(
                    index, **tags, source_band=band, display_stretch=json.dumps(limits[index - 1])
                )
        write_cog(temporary, destination, compress="DEFLATE")
        temporary.unlink()
        products.append(
            {
                "path": str(destination),
                "name": f"ASTER {telescope} false colour ({'/'.join(channels)})",
                "group": "ASTER composites",
                "kind": "rgb",
                "minimum": 0.0,
                "maximum": 255.0,
                "units": "display RGB",
                "pixel_m": abs(profile["transform"].a),
                "visible": False,
                "channel_limits": limits,
                "valid_pixels": int(valid_rgb.sum()),
            }
        )
    v = profiles["VNIR"]
    ndvi = ratio(bands["3N"] - bands["2"], bands["3N"] + bands["2"])
    ndwi = ratio(bands["1"] - bands["3N"], bands["1"] + bands["3N"])
    optical_basis = (
        "surface_reflectance"
        if any(band in corrected for band in ("1", "2", "3N"))
        else "toa_reflectance"
    )
    if requested is None or "VNIR_NDVI" in requested:
        write(
            "VNIR_NDVI",
            ndvi,
            v,
            group="ASTER quality",
            units="NDVI",
            quantity="ndvi",
            formula="(R3N-R2)/(R3N+R2)",
            basis=optical_basis,
            source_bands=("3N", "2"),
            screening="finite positive denominator and analysis boundary",
        )
    qa = np.zeros(ndvi.shape, dtype="uint8")
    qa[~np.isfinite(ndvi)] |= 1
    qa[ndvi > vegetation_ndvi] |= 2
    qa[(ndwi > 0.2) & (bands["3N"] < 0.15)] |= 4
    qa[bands["3N"] < 0.08] |= 8
    qa[(bands["1"] > 0.35) & (bands["2"] > 0.35) & (bands["3N"] > 0.35)] |= 16
    write_index_raster(
        qa,
        v,
        output / "ASTER_VNIR_QA_Bits.tif",
        unit="bitfield",
        description="ASTER VNIR heuristic QA bits",
        metadata=scientific_metadata(
            v,
            quantity="quality_flags",
            formula="recorded bitwise VNIR screening flags",
            basis=optical_basis,
            source_bands=("1", "2", "3N"),
            screening="heuristic VNIR screening, not a validated provider cloud classification",
        ),
    )
    products.append(
        {
            "path": str(output / "ASTER_VNIR_QA_Bits.tif"),
            "name": "ASTER VNIR QA bits",
            "group": "ASTER quality",
            "units": "bitfield",
            "pixel_m": abs(v["transform"].a),
            "visible": False,
        }
    )
    # Require all contributing VNIR pixels to pass the screen; no interpolation over exclusions.
    valid = {"VNIR": qa == 0}
    # Every index is screened by the VNIR flags, so the share of the ground each flag took, among
    # the pixels with a valid NDVI (those inside the analysis boundary and not fill), says why a
    # scene has little or nothing to map (a summer scene over green steppe, say).
    measured = np.isfinite(ndvi)
    shares = "; ".join(
        f"{qa_bits[str(bit)]} {100 * np.mean((qa[measured] & bit) > 0):.1f} %"
        for bit in (2, 4, 8, 16)
        if measured.any() and ((qa[measured] & bit) > 0).any()
    )
    if not valid["VNIR"].any():
        from mining_pipeline.core.remote_sensing.satellite_common import NoUsableData

        raise NoUsableData(
            "no pixel inside the analysis boundary passes the VNIR screen, so the scene has no "
            "spectral indicator: " + (shares or "no pixel with a valid NDVI")
        )
    for telescope in ("SWIR", "TIR"):
        if telescope not in profiles:
            continue
        valid[telescope] = resample((qa == 0).astype("float32"), v, profiles[telescope]) >= 0.999
    passing = 100 * np.mean(valid["VNIR"][measured]) if measured.any() else 0.0
    cells = ", ".join(
        f"{int(valid[telescope].sum())} {telescope} cells"
        for telescope in ("SWIR", "TIR")
        if telescope in valid
    )
    screen_note = (
        f"; {passing:.1f} % of the VNIR pixels with a valid NDVI pass the VNIR screen"
        + (f" ({shares})" if shares else "")
        + ", and an index is kept only where every VNIR pixel of its cell passes"
        + (f", which holds in {cells}" if cells else "")
    )
    source_scene = {
        "acquisition_date": metadata["CALENDARDATE"],
        "solar_direction": metadata["SOLARDIRECTION"],
        "source_sha256": source_hash,
        "swir_available": swir_available,
        "execution_policy": gpu.execution_policy(
            spectral_backend, device_ordinal=gpu_device_ordinal
        ),
        "external_tools": {path.name: sha256_file(path) for path in (info, warp)},
    }
    canonical = _canonical_sources(hdf, output, products, source_scene)
    _publish_scientific_contracts(hdf, output, products, source_scene, canonical=canonical)
    expected_bands = set(bands)
    bands.clear()
    bands = _canonical_index_bands(products, expected_bands)
    indices, execution = gpu.compute_spectral_indices(
        bands,
        evaluator=partial(spectral_indices, products=indices_requested)
        if indices_requested is not None
        else spectral_indices,
        backend=spectral_backend,
        device_budget_bytes=gpu_memory_budget_bytes,
        device_ordinal=gpu_device_ordinal,
        required_bands=tuple(bands) if requested is not None else None,
    )
    statistics, polygons, masks = [], [], {}
    for name, (values, formula, telescope) in indices.items():
        values = np.where(valid[telescope], values, np.nan)
        source_bands = tuple(
            band
            for band in bands
            if ("VNIR" if band in ("1", "2", "3N") else "SWIR" if band in ESUN else "TIR")
            == telescope
        )
        basis = (
            "at_sensor_radiance"
            if telescope == "TIR"
            else "surface_reflectance"
            if any(band in corrected for band in source_bands)
            else "toa_reflectance"
        )
        write(
            name,
            values,
            profiles[telescope],
            group="ASTER spectral indicators",
            formula=formula,
            basis=basis,
            source_bands=source_bands,
            screening="heuristic VNIR QA flags must be zero; coarser telescope pixels require >=99.9% passing VNIR coverage",
        )
        finite = values[np.isfinite(values)]
        threshold = float(np.percentile(finite, percentile))
        hit = np.isfinite(values) & (values > threshold)
        masks[name] = hit
        statistics.append(
            {
                "index": name,
                "formula": formula,
                "telescope": telescope,
                "percentile": percentile,
                "threshold": threshold,
                "valid_pixels": int(finite.size),
                "high_pixels": int(hit.sum()),
            }
        )
    support, coincidence_left_out = (
        _coincident_groups(masks, bands, valid, profiles, swir_available)
        if coincidence
        else (None, None)
    )
    if support is not None:
        t = profiles["TIR"]
        write(
            COINCIDENCE,
            support,
            t,
            group="ASTER spectral indicators",
            units="0-3 spectral groups",
            visible=False,
            quantity="spectral_group_count",
            formula="ferric+hydroxyl+quartz; optical anomalous occupancy>=25%, counted on thermal grid",
            basis="mixed calibrated spectral groups; correlated evidence",
            source_bands=tuple(bands),
            screening="heuristic VNIR QA and required finite telescope bands",
        )
        high = (support >= 2).astype("uint8")
        for geometry, value in shapes(high, mask=high.astype(bool), transform=t["transform"]):
            geom = shape(geometry).intersection(aoi)
            if value and geom.area >= min_area_m2:
                polygons.append(
                    {
                        "area_ha": geom.area / 10000,
                        "interpretation": "Coincident spectral response; alteration hypothesis, not mineral identification",
                        "evidence_family": "remote_sensing",
                        "geometry": geom,
                    }
                )
    polygons.sort(key=lambda r: (-r["area_ha"], r["geometry"].centroid.x))
    for i, row in enumerate(polygons, 1):
        row["alteration_id"] = f"ALT-{i:03d}"
    frame = gpd.GeoDataFrame(
        pd.DataFrame(
            polygons,
            columns=["area_ha", "interpretation", "evidence_family", "geometry", "alteration_id"],
        ),
        geometry="geometry",
        crs=epsg,
    )  # ty: ignore[no-matching-overload]
    scene = {
        "requested_products": list(requested) if requested is not None else None,
        "coincidence_analysis": "not_requested"
        if not coincidence
        else "left_out"
        if coincidence_left_out
        else "performed",
        **({"coincidence_left_out": coincidence_left_out} if coincidence_left_out else {}),
        "acquisition_date": metadata["CALENDARDATE"],
        "scene_cloud_percent": metadata.get("SCENECLOUDCOVERAGE"),
        "calibration": calibration,
        "corrected_products": corrected_provenance,
        "optical_basis": {
            t: "surface reflectance"
            if any(p["band"] in channels for p in corrected_provenance)
            else "TOA reflectance"
            for t, channels in (
                ("VNIR", ("1", "2", "3N")),
                ("SWIR", ("4", "5", "6", "7", "8", "9")),
            )
            if t in profiles
        },
        "swir_available": swir_available,
        "swir_saturation_advisory": swir_advisory,
        "data_gaps": [SWIR_SATURATION_QUALIFICATION]
        if swir_advisory
        else []
        if swir_available
        else [
            "Post-March-2008 SWIR excluded; hydroxyl and carbonate optical responses unavailable"
        ],
        "solar_direction": metadata["SOLARDIRECTION"],
        "esun": ESUN,
        "source_sha256": source_hash,
        "source_bytes": hdf.stat().st_size,
        "statistics": statistics,
        "polygons": len(frame),
        "qa_bits": qa_bits,
        "notes": [
            "Optical indices use declared surface-reflectance products where supplied, otherwise L1B TOA reflectance. No atmospheric or terrain correction is claimed for TOA bands.",
            "SWIR crosstalk correction is not documented in this scene metadata; no unverified correction is asserted.",
            "TIR indices use at-sensor radiance at 90 m, not surface emissivity or mineral abundance.",
            "Supplied AST_05 emissivity bands are delivered separately; radiance-based lithologic formulae are not silently applied to emissivity.",
            "Thresholds are relative to screened pixels in the supplied analysis boundary. Spectral groups are correlated, not independent exploration evidence.",
            "Coincidence: at least two of ferric, hydroxyl-group, quartz responses; optical responses occupy >=25% of a thermal pixel; minimum polygon area configured.",
            "Cloud, water, vegetation and shadow screening is heuristic; no validated pixel cloud product was supplied.",
            "L1B geolocation is warped using scene ground-control points; no terrain orthorectification or subpixel field registration is asserted.",
        ],
        "references": REFERENCES,
        "execution": execution,
        "execution_policy": source_scene["execution_policy"],
        "external_tools": source_scene["external_tools"],
    }
    if requested is not None:
        missing = set(requested) - {Path(item["path"]).stem for item in products}
        if coincidence_left_out:
            missing.discard(COINCIDENCE)
        if missing:
            raise ValueError(
                f"Requested ASTER products lack their declared source inputs: {sorted(missing)}"
            )
    scene.update(_publish_scientific_contracts(hdf, output, products, scene, canonical=canonical))
    (output / "ASTER_Processing.json").write_text(json.dumps(scene, indent=2), encoding="utf-8")
    return products, frame, scene
