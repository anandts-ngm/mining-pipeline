"""Typed numerical processing contracts shared by phases and packaged installations."""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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


class Phase04Criterion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    criterion_id: str
    maximum_points: int = Field(ge=1, le=100)
    scoring_semantics: Literal["ranged-prospect-level"]


class Phase04ClassBand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    class_id: Literal["A", "B", "C", "D"]
    minimum_score: int = Field(ge=0, le=100)
    maximum_score: int = Field(ge=0, le=100)

    @model_validator(mode="after")
    def _ordered(self) -> Phase04ClassBand:
        if self.minimum_score > self.maximum_score:
            raise ValueError("Phase 04 class-band bounds are reversed")
        return self


class Phase04MigrationContract(BaseModel):
    """Prospect scoring parameters and compatibility identifiers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    format_version: Literal["1.2.0"]
    phase_id: Literal["04"]
    compatible_authority_sha256s: tuple[str, ...] = ()
    target_geometry: Literal["human-reviewed-prospect-polygons"]
    criteria: tuple[Phase04Criterion, ...] = Field(min_length=1)
    class_bands: tuple[Phase04ClassBand, ...] = Field(min_length=1)

    @field_validator("compatible_authority_sha256s")
    @classmethod
    def _valid_predecessors(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(values)) != len(values) or any(
            len(value) != 64 or any(c not in "0123456789abcdef" for c in value) for value in values
        ):
            raise ValueError("compatible authority hashes must be unique SHA-256 values")
        return values

    @model_validator(mode="after")
    def _complete_scoring_contract(self) -> Phase04MigrationContract:
        canonical = _load_packaged_json("phase04_migration.json")
        if not isinstance(canonical, dict):
            raise ValueError("Phase 04 scoring contract must be a JSON object")
        canonical = cast(dict[str, Any], canonical)
        expected = tuple(Phase04Criterion.model_validate(item) for item in canonical["criteria"])
        if self.criteria != expected or sum(item.maximum_points for item in self.criteria) != 100:
            raise ValueError("Phase 04 target criteria must match the adopted desktop matrix")
        expected_bands = tuple(
            Phase04ClassBand.model_validate(item) for item in canonical["class_bands"]
        )
        if self.class_bands != expected_bands:
            raise ValueError("Phase 04 target class bands must match the scoring contract")
        if (
            tuple(item.class_id for item in self.class_bands) != ("A", "B", "C", "D")
            or self.class_bands[0].maximum_score != 100
            or self.class_bands[-1].minimum_score != 0
            or any(
                higher.minimum_score != lower.maximum_score + 1
                for higher, lower in zip(self.class_bands, self.class_bands[1:], strict=False)
            )
        ):
            raise ValueError("Phase 04 class bands must cover 0-100 once without gaps or overlaps")
        return self


def load_terrain_profiles() -> TerrainProfileContract:
    return TerrainProfileContract.model_validate(_load_packaged_json("terrain_profiles.json"))


def load_phase04_migration_contract() -> Phase04MigrationContract:
    return Phase04MigrationContract.model_validate(_load_packaged_json("phase04_migration.json"))


def methodology_resource_bytes(filename: str) -> bytes:
    """Read versioned processing controls from the installed package or checkout."""

    try:
        resource = resources.files("mining_pipeline").joinpath("methodology_data", filename)
        return resource.read_bytes()
    except (FileNotFoundError, OSError):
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
