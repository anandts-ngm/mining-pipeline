"""Deterministic Sentinel-2 L2A SAFE processing for Phase 02 support products."""

from __future__ import annotations

import json
import math
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path
from typing import Any, Literal, NamedTuple
from zipfile import BadZipFile, ZipFile

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from mining_pipeline.core.datasets import scientific_contract
from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.run_artifacts import (
    has_symlink_component,
)
from mining_pipeline.core.datasets.scientific_contract import (
    HashedAsset,
    OriginalRecordLocator,
    QualityDeclaration,
    QuantityDeclaration,
    ScientificDatasetContract,
    ScientificProvenance,
    SoftwareVersion,
    SpatialDeclaration,
    canonical_parameters,
)
from mining_pipeline.core.remote_sensing import spectral_contract
from mining_pipeline.core.remote_sensing.satellite_common import VEGETATION_NDVI
from mining_pipeline.core.remote_sensing.spectral_contract import (
    SpectralBand,
    SpectralProcessing,
    SpectralStage,
    bind_spectral_processing,
)
from mining_pipeline.core.spatial import raster_writers

SPECTRAL_BANDS = ("B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A", "B11", "B12")
REQUIRED_BANDS = (*SPECTRAL_BANDS, "SCL")
PRODUCT_KEYS = (
    "NaturalRGB",
    "Geology_RGB_B12_B08_B03",
    "FalseColor_B08_B04_B03",
    "LithologyIndex_B11B12_B08B11_B04B03",
    "NDVI",
    "NDWI",
    "VegetationMask",
    "WaterMask",
    "CloudShadowMask",
    "UsablePixelMask",
    "IronOxideIndex_B04B02",
    "FerricIndex_B11B08",
    "ClaySWIRIndex_B11B12",
    "FerrousIndex_B12B08",
    "BrightnessIndex",
)
GEOLOGICAL_INDEX_PRODUCTS = (
    "LithologyIndex_B11B12_B08B11_B04B03",
    "IronOxideIndex_B04B02",
    "FerricIndex_B11B08",
    "ClaySWIRIndex_B11B12",
    "FerrousIndex_B12B08",
)
ESSENTIAL_PRODUCTS = (
    "NaturalRGB",
    "IronOxideIndex_B04B02",
    "ClaySWIRIndex_B11B12",
    "UsablePixelMask",
)
_EXPOSURE_BANDS = ("B03", "B04", "B08", "SCL")
#: How a geological index's footprint is masked (``process_safe_archive``'s ``index_support``).
#: ``common``, the method of record: by the clear, resampled support of every band read for the
#: scene, so the products selected beside an index can change its footprint (audit SAT-11).
#: ``own_bands``: by its own formula's bands and the exposure bands only, so an index is the same
#: whatever else is selected; the usable-pixel mask keeps the common comparison mask.
INDEX_SUPPORTS = ("common", "own_bands")
INDEX_SUPPORT_BASIS = {
    "common": (
        "A screened product is masked where any band read for the scene lacks clear, bare, "
        "resampled support, including bands its formula does not use, so the products selected "
        "with it can change its footprint; support_mask_bands names those bands, and "
        "own_band_support_pixels beside common_mask_support_pixels says how many pixels the "
        "other bands removed."
    ),
    "own_bands": (
        "A geological index is masked where its own formula's bands or the exposure bands "
        "(B03, B04, B08 and the scene classification) lack clear, bare, resampled support, so "
        "its footprint does not depend on the other products selected; support_mask_bands names "
        "those bands. The usable-pixel mask is the common comparison mask: every band read for "
        "the scene."
    ),
}


def select_products(
    products: Sequence[str] | None = None, *, profile: str = "essentials"
) -> tuple[str, ...] | None:
    from mining_pipeline.core.remote_sensing.satellite_common import select_products as choose

    if products is None and profile == "all":
        return None
    specification = {"product_profile": profile}
    if products is not None:
        specification["products"] = list(products)
    requested = choose(specification, PRODUCT_KEYS, ESSENTIAL_PRODUCTS)
    return tuple(name for name in PRODUCT_KEYS if name in requested)


# Sentinel-2 metadata uses zero-based physical-band identifiers rather than band names.
_BAND_METADATA_IDS = {
    "B02": "1",
    "B03": "2",
    "B04": "3",
    "B05": "4",
    "B06": "5",
    "B07": "6",
    "B08": "7",
    "B8A": "8",
    "B11": "11",
    "B12": "12",
}
_PREFERRED_RESOLUTION = {
    "B02": "10m",
    "B03": "10m",
    "B04": "10m",
    "B08": "10m",
    "B05": "20m",
    "B06": "20m",
    "B07": "20m",
    "B8A": "20m",
    "B11": "20m",
    "B12": "20m",
    "SCL": "20m",
}
_PRODUCT_INPUTS = {
    "NaturalRGB": ("B04", "B03", "B02"),
    "Geology_RGB_B12_B08_B03": ("B12", "B08", "B03"),
    "FalseColor_B08_B04_B03": ("B08", "B04", "B03"),
    "LithologyIndex_B11B12_B08B11_B04B03": ("B11", "B12", "B08", "B04", "B03", "SCL"),
    "NDVI": ("B08", "B04"),
    "NDWI": ("B03", "B08"),
    "VegetationMask": ("B08", "B04", "SCL"),
    "WaterMask": ("B03", "B08", "SCL"),
    "CloudShadowMask": ("B03", "B08", "B04", "SCL"),
    "UsablePixelMask": ("B03", "B08", "B04", "SCL"),
    "IronOxideIndex_B04B02": ("B04", "B02", "B03", "B08", "SCL"),
    "FerricIndex_B11B08": ("B11", "B08", "B03", "B04", "SCL"),
    "ClaySWIRIndex_B11B12": ("B11", "B12", "B03", "B08", "B04", "SCL"),
    "FerrousIndex_B12B08": ("B12", "B08", "B03", "B04", "SCL"),
    "BrightnessIndex": ("B02", "B03", "B04"),
}
#: How each product's grid is chosen, recorded with the run.
PRODUCT_GRID_BASIS = (
    "Each product is delivered on the native sampling of the coarsest spectral band its formula "
    "combines: 10 m where it uses only B02, B03, B04 and B08, 20 m where it uses any of B05, "
    "B06, B07, B8A, B11 or B12, each 20 m cell then holding the mean of the 10 m cells it "
    "covers. A band is carried onto the product's grid by nearest neighbour where that grid is "
    "as fine as the band's own sampling, so no reflectance is blended across cells (the warp "
    "from another UTM zone moves a cell by at most half its width), and by the average of the "
    "cells a coarser grid's cell covers otherwise; a cell's classification support follows the "
    "same kernel. A "
    "ratio or composite of a 10 m and a 20 m band holds nothing finer than 20 m, and a 20 m band "
    "brought to 10 m would print the 10 m band's texture into it. The SCL classification (20 m) "
    "masks a 10 m product cell by cell, so its usable ground is drawn at 20 m support. A declared "
    "resolution_m coarser than a product's native sampling delivers it at that resolution "
    "instead; none is ever delivered finer than its bands' sampling. Every grid is aligned on "
    "multiples of the coarsest one, so a 20 m cell holds four 10 m cells."
)


class SentinelProcessingError(RuntimeError):
    """Raised when an exact SAFE source cannot produce trustworthy Phase 02 products."""


class SentinelOutputIdentity(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    product: str
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=1)
    #: The cell of the product's grid, in metres (``product_resolution``).
    resolution_m: float = Field(gt=0)
    band_count: int = Field(ge=1)
    dtype: str
    finite_pixels: int = Field(ge=0)
    scientific_contract: ScientificDatasetContract
    scientific_contract_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _bound_contract(self):
        if self.scientific_contract.fingerprint() != self.scientific_contract_sha256:
            raise ValueError("Sentinel scientific contract fingerprint changed")
        if not any(
            asset.path == self.path and asset.sha256 == self.sha256
            for asset in self.scientific_contract.provenance.payloads
        ):
            raise ValueError("Sentinel scientific contract does not bind its raster payload")
        return self


class SentinelProcessingRecord(BaseModel):
    """Machine-readable identity and validation record for one exact SAFE archive."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    format_version: Literal["4.0.0"] = "4.0.0"
    source_run_id: str
    processing_run_id: str
    source_path: str
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_size_bytes: int = Field(ge=1)
    metadata_member: str
    band_members: dict[str, str]
    quantification_value: float = Field(gt=0)
    additive_offsets: dict[str, float]
    target_epsg: int = Field(gt=0)
    #: The declared coarsest delivery, or None where every product keeps its native sampling.
    target_resolution_m: float | None = Field(default=None, gt=0)
    #: The polygon the grids are drawn over, as the caller supplied it, in the target CRS: its
    #: ``bounds`` and ``area_m2``. No buffer is added here; a wider sampled extent is a wider
    #: polygon, prepared and recorded by whoever supplies it.
    analysis_extent: dict[str, Any]
    #: Valid pixels inside the area on the finest grid delivered.
    valid_pixel_count: int = Field(ge=0)
    #: Each grid delivered, by its cell in metres: its affine transform, size and the valid and
    #: usable pixels inside the area on it.
    grids: dict[str, dict[str, Any]] = Field(default_factory=dict)
    #: Which bands' support masks a geological index (``INDEX_SUPPORTS``); each grid's
    #: ``support_comparison`` gives every index's own-band support beside the common mask's.
    index_support: Literal["common", "own_bands"] = "common"
    product_grid_basis: str = PRODUCT_GRID_BASIS
    resampling_support_basis: str = "unrecorded"
    acquisition_time: str = "unrecorded"
    spacecraft_name: str = "unrecorded"
    source_product_id: str = "unrecorded"
    processing_baseline: str = "unrecorded"
    source_wavelength_ranges_um: dict[str, tuple[float, float]] = Field(default_factory=dict)
    source_grid_metadata: dict[str, dict] = Field(default_factory=dict)
    software_versions: dict[str, str] = Field(default_factory=dict)
    processing_code_sha256: dict[str, str] = Field(default_factory=dict)
    outputs: tuple[SentinelOutputIdentity, ...]
    validation_status: str = "Support evidence only"
    limitation: str = "Not ore proof; requires field/lab validation"

    @field_validator("source_run_id", "processing_run_id", "source_path", "metadata_member")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Sentinel identity fields must be non-empty")
        return value

    @model_validator(mode="after")
    def _complete_source_and_outputs(self) -> SentinelProcessingRecord:
        required = set(_EXPOSURE_BANDS) | {
            band
            for item in self.outputs
            for band in _product_inputs(item.product, self.band_members)
        }
        if not required <= set(self.band_members) or not set(self.band_members) <= set(
            REQUIRED_BANDS
        ):
            raise ValueError(
                "Sentinel record must bind every selected product's spectral/QA dependencies"
            )
        if set(self.additive_offsets) != set(SPECTRAL_BANDS):
            raise ValueError("Sentinel record must bind every spectral additive offset")
        if not self.outputs:
            raise ValueError("Sentinel record must bind at least one output")
        if len({item.product for item in self.outputs}) != len(self.outputs):
            raise ValueError("Sentinel output product names must be unique")
        return self


@dataclass(frozen=True)
class SentinelSafeSource:
    archive: Path
    metadata_member: str
    band_members: Mapping[str, str]
    quantification_value: float
    additive_offsets: Mapping[str, float]
    acquisition_time: str = "unrecorded"
    spacecraft_name: str = "unrecorded"
    source_product_id: str = "unrecorded"
    processing_baseline: str = "unrecorded"
    wavelength_ranges_um: Mapping[str, tuple[float, float]] = field(default_factory=dict)


@dataclass(frozen=True)
class SentinelProcessingResult:
    record: SentinelProcessingRecord
    record_path: Path
    outputs: tuple[Path, ...]


def _tag_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _select_member(names: Sequence[str], band: str) -> str:
    resolution = _PREFERRED_RESOLUTION[band]
    candidates = [
        name
        for name in names
        if Path(name).suffix.casefold() in {".jp2", ".tif", ".tiff"}
        and (f"_{band}_{resolution}." in name or f"_{band}." in name)
    ]
    preferred = [name for name in candidates if f"_{band}_{resolution}." in name]
    chosen = preferred or candidates
    if len(chosen) != 1:
        raise SentinelProcessingError(
            f"SAFE archive must contain exactly one preferred {band} {resolution} image; "
            f"found {len(chosen)}"
        )
    return chosen[0]


def _source_wavelengths(root) -> dict[str, tuple[float, float]]:
    ranges = {}
    by_id = {value: key for key, value in _BAND_METADATA_IDS.items()}
    for element in root.iter():
        if _tag_name(element.tag) != "Spectral_Information":
            continue
        band = by_id.get(element.attrib.get("bandId"))
        if band is None:
            continue
        for wavelengths in element:
            if _tag_name(wavelengths.tag) != "Wavelength":
                continue
            limits = {}
            for item in wavelengths:
                key = _tag_name(item.tag)
                if key in {"MIN", "MAX"}:
                    if item.attrib.get("unit") != "nm":
                        raise SentinelProcessingError(
                            "SAFE wavelength limits require explicit nm units"
                        )
                    limits[key] = float(item.text or "nan") / 1000.0
            if limits:
                if set(limits) != {"MIN", "MAX"} or not (
                    math.isfinite(limits["MIN"])
                    and math.isfinite(limits["MAX"])
                    and 0 < limits["MIN"] < limits["MAX"]
                ):
                    raise SentinelProcessingError(
                        "SAFE wavelength limits are incomplete or invalid"
                    )
                value = (limits["MIN"], limits["MAX"])
                if band in ranges and ranges[band] != value:
                    raise SentinelProcessingError("SAFE wavelength declarations disagree")
                ranges[band] = value
    return ranges


def inspect_safe_archive(
    path: Path, *, required_bands: Sequence[str] = REQUIRED_BANDS
) -> SentinelSafeSource:
    """Resolve exact L2A band members and radiometric scale/offset metadata."""

    from xml.etree import ElementTree as ET

    archive = Path(path).resolve()
    if not archive.is_file() or archive.suffix.casefold() != ".zip":
        raise SentinelProcessingError(f"Sentinel SAFE archive is missing: {path}")
    try:
        with ZipFile(archive) as bundle:
            names = tuple(bundle.namelist())
            metadata = tuple(name for name in names if name.endswith("/MTD_MSIL2A.xml"))
            if len(metadata) != 1:
                raise SentinelProcessingError(
                    f"SAFE archive must contain one MTD_MSIL2A.xml; found {len(metadata)}"
                )
            root = ET.fromstring(bundle.read(metadata[0]))
            wavelengths = _source_wavelengths(root)
            quantification: float | None = None
            offsets_by_id: dict[str, float] = {}
            identity = {}
            for element in root.iter():
                tag = _tag_name(element.tag)
                text = (element.text or "").strip()
                if tag == "BOA_QUANTIFICATION_VALUE" and text:
                    quantification = float(text)
                elif tag == "BOA_ADD_OFFSET" and text:
                    band_id = element.attrib.get("band_id")
                    if band_id is not None:
                        offsets_by_id[band_id] = float(text)
                elif (
                    tag
                    in {
                        "PRODUCT_START_TIME",
                        "SPACECRAFT_NAME",
                        "PRODUCT_URI",
                        "PROCESSING_BASELINE",
                    }
                    and text
                ):
                    identity[tag] = text
            if quantification is None or not math.isfinite(quantification) or quantification <= 0:
                raise SentinelProcessingError("SAFE BOA quantification value is missing or invalid")
            offsets = {
                band: offsets_by_id.get(metadata_id, 0.0)
                for band, metadata_id in _BAND_METADATA_IDS.items()
            }
            baseline = identity.get("PROCESSING_BASELINE")
            if baseline is not None and (
                not math.isfinite(float(baseline)) or float(baseline) <= 0
            ):
                raise SentinelProcessingError("SAFE processing baseline is invalid")
            requires_offsets = baseline is not None and float(baseline) >= 4
            if (requires_offsets or offsets_by_id) and not set(
                _BAND_METADATA_IDS.values()
            ).issubset(offsets_by_id):
                raise SentinelProcessingError(
                    "SAFE radiometric offsets are missing for required bands"
                )
            if not all(math.isfinite(value) for value in offsets.values()):
                raise SentinelProcessingError("SAFE radiometric offsets must be finite")
            members = {band: _select_member(names, band) for band in required_bands}
            selected = (*metadata, *members.values())
            if any(
                not name or "\\" in name or Path(name).is_absolute() or ".." in Path(name).parts
                for name in selected
            ):
                raise SentinelProcessingError(
                    "SAFE selected members must be canonical archive paths"
                )
    except (BadZipFile, OSError, ValueError, ET.ParseError) as exc:
        if isinstance(exc, SentinelProcessingError):
            raise
        raise SentinelProcessingError(f"Sentinel SAFE inspection failed: {exc}") from exc
    return SentinelSafeSource(
        archive=archive,
        metadata_member=metadata[0],
        band_members=members,
        quantification_value=quantification,
        additive_offsets=offsets,
        acquisition_time=identity.get("PRODUCT_START_TIME", "unrecorded"),
        spacecraft_name=identity.get("SPACECRAFT_NAME", "unrecorded"),
        source_product_id=identity.get("PRODUCT_URI", "unrecorded"),
        processing_baseline=identity.get("PROCESSING_BASELINE", "unrecorded"),
        wavelength_ranges_um=wavelengths,
    )


def _vsi_zip_path(archive: Path, member: str) -> str:
    return f"/vsizip/{archive.as_posix()}/{member}"


def product_resolution(product: str, coarsest: float | None = None) -> float:
    """The cell of the grid ``product`` is delivered on, in metres (``PRODUCT_GRID_BASIS``): the
    native sampling of the coarsest spectral band its formula combines, or ``coarsest`` where a
    declared resolution is coarser."""

    native = max(
        float(_PREFERRED_RESOLUTION[band][:-1])
        for band in _PRODUCT_INPUTS[product]
        if band != "SCL"
    )
    return max(native, float(coarsest)) if coarsest is not None else native


def _analysis_extent(aoi, target_epsg: int) -> dict[str, Any]:
    projected = aoi.to_crs(epsg=target_epsg)
    return {
        "bounds": [float(value) for value in projected.total_bounds],
        "area_m2": float(projected.union_all().area),
        "basis": "the supplied polygon in the target CRS; the grids are drawn over it with no "
        "buffer added",
    }


def _target_grid(aoi, *, target_epsg: int, resolution_m: float, align_m: float | None = None):
    """The grid of ``resolution_m`` cells over the area, its edges on multiples of ``align_m``
    (the coarsest grid's cell, so the grids of one scene nest), else of its own cell."""

    from affine import Affine
    from pyproj import CRS

    crs = CRS.from_epsg(target_epsg)
    if not crs.is_projected or any(axis.unit_conversion_factor != 1 for axis in crs.axis_info[:2]):
        raise SentinelProcessingError("Sentinel target CRS must use projected metres")
    step = resolution_m if align_m is None else align_m
    if not all(math.isfinite(value) and value > 0 for value in (resolution_m, step)):
        raise SentinelProcessingError("Sentinel target resolution must be finite and positive")
    if aoi.crs is None:
        raise SentinelProcessingError("Sentinel AOI CRS is required")

    projected = aoi.to_crs(epsg=target_epsg)
    left, bottom, right, top = projected.total_bounds
    left = math.floor(left / step) * step
    bottom = math.floor(bottom / step) * step
    right = math.ceil(right / step) * step
    top = math.ceil(top / step) * step
    # A cell that does not divide the alignment step takes whole cells past the aligned edge.
    width = math.ceil(round((right - left) / resolution_m, 6))
    height = math.ceil(round((top - bottom) / resolution_m, 6))
    if width <= 0 or height <= 0:
        raise SentinelProcessingError("Sentinel target AOI has an empty extent")
    return projected, Affine(resolution_m, 0, left, 0, -resolution_m, top), width, height


def _read_aligned(
    source: SentinelSafeSource,
    aoi,
    *,
    target_epsg: int,
    resolution_m: float,
    align_m: float | None = None,
):
    import numpy as np
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.features import geometry_mask
    from rasterio.warp import reproject
    from rasterio.windows import Window
    from shapely.geometry import mapping

    from mining_pipeline.core.remote_sensing.area import prepare_area

    def subset(dataset):
        area = prepare_area(aoi, dataset.crs, dataset.transform, dataset.width, dataset.height)
        window = area.window
        padded = Window.from_slices(
            (
                max(0, int(window.row_off) - 2),
                min(dataset.height, int(window.row_off + window.height) + 2),
            ),
            (
                max(0, int(window.col_off) - 2),
                min(dataset.width, int(window.col_off + window.width) + 2),
            ),
        )
        return dataset.read(1, window=padded, masked=True), dataset.window_transform(padded)

    projected, transform, width, height = _target_grid(
        aoi, target_epsg=target_epsg, resolution_m=resolution_m, align_m=align_m
    )
    shapes = [mapping(geometry) for geometry in projected.geometry if geometry is not None]
    inside = geometry_mask(shapes, out_shape=(height, width), transform=transform, invert=True)
    arrays: dict[str, object] = {}
    with rasterio.open(_vsi_zip_path(source.archive, source.band_members["SCL"])) as dataset:
        if dataset.crs is None:
            raise SentinelProcessingError("SAFE SCL source CRS is missing")
        classification, classification_transform = subset(dataset)
        classification_support = (
            ~np.ma.getmaskarray(classification) & np.isin(np.asarray(classification), (5, 7))
        ).astype("uint8")
        classification_crs = dataset.crs
    contributor_support = inside.copy()
    per_band_support = {}
    for band in source.band_members:
        categorical = band == "SCL"
        destination = np.full(
            (height, width),
            255 if categorical else np.nan,
            dtype="uint8" if categorical else "float32",
        )
        member = _vsi_zip_path(source.archive, source.band_members[band])
        with rasterio.open(member) as dataset:
            if dataset.crs is None:
                raise SentinelProcessingError(f"SAFE {band} source CRS is missing")
            native_values, native_transform = subset(dataset)
            # Nearest where the grid is as fine as the band's own cells, so a cell keeps the
            # band's value; the mean of the covered cells where it is coarser
            # (PRODUCT_GRID_BASIS). The cell is the file's, not the band's nominal sampling.
            native = max(abs(native_transform.a), abs(native_transform.e))
            kernel = (
                Resampling.nearest if resolution_m <= native * (1 + 1e-9) else Resampling.average
            )
            reproject(
                source=native_values.filled(0),
                destination=destination,
                src_transform=native_transform,
                src_crs=dataset.crs,
                src_nodata=0,
                dst_transform=transform,
                dst_crs=f"EPSG:{target_epsg}",
                dst_nodata=255 if categorical else np.nan,
                resampling=Resampling.nearest if categorical else kernel,
                num_threads=2,
            )
            if not categorical:
                band_support = np.full(native_values.shape, 255, dtype="uint8")
                reproject(
                    classification_support,
                    band_support,
                    src_transform=classification_transform,
                    src_crs=classification_crs,
                    src_nodata=None,
                    dst_transform=native_transform,
                    dst_crs=dataset.crs,
                    dst_nodata=255,
                    resampling=Resampling.nearest,
                    num_threads=2,
                )
                band_support[
                    (band_support != 1)
                    | np.ma.getmaskarray(native_values)
                    | (np.asarray(native_values) == 0)
                    | ~np.isfinite(np.asarray(native_values))
                ] = 0
                support_fraction = np.full((height, width), np.nan, dtype="float32")
                # QA follows the spectral band's own kernel. A separately warped
                # 20 m SCL cannot certify a downsampled 10 m band's contributors.
                # Zero remains a rejected contributor, not interpolation NoData.
                reproject(
                    band_support,
                    support_fraction,
                    src_transform=native_transform,
                    src_crs=dataset.crs,
                    src_nodata=None,
                    dst_transform=transform,
                    dst_crs=f"EPSG:{target_epsg}",
                    dst_nodata=np.nan,
                    resampling=kernel,
                    num_threads=2,
                )
                contributor_support &= np.isfinite(support_fraction) & (
                    support_fraction >= 1 - 1e-6
                )
                per_band_support[band] = np.isfinite(support_fraction) & (
                    support_fraction >= 1 - 1e-6
                )
        if categorical:
            destination[~inside] = 255
        else:
            raw_valid = np.isfinite(destination) & inside
            destination[raw_valid] = (
                destination[raw_valid] + source.additive_offsets[band]
            ) / source.quantification_value
            destination[~raw_valid] = np.nan
        arrays[band] = destination
    arrays["ResamplingSupport"] = contributor_support
    arrays["ResamplingSupportByBand"] = per_band_support
    return arrays, transform, inside


def _safe_ratio(numerator, denominator):
    import numpy as np

    out = np.full(numerator.shape, np.nan, dtype="float32")
    valid = np.isfinite(numerator) & np.isfinite(denominator) & (np.abs(denominator) > 1e-6)
    out[valid] = numerator[valid] / denominator[valid]
    return out


def _normalized_difference(first, second):
    return _safe_ratio(first - second, first + second)


class PixelCounts(NamedTuple):
    """The pixels of one grid inside the area: ``valid`` (classified, both indices finite),
    ``usable`` (clear exposed ground under the common mask), ``clear`` (no cloud or shadow),
    ``exposed`` (clear exposed ground before any band's resampled support) and, per geological
    index, its own bands' support beside the common mask's (``support_comparison``)."""

    valid: int
    usable: int
    clear: int
    exposed: int
    support_comparison: dict[str, dict[str, int]]


def _band_supported(mask, by_band, bands):
    out = mask.copy()
    if by_band is not None:
        for band in bands:
            if band != "SCL":
                out &= by_band[band]
    return out


def _build_products(
    arrays: Mapping[str, Any],
    inside,
    selected=PRODUCT_KEYS,
    vegetation_ndvi=VEGETATION_NDVI,
    index_support="common",
):
    import numpy as np

    b03, b04, b08 = arrays["B03"], arrays["B04"], arrays["B08"]
    b02: Any = arrays.get("B02")
    b11: Any = arrays.get("B11")
    b12: Any = arrays.get("B12")
    scl = arrays["SCL"]
    ndvi = _normalized_difference(b08, b04)
    ndwi = _normalized_difference(b03, b08)
    valid = inside & np.isfinite(ndvi) & np.isfinite(ndwi) & np.isin(scl, tuple(range(1, 12)))
    # Class 2 is dark features in older baselines and cast shadow in newer ones;
    # neither supplies reliable illumination for positive geological spectral evidence.
    cloud_shadow = valid & np.isin(scl, (1, 2, 3, 8, 9, 10, 11))
    vegetation = valid & ((ndvi > vegetation_ndvi) | (scl == 4))
    water = valid & ((ndwi > 0.2) | (scl == 6))
    exposed = valid & ~cloud_shadow & ~vegetation & ~water
    usable = exposed.copy()
    if "ResamplingSupport" in arrays:
        usable &= arrays["ResamplingSupport"]

    def binary(mask):
        result = np.full(mask.shape, np.nan, dtype="float32")
        result[valid] = mask[valid].astype("float32")
        return result

    builders: dict[str, Callable[[], tuple[Any, tuple[str, ...], bool]]] = {
        "NaturalRGB": lambda: (
            np.stack((b04, b03, b02)),
            ("Red B04", "Green B03", "Blue B02"),
            False,
        ),
        "Geology_RGB_B12_B08_B03": lambda: (
            np.stack((b12, b08, b03)),
            ("SWIR B12", "NIR B08", "Green B03"),
            False,
        ),
        "FalseColor_B08_B04_B03": lambda: (
            np.stack((b08, b04, b03)),
            ("NIR B08", "Red B04", "Green B03"),
            False,
        ),
        "LithologyIndex_B11B12_B08B11_B04B03": lambda: (
            np.stack((_safe_ratio(b11, b12), _safe_ratio(b08, b11), _safe_ratio(b04, b03))),
            ("B11/B12", "B08/B11", "B04/B03"),
            False,
        ),
        "NDVI": lambda: (ndvi, ("NDVI",), False),
        "NDWI": lambda: (ndwi, ("NDWI",), False),
        "VegetationMask": lambda: (
            binary(vegetation),
            (f"NDVI > {vegetation_ndvi:g} or SCL vegetation",),
            True,
        ),
        "WaterMask": lambda: (binary(water), ("NDWI > 0.2 or SCL water",), True),
        "CloudShadowMask": lambda: (
            binary(cloud_shadow),
            ("SCL cloud/shadow/cirrus/snow",),
            True,
        ),
        "UsablePixelMask": lambda: (binary(usable), ("Usable support pixel",), True),
        "IronOxideIndex_B04B02": lambda: (_safe_ratio(b04, b02), ("B04/B02",), False),
        "FerricIndex_B11B08": lambda: (_safe_ratio(b11, b08), ("B11/B08",), False),
        "ClaySWIRIndex_B11B12": lambda: (_safe_ratio(b11, b12), ("B11/B12",), False),
        "FerrousIndex_B12B08": lambda: (_safe_ratio(b12, b08), ("B12/B08",), False),
        "BrightnessIndex": lambda: ((b02 + b03 + b04) / 3.0, ("Mean B02/B03/B04",), False),
    }
    products: dict[str, tuple[Any, tuple[str, ...], bool]] = {
        name: builders[name]() for name in selected
    }
    by_band = arrays.get("ResamplingSupportByBand")
    comparison: dict[str, dict[str, int]] = {}
    for name in selected:
        if name not in GEOLOGICAL_INDEX_PRODUCTS and name != "UsablePixelMask":
            continue
        common = _band_supported(usable, by_band, _product_inputs(name, by_band or ()))
        qualified = common
        if name in GEOLOGICAL_INDEX_PRODUCTS:
            own = _band_supported(exposed, by_band, _product_inputs(name, (), "own_bands"))
            comparison[name] = {
                "own_band_support_pixels": int(own.sum()),
                "common_mask_support_pixels": int(common.sum()),
            }
            if index_support == "own_bands":
                qualified = own
        values, descriptions, binary_output = products[name]
        products[name] = (
            binary(qualified)
            if name == "UsablePixelMask"
            else np.where(qualified, values, np.nan).astype("float32"),
            descriptions,
            binary_output,
        )
    return products, PixelCounts(
        int(valid.sum()),
        int(usable.sum()),
        int((valid & ~cloud_shadow).sum()),
        int(exposed.sum()),
        comparison,
    )


def _write_product(
    path: Path,
    array,
    descriptions: Sequence[str],
    *,
    binary: bool,
    transform,
    epsg: int,
    quality_mask_applied: bool = False,
    metadata: Mapping[str, str] | None = None,
):
    import numpy as np
    import rasterio

    data = array if array.ndim == 3 else array[np.newaxis, ...]
    dtype = "uint8" if binary else "float32"
    nodata = 255 if binary else -9999.0
    if binary:
        valid = np.isfinite(data)
        encoded = np.full(data.shape, nodata, dtype="uint8")
        encoded[valid] = data[valid].astype("uint8")
    else:
        encoded = data.astype(dtype, copy=True)
        encoded[~np.isfinite(encoded)] = nodata
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sentinel_") as tmp:
        plain = Path(tmp) / "product.tif"
        profile = {
            "driver": "GTiff",
            "height": encoded.shape[1],
            "width": encoded.shape[2],
            "count": encoded.shape[0],
            "dtype": dtype,
            "crs": f"EPSG:{epsg}",
            "transform": transform,
            "nodata": nodata,
            "compress": "DEFLATE",
            "tiled": True,
        }
        with rasterio.open(plain, "w", **profile) as dataset:
            dataset.write(encoded)
            if encoded.shape[0] == 3:
                from rasterio.enums import ColorInterp

                dataset.colorinterp = (ColorInterp.red, ColorInterp.green, ColorInterp.blue)
            for index, description in enumerate(descriptions, start=1):
                dataset.set_band_description(index, description)
                dataset.set_band_unit(index, "1")
            dataset.update_tags(
                validation_status="Support evidence only",
                limitation="Not ore proof; requires field/lab validation",
            )
            if quality_mask_applied:
                dataset.update_tags(
                    quality_mask_applied="true",
                    quality_mask_basis="SCL, NDVI and NDWI; native SCL classes aligned to each spectral grid, then conservative support propagated with each band's bilinear kernel",
                )
            if metadata:
                dataset.update_tags(**metadata)
        raster_writers.write_cog(
            plain,
            path,
            compress="DEFLATE",
            predictor=raster_writers.predictor_for(dtype),
            overview_resampling="NEAREST" if binary else "AVERAGE",
        )


def _support_mask_bands(
    product: str, read: Iterable[str], index_support: str = "common"
) -> list[str] | None:
    """The spectral bands whose clear, resampled support masks a screened product: under the
    common mask every band read for the scene, not only its formula's (``_read_aligned``'s
    ``ResamplingSupport``); under ``own_bands`` a geological index's own formula and exposure
    bands. None for a product the mask does not reach."""

    if product not in GEOLOGICAL_INDEX_PRODUCTS and product != "UsablePixelMask":
        return None
    return sorted(band for band in _product_inputs(product, read, index_support) if band != "SCL")


def _product_inputs(
    product: str, available=REQUIRED_BANDS, index_support: str = "common"
) -> tuple[str, ...]:
    """The bands a product is made from: its formula's, and for the usable-pixel mask (always)
    and a geological index under the common mask every band read (``available``), whose support
    masks it."""

    inputs = _PRODUCT_INPUTS[product]
    if product == "UsablePixelMask" or (
        product in GEOLOGICAL_INDEX_PRODUCTS and index_support == "common"
    ):
        inputs = tuple(
            dict.fromkeys((*inputs, *(band for band in REQUIRED_BANDS if band in available)))
        )
    return inputs


def _product_quantity(
    product: str,
) -> Literal["quality_flags", "surface_reflectance", "spectral_index"]:
    if product.endswith("Mask"):
        return "quality_flags"
    if product in {
        "NaturalRGB",
        "Geology_RGB_B12_B08_B03",
        "FalseColor_B08_B04_B03",
        "BrightnessIndex",
    }:
        return "surface_reflectance"
    return "spectral_index"


def _metric_source_resolution(grid) -> tuple[float, float]:
    from pyproj import CRS

    crs = CRS.from_user_input(grid.get("crs_wkt")) if grid.get("crs_wkt") else None
    if (
        crs is None
        or not crs.is_projected
        or any(axis.unit_conversion_factor != 1 for axis in crs.axis_info[:2])
    ):
        raise SentinelProcessingError("SAFE source grid must use projected metres")
    spacing = grid.get("delivered_resolution", ())
    if len(spacing) != 2 or any(not math.isfinite(value) or value <= 0 for value in spacing):
        raise SentinelProcessingError(
            "SAFE source grid requires two finite positive pixel spacings"
        )
    return float(spacing[0]), float(spacing[1])


def _spectral_processing(
    source: SentinelSafeSource,
    source_hash: str,
    product: str,
    source_grids,
    vegetation_ndvi=VEGETATION_NDVI,
    index_support="common",
):
    screened = product in GEOLOGICAL_INDEX_PRODUCTS or product == "UsablePixelMask"
    return SpectralProcessing(
        sensor=source.spacecraft_name
        if source.spacecraft_name != "unrecorded"
        else "Sentinel-2 MSI",
        source_product="Sentinel-2 L2A SAFE",
        acquisition_time=None
        if source.acquisition_time == "unrecorded"
        else source.acquisition_time,
        processing_version=None
        if source.processing_baseline == "unrecorded"
        else source.processing_baseline,
        output_quantity=_product_quantity(product),
        bands=tuple(
            SpectralBand(
                band_id=band,
                region=None if band == "SCL" else "SWIR" if band in {"B11", "B12"} else "VNIR",
                role="quality" if band == "SCL" else "science",
                radiometric_quantity="quality_flags" if band == "SCL" else "surface_reflectance",
                source_asset_sha256=source_hash,
                source_record_locator=f"{source.band_members[band]}#band=1;row,column=zero-based original pixel indices",
                wavelength_range_um=source.wavelength_ranges_um.get(band),
                wavelength_basis=(
                    f"{source.metadata_member}:Spectral_Information/Wavelength MIN,MAX; nm converted to um"
                    if band in source.wavelength_ranges_um
                    else None
                ),
                native_resolution_m=float(_PREFERRED_RESOLUTION[band][:-1]),
                source_resolution_m=_metric_source_resolution(source_grids[band]),
                source_resolution_basis="Original source raster affine pixel spacing in projected metres; nominal MSI sensor sampling is recorded separately",
            )
            for band in _product_inputs(product, source_grids, index_support)
        ),
        stages=(
            SpectralStage(
                name="calibration",
                status="applied",
                basis="(DN + source band BOA_ADD_OFFSET) / BOA_QUANTIFICATION_VALUE; DN=0 excluded before calibration",
            ),
            SpectralStage(
                name="quality_mask",
                status="applied" if screened else "not_applied",
                basis=(
                    f"SCL classes 5/7 support; reject NDVI >{vegetation_ndvi:g}, NDWI >0.2, invalid source pixels and any rejected bilinear contributor; output usable flag"
                    if screened
                    else "Unscreened diagnostic reflectance/index or individual classification flag; not qualified exposed-ground support"
                ),
            ),
            SpectralStage(
                name="alignment",
                status="applied",
                basis="Bilinear reflectance, nearest SCL, onto the product's own grid: the native sampling of the coarsest spectral band its formula combines; nominal native support retained separately from delivered grid",
            ),
            SpectralStage(
                name="atmospheric_correction",
                status="provider_applied",
                basis="SAFE Level-2A surface reflectance; https://sentiwiki.copernicus.eu/web/s2-products",
            ),
            SpectralStage(
                name="terrain_illumination_correction",
                status="unrecorded",
                basis="No local terrain correction; provider terrain-illumination processing is not independently declared by this adapter",
            ),
            SpectralStage(
                name="emissivity_retrieval",
                status="not_applicable",
                basis="Sentinel-2 MSI has no TIR bands",
            ),
        ),
        method=product,
        limitations=(
            "Broad-band surface support only; not mineral identity, subsurface mineralisation or ore proof",
            "Radiometric uncertainty is not quantified; finer delivered grids do not improve native spectral support",
            "Source wavelength ranges remain unknown when absent from metadata",
        ),
    )


def _product_contract(
    source: SentinelSafeSource,
    source_hash: str,
    product: str,
    path: Path,
    output_hash: str,
    *,
    source_grids: dict,
    target_epsg: int,
    target_resolution_m: float,
    code_hashes: dict[str, str],
    software: dict[str, str],
    vegetation_ndvi: float = VEGETATION_NDVI,
    index_support: str = "common",
) -> ScientificDatasetContract:
    inputs = _product_inputs(product, source_grids, index_support)
    grids = {band: source_grids[band] for band in inputs}
    source_crs = {grid.get("crs_wkt") for grid in grids.values()}
    processing = _spectral_processing(
        source, source_hash, product, source_grids, vegetation_ndvi, index_support
    )
    effective_support = max(
        max(float(_PREFERRED_RESOLUTION[band][:-1]), *_metric_source_resolution(grids[band]))
        for band in inputs
    )
    contract = ScientificDatasetContract(
        family="sentinel_l2a_support",
        representation="raster",
        evidence_kind="derived",
        quantities=(QuantityDeclaration(name=_product_quantity(product), unit="1"),),
        spatial=SpatialDeclaration(
            source_crs=next(iter(source_crs)) if len(source_crs) == 1 else None,
            processing_crs=f"EPSG:{target_epsg}",
            coordinate_convention="projected x,y; raster affine; source pixels retained by ZIP member and zero-based row,column",
            horizontal_unit="m",
            native_resolution=(effective_support,) * 2,
            support_kind="grid",
        ),
        quality=QualityDeclaration(
            validity_fields=("raster_nodata",),
            support_fields=("nominal_native_resolution_m", "delivered_resolution_m"),
            support_status="recorded",
            decision_qualification="diagnostic_only",
            data_validation="conditional",
            limitations=processing.limitations,
        ),
        original_record_locators=(
            OriginalRecordLocator(
                table="SAFE raster members",
                fields=("source_archive_sha256", "source_band_member", "row", "column"),
                basis="Original ZIP member, raster band 1 and zero-based source row,column; warped output pixels are derived support, not new source observations",
            ),
        ),
        acquisition_ids=(f"Sentinel-2:{source_hash}:{source.acquisition_time}",),
        provenance=ScientificProvenance(
            source_id=source_hash,
            source_components=(
                HashedAsset(name="SAFE archive", sha256=source_hash, path=source.archive.name),
            ),
            payloads=(HashedAsset(name=product, sha256=output_hash, path=path.name),),
            reader_code=tuple(
                HashedAsset(name=name, sha256=digest) for name, digest in code_hashes.items()
            ),
            software=tuple(
                SoftwareVersion(name=name, version=value) for name, value in software.items()
            ),
            parameters_json=canonical_parameters(
                {
                    "source_metadata_member": source.metadata_member,
                    "source_product_id": source.source_product_id,
                    "source_band_members": {band: source.band_members[band] for band in inputs},
                    "source_grid_metadata": grids,
                    "source_quantification_value": float(source.quantification_value),
                    "source_band_offsets": {
                        band: float(source.additive_offsets[band])
                        for band in inputs
                        if band != "SCL"
                    },
                    "delivered_resolution_m": float(target_resolution_m),
                    **(
                        {}
                        if (
                            masked := _support_mask_bands(
                                product, source.band_members, index_support
                            )
                        )
                        is None
                        else {
                            "support_mask_bands": masked,
                            "index_support": index_support,
                            "support_mask_basis": INDEX_SUPPORT_BASIS[index_support],
                        }
                    ),
                    "access_use_terms": {
                        "status": "unrecorded",
                        "basis": "No source access/use declaration supplied in the selected SAFE metadata",
                    },
                }
            ),
        ),
    )
    return bind_spectral_processing(contract, processing)


def process_safe_archive(
    source_path: Path,
    aoi,
    output_paths: Mapping[str, Path],
    record_path: Path,
    *,
    source_run_id: str,
    processing_run_id: str,
    target_epsg: int,
    target_resolution_m: float | None = None,
    products: Sequence[str] | None = None,
    vegetation_ndvi: float = VEGETATION_NDVI,
    index_support: str = "common",
) -> SentinelProcessingResult:
    """Generate the complete deterministic Sentinel support-product set from one SAFE ZIP.

    Each product is delivered on its own grid (``product_resolution``): the native sampling of
    the coarsest spectral band it combines, or ``target_resolution_m`` where that is coarser.
    ``index_support`` (``INDEX_SUPPORTS``) says which bands' support masks a geological index.
    """

    import numpy as np
    import rasterio

    if index_support not in INDEX_SUPPORTS:
        raise SentinelProcessingError(
            f"index_support must be one of {', '.join(INDEX_SUPPORTS)}, not {index_support!r}"
        )

    raw_path = Path(source_path).absolute()
    targets = [Path(path).absolute() for path in (*output_paths.values(), record_path)]
    if has_symlink_component(raw_path) or any(has_symlink_component(path) for path in targets):
        raise SentinelProcessingError("Sentinel source and output paths must not use symlinks")
    resolved_targets = [path.resolve() for path in targets]
    if len(set(resolved_targets)) != len(resolved_targets):
        raise SentinelProcessingError("Sentinel outputs and record must have distinct paths")
    if any(
        path.resolve() == raw_path.resolve()
        or (path.exists() and raw_path.exists() and path.samefile(raw_path))
        for path in targets
    ):
        raise SentinelProcessingError("Sentinel outputs must be distinct from the source archive")
    source_hash = sha256_file(raw_path)
    source_size = raw_path.stat().st_size
    selected = select_products(products, profile="all") or PRODUCT_KEYS
    dependencies = tuple(
        dict.fromkeys(
            (
                *_EXPOSURE_BANDS,
                *(
                    band
                    for product in selected
                    for band in _product_inputs(product, _EXPOSURE_BANDS, index_support)
                ),
            )
        )
    )
    source = inspect_safe_archive(
        raw_path, required_bands=REQUIRED_BANDS if products is None else dependencies
    )
    source_grids = {}
    for band, member in source.band_members.items():
        with rasterio.open(_vsi_zip_path(source.archive, member)) as dataset:
            source_grids[band] = {
                "crs_wkt": dataset.crs.to_wkt() if dataset.crs is not None else None,
                "delivered_resolution": list(dataset.res),
                "transform": list(dataset.transform)[:6],
                "width": dataset.width,
                "height": dataset.height,
                "nominal_sensor_support_m": int(_PREFERRED_RESOLUTION[band][:-1]),
            }
            _metric_source_resolution(source_grids[band])
    software = {name: version(name) for name in ("numpy", "rasterio", "pyproj", "shapely")}
    software["GDAL"] = rasterio.__gdal_version__
    code_hashes = {
        "sentinel.py": sha256_file(Path(__file__)),
        "raster_writers.py": sha256_file(Path(raster_writers.__file__)),
        "scientific_contract.py": sha256_file(Path(scientific_contract.__file__)),
        "spectral_contract.py": sha256_file(Path(spectral_contract.__file__)),
        "area.py": sha256_file(Path(__file__).with_name("area.py")),
        "satellite_common.py": sha256_file(Path(__file__).with_name("satellite_common.py")),
    }
    from mining_pipeline.core.remote_sensing.satellite_common import NoUsableData

    resolutions = {name: product_resolution(name, target_resolution_m) for name in selected}
    coarsest = max(resolutions.values())
    made: dict[str, tuple[Any, tuple[str, ...], bool]] = {}
    transforms: dict[str, Any] = {}
    grids: dict[str, dict[str, Any]] = {}
    comparisons: dict[str, dict[str, int]] = {}
    # One grid at a time, finest first, so only one grid's bands are held at once.
    for resolution in sorted(set(resolutions.values())):
        chosen = tuple(name for name in selected if resolutions[name] == resolution)
        arrays, transform, inside = _read_aligned(
            source, aoi, target_epsg=target_epsg, resolution_m=resolution, align_m=coarsest
        )
        built, counts = _build_products(arrays, inside, chosen, vegetation_ndvi, index_support)
        del arrays
        geological = any(
            name in GEOLOGICAL_INDEX_PRODUCTS or name == "UsablePixelMask" for name in chosen
        )
        if geological and not (counts.exposed if index_support == "own_bands" else counts.usable):
            # Every geological product is masked to the usable pixels, so a scene whose area is
            # all cloud, shadow, vegetation or water would publish empty evidence.
            raise NoUsableData(
                "Sentinel scene has no usable pixel inside the declared area: every pixel there "
                "is cloud, shadow, vegetation or water"
            )
        if not counts.clear:
            raise NoUsableData("Sentinel scene has no clear pixel inside the declared area")
        made.update(built)
        transforms.update(dict.fromkeys(chosen, transform))
        grids[f"{resolution:g}"] = {
            "transform": list(transform)[:6],
            "width": int(inside.shape[1]),
            "height": int(inside.shape[0]),
            "valid_pixels": counts.valid,
            "usable_pixels": counts.usable,
            "products": list(chosen),
            **(
                {"support_comparison": counts.support_comparison}
                if counts.support_comparison
                else {}
            ),
        }
        comparisons.update(counts.support_comparison)
    if raw_path.stat().st_size != source_size or sha256_file(raw_path) != source_hash:
        raise SentinelProcessingError("Sentinel source archive changed during processing")
    if set(output_paths) != set(made):
        missing = sorted(set(made) - set(output_paths))
        extra = sorted(set(output_paths) - set(made))
        raise SentinelProcessingError(
            f"Sentinel output path contract mismatch; missing={missing}, extra={extra}"
        )
    resolved_outputs = [Path(path).absolute() for path in output_paths.values()]
    if len(set(resolved_outputs)) != len(resolved_outputs):
        raise SentinelProcessingError("Sentinel output paths must be unique")
    written: list[Path] = []
    identities: list[SentinelOutputIdentity] = []
    for product in selected:
        array, descriptions, binary = made[product]
        resolution = resolutions[product]
        path = Path(output_paths[product])
        inputs = _product_inputs(product, source_grids, index_support)
        quantity = _product_quantity(product)
        metadata = {
            "quantity": quantity,
            "source_archive_sha256": source_hash,
            "source_metadata_member": source.metadata_member,
            "source_product_id": source.source_product_id,
            "acquisition_time": source.acquisition_time,
            "spacecraft_name": source.spacecraft_name,
            "processing_baseline": source.processing_baseline,
            "source_run_id": source_run_id,
            "processing_run_id": processing_run_id,
            "source_reflectance_basis": "surface_reflectance",
            "source_calibration_formula": "(DN + BOA_ADD_OFFSET) / BOA_QUANTIFICATION_VALUE",
            "source_quantification_value": str(source.quantification_value),
            "source_band_offsets": json.dumps(
                {band: source.additive_offsets[band] for band in inputs if band != "SCL"},
                sort_keys=True,
            ),
            "source_band_members": json.dumps(
                {band: source.band_members[band] for band in inputs}, sort_keys=True
            ),
            "source_grid_metadata": json.dumps(
                {band: source_grids[band] for band in inputs}, sort_keys=True
            ),
            "native_sensor_resolution_m": str(
                max(int(_PREFERRED_RESOLUTION[band][:-1]) for band in inputs)
            ),
            "effective_support_resolution_m": f"{max(max(float(_PREFERRED_RESOLUTION[band][:-1]), *_metric_source_resolution(source_grids[band])) for band in inputs):g}",
            "native_support_basis": "Nominal sensor band sampling and contributing source QA; delivered grid is not independent finer support",
            "delivered_resolution_m": f"{resolution:g}",
            "delivered_grid_basis": PRODUCT_GRID_BASIS,
            "processing_code_sha256": json.dumps(code_hashes, sort_keys=True),
            "software_versions": json.dumps(software, sort_keys=True),
            "uncertainty_status": "not_quantified",
        }
        masked = _support_mask_bands(product, source.band_members, index_support)
        if masked is not None:
            metadata.update(
                support_mask_bands=json.dumps(masked),
                index_support=index_support,
                support_mask_basis=INDEX_SUPPORT_BASIS[index_support],
            )
        if product in comparisons:
            metadata.update({key: str(value) for key, value in comparisons[product].items()})
        _write_product(
            path,
            array,
            descriptions,
            binary=binary,
            transform=transforms[product],
            epsg=target_epsg,
            quality_mask_applied=product in GEOLOGICAL_INDEX_PRODUCTS,
            metadata=metadata,
        )
        written.append(path)
        output_hash = sha256_file(path)
        contract = _product_contract(
            source,
            source_hash,
            product,
            path,
            output_hash,
            source_grids=source_grids,
            target_epsg=target_epsg,
            target_resolution_m=resolution,
            code_hashes=code_hashes,
            software=software,
            vegetation_ndvi=vegetation_ndvi,
            index_support=index_support,
        )
        with rasterio.open(path) as dataset:
            finite_pixels = int(
                np.count_nonzero(dataset.read(1) != dataset.nodata)
                if dataset.nodata is not None
                else dataset.width * dataset.height
            )
            identities.append(
                SentinelOutputIdentity(
                    product=product,
                    path=path.name,
                    sha256=output_hash,
                    size_bytes=path.stat().st_size,
                    resolution_m=resolution,
                    band_count=dataset.count,
                    dtype=dataset.dtypes[0],
                    finite_pixels=finite_pixels,
                    scientific_contract=contract,
                    scientific_contract_sha256=contract.fingerprint(),
                )
            )
    if raw_path.stat().st_size != source_size or sha256_file(raw_path) != source_hash:
        raise SentinelProcessingError("Sentinel source archive changed during output generation")
    record = SentinelProcessingRecord(
        source_run_id=source_run_id,
        processing_run_id=processing_run_id,
        source_path=Path(source_path).name,
        source_sha256=source_hash,
        source_size_bytes=source_size,
        metadata_member=source.metadata_member,
        band_members=dict(source.band_members),
        quantification_value=source.quantification_value,
        additive_offsets=dict(source.additive_offsets),
        target_epsg=target_epsg,
        target_resolution_m=target_resolution_m,
        analysis_extent=_analysis_extent(aoi, target_epsg),
        valid_pixel_count=grids[min(grids, key=float)]["valid_pixels"],
        grids=grids,
        index_support=index_support,
        resampling_support_basis="Native SCL bare/unclassified support aligned nearest to each required spectral band's actual grid, including its validity mask and DN=0 exclusion. Support propagated with the same bilinear band-to-target kernel; any rejected contributor removes geological support. Source classification and reflectance remain available for inspection.",
        acquisition_time=source.acquisition_time,
        spacecraft_name=source.spacecraft_name,
        source_product_id=source.source_product_id,
        processing_baseline=source.processing_baseline,
        source_wavelength_ranges_um=dict(source.wavelength_ranges_um),
        source_grid_metadata=source_grids,
        software_versions=software,
        processing_code_sha256=code_hashes,
        outputs=tuple(identities),
    )
    target = Path(record_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_bytes(
        target,
        (json.dumps(record.model_dump(mode="json"), indent=2, sort_keys=True) + "\n").encode(
            "utf-8"
        ),
    )
    return SentinelProcessingResult(record=record, record_path=target, outputs=tuple(written))
