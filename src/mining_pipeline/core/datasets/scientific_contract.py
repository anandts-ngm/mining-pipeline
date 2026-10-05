"""Adapter-owned scientific meaning bound to existing portable dataset identities.

Declarations describe observations without inventing missing units, coordinates or
validation. A recorded contract is not independent scientific validation. Consumers
must request the prerequisites of their physical operation explicitly.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

if TYPE_CHECKING:
    from mining_pipeline.core.datasets.normalized_data import NormalizedData

NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Finite = Annotated[float, Field(allow_inf_nan=False)]
NonNegative = Annotated[float, Field(ge=0, allow_inf_nan=False)]
ValidationStatus = Literal["unrecorded", "pass", "fail", "conditional"]


def _explicit_unknown(value):
    if isinstance(value, str) and value.strip().casefold() in {
        "unknown",
        "unrecorded",
        "undeclared",
        "unspecified",
        "not_supplied",
    }:
        return None
    return value


class ScientificPrerequisiteError(ValueError):
    """A physical operation requires scientific declarations that are unavailable."""


class _ContractModel(BaseModel):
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
        raise TypeError("scientific contracts require validated construction")


class UncertaintyDeclaration(_ContractModel):
    kind: Literal[
        "unrecorded",
        "reported",
        "standard_deviation",
        "standard_error",
        "absolute_bound",
        "sensitivity_range",
    ] = "unrecorded"
    unit: NonEmpty | None = None
    value: NonNegative | None = None
    field: NonEmpty | None = None
    coverage_probability: Annotated[float, Field(gt=0, le=1, allow_inf_nan=False)] | None = None
    basis: NonEmpty | None = None

    @model_validator(mode="after")
    def _declared_uncertainty(self):
        if self.kind == "unrecorded":
            if any(
                item is not None
                for item in (self.unit, self.value, self.field, self.coverage_probability)
            ):
                raise ValueError("unrecorded uncertainty cannot claim a unit, value or coverage")
        elif self.unit is None or (self.value is None) == (self.field is None):
            raise ValueError("recorded uncertainty requires a unit and exactly one value or field")
        if self.kind == "reported" and (
            self.basis is None or self.coverage_probability is not None
        ):
            raise ValueError(
                "reported uncertainty requires its source basis and no invented coverage"
            )
        return self


class QuantityDeclaration(_ContractModel):
    name: NonEmpty
    field: NonEmpty | None = None
    table: NonEmpty | None = None
    unit: NonEmpty | None = None
    source_unit: NonEmpty | None = None
    calibration_scale: Finite | None = None
    calibration_offset: Finite | None = None
    calibration_applied: bool = False
    uncertainty: UncertaintyDeclaration = Field(default_factory=UncertaintyDeclaration)

    @field_validator("unit", "source_unit", mode="before")
    @classmethod
    def _explicit_unknown_units(cls, value):
        return _explicit_unknown(value)

    @model_validator(mode="after")
    def _calibration_and_uncertainty(self):
        if (self.calibration_scale is None) != (self.calibration_offset is None):
            raise ValueError("calibration requires both scale and offset")
        if self.calibration_applied and (
            self.unit is None or self.calibration_scale is None or self.calibration_offset is None
        ):
            raise ValueError("applied calibration requires its unit, scale and offset")
        if self.table is not None and self.field is None:
            raise ValueError("a table quantity requires an explicit field")
        if self.uncertainty.kind != "unrecorded" and self.uncertainty.unit != self.unit:
            raise ValueError("absolute uncertainty must use the quantity's declared unit")
        return self


class SpatialDeclaration(_ContractModel):
    source_crs: NonEmpty | None = None
    processing_crs: NonEmpty | None = None
    coordinate_convention: NonEmpty | None = None
    horizontal_unit: NonEmpty | None = None
    vertical_unit: NonEmpty | None = None
    source_vertical_datum: NonEmpty | None = None
    processing_vertical_datum: NonEmpty | None = None
    native_resolution: tuple[Finite, ...] = ()
    support_kind: Literal[
        "unknown",
        "nonspatial",
        "point",
        "grid",
        "cell",
        "electrode",
        "surface",
        "interval",
        "image",
    ] = "unknown"

    @field_validator(
        "source_crs",
        "processing_crs",
        "coordinate_convention",
        "horizontal_unit",
        "vertical_unit",
        "source_vertical_datum",
        "processing_vertical_datum",
        mode="before",
    )
    @classmethod
    def _explicit_unknown_coordinates(cls, value):
        return _explicit_unknown(value)

    @field_validator("source_crs", "processing_crs")
    @classmethod
    def _valid_crs(cls, value):
        if value is not None:
            from pyproj import CRS
            from pyproj.exceptions import CRSError

            try:
                CRS.from_user_input(value)
            except CRSError as exc:
                raise ValueError("invalid declared CRS") from exc
        return value

    @field_validator("native_resolution")
    @classmethod
    def _positive_resolution(cls, value):
        if any(not math.isfinite(item) or item <= 0 for item in value):
            raise ValueError("native resolution must be finite and positive")
        return value


class QualityDeclaration(_ContractModel):
    validity_fields: tuple[NonEmpty, ...] = ()
    support_fields: tuple[NonEmpty, ...] = ()
    support_status: Literal["unrecorded", "recorded", "absent"] = "unrecorded"
    decision_qualification: Literal["unrecorded", "eligible", "diagnostic_only", "unsupported"] = (
        "unrecorded"
    )
    software_validation: ValidationStatus = "unrecorded"
    numerical_validation: ValidationStatus = "unrecorded"
    scientific_validation: ValidationStatus = "unrecorded"
    data_validation: ValidationStatus = "unrecorded"
    model_support_reference: NonEmpty | None = None
    limitations: tuple[NonEmpty, ...] = ()


class OriginalRecordLocator(_ContractModel):
    table: NonEmpty
    fields: Annotated[tuple[NonEmpty, ...], Field(min_length=1)]
    basis: NonEmpty

    @field_validator("fields")
    @classmethod
    def _source_fields(cls, value):
        if len(set(value)) != len(value) or {"_source_id", "_source_record"}.intersection(value):
            raise ValueError(
                "original record locators must be unique domain fields, not transport ids"
            )
        return value


class HashedAsset(_ContractModel):
    name: NonEmpty
    sha256: Sha256
    path: NonEmpty | None = None


class SoftwareVersion(_ContractModel):
    name: NonEmpty
    version: NonEmpty


def canonical_parameters(parameters: dict) -> str:
    """Immutable JSON text preserves arbitrary adapter parameters without mutable nested state."""
    encoded = json.dumps(parameters, ensure_ascii=False, sort_keys=True, allow_nan=False)
    decoded = json.loads(encoded)
    if not isinstance(decoded, dict):
        raise ValueError("scientific parameters must be a JSON object")
    if decoded != parameters:
        raise ValueError("scientific parameters must use JSON string keys and JSON values")
    return json.dumps(decoded, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class ScientificProvenance(_ContractModel):
    source_id: Sha256
    source_components: Annotated[tuple[HashedAsset, ...], Field(min_length=1)]
    payloads: Annotated[tuple[HashedAsset, ...], Field(min_length=1)]
    reader_code: tuple[HashedAsset, ...] = ()
    software: tuple[SoftwareVersion, ...] = ()
    parameters_json: str = "{}"
    normalization_dependency_sha256: Sha256 | None = None

    @field_validator("source_components", "payloads", "reader_code", "software")
    @classmethod
    def _unique_sorted_names(cls, value):
        names = [item.name for item in value]
        if len(set(names)) != len(names):
            raise ValueError("provenance asset names must be unique within each role")
        return tuple(sorted(value, key=lambda item: item.name))

    @field_validator("parameters_json")
    @classmethod
    def _canonical_parameters(cls, value):
        def unique_keys(pairs):
            result = {}
            for key, item in pairs:
                if key in result:
                    raise ValueError("scientific parameters contain repeated JSON keys")
                result[key] = item
            return result

        return canonical_parameters(json.loads(value, object_pairs_hook=unique_keys))

    @property
    def parameters(self) -> dict:
        return json.loads(self.parameters_json)


class ScientificDeclaration(_ContractModel):
    family: NonEmpty
    representation: Literal["table", "vector", "raster", "point_cloud", "mesh", "image", "document"]
    evidence_kind: Literal[
        "observation", "derived", "model_prediction", "interpretation", "design_assumption", "plan"
    ]
    quantities: tuple[QuantityDeclaration, ...] = ()
    spatial: SpatialDeclaration = Field(default_factory=SpatialDeclaration)
    quality: QualityDeclaration = Field(default_factory=QualityDeclaration)
    original_record_locators: tuple[OriginalRecordLocator, ...] = ()
    acquisition_ids: tuple[NonEmpty, ...] = ()

    @field_validator("quantities")
    @classmethod
    def _unique_quantities(cls, value):
        if len({item.name for item in value}) != len(value):
            raise ValueError("scientific quantity names must be unique")
        return value


class ScientificDatasetContract(ScientificDeclaration):
    format_version: Literal["1.0.0"] = "1.0.0"
    provenance: ScientificProvenance

    def fingerprint(self) -> str:
        content = json.dumps(
            self.model_dump(mode="json"),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf8")
        return hashlib.sha256(content).hexdigest()

    def require_quantity(
        self,
        name: str,
        *,
        unit: str | None = None,
        calibrated: bool = False,
        uncertainty: bool = False,
        uncertainty_kind: Literal[
            "reported",
            "standard_deviation",
            "standard_error",
            "absolute_bound",
            "sensitivity_range",
        ]
        | None = None,
    ) -> QuantityDeclaration:
        quantity = next((item for item in self.quantities if item.name == name), None)
        if quantity is None or quantity.unit is None:
            raise ScientificPrerequisiteError(f"{name}: physical quantity/unit is unrecorded")
        if unit is not None and quantity.unit != unit:
            raise ScientificPrerequisiteError(
                f"{name}: requires unit {unit!r}, got {quantity.unit!r}"
            )
        if calibrated and not quantity.calibration_applied:
            raise ScientificPrerequisiteError(f"{name}: applied calibration is unrecorded")
        if uncertainty and quantity.uncertainty.kind == "unrecorded":
            raise ScientificPrerequisiteError(f"{name}: uncertainty is unrecorded")
        if uncertainty_kind is not None and quantity.uncertainty.kind != uncertainty_kind:
            raise ScientificPrerequisiteError(f"{name}: requires {uncertainty_kind} uncertainty")
        return quantity

    def require_spatial(
        self, *, horizontal: bool = False, vertical: bool = False, support: bool = False
    ) -> SpatialDeclaration:
        spatial = self.spatial
        if horizontal and any(
            item is None
            for item in (
                spatial.processing_crs,
                spatial.coordinate_convention,
                spatial.horizontal_unit,
            )
        ):
            raise ScientificPrerequisiteError(
                "processing CRS, coordinate convention and unit required"
            )
        if vertical and (
            spatial.processing_vertical_datum is None or spatial.vertical_unit is None
        ):
            raise ScientificPrerequisiteError(
                "processing vertical datum and elevation unit required"
            )
        if support and (
            spatial.support_kind == "unknown" or self.quality.support_status != "recorded"
        ):
            raise ScientificPrerequisiteError("measurement/model support is unrecorded or absent")
        return spatial

    def require_decision_support(self) -> None:
        if self.quality.decision_qualification != "eligible":
            raise ScientificPrerequisiteError("dataset is not qualified for decision support")
        self.require_spatial(support=True)


def contract_from_normalized(
    data: NormalizedData, declaration: ScientificDeclaration
) -> ScientificDatasetContract:
    """Bind an explicit adapter declaration to verified published v1 tables.

    This describes the immutable published payload, not arbitrary edits to a mutable
    DataFrame returned to a caller. Existing portable packages are verified through
    the original loader; their bytes and cache dependency keys are unchanged.
    """
    from mining_pipeline.core.datasets.fingerprints import sha256_value
    from mining_pipeline.core.datasets.normalized_data import load_dataset

    declaration = ScientificDeclaration.model_validate(declaration)
    if declaration.family != data.family:
        raise ValueError("scientific declaration family differs from the normalized dataset")
    published = load_dataset(data.directory, family=data.family)
    if published.manifest != data.manifest:
        raise ValueError("normalized dataset manifest differs from the published payload")
    for quantity in declaration.quantities:
        if quantity.table is not None and (
            quantity.table not in published.tables
            or quantity.field not in published.tables[quantity.table].columns
        ):
            raise ValueError(f"{quantity.name}: declared table field is absent from the payload")
    for locator in declaration.original_record_locators:
        if locator.table not in published.tables or not set(locator.fields).issubset(
            published.tables[locator.table].columns
        ):
            raise ValueError("original record locator fields are absent from the payload")

    dependency = published.manifest["dependency"]
    provenance = ScientificProvenance(
        source_id=dependency["source_id"],
        source_components=tuple(
            HashedAsset(name=f"{index}:{item['suffix']}", sha256=item["sha256"])
            for index, item in enumerate(dependency["components"])
        ),
        payloads=tuple(
            HashedAsset(name=name, sha256=item["sha256"], path=item["file"])
            for name, item in published.manifest["tables"].items()
        ),
        reader_code=tuple(
            HashedAsset(name=name, sha256=digest) for name, digest in dependency["reader"].items()
        ),
        software=tuple(
            SoftwareVersion(name=name, version=value)
            for name, value in dependency["versions"].items()
        ),
        parameters_json=canonical_parameters(dependency["parameters"]),
        normalization_dependency_sha256=sha256_value(dependency),
    )
    return ScientificDatasetContract(**declaration.model_dump(mode="python"), provenance=provenance)
