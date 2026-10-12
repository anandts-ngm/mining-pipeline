"""Portable inputs and explicit interpretation of instrument metadata."""

from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.geochemistry.pxrf import SCREENING_ELEMENTS
from mining_pipeline.core.geochemistry.pxrf_readers import ControlKind
from mining_pipeline.strict_json import load_json


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TableSource(Contract):
    path: Path
    sheet: str | int = 0
    header: int = Field(default=0, ge=0)
    columns: dict[str, str] = Field(default_factory=dict)


class Source(Contract):
    id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    path: Path
    role: Literal["primary", "qa", "subset"] = "primary"
    sheet: str | None = None
    metadata_columns: dict[str, str] = Field(default_factory=dict)
    native_unit: str | None = None
    projected_epsg: int | None = None
    unit_basis: str | None = None
    instrument: str | None = None
    crosswalk_column: str | None = None
    crosswalk_status_column: str | None = None
    duplicate_status: str = "DUPLICATE_PARENT"

    @model_validator(mode="after")
    def explicit_units(self) -> Self:
        if self.native_unit and not self.unit_basis:
            raise ValueError("a native unit declaration needs its source basis")
        if self.metadata_columns and not self.sheet:
            raise ValueError("metadata column overrides require an explicit native-table sheet")
        if self.crosswalk_status_column and not self.crosswalk_column:
            raise ValueError("a crosswalk status needs a target sample column")
        return self


class Population(Contract):
    id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    name: str
    sources: tuple[Source, ...] = Field(min_length=1)
    control_codes: dict[str, ControlKind] = Field(default_factory=dict)
    control_aliases: dict[str, str] = Field(default_factory=dict)
    control_register: TableSource | None = None
    control_kind_values: dict[str, ControlKind] = Field(default_factory=dict)
    control_code_prefix: str = ""
    duplicate_parent_pattern: str | None = None
    duplicate_parent_replacement: str = ""
    maximum_repeat_position_distance_m: float = Field(default=10, ge=0)
    reference_samples: TableSource | None = None

    @model_validator(mode="after")
    def source_identity(self) -> Self:
        ids = [s.id for s in self.sources]
        if len(ids) != len(set(ids)) or not any(s.role == "primary" for s in self.sources):
            raise ValueError("a population needs unique source IDs and a primary source")
        return self


class CampaignSpec(Contract):
    schema_version: Literal[1] = 1
    name: str
    epsg: int = Field(gt=0)
    input_root: Path = Path(".")
    populations: tuple[Population, ...] = Field(min_length=1)
    elements: tuple[str, ...] = SCREENING_ELEMENTS
    certificates: TableSource | None = None
    certificate_code_prefix: str = ""
    duplicate_good_pct: float = Field(default=30, gt=0)
    duplicate_investigate_pct: float = Field(default=50, gt=0)
    controls_one_in: int = Field(default=20, gt=0)

    @model_validator(mode="after")
    def validate_campaign(self) -> Self:
        from pyproj import CRS

        crs = CRS.from_epsg(self.epsg)
        if not crs.is_projected or any(a.unit_conversion_factor != 1 for a in crs.axis_info):
            raise ValueError("pXRF campaign coordinates require a projected CRS in metres")
        if len({p.id for p in self.populations}) != len(self.populations):
            raise ValueError("population IDs must be unique")
        if self.duplicate_investigate_pct < self.duplicate_good_pct:
            raise ValueError("duplicate investigation tolerance must exceed the good tolerance")
        return self


def load_spec(path: Path, *, input_root: Path | None = None) -> CampaignSpec:
    path = path.resolve()
    spec = CampaignSpec.model_validate(load_json(path))
    root = input_root if input_root is not None else spec.input_root.expanduser()
    root = root.resolve() if root.is_absolute() else (path.parent / root).resolve()
    return spec.model_copy(update={"input_root": root})


class RefreshSpec(Contract):
    product_directory: Path = Path("pXRF_Campaign")
    scenes: tuple[Path, ...] = ()
    qgis_projects: tuple[Path, ...] = ()
    replace_overlay_prefixes: tuple[str, ...] = ()
    replace_qgis_groups: tuple[str, ...] = ("pXRF field screening",)

    @model_validator(mode="after")
    def validate_targets(self) -> Self:
        for path in (self.product_directory, *self.scenes, *self.qgis_projects):
            if path.is_absolute() or ".." in path.parts or path == Path("."):
                raise ValueError("refresh paths must be relative and stay inside the delivery")
        if any(not p.strip() for p in self.replace_overlay_prefixes + self.replace_qgis_groups):
            raise ValueError("replacement selectors cannot be empty")
        if len(set(self.scenes)) != len(self.scenes) or len(set(self.qgis_projects)) != len(
            self.qgis_projects
        ):
            raise ValueError("refresh targets cannot repeat")
        return self
