"""Portable inputs and explicit interpretation of instrument metadata."""

from pathlib import Path
from typing import Any, ClassVar, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.geochemistry.geochem import FenceRule
from mining_pipeline.core.geochemistry.pxrf import SCREENING_ELEMENTS
from mining_pipeline.core.geochemistry.pxrf_readers import ControlKind
from mining_pipeline.core.processing_standard import standard_specification
from mining_pipeline.strict_json import load_json

_ID = r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$"


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def projected_in_metres(epsg: int) -> bool:
    from pyproj import CRS

    crs = CRS.from_epsg(epsg)
    return crs.is_projected and all(a.unit_conversion_factor == 1 for a in crs.axis_info)


class NamedPopulation(Contract):
    """What every population declares: the id other specifications name it by, and its name."""

    id: str = Field(pattern=_ID)
    name: str


class PopulationSpec[P: NamedPopulation](Contract):
    """A specification of sample populations, whatever measured them.

    A pXRF campaign and a laboratory assay specification both place their samples in one
    projected frame in metres, resolve their relative paths under one ``input_root``, name each
    population once and judge duplicate pairs against the same two tolerances. Each is laid over
    its operation's section of the processing standard (``STANDARD``) when it loads, and names
    the standard values it changes under ``standard_exceptions``.
    """

    #: The operation whose section of the processing standard the specification is laid over.
    STANDARD: ClassVar[str]

    schema_version: Literal[1] = 1
    name: str
    epsg: int = Field(gt=0)
    input_root: Path = Path(".")
    populations: tuple[P, ...] = Field(min_length=1)
    duplicate_good_pct: float = Field(default=30, gt=0)
    duplicate_investigate_pct: float = Field(default=50, gt=0)
    #: The background fence (``geochem.background_fence``): the fewest detections that describe
    #: a background and how many log interquartile ranges above the upper quartile it lies.
    fence_minimum_detections: int = Field(default=8, ge=3)
    fence_iqr_multiple: float = Field(default=1.5, gt=0)
    standard_exceptions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def shared_frame(self) -> Self:
        if not projected_in_metres(self.epsg):
            raise ValueError("sample positions require a projected CRS in metres")
        if len({p.id for p in self.populations}) != len(self.populations):
            raise ValueError("population IDs must be unique")
        if self.duplicate_investigate_pct < self.duplicate_good_pct:
            raise ValueError("duplicate investigation tolerance must exceed the good tolerance")
        return self

    @classmethod
    def load(cls, path: Path, *, input_root: Path | None = None) -> Self:
        """The specification at ``path``, with ``input_root`` resolved from the file's folder."""

        path = Path(path).resolve()
        document = load_json(path)
        if not isinstance(document, dict):
            raise ValueError(f"{path.name} is not a JSON object")
        spec = cls.model_validate(
            standard_specification(cls.STANDARD, cast(dict[str, Any], document))
        )
        root = input_root if input_root is not None else spec.input_root.expanduser()
        root = root.resolve() if root.is_absolute() else (path.parent / root).resolve()
        return spec.model_copy(update={"input_root": root})

    @property
    def fence_rule(self) -> FenceRule:
        return FenceRule(self.fence_minimum_detections, self.fence_iqr_multiple)

    def population(self, population_id: str) -> P:
        for population in self.populations:
            if population.id == population_id:
                return population
        raise ValueError(f"{self.name} has no population {population_id!r}")

    def resolve(self, path: Path) -> Path:
        path = Path(path).expanduser()
        return path.resolve() if path.is_absolute() else (self.input_root / path).resolve()


class TableSource(Contract):
    path: Path
    sheet: str | int = 0
    header: int = Field(default=0, ge=0)
    columns: dict[str, str] = Field(default_factory=dict)


class Source(Contract):
    id: str = Field(pattern=_ID)
    path: Path
    role: Literal["primary", "qa", "subset"] = "primary"
    sheet: str | None = None
    # The workbook's sheet of every instrument reading, which completes the located ``sheet``
    # with each reading's calibration and its non-detects (core/geochemistry/bruker_workbook.py).
    measurement_sheet: str | None = None
    # Results, by sample, whose reading is not on the measurement sheet, each with the reason.
    # Every source reading the same two sheets declares the same ones.
    unmatched_readings: dict[str, str] = Field(default_factory=dict)
    # Elements whose blank cells this table writes for a non-detect, with the evidence.
    blank_below_detection: tuple[str, ...] = ()
    blank_basis: str | None = None
    metadata_columns: dict[str, str] = Field(default_factory=dict)
    native_unit: str | None = None
    projected_epsg: int | None = None
    unit_basis: str | None = None
    instrument: str | None = None
    crosswalk_column: str | None = None
    crosswalk_status_column: str | None = None
    duplicate_status: str = "DUPLICATE_PARENT"
    # Only the readings whose field takes one of the listed values, such as one calibration of
    # an instrument whose readings are not comparable with its other calibration's. Sources
    # selecting on the same field of the same sheet must between them take every reading once,
    # except those declared, by sample, in ``unselected_readings`` with the reason; each of them
    # declares the same ones.
    select: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    select_basis: str | None = None
    unselected_readings: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def explicit_units(self) -> Self:
        if self.native_unit and not self.unit_basis:
            raise ValueError("a native unit declaration needs its source basis")
        if self.metadata_columns and not self.sheet:
            raise ValueError("metadata column overrides require an explicit native-table sheet")
        if self.measurement_sheet and not self.sheet:
            raise ValueError("a measurement sheet completes an explicit native-table sheet")
        if self.unmatched_readings and not self.measurement_sheet:
            raise ValueError("unmatched readings are declared against a measurement sheet")
        if self.blank_below_detection and not (self.sheet and self.blank_basis):
            raise ValueError("blanks below detection need a native-table sheet and their basis")
        if self.blank_below_detection and not self.native_unit:
            raise ValueError(
                "blanks below detection need the table's native_unit: without it no value of "
                "the table is read, its own '< LOD' included"
            )
        if self.crosswalk_status_column and not self.crosswalk_column:
            raise ValueError("a crosswalk status needs a target sample column")
        if len(self.select) > 1 or any(not values for values in self.select.values()):
            raise ValueError("a selection names one field and at least one accepted value")
        if self.select and not self.select_basis:
            raise ValueError("a reading selection needs its source basis")
        if self.unselected_readings and not self.select:
            raise ValueError("unselected readings are declared against a selection")
        return self

    def selection_group(self) -> tuple[Path, str | None, str | None, str] | None:
        """What a selection divides: one field of one table. Sources sharing it partition it."""

        if not self.select:
            return None
        return (self.path, self.sheet, self.measurement_sheet, next(iter(self.select)))


class LaboratoryGateFrom(Contract):
    """The population of the same campaign whose laboratory verdicts a population without
    laboratory pairs of its own takes, and why it may: the same instrument (the same serial
    number where the readings record one, else the same model, which ``basis`` must justify)
    on the same sample medium. When the readings are read, a passing verdict is taken only for
    an element whose values here lie within the range that population's laboratory pairs cover
    (``pxrf_accuracy.borrowed_gate``)."""

    population: str
    basis: str = Field(min_length=1)


class Population(NamedPopulation):
    sources: tuple[Source, ...] = Field(min_length=1)
    control_codes: dict[str, ControlKind] = Field(default_factory=dict)
    control_aliases: dict[str, str] = Field(default_factory=dict)
    #: Why a control code or alias is declared as it is, where the source says otherwise (a
    #: reading labelled one material that measures another). Keyed as the declaration it explains.
    control_basis: dict[str, str] = Field(default_factory=dict)
    control_register: TableSource | None = None
    control_kind_values: dict[str, ControlKind] = Field(default_factory=dict)
    control_code_prefix: str = ""
    duplicate_parent_pattern: str | None = None
    duplicate_parent_replacement: str = ""
    maximum_repeat_position_distance_m: float = Field(default=10, ge=0)
    reference_samples: TableSource | None = None
    #: The populations of the laboratory run bound to ``pxrf.process`` (``assay_run``) that
    #: analysed this population's samples. Its elements are judged against them
    #: (``core.geochemistry.pxrf_accuracy``); a population naming none has no element that
    #: passes, so none is fenced, unless it declares ``laboratory_gate_from``.
    laboratory_populations: tuple[str, ...] = ()
    #: The sample medium the population was read on (soil, rock chip, channel, ...), which a
    #: borrowed laboratory gate must share with its source.
    medium: str | None = None
    #: Another population whose laboratory verdicts this one takes, for a population without
    #: laboratory pairs of its own.
    laboratory_gate_from: LaboratoryGateFrom | None = None

    @model_validator(mode="after")
    def source_identity(self) -> Self:
        ids = [s.id for s in self.sources]
        if len(ids) != len(set(ids)) or not any(s.role == "primary" for s in self.sources):
            raise ValueError("a population needs unique source IDs and a primary source")
        if len(set(self.laboratory_populations)) != len(self.laboratory_populations):
            raise ValueError(
                f"a laboratory population is named more than once: {list(self.laboratory_populations)}"
            )
        if self.laboratory_gate_from is not None and self.laboratory_populations:
            raise ValueError(
                f"{self.id} names laboratory populations of its own and borrows another's "
                "laboratory gate; it is judged on one or the other"
            )
        declared = {key.casefold() for key in (*self.control_codes, *self.control_aliases)}
        unexplained = sorted(key for key in self.control_basis if key.casefold() not in declared)
        if unexplained:
            raise ValueError(f"control basis given for undeclared code(s) {unexplained}")
        if any(not basis.strip() for basis in self.control_basis.values()):
            raise ValueError("a control basis cannot be empty")
        return self


class CampaignSpec(PopulationSpec[Population]):
    STANDARD: ClassVar[str] = "pxrf.process"

    elements: tuple[str, ...] = SCREENING_ELEMENTS
    #: Take every element the readings report, ``elements`` first in their order and the others
    #: after them alphabetically; each is judged by the laboratory gate like any other.
    take_all_elements: bool = False
    certificates: TableSource | None = None
    certificate_code_prefix: str = ""
    controls_one_in: int = Field(default=20, gt=0)
    #: A blank fails only above this many times the detection limit as well as above its
    #: material's own level (``qc_controls.blank_contamination``).
    blank_detection_multiple: float = Field(default=3.0, gt=0)

    @model_validator(mode="after")
    def validate_campaign(self) -> Self:
        taken: dict[tuple, set[str]] = {}
        selecting: dict[tuple, list[tuple[str, Source]]] = {}
        completed: dict[tuple, list[tuple[str, Source]]] = {}
        for population in self.populations:
            for source in population.sources:
                if source.measurement_sheet is not None:
                    sheets = (source.path, source.sheet, source.measurement_sheet)
                    completed.setdefault(sheets, []).append((population.id, source))
                group = source.selection_group()
                if group is None:
                    continue
                values = set(next(iter(source.select.values())))
                overlap = taken.setdefault(group, set()) & values
                if overlap:
                    raise ValueError(f"two sources select {sorted(overlap)} from {group[0].name}")
                taken[group] |= values
                selecting.setdefault(group, []).append((population.id, source))
        # Each source reads its whole table before it selects, so a reading that no selection
        # takes, or that has no reading on the measurement sheet, is met by every source of that
        # table, and each refuses it unless it declares it too.
        for group, sources in selecting.items():
            _declared_alike(sources, "unselected_readings", group[0])
        for sheets, sources in completed.items():
            _declared_alike(sources, "unmatched_readings", sheets[0])
        for population in self.populations:
            if population.laboratory_gate_from is not None:
                _borrowable(self, population)
        return self


def instrument_models(population: Population) -> set[str]:
    """The instruments a population's sources declare; empty where any source declares none
    (its readings are then known by serial number alone)."""

    declared = [source.instrument for source in population.sources]
    if any(not instrument for instrument in declared):
        return set()
    return {str(instrument).strip().casefold() for instrument in declared}


def _borrowable(spec: CampaignSpec, population: Population) -> None:
    """Refuse a borrowed laboratory gate whose source is not another population with laboratory
    pairs, read on the same medium. The instrument is checked again on the readings, where a
    serial number may settle it (``pxrf_campaign.workflow``)."""

    declared = population.laboratory_gate_from
    if declared is None:
        return
    ids = {p.id: p for p in spec.populations}
    source = ids.get(declared.population)
    if source is None or source.id == population.id:
        raise ValueError(
            f"{population.id} borrows the laboratory gate of {declared.population!r}, which is "
            "not another population of the campaign"
        )
    if source.laboratory_gate_from is not None or not source.laboratory_populations:
        raise ValueError(
            f"{population.id} borrows the laboratory gate of {source.id}, which has no "
            "laboratory pairs of its own"
        )
    media = {(p.medium or "").strip().casefold() for p in (population, source)}
    if "" in media or len(media) != 1:
        raise ValueError(
            f"{population.id} borrows the laboratory gate of {source.id}, but they do not "
            f"declare the same sample medium ({population.medium!r}, {source.medium!r})"
        )
    models = instrument_models(population), instrument_models(source)
    if all(models) and models[0] != models[1]:
        raise ValueError(
            f"{population.id} borrows the laboratory gate of {source.id}, but their sources "
            f"declare different instruments ({sorted(models[0])}, {sorted(models[1])})"
        )


def _declared_alike(sources: list[tuple[str, Source]], field: str, path: Path) -> None:
    declarations = [getattr(source, field) for _, source in sources]
    if any(declared != declarations[0] for declared in declarations[1:]):
        named = sorted(f"{population}/{source.id}" for population, source in sources)
        raise ValueError(
            f"sources {named} read one table of {path.name} and must declare the same "
            f"{field.replace('_', ' ')}, each with the same reason"
        )


load_spec = CampaignSpec.load
