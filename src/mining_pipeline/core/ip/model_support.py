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

Within a section, a cell is determined by the readings only between the first and last electrode
that carry them (:func:`chargeability_electrode_span`); the section's core reaches two electrode
spacings past either end, where no electrode stood. A cell an inversion held at a limit it was
given by choice (:func:`member_bounds`, :func:`at_bound`) is set by that limit, not by the
readings. Zero chargeability is not such a limit: chargeability cannot be negative, so a cell held
there is the readings asking for no chargeability.

A chargeability fit that holds more than a few of its core cells at its ceiling has reached its
misfit target by pushing against the limit, so the chargeability supports no decision
(:data:`HELD_CORE_SHARE_LIMIT`, on the counts each fit records, :func:`held_core_cells`). The
resistivity's count is recorded and not judged: resistive rock sits at a resistivity ceiling
without the readings being misfitted, and each held cell is already kept out of every body.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import NamedTuple

import numpy as np

from mining_pipeline.core.model_support import (
    DECISION_ELIGIBLE,
    DIAGNOSTIC_ONLY,
    FIT_TARGET_REACHED,
    ModelSupport,
)

from .geometry import line_electrodes

__all__ = [
    "BOUND_RELATIVE_TOLERANCE",
    "DECISION_ELIGIBLE",
    "DIAGNOSTIC_ONLY",
    "ELECTRODE_SPAN_COLUMNS",
    "FIT_TARGET_REACHED",
    "HELD_CORE_SHARE_LIMIT",
    "MemberBounds",
    "ModelSupport",
    "at_bound",
    "chargeability_electrode_span",
    "electrical_model_support",
    "electrical_cell_support",
    "held_core_cells",
    "ip_doi_basis",
    "member_bounds",
    "recorded_doi_threshold",
    "resistivity_doi_basis",
    "resistivity_model_support",
]

#: How far from an inversion bound a value may lie and still be held by it, as a fraction of the
#: bound's own value. The solver projects a cell that crosses a bound back onto it, so a held cell
#: sits exactly at the bound; a cell it later releases can stay just off it, as Sant ST-L2's
#: member 03 shows, its conductor lying at 1.009-1.04 times the 0.1 ohm m floor where the other
#: members' conductor is exactly at it. Five per cent takes such cells and is far smaller than any
#: contrast a smooth 2.5-D section resolves.
BOUND_RELATIVE_TOLERANCE = 0.05

#: Judgement: the largest share of the chargeability's core cells its fit may hold at a bound it
#: was given before the chargeability is diagnostic only. It has no published source. A few held
#: cells are a local extreme the bound cut short; Nudengiin Khar's Line-5 section held 60 of its
#: 749 core cells (8 %) at the 500 mV/V ceiling with a core 90th percentile of 417 mV/V, a model
#: no ground gives, and still reached its fit target.
HELD_CORE_SHARE_LIMIT = 0.05


class MemberBounds(NamedTuple):
    """The limits chosen for one member's fits, in the section's own units.

    Both resistivity bounds (0.1 and 100,000 ohm m in the licence standard) and the chargeability
    ceiling (500 mV/V) are settings of the inversion, not properties of rock, so a cell held at
    one says nothing about the ground. The chargeability floor of zero is physics, since
    chargeability cannot be negative, so it is left out.
    """

    resistivity_ohm_m: tuple[float, ...]
    chargeability_mv_v: tuple[float, ...]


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
    problems.extend(_held_problem(metadata.get("ip"), "chargeability"))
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


_DC_DOI_BASIS = {
    "reference_pair": "resistivity judged against its reference-model DOI.",
    "sensitivity": "resistivity judged against its sensitivity DOI.",
}


def resistivity_model_support(metadata: Mapping) -> ModelSupport:
    """The decision state of a joint 3-D model's resistivity alone, from the scope's metadata.

    A conductor is the resistivity's own anomaly, so it stands on the conductivity fit and the DC
    depth of investigation. The chargeability is fitted afterwards with the conductivity held
    fixed and does not change the resistivity, so its fit and its DOI do not bear on a conductor.
    """

    status, derived = _status(metadata.get("dc"))
    doi_state, doi_reason = _dc_doi_state(metadata)
    problems = [] if status == FIT_TARGET_REACHED else [f"DC fit {status}"]
    spatial_problems, spatial_notes = _spatial_geometry(metadata)
    problems.extend(spatial_problems)
    if doi_state == "failed":
        problems.append(
            "DC DOI was requested but is unusable" + (f" ({doi_reason})" if doi_reason else "")
        )
    elif doi_state == "unrecorded":
        problems.append("the inversion record has no DC depth-of-investigation entry")
    elif doi_state == "computed" and recorded_doi_threshold(metadata) is None:
        problems.append("computed DC DOI has no valid recorded threshold between zero and one")
    fit_status = f"DC {status}" + (
        " (derived from the recorded misfit and target)" if derived else ""
    )
    if problems:
        return ModelSupport(
            fit_status=fit_status,
            doi_state=doi_state,
            decision_use=DIAGNOSTIC_ONLY,
            decision_basis="; ".join(problems) + ". Drawn for diagnosis, not for decisions.",
        )
    basis = resistivity_doi_basis(metadata)
    depth = _DC_DOI_BASIS[basis] if doi_state == "computed" and basis else _DOI_BASIS[doi_state]
    return ModelSupport(
        fit_status=fit_status,
        doi_state=doi_state,
        decision_use=DECISION_ELIGIBLE,
        decision_basis=f"DC fit reached its target; {depth}"
        + (" " + " ".join(spatial_notes) if spatial_notes else ""),
    )


def resistivity_doi_basis(metadata: Mapping) -> str | None:
    """Which DOI the resistivity was judged against, or ``None`` when it has none."""

    record = metadata.get("depth_of_investigation")
    if not isinstance(record, Mapping):
        return None
    bases = record.get("basis")
    if isinstance(bases, Mapping) and bases.get("dc") in ("reference_pair", "sensitivity"):
        return str(bases["dc"])
    dc = record.get("dc")
    return "reference_pair" if isinstance(dc, Mapping) and dc.get("usable") is True else None


def _dc_doi_state(metadata: Mapping) -> tuple[str, str]:
    record = metadata.get("depth_of_investigation")
    if not isinstance(record, Mapping):
        return "unrecorded", ""
    if resistivity_doi_basis(metadata) is not None:
        return "computed", ""
    settings = metadata.get("settings")
    requested = settings.get("doi") if isinstance(settings, Mapping) else None
    dc = record.get("dc")
    if requested is False or (isinstance(dc, Mapping) and dc.get("method") == "not computed"):
        return "disabled", ""
    if not isinstance(dc, Mapping):
        return "unrecorded", ""
    return "failed", str(dc.get("reason") or _reference_failure(dc.get("runs")))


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


#: The columns of a section's fitted readings that :func:`chargeability_electrode_span` reads,
#: so a reader loads only these from ``*_Data_v01.parquet``.
ELECTRODE_SPAN_COLUMNS = ("x_a", "x_b", "x_m", "x_n", "remote_b", "remote_n", "use_ip")


def chargeability_electrode_span(readings) -> tuple[float, float]:
    """The first and last electrode, in metres along the line, of the readings with chargeability.

    ``readings`` is a section's fitted readings (``*_Data_v01.parquet``), of which only
    :data:`ELECTRODE_SPAN_COLUMNS` are needed. Only readings the chargeability fit used count,
    because a member speaks through its chargeability; they are a subset of the readings the
    conductivity fit used.
    """

    electrodes = line_electrodes(readings[readings["use_ip"].astype(bool)])
    if not len(electrodes):
        raise ValueError("no reading carries a chargeability the fit used")
    return float(electrodes.min()), float(electrodes.max())


def member_bounds(record: Mapping) -> MemberBounds | None:
    """The chosen limits of an ensemble member's fits, or ``None`` if it records no bounds.

    Each fit records the bounds of the parameter it solved for (``solvers.solve``): the natural
    logarithm of conductivity in S/m for DC, and the intrinsic chargeability in V/V for IP. A
    chargeability floor counts only where it lies above zero, the physical floor.
    """

    try:
        log_low, log_high = (float(value) for value in record["dc_fit"]["bounds"])
        eta_low, eta_high = (float(value) for value in record["ip_fit"]["bounds"])
    except KeyError, TypeError, ValueError:
        return None
    chosen_eta = (eta_low, eta_high) if eta_low > 0 else (eta_high,)
    return MemberBounds(
        (math.exp(-log_high), math.exp(-log_low)), tuple(eta * 1000.0 for eta in chosen_eta)
    )


def at_bound(values, bounds, *, tolerance: float = BOUND_RELATIVE_TOLERANCE) -> np.ndarray:
    """Values within ``tolerance`` of any of ``bounds``, measured as a fraction of that bound."""

    values = np.asarray(values, dtype=float)
    held = np.zeros(values.shape, dtype=bool)
    for bound in bounds:
        held |= np.abs(values - bound) <= tolerance * abs(bound)
    return held


def held_core_cells(
    dc_fit: Mapping, ip_fit: Mapping, resistivity_ohm_m, chargeability_mv_v, core, ip_core
) -> dict[str, dict]:
    """What a run records of the core cells each fit held at a bound it was given.

    ``dc_fit`` and ``ip_fit`` are the fits' own records, whose bounds :func:`member_bounds`
    reads, and the values are the model's on its active cells. The resistivity is counted over
    ``core``, the ground it speaks for, and the chargeability over ``ip_core``. Returns the
    counts by fit (``dc``, ``ip``), each with its bounds and the tolerance they were judged
    with, or nothing where a fit recorded no bounds.
    """

    bounds = member_bounds({"dc_fit": dc_fit, "ip_fit": ip_fit})
    if bounds is None:
        return {}
    records = {}
    for fit, name, limits, values, cells in (
        ("dc", "bounds_ohm_m", bounds.resistivity_ohm_m, resistivity_ohm_m, core),
        ("ip", "bounds_mv_v", bounds.chargeability_mv_v, chargeability_mv_v, ip_core),
    ):
        inside = np.asarray(cells, dtype=bool)
        records[fit] = {
            name: list(limits),
            "tolerance": BOUND_RELATIVE_TOLERANCE,
            "held_core_cells": int((at_bound(values, limits) & inside).sum()),
            "total_core_cells": int(inside.sum()),
        }
    return records


def _held_problem(fit, quantity: str) -> list[str]:
    """Why ``quantity`` is diagnostic only for the core cells its fit held at a bound, if it is.

    ``fit`` is the fit's record (``dc`` or ``ip``) with the counts :func:`held_core_cells`
    gives it under ``held_at_bound``. A record written before the counts says nothing of them
    and is judged without them.
    """

    held = fit.get("held_at_bound") if isinstance(fit, Mapping) else None
    if not isinstance(held, Mapping):
        return []
    try:
        count, total = int(held["held_core_cells"]), int(held["total_core_cells"])
    except KeyError, TypeError, ValueError:
        return []
    if total <= 0 or count <= HELD_CORE_SHARE_LIMIT * total:
        return []
    return [
        f"{quantity} held at a bound in {count / total:.1%} of its core cells ({count:,} of "
        f"{total:,}, above the {HELD_CORE_SHARE_LIMIT:.0%} limit)"
    ]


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
