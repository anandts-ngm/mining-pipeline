"""Typed numerical processing contracts shared by phases and packaged installations."""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.strict_json import StrictJSONError, parse_json


class MethodologyError(ValueError):
    """A versioned processing contract is malformed or unavailable."""


class DemProcessingProfile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    profile_id: str
    product_id: Literal["COPERNICUS_GLO30", "GEDTM30", "ALOS_AW3D30"]
    surface_type: Literal["DSM", "estimated_DTM"]
    nominal_resolution_m: float | None = Field(default=None, gt=0)
    native_resolution_m: float | None = Field(default=None, gt=0)
    vertical_datum: str
    source_qualification: str = "Native terrain support and vertical datum unverified"
    clip_buffer_m: int = Field(gt=0)
    raster_derivatives: bool
    vector_hydrology: bool
    sink_treatment: Literal["fill-depressions", "not-applied"]
    contour_interval_m: float | None = Field(default=None, gt=0)
    stream_threshold_cells: int | None = Field(default=None, gt=0)
    minimum_basin_area_ha: float | None = Field(default=None, ge=0)
    rationale: str

    @model_validator(mode="after")
    def _hydrology_parameters_are_complete(self) -> DemProcessingProfile:
        if "palsar" in self.profile_id.casefold():
            raise ValueError(
                "PALSAR terrain profiles are retired; preserve source snapshots and select a supported elevation product"
            )
        expected = {
            "COPERNICUS_GLO30": ("DSM", "EGM2008"),
            "GEDTM30": ("estimated_DTM", "EGM2008"),
            "ALOS_AW3D30": ("DSM", "EGM96"),
        }[self.product_id]
        if (self.surface_type, self.vertical_datum) != expected or self.native_resolution_m != 30.0:
            raise ValueError(
                "global terrain product requires its declared surface model, datum and 30 m nominal native support"
            )

        parameters = (
            self.contour_interval_m,
            self.stream_threshold_cells,
            self.minimum_basin_area_ha,
        )
        if self.vector_hydrology:
            if self.sink_treatment != "fill-depressions" or any(
                value is None for value in parameters
            ):
                raise ValueError("vector hydrology requires complete processing parameters")
        elif self.sink_treatment != "not-applied" or any(value is not None for value in parameters):
            raise ValueError("non-hydrology DEM profile cannot carry hydrology parameters")
        return self


class TerrainProfileContract(BaseModel):
    """The declared global elevation products and how each is processed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    format_version: Literal["2.0.0"]
    scientific_use: Literal["support-evidence-only"]
    dem_profiles: tuple[DemProcessingProfile, ...]
    parameter_policy: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _one_profile_per_product(self) -> TerrainProfileContract:
        products = tuple(item.product_id for item in self.dem_profiles)
        if sorted(products) != ["ALOS_AW3D30", "COPERNICUS_GLO30", "GEDTM30"]:
            raise ValueError("terrain contract declares GLO30, GEDTM30 and AW3D30 once each")
        if len({item.profile_id for item in self.dem_profiles}) != len(self.dem_profiles):
            raise ValueError("terrain profile IDs must be unique")
        return self


def load_terrain_profiles() -> TerrainProfileContract:
    return TerrainProfileContract.model_validate(_load_packaged_json("terrain_profiles.json"))


def methodology_resource_bytes(filename: str) -> bytes:
    """Read versioned processing controls from the installed package or checkout."""

    try:
        resource = resources.files("mining_pipeline").joinpath("methodology_data", filename)
        return resource.read_bytes()
    except FileNotFoundError, OSError:
        try:
            checkout = Path(__file__).parents[3] / "config" / "methodology" / filename
            return checkout.read_bytes()
        except (FileNotFoundError, OSError) as exc:
            raise MethodologyError(
                f"packaged methodology resource is unavailable: {filename}"
            ) from exc


def _load_packaged_json(filename: str) -> object:
    try:
        return parse_json(methodology_resource_bytes(filename), label=f"methodology {filename}")
    except StrictJSONError as exc:
        raise MethodologyError(f"packaged methodology JSON is invalid: {filename}") from exc
