"""The phase ids that name run folders, and the registered scientific operations."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from importlib import import_module

from mining_pipeline.engine.workflows.operation_support import ScientificOperation


@dataclass(frozen=True, slots=True)
class PhaseSpec:
    """A phase id under which registered operations seal their runs.

    No phase runs on its own: the id only names the run folder (``phases/<id>``) and selects
    the execution-policy entry of the operations registered under it.
    """

    id: str
    name: str


PHASE_SPECS: tuple[PhaseSpec, ...] = (
    PhaseSpec("02", "Remote Sensing Preprocessing"),
    PhaseSpec("06", "Recon Mapping and Portable XRF Field Screening"),
    PhaseSpec("07", "Rock Chip, Channel and Verification Sampling"),
    PhaseSpec("09", "Systematic Soil Grid and Laboratory QA/QC"),
    PhaseSpec("11", "Geophysics and Drilling Operations"),
)

#: The registered scientific operations, in the order they are listed. Each is declared in its
#: own adapter module, ``engine/workflows/adapters/<id>.py`` with the id's dots and hyphens as
#: underscores. The modules are imported by name, and only when asked for, so that one
#: operation's code identity does not take in every other operation's adapter.
OPERATION_IDS: tuple[str, ...] = (
    "remote-sensing.process",
    "terrain.process",
    "magnetics.process",
    "ip.process",
    "radiometrics.process",
    "ip.package",
    "ip.volume-package",
    "pxrf.process",
    "geology.package",
    "assays.process",
    "geochemistry.package",
    "drilling.calculate",
    "drilling.package",
    "drilling.trench-package",
    "drilling.database",
    "drilling.database-package",
    "drilling.model-check",
    "drilling.deposit-check",
    "drilling.hole-value",
    "magnetics.package",
    "interpretation.body-inventory",
    "interpretation.scene-clouds",
    "interpretation.scene",
    "interpretation.scene-reissue",
    "interpretation.licence-project",
    "interpretation.geochemical-zonation",
    "interpretation.geological-mapping",
    "interpretation.mineral-systems",
    "interpretation.mineral-systems-package",
    "interpretation.deposit-hypotheses",
    "interpretation.hypothesis-evidence",
    "interpretation.deposit-maps",
    "interpretation.deposit-value",
    "interpretation.area-ranking",
    "remote-sensing.package",
)


def adapter_module(operation_id: str) -> str:
    name = operation_id.replace(".", "_").replace("-", "_")
    return f"mining_pipeline.engine.workflows.adapters.{name}"


@cache
def operation_spec(operation_id: str) -> ScientificOperation:
    """The declaration of one operation, importing only its own adapter.

    The runner and the command line import this registry, so a broken adapter must break only
    its own operation, not every command.
    """

    if operation_id not in OPERATION_IDS:
        raise ValueError(f"unknown scientific workflow: {operation_id}")
    module = adapter_module(operation_id)
    operation = import_module(module).OPERATION
    if operation.id != operation_id:
        raise RuntimeError(f"{module} declares {operation.id}")
    # The adapter seeds the operation's code identity through its run function's module, so
    # run must be defined there, not borrowed from a shared helper or a domain module.
    if operation.module != module:
        raise RuntimeError(f"{operation_id} runs {operation.module}, not its adapter {module}")
    return operation


def scientific_operations() -> tuple[ScientificOperation, ...]:
    """Every registered operation, in listing order; imports every adapter."""

    return tuple(operation_spec(operation_id) for operation_id in OPERATION_IDS)
