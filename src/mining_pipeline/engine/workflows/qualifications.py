"""The qualifications a run's results carry: its own domain result's, and those it inherits from
every run it reads.

A phase's gate says only that the phase itself completed (``core.gates``): a run that reads a
provisional parent, one with a recorded data gap, a pending review, a diagnostic-only result or
an owner's exception to the processing standard, is GO all the same, and completion stays local
by design. :func:`inherited_qualifications` is the separate, machine-readable record of the
limits a run's results rest on (the audit of 13cc647d, REP-10): derived from the manifests of
every run it reads, through the run folders it binds and the files it reads by path, and of the
runs those read in turn, so it holds for runs recorded before it existed. It changes no gate.

Whether a use of the results may go ahead with them is a decision rule, not a record, so it is
asked for, not assumed: an invocation that gives ``inherited_dispositions`` (none does by
default) has its QA/QC fail until every inherited qualification has a disposition and every
disposition names one (:func:`disposition_item`). At a release (a view or a licence's documents
put on the site) :func:`use_qualifications` lists what the released runs rest on, each limit
outstanding or disposed, and the dispositions that have become obsolete; the release refuses
only where it is given dispositions to check.
"""

from __future__ import annotations

import os
from collections import deque
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, cast

from mining_pipeline.core.datasets.paths import comparison_key, logical_path
from mining_pipeline.core.datasets.run_records import RunStorageError
from mining_pipeline.core.qaqc import Decision, QAQCItem
from mining_pipeline.engine.input_snapshot import InputSnapshotEntry
from mining_pipeline.engine.storage.run_inventory import phases_read_by_path
from mining_pipeline.engine.storage.run_manifest import run_folder_records
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.strict_json import StrictJSONError, parse_json

__all__ = [
    "disposition_item",
    "domain_qualifications",
    "inherited_qualifications",
    "run_qualifications",
    "use_qualifications",
]

#: The domain notes one ancestor's entry shows; the rest are counted, and all of them are in the
#: ancestor's own Operation_Facts.json.
SHOWN_DOMAIN_NOTES = 12


def domain_qualifications(value, key: str = "") -> list[str]:
    """Provisional, diagnostic-only and unqualified-fit states recorded in a domain result."""

    from mining_pipeline.core.model_support import DIAGNOSTIC_ONLY, ModelSupport

    if isinstance(value, Mapping):
        return [
            note
            for name, item in value.items()
            for note in domain_qualifications(item, f"{key}.{name}".strip("."))
        ]
    if isinstance(value, list | tuple):
        return [
            note
            for index, item in enumerate(value)
            for note in domain_qualifications(item, f"{key}[{index}]")
        ]
    if not isinstance(value, str):
        return []
    leaf = key.rsplit(".", 1)[-1].split("[", 1)[0]
    in_fit = ".fit_status" in f".{key}" or leaf.endswith("fit_status")
    if leaf in {"status", "evidence_status", "campaign_status"} and (
        "PROVISIONAL" in value.upper() or "NON_SCORING" in value.upper()
    ):
        return [f"{key} = {value}"]
    if leaf == "decision_use" and value == DIAGNOSTIC_ONLY:
        return [f"{key} = {value}"]
    if in_fit:
        # ModelSupport owns which fit statuses contradict decision use; asking it about an
        # otherwise eligible record keeps one definition of an unqualified fit.
        probe = ModelSupport.from_fields(
            {
                "fit_status": value,
                "doi_state": "recorded",
                "decision_use": "eligible",
                "decision_basis": "probe",
            }
        )
        if not probe.eligible:
            return [f"{key} = {value}"]
    return []


def inherited_qualifications(
    sealed_run_inputs: Mapping[str, object],
    entries: Iterable[InputSnapshotEntry],
    *,
    reader: RunLayout | None = None,
) -> list[dict[str, Any]]:
    """Every qualification of a sealed phase the reader's results rest on: of each phase it
    binds (``sealed_run_inputs``) or reads a file of (its input snapshot's ``entries``), and of
    each phase those read, recursively. ``via`` names the runs between the reader and the
    ancestor, nearest first; an ancestor whose manifest cannot be read is itself listed."""

    queue: deque[tuple[RunLayout | str, frozenset[str] | None, tuple[str, ...]]] = deque(
        (layout, phases, ()) for layout, phases in _parents(sealed_run_inputs, entries)
    )
    manifests: dict[str, dict | str] = {}
    visited: set[tuple[str, str]] = set()
    found: list[dict[str, Any]] = []
    own = None if reader is None else _key(reader)
    while queue:
        layout, wanted, via = queue.popleft()
        if isinstance(layout, str):
            found.append({"run_id": None, "phase_id": None, "via": list(via), "unread": layout})
            continue
        if _key(layout) == own:
            continue
        manifest = manifests.get(_key(layout))
        if manifest is None:
            manifest = manifests[_key(layout)] = _manifest(layout)
        identity = {"run_id": layout.run_id, "runs_root": logical_path(layout.runs_root).as_posix()}
        if isinstance(manifest, str):
            if (_key(layout), "") not in visited:
                visited.add((_key(layout), ""))
                found.append({**identity, "phase_id": None, "via": list(via), "unread": manifest})
            continue
        for phase in manifest.get("phases") or ():
            if not isinstance(phase, dict) or phase.get("status") != "ok":
                continue
            phase_id = str(phase.get("phase_id"))
            if (wanted is not None and wanted and phase_id not in wanted) or (
                _key(layout),
                phase_id,
            ) in visited:
                continue
            visited.add((_key(layout), phase_id))
            limits = _limits(layout, phase)
            if limits:
                found.append(
                    {
                        **identity,
                        "phase_id": phase_id,
                        "workflow": (manifest.get("workflow") or {}).get("id"),
                        "via": list(via),
                        **limits,
                    }
                )
            facts = phase.get("facts") if isinstance(phase.get("facts"), dict) else {}
            bound = cast(dict, facts).get("sealed_run_inputs") or {}
            snapshots = manifest.get("input_snapshots") or ()
            # Read as recorded, without the checks a new entry gets: the run's own seal binds
            # its manifest, and an older run may have recorded fields since added.
            read = [
                InputSnapshotEntry.model_construct(**item)
                for snapshot in snapshots
                if isinstance(snapshot, dict) and snapshot.get("phase_id") == phase_id
                for item in snapshot.get("entries") or ()
                if isinstance(item, dict)
            ]
            queue.extend(
                (parent, phases, (*via, layout.run_id)) for parent, phases in _parents(bound, read)
            )
    return found


def _disposition_keys(
    items: Iterable[dict[str, Any]], dispositions: Mapping[str, str]
) -> tuple[set[str], list[str], list[str]]:
    """The ``<run id>/<phase id>`` keys of ``items``, those without a disposition, and the
    dispositions that name none of them."""

    named = {f"{item['run_id']}/{item['phase_id']}" for item in items}
    return named, sorted(named - set(dispositions)), sorted(set(dispositions) - named)


def disposition_item(inherited: list[dict[str, Any]], dispositions: Mapping[str, str]) -> QAQCItem:
    """The QA/QC item of an invocation that asks for a disposition of each inherited
    qualification, keyed ``<run id>/<phase id>``: it fails while one has none or a disposition
    names none."""

    named, missing, stale = _disposition_keys(inherited, dispositions)
    problems = [
        *(f"{key} has no disposition" for key in missing),
        *(f"{key} names no inherited qualification" for key in stale),
    ]
    return QAQCItem(
        "Inherited qualification dispositions",
        "Each qualification the results inherit has a disposition for this use, and each "
        "disposition names one.",
        decision=Decision.FAIL if problems else Decision.PASS,
        note="; ".join(problems)
        or "; ".join(f"{key}: {dispositions[key]}" for key in sorted(named))
        or "No inherited qualification.",
    )


def run_qualifications(layout: RunLayout) -> dict[str, Any]:
    """The limits a sealed run's results rest on, derived now from its manifest and those of the
    runs it reads: each of its own sealed phases' (``via`` empty) and each it inherits, keyed and
    shaped as :func:`inherited_qualifications` gives them. It holds for a run sealed before runs
    recorded their inherited qualifications; ``recorded`` says whether this run's phases recorded
    them as they ran."""

    identity = {"run_id": layout.run_id, "runs_root": logical_path(layout.runs_root).as_posix()}
    manifest = _manifest(layout)
    if isinstance(manifest, str):
        return {**identity, "recorded": False, "qualifications": [], "unread": manifest}
    workflow = (manifest.get("workflow") or {}).get("id")
    found: dict[tuple[str, str, str], dict[str, Any]] = {}
    recorded = True
    for phase in manifest.get("phases") or ():
        if not isinstance(phase, dict) or phase.get("status") != "ok":
            continue
        facts = cast(dict, phase.get("facts") if isinstance(phase.get("facts"), dict) else {})
        recorded = recorded and "inherited_qualifications" in facts
        phase_id = str(phase.get("phase_id"))
        own = _limits(layout, phase)
        items = (
            [{**identity, "phase_id": phase_id, "workflow": workflow, "via": [], **own}]
            if own
            else []
        )
        entries = [
            InputSnapshotEntry.model_construct(**item)
            for snapshot in manifest.get("input_snapshots") or ()
            if isinstance(snapshot, dict) and snapshot.get("phase_id") == phase_id
            for item in snapshot.get("entries") or ()
            if isinstance(item, dict)
        ]
        bound = facts.get("sealed_run_inputs") or {}
        items += inherited_qualifications(bound, entries, reader=layout)
        for item in items:
            key = (
                str(item.get("runs_root")),
                str(item.get("run_id")),
                str(item.get("phase_id") or item.get("unread")),
            )
            if key not in found or len(item["via"]) < len(found[key]["via"]):
                found[key] = item
    return {**identity, "recorded": recorded, "qualifications": list(found.values())}


def use_qualifications(
    runs: Iterable[RunLayout], dispositions: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """What a use of ``runs`` (a release of the current deliverables, a view or documents put on
    the site) rests on: each run's limits (:func:`run_qualifications`), each marked
    ``outstanding`` while the owner's ``dispositions`` (keyed ``<run id>/<phase id>``, as an
    invocation's ``inherited_dispositions``) give it none and ``disposed`` where they do, and the
    dispositions that name no limit any of the runs still rests on (``obsolete``: written for a
    run the use no longer reads). It decides nothing: whether a use may go ahead with an
    outstanding limit is the owner's decision rule, not this record's (REP-10)."""

    given = dict(dispositions or {})
    listed = [run_qualifications(layout) for layout in runs]
    every = [item for run in listed for item in run["qualifications"] if item.get("phase_id")]
    _named, missing, stale = _disposition_keys(every, given)
    for run in listed:
        for item in run["qualifications"]:
            key = f"{item['run_id']}/{item.get('phase_id')}"
            item["disposition"] = given.get(key)
            item["status"] = "disposed" if key in given else "outstanding"
    return {
        "runs": listed,
        "outstanding": missing,
        "unread": [
            f"{item.get('run_id')}: {item['unread']}"
            for run in listed
            for item in [run, *run["qualifications"]]
            if item.get("unread")
        ],
        "obsolete_dispositions": stale,
    }


def _parents(
    sealed_run_inputs: object, entries: Iterable[InputSnapshotEntry]
) -> list[tuple[RunLayout | str, frozenset[str] | None]]:
    """The phases read: each bound run folder's, and those of the files read by path. A bound
    record that names no run (an edited manifest; binding checks every new one) is kept as the
    reason, so it is listed rather than dropped."""

    parents: list[tuple[RunLayout | str, frozenset[str] | None]] = []
    for record in run_folder_records(sealed_run_inputs):
        phase = record.get("phase_id")
        try:
            layout = RunLayout(Path(str(record["runs_root"])), str(record["run_id"]))
        except KeyError, ValueError, RunStorageError:
            parents.append((f"a bound run record names no run: {record}", None))
            continue
        parents.append((layout, None if phase is None else frozenset({str(phase)})))
    parents.extend(phases_read_by_path(entries))
    return parents


def _manifest(layout: RunLayout) -> dict | str:
    """The run's manifest, or why it cannot be read."""

    try:
        data = parse_json(layout.manifest_path.read_bytes(), label="run manifest")
    except (OSError, StrictJSONError) as exc:
        return f"its run manifest cannot be read: {exc}"
    return data if isinstance(data, dict) else "its run manifest is not an object"


def _limits(layout: RunLayout, phase: dict) -> dict[str, Any]:
    facts = phase.get("facts") if isinstance(phase.get("facts"), dict) else {}
    facts = cast(dict, facts)
    limits: dict[str, Any] = {}
    if phase.get("evidence_status") not in (None, "complete"):
        limits["evidence_status"] = phase.get("evidence_status")
    gate = phase.get("gate") if isinstance(phase.get("gate"), dict) else {}
    gate = cast(dict, gate)
    if gate.get("provisional") or gate.get("overridden"):
        limits["gate"] = {
            "provisional": bool(gate.get("provisional")),
            "overridden": bool(gate.get("overridden")),
            "reason": gate.get("reason") or "",
            "authorizations": list(phase.get("authorization_ids") or ()),
        }
    pending = [
        {"item": row.get("item"), "note": row.get("note")}
        for row in facts.get("qaqc") or ()
        if isinstance(row, dict) and row.get("decision") == Decision.PENDING.value
    ]
    if pending:
        limits["pending"] = pending
    domain = list(dict.fromkeys(domain_qualifications(facts.get("result"))))
    if domain:
        limits["domain"] = domain[:SHOWN_DOMAIN_NOTES]
        limits["domain_count"] = len(domain)
    exceptions = _standard_exceptions(layout, str(phase.get("phase_id")))
    if exceptions:
        limits["standard_exceptions"] = exceptions
    return limits


def _standard_exceptions(layout: RunLayout, phase_id: str) -> dict[str, str]:
    """The owner's exceptions to the processing standard the phase's sealed native
    specification recorded."""

    from mining_pipeline.core.processing_standard import EXCEPTIONS

    path = layout.sealed_phase(phase_id) / "scientific" / "Operation_Native_Spec.json"
    try:
        native = parse_json(path.read_bytes(), label="native specification")
    except OSError, StrictJSONError:
        return {}
    exceptions = native.get(EXCEPTIONS) if isinstance(native, dict) else None
    return {str(k): str(v) for k, v in exceptions.items()} if isinstance(exceptions, dict) else {}


def _key(layout: RunLayout) -> str:
    # A run bound by its folder and the same run read through a snapshot entry (which spells
    # its path in Windows' extended form, case-folded) are one run.
    return comparison_key(os.path.abspath(layout.run_dir)) or str(layout.run_dir)
