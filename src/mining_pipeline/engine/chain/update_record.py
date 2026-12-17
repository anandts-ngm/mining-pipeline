"""After an update's chain has run: point the licence's deliverables and run graph at its runs.

Only the deliverables naming a run the update superseded are repointed (its record lists each
superseded run and the step or run that supersedes it), and each to the new run; an entry marked
historical stays on its run. Where two entries come to name one run, the one that offers documents
is kept. Nothing is written unless
every run recorded verifies: each step's run against its whole seal (every sealed file present
and of its SHA-256), as a successful run of the step's operation within the step's work root; a
run that replaces another's series against its seal too; the chain state as the one this chain
wrote, from the chain file as it ran; and each graph step the update advances still at the run it
held when the update was planned (or already at its new run), so an old update cannot undo a
newer one. Every deliverable's folder must exist, and the current set the deliverables would then
hold, with every other register's beside them, must stand on one run of each design step
(``release_set``), before anything is written; the deliverables and the graph are each copied
into the chain's logs folder first.

The deliverables and the graph are replaced together: both new files are prepared and checked
first, then a recording file beside the chain's state (``<chain>.recording.json``) records both
files' bytes before and after, both are replaced, each is checked, and the recording file is
removed. While it exists the two may disagree: recording the chain again finishes it, and
``runs prune`` and ``update`` refuse to go on. Nothing is published: the site and the repository
are published by their own commands, which the report names.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from contextlib import ExitStack
from datetime import date, datetime
from pathlib import Path
from typing import Any, cast

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.directory_transaction import destination_lock
from mining_pipeline.core.datasets.fingerprints import sha256_bytes
from mining_pipeline.core.datasets.paths import comparison_key
from mining_pipeline.core.datasets.run_records import RunStorageError
from mining_pipeline.engine.chain.chain_file import Chain, load_chain, pending_recordings
from mining_pipeline.engine.chain.release_set import check_release, registered_products
from mining_pipeline.engine.chain.run_graph import (
    CapturedChain,
    GraphStep,
    RunGraph,
    SealedRun,
    load_graph,
    plain,
)
from mining_pipeline.engine.chain.update import UPDATE_FORMAT
from mining_pipeline.engine.storage.run_inventory import (
    RunFolder,
    read_manifest,
    run_succeeded,
    succeeded,
)
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.strict_json import StrictJSONError, dump_json, load_json

RECORDING_FORMAT = "mining-pipeline/recording-1"


def _object(path: Path, label: str) -> dict[str, Any]:
    try:
        document = load_json(path, label=label)
    except StrictJSONError as exc:
        raise ValueError(str(exc)) from exc
    if not isinstance(document, dict):
        raise ValueError(f"{label} {path} is not a JSON object")
    return cast(dict[str, Any], document)


def _same_path(left: object, right: Path) -> bool:
    return isinstance(left, str) and comparison_key(os.path.abspath(left)) == comparison_key(
        os.path.abspath(right)
    )


def _verified(run: RunFolder, workflow: str | None, work_root: Path | None) -> str:
    """Why ``run`` may not be recorded ("" when it may): it must verify against its whole seal,
    have succeeded, be of ``workflow`` and lie under ``work_root``, where those are given."""

    try:
        manifest = load_run_manifest(run.layout)
    except (RunStorageError, OSError, ValueError) as exc:
        return f"its run {run.run_id} does not verify against its seal ({exc})"
    if not succeeded(manifest):
        return f"its run {run.run_id} did not succeed"
    recorded = (manifest.workflow or {}).get("id")
    if workflow is not None and recorded != workflow:
        return f"its run {run.run_id} is a run of {recorded}, not of {workflow}"
    if work_root is not None:
        root = cast(str, comparison_key(os.path.abspath(work_root))).rstrip(os.sep)
        key = cast(str, comparison_key(os.path.abspath(run.runs_root)))
        if key != root and not key.startswith(root + os.sep):
            return f"its run {run.run_id} lies in {run.runs_root}, outside the work root {root}"
    return ""


def _state(chain: Chain) -> dict[str, Any]:
    """The chain's state, once it is shown to be this chain's, written from the file as it is."""

    if not chain.state_path.is_file():
        return {}
    state = _object(chain.state_path, "chain state")
    if not _same_path(state.get("chain_file"), chain.path) or state.get("chain") not in (
        None,
        chain.name,
    ):
        raise ValueError(
            f"the chain state {chain.state_path} was written by the chain "
            f"{state.get('chain_file')}, not by {chain.path}, so nothing is recorded"
        )
    digest = state.get("chain_sha256")
    if digest is not None and digest != sha256_bytes(chain.path.read_bytes()):
        raise ValueError(
            f"the chain file {chain.path} changed after its steps ran, so nothing is recorded"
        )
    return state


def _new_runs(chain: Chain, left: Sequence[str] = ()) -> dict[str, RunFolder]:
    """Each step's run, once every step of the chain has a sealed one that verifies.

    A step named in ``left`` is one the owner chose to keep at its earlier run (for example a
    ranking across licences left out of this round): it may have failed or not run, and is not
    recorded. No recorded step may need it, since that step's run would then rest on a run the
    record does not hold."""

    names = {step.name for step in chain.steps}
    unknown = sorted(set(left) - names)
    if unknown:
        raise ValueError(f"chain {chain.name} has no step {', '.join(unknown)} to leave")
    steps = _state(chain).get("steps") or {}
    runs: dict[str, RunFolder] = {}
    unsealed: list[str] = []
    for step in chain.steps:
        record = steps.get(step.name) if isinstance(steps, dict) else None
        data = cast(dict[str, Any], record) if isinstance(record, dict) else {}
        run_id, root = data.get("run_id"), data.get("runs_root")
        named = data.get("state") == "succeeded" and bool(run_id) and bool(root)
        if step.name in left:
            if named and run_succeeded(Path(str(root)), str(run_id)):
                raise ValueError(
                    f"step {step.name} sealed its run {run_id}, so it is recorded, not left"
                )
            continue
        if not named:
            unsealed.append(f"{step.name} is {data.get('state', 'not run')}")
            continue
        run = RunFolder(Path(str(root)), str(run_id))
        problem = _verified(run, step.workflow, chain.work_root(step))
        if problem:
            unsealed.append(f"{step.name}: {problem}")
        else:
            runs[step.name] = run
    if unsealed:
        raise ValueError(
            f"chain {chain.name} has not sealed every step, so nothing is recorded: "
            + "; ".join(unsealed)
        )
    needing = [
        f"{step.name} needs {name}"
        for step in chain.steps
        if step.name in runs
        for name in step.prerequisites()
        if name in left
    ]
    if needing:
        raise ValueError(f"a step left out is read by a recorded one: {'; '.join(needing)}")
    return runs


def _backup(source: Path, target: Path) -> str:
    """Copy ``source`` to ``target`` unless an earlier recording of this update already did."""

    if target.exists():
        return f"{target} (kept from the first recording)"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return str(target)


def _folder_key(text: object) -> str:
    """An entry's run folder for comparison; text that is no absolute path stays itself, so two
    such entries are never taken for one run."""

    return comparison_key(str(text)) or f"as written: {text}"


def repoint(entries: list[dict[str, Any]], replacement: dict[str, RunFolder]) -> dict[str, Any]:
    """``entries`` with each one naming a superseded run moved to its new run, and the moves.

    An entry marked historical is kept on purpose beside the current set and stays on its run.
    A moved entry keeps its ``what``, words written for the run it named, so it records that run
    as ``what_written_for`` (the first one, through later moves) until the words are written
    again for the run it names and the mark is removed; ``descriptions_to_review`` lists every
    entry so marked (REL-03)."""

    kept: list[dict[str, Any]] = []
    where: dict[str, int] = {}
    moved: list[dict[str, str]] = []
    merged: list[dict[str, str]] = []
    for entry in entries:
        new = None if "historical" in entry else replacement.get(_folder_key(entry.get("run", "")))
        if new is not None:
            moved.append({"from": str(entry.get("run_id")), "to": new.run_id})
            written_for = str(entry.get("what_written_for") or entry.get("run_id"))
            entry = {
                **entry,
                "run_id": new.run_id,
                "run": new.path.as_posix(),
                "what_written_for": written_for,
            }
        key = _folder_key(entry.get("run", ""))
        if key not in where:
            where[key] = len(kept)
            kept.append(entry)
            continue
        earlier = kept[where[key]]
        if earlier.get("documents", True) is False and entry.get("documents", True) is not False:
            kept[where[key]] = entry
            earlier, entry = entry, earlier
        merged.append(
            {
                "run_id": str(earlier.get("run_id")),
                "kept": str(earlier.get("what", "")),
                "dropped": str(entry.get("what", "")),
            }
        )
    review = [
        {"run_id": str(entry.get("run_id")), "what_written_for": str(entry["what_written_for"])}
        for entry in kept
        if entry.get("what_written_for") not in (None, entry.get("run_id"))
    ]
    return {"entries": kept, "repointed": moved, "merged": merged, "descriptions_to_review": review}


def _replacements(
    record: dict[str, Any], record_path: Path, chain: Chain, runs: dict[str, RunFolder], left
) -> dict[str, RunFolder]:
    """Each superseded run folder and the run that supersedes it, each checked."""

    replacement: dict[str, RunFolder] = {}
    for item in record.get("replaced", []):
        by = item["by"]
        if "step" in by and by["step"] in left:
            continue
        if "step" in by:
            if by["step"] not in runs:
                raise ValueError(f"{record_path} names step {by['step']}, which {chain.name} lacks")
            new = runs[by["step"]]
        else:
            new = RunFolder(Path(by["run"]).parent, Path(by["run"]).name)
            earlier = read_manifest(RunFolder(Path(item["run"]).parent, Path(item["run"]).name))
            workflow = (earlier.workflow or {}).get("id") if earlier is not None else None
            if problem := _verified(new, cast(str | None, workflow), None):
                raise ValueError(
                    f"{record_path} replaces {item['run']} by {by['run']}, but {problem}"
                )
        replacement[_folder_key(item["run"])] = new
    return replacement


def _check_not_stale(graph: RunGraph, record: dict[str, Any], runs: dict[str, RunFolder]) -> None:
    """Refuse when a step the update advances has moved since it was planned to another run."""

    planned = record.get("graph_runs")
    if not isinstance(planned, dict):
        return
    replaced = {name: Path(path) for name, path in record.get("replaced_steps", {}).items()}
    for step in graph.steps:
        new = runs[step.name].path if step.name in runs else replaced.get(step.name)
        if new is None or step.name not in planned:
            continue
        now = step.run.folder.path
        if not (_same_path(planned[step.name], now) or _same_path(str(new), now)):
            raise ValueError(
                f"step {step.name} holds {now} in the graph, not the run {planned[step.name]} it "
                "held when this update was planned: a later update was recorded, so this one is "
                "not, lest it undo that one"
            )


def record_update(
    record_path: Path, graph_path: Path, deliverables: Path, left: Sequence[str] = ()
) -> dict[str, Any]:
    """Point ``deliverables`` and the graph at the runs of the update ``record_path`` names; the
    steps in ``left`` stay at their earlier runs (:func:`_new_runs`). An interrupted recording of
    the same chain is finished instead."""

    record = _object(record_path, "update record")
    if record.get("format") != UPDATE_FORMAT:
        raise ValueError(f"{record_path} is no update record of format {UPDATE_FORMAT}")
    chain = load_chain(Path(record["chain"]))
    recording = chain.recording_path
    with ExitStack() as locks:
        for path in sorted({deliverables.absolute(), graph_path.absolute()}):
            locks.enter_context(destination_lock(path))
        others = [path for path in pending_recordings(chain.logs) if path != recording]
        if others:
            raise ValueError(
                f"the recording {others[0]} was interrupted: record its chain again to finish it "
                "before recording another"
            )
        if recording.exists():
            return _finish(recording)
        digest = record.get("chain_sha256")
        if digest is not None and digest != sha256_bytes(chain.path.read_bytes()):
            raise ValueError(f"the chain file {chain.path} changed after this update was planned")
        runs = _new_runs(chain, left)
        replacement = _replacements(record, record_path, chain, runs, left)
        document = _object(deliverables, "deliverables")
        result = repoint(list(document.get("deliverables") or []), replacement)
        missing = [entry["run"] for entry in result["entries"] if not Path(entry["run"]).is_dir()]
        if missing:
            raise ValueError(
                f"{deliverables} would name run folders that do not exist, so it is left as it "
                "is: " + ", ".join(missing)
            )
        own, others = registered_products(deliverables, result["entries"])
        check_release(own, others, refusal=f"so {deliverables} is left as it is")
        graph = load_graph(graph_path)
        _check_not_stale(graph, record, runs)
        advanced = _advanced(graph, chain, record, runs)
        after = {
            deliverables: dump_json(
                {**document, "updated": date.today().isoformat(), "deliverables": result["entries"]}
            ).encode("utf-8"),
            graph_path: dump_json(plain(advanced)).encode("utf-8"),
        }
        backups = [
            _backup(deliverables, chain.logs / f"{chain.name}.deliverables.before.json"),
            _backup(graph_path, chain.logs / f"{chain.name}.graph.before.json"),
        ]
        report = {
            "chain": chain.name,
            "deliverables": str(deliverables),
            "graph": str(graph_path),
            "backups": backups,
            "repointed": result["repointed"],
            "merged": result["merged"],
            "descriptions_to_review": result["descriptions_to_review"],
            "runs": {name: run.path.as_posix() for name, run in runs.items()},
            "left": sorted(left),
            "next": next_steps(graph, chain, runs),
        }
        files = [
            {
                "path": str(path),
                "before": sha256_bytes(path.read_bytes()),
                "after": sha256_bytes(content),
                "content": content.decode("utf-8"),
            }
            for path, content in after.items()
        ]
        transaction = {"format": RECORDING_FORMAT, "files": files, "report": report}
        atomic_bytes(recording, dump_json(transaction).encode("utf-8"))
        return _finish(recording)


def _finish(recording: Path) -> dict[str, Any]:
    """Bring each file the recording names to its bytes after it, check them, and remove the
    recording; refuse a file that holds neither its bytes before nor after."""

    transaction = _object(recording, "recording")
    if transaction.get("format") != RECORDING_FORMAT:
        raise ValueError(f"{recording} is no recording of format {RECORDING_FORMAT}")
    for item in transaction["files"]:
        path = Path(item["path"])
        current = sha256_bytes(path.read_bytes()) if path.is_file() else None
        if current == item["after"]:
            continue
        if current != item["before"]:
            raise ValueError(
                f"{path} changed after the recording {recording} began, so it is not finished: "
                "check the file against the copies in the chain's logs folder"
            )
        atomic_bytes(path, item["content"].encode("utf-8"))
        if sha256_bytes(path.read_bytes()) != item["after"]:
            raise ValueError(f"{path} does not hold what the recording {recording} wrote")
    recording.unlink()
    return cast(dict[str, Any], transaction["report"])


def _advanced(
    graph: RunGraph, chain: Chain, record: dict[str, Any], runs: dict[str, RunFolder]
) -> RunGraph:
    """The graph holding the update's runs, and the run folders its reruns read in place of
    those their invocations name."""

    replaced = {name: Path(path) for name, path in record.get("replaced_steps", {}).items()}
    steps: list[GraphStep] = []
    for step in graph.steps:
        data = step.model_dump(mode="json")
        if step.name in runs:
            run = runs[step.name]
            data |= {
                "run": SealedRun(run_id=run.run_id, runs_root=run.runs_root).model_dump(),
                "rebind": record.get("rebind", {}).get(step.name, data["rebind"]),
                "chain": chain.name,
            }
        elif step.name in replaced:
            folder = replaced[step.name]
            data["run"] = {"run_id": folder.name, "runs_root": str(folder.parent)}
        steps.append(GraphStep.model_validate(data))
    if any(
        item.name == chain.name and _same_path(str(item.chain), chain.path) for item in graph.chains
    ):
        # Recording the same chain again changes nothing it already recorded.
        return graph.model_copy(update={"steps": tuple(steps)})
    captured = CapturedChain(
        chain=chain.path,
        name=chain.name,
        tag=str(record.get("tag", "")),
        captured_at=datetime.now().astimezone().isoformat(timespec="seconds"),
    )
    return graph.model_copy(update={"steps": tuple(steps), "chains": (*graph.chains, captured)})


def next_steps(graph: RunGraph, chain: Chain, runs: dict[str, RunFolder]) -> list[str]:
    """The commands that publish what the update made; each is the owner's to run."""

    licence = graph.licence.replace("_", "-")
    steps = [
        f'mining-pipeline site publish "{runs[step.name].path}" --licence {licence}'
        for step in chain.steps
        if step.workflow in ("interpretation.scene", "interpretation.scene-reissue")
        and step.name in runs
    ]
    return [
        *steps,
        f"mining-pipeline site documents {licence}",
        "git publish (the code, when the owner asks)",
    ]
