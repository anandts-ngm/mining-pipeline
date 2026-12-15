"""Shared spectral prerequisites carried inside the canonical scientific contract."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.scientific_contract import (
    NonEmpty,
    ScientificDatasetContract,
    ScientificPrerequisiteError,
    Sha256,
    canonical_parameters,
)

Region = Literal["VNIR", "SWIR", "TIR"]
Quantity = Literal[
    "digital_number",
    "stored_surface_product",
    "at_sensor_radiance",
    "toa_reflectance",
    "surface_reflectance",
    "surface_emissivity",
    "surface_temperature",
    "spectral_index",
    "spectral_group_count",
    "ndvi",
    "quality_flags",
    "display_rgb",
    "thermal_uncertainty",
    "emissivity_uncertainty",
    "atmospheric_radiance",
    "atmospheric_transmittance",
    "cloud_distance",
    "reflectance_uncertainty",
    "mineral_identification",
    "mineral_uncertainty",
    "mineral_band_depth",
    "mineral_fit",
    "observation_count",
]
Positive = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class _SpectralModel(BaseModel):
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
        raise TypeError("spectral declarations require validated construction")


class SpectralBand(_SpectralModel):
    band_id: NonEmpty
    region: Region | None
    radiometric_quantity: Quantity
    source_asset_sha256: Sha256
    source_record_locator: NonEmpty
    wavelength_range_um: tuple[Positive, Positive] | None = None
    wavelength_basis: NonEmpty | None = None
    wavelength_center_um: Positive | None = None
    fwhm_um: Positive | None = None
    bad_band: bool = False
    native_resolution_m: Positive | None = None
    source_resolution_m: tuple[Positive, Positive] | None = None
    source_resolution_basis: NonEmpty | None = None
    role: Literal["science", "quality", "auxiliary"] = "science"

    @model_validator(mode="after")
    def _physical_band(self):
        if (
            self.wavelength_center_um is not None or self.fwhm_um is not None
        ) and self.wavelength_basis is None:
            raise ValueError("spectral centre and FWHM require their source basis")
        if self.role == "science" and self.region is None:
            raise ValueError("science bands require a spectral region")
        if self.wavelength_range_um is not None:
            if self.wavelength_range_um[0] >= self.wavelength_range_um[1]:
                raise ValueError("wavelength bounds must increase")
            if self.wavelength_basis is None:
                raise ValueError("wavelength bounds require their source basis")
        if self.source_resolution_m is not None and self.source_resolution_basis is None:
            raise ValueError("source sampling requires its spatial basis")
        if self.region == "TIR" and self.radiometric_quantity in {
            "toa_reflectance",
            "surface_reflectance",
        }:
            raise ValueError("TIR cannot be declared as reflected optical radiation")
        if self.region in {"VNIR", "SWIR"} and self.radiometric_quantity in {
            "surface_temperature",
            "surface_emissivity",
            "thermal_uncertainty",
            "emissivity_uncertainty",
        }:
            raise ValueError("thermal temperature/emissivity requires TIR support")
        return self


class SpectralStage(_SpectralModel):
    name: Literal[
        "calibration",
        "quality_mask",
        "alignment",
        "atmospheric_correction",
        "terrain_illumination_correction",
        "emissivity_retrieval",
    ]
    status: Literal["applied", "provider_applied", "not_applied", "not_applicable", "unrecorded"]
    basis: NonEmpty


class SpectralProcessing(_SpectralModel):
    format_version: Literal["1.0.0"] = "1.0.0"
    sensor: NonEmpty
    source_product: NonEmpty
    acquisition_time: NonEmpty | None = None
    processing_version: NonEmpty | None = None
    output_quantity: Quantity
    bands: Annotated[tuple[SpectralBand, ...], Field(min_length=1)]
    stages: tuple[SpectralStage, ...]
    method: NonEmpty
    formula: NonEmpty | None = None
    limitations: tuple[NonEmpty, ...] = ()

    @model_validator(mode="after")
    def _unique_inputs_and_stages(self):
        keys = [(b.source_asset_sha256, b.source_record_locator, b.band_id) for b in self.bands]
        if len(keys) != len(set(keys)):
            raise ValueError("spectral source bands must have unique original record identities")
        if len({s.name for s in self.stages}) != len(self.stages):
            raise ValueError("spectral processing stages must be unique")
        return self


_UNITS = {
    **{
        name: {"1"}
        for name in (
            "toa_reflectance",
            "surface_reflectance",
            "surface_emissivity",
            "spectral_index",
            "spectral_group_count",
            "ndvi",
            "emissivity_uncertainty",
            "atmospheric_transmittance",
            "reflectance_uncertainty",
            "mineral_uncertainty",
            "mineral_band_depth",
            "mineral_fit",
            "observation_count",
        )
    },
    "surface_temperature": {"K"},
    "thermal_uncertainty": {"K"},
    "at_sensor_radiance": {"W/m2/sr/um", "W m-2 sr-1 um-1"},
    "atmospheric_radiance": {"W/m2/sr/um", "W m-2 sr-1 um-1"},
    "cloud_distance": {"m", "km"},
    "quality_flags": {"bitfield", "1"},
    "mineral_identification": {"class_code", "1"},
    "display_rgb": {"display_code", "1"},
    "digital_number": {"DN"},
    "stored_surface_product": {"stored_value", "DN"},
}


def _validate_binding(contract: ScientificDatasetContract, processing: SpectralProcessing) -> None:
    if contract.representation not in {"raster", "image"}:
        raise ValueError("spectral processing requires a raster or image payload")
    units = _UNITS[processing.output_quantity]
    if not contract.quantities or any(q.unit not in units for q in contract.quantities):
        raise ValueError(
            f"spectral quantity {processing.output_quantity} requires unit in {sorted(units)}"
        )
    sources = {asset.sha256 for asset in contract.provenance.source_components}
    if any(band.source_asset_sha256 not in sources for band in processing.bands):
        raise ValueError("spectral band references a source hash absent from canonical provenance")
    support = band_support_m(processing)
    if (
        support
        and contract.spatial.native_resolution
        and min(contract.spatial.native_resolution[:2]) < max(support)
    ):
        raise ValueError(
            "declared native support is finer than a contributing band; output grid spacing is not native support"
        )


def band_support_m(processing: SpectralProcessing) -> list[float]:
    """Every spatial sampling the bands of a spectral product declare: each band's native
    resolution and its source sampling along both axes, in metres."""

    support = [
        band.native_resolution_m
        for band in processing.bands
        if band.native_resolution_m is not None
    ]
    support.extend(
        spacing for band in processing.bands for spacing in band.source_resolution_m or ()
    )
    return support


def declared_support_m(contract: ScientificDatasetContract) -> float | None:
    """The coarsest spatial support a raster's contract declares: its native resolution and,
    where it declares its spectral processing, every band's sampling (:func:`band_support_m`);
    None where it declares none."""

    found = list(contract.spatial.native_resolution)
    if "spectral_processing" in contract.provenance.parameters:
        found.extend(band_support_m(read_spectral_processing(contract)))
    return max(found, default=None)


def bind_spectral_processing(
    contract: ScientificDatasetContract, processing: SpectralProcessing
) -> ScientificDatasetContract:
    """Extend adapter parameters without introducing another payload or source identity."""
    _validate_binding(contract, processing)
    parameters = contract.provenance.parameters
    parameters["spectral_processing"] = processing.model_dump(mode="json")
    return contract.model_copy(
        update={
            "provenance": contract.provenance.model_copy(
                update={"parameters_json": canonical_parameters(parameters)}
            )
        }
    )


def read_spectral_processing(contract: ScientificDatasetContract) -> SpectralProcessing:
    """Require the current shared declaration; older descriptive tags are not a substitute."""
    try:
        declaration = contract.provenance.parameters["spectral_processing"]
        processing = SpectralProcessing.model_validate_json(
            json.dumps(declaration, allow_nan=False)
        )
        _validate_binding(contract, processing)
    except (KeyError, ValueError, TypeError) as error:
        raise ScientificPrerequisiteError(
            f"spectral processing declaration is missing or invalid: {error}"
        ) from error
    return processing


def require_spectral_processing(
    contract: ScientificDatasetContract,
    *,
    output_quantities: tuple[str, ...] = (),
    regions: tuple[str, ...] = (),
    input_quantities: tuple[str, ...] = (),
    calibrated: bool = True,
    screened: bool = False,
    support: bool = True,
) -> SpectralProcessing:
    """Check the measurement prerequisites of a consuming method, independently of approval."""
    processing = read_spectral_processing(contract)
    if output_quantities and processing.output_quantity not in output_quantities:
        raise ScientificPrerequisiteError(
            f"spectral output quantity {processing.output_quantity!r} cannot satisfy {output_quantities}"
        )
    science = tuple(b for b in processing.bands if b.role == "science")
    available = {band.region for band in science}
    if not set(regions) <= available:
        raise ScientificPrerequisiteError(
            f"required spectral regions {regions} are absent; available={sorted(str(r) for r in available)}"
        )
    if input_quantities and (
        not science or any(b.radiometric_quantity not in input_quantities for b in science)
    ):
        raise ScientificPrerequisiteError(
            f"spectral method requires radiometric inputs in {input_quantities}"
        )
    stages = {stage.name: stage.status for stage in processing.stages}
    if calibrated and stages.get("calibration") not in {"applied", "provider_applied"}:
        raise ScientificPrerequisiteError("spectral calibration is not established")
    if screened and (
        stages.get("quality_mask") not in {"applied", "provider_applied"}
        or not contract.quality.validity_fields
    ):
        raise ScientificPrerequisiteError("spectral method requires an applied quality mask")
    if support:
        contract.require_spatial(horizontal=True, support=True)
        if not science or any(b.native_resolution_m is None for b in science):
            raise ScientificPrerequisiteError("spectral native spatial support is unrecorded")
    return processing
