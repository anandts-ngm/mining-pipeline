"""The ``pipeline`` and ``update`` commands: a licence's run graph, and its update after a change.

``pipeline capture`` writes the graph from chains that have run. ``update`` writes the chain that
reruns what a change reaches and dry-runs it; ``--run`` starts it, and ``--record-deliverables``,
once it has run, points the licence's deliverables and graph at its runs. Neither publishes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Never

import typer

pipeline_app = typer.Typer(
    no_args_is_help=True,
    help="A licence's run graph: every step of its processing once, with its last sealed run.",
)
_LICENCE = typer.Option(
    ...,
    "--licence",
    help="The licence, such as nudengiin-khar: names config/pipelines/<licence>.json and "
    "config/deliverables/<licence>.json, with underscores.",
)


def _echo(value: object) -> None:
    typer.echo(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def _abort(exc: Exception) -> Never:
    typer.echo(f"{type(exc).__name__}: {exc}", err=True)
    raise typer.Exit(2) from exc


@pipeline_app.command("capture")
def pipeline_capture(
    chains: list[Path] = typer.Argument(
        ..., exists=True, dir_okay=False, help="Chain files that have run, earliest first."
    ),
    licence: str = _LICENCE,
    output: Path | None = typer.Option(
        None, "--output", dir_okay=False, help="The graph file; config/pipelines/<licence>.json."
    ),
    merge: bool = typer.Option(
        False, "--merge", help="Add the chains to the graph the file holds, replacing its steps."
    ),
    tag: str | None = typer.Option(
        None,
        "--tag",
        help="The tag the chains gave their run ids, left out of each step's stem; by default "
        "the ending most of a chain's name and stems share.",
    ),
    prefix: str | None = typer.Option(
        None, "--prefix", help="The first part of update chains' names; from the first chain."
    ),
    leave_out: list[str] | None = typer.Option(
        None, "--leave-out", help="A step name or wildcard not to take from the chains; repeated."
    ),
) -> None:
    """Write a licence's run graph from chains that have run: each step once, with the latest
    successful run of its series."""

    from mining_pipeline.engine.chain.run_graph import capture, graph_file, load_graph, write_graph

    name = licence.replace("-", "_")
    target = output or graph_file(name)
    try:
        if target.exists() and not merge:
            raise ValueError(f"{target} exists; add --merge to add the chains to it")
        base = load_graph(target) if merge and target.exists() else None
        graph = capture(
            chains, licence=name, tag=tag, base=base, prefix=prefix, leave_out=leave_out or ()
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        write_graph(target, graph)
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    _echo(
        {
            "graph": str(target),
            "chains": [{"chain": item.name, "tag": item.tag} for item in graph.chains],
            "steps": [
                {"step": step.name, "stem": step.run_id_stem, "run": step.run.run_id}
                for step in graph.steps
            ],
        }
    )


def update(
    licence: str = typer.Argument(
        ..., help="The licence (its graph is config/pipelines/<licence>.json) or a graph file."
    ),
    tag: str = typer.Option(
        ..., "--tag", help="Names the chain and every new run: <stem>-<tag>-r<n>."
    ),
    changed: list[str] | None = typer.Option(
        None,
        "--changed",
        help="What changed, repeated: a step of the graph, a sealed run folder, a chain file "
        "whose steps all sealed their runs, a raw input file or folder, or <new run>=<earlier "
        "run> for a run made from another invocation that replaces the earlier run's series.",
    ),
    reuse: list[str] | None = typer.Option(
        None,
        "--reuse",
        help="A step to keep at its sealed run though a change reaches it; with "
        "--record-deliverables, a step of the chain that failed or did not run, left at its "
        "earlier run.",
    ),
    commit: str = typer.Option(
        "HEAD", "--commit", help="The commit the chain freezes and runs; HEAD by default."
    ),
    unfrozen: bool = typer.Option(
        False, "--unfrozen", help="Run on the repository as it stands instead of a commit."
    ),
    folder: Path | None = typer.Option(
        None, "--chain-folder", file_okay=False, help="Where to write the chain; the graph's."
    ),
    run: bool = typer.Option(False, "--run", help="Start the chain, detached, once written."),
    record_deliverables: bool = typer.Option(
        False,
        "--record-deliverables",
        help="After the chain has run: point the deliverables and the graph at its runs.",
    ),
    deliverables: Path | None = typer.Option(
        None,
        "--deliverables",
        dir_okay=False,
        help="The deliverables record; config/deliverables/<licence>.json.",
    ),
) -> None:
    """Rerun what a change reaches: write the chain beside the licence's others, every input not
    rerun bound to its sealed run, and dry-run it. Nothing is published."""

    from mining_pipeline.engine.chain.chain_file import load_chain, pending_recordings
    from mining_pipeline.engine.chain.code import resolve_commit
    from mining_pipeline.engine.chain.release_set import DELIVERABLES
    from mining_pipeline.engine.chain.run_graph import graph_file, load_graph
    from mining_pipeline.engine.chain.runner import plan_chain, start_chain
    from mining_pipeline.engine.chain.update import (
        chain_path,
        plan_update,
        update_record_path,
        write_update,
    )
    from mining_pipeline.engine.chain.update_record import record_update

    path = graph_file(licence)
    try:
        graph = load_graph(path)
        written = chain_path(graph, tag, folder)
        if record_deliverables:
            if changed or run:
                raise ValueError("record the deliverables alone, once the chain has run")
            target = deliverables or DELIVERABLES / f"{graph.licence}.json"
            _echo(record_update(update_record_path(written), path, target, left=reuse or ()))
            return
        if interrupted := pending_recordings(graph.logs):
            raise ValueError(
                f"the recording {interrupted[0]} was interrupted, so the graph may not hold what "
                "the deliverables do: record its chain again to finish it before planning"
            )
        frozen = None if unfrozen else resolve_commit(graph.repository, commit)
        plan = plan_update(
            graph, changed or [], tag=tag, reuse=reuse or (), commit=frozen, folder=folder
        )
        write_update(plan)
        loaded = load_chain(plan.chain_path)
        report = {
            "chain": str(plan.chain_path),
            "record": str(plan.record_path),
            "steps": plan.affected,
            "reused": plan.reused,
            "dry_run": plan_chain(loaded),
        }
        if run:
            report["started"] = start_chain(loaded)
        name = graph.licence.replace("_", "-")
        report["next"] = [
            *([] if run else [f'mining-pipeline chain run "{plan.chain_path}" --detach']),
            f'mining-pipeline chain status "{plan.chain_path}"',
            f"mining-pipeline update {licence} --tag {tag} --record-deliverables",
            f"then, when the owner asks: mining-pipeline site publish <view run> --licence {name}; "
            f"mining-pipeline site documents {name}; git publish",
        ]
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    _echo(report)
