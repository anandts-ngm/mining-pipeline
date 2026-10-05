"""Product-specific satellite capabilities and explicit scientific adapter routing.

The catalogue describes possible product contents. Only channels declared by an
adapter and bound to a scientific payload are available to an operation. Access
terms remain separate from scientific readiness and never initiate notifications.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from mining_pipeline.core.datasets.scientific_contract import (
    ScientificDatasetContract,
    ScientificPrerequisiteError,
)

NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]
Region = Literal["VNIR", "SWIR", "MWIR", "TIR", "PAN", "C_SAR", "L_SAR"]
QuantityKind = Literal[
    "toa_reflectance",
    "surface_reflectance",
    "toa_radiance",
    "at_sensor_radiance",
    "surface_radiance",
    "brightness_temperature",
    "surface_temperature",
    "surface_emissivity",
    "rectified_reflectance",
    "vegetation_index",
    "water_vapour",
    "water_reflectance",
    "complex_sar",
    "sar_amplitude",
    "sar_backscatter",
    "display_intensity",
    "terrain_elevation",
]
Permission = Literal["unrecorded", "allowed", "conditional", "prohibited"]

_S1 = "https://sentiwiki.copernicus.eu/web/s1-products"
_S2 = "https://sentiwiki.copernicus.eu/web/s2-products"
_OLCI = "https://sentiwiki.copernicus.eu/web/olci-products"
_SLSTR = "https://sentiwiki.copernicus.eu/web/slstr-products"
_ASTER = "https://asterweb.jpl.nasa.gov/data_products.asp"
_ASTER_SWIR = "https://asterweb.jpl.nasa.gov/swir-alert.asp"
_ASTER_L1T = "https://lpdaac.usgs.gov/documents/647/AST__L1T_User_Guide_V3.pdf"
_LANDSAT = "https://www.usgs.gov/media/files/landsat-8-9-collection-2-level-2-science-product-guide"
_PALSAR = "https://docs.asf.alaska.edu/datasets/palsar/"
_PALSAR2 = "https://www.eorc.jaxa.jp/ALOS/en/alos-2/datause/a2_format_e.htm"
_MOSAIC = "https://www.eorc.jaxa.jp/ALOS/en/dataset/fnf_e.htm"
_JAXA_TERMS = "https://earth.jaxa.jp/en/data/policy/"
_ROUTING_CODE_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


class _CatalogModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, revalidate_instances="always"
    )

    def model_copy(self, *, update: Mapping[str, Any] | None = None, deep: bool = False) -> Self:
        del deep
        values = self.model_dump(mode="python")
        values.update(update or {})
        return type(self).model_validate(values)

    @classmethod
    def model_construct(cls, _fields_set: set[str] | None = None, **values: Any) -> Self:
        del _fields_set, values
        raise TypeError("satellite declarations require validated construction")


class ChannelCapability(_CatalogModel):
    name: NonEmpty
    quantity_kind: QuantityKind
    region: Region | None = None
    band_resolved: bool = True
    native_support_m: Positive | None = None
    effective_support_m: Positive | None = None
    delivered_spacing_m: Positive | None = None

    @property
    def physical_units(self) -> tuple[str, ...]:
        if self.quantity_kind in {"toa_radiance", "at_sensor_radiance", "surface_radiance"}:
            return ("W m-2 sr-1 um-1", "W m^-2 sr^-1 um^-1", "W m-2 sr-1 µm-1", "mW m-2 sr-1 nm-1")
        if self.quantity_kind in {"brightness_temperature", "surface_temperature"}:
            return ("K", "kelvin")
        if self.quantity_kind == "terrain_elevation":
            return ("m",)
        if self.quantity_kind == "water_vapour":
            return ("kg m-2", "kg m^-2", "kg/m2")
        if self.quantity_kind == "sar_backscatter":
            return ("1", "dimensionless", "dB")
        if self.quantity_kind in {"complex_sar", "sar_amplitude", "display_intensity"}:
            return ()
        return ("1", "dimensionless", "fraction")


class ProductCapability(_CatalogModel):
    sensor: NonEmpty
    instrument: NonEmpty
    product: NonEmpty
    level: NonEmpty
    channels: tuple[ChannelCapability, ...] = ()
    channel_inventory_complete: bool = True
    adapter_key: NonEmpty
    role: Literal["spectral", "sar", "parameters", "terrain", "rtc_auxiliary_terrain", "unknown"]
    policy_family: NonEmpty
    references: Annotated[tuple[NonEmpty, ...], Field(min_length=1)]
    limitations: tuple[NonEmpty, ...] = ()

    @field_validator("channels")
    @classmethod
    def _unique_channels(cls, value):
        if len({item.name for item in value}) != len(value):
            raise ValueError("product channels must be unique")
        return value

    @property
    def measured_regions(self) -> tuple[Region, ...]:
        return tuple(
            dict.fromkeys(
                item.region
                for item in self.channels
                if item.band_resolved and item.region is not None
            )
        )


class ChannelBinding(_CatalogModel):
    channel: NonEmpty
    quantity: NonEmpty


class SatelliteRightsDeclaration(_CatalogModel):
    access: Literal["unrecorded", "public", "registered", "restricted"] = "unrecorded"
    commercial_use: Permission = "unrecorded"
    redistribution: Permission = "unrecorded"
    terms_url: NonEmpty | None = None
    policy_version: NonEmpty | None = None
    checked_on: date | None = None
    conditions: tuple[NonEmpty, ...] = ()

    @model_validator(mode="after")
    def _known_policy(self):
        if any(item != "unrecorded" for item in (self.commercial_use, self.redistribution)):
            if self.terms_url is None or self.policy_version is None or self.checked_on is None:
                raise ValueError(
                    "known permissions require their policy URL, version and checked date"
                )
            if not self.terms_url.startswith("https://"):
                raise ValueError("policy references must use an https URL")
        if "conditional" in (self.commercial_use, self.redistribution) and not self.conditions:
            raise ValueError("conditional rights require their explicit conditions")
        return self


class SARDeclaration(_CatalogModel):
    convention: Literal["beta0", "sigma0", "gamma0"] | None = None
    encoding: Literal["complex", "amplitude", "linear_power", "dB", "DN"] | None = None
    calibrated: bool | None = None
    noise_corrected: bool | None = None
    terrain_corrected: bool | None = None
    terrain_source_reference: NonEmpty | None = None
    correction_method_reference: NonEmpty | None = None
    layover_shadow_mask_reference: NonEmpty | None = None


class SatelliteSourceDescriptor(_CatalogModel):
    """Source metadata references the existing contract instead of duplicating its provenance."""

    sensor: NonEmpty | None = None
    product: NonEmpty | None = None
    provider: NonEmpty | None = None
    platform: NonEmpty | None = None
    product_version: NonEmpty | None = None
    acquisition_id: NonEmpty | None = None
    acquired_on: date | None = None
    contract_source_id: Sha256
    metadata_component: NonEmpty | None = None
    channels: tuple[ChannelBinding, ...] = ()
    rights: SatelliteRightsDeclaration = Field(default_factory=SatelliteRightsDeclaration)
    sar: SARDeclaration = Field(default_factory=SARDeclaration)
    aster_swir_quality_reference: NonEmpty | None = None
    aster_swir_quality_status: Literal["unrecorded", "pass", "fail", "conditional"] = "unrecorded"

    @field_validator(
        "sensor",
        "product",
        "provider",
        "platform",
        "product_version",
        "acquisition_id",
        "metadata_component",
        "aster_swir_quality_reference",
        mode="before",
    )
    @classmethod
    def _explicit_unknown(cls, value):
        if isinstance(value, str) and value.strip().casefold() in {
            "unknown",
            "unrecorded",
            "undeclared",
            "unspecified",
            "not_supplied",
        }:
            return None
        return value

    @field_validator("channels")
    @classmethod
    def _distinct_bindings(cls, value):
        if len({item.channel for item in value}) != len(value) or len(
            {item.quantity for item in value}
        ) != len(value):
            raise ValueError("source channels and their physical quantities must be unique")
        return value


class QuantityRequirement(_CatalogModel):
    name: NonEmpty
    unit: NonEmpty | None = None
    calibrated: bool = False
    uncertainty: bool = False


class RoutingRequest(_CatalogModel):
    regions: tuple[Region, ...] = ()
    channels: tuple[NonEmpty, ...] = ()
    quantity_kinds: tuple[QuantityKind, ...] = ()
    quantities: tuple[QuantityRequirement, ...] = ()
    physical_units: bool = True
    horizontal: bool = False
    vertical: bool = False
    support: bool = False
    validity_mask: bool = False
    terrain_analysis: bool = False
    sar_calibrated: bool = False
    sar_noise_corrected: bool = False
    sar_terrain_corrected: bool = False
    sar_layover_shadow_mask: bool = False
    sar_convention: Literal["beta0", "sigma0", "gamma0"] | None = None
    sar_encoding: Literal["complex", "amplitude", "linear_power", "dB", "DN"] | None = None
    commercial_use: bool = False
    redistribution: bool = False


class RoutingResult(_CatalogModel):
    status: Literal["READY", "NEEDS_PROCESSING", "UNSUPPORTED", "DIAGNOSTIC_ONLY"]
    adapter_key: NonEmpty | None
    reasons: tuple[NonEmpty, ...]
    available_channels: tuple[NonEmpty, ...]
    available_regions: tuple[Region, ...]
    contract_fingerprint: Sha256
    routing_code_sha256: Sha256
    routing_fingerprint: Sha256
    rights_status: Literal["RECORDED", "CONDITIONS_PENDING", "PROHIBITED", "UNRECORDED"]
    rights_conditions: tuple[NonEmpty, ...] = ()
    scientific_references: tuple[NonEmpty, ...] = ()
    limitations: tuple[NonEmpty, ...] = ()


def _bands(
    names,
    kind: QuantityKind,
    region: Region,
    support=None,
    *,
    delivered=None,
    effective=None,
    resolved=True,
):
    return tuple(
        ChannelCapability(
            name=name,
            quantity_kind=kind,
            region=region,
            native_support_m=support,
            effective_support_m=effective if effective is not None else support,
            delivered_spacing_m=delivered if delivered is not None else support,
            band_resolved=resolved,
        )
        for name in names
    )


def _build_catalogue() -> tuple[ProductCapability, ...]:
    products = []

    def add(
        sensor,
        instrument,
        code,
        level,
        channels,
        adapter,
        role,
        policy,
        refs,
        limitations=(),
        *,
        complete=True,
    ):
        products.append(
            ProductCapability(
                sensor=sensor,
                instrument=instrument,
                product=code,
                level=level,
                channels=channels,
                adapter_key=adapter,
                role=role,
                policy_family=policy,
                references=refs,
                limitations=limitations,
                channel_inventory_complete=complete,
            )
        )

    sar_limits = (
        "Only actual acquisition polarizations are available; the listed channels are possible alternatives.",
        "Sampling, resolution and calibration depend on acquisition mode and product version.",
        "Product names do not establish applied radiometric, noise or terrain corrections.",
    )
    for code, kind, level in (
        ("L1_SLC", "complex_sar", "L1"),
        ("L1_GRD", "sar_amplitude", "L1"),
        ("S1_NRB", "sar_backscatter", "L2"),
        ("CDSE_RTC", "sar_backscatter", "provider RTC"),
    ):
        add(
            "SENTINEL_1",
            "C-SAR",
            code,
            level,
            _bands(("HH", "HV", "VH", "VV"), kind, "C_SAR"),
            "sentinel1_sar",
            "sar",
            "copernicus_sentinel",
            (_S1,),
            sar_limits,
        )

    s2_support = {
        "B01": 60.0,
        "B02": 10.0,
        "B03": 10.0,
        "B04": 10.0,
        "B05": 20.0,
        "B06": 20.0,
        "B07": 20.0,
        "B08": 10.0,
        "B8A": 20.0,
        "B09": 60.0,
        "B10": 60.0,
        "B11": 20.0,
        "B12": 20.0,
    }
    for code, kind in (("L1C", "toa_reflectance"), ("L2A", "surface_reflectance")):
        channels = tuple(
            ChannelCapability(
                name=name,
                quantity_kind=kind,
                region="SWIR" if name in {"B10", "B11", "B12"} else "VNIR",
                native_support_m=spacing,
                effective_support_m=spacing,
                delivered_spacing_m=spacing,
            )
            for name, spacing in s2_support.items()
            if code != "L2A" or name != "B10"
        )
        add(
            "SENTINEL_2",
            "MSI",
            code,
            code,
            channels,
            "sentinel2_safe",
            "spectral",
            "copernicus_sentinel",
            (_S2,),
            (
                "L2A excludes the cirrus B10 band; no MSI thermal band exists.",
                "Use product quantification and offsets, SCL and QA; resampling does not increase native support.",
            ),
        )

    for code, spacing in (("OL_1_EFR", 300.0), ("OL_1_ERR", 1200.0)):
        add(
            "SENTINEL_3_OLCI",
            "OLCI",
            code,
            "L1B",
            _bands(
                tuple(f"Oa{index:02}" for index in range(1, 22)),
                "toa_radiance",
                "VNIR",
                300.0,
                delivered=spacing,
                effective=spacing,
            ),
            "sentinel3_sen3",
            "spectral",
            "copernicus_sentinel",
            (_OLCI,),
            (
                "Reduced resolution averages 4 by 4 full-resolution observations.",
                "No OLCI SWIR or thermal channels; retain geolocation, timeliness and processing baseline.",
            ),
        )
    for code, spacing in (("OL_2_LFR", 300.0), ("OL_2_LRR", 1200.0)):
        channels = _bands(
            ("RC681", "RC865"),
            "rectified_reflectance",
            "VNIR",
            300.0,
            delivered=spacing,
            effective=spacing,
            resolved=False,
        )
        channels += tuple(
            ChannelCapability(
                name=name,
                quantity_kind=kind,
                band_resolved=False,
                native_support_m=300.0,
                effective_support_m=spacing,
                delivered_spacing_m=spacing,
            )
            for name, kind in (
                ("GIFAPAR", "vegetation_index"),
                ("OTCI", "vegetation_index"),
                ("IWV", "water_vapour"),
            )
        )
        add(
            "SENTINEL_3_OLCI",
            "OLCI",
            code,
            "L2",
            channels,
            "sentinel3_sen3",
            "parameters",
            "copernicus_sentinel",
            (_OLCI,),
            (
                "RC681/RC865 are virtual rectified reflectances, not a 21-band land surface-reflectance cube.",
                "Actual parameters depend on processor switches and validity flags.",
            ),
        )
    for code in ("OL_2_WFR", "OL_2_WRR"):
        add(
            "SENTINEL_3_OLCI",
            "OLCI",
            code,
            "L2 water",
            (),
            "sentinel3_sen3",
            "parameters",
            "copernicus_sentinel",
            (_OLCI,),
            (
                "Water-leaving reflectances and marine parameters require their own product schema; not land mineral reflectance.",
            ),
            complete=False,
        )

    slstr = _bands(("S1", "S2", "S3"), "toa_radiance", "VNIR", 500.0)
    slstr += _bands(("S4", "S5", "S6"), "toa_radiance", "SWIR", 500.0)
    slstr += _bands(("S7", "F1"), "brightness_temperature", "MWIR", 1000.0)
    slstr += _bands(("S8", "S9", "F2"), "brightness_temperature", "TIR", 1000.0)
    add(
        "SENTINEL_3_SLSTR",
        "SLSTR",
        "SL_1_RBT",
        "L1B",
        slstr,
        "sentinel3_sen3",
        "spectral",
        "copernicus_sentinel",
        (_SLSTR,),
        (
            "Nadir/oblique views and detector stripes have distinct grids; do not merge by array shape.",
            "Solar channels are TOA radiance; thermal channels are TOA brightness temperature.",
        ),
    )
    for code in ("SL_2_LST", "SL_2_WST"):
        add(
            "SENTINEL_3_SLSTR",
            "SLSTR",
            code,
            "L2",
            _bands(
                ("LST" if code == "SL_2_LST" else "SST",),
                "surface_temperature",
                "TIR",
                1000.0,
                resolved=False,
            ),
            "sentinel3_sen3",
            "parameters",
            "copernicus_sentinel",
            (_SLSTR,),
            (
                "Temperature and uncertainty are derived parameters, not an input solar/thermal spectral stack.",
                "Baseline-specific flags and uncertainty semantics must be read from the actual product.",
            ),
        )

    aster_vnir = ("B01", "B02", "B3N", "B3B")
    aster_swir = tuple(f"B{index:02}" for index in range(4, 10))
    aster_tir = tuple(f"B{index:02}" for index in range(10, 15))
    for code, level in (("AST_L1B", "L1B"), ("AST_L1T", "L1T")):
        channels = _bands(
            aster_vnir if code == "AST_L1B" else aster_vnir[:-1], "at_sensor_radiance", "VNIR", 15.0
        )
        channels += _bands(aster_swir, "at_sensor_radiance", "SWIR", 30.0)
        channels += _bands(aster_tir, "at_sensor_radiance", "TIR", 90.0)
        add(
            "ASTER",
            "ASTER",
            code,
            level,
            channels,
            "aster_hdf",
            "spectral",
            "aster_archive",
            (_ASTER, _ASTER_SWIR, _ASTER_L1T),
            (
                "At-sensor radiance is not surface reflectance; SWIR usability is acquisition-dependent.",
            ),
        )
    for code in ("AST_07", "AST_07XT"):
        channels = _bands(("B01", "B02", "B3N"), "surface_reflectance", "VNIR", 15.0)
        channels += _bands(aster_swir, "surface_reflectance", "SWIR", 30.0)
        add(
            "ASTER",
            "ASTER",
            code,
            "L2",
            channels,
            "aster_hdf",
            "spectral",
            "aster_archive",
            (_ASTER, _ASTER_SWIR),
            ("AST_07XT includes SWIR crosstalk correction; SWIR date and scene QA still apply.",),
        )
    for code, kind in (("AST_05", "surface_emissivity"), ("AST_09T", "surface_radiance")):
        add(
            "ASTER",
            "ASTER",
            code,
            "L2",
            _bands(aster_tir, kind, "TIR", 90.0),
            "aster_hdf",
            "spectral",
            "aster_archive",
            (_ASTER,),
        )
    add(
        "ASTER",
        "ASTER",
        "AST_08",
        "L2",
        _bands(("KineticTemperature",), "surface_temperature", "TIR", 90.0, resolved=False),
        "aster_hdf",
        "parameters",
        "aster_archive",
        (_ASTER,),
    )

    add(
        "ASTER",
        "ASTER stereo",
        "ASTGTM",
        "L3",
        (ChannelCapability(name="DEM", quantity_kind="terrain_elevation", band_resolved=False),),
        "aster_gdem",
        "terrain",
        "aster_archive",
        (_ASTER,),
        (
            "One arcsecond posting does not establish 30 m terrain resolution; support and vertical datum belong to the actual versioned terrain product.",
            "Stereo-derived terrain is distinct from ASTER spectral observations and has its own quality and source provenance.",
        ),
    )

    for sensor, instrument in (("LANDSAT_8", "OLI/TIRS"), ("LANDSAT_9", "OLI-2/TIRS-2")):
        l1 = _bands(tuple(f"B{index}" for index in range(1, 6)), "at_sensor_radiance", "VNIR", 30.0)
        l1 += _bands(("B6", "B7", "B9"), "at_sensor_radiance", "SWIR", 30.0)
        l1 += _bands(("B8",), "at_sensor_radiance", "PAN", 15.0)
        l1 += _bands(("B10", "B11"), "at_sensor_radiance", "TIR", 100.0, delivered=30.0)
        add(
            sensor,
            instrument,
            "C2_L1",
            "Collection 2 L1",
            l1,
            "landsat_c2_l1",
            "spectral",
            "usgs_public_domain",
            (_LANDSAT,),
            (
                "DN must be converted using the actual L1 metadata; no automatic surface correction is implied.",
            ),
        )
        sr = _bands(
            tuple(f"SR_B{index}" for index in range(1, 6)), "surface_reflectance", "VNIR", 30.0
        )
        sr += _bands(("SR_B6", "SR_B7"), "surface_reflectance", "SWIR", 30.0)
        for code in ("C2_L2SR", "C2_L2SP"):
            channels = sr
            if code == "C2_L2SP":
                channels += _bands(
                    ("ST_B10",), "surface_temperature", "TIR", 100.0, delivered=30.0, resolved=False
                )
            add(
                sensor,
                instrument,
                code,
                "Collection 2 L2",
                channels,
                "landsat_c2_l2",
                "spectral",
                "usgs_public_domain",
                (_LANDSAT,),
                (
                    "L2SR supplies only surface reflectance; L2SP adds ST_B10, not ST_B11.",
                    "30 m thermal delivery does not replace 100 m detector support; retain QA and reported temperature uncertainty.",
                ),
            )

    for sensor, instrument, ref in (
        ("ALOS_1_PALSAR", "PALSAR", _PALSAR),
        ("ALOS_2_PALSAR_2", "PALSAR-2", _PALSAR2),
    ):
        for code, kind in (("L1.1", "complex_sar"), ("L1.5", "sar_amplitude")):
            add(
                sensor,
                instrument,
                code,
                code,
                _bands(("HH", "HV", "VH", "VV"), kind, "L_SAR"),
                "palsar_ceos",
                "sar",
                "provider_product_specific",
                (ref,),
                sar_limits,
            )
        add(
            sensor,
            instrument,
            "JAXA_ANNUAL_MOSAIC",
            "mosaic",
            _bands(("HH", "HV"), "sar_backscatter", "L_SAR"),
            "jaxa_palsar_mosaic",
            "sar",
            "jaxa_research_conditional",
            (_MOSAIC, _JAXA_TERMS),
            (
                "0.8 arcsecond sampling is angular and latitude-dependent; no constant metre resolution is assigned.",
                "Mosaic year, per-pixel acquisition date, DN calibration and current versus legacy terms are product-specific.",
            ),
        )
    add(
        "ALOS_2_PALSAR_2",
        "PALSAR-2",
        "L2.1",
        "L2.1",
        _bands(("HH", "HV", "VH", "VV"), "sar_amplitude", "L_SAR"),
        "palsar_ceos",
        "sar",
        "provider_product_specific",
        (_PALSAR2,),
        sar_limits,
    )
    add(
        "ALOS_2_PALSAR_2",
        "PALSAR-2",
        "L3.1",
        "L3.1",
        _bands(("HH", "HV", "VH", "VV"), "display_intensity", "L_SAR", resolved=False),
        "palsar_display",
        "parameters",
        "provider_product_specific",
        (_PALSAR2,),
        (
            "Dynamic range compression prevents quantitative backscatter recovery; use L1.1/L1.5/L2.1 for research.",
        ),
    )
    add(
        "ALOS_1_PALSAR",
        "PALSAR",
        "ASF_RTC",
        "ASF RTC",
        _bands(("HH", "HV", "VH", "VV"), "sar_backscatter", "L_SAR"),
        "palsar_rtc",
        "sar",
        "asf_alos1_collection",
        (_PALSAR,),
        sar_limits
        + (
            "12.5 m or 30 m delivery sampling does not establish native radar or auxiliary DEM resolution.",
        ),
    )
    add(
        "ALOS_1_PALSAR",
        "auxiliary DEM",
        "ASF_RTC_AUX_DEM",
        "RTC auxiliary",
        (ChannelCapability(name="DEM", quantity_kind="terrain_elevation", band_resolved=False),),
        "rtc_auxiliary_terrain",
        "rtc_auxiliary_terrain",
        "source_dem_specific",
        (_PALSAR,),
        (
            "This is resampled SRTM/NED reference terrain, not a PALSAR-derived elevation measurement.",
            "ASF adjusts source orthometric elevations to ellipsoid heights for RTC; do not infer datum or apply a second guessed geoid correction.",
            "Keep for RTC provenance, not as an authoritative terrain-analysis DEM.",
        ),
    )
    for sensor in ("KOMPSAT", "PLANETSCOPE", "SKYSAT", "WORLDVIEW", "GEOEYE"):
        add(
            sensor,
            "product-specific",
            "PRODUCT_SPECIFIC",
            "unrecorded",
            (),
            "provider_specific",
            "unknown",
            "provider_product_specific",
            (
                "https://www.earthdata.nasa.gov/about/competitive-programs/commercial-smallsat-data-acquisition",
            ),
            (
                "Sensor model, delivered bands, calibration and rights require actual product metadata; commercial branding establishes none of them.",
            ),
            complete=False,
        )
    return tuple(products)


CATALOGUE = _build_catalogue()


def get_product(sensor: str | None, product: str | None) -> ProductCapability | None:
    """Return a known product schema; unknown identities remain unknown."""
    if sensor in {"ALOS_1_PALSAR", "ALOS_2_PALSAR_2"} and product == "L1_SLC":
        product = "L1.1"
    return next(
        (item for item in CATALOGUE if item.sensor == sensor and item.product == product), None
    )


def _rights_status(source: SatelliteSourceDescriptor, request: RoutingRequest):
    rights = source.rights
    permissions = []
    if request.commercial_use:
        permissions.append(rights.commercial_use)
    if request.redistribution:
        permissions.append(rights.redistribution)
    if "prohibited" in permissions:
        status = "PROHIBITED"
    elif (
        "unrecorded" in permissions
        or rights.terms_url is None
        or rights.policy_version is None
        or rights.checked_on is None
        or source.provider is None
        or source.product_version is None
    ):
        status = "UNRECORDED"
    elif "conditional" in permissions:
        status = "CONDITIONS_PENDING"
    else:
        status = "RECORDED"
    return status, rights.conditions


def route_dataset(
    contract: ScientificDatasetContract, source: SatelliteSourceDescriptor, request: RoutingRequest
) -> RoutingResult:
    """Assess declared physical prerequisites without processing pixels or qualifying targets."""
    contract = ScientificDatasetContract.model_validate(contract)
    source = SatelliteSourceDescriptor.model_validate(source)
    request = RoutingRequest.model_validate(request)
    product = get_product(source.sensor, source.product)
    diagnostic: list[str] = []
    unsupported: list[str] = []
    processing: list[str] = []
    limitations = list(product.limitations) if product is not None else []
    available = tuple(binding.channel for binding in source.channels)
    refs = product.references if product is not None else ()
    bands = {item.name: item for item in product.channels} if product is not None else {}
    selected = tuple(bands[name] for name in available if name in bands)
    regions = tuple(
        dict.fromkeys(
            item.region for item in selected if item.band_resolved and item.region is not None
        )
    )
    quantities = {item.name: item for item in contract.quantities}
    has_selectors = any(
        (request.regions, request.channels, request.quantity_kinds, request.quantities)
    )
    quantity_names = {item.name for item in request.quantities}
    required_channels = {
        binding.channel
        for binding in source.channels
        if not has_selectors
        or binding.channel in request.channels
        or binding.quantity in quantity_names
        or (
            binding.channel in bands
            and (
                bands[binding.channel].region in request.regions
                or bands[binding.channel].quantity_kind in request.quantity_kinds
            )
        )
    }

    if product is None:
        diagnostic.append(
            "Unknown sensor/product identity; retain input for diagnostic inspection."
        )
    elif not product.channel_inventory_complete:
        diagnostic.append(
            "Product channel schema requires a provider-specific adapter declaration."
        )
    if source.contract_source_id != contract.provenance.source_id:
        diagnostic.append("Satellite metadata does not reference the contract's source identity.")
    if source.metadata_component not in {
        item.name for item in contract.provenance.source_components
    }:
        diagnostic.append("Source metadata component is not bound to a hashed source asset.")
    for name in ("provider", "platform", "product_version", "acquisition_id"):
        if getattr(source, name) is None:
            diagnostic.append(f"Satellite {name} is unrecorded.")
    if source.acquisition_id not in contract.acquisition_ids:
        diagnostic.append("Acquisition identity is not recorded by the scientific contract.")
    if not available:
        diagnostic.append("Actual delivered channels are unrecorded.")
    for binding in source.channels:
        if (
            product is not None
            and product.channel_inventory_complete
            and binding.channel not in bands
        ):
            diagnostic.append(
                f"{binding.channel}: channel is not available in the declared product."
            )
        quantity = quantities.get(binding.quantity)
        if quantity is None:
            diagnostic.append(
                f"{binding.channel}: bound physical quantity {binding.quantity!r} is absent."
            )
        elif request.physical_units and binding.channel in required_channels:
            if quantity.unit is None:
                diagnostic.append(f"{binding.channel}: physical unit is unrecorded.")
            elif quantity.unit.casefold() in {"dn", "digital_number", "digital number", "counts"}:
                processing.append(
                    f"{binding.channel}: digital counts require product-specific physical calibration."
                )
            elif (
                binding.channel in bands
                and bands[binding.channel].physical_units
                and quantity.unit not in bands[binding.channel].physical_units
            ):
                diagnostic.append(
                    f"{binding.channel}: declared unit {quantity.unit!r} does not match the verified product quantity units {bands[binding.channel].physical_units!r}; an explicit adapter unit declaration/conversion is required."
                )
    for region in request.regions:
        if product is not None and product.channel_inventory_complete and region not in regions:
            if not available and region in product.measured_regions:
                diagnostic.append(f"{region}: actual delivered channel inventory is unrecorded.")
            else:
                unsupported.append(
                    f"{region}: measured region is unavailable in the actual delivered channels."
                )
    for channel in request.channels:
        if channel not in available:
            if available and product is not None and product.channel_inventory_complete:
                unsupported.append(
                    f"{channel}: required channel is absent from the delivered channels."
                )
            else:
                diagnostic.append(f"{channel}: actual channel availability is unrecorded.")
    for kind in request.quantity_kinds:
        if (
            product is not None
            and product.channel_inventory_complete
            and not any(item.quantity_kind == kind for item in selected)
        ):
            if not available and any(item.quantity_kind == kind for item in product.channels):
                diagnostic.append(f"{kind}: actual delivered quantity inventory is unrecorded.")
            else:
                unsupported.append(
                    f"{kind}: requested physical quantity is not supplied by the delivered product."
                )
    for requirement in request.quantities:
        try:
            contract.require_quantity(
                requirement.name,
                unit=requirement.unit,
                calibrated=requirement.calibrated,
                uncertainty=requirement.uncertainty,
            )
        except ScientificPrerequisiteError as exc:
            diagnostic.append(str(exc))
    for prerequisite in ("horizontal", "vertical", "support"):
        if getattr(request, prerequisite):
            try:
                contract.require_spatial(**{prerequisite: True})
            except ScientificPrerequisiteError as exc:
                diagnostic.append(str(exc))
    if request.validity_mask and not contract.quality.validity_fields:
        diagnostic.append("A source validity mask is required and unrecorded.")
    if contract.quality.data_validation == "fail":
        diagnostic.append("Scientific contract records failed data validation.")
    if request.terrain_analysis and product is not None:
        if product.role == "rtc_auxiliary_terrain":
            limitations.append(
                "RTC auxiliary terrain is dependent on its source DEM. Work at declared source support; delivered SAR grid spacing is not independent terrain resolution. Prefer the original DEM and retain provider use cautions."
            )
            try:
                contract.require_spatial(horizontal=True, vertical=True, support=True)
            except ScientificPrerequisiteError as exc:
                diagnostic.append(f"RTC auxiliary terrain: {exc}")
            if not contract.spatial.native_resolution:
                diagnostic.append("RTC auxiliary terrain source resolution is unrecorded.")
        elif not any(item.quantity_kind == "terrain_elevation" for item in selected):
            unsupported.append("Terrain elevation is unavailable in this product.")

    swir_needed = any(name in bands and bands[name].region == "SWIR" for name in required_channels)
    if source.sensor == "ASTER" and swir_needed:
        if source.acquired_on is None:
            diagnostic.append(
                "ASTER SWIR acquisition date is unrecorded; historical eligibility cannot be established."
            )
        elif source.acquired_on >= date(2008, 4, 1):
            unsupported.append(
                "ASTER SWIR acquisitions since April 2008 are unusable under the instrument advisory."
            )
        elif source.aster_swir_quality_status == "fail":
            unsupported.append("Source-specific ASTER SWIR quality validation failed.")
        elif date(2007, 5, 1) <= source.acquired_on <= date(2008, 1, 31) and (
            source.aster_swir_quality_status != "pass"
            or source.aster_swir_quality_reference
            not in {
                item.name
                for item in (*contract.provenance.source_components, *contract.provenance.payloads)
            }
        ):
            diagnostic.append(
                "ASTER SWIR saturation advisory interval requires source-specific scene quality evidence."
            )

    sar_requested = any(
        (
            request.sar_calibrated,
            request.sar_noise_corrected,
            request.sar_terrain_corrected,
            request.sar_layover_shadow_mask,
            request.sar_convention,
            request.sar_encoding,
        )
    )
    if sar_requested:
        if product is not None and product.role != "sar":
            unsupported.append(
                "Requested quantitative SAR prerequisites are unavailable in this product."
            )
        elif product is not None:
            for field, needed, label in (
                ("calibrated", request.sar_calibrated, "radiometric calibration"),
                ("noise_corrected", request.sar_noise_corrected, "noise correction"),
                ("terrain_corrected", request.sar_terrain_corrected, "terrain correction"),
            ):
                if needed:
                    state = getattr(source.sar, field)
                    if state is None:
                        diagnostic.append(f"SAR {label} state is unrecorded.")
                    elif not state:
                        processing.append(f"SAR {label} is required.")
            for actual, required, label in (
                (source.sar.convention, request.sar_convention, "backscatter convention"),
                (source.sar.encoding, request.sar_encoding, "encoding"),
            ):
                if required is not None:
                    if actual is None:
                        diagnostic.append(f"SAR {label} is unrecorded.")
                    elif actual != required:
                        processing.append(f"SAR {label} requires {required!r}; got {actual!r}.")
            if (
                request.sar_terrain_corrected
                and source.sar.terrain_corrected is True
                and (
                    source.sar.terrain_source_reference is None
                    or source.sar.correction_method_reference is None
                )
            ):
                diagnostic.append(
                    "Applied SAR terrain correction requires source terrain and method references."
                )
            if request.sar_layover_shadow_mask and source.sar.layover_shadow_mask_reference is None:
                diagnostic.append("SAR layover/shadow validity support is unrecorded.")

    status = (
        "UNSUPPORTED"
        if unsupported
        else "DIAGNOSTIC_ONLY"
        if diagnostic
        else "NEEDS_PROCESSING"
        if processing
        else "READY"
    )
    fingerprint = contract.fingerprint()
    identity = {
        "catalog_version": 1,
        "routing_code_sha256": _ROUTING_CODE_SHA256,
        "contract": fingerprint,
        "source": source.model_dump(mode="json"),
        "request": request.model_dump(mode="json"),
        "product": product.model_dump(mode="json") if product is not None else None,
    }
    routing_fingerprint = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()
    rights_status, conditions = _rights_status(source, request)
    return RoutingResult(
        status=status,
        adapter_key=product.adapter_key if product is not None else None,
        reasons=tuple(unsupported + diagnostic + processing),
        available_channels=available,
        available_regions=regions,
        contract_fingerprint=fingerprint,
        routing_code_sha256=_ROUTING_CODE_SHA256,
        routing_fingerprint=routing_fingerprint,
        rights_status=rights_status,
        rights_conditions=conditions,
        scientific_references=refs,
        limitations=tuple(limitations),
    )
