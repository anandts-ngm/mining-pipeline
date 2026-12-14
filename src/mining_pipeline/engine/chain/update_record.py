"""After an update's chain has run: point the licence's deliverables and run graph at its runs.

Only the deliverables naming a run the update superseded are repointed (its record lists each
superseded run and the step or run that supersedes it), and each to the new run; an entry marked
historical stays on its run. Where two entries come to name one run, the one that offers documents
is kept. Every deliverable's folder must exist, and the current set the deliverables would then
hold, with every other register's beside them, must stand on one run of each design step
(``release_set``), before anything is written; the deliverables and the graph are each copied into
the chain's logs folder first. Nothing is published: the site and the repository are published
by their own commands, which the report names.
"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any, cast

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.paths import comparison_key
from mining_pipeline.engine.chain.chain_file import Chain, load_chain
from mining_pipeline.engine.chain.release_set import check_release, registered_products
from mining_pipeline.engine.chain.run_graph import (
    CapturedChain,
    GraphStep,
    RunGraph,
    SealedRun,
    load_graph,
    write_graph,
)
from mining_pipeline.engine.chain.update import UPDATE_FORMAT
from mining_pipeline.engine.storage.run_inventory import RunFolder, run_succeeded
from mining_pipeline.strict_json import StrictJSONError, dump_json, load_json


def _object(path: Path, label: str) -> dict[str, Any]:
    try:
        document = load_json(path, label=label)
    except StrictJSONError as exc:
        raise ValueError(str(exc)) from exc
    if not isinstance(document, dict):
        raise ValueError(f"{label} {path} is not a JSON object")
    return cast(dict[str, Any], document)


def _new_runs(chain: Chain, left: Sequence[str] = ()) -> dict[str, RunFolder]:
    """Each step's run, once every step of the chain has a sealed one.

    A step named in ``left`` is one the owner chose to keep at its earlier run (for example a
    ranking across licences left out of this round): it may have failed or not run, and is not
    recorded. No recorded step may need it, since that step's run would then rest on a run the
    record does not hold."""

    names = {step.name for step in chain.steps}
    unknown = sorted(set(left) - names)
    if unknown:
        raise ValueError(f"chain {chain.name} has no step {', '.join(unknown)} to leave")
    state = _object(chain.state_path, "chain state") if chain.state_path.is_file() else {}
    steps = state.get("steps") or {}
    runs: dict[str, RunFolder] = {}
    unsealed: list[str] = []
    for step in chain.steps:
        record = steps.get(step.name) if isinstance(steps, dict) else None
        data = cast(dict[str, Any], record) if isinstance(record, dict) else {}
        run_id, root = data.get("run_id"), data.get("runs_root")
        sealed = (
            data.get("state") == "succeeded"
            and bool(run_id)
            and bool(root)
            and run_succeeded(Path(str(root)), str(run_id))
        )
        if step.name in left:
            if sealed:
                raise ValueError(
                    f"step {step.name} sealed its run {run_id}, so it is recorded, not left"
                )
            continue
        if data.get("state") != "succeeded" or not run_id or not root:
            unsealed.append(f"{step.name} is {data.get('state', 'not run')}")
        elif not sealed:
            unsealed.append(f"{step.name}'s run {run_id} is not sealed")
        else:
            runs[step.name] = RunFolder(Path(root), run_id)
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


def record_update(
    record_path: Path, graph_path: Path, deliverables: Path, left: Sequence[str] = ()
) -> dict[str, Any]:
    """Point ``deliverables`` and the graph at the runs of the update ``record_path`` names; the
    steps in ``left`` stay at their earlier runs (:func:`_new_runs`)."""

    record = _object(record_path, "update record")
    if record.get("format") != UPDATE_FORMAT:
        raise ValueError(f"{record_path} is no update record of format {UPDATE_FORMAT}")
    chain = load_chain(Path(record["chain"]))
    runs = _new_runs(chain, left)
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
        replacement[_folder_key(item["run"])] = new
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
    backups = [
        _backup(deliverables, chain.logs / f"{chain.name}.deliverables.before.json"),
        _backup(graph_path, chain.logs / f"{chain.name}.graph.before.json"),
    ]
    document = {
        **document,
        "updated": date.today().isoformat(),
        "deliverables": result["entries"],
    }
    atomic_bytes(deliverables, dump_json(document).encode("utf-8"))
    write_graph(graph_path, _advanced(graph, chain, record, runs))
    return {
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
        if step.workflow == "interpretation.scene" and step.name in runs
    ]
    return [
        *steps,
        f"mining-pipeline site documents {licence}",
        "git publish (the code, when the owner asks)",
    ]
