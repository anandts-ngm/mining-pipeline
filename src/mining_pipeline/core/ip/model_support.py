"""Whether an electrical inversion may support a decision, judged from its own record.

An inversion that missed its fit target, or whose depth-of-investigation pair could not be
computed, still yields a model worth looking at: the anomaly may be real, and the model is how
anyone finds out why the fit failed. What it cannot do is stand behind a drill or sampling
decision. Targets are therefore still extracted and drawn, and every decision product reads this
state to decide whether it may use them.

A DOI that was switched off in the settings is a configuration choice rather than a failure. Its
targets stay usable, and say that their depth support was not assessed.

Since the sensitivity DOI exists, every run has one: a chargeability model is judged against its
reference-model pair where that pair is usable, else against its sensitivity DOI, and the record
names which.
"""

from __future__ import annotations

import math
from collections.abc import Mapping

import numpy as np

from mining_pipeline.core.model_support import (
    DECISION_ELIGIBLE,
    DIAGNOSTIC_ONLY,
    FIT_TARGET_REACHED,
    ModelSupport,
)

__all__ = [
    "DECISION_ELIGIBLE",
    "DIAGNOSTIC_ONLY",
    "FIT_TARGET_REACHED",
    "ModelSupport",
    "electrical_model_support",
    "electrical_cell_support",
    "ip_doi_basis",
    "recorded_doi_threshold",
]

_DOI_BASIS = {
    "computed": "IP DOI computed.",
    "computed_reference_pair": "IP judged against its reference-model DOI.",
    "computed_sensitivity": "IP judged against its sensitivity DOI.",
    "disabled": "DOI was disabled in the settings, so depth support was not assessed.",
    "resistivity_only": (
        "the record predates the separate IP DOI, so only a resistivity DOI was computed."
    ),
}


def electrical_model_support(metadata: Mapping) -> ModelSupport:
    """Read the decision state from a 2.5-D line's or the 3-D scope's inversion metadata."""

    fits = {name: _status(metadata.get(key)) for name, key in (("DC", "dc"), ("IP", "ip"))}
    doi_state, doi_reason = _doi_state(metadata)
    problems = [
        f"{name} fit {status}"
        for name, (status, _derived) in fits.items()
        if status != FIT_TARGET_REACHED
    ]
    spatial_problems, spatial_notes = _spatial_geometry(metadata)
    problems.extend(spatial_problems)
    if doi_state == "failed":
        problems.append(
            "IP DOI was requested but is unusable" + (f" ({doi_reason})" if doi_reason else "")
        )
    elif doi_state == "unrecorded":
        problems.append("the inversion record has no depth-of-investigation entry")
    elif doi_state == "computed" and recorded_doi_threshold(metadata) is None:
        problems.append("computed IP DOI has no valid recorded threshold between zero and one")
    fit_status = "; ".join(
        f"{name} {status}" + (" (derived from the recorded misfit and target)" if derived else "")
        for name, (status, derived) in fits.items()
    )
    if problems:
        return ModelSupport(
            fit_status=fit_status,
            doi_state=doi_state,
            decision_use=DIAGNOSTIC_ONLY,
            decision_basis="; ".join(problems) + ". Drawn for diagnosis, not for decisions.",
        )
    basis = ip_doi_basis(metadata)
    depth = _DOI_BASIS[f"computed_{basis}" if doi_state == "computed" and basis else doi_state]
    pair = (metadata.get("depth_of_investigation") or {}).get("ip")
    if (
        basis == "sensitivity"
        and isinstance(pair, Mapping)
        and pair.get("method") != "not computed"
    ):
        reason = pair.get("reason") or _reference_failure(pair.get("runs"))
        depth += " The requested reference pair was not usable" + (
            f" ({reason})." if reason else "."
        )
    return ModelSupport(
        fit_status=fit_status,
        doi_state=doi_state,
        decision_use=DECISION_ELIGIBLE,
        decision_basis=f"DC and IP fits reached their target; {depth}"
        + (" " + " ".join(spatial_notes) if spatial_notes else ""),
    )


def ip_doi_basis(metadata: Mapping) -> str | None:
    """Which DOI the chargeability was judged against, or ``None`` when it has none.

    Records from before the sensitivity DOI name no basis; their usable IP DOI was a pair.
    """

    record = metadata.get("depth_of_investigation")
    if not isinstance(record, Mapping):
        return None
    bases = record.get("basis")
    if isinstance(bases, Mapping) and bases.get("ip") in ("reference_pair", "sensitivity"):
        return str(bases["ip"])
    ip = record.get("ip")
    return "reference_pair" if isinstance(ip, Mapping) and ip.get("usable") is True else None


def _spatial_geometry(metadata: Mapping) -> tuple[list[str], list[str]]:
    from .survey import station_geometry

    volume = metadata.get("scope") == "IP_3D"
    records = metadata.get("lines", ()) if volume else (metadata,)
    problems, notes = [], []
    for record in records:
        if not isinstance(record, Mapping):
            problems.append("station geometry record is invalid")
            continue
        recorded = record.get("station_geometry")
        recorded = recorded if isinstance(recorded, Mapping) else {}
        geometry = recorded
        if record.get("stations"):
            try:
                geometry = station_geometry(record["stations"])
            except (KeyError, TypeError, ValueError) as exc:
                problems.append(f"station geometry cannot be established ({exc})")
                continue
        if geometry.get("status") == "ambiguous":
            used = recorded.get("mapped_ambiguous_readings_used")
            if volume and type(used) is int and used == 0:
                notes.append(
                    f"{record.get('line_id', 'IP line')}: ambiguous station positions were "
                    "withheld from the mapped objective; source observations remain in QC."
                )
            else:
                chainages = ", ".join(
                    f"{value:g}" for value in geometry.get("ambiguous_chainages_m", ())
                )
                problems.append(
                    f"{record.get('line_id', 'IP line')}: ambiguous station geometry"
                    + (f" at chainages {chainages} m" if chainages else "")
                    + "; local electrical observations remain available, but spatial decision support is withheld"
                )
        elif geometry.get("status") not in (None, "consistent"):
            problems.append("station geometry qualification is unknown")
    return problems, notes


def recorded_doi_threshold(metadata: Mapping) -> float | None:
    """A recorded DOI threshold satisfying the inversion settings' physical index contract."""

    try:
        threshold = float(metadata["depth_of_investigation"]["threshold"])
    except KeyError, TypeError, ValueError:
        return None
    return threshold if math.isfinite(threshold) and 0 < threshold < 1 else None


def electrical_cell_support(cells, metadata: Mapping) -> np.ndarray:
    """Cells with recorded core geometry and chargeability DOI support.

    A configured-disabled DOI or an older resistivity-only pair does not establish IP depth
    support. Those models remain drawable; they cannot supply a depth-qualified cell vote.
    """

    supported = np.zeros(len(cells), dtype=bool)
    state = electrical_model_support(metadata)
    required = ("easting", "northing", "elevation_m", "cell_m", "chargeability_mv_v", "in_core")
    if (
        not state.eligible
        or state.doi_state != "computed"
        or any(name not in cells for name in required)
    ):
        return supported
    doi_name = "doi_ip_index" if "doi_ip_index" in cells else "doi_index"
    if doi_name not in cells:
        return supported
    threshold = recorded_doi_threshold(metadata)
    if threshold is None:
        return supported
    doi = np.asarray(cells[doi_name], dtype=float)
    values = np.column_stack([np.asarray(cells[name], dtype=float) for name in required])
    return (
        np.isfinite(values).all(axis=1)
        & (values[:, 3] > 0)
        & (values[:, 5] == 1)
        & np.isfinite(doi)
        & (doi >= 0)
        & (doi <= threshold)
    )


def _status(record) -> tuple[str, bool]:
    """The recorded fit status, or one derived from a recorded misfit; and whether derived."""

    if not isinstance(record, Mapping):
        return "UNRECORDED", False
    if record.get("status"):
        return str(record["status"]), False
    try:
        phi, target = float(record["phi_d"]), float(record["target_phi_d"])
    except KeyError, TypeError, ValueError:
        return "UNRECORDED", False
    if not (math.isfinite(phi) and math.isfinite(target) and target > 0):
        return "UNRECORDED", False
    # Records written before statuses existed still hold the misfit and the target the
    # inversion was cooling towards, so the comparison is the record's own criterion.
    return (FIT_TARGET_REACHED if phi <= target else "MISFIT_ABOVE_TARGET"), True


def _doi_state(metadata: Mapping) -> tuple[str, str]:
    record = metadata.get("depth_of_investigation")
    if not isinstance(record, Mapping):
        return "unrecorded", ""
    ip = record.get("ip")
    if not isinstance(ip, Mapping):
        # Records from before the separate conditional IP DOI hold one resistivity DOI.
        return ("resistivity_only", "") if record.get("method") else ("unrecorded", "")
    if ip_doi_basis(metadata) is not None:
        return "computed", ""
    settings = metadata.get("settings")
    requested = settings.get("doi") if isinstance(settings, Mapping) else None
    if requested is False or ip.get("method") == "not computed":
        return "disabled", ""
    return "failed", str(ip.get("reason") or _reference_failure(ip.get("runs")))


def _reference_failure(runs) -> str:
    """Why a reference pair was refused when the record gives no reason of its own."""

    if not isinstance(runs, Mapping) or not runs:
        return ""
    failed = [
        f"{name} reference {run.get('status')}"
        for name, run in runs.items()
        if isinstance(run, Mapping) and run.get("status") != FIT_TARGET_REACHED
    ]
    # Both references fitting but disagreeing in misfit is the pair's other refusal condition.
    return ", ".join(failed) if failed else "the two reference fits disagree in misfit"
