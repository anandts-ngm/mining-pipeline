"""What a changed run reaches across every work root and register given: a read-only impact view
(the audit of 13cc647d, REP-13).

``update <licence>`` plans within one licence's run graph, so a run of another licence's graph,
or a delivered run that no graph makes, which reads a changed run is outside its plan: a change
to one licence's drillholes reaches another licence's packages and a ranking across licences.
:func:`plan_impact` lists every run that reads a changed run, directly or through others, in any
runs root under the work roots given or reached from them, with the configurations,
invocations, deliverables registers and run graphs that name it. It reads the same run records
and follows the same reads, by run folder and by file, as ``runs prune`` (``plan_prune``), so
the two never disagree about who reads what.

A reader that reached a changed run may be meant to keep reading the old one (a deliberate
comparison with a delivered result, say), so the view refreshes nothing: it asks for a
disposition of each reader, and says which have none. A disposition is the owner's record, kept
in a file the view reads, never written by it.
"""

from __future__ import annotations

import os
from collections import deque
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from mining_pipeline.core.datasets import paths
from mining_pipeline.engine.storage.run_inventory import RunFolder, is_run_folder
from mining_pipeline.engine.storage.run_manifest import noted_consumers
from mining_pipeline.engine.storage.run_pruning import plan_prune

__all__ = ["plan_impact"]


def plan_impact(
    changed: Sequence[str],
    roots: Sequence[Path],
    *,
    specifications: Sequence[Path] = (),
    dispositions: Mapping[str, str] | None = None,
    readers: Sequence[Path] = (),
) -> dict[str, Any]:
    """Every run reading a run of ``changed`` (run ids or run folders), at any depth, under the
    work ``roots``, the reader roots ``readers`` or reached from them, with what names each and
    its disposition. With ``dispositions`` (keyed by a reader's run id or run folder), the readers
    that have none and the dispositions that name no reader are listed. Nothing is changed."""

    plan = plan_prune(roots, specifications=specifications, readers=readers, measure=False)
    known = list(plan.readers)
    starts: list[RunFolder] = []
    for token in changed:
        matched = [run for run in known if _names(token, run)]
        if not matched:
            raise ValueError(f"{token}: no run of that id or folder is known under the roots")
        starts.extend(matched)
    reached: dict[RunFolder, tuple[str, ...]] = {}
    unscanned: list[str] = []
    queue: deque[tuple[RunFolder, tuple[str, ...]]] = deque((run, (run.run_id,)) for run in starts)
    while queue:
        run, via = queue.popleft()
        for reader in sorted({*plan.readers.get(run, ()), *_noted(run, plan.readers)}):
            if reader in reached or reader in starts:
                continue
            reached[reader] = via
            if reader in plan.readers:
                queue.append((reader, (*via, reader.run_id)))
            else:
                unscanned.append(
                    f"{reader.path} reads {run.run_id} (its consumer note says so) in a runs root "
                    "not under the roots given, so the runs that read it are not listed"
                )
    given = dict(dispositions or {})

    def disposition(run: RunFolder) -> str | None:
        for key, text in given.items():
            if _names(key, run):
                return text
        return None

    listed = [
        {
            "run_id": run.run_id,
            "run": run.path.as_posix(),
            "reads_through": list(via),
            "named_by": [path.as_posix() for path in plan.named.get(run, ())],
            "disposition": disposition(run),
        }
        for run, via in sorted(reached.items(), key=lambda item: (len(item[1]), item[0]))
    ]
    report: dict[str, Any] = {
        "changed": [
            {
                "run_id": run.run_id,
                "run": run.path.as_posix(),
                "named_by": [path.as_posix() for path in plan.named.get(run, ())],
            }
            for run in starts
        ],
        "readers": listed,
        "runs_roots_read": [root.as_posix() for root in plan.known_roots],
        "records_scanned": len(plan.scanned),
        "warnings": [*unscanned, *plan.blockers, *plan.warnings],
    }
    if dispositions is not None:
        report["without_disposition"] = [
            item["run"] for item in listed if item["disposition"] is None
        ]
        report["dispositions_naming_no_reader"] = sorted(
            key for key in given if not any(_names(key, run) for run in reached)
        )
    return report


def _noted(run: RunFolder, known: Mapping[RunFolder, object]) -> list[RunFolder]:
    """The readers of ``run`` its consumer notes name (``run_manifest.record_consumer``),
    including those in runs roots the plan did not read."""

    found = []
    for name in noted_consumers(run.runs_root, run.run_id):
        folder = Path(name) if paths.comparison_key(name) else run.runs_root / name
        if is_run_folder(folder):
            match = next((item for item in known if _names(str(folder), item)), None)
            found.append(match or RunFolder(folder.parent, folder.name))
    return found


def _names(token: str, run: RunFolder) -> bool:
    if token == run.run_id:
        return True
    key = paths.comparison_key(os.path.abspath(token))
    return key is not None and key == paths.comparison_key(str(run.path))
