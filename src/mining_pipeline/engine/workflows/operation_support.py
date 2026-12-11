"""The declaration of a scientific operation, and the helpers its adapter shares with others.

Each registered operation is declared once, in its own adapter module
(``engine/workflows/adapters/<operation id>.py``), as a :class:`ScientificOperation`: its
inputs, how its native specification and parameters are checked, what it binds beyond its
declared inputs and how it calls its domain method. ``operations.OperationPhase`` runs any of
them through the sealed run lifecycle without knowing which one it runs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pydantic import BaseModel

    from mining_pipeline.engine.run_context import RunContext
    from mining_pipeline.engine.workflows.operations import OperationPhase


@dataclass(frozen=True)
class ScientificOperation:
    """A scientific execution, sealed in a run under its owning phase id."""

    id: str
    phase_id: str
    #: Calls the domain method with the operation's resolved inputs and writes into the
    #: scientific output folder; what it returns is recorded as the result facts.
    run: Callable[[OperationPhase, RunContext, Path], Any]
    input_keys: tuple[str, ...] = ()
    #: Inputs that name a completed delivery folder, or a list of them. Inside the runs root, or
    #: inside the run folder of another work root, each must resolve to a completed sealed phase
    #: whose seal still verifies, and its run is recorded; elsewhere it is an external delivery.
    run_folder_inputs: tuple[str, ...] = ()
    native_spec: bool = False
    #: Top-level keys the native specification's consumers read. A key outside them would be
    #: silently ignored by the domain method, so it is refused before any work starts; None
    #: leaves the specification unchecked.
    native_keys: frozenset[str] | None = None
    #: The typed model the invocation's parameters must satisfy, available to ``run`` as
    #: ``operation.settings``; None leaves the parameters to ``run``.
    parameter_model: type[BaseModel] | None = None
    #: Glob patterns, relative to the operation's scientific output folder, that must match at
    #: least one file the operation itself wrote. A copied input never satisfies them.
    required_outputs: tuple[str, ...] = ()
    #: Fills inputs the project configuration supplies when the invocation leaves them out.
    bind: Callable[[OperationPhase, Any, Any], None] | None = None
    #: The files the native specification names, bound as inputs. Without it every path-valued
    #: field of the specification is bound (``declared_paths``).
    native_sources: Callable[[OperationPhase, dict[str, Any], Path], Iterable[Path]] | None = None
    #: Further (role, path) inputs the operation reads beyond its declared inputs.
    extra_inputs: Callable[[OperationPhase], Iterable[tuple[str, Path]]] | None = None
    #: The packaged methodology files (``config/methodology``) the operation reads beyond the
    #: execution policy and the processing standard every run binds, each bound as an input of
    #: its run (role ``methodology``). A file it reads only with some inputs may be bound with
    #: those inputs instead (the trench log layouts with the trench logs). A read of one its run
    #: binds neither way is refused (``core.methodology.MethodologyReads``).
    methodology: tuple[str, ...] = ()
    #: Result files, relative to the output folder, quoted in full in the operation's facts.
    result_artifacts: tuple[str, ...] = ()

    @property
    def name(self) -> str:
        return self.id.replace(".", ": ").replace("-", " ")

    @property
    def module(self) -> str:
        """The adapter module: with the operation runner, the seed of the code identity."""

        return self.run.__module__


#: Fields of a native specification that hold a path, bound when an operation declares no
#: ``native_sources`` of its own.
PATH_FIELDS = frozenset(
    {
        "path",
        "boundary",
        "analysis_boundary",
        "terrain",
        "scene",
        "valid_mask",
        "metadata_path",
        "scientific_manifest",
        "dataset_manifest",
        "canonical_dataset",
        "magnetic_campaign_manifest",
        "ip_campaign_manifest",
    }
)


def resolve_path(value, parent: Path) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else parent / path).resolve()


def input_paths(value, parent: Path) -> list[Path]:
    if value is None:
        return []
    if isinstance(value, Mapping):
        return [path for item in value.values() for path in input_paths(item, parent)]
    if isinstance(value, list | tuple):
        return [path for item in value for path in input_paths(item, parent)]
    if not isinstance(value, str | Path):
        raise ValueError("operation inputs must declare paths, path lists or named path mappings")
    return [resolve_path(value, parent)]


def declared_paths(spec: dict[str, Any], resolve: Callable[[str], Path]) -> list[Path]:
    """Every path-valued field (``PATH_FIELDS``) anywhere in a native specification."""

    found: list[Path] = []

    def visit(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in PATH_FIELDS and isinstance(item, str):
                    found.append(resolve(item))
                elif isinstance(item, dict | list):
                    visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(spec)
    return found


def native_path(operation: OperationPhase) -> Path:
    if operation.source_spec is None:
        raise ValueError(f"{operation.operation.id} requires source_spec")
    return operation.source_spec


def native_object(operation: OperationPhase) -> dict[str, Any]:
    """A fresh copy of the native specification, read once by the operation."""

    native_path(operation)
    return dict(operation.native_specification())


def invocation_parameters(operation: OperationPhase) -> dict[str, Any]:
    """A fresh copy of the invocation's parameters, for ``run`` to consume."""

    return dict(operation.invocation.parameters)


def refuse_parameters(operation: OperationPhase, message: str) -> None:
    if operation.invocation.parameters:
        raise ValueError(message)


def ip_section_overrides(params: dict, *keys: str) -> dict:
    """A run's own 2.5-D section settings, applied over the project's declared ones.

    Both ip.process and a magnetic campaign that inverts its IP lines itself start from
    ``ip_survey.inversion_settings``, so neither falls back to bare defaults; a run may still
    refine them (a robust misfit for one noisy line, say), and the settings it used are
    recorded with every section.
    """

    present = [key for key in keys if params.get(key) is not None]
    if len(present) > 1:
        raise ValueError(f"give the IP section settings once, not as both {' and '.join(present)}")
    return dict(params.pop(present[0])) if present else {}


def clone_input(operation: OperationPhase, source: Path, destination: Path):
    """Copy a completed delivery as an input and remember which copies are unchanged inputs."""

    from mining_pipeline.engine.publication.delivery_refresh import clone_delivery

    records = clone_delivery(source, destination)
    for row in records:
        copied = (destination / row["path"]).resolve()
        if not copied.is_file():
            # The source delivery manifest is not carried into the copy.
            continue
        status = copied.stat()
        # copy2 keeps the source modification time, so a copy the operation later rewrites
        # always differs from this record in size or modification time.
        operation.record_copy(copied, (status.st_size, status.st_mtime_ns))
    return records


def read_boundary(operation: OperationPhase):
    """The ``boundary`` input in the project's target CRS: in the CRS its file reports, else the
    one the configuration declares for it (``boundary.source_epsg``), else, for KML or KMZ, the
    project's geographic CRS (``vector_io.read_boundary``)."""

    from mining_pipeline.core.spatial.vector_io import read_boundary as read

    config = operation.config
    return read(
        operation.path("boundary"),
        assume_epsg=config.crs.source_geographic_epsg,
        declared_epsg=config.boundary.source_epsg,
    ).to_crs(epsg=config.target_epsg)
