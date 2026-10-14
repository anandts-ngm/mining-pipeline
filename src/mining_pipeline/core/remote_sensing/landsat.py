"""Local Landsat 8/9 Collection 2 Level-2 observations on their delivered grid."""

from __future__ import annotations

import json
import math
import re
import tempfile
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from datetime import date
from importlib.metadata import version
from pathlib import Path

import numpy as np
import rasterio
from rasterio.enums import MaskFlags

from mining_pipeline.core.datasets.directory_transaction import install_directory
from mining_pipeline.core.datasets.fingerprints import sha256_file, sha256_value
from mining_pipeline.core.datasets.run_artifacts import has_symlink_component
from mining_pipeline.core.datasets.scientific_contract import (
    HashedAsset,
    QualityDeclaration,
    QuantityDeclaration,
    ScientificDatasetContract,
    ScientificProvenance,
    SoftwareVersion,
    SpatialDeclaration,
    UncertaintyDeclaration,
    canonical_parameters,
)
from mining_pipeline.core.remote_sensing.spectral_contract import (
    Quantity,
    SpectralBand,
    SpectralProcessing,
    SpectralStage,
    bind_spectral_processing,
    require_spectral_processing,
)
from mining_pipeline.core.spatial.raster_writers import is_cog, write_cog
from mining_pipeline.core.spatial.sidecars import find_sidecars

_MANIFEST = "Landsat_Scene.json"
_VERSION = 2
_GUIDE = "https://www.usgs.gov/media/files/landsat-8-9-collection-2-level-2-science-product-guide"
_TERMS = "https://www.usgs.gov/faqs/are-there-any-restrictions-use-or-redistribution-landsat-data"
_BAND_REFERENCE = "https://www.usgs.gov/faqs/what-are-band-designations-landsat-satellites"
_WAVELENGTHS = {
    "SR_B1": (0.43, 0.45),
    "SR_B2": (0.45, 0.51),
    "SR_B3": (0.53, 0.59),
    "SR_B4": (0.64, 0.67),
    "SR_B5": (0.85, 0.88),
    "SR_B6": (1.57, 1.65),
    "SR_B7": (2.11, 2.29),
    "ST_B10": (10.6, 11.19),
    "ST_TRAD": (10.6, 11.19),
}
_QUANTITIES: dict[str, Quantity] = {
    **{f"SR_B{i}": "surface_reflectance" for i in range(1, 8)},
    "QA_PIXEL": "quality_flags",
    "QA_RADSAT": "quality_flags",
    "SR_QA_AEROSOL": "quality_flags",
    "ST_B10": "surface_temperature",
    "ST_QA": "thermal_uncertainty",
    "ST_TRAD": "at_sensor_radiance",
    "ST_URAD": "atmospheric_radiance",
    "ST_DRAD": "atmospheric_radiance",
    "ST_ATRAN": "atmospheric_transmittance",
    "ST_EMIS": "surface_emissivity",
    "ST_EMSD": "emissivity_uncertainty",
    "ST_CDIST": "cloud_distance",
}
_QA_KEYS = {
    "QA_PIXEL": "FILE_NAME_QUALITY_L1_PIXEL",
    "QA_RADSAT": "FILE_NAME_QUALITY_L1_RADIOMETRIC_SATURATION",
    "SR_QA_AEROSOL": "FILE_NAME_QUALITY_L2_AEROSOL",
}
_THERMAL_KEYS = {
    "ST_B10": "FILE_NAME_BAND_ST_B10",
    "ST_QA": "FILE_NAME_QUALITY_L2_SURFACE_TEMPERATURE",
    "ST_TRAD": "FILE_NAME_THERMAL_RADIANCE",
    "ST_URAD": "FILE_NAME_UPWELL_RADIANCE",
    "ST_DRAD": "FILE_NAME_DOWNWELL_RADIANCE",
    "ST_ATRAN": "FILE_NAME_ATMOSPHERIC_TRANSMITTANCE",
    "ST_EMIS": "FILE_NAME_EMISSIVITY",
    "ST_EMSD": "FILE_NAME_EMISSIVITY_STDEV",
    "ST_CDIST": "FILE_NAME_CLOUD_DISTANCE",
}
_INTERMEDIATES = {
    "ST_QA": (0.01, "K", 32767),
    "ST_TRAD": (0.001, "W m-2 sr-1 um-1", 22000),
    "ST_URAD": (0.001, "W m-2 sr-1 um-1", 28000),
    "ST_DRAD": (0.001, "W m-2 sr-1 um-1", 28000),
    "ST_ATRAN": (0.0001, "1", 10000),
    "ST_EMIS": (0.0001, "1", 10000),
    "ST_EMSD": (0.0001, "1", 10000),
    "ST_CDIST": (0.01, "km", 24000),
}


@dataclass(frozen=True)
class QAPolicy:
    mask_snow: bool = True
    mask_water: bool = False
    reject_medium_cloud: bool = True
    mask_terrain_occlusion: bool = True
    mask_high_aerosol: bool = True
    maximum_temperature_uncertainty_k: float | None = None

    def __post_init__(self):
        for name in (
            "mask_snow",
            "mask_water",
            "reject_medium_cloud",
            "mask_terrain_occlusion",
            "mask_high_aerosol",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a boolean")
        threshold = self.maximum_temperature_uncertainty_k
        if threshold is not None and (
            isinstance(threshold, bool) or not math.isfinite(threshold) or threshold <= 0
        ):
            raise ValueError("temperature uncertainty ceiling must be finite and positive")


@dataclass(frozen=True)
class LandsatScene:
    directory: Path
    manifest: dict
    cache_reused: bool = False


def _codes(values, maximum=65535):
    values = np.asarray(values)
    if (
        not np.issubdtype(values.dtype, np.integer)
        or np.issubdtype(values.dtype, np.bool_)
        or np.any(values < 0)
        or np.any(values > maximum)
    ):
        raise ValueError("QA values must be unsigned integral product codes")
    return values.astype("uint16", copy=False)


def qa_valid(pixel, saturation, band, *, aerosol=None, policy: QAPolicy = QAPolicy()):
    """Band-specific saturation; TIRS has no assigned saturation bit in QA_RADSAT."""
    pixel, saturation = _codes(pixel), _codes(saturation)
    if pixel.shape != saturation.shape:
        raise ValueError("QA arrays must share a grid")
    if band not in {*(f"SR_B{i}" for i in range(1, 8)), *_THERMAL_KEYS}:
        raise ValueError(f"unsupported Landsat band: {band}")
    excluded = 1 | 2 | 4 | 8 | 16
    if policy.mask_snow:
        excluded |= 32
    if policy.mask_water:
        excluded |= 128
    valid = (pixel & excluded) == 0
    confidence = (pixel >> 8) & 3
    valid &= confidence < (2 if policy.reject_medium_cloud else 3)
    for shift in (10, 14):
        valid &= ((pixel >> shift) & 3) != 3
    if policy.mask_snow:
        valid &= ((pixel >> 12) & 3) != 3
    if policy.mask_terrain_occlusion:
        valid &= (saturation & 2048) == 0
    if band.startswith("SR_B"):
        valid &= (saturation & (1 << (int(band[-1]) - 1))) == 0
        if aerosol is not None:
            aerosol = _codes(aerosol, 255)
            if aerosol.shape != pixel.shape:
                raise ValueError("aerosol QA must share the delivered grid")
            valid &= (aerosol & 1) == 0
            if policy.mask_high_aerosol:
                valid &= ((aerosol >> 6) & 3) != 3
    return valid


def _scale(dn, scale, offset, *, minimum, maximum, valid=None):
    values = np.asarray(dn)
    if not np.issubdtype(values.dtype, np.integer) or np.issubdtype(values.dtype, np.bool_):
        raise ValueError("Landsat stored science values must be integral digital numbers")
    if not np.isfinite([scale, offset]).all() or scale <= 0:
        raise ValueError("calibration coefficients must be finite with positive scale")
    usable = np.isfinite(values) & (values >= minimum) & (values <= maximum)
    if valid is not None:
        valid = np.asarray(valid, dtype=bool)
        if valid.shape != values.shape:
            raise ValueError("validity mask differs from the science band grid")
        usable &= valid
    return np.where(usable, values.astype("float64") * scale + offset, np.nan)


def surface_reflectance(dn, *, valid=None, scale=0.0000275, offset=-0.2):
    """Keep negative and >1 retrievals; a nominal-range mask records these artifacts."""
    return _scale(dn, scale, offset, minimum=1, maximum=65455, valid=valid)


def surface_temperature(dn, *, valid=None, scale=0.00341802, offset=149.0):
    return _scale(dn, scale, offset, minimum=1, maximum=65535, valid=valid)


def thermal_intermediate(dn, band, *, valid=None):
    if band not in _INTERMEDIATES:
        raise ValueError(f"unsupported thermal intermediate: {band}")
    scale, _, maximum = _INTERMEDIATES[band]
    return _scale(dn, scale, 0, minimum=0, maximum=maximum, valid=valid)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate metadata key: {key}")
        result[key] = value
    return result


def read_metadata(path: Path) -> dict:
    """Keep nested L1/L2 groups separate; never flatten competing calibration keys."""
    text = Path(path).read_text(encoding="utf-8-sig")
    if text.lstrip().startswith("{"):
        document = json.loads(text, object_pairs_hook=_unique)
    else:
        document, stack = {}, []
        current = document
        finished = False
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if line == "END":
                if stack:
                    raise ValueError("unclosed Landsat metadata group")
                finished = True
                continue
            if finished or "=" not in line:
                raise ValueError("invalid Landsat metadata record")
            key, raw = (part.strip() for part in line.split("=", 1))
            if key == "END_GROUP":
                if not stack or stack[-1][0] != raw:
                    raise ValueError("mismatched Landsat metadata group")
                _, current = stack.pop()
                continue
            if key == "GROUP":
                if raw in current:
                    raise ValueError(f"duplicate metadata group: {raw}")
                child = {}
                current[raw] = child
                stack.append((raw, current))
                current = child
            else:
                if key in current:
                    raise ValueError(f"duplicate metadata key: {key}")
                current[key] = json.loads(raw) if raw.startswith('"') else raw
        if stack or not finished:
            raise ValueError("incomplete Landsat metadata")
    root = document.get("LANDSAT_METADATA_FILE") if isinstance(document, dict) else None
    if not isinstance(root, dict):
        raise ValueError("metadata must contain LANDSAT_METADATA_FILE")
    return root


def _group(metadata, name):
    result = metadata.get(name)
    if not isinstance(result, dict):
        raise ValueError(f"missing Landsat metadata group: {name}")
    return result


def _coefficients(group, prefix, band, scale, offset):
    try:
        supplied = (
            float(group[f"{prefix}_MULT_BAND_{band}"]),
            float(group[f"{prefix}_ADD_BAND_{band}"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"missing Level-2 calibration for band {band}") from exc
    if not all(
        math.isclose(value, expected, rel_tol=1e-9, abs_tol=1e-12)
        for value, expected in zip(supplied, (scale, offset), strict=True)
    ):
        raise ValueError(f"unsupported Collection 2 Level-2 calibration for band {band}")
    return supplied


def _discover(metadata_path, metadata, products=None):
    contents, attributes = (
        _group(metadata, "PRODUCT_CONTENTS"),
        _group(metadata, "IMAGE_ATTRIBUTES"),
    )
    spacecraft, level = attributes.get("SPACECRAFT_ID"), contents.get("PROCESSING_LEVEL")
    if spacecraft not in {"LANDSAT_8", "LANDSAT_9"} or attributes.get("SENSOR_ID") != "OLI_TIRS":
        raise ValueError("only Landsat 8/9 OLI_TIRS is supported")
    if level not in {"L2SP", "L2SR"} or str(contents.get("COLLECTION_NUMBER")) not in {"2", "02"}:
        raise ValueError("only Collection 2 L2SP or L2SR products are supported")
    product_id = contents.get("LANDSAT_PRODUCT_ID", "")
    if not isinstance(product_id, str) or not re.fullmatch(
        r"LC0[89]_L2(SP|SR)_\d{6}_\d{8}_\d{8}_02_T[12]", product_id
    ):
        raise ValueError("invalid Collection 2 Level-2 product ID")
    if product_id[:4] != "LC0" + spacecraft[-1] or product_id.split("_")[1] != level:
        raise ValueError("product identity conflicts with spacecraft/processing level")
    acquired = date.fromisoformat(str(attributes.get("DATE_ACQUIRED")))
    if acquired.strftime("%Y%m%d") != product_id.split("_")[3]:
        raise ValueError("acquisition date conflicts with product identity")
    assets, gaps = {}, []
    for band, key in {
        **{f"SR_B{i}": f"FILE_NAME_BAND_{i}" for i in range(1, 8)},
        **_QA_KEYS,
        **_THERMAL_KEYS,
    }.items():
        filename = contents.get(key)
        if filename is None:
            gaps.append(f"{band}: not declared in product metadata")
            continue
        if (
            not isinstance(filename, str)
            or filename.casefold() != f"{product_id}_{band}.tif".casefold()
        ):
            raise ValueError(f"asset filename conflicts with product identity: {band}")
        path = metadata_path.parent / filename
        if (
            has_symlink_component(path)
            or path.is_symlink()
            or path.resolve().parent != metadata_path.parent.resolve()
        ):
            raise ValueError(f"asset escapes the local scene: {band}")
        if path.is_file():
            assets[band] = path
        else:
            gaps.append(f"{band}: declared file is unavailable locally")
    if products is not None:
        chosen = set(products)
        if not chosen or chosen - assets.keys():
            raise ValueError(
                f"requested Landsat products are missing: {sorted(chosen - assets.keys())}"
            )
        dependencies = _product_dependencies(chosen, assets)
        assets = {band: path for band, path in assets.items() if band in dependencies}
    for required in ("QA_PIXEL", "QA_RADSAT"):
        if required not in assets:
            raise ValueError(f"mandatory Landsat QA asset is missing: {required}")
    if products is None and not any(band.startswith("SR_B") for band in assets):
        raise ValueError("local scene contains no declared surface-reflectance bands")
    if level == "L2SP" and "ST_B10" in assets and "ST_QA" not in assets:
        raise ValueError("surface temperature requires its supplied ST_QA uncertainty")
    calibration = {}
    for band in assets:
        if band.startswith("SR_B"):
            calibration[band] = _coefficients(
                _group(metadata, "LEVEL2_SURFACE_REFLECTANCE_PARAMETERS"),
                "REFLECTANCE",
                band[-1],
                0.0000275,
                -0.2,
            )
        elif band == "ST_B10" and level == "L2SP":
            calibration[band] = _coefficients(
                _group(metadata, "LEVEL2_SURFACE_TEMPERATURE_PARAMETERS"),
                "TEMPERATURE",
                "ST_B10",
                0.00341802,
                149,
            )
    return product_id, level, assets, gaps, calibration


def _product_dependencies(products, available):
    dependencies = set(products) | {"QA_PIXEL", "QA_RADSAT"}
    if any(band.startswith("SR_B") for band in products) and "SR_QA_AEROSOL" in available:
        dependencies.add("SR_QA_AEROSOL")
    if "ST_B10" in products:
        dependencies.add("ST_QA")
    if "ST_EMIS" in products and "ST_EMSD" in available:
        dependencies.add("ST_EMSD")
    return dependencies


def select_products(
    metadata_path: Path, products: Sequence[str] | None = None, *, profile: str = "essentials"
) -> tuple[str, ...] | None:
    from mining_pipeline.core.remote_sensing.satellite_common import NoUsableData
    from mining_pipeline.core.remote_sensing.satellite_common import select_products as choose

    if products is None and profile == "all":
        return None
    metadata_path = Path(metadata_path).resolve()
    contents = _group(read_metadata(metadata_path), "PRODUCT_CONTENTS")
    mapping = {
        **{f"SR_B{i}": f"FILE_NAME_BAND_{i}" for i in range(1, 8)},
        **_QA_KEYS,
        **_THERMAL_KEYS,
    }
    available = [
        band
        for band, key in mapping.items()
        if contents.get(key) and (metadata_path.parent / contents[key]).is_file()
    ]
    essentials = [band for band in available if band.startswith("SR_B") and band != "SR_B1"]
    essentials = essentials or [band for band in available if band.startswith("SR_B")]
    specification = {"product_profile": profile}
    if products is not None:
        specification["products"] = list(products)
    requested = choose(specification, available, essentials)
    if not requested:
        raise NoUsableData(
            "No optical reflectance products are available for the Landsat essentials profile"
        )
    return tuple(name for name in available if name in requested)


def scene_files(metadata_path: Path, *, products: Sequence[str] | None = None) -> tuple[Path, ...]:
    """Inventory local metadata-declared transport assets without requiring complete science data."""
    metadata_path = Path(metadata_path).absolute()
    if has_symlink_component(metadata_path):
        raise ValueError("Landsat metadata cannot use a symlink")
    metadata_path = metadata_path.resolve()
    metadata = read_metadata(metadata_path)
    if products is not None:
        _, _, assets, _, _ = _discover(metadata_path, metadata, products)
        return tuple(
            dict.fromkeys(
                [
                    metadata_path,
                    *(
                        member
                        for path in assets.values()
                        for member in (path, *find_sidecars(path))
                    ),
                ]
            )
        )
    contents = _group(metadata, "PRODUCT_CONTENTS")
    product_id = contents.get("LANDSAT_PRODUCT_ID")
    if not isinstance(product_id, str) or not re.fullmatch(
        r"LC0[89]_(?:L1TP|L1GT|L1GS|L2SP|L2SR)_\d{6}_\d{8}_\d{8}_02_T[12]", product_id
    ):
        raise ValueError("invalid local Landsat Collection 2 product identity")
    members = {metadata_path}
    for key, filename in contents.items():
        if not key.startswith("FILE_NAME_"):
            continue
        if (
            not isinstance(filename, str)
            or Path(filename).name != filename
            or any(character in filename for character in "/\\:")
            or not filename.casefold().startswith(product_id.casefold() + "_")
        ):
            raise ValueError(f"Landsat declared asset escapes its scene identity: {key}")
        path = metadata_path.parent / filename
        if has_symlink_component(path) or path.resolve().parent != metadata_path.parent:
            raise ValueError(f"Landsat declared asset escapes its local scene: {key}")
        if path.exists():
            if not path.is_file():
                raise ValueError(f"Landsat declared asset is not a regular file: {key}")
            members.add(path)
    return (metadata_path, *sorted(members - {metadata_path}))


def _grid(dataset):
    from pyproj import CRS

    if dataset.count != 1 or dataset.crs is None or not dataset.crs.is_projected:
        raise ValueError("Landsat assets require one band and a declared projected CRS")
    if any(axis.unit_conversion_factor != 1 for axis in CRS(dataset.crs).axis_info):
        raise ValueError("Landsat horizontal CRS axes must use metres")
    if not dataset.transform.is_rectilinear or not np.isfinite(tuple(dataset.transform)).all():
        raise ValueError("Landsat delivered grid must have a finite affine transform")
    if not np.allclose(dataset.res, [30, 30], rtol=0, atol=1e-6):
        raise ValueError("Collection 2 L2 assets must use the delivered 30 metre grid")
    return dataset.crs, dataset.transform, dataset.width, dataset.height


def _metadata_grid(metadata, grid):
    from pyproj import CRS

    projection = metadata.get("PROJECTION_ATTRIBUTES")
    if projection is None:
        return
    if not isinstance(projection, dict):
        raise ValueError("invalid Landsat projection metadata")
    crs = CRS(grid[0])
    geodetic = crs.geodetic_crs
    if projection.get("DATUM") is not None and (
        projection["DATUM"] != "WGS84"
        or geodetic is None
        or not geodetic.equals(CRS.from_epsg(4326), ignore_axis_order=True)
    ):
        raise ValueError("Landsat datum metadata conflicts with the raster CRS")
    if projection.get("MAP_PROJECTION") == "UTM":
        zone = crs.utm_zone
        if not zone or (
            "UTM_ZONE" in projection and float(projection["UTM_ZONE"]) != int(zone[:-1])
        ):
            raise ValueError("Landsat UTM metadata conflicts with the raster CRS")
    expected = {
        "GRID_CELL_SIZE_REFLECTIVE": 30,
        "GRID_CELL_SIZE_THERMAL": 30,
        "REFLECTIVE_LINES": grid[3],
        "REFLECTIVE_SAMPLES": grid[2],
        "THERMAL_LINES": grid[3],
        "THERMAL_SAMPLES": grid[2],
    }
    for name, value in expected.items():
        if name in projection and float(projection[name]) != value:
            raise ValueError(
                f"Landsat projection metadata conflicts with the delivered grid: {name}"
            )


def _source_valid(dataset, window, *, zero_is_valid=False):
    if (
        zero_is_valid
        and dataset.nodata == 0
        and MaskFlags.per_dataset not in dataset.mask_flag_enums[0]
    ):
        return np.ones((int(window.height), int(window.width)), dtype=bool)
    return dataset.read_masks(1, window=window) != 0


def _native_resolution(band):
    if band in {"ST_B10", "ST_TRAD", "ST_EMIS", "ST_EMSD"}:
        return 100.0
    if not band.startswith("ST_") or band == "ST_CDIST":
        return 30.0
    return None


def _spectral_band(band, source):
    wavelength = _WAVELENGTHS.get(band)
    return SpectralBand(
        band_id=band,
        region="SWIR"
        if band in {"SR_B6", "SR_B7"}
        else "VNIR"
        if band.startswith("SR_B")
        else "TIR"
        if band.startswith("ST_") and band != "ST_CDIST"
        else None,
        radiometric_quantity=_QUANTITIES[band],
        source_asset_sha256=source["sha256"],
        source_record_locator=f"{Path(source['path']).name}:band=1;product_band={band}",
        wavelength_range_um=wavelength,
        wavelength_basis=f"Nominal Landsat 8/9 OLI/TIRS band range: {_BAND_REFERENCE}"
        if wavelength is not None
        else None,
        native_resolution_m=_native_resolution(band),
        role="quality" if band in _QA_KEYS else "science" if wavelength else "auxiliary",
    )


def _spectral_processing(band, record, *, metadata, sources):
    attributes = _group(metadata, "IMAGE_ATTRIBUTES")
    contents = _group(metadata, "PRODUCT_CONTENTS")
    raw_qa = band in _QA_KEYS
    reflectance = band.startswith("SR_B")
    retrieved = reflectance or band == "ST_B10"
    acquired = str(attributes["DATE_ACQUIRED"])
    if attributes.get("SCENE_CENTER_TIME"):
        acquired += "T" + str(attributes["SCENE_CENTER_TIME"])
    return SpectralProcessing(
        sensor=f"{attributes['SPACECRAFT_ID']} {attributes['SENSOR_ID']}",
        source_product=contents["LANDSAT_PRODUCT_ID"],
        acquisition_time=acquired,
        processing_version=str(
            metadata.get("LEVEL2_PROCESSING_RECORD", {}).get("PROCESSING_SOFTWARE_VERSION")
            or "Collection 2"
        ),
        output_quantity=_QUANTITIES[band],
        bands=(_spectral_band(band, sources[band]),),
        stages=(
            SpectralStage(
                name="calibration",
                status="not_applicable" if raw_qa else "applied",
                basis="Provider bitfields are retained without radiometric scaling."
                if raw_qa
                else f"Decoded USGS Collection 2 Level-2 scale={record['calibration_scale']} and offset={record['calibration_offset']}; {_GUIDE}",
            ),
            SpectralStage(
                name="quality_mask",
                status="applied",
                basis="Provider source masks and QA_PIXEL fill screening; quality flags remain available."
                if raw_qa
                else "Provider source masks, QA_PIXEL cloud/shadow/snow policy and QA_RADSAT band/terrain policy; optical aerosol screening only when its asset exists; ST_B10 also requires ST_QA. Exact policy is retained in contract parameters.",
            ),
            SpectralStage(
                name="alignment",
                status="provider_applied",
                basis="All resolved assets must match the delivered 30 metre grid; no local resampling. Thermal 30 metre delivery retains 100 metre native sensor support where declared.",
            ),
            SpectralStage(
                name="atmospheric_correction",
                status="provider_applied" if retrieved else "not_applicable",
                basis="USGS Collection 2 Level-2 LaSRC surface-reflectance retrieval."
                if reflectance
                else "USGS Collection 2 Level-2 surface-temperature retrieval using atmospheric and emissivity inputs."
                if band == "ST_B10"
                else "This product is a retained QA flag or retrieval component; no additional surface correction is claimed.",
            ),
            SpectralStage(
                name="terrain_illumination_correction",
                status="not_applied" if reflectance else "not_applicable",
                basis="No local terrain-illumination correction; geometric terrain correction and terrain-occlusion QA do not establish a radiometric slope correction.",
            ),
            SpectralStage(
                name="emissivity_retrieval",
                status="provider_applied"
                if band in {"ST_B10", "ST_EMIS", "ST_EMSD"}
                else "not_applicable",
                basis="USGS retrieval uses ASTER GED emissivity adjusted for vegetation; no local temperature-emissivity separation or multispectral mineral-emissivity retrieval."
                if band in {"ST_B10", "ST_EMIS", "ST_EMSD"}
                else "No emissivity retrieval is performed for this quantity.",
            ),
        ),
        method="USGS Collection 2 Level-2 provider decoding and band-specific QA on the delivered grid",
        formula=None
        if raw_qa
        else f"physical = DN * {record['calibration_scale']} + {record['calibration_offset']}",
        limitations=(
            record["support_basis"],
            "Surface temperature and the single supplied emissivity field are not multispectral mineral-emissivity evidence; atmospheric and emissivity dependencies are not independent observations.",
            "Recorded calibration and QA do not establish mineral identity or independent scientific validation.",
        ),
    )


def _write_asset(
    staging,
    band,
    dataset,
    qa,
    saturation,
    aerosol,
    temperature_qa,
    calibration,
    policy,
    *,
    area=None,
):
    from mining_pipeline.core.remote_sensing.area import prepare_area, source_window
    from mining_pipeline.core.remote_sensing.area import valid_pixels as area_mask
    from mining_pipeline.core.remote_sensing.satellite_common import windows

    area = area or prepare_area(None, dataset.crs, dataset.transform, dataset.width, dataset.height)
    thermal = band.startswith("ST_")
    raw_qa = band in _QA_KEYS
    native_resolution = _native_resolution(band)
    unit = (
        "bitfield"
        if raw_qa
        else "1"
        if band.startswith("SR_")
        else "K"
        if band == "ST_B10"
        else _INTERMEDIATES[band][1]
    )
    dtype = dataset.dtypes[0] if raw_qa else "float32"
    plain = staging / f"_{band}.tif"
    product = staging / f"{band}.tif"
    profile = dict(
        dataset.profile,
        driver="GTiff",
        dtype=dtype,
        nodata=None if raw_qa else np.nan,
        width=int(area.window.width),
        height=int(area.window.height),
        transform=area.transform,
    )
    if not profile.get("tiled"):
        profile.pop("blockxsize", None)
    valid_pixels, nominal_outside = 0, 0
    with (
        rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True),
        rasterio.open(plain, "w", **profile) as output,
    ):
        output.set_band_description(1, band)
        output.set_band_unit(1, unit)
        output.update_tags(
            processing_level="Collection 2 Level-2",
            calibration_applied=str(not raw_qa),
            source_asset=str(dataset.name),
            source_band=band,
            native_resolution_m=str(native_resolution) if native_resolution else "unrecorded",
            support_kind="resampled sensor observations" if thermal else "sensor observations",
            temperature_uncertainty_basis="Supplied ST_QA in Kelvin; not an independently validated confidence interval"
            if band == "ST_QA"
            else "",
        )
        for local_window in windows(output.width, output.height):
            window = source_window(area, local_window)
            dn = dataset.read(1, window=window)
            pixel = qa.read(1, window=window)
            source_valid = _source_valid(dataset, window, zero_is_valid=band == "QA_RADSAT")
            source_valid &= area_mask(area, local_window)
            source_valid &= _source_valid(qa, window) & ((pixel & 1) == 0)
            if raw_qa:
                values = dn
                usable = source_valid
            else:
                valid = source_valid & _source_valid(saturation, window, zero_is_valid=True)
                aero = aerosol.read(1, window=window) if aerosol is not None else None
                valid &= qa_valid(
                    pixel, saturation.read(1, window=window), band, aerosol=aero, policy=policy
                )
                if aerosol is not None and not thermal:
                    valid &= _source_valid(aerosol, window)
                if band == "ST_B10":
                    uncertainty = thermal_intermediate(
                        temperature_qa.read(1, window=window),
                        "ST_QA",
                        valid=_source_valid(temperature_qa, window),
                    )
                    valid &= np.isfinite(uncertainty)
                    if policy.maximum_temperature_uncertainty_k is not None:
                        valid &= uncertainty <= policy.maximum_temperature_uncertainty_k
                    values = surface_temperature(
                        dn, valid=valid, scale=calibration[0], offset=calibration[1]
                    )
                elif thermal:
                    values = thermal_intermediate(dn, band, valid=valid)
                else:
                    values = surface_reflectance(
                        dn, valid=valid, scale=calibration[0], offset=calibration[1]
                    )
                    nominal_outside += int(
                        (np.isfinite(values) & ((values < 0) | (values > 1))).sum()
                    )
                usable = np.isfinite(values)
            valid_pixels += int(usable.sum())
            output.write(
                np.where(usable, values, 0 if raw_qa else np.nan).astype(dtype),
                1,
                window=local_window,
            )
            if raw_qa:
                output.write_mask(usable.astype("uint8") * 255, window=local_window)
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True):
        write_cog(
            plain,
            product,
            compress="DEFLATE",
            predictor="2" if raw_qa and dtype != "uint8" else None if raw_qa else "3",
            overview_resampling="NEAREST",
            num_threads="1",
        )
    plain.unlink()
    return {
        "file": product.name,
        "sha256": sha256_file(product),
        "units": unit,
        "valid_pixels": valid_pixels,
        "nominal_range_outside_pixels": nominal_outside,
        "native_resolution_m": native_resolution,
        "delivered_resolution_m": list(dataset.res),
        "calibration_scale": calibration[0]
        if calibration
        else _INTERMEDIATES[band][0]
        if thermal
        else None,
        "calibration_offset": calibration[1] if calibration else 0 if thermal else None,
        "uncertainty_product": "ST_QA" if band == "ST_B10" else None,
        "role": "quality flag"
        if raw_qa
        else "supplied uncertainty"
        if band == "ST_QA"
        else "derived observation",
        "nodata": "mask" if raw_qa else "NaN",
        "resampling": "none; source grid retained",
        "support_basis": (
            "TIRS has 100 metre native sampling; retrieval also depends on atmospheric and emissivity inputs"
            if band in {"ST_B10", "ST_TRAD"}
            else "ASTER GED emissivity support is 100 metres; temporal vegetation adjustment is provider-derived"
            if band in {"ST_EMIS", "ST_EMSD"}
            else "Derived auxiliary/uncertainty field; independent native support is not declared"
            if native_resolution is None
            else "Delivered optical/QA grid; quality flags and distance fields are not independent observations"
            if raw_qa or band == "ST_CDIST"
            else "OLI 30 metre native sampling"
        ),
    }


def load_scene(directory: Path, *, expected_fingerprint=None) -> LandsatScene:
    directory = Path(directory)
    if has_symlink_component(directory) or directory.is_symlink():
        raise ValueError("normalized Landsat directory cannot use a symlink or junction")
    manifest = json.loads(
        (directory / _MANIFEST).read_text(encoding="utf-8"), object_pairs_hook=_unique
    )
    if manifest.get("version") != _VERSION or manifest.get("family") != "landsat_collection2_l2":
        raise ValueError("unsupported normalized Landsat scene")
    bound = {key: value for key, value in manifest.items() if key != "generation_sha256"}
    if manifest.get("generation_sha256") != sha256_value(bound):
        raise ValueError("normalized Landsat manifest integrity differs")
    if manifest.get("fingerprint") != sha256_value(manifest["dependency"]):
        raise ValueError("normalized Landsat dependencies do not match their fingerprint")
    if expected_fingerprint is not None and manifest.get("fingerprint") != expected_fingerprint:
        raise ValueError("normalized Landsat dependencies changed")
    if not manifest.get("products"):
        raise ValueError("normalized Landsat scene has no products")
    if {path.name for path in directory.iterdir()} != {
        _MANIFEST,
        *(record["file"] for record in manifest["products"].values()),
    }:
        raise ValueError("normalized Landsat scene contains unrelated files")
    for band, record in manifest["products"].items():
        if band not in _QUANTITIES:
            raise ValueError(f"unsupported normalized Landsat band: {band}")
        name = record["file"]
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*\.tif", name) or has_symlink_component(
            directory / name
        ):
            raise ValueError("invalid normalized Landsat payload path")
        path = directory / name
        if sha256_file(path) != record["sha256"] or not is_cog(path):
            raise ValueError("normalized Landsat payload integrity differs")
        contract = ScientificDatasetContract.model_validate_json(
            json.dumps(record["scientific_contract"])
        )
        expected_band = _spectral_band(band, manifest["dependency"]["sources"][band])
        processing = require_spectral_processing(
            contract,
            output_quantities=(_QUANTITIES[band],),
            calibrated=band not in _QA_KEYS,
            screened=True,
            support=expected_band.role == "science",
        )
        contract.require_spatial(
            horizontal=True, support=expected_band.native_resolution_m is not None
        )
        if (
            processing.bands != (expected_band,)
            or processing.source_product != manifest["product_id"]
        ):
            raise ValueError("Landsat spectral declaration conflicts with the source band identity")
        if record["native_resolution_m"] != expected_band.native_resolution_m:
            raise ValueError("Landsat spectral support conflicts with native resolution")
        with rasterio.open(path) as raster:
            grid = _grid(raster)
            source_grid = manifest["dependency"].get("source_grid")
            if source_grid is None:
                _metadata_grid(manifest["metadata"], grid)
            else:
                from affine import Affine

                original = (
                    rasterio.crs.CRS.from_wkt(source_grid["crs_wkt"]),
                    Affine(*source_grid["transform"][:6]),
                    source_grid["width"],
                    source_grid["height"],
                )
                _metadata_grid(manifest["metadata"], original)
                column, row, width, height = manifest["source_window"]
                if (
                    min(column, row) < 0
                    or min(width, height) < 1
                    or column + width > original[2]
                    or row + height > original[3]
                ):
                    raise ValueError("Landsat crop exceeds its declared original grid")
                expected = (
                    original[0],
                    original[1] * Affine.translation(column, row),
                    width,
                    height,
                )
                if grid != expected:
                    raise ValueError("Landsat crop grid differs from its source window")
        expected_contract = _scientific_contract(
            band,
            record,
            manifest["products"],
            metadata=manifest["metadata"],
            grid=grid,
            dependency=manifest["dependency"],
            fingerprint=manifest["fingerprint"],
        )
        if contract.model_dump(mode="json") != expected_contract:
            raise ValueError(
                "normalized Landsat scientific contract conflicts with recorded processing"
            )
    return LandsatScene(directory, manifest)


def _scientific_contract(band, record, products, *, metadata, grid, dependency, fingerprint):
    uncertainty = UncertaintyDeclaration()
    if band == "ST_B10":
        uncertainty = UncertaintyDeclaration(
            kind="reported",
            unit="K",
            field="ST_QA",
            basis="USGS per-pixel surface-temperature uncertainty derived from uncertainty and cloud distance; no independent coverage probability is asserted.",
        )
    elif band == "ST_EMIS" and "ST_EMSD" in products:
        uncertainty = UncertaintyDeclaration(
            kind="standard_deviation",
            unit="1",
            field="ST_EMSD",
            basis="Supplied USGS emissivity standard-deviation field derived from ASTER GED.",
        )
    raw_qa = band in _QA_KEYS
    calibration_scale, calibration_offset = (
        record["calibration_scale"],
        record["calibration_offset"],
    )
    product_id = metadata["PRODUCT_CONTENTS"]["LANDSAT_PRODUCT_ID"]
    acquisition = "_".join([product_id[:4], *product_id.split("_")[2:4]])
    contract = ScientificDatasetContract(
        family="landsat_collection2_l2",
        representation="raster",
        evidence_kind="derived",
        quantities=(
            QuantityDeclaration(
                name=band,
                field=band,
                unit=record["units"],
                source_unit="bitfield" if raw_qa else "DN",
                calibration_scale=calibration_scale,
                calibration_offset=calibration_offset,
                calibration_applied=not raw_qa,
                uncertainty=uncertainty,
            ),
        ),
        spatial=SpatialDeclaration(
            source_crs=grid[0].to_wkt(),
            processing_crs=grid[0].to_wkt(),
            coordinate_convention="projected x,y; source raster affine retained",
            horizontal_unit="m",
            native_resolution=(float(record["native_resolution_m"]),) * 2
            if record["native_resolution_m"]
            else (),
            support_kind="grid",
        ),
        quality=QualityDeclaration(
            validity_fields=("raster_mask", "QA_PIXEL", "QA_RADSAT")
            if not raw_qa
            else ("raster_mask", "QA_PIXEL.fill"),
            support_fields=("native_resolution_m", "delivered_resolution_m"),
            support_status="recorded" if record["native_resolution_m"] else "unrecorded",
            decision_qualification="diagnostic_only",
            data_validation="conditional",
            limitations=(
                record["support_basis"],
                "Recorded product QA and calibration do not establish a mineral identity or independently validate temperature uncertainty.",
            ),
        ),
        acquisition_ids=(acquisition,),
        provenance=ScientificProvenance(
            source_id=sha256_value(
                {name: item["sha256"] for name, item in dependency["sources"].items()}
            ),
            source_components=tuple(
                HashedAsset(name=name, sha256=item["sha256"], path=item["path"])
                for name, item in dependency["sources"].items()
            ),
            payloads=tuple(
                HashedAsset(name=name, sha256=item["sha256"], path=item["file"])
                for name, item in products.items()
                if name == band
                or name in {"QA_PIXEL", "QA_RADSAT", "SR_QA_AEROSOL", record["uncertainty_product"]}
                or band == "ST_EMIS"
                and name == "ST_EMSD"
            ),
            reader_code=tuple(
                HashedAsset(name=name, sha256=digest) for name, digest in dependency["code"].items()
            ),
            software=tuple(
                SoftwareVersion(name=name, version=installed)
                for name, installed in dependency["software"].items()
            ),
            parameters_json=canonical_parameters(dependency["parameters"]),
            normalization_dependency_sha256=fingerprint,
        ),
    )
    return bind_spectral_processing(
        contract,
        _spectral_processing(band, record, metadata=metadata, sources=dependency["sources"]),
    ).model_dump(mode="json")


def normalize_scene(
    metadata_path: Path,
    output: Path,
    *,
    policy: QAPolicy = QAPolicy(),
    products: Sequence[str] | None = None,
    aoi=None,
) -> LandsatScene:
    """Calibrate every resolved science/QA asset and publish one recoverable generation."""
    metadata_path, output = Path(metadata_path).resolve(), Path(output)
    metadata = read_metadata(metadata_path)
    requested = tuple(products) if products is not None else None
    product_id, level, assets, gaps, calibration = _discover(metadata_path, metadata, requested)
    area_parameters = None
    if aoi is not None:
        if aoi.crs is None or aoi.empty or not aoi.geometry.is_valid.all():
            raise ValueError("Landsat AOI requires nonempty valid polygons and a CRS")
        area_parameters = {
            "crs": aoi.crs.to_wkt(),
            "geometry_wkb": aoi.geometry.union_all().normalize().wkb_hex,
        }
    if has_symlink_component(output) or output.is_symlink():
        raise ValueError("Landsat output cannot contain a symlink or junction")
    output = output.resolve()
    if any(path.is_relative_to(output) for path in [metadata_path, *assets.values()]):
        raise ValueError("normalized output cannot replace raw Landsat inputs")
    sources = {
        "metadata": {"path": str(metadata_path), "sha256": sha256_file(metadata_path)},
        **{band: {"path": str(path), "sha256": sha256_file(path)} for band, path in assets.items()},
    }
    with rasterio.open(assets["QA_PIXEL"]) as source_grid_reader:
        original_grid = _grid(source_grid_reader)
    _metadata_grid(metadata, original_grid)
    for band, path in assets.items():
        for companion in find_sidecars(path):
            if has_symlink_component(companion) or companion.resolve().parent != path.parent:
                raise ValueError(f"Landsat source dependency escapes its scene: {companion.name}")
            sources[f"{band}/{companion.name}"] = {
                "path": str(companion),
                "sha256": sha256_file(companion),
            }
    code_files = [
        Path(__file__),
        Path(install_directory.__code__.co_filename),
        Path(write_cog.__code__.co_filename),
        Path(sha256_value.__code__.co_filename),
        Path(find_sidecars.__code__.co_filename),
        Path(bind_spectral_processing.__code__.co_filename),
    ]
    code_files.append(Path(__file__).parents[1] / "datasets" / "scientific_contract.py")
    code_files.extend(Path(__file__).parent / name for name in ("area.py", "satellite_common.py"))
    software = {
        name: version(name)
        for name in ("mining-pipeline", "numpy", "rasterio", "pyproj", "pydantic")
    }
    software["gdal"] = rasterio.__gdal_version__
    dependency = {
        "source_grid": {
            "crs_wkt": original_grid[0].to_wkt(),
            "transform": list(original_grid[1]),
            "width": original_grid[2],
            "height": original_grid[3],
        },
        "sources": sources,
        "parameters": {
            **asdict(policy),
            "products": list(requested) if requested is not None else None,
            "area": area_parameters,
        },
        "software": software,
        "code": {path.name: sha256_file(path) for path in code_files},
        "version": _VERSION,
    }
    fingerprint = sha256_value(dependency)
    if output.is_dir() and (output / _MANIFEST).is_file():
        try:
            cached = load_scene(output, expected_fingerprint=fingerprint)
        except (ValueError, OSError, KeyError):
            pass
        else:
            return LandsatScene(output, cached.manifest, cache_reused=True)

    def destination_owned(destination):
        if not destination.exists() or not any(destination.iterdir()):
            return
        try:
            current = json.loads((destination / _MANIFEST).read_text(encoding="utf-8"))
            expected = {_MANIFEST, *(record["file"] for record in current["products"].values())}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValueError("output contains unrelated or unrecognized data") from exc
        if (
            current.get("product_id") != product_id
            or {p.name for p in destination.iterdir()} != expected
        ):
            raise ValueError("output contains another scene or unrelated files")

    destination_owned(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with (
        ExitStack() as stack,
        tempfile.TemporaryDirectory(prefix=".landsat-", dir=output.parent) as temporary,
    ):
        readers = {band: stack.enter_context(rasterio.open(path)) for band, path in assets.items()}
        grid = _grid(readers["QA_PIXEL"])
        for band, reader in readers.items():
            expected_dtype = (
                "uint8"
                if band == "SR_QA_AEROSOL"
                else "int16"
                if band in _INTERMEDIATES
                else "uint16"
            )
            if _grid(reader) != grid or reader.dtypes != (expected_dtype,):
                raise ValueError(f"Landsat asset grid or stored data type differs: {band}")
        _metadata_grid(metadata, grid)
        from mining_pipeline.core.remote_sensing.area import prepare_area

        area = prepare_area(aoi, grid[0], grid[1], grid[2], grid[3])
        grid = (grid[0], area.transform, int(area.window.width), int(area.window.height))
        staging = Path(temporary) / "scene"
        staging.mkdir()
        excluded = {
            band: "L2SR has no retrieved surface-temperature product"
            for band in assets
            if level == "L2SR" and band.startswith("ST_")
        }
        published = {}
        for band, dataset in readers.items():
            if band in excluded:
                continue
            published[band] = _write_asset(
                staging,
                band,
                dataset,
                readers["QA_PIXEL"],
                readers["QA_RADSAT"],
                readers.get("SR_QA_AEROSOL"),
                readers.get("ST_QA"),
                calibration.get(band),
                policy,
                area=area,
            )
        for band, record in published.items():
            record["scientific_contract"] = _scientific_contract(
                band,
                record,
                published,
                metadata=metadata,
                grid=grid,
                dependency=dependency,
                fingerprint=fingerprint,
            )
        science_valid = sum(
            item["valid_pixels"]
            for band, item in published.items()
            if band.startswith("SR_B") or band == "ST_B10"
        )
        if not science_valid and aoi is not None:
            from mining_pipeline.core.remote_sensing.satellite_common import NoUsableData

            raise NoUsableData(
                "Landsat selected observations have no quality-valid pixels inside the declared area"
            )
        manifest = {
            "version": _VERSION,
            "family": "landsat_collection2_l2",
            "product_id": product_id,
            "processing_level": level,
            "fingerprint": fingerprint,
            "dependency": dependency,
            "status": "VALID_DATA" if science_valid else "EMPTY_VALID_DATA",
            "empty_reason": None
            if science_valid
            else "All resolved science pixels were fill, outside source masks, or rejected by the recorded QA/uncertainty policy.",
            "products": published,
            "source_hashes": sources,
            "data_gaps": gaps,
            "excluded_assets": excluded,
            "requested_products": list(requested) if requested is not None else None,
            "source_window": [
                int(area.window.col_off),
                int(area.window.row_off),
                int(area.window.width),
                int(area.window.height),
            ],
            "metadata": metadata,
            "spatial": {
                "crs_wkt": grid[0].to_wkt(),
                "epsg": grid[0].to_epsg(),
                "transform": list(grid[1]),
                "width": grid[2],
                "height": grid[3],
                "axis_convention": "projected x,y; raster affine retained",
                "vertical_datum": "not applicable to spectral observations",
                "grid_resolution_m": [30, 30],
                "thermal_support_resolution_m": 100,
            },
            "references": [_GUIDE, _TERMS, _BAND_REFERENCE],
            "terms": {
                "provider": "USGS",
                "license": "public domain USGS Landsat data",
                "commercial_use": True,
                "attribution": "Data available from the U.S. Geological Survey.",
                "dataset_doi": "https://doi.org/10.5066/P9OGBGM6",
            },
            "limitations": [
                "Thermal 30 metre delivery does not create 30 metre independent thermal observations.",
                "Surface reflectance retrievals below zero or above one are retained and counted as out of nominal range, not clipped.",
                "ST_B10 is retrieved surface temperature, not a multispectral thermal mineral index or ore prediction.",
                "Cloud QA is imperfect; no independent field validation or invented spectral uncertainty is asserted.",
                "Missing aerosol QA is explicitly recorded; no high-aerosol filtering is claimed when it is unavailable.",
                "Bands 1 and 2 participate in aerosol retrieval and are not independently validated geological evidence.",
            ],
        }
        manifest["generation_sha256"] = sha256_value(manifest)
        (staging / _MANIFEST).write_text(
            json.dumps(manifest, indent=2, allow_nan=False), encoding="utf-8"
        )
        if {name: sha256_file(Path(record["path"])) for name, record in sources.items()} != {
            name: record["sha256"] for name, record in sources.items()
        }:
            raise ValueError("Landsat inputs changed during normalization")
        install_directory(
            staging,
            output,
            lambda directory: load_scene(directory, expected_fingerprint=fingerprint),
            validate_destination=destination_owned,
        )
    return load_scene(output, expected_fingerprint=fingerprint)
