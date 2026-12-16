"""Typed numerical processing contracts shared by phases and packaged installations."""

from __future__ import annotations

import bisect
import math
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.strict_json import StrictJSONError, parse_json


class MethodologyError(ValueError):
    """A versioned processing contract is malformed or unavailable."""


#: The files every run binds through its methodology identity
#: (``pipeline._methodology_contract_identity``), whichever operation it runs. An operation
#: declares any other it reads (``ScientificOperation.methodology``).
CONTRACT_FILES = frozenset({"execution_policy.json", "processing_standard.json"})


class UnboundMethodologyError(MethodologyError):
    """An operation read a methodology file its run does not bind."""


@dataclass
class MethodologyReads:
    """The methodology files one operation reads, checked against those its run binds.

    A run's identity follows the files it binds, so a file read but not bound could change the
    operation's results while the identity stayed the same, and neither ``update`` nor
    ``runs compare`` would see it. Until the run has resolved its inputs the reads are only
    noted (:meth:`bind` checks them); after, a read of a file the run does not bind is refused
    as it is made.
    """

    owner: str
    bound: frozenset[str] | None = None
    read: set[str] = field(default_factory=set)

    def note(self, filename: str) -> None:
        if self.bound is not None and filename not in self.bound:
            raise UnboundMethodologyError(self._unbound((filename,)))
        self.read.add(filename)

    def bind(self, bound: Iterable[str]) -> None:
        """Take ``bound`` with :data:`CONTRACT_FILES` as the files the run binds, refusing the
        reads already noted outside them."""

        self.bound = frozenset(bound) | CONTRACT_FILES
        unbound = sorted(self.read - self.bound)
        if unbound:
            raise UnboundMethodologyError(self._unbound(unbound))

    def _unbound(self, names: Iterable[str]) -> str:
        return (
            f"{self.owner} reads the methodology file(s) {', '.join(names)}, which its run does "
            "not bind, so a change to them would leave the run's identity unchanged; declare "
            "them in the operation's methodology"
        )


_reads: MethodologyReads | None = None


@contextmanager
def noting_reads(reads: MethodologyReads) -> Iterator[MethodologyReads]:
    """Note in ``reads`` every methodology file this process reads until the block ends.

    A read made in another process (a worker pool's) is not seen."""

    global _reads
    previous, _reads = _reads, reads
    try:
        yield reads
    finally:
        _reads = previous


def _note(filename: str) -> None:
    if _reads is not None:
        _reads.note(filename)


def note_read(filename: str) -> None:
    """Note a read of ``filename`` whose content a cache already holds. A loader that keeps what
    it read for the life of the process reads the file only for the first run that asks, so it
    notes the file again each time it hands the content out, and a run that uses it binds the
    file whichever run read it first."""

    _note(filename)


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
    rationale: str

    @model_validator(mode="after")
    def _declared_product_support(self) -> DemProcessingProfile:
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


ELEMENT_SCALES = "element_scales.json"
GRADE_TONNAGE_MODELS = "grade_tonnage_models.json"
#: What one unit of a grade-tonnage model's grade is in ppm.
_GRADE_PPM = {"%": 1e4, "g/t": 1.0}


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class ScaleSource(_Frozen):
    citation: str = Field(min_length=1)
    url: str = Field(min_length=1)
    use: str = Field(min_length=1)


class CrustalAbundance(_Frozen):
    """An element's abundance in the upper continental crust, as its source reports it: in ppm,
    or in per cent of a species (``FeO`` total iron) with the molar-mass factor to the element."""

    value: float = Field(gt=0)
    unit: Literal["ppm", "%"]
    species: str = ""
    element_factor: float = Field(default=1.0, gt=0, le=1)
    source: str = Field(min_length=1)

    @property
    def ppm(self) -> float:
        return self.value * (1e4 if self.unit == "%" else 1.0) * self.element_factor


class DepositGrade(_Frozen):
    """The upper anchor of an ore element: a percentile grade of a grade-tonnage model, with the
    molar-mass factor where the model grades an oxide (WO3)."""

    kind: Literal["deposit_grade"]
    model: str = Field(min_length=1)
    commodity: str = Field(min_length=1)
    percentile: Literal["p10", "p50", "p90"]
    element_factor: float = Field(default=1.0, gt=0, le=1)


class CrustalMultiple(_Frozen):
    """The upper anchor of a pathfinder no deposit model grades: a multiple of the crust."""

    kind: Literal["crustal_multiple"]
    multiple: float = Field(gt=1)


class ElementScale(_Frozen):
    crust: CrustalAbundance
    upper: Annotated[DepositGrade | CrustalMultiple, Field(discriminator="kind")]
    breaks_ppm: tuple[float, ...]
    basis: str = Field(min_length=1)

    def class_of(self, value_ppm: float) -> int:
        """The index of the class ``value_ppm`` falls in: a value on a break is in the class
        above it, so the highest class starts at the upper anchor."""

        if not math.isfinite(value_ppm):
            raise ValueError("a class needs a finite concentration")
        return bisect.bisect_right(self.breaks_ppm, value_ppm)


class ElementScaleContract(_Frozen):
    """The fixed concentration classes of each element (``config/methodology/
    element_scales.json``): the same ordered classes for every element, each element's own
    breaks, and the elements pXRF cannot measure, each with why."""

    format_version: Literal["1.0.0"]
    description: str = Field(min_length=1)
    unit: Literal["ppm"]
    palette: str = Field(min_length=1)
    classes: tuple[str, ...] = Field(min_length=2)
    lower_break_crustal_multiple: float = Field(gt=1)
    significant_figures: int = Field(ge=1, le=6)
    rule: str = Field(min_length=1)
    sources: dict[str, ScaleSource]
    elements: dict[str, ElementScale] = Field(min_length=1)
    unusable_on_pxrf: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _consistent(self) -> ElementScaleContract:
        if len(set(self.classes)) != len(self.classes):
            raise ValueError("class names must be unique")
        for element, scale in self.elements.items():
            breaks = scale.breaks_ppm
            if len(breaks) != len(self.classes) - 1:
                raise ValueError(f"{element}: {len(self.classes)} classes need one break fewer")
            if breaks[0] <= 0 or any(b <= a for a, b in zip(breaks, breaks[1:], strict=False)):
                raise ValueError(f"{element}: breaks must be positive and increasing")
            if scale.crust.source not in self.sources:
                raise ValueError(f"{element}: crustal source {scale.crust.source!r} is not cited")
        both = set(self.elements) & set(self.unusable_on_pxrf)
        if both:
            raise ValueError(f"an element is both scaled and unusable on pXRF: {sorted(both)}")
        if any(not reason.strip() for reason in self.unusable_on_pxrf.values()):
            raise ValueError("every element unusable on pXRF needs its reason")
        return self

    def offered(self, element: str) -> str | None:
        """Why core pXRF of ``element`` is not drawn on a scale, or ``None`` where it is."""

        if element in self.unusable_on_pxrf:
            return self.unusable_on_pxrf[element]
        if element not in self.elements:
            return (
                f"no fixed scale is declared for {element} in config/methodology/{ELEMENT_SCALES}"
            )
        return None


def round_significant(value: float, figures: int) -> float:
    if value <= 0 or not math.isfinite(value):
        raise ValueError("only a positive finite value is rounded to significant figures")
    return round(value, figures - 1 - math.floor(math.log10(value)))


def scale_anchors(
    scale: ElementScale, contract: ElementScaleContract, grade_tonnage: dict
) -> tuple[float, float]:
    """The lower and upper anchors of ``scale`` in ppm, unrounded: the crustal multiple and the
    cited deposit grade (``grade_tonnage``, the grade-tonnage models' document) or crustal
    multiple."""

    lower = scale.crust.ppm * contract.lower_break_crustal_multiple
    upper = scale.upper
    if isinstance(upper, CrustalMultiple):
        return lower, scale.crust.ppm * upper.multiple
    try:
        grade = grade_tonnage["models"][upper.model]["grades"][upper.commodity]
        value = grade[upper.percentile]
        unit = grade["unit"]
    except (KeyError, TypeError) as exc:
        raise MethodologyError(
            f"no {upper.percentile} {upper.commodity} grade in grade-tonnage model {upper.model}"
        ) from exc
    if not isinstance(value, int | float) or value <= 0 or unit not in _GRADE_PPM:
        raise MethodologyError(
            f"grade-tonnage model {upper.model} gives no positive {upper.percentile} "
            f"{upper.commodity} grade in % or g/t"
        )
    return lower, float(value) * _GRADE_PPM[unit] * upper.element_factor


def scale_breaks(
    scale: ElementScale, contract: ElementScaleContract, grade_tonnage: dict
) -> tuple[float, ...]:
    """The breaks the contract's rule gives ``scale``: equal factors apart from twice the crust
    to the upper anchor, each rounded to the contract's significant figures."""

    lower, upper = scale_anchors(scale, contract, grade_tonnage)
    if upper <= lower:
        raise MethodologyError("an element's upper anchor must lie above its lower break")
    steps = len(contract.classes) - 2
    return tuple(
        round_significant(lower * (upper / lower) ** (index / steps), contract.significant_figures)
        for index in range(steps + 1)
    )


def load_element_scales() -> ElementScaleContract:
    """The element scales, each element's breaks checked against the rule they are declared by."""

    contract = ElementScaleContract.model_validate(_load_packaged_json(ELEMENT_SCALES))
    grade_tonnage = _load_packaged_json(GRADE_TONNAGE_MODELS)
    if not isinstance(grade_tonnage, dict):
        raise MethodologyError(f"{GRADE_TONNAGE_MODELS} is not a JSON object")
    for element, scale in contract.elements.items():
        expected = scale_breaks(scale, contract, grade_tonnage)
        if not all(
            math.isclose(a, b, rel_tol=1e-9)
            for a, b in zip(scale.breaks_ppm, expected, strict=True)
        ):
            raise MethodologyError(
                f"{element}: declared breaks {list(scale.breaks_ppm)} are not the rule's {list(expected)}"
            )
    return contract


def methodology_resource_bytes(filename: str) -> bytes:
    """Read versioned processing controls from the installed package or checkout."""

    _note(filename)
    try:
        return _resource_path(filename).read_bytes()
    except OSError as exc:
        raise MethodologyError(f"packaged methodology resource is unavailable: {filename}") from exc


def methodology_resource_path(filename: str) -> Path:
    """The file a methodology resource is read from, for a run to bind as one of its inputs."""

    _note(filename)
    return _resource_path(filename)


def _resource_path(filename: str) -> Path:
    resource = resources.files("mining_pipeline").joinpath("methodology_data", filename)
    if resource.is_file():
        return Path(str(resource))
    checkout = Path(__file__).parents[3] / "config" / "methodology" / filename
    if checkout.is_file():
        return checkout
    raise MethodologyError(f"packaged methodology resource is unavailable: {filename}")


def bound_files(paths: Iterable[Path]) -> frozenset[str]:
    """The methodology files among ``paths``: those that are the file
    :func:`methodology_resource_path` gives for their name."""

    names: set[str] = set()
    for folder in (
        resources.files("mining_pipeline").joinpath("methodology_data"),
        Path(__file__).parents[3] / "config" / "methodology",
    ):
        if folder.is_dir():
            names.update(item.name for item in folder.iterdir())
    found = set()
    for path in paths:
        if path.name in names and path.resolve() == _resource_path(path.name).resolve():
            found.add(path.name)
    return frozenset(found)


def _load_packaged_json(filename: str) -> object:
    try:
        return parse_json(methodology_resource_bytes(filename), label=f"methodology {filename}")
    except StrictJSONError as exc:
        raise MethodologyError(f"packaged methodology JSON is invalid: {filename}") from exc
