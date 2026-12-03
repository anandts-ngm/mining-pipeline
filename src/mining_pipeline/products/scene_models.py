"""Which model a shell of a licence's 3-D view was contoured from, and the fields it is read
and judged by: shared by the view's solids inside the depth of investigation
(``scene_solids.doi_solids``) and the certainty of its bodies (``scene_certainty``)."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from mining_pipeline.core.datasets.values import finite_float, optional_finite

__all__ = [
    "CLASS_QUANTITIES",
    "DC_DOI_FIELDS",
    "DC_QUANTITIES",
    "IP_DOI_FIELDS",
    "MODEL_VOLUMES",
    "QUANTITY_FIELDS",
    "SENSITIVITY_FIELDS",
    "above_sensitivity_floor",
    "doi_fields",
    "recorded_doi_level",
    "shell_model",
]

#: The sealed volume of each magnetic quantity a scope may hold, and the field contoured.
MODEL_VOLUMES = (
    ("mvi_amplitude", "MVI_Sparse_Spherical_Model", "magnetization_amplitude_si"),
    ("susceptibility", "Scalar_Susceptibility_Model", "susceptibility_si"),
)

#: Where an IP model records the depth-of-investigation index its run judged it by (its reference
#: pair where that pair is usable, else its sensitivity DOI), the sensitivity index only for a
#: model recording no judged one. The level a solid is cut at is the judged DOI's
#: (``recorded_doi_level``); read against the sensitivity index, which sees less of a joint model
#: (12 % of Altan Jim's core against the pair's 41 %), it left most of the chargeable ground the
#: run ranked inside its DOI out of every solid. The magnetic models' fields are
#: ``package_models.MAGNETIC_DOI_FIELDS``.
IP_DOI_FIELDS = ("doi_ip_index", "sensitivity_doi_ip_index")
#: Where a joint 3-D IP model records its resistivity's judged depth-of-investigation index, which
#: its conductor and resistor shells (``DC_QUANTITIES``) are judged against.
DC_DOI_FIELDS = ("doi_dc_index", "sensitivity_doi_dc_index")
DC_QUANTITIES = frozenset({"conductivity", "resistivity"})
#: A joint 3-D IP model's chargeable ground split by its resistivity (``ip.contracts``): judged,
#: as the chargeability is, against the chargeability's depth of investigation.
CLASS_QUANTITIES = frozenset({"chargeable_conductive", "chargeable_resistive"})

#: The display field each shell's quantity is contoured from in its model.
QUANTITY_FIELDS = {
    "susceptibility": "susceptibility_si",
    "mvi_amplitude": "magnetization_amplitude_si",
    "chargeability": "chargeability_mv_v",
    "conductivity": "conductivity_ms_m",
    "resistivity": "resistivity_ohm_m",
    "chargeable_conductive": "chargeable_conductive_ratio",
    "chargeable_resistive": "chargeable_resistive_ratio",
}


#: The model field holding the sensitivity each shell's quantity was cut by at the floor its body
#: manifest records (``display_cutoff.sensitivity_floor``): a magnetic model's own, the
#: chargeability fit's for chargeability, the resistivity fit's for a conductor or a resistor. A
#: chargeable class records no floor: its run drew it only where the chargeability fit's
#: sensitivity reaches the floor (``volume_bodies.write_class_bodies``).
SENSITIVITY_FIELDS = {
    "susceptibility": "sensitivity",
    "mvi_amplitude": "sensitivity",
    "chargeability": "sensitivity",
    "conductivity": "sensitivity_dc",
    "resistivity": "sensitivity_dc",
}


def above_sensitivity_floor(shell: dict, cells) -> np.ndarray | None:
    """Which of a model's cells (``cells``: its cell fields) reach the sensitivity floor the
    shell's run cut the model at, or ``None`` where the shell records no floor or the model holds
    no sensitivity for its quantity. The run blanked the cells below the floor before it
    contoured the shell (``bodies.write_scope_bodies``), so whatever is drawn again from the
    model for the shell leaves them out too, or it would reach ground the shell does not."""

    floor = optional_finite(shell.get("sensitivity_floor"))
    name = SENSITIVITY_FIELDS.get(str(shell.get("quantity") or "").casefold())
    if floor is None or name is None or name not in cells:
        return None
    return np.asarray(cells[name], dtype=float) >= floor


def recorded_doi_level(model: Path, quantity: str) -> float | None:
    """The level a model's own inversion judged its depth of investigation at, as the record
    beside it (``<scope>_Inversion_Metadata_v01.json``) states it: the MVI's own where an
    amplitude model records one, else the scope's; None where the record states none."""

    from mining_pipeline.core.magnetics import bodies

    metadata = bodies.scope_metadata(Path(model).parent)
    keys = ("depth_of_investigation",)
    if quantity == "mvi_amplitude":
        keys = ("mvi_depth_of_investigation", *keys)
    for key in keys:
        record = metadata.get(key) or {}
        for value in (record.get("threshold"), (record.get("sensitivity") or {}).get("threshold")):
            level = finite_float(value)
            if np.isfinite(level) and level > 0:
                return level
    return None


def doi_fields(quantity: str) -> tuple[str, ...]:
    """The depth-of-investigation indices a shell of ``quantity`` is judged against, the first
    its model holds: the chargeability's, the resistivity's for a conductor or a resistor, else
    the magnetic model's."""

    from mining_pipeline.core.drilling.package_models import MAGNETIC_DOI_FIELDS

    if quantity == "chargeability" or quantity in CLASS_QUANTITIES:
        return IP_DOI_FIELDS
    return DC_DOI_FIELDS if quantity in DC_QUANTITIES else MAGNETIC_DOI_FIELDS


def shell_model(shell: dict) -> Path | None:
    """The model file a shell was contoured from, where it is at hand: the one its record names
    (``authoritative_vtu``), else, for a run written before its manifests named each shell's
    model, the one beside the shell under its scope's name."""

    stems = {quantity: stem for quantity, stem, _ in MODEL_VOLUMES}
    model = (shell.get("authoritative_vtu") or {}).get("path")
    if not model and shell.get("path") and shell.get("quantity") in stems:
        scope_dir = Path(shell["path"]).parent
        model = scope_dir / f"{scope_dir.name}_{stems[shell['quantity']]}_v01.vtu"
    return Path(model) if model and Path(model).is_file() else None
