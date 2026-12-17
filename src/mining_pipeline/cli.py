"""Public entrypoints for scientific exploration, satellite scene intake and run inspection."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Never, cast

import typer

from mining_pipeline.cli_intake import intake_app
from mining_pipeline.cli_pipeline import pipeline_app, update
from mining_pipeline.config import CONFIG_ENV, PIPELINE_WORK_ROOT_ENV
from mining_pipeline.core.datasets.run_artifacts import (
    has_symlink_component,
    require_regular_file_under,
)
from mining_pipeline.core.datasets.value_comparison import (
    DEFAULT_ABSOLUTE_TOLERANCE,
    DEFAULT_RELATIVE_TOLERANCE,
)
from mining_pipeline.engine.phase_registry import PHASE_SPECS
from mining_pipeline.engine.publication.deliverables import verify_delivery
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.pipeline import load_project, run_pipeline

app = typer.Typer(
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    help="Scientific exploration: canonical inputs, sealed runs and their inspection.",
)
_CONFIG = typer.Option(
    None,
    "--config",
    envvar=CONFIG_ENV,
    exists=True,
    dir_okay=False,
    help=f"The licence's configuration (config/areas/<licence>.json), or {CONFIG_ENV}.",
)


def _licence_config(config: Path | None) -> Path:
    """The configuration a command was given: no licence is assumed where none is named."""

    if config is None:
        raise typer.BadParameter(
            f"name the licence's configuration with --config or the {CONFIG_ENV} environment "
            "variable; no licence is assumed",
            param_hint="'--config'",
        )
    return config


def _echo(value: object) -> None:
    typer.echo(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def _abort(exc: Exception) -> Never:
    typer.echo(f"{type(exc).__name__}: {exc}", err=True)
    raise typer.Exit(2) from exc


@app.command("list")
def list_workflows() -> None:
    """List the phase ids that name run folders and the scientific operations under them."""
    from mining_pipeline.engine.phase_registry import scientific_operations

    _echo(
        {
            "phases": [{"id": item.id, "name": item.name} for item in PHASE_SPECS],
            "workflows": [
                {
                    "id": item.id,
                    "name": item.name,
                    "phase_id": item.phase_id,
                    "input_keys": list(item.input_keys),
                    "native_spec_required": item.native_spec,
                }
                for item in scientific_operations()
            ],
        }
    )


@app.command("validate")
def validate(config: Path | None = _CONFIG) -> None:
    """Resolve the registered raw inputs and report missing data without fabricating products.

    An input the raw manifest records as absent from the canonical archive is an acknowledged
    gap: it is reported but does not fail validation. Any other missing registered input does.
    """
    from mining_pipeline.core.datasets.ingest import acknowledged_absent, coverage, load_manifest
    from mining_pipeline.core.datasets.raw_guard import registered_input_index

    try:
        cfg, register = load_project(_licence_config(config))
        index = registered_input_index(cfg.raw_root, register)
        missing = [record.filename for record in register if record.filename not in index]
        documented: set[str] = set()
        manifest_coverage: dict[str, object] | None = None
        if cfg.manifest_path and cfg.manifest_path.exists():
            raw_manifest = load_manifest(cfg.manifest_path)
            documented = acknowledged_absent(raw_manifest)
            checked = coverage(register, raw_manifest, cfg.raw_root)
            manifest_coverage = {
                "entries": len(raw_manifest),
                "present": len(checked.present),
                "missing": len(checked.missing),
                "size_mismatch": [
                    {
                        "filename": name,
                        "manifest_size_bytes": expected,
                        "local_size_bytes": local,
                    }
                    for name, expected, local in checked.size_mismatch
                ],
            }
        unexpected = [name for name in missing if name not in documented]
        _echo(
            {
                "project": cfg.project.name,
                "schema_version": cfg.schema_version,
                "registered_inputs": len(register),
                "resolved_inputs": len(index),
                "missing_registered_inputs": unexpected,
                "acknowledged_absent_inputs": [name for name in missing if name in documented],
                "manifest_coverage": manifest_coverage,
            }
        )
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    if unexpected:
        raise typer.Exit(1)


@app.command("run")
def run(
    config: Path | None = _CONFIG,
    workflow: str = typer.Option(..., "--workflow", help="Registered domain.operation."),
    spec: Path = typer.Option(..., "--spec", exists=True, dir_okay=False),
    run_id: str | None = typer.Option(None, "--run-id"),
    resume: bool = typer.Option(False, "--resume"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Plan and inventory inputs; create no scientific products."
    ),
) -> None:
    """Execute one registered scientific operation through the sealed run lifecycle."""
    try:
        cfg, register = load_project(_licence_config(config))
        manifest = run_pipeline(
            cfg,
            register,
            workflow=workflow,
            spec=spec,
            run_id=run_id,
            resume=resume,
            dry_run=dry_run,
        )
        _echo(
            {
                "run_id": manifest.run_id,
                "manifest": str(cfg.runs_root / manifest.run_id / "run_manifest.json"),
                "selected_phases": manifest.selected_phases,
                "workflow": manifest.workflow,
                "dry_run": manifest.dry_run,
                "warnings": manifest.warnings,
                "phases": [
                    {
                        "id": item.phase_id,
                        "execution": item.execution_status,
                        "evidence": item.evidence_status,
                        "error": item.error,
                    }
                    for item in manifest.phases
                ],
                "error": manifest.error,
            }
        )
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    if manifest.error:
        raise typer.Exit(1)


@app.command("inspect")
def inspect_run(
    run_id: str | None = typer.Argument(None),
    config: Path | None = _CONFIG,
    artifact: str | None = typer.Option(
        None, "--artifact", help="Sealed run-relative artifact path."
    ),
    viewer: Literal["summary", "browser", "native"] = typer.Option("summary", "--viewer"),
    delivery: Path | None = typer.Option(None, "--delivery", exists=True, file_okay=False),
    snapshot: Path | None = typer.Option(None, "--snapshot", dir_okay=False),
) -> None:
    """Verify an exact run or portable delivery and inspect its existing results."""
    try:
        if snapshot is not None and (
            viewer != "native" or artifact is None or delivery is not None
        ):
            raise ValueError("--snapshot requires --viewer native and --artifact")
        if delivery is not None:
            if run_id is not None or artifact is not None or viewer != "summary":
                raise ValueError("--delivery verifies a package and excludes run/viewer selectors")
            _echo(verify_delivery(delivery))
            return
        if run_id is None:
            raise ValueError("inspect requires a run ID or --delivery")
        cfg, _ = load_project(_licence_config(config))
        if snapshot is not None and (
            has_symlink_component(snapshot)
            or any(
                snapshot.resolve().is_relative_to(root.resolve())
                for root in (cfg.raw_root, cfg.runs_root)
            )
        ):
            raise ValueError("snapshot destination overlaps raw or run storage or uses a symlink")
        layout = RunLayout(cfg.runs_root, run_id)
        manifest = load_run_manifest(layout)
        if artifact is None:
            if viewer != "summary":
                raise ValueError("a viewer requires --artifact")
            _echo(manifest.as_dict())
            return
        inventory = {item.path: item for phase in manifest.phases for item in phase.sealed_files}
        if artifact not in inventory:
            raise ValueError("artifact is absent from the verified run seal")
        path = require_regular_file_under(
            layout.run_dir, layout.run_dir / artifact, description="inspection artifact"
        )
        if viewer == "browser":
            if path.suffix.lower() != ".html":
                raise ValueError("browser inspection requires an existing HTML viewer artifact")
            webbrowser.open(path.as_uri())
        elif viewer == "native":
            from mining_pipeline.products.scene_viewer import open_scene

            open_scene(path, snapshot=snapshot)
        else:
            _echo(inventory[artifact].model_dump(mode="json"))
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)


chain_app = typer.Typer(
    no_args_is_help=True,
    help="Run a declared chain of operation runs one at a time, unattended.",
)
app.add_typer(chain_app, name="chain")
_CHAIN = typer.Argument(..., exists=True, dir_okay=False, help="The chain file (JSON).")
_ONLY = typer.Option(
    None,
    "--only",
    help="Run only these steps: names or wildcards, comma-separated or repeated. A step that "
    "is not run stands for its latest successful run.",
)
_FROM = typer.Option(None, "--from", help="Run the steps from this one on.")


@chain_app.command("run")
def chain_run(
    chain: Path = _CHAIN,
    only: list[str] | None = _ONLY,
    start: str | None = _FROM,
    clear_stale_locks: bool = typer.Option(
        False,
        "--clear-stale-locks",
        help="Remove a runs root's lock whose process no longer runs, and note it, instead of "
        "failing the step.",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Freeze the code and show what would run; run nothing."
    ),
    detach: bool = typer.Option(
        False,
        "--detach",
        help="Start the chain in a hidden process that outlives this terminal and return.",
    ),
) -> None:
    """Run the chain's steps one at a time, each a `run` of its own; see the status log."""

    from mining_pipeline.engine.chain.chain_file import load_chain
    from mining_pipeline.engine.chain.runner import plan_chain, run_chain, start_chain

    try:
        loaded = load_chain(chain)
        loaded.select(only or (), start)
        if dry_run:
            _echo(plan_chain(loaded, only=only or (), start=start))
            return
        if detach:
            _echo(
                start_chain(
                    loaded, only=only or (), start=start, clear_stale_locks=clear_stale_locks
                )
            )
            return
        summary = run_chain(
            loaded,
            only=only or (),
            start=start,
            clear_stale_locks=clear_stale_locks,
            echo=lambda line: typer.echo(line, err=True),
        )
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    _echo(summary)
    if summary["failed"] or summary["skipped"]:
        raise typer.Exit(1)


@chain_app.command("status")
def chain_status_command(chain: Path = _CHAIN) -> None:
    """Show each step's latest run id, state, timing and peak memory, and whether the chain runs."""

    from mining_pipeline.engine.chain.chain_file import load_chain
    from mining_pipeline.engine.chain.runner import chain_status

    try:
        _echo(chain_status(load_chain(chain)))
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)


runs_app = typer.Typer(
    no_args_is_help=True,
    help="Find the runs under work roots, their locks, and prune them; list what a changed run "
    "reaches; compare two runs; score deposit-hypotheses runs against a frozen benchmark.",
)
app.add_typer(runs_app, name="runs")
_ROOTS = typer.Argument(
    ..., exists=True, file_okay=False, help="Work roots, or runs roots, to look under."
)
_READERS = typer.Option(
    None,
    "--readers",
    exists=True,
    file_okay=False,
    help="A folder that may hold runs reading the runs under the roots; every runs root in it is "
    "read for readers; repeated. The configured work root (MINING_PIPELINE_WORK_ROOT) is always "
    "one where it is set.",
)


def _dispositions(path: Path | None) -> dict[str, str] | None:
    """The dispositions a file gives, a JSON object of texts; None where no file is given."""

    from mining_pipeline.strict_json import load_json

    if path is None:
        return None
    read = load_json(path, label="dispositions")
    if not isinstance(read, dict) or not all(isinstance(v, str) for v in read.values()):
        raise ValueError("dispositions must be a JSON object of texts")
    return {str(key): str(value) for key, value in read.items()}


def _release_qualifications(runs: list[Path], dispositions: Path | None, refusal: str) -> dict:
    """What the runs a release puts on the site rest on (qualifications.use_qualifications). With
    a dispositions file the release is refused while a limit has no disposition, a run's records
    cannot be read or a disposition names no limit; without one the limits are only listed."""

    from mining_pipeline.engine.storage.run_storage import RunLayout
    from mining_pipeline.engine.workflows.qualifications import use_qualifications

    given = _dispositions(dispositions)
    layouts = [RunLayout(run.absolute().parent, run.name) for run in dict.fromkeys(runs)]
    found = use_qualifications(layouts, given)
    if given is not None:
        problems = [
            *(f"{key} has no disposition" for key in found["outstanding"]),
            *(
                f"{key} names no limit the release rests on"
                for key in found["obsolete_dispositions"]
            ),
            *found["unread"],
        ]
        if problems:
            raise ValueError(f"inherited qualifications, {refusal}: " + "; ".join(problems))
    return found


_RELEASE_DISPOSITIONS = typer.Option(
    None,
    "--dispositions",
    exists=True,
    dir_okay=False,
    help="A JSON object of the owner's disposition of each limit the release rests on, keyed "
    "<run id>/<phase id>; the release is then refused while one has none or one names none. "
    "Without it the limits are listed in the report and refuse nothing.",
)


def _reader_roots(readers: list[Path] | None) -> list[Path]:
    """The reader roots given, and the configured work root, where every licence's runs lie."""

    configured = os.environ.get(PIPELINE_WORK_ROOT_ENV)
    return [*(readers or ()), *([Path(configured).expanduser()] if configured else [])]


@runs_app.command("prune")
def runs_prune(
    roots: list[Path] = _ROOTS,
    keep: list[str] | None = typer.Option(
        None, "--keep", help="A run id or run folder to keep; repeated."
    ),
    chains: list[Path] | None = typer.Option(
        None,
        "--chain",
        exists=True,
        dir_okay=False,
        help="Keep the latest successful run of each step of this chain, and the runs its "
        "steps' configurations and invocations name; repeated.",
    ),
    specs: list[Path] | None = typer.Option(
        None,
        "--specs",
        exists=True,
        help="A configuration or invocation, or a folder of them, whose named runs are kept; "
        "repeated. The current folder's config/ is always read.",
    ),
    delete: bool = typer.Option(
        False, "--delete", help="Delete the runs the plan lists; without it nothing is changed."
    ),
    log: Path | None = typer.Option(
        None, "--log", dir_okay=False, help="The deletion log; beside the first root by default."
    ),
    readers: list[Path] | None = _READERS,
) -> None:
    """List each run under the roots with its size, its seal's state and why it is kept or
    deleted; delete with --delete. Kept are the runs named, the latest of each chain step, those
    the configurations, registers and graphs name, those running, and every run any of them
    read, and every run a run of the roots or the reader roots reads. Nothing is deleted while a
    record the plan reads is missing, unreadable, too large or stale, a folder it lists cannot be
    listed, a licence's register is missing, a run's records cannot be read, the records reach a
    runs root outside the roots and the reader roots, or anything it rests on changed after it
    was listed."""

    from mining_pipeline.engine.chain.chain_file import load_chain
    from mining_pipeline.engine.storage.run_pruning import execute_prune, plan_prune

    try:
        configuration = Path("config").absolute()
        sources = [*(specs or ()), *([configuration] if configuration.is_dir() else [])]
        plan = plan_prune(
            roots,
            keep=keep or (),
            chains=[load_chain(path) for path in chains or ()],
            specifications=sources,
            readers=_reader_roots(readers),
        )
        report: dict[str, object] = {"dry_run": not delete, **plan.as_dict()}
        if delete:
            stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
            log_path = log or plan.roots[0].parent / f"runs_prune_{stamp}.log"
            report["log"] = str(log_path)
            report["deletions"] = execute_prune(plan, log_path)
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    _echo(report)


@runs_app.command("impact")
def runs_impact(
    roots: list[Path] = _ROOTS,
    changed: list[str] = typer.Option(
        ..., "--run", help="A changed run, by run id or run folder; repeated."
    ),
    specs: list[Path] | None = typer.Option(
        None,
        "--specs",
        exists=True,
        help="A configuration, invocation, register or graph, or a folder of them, to read for "
        "what names each reader; repeated. The current folder's config/ is always read.",
    ),
    dispositions: Path | None = typer.Option(
        None,
        "--dispositions",
        exists=True,
        dir_okay=False,
        help="A JSON object of each reader's disposition, keyed by run id or run folder; the "
        "command then fails while a reader has none.",
    ),
    readers: list[Path] | None = _READERS,
) -> None:
    """List every run, in any work root under the roots or reached from them, that reads a
    changed run directly or through others, with the configurations, registers and graphs that
    name it. Read-only: nothing is run, refreshed or deleted."""

    from mining_pipeline.engine.storage.run_impact import plan_impact

    try:
        given = _dispositions(dispositions)
        configuration = Path("config").absolute()
        sources = [*(specs or ()), *([configuration] if configuration.is_dir() else [])]
        report = plan_impact(
            changed,
            roots,
            specifications=sources,
            dispositions=given,
            readers=_reader_roots(readers),
        )
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    _echo(report)
    if report.get("without_disposition") or report.get("dispositions_naming_no_reader"):
        raise typer.Exit(1)


@runs_app.command("locks")
def runs_locks(
    roots: list[Path] = _ROOTS,
    remove_stale: bool = typer.Option(
        False, "--remove-stale", help="Remove each lock whose process no longer runs."
    ),
) -> None:
    """Show the execution lock of each runs root under the roots and whether its process runs."""

    from mining_pipeline.engine.storage.run_inventory import find_runs_roots
    from mining_pipeline.engine.storage.run_storage import (
        read_execution_lock,
        remove_stale_execution_lock,
    )

    locks = []
    try:
        for runs_root in sorted({found for root in roots for found in find_runs_roots(root)}):
            record = read_execution_lock(runs_root)
            if record is None:
                continue
            stale = remove_stale and not record.running
            removed = remove_stale_execution_lock(runs_root) if stale else None
            locks.append(
                {
                    "lock": str(record.path),
                    "run_id": record.run_id,
                    "pid": record.pid,
                    "acquired_at": record.acquired_at.isoformat() if record.acquired_at else None,
                    "state": "running" if record.running else "stale",
                    "description": record.describe(),
                    "removed": removed is not None,
                }
            )
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    _echo({"locks": locks})


@runs_app.command("compare")
def runs_compare(
    new: Path = typer.Argument(..., file_okay=False, help="The run folder judged."),
    old: str = typer.Argument(
        ..., help="The run folder it is judged against, or a run id in the new run's runs root."
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        file_okay=False,
        help="A new or empty folder for comparison.md and comparison.csv; by default "
        "comparisons/<new>_vs_<old>_<UTC time> in the new run's work root.",
    ),
    absolute: float = typer.Option(
        DEFAULT_ABSOLUTE_TOLERANCE,
        "--absolute-tolerance",
        min=0.0,
        help="The difference two values may have.",
    ),
    relative: float = typer.Option(
        DEFAULT_RELATIVE_TOLERANCE,
        "--relative-tolerance",
        min=0.0,
        help="Added to it: this share of the larger of the two values.",
    ),
    other_workflow: bool = typer.Option(
        False, "--other-workflow", help="Compare runs of different operations all the same."
    ),
) -> None:
    """Compare two sealed runs: their settings, inputs, code and software, and every output
    value by value within the tolerance. Exit status 0: the outputs are the same within the
    tolerance; 1: an output differs beyond it, could not be read, or is in one run only; 2: no
    comparison (a run unreadable, unfinished or of another operation, or the output folder in
    use)."""

    from mining_pipeline.core.datasets.value_comparison import Tolerance
    from mining_pipeline.engine.storage import run_comparison

    try:
        comparison = run_comparison.compare_runs(
            new,
            run_comparison.run_path(old, new),
            tolerance=Tolerance(absolute=absolute, relative=relative),
            other_workflow=other_workflow,
        )
        written = run_comparison.write_report(
            comparison, output or run_comparison.default_output(comparison)
        )
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    _echo(run_comparison.report_facts(comparison, written))
    if comparison.status:
        raise typer.Exit(comparison.status)


@runs_app.command("body-lineage")
def runs_body_lineage(
    before: Path = typer.Argument(..., file_okay=False, help="The earlier deposit-hypotheses run."),
    after: Path = typer.Argument(..., file_okay=False, help="The later deposit-hypotheses run."),
    output: Path = typer.Option(
        ...,
        "--out",
        "--output",
        file_okay=False,
        help="A new or empty folder, outside both runs, for body_lineage.csv, .json and .md.",
    ),
    vertical_reference: str | None = typer.Option(
        None,
        "--vertical-reference",
        help="The vertical reference (EGM2008, EGM96) of the elevations of a run that records "
        "none; needs --vertical-basis.",
    ),
    vertical_basis: str | None = typer.Option(
        None,
        "--vertical-basis",
        help="Why that run's elevations are heights on --vertical-reference.",
    ),
) -> None:
    """Match the bodies of two sealed deposit-hypotheses runs by the cells they occupy, within
    each model family, never by id, and write body_lineage.csv, .json and .md. A match is shared
    cells, not the same geological source shown, and it is decision-grade only where both runs'
    elevations are on one recorded or declared vertical reference; otherwise every row is graded
    a diagnostic. Exit status 0: every body holds the same cells in both runs; 1: a body
    contracted, expanded, shifted, split, merged, appeared or went; 2: no lineage (a run
    unreadable, unfinished, of another operation or without body cells, the frames differing, or
    the output folder in use)."""

    from mining_pipeline.engine.storage import run_body_lineage

    try:
        if (vertical_reference is None) != (vertical_basis is None):
            raise ValueError("--vertical-reference and --vertical-basis are given together")
        declared = (
            None
            if vertical_reference is None
            else {"reference": vertical_reference, "basis": vertical_basis}
        )
        report = run_body_lineage.compare(before, after, declared=declared)
        written = run_body_lineage.write_report(report, output)
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    _echo(
        {
            "written": [str(path) for path in written],
            "counts": report.record["counts"],
            "match_grade": report.record["frame"]["match_grade"],
            "changed": report.changed,
        }
    )
    if report.changed:
        raise typer.Exit(1)


@runs_app.command("freeze-benchmark")
def runs_freeze_benchmark(
    declaration: Path = typer.Argument(
        ..., exists=True, dir_okay=False, help="A licence's benchmark declaration."
    ),
    output: Path = typer.Argument(..., dir_okay=False, help="The frozen benchmark, a new file."),
) -> None:
    """Freeze a deposit-hypotheses benchmark from its declared baseline runs: the fixed drilled
    population, each unit's label and its source, the places, the baseline's predictions and
    identities, and the digest of the scorecard's settings."""

    from mining_pipeline.engine.storage import run_scorecard

    try:
        frozen = run_scorecard.freeze(declaration, output)
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    content = frozen["content"]
    _echo(
        {
            "frozen": str(output),
            "content_sha256": frozen["content_sha256"],
            "baseline": {name: item["run_id"] for name, item in content["baseline"].items()},
            "series": len(content["series"]),
            "lineage_warnings": content["lineage_warnings"],
        }
    )


@runs_app.command("scorecard")
def runs_scorecard(
    benchmark: Path = typer.Argument(
        ..., exists=True, dir_okay=False, help="A frozen benchmark (runs freeze-benchmark)."
    ),
    output: Path = typer.Argument(..., file_okay=False, help="A new or empty folder."),
    maps: Path | None = typer.Option(None, "--maps", help="The candidate deposit-maps run."),
    hypotheses: Path | None = typer.Option(
        None, "--hypotheses", help="The candidate deposit-hypotheses run."
    ),
    check: Path | None = typer.Option(
        None, "--check", help="The candidate deposit check made on it."
    ),
) -> None:
    """Score candidate runs against a frozen benchmark and write scorecard.csv, .json and .md.
    Exit status 0: no prediction, label or leading model changed beyond the tolerance (R2); 1:
    something changed, and the scorecard says whether it is better, worse or not measurably
    different; 2: no scorecard (a run unreadable or of another kind, the benchmark changed or
    frozen under other settings, the output folder in use)."""

    from mining_pipeline.engine.storage import run_scorecard

    try:
        result = run_scorecard.score(benchmark, maps=maps, hypotheses=hypotheses, check=check)
        written = run_scorecard.write_scorecard(result, output)
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    _echo({"written": [str(path) for path in written], **result["regression"]})
    if result["regression"]["changed"]:
        raise typer.Exit(1)


site_app = typer.Typer(
    no_args_is_help=True,
    help="Publish sealed runs' 3-D views, one per licence, each licence's documents (its "
    "QGIS project and package PDFs) and area ranking pages to a web site of the server "
    "inventory.",
)
app.add_typer(site_app, name="site")
_SERVERS = typer.Option(
    Path("config/servers/servers.json"),
    "--servers",
    dir_okay=False,
    help="The local server inventory that names the site, its server and its login.",
)
_SITE = typer.Option(
    None, "--site", help="The site's name; needed when the inventory lists several."
)
_LICENCE_HELP = "The licence's path on the site, such as nudengiin-khar."


def _site(servers: Path, site: str | None):
    from mining_pipeline.engine.publication.web_site import SshServer, load_site

    target = load_site(servers, site)
    return target, SshServer(target)


@site_app.command("publish")
def site_publish(
    run: Path = typer.Argument(
        ..., exists=True, file_okay=False, help="The finished run's folder."
    ),
    artifact: str | None = typer.Option(
        None, "--artifact", help="The page's path in the run, when it holds more than one view."
    ),
    licence: str | None = typer.Option(
        None,
        "--licence",
        help=_LICENCE_HELP + " Made from the view's licence name by default; for a ranking "
        "page, its name under /ranking/, made from its title by default.",
    ),
    servers: Path = _SERVERS,
    site: str | None = _SITE,
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Check the run and the site and show the release; copy nothing."
    ),
    skip_check: bool = typer.Option(
        False,
        "--skip-check",
        help="Publish without first opening the view in a headless browser (see site check).",
    ),
    historical: str | None = typer.Option(
        None,
        "--historical-comparison",
        help="Publish a view made from other runs of a design step than the current set the "
        "deliverables hold, as a comparison; says why, and its release records it.",
    ),
    dispositions: Path | None = _RELEASE_DISPOSITIONS,
) -> None:
    """Copy the run's 3-D view to its licence's path on the site, check it and show it.

    The run must be finished with its seals intact, and it may not stand, alone or beside the
    current set the deliverables registers hold, on two runs of one design step (release_set;
    ``--historical-comparison`` publishes it as a comparison, naming why). The view is first
    opened in a headless browser as the site will serve it, and a view that raises an error, has
    no WebGL or draws nothing is refused (``--skip-check`` publishes without that). The
    licence's previous releases stay for rollback; the site's manifest and front page are
    written again. A run with no 3-D view whose page is marked for a shelf of its own (an area
    ranking's) is published on that shelf, at /ranking/<name>/, checked for errors alone. The
    report lists the limits the run rests on, its own and those it inherits (`qualifications`);
    with `--dispositions` a limit without the owner's disposition refuses the release.
    """
    from mining_pipeline.engine.chain.release_set import check_publication
    from mining_pipeline.engine.publication.web_site import publish, sealed_release

    try:
        view, shelf = sealed_release(run, artifact)
        if historical is None:
            check_publication(run, refusal="so it is not published")
        qualifications = _release_qualifications([run], dispositions, "so it is not published")
        target, server = _site(servers, site)
        checked = None if skip_check else _check(view, licence, shelf)
        report = publish(
            view,
            target,
            server,
            licence=licence,
            dry_run=dry_run,
            shelf=shelf,
            historical=historical,
        )
        if checked is not None:
            report["check"] = checked
        report["qualifications"] = qualifications
        _echo(report)
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)


def _site_path(view, licence: str | None, shelf) -> tuple[str, bool]:
    """Where ``view`` is served below the site's root, and whether it is a 3-D view."""

    from mining_pipeline.engine.publication.web_site import VIEWS, licence_path, licence_slug

    name = licence_path(licence) if licence else licence_slug(view.names.get("en", ""))
    return shelf.path(name).strip("/"), shelf == VIEWS


def _check(view, licence: str | None, shelf) -> dict:
    """The browser check of ``view`` at its path on the site; refused where it fails."""

    from mining_pipeline.engine.publication.view_check import check_view

    path, scene = _site_path(view, licence, shelf)
    report = check_view(view, path, scene=scene)
    if not report["checked"]:
        raise ValueError(f"the view was not checked: {report['reason']}; use --skip-check")
    if not report["ok"]:
        problems = report.get("errors") or []
        if scene and not report.get("webgl", True):
            problems.append("no WebGL")
        if scene and not report.get("canvas"):
            problems.append("nothing drawn")
        if not scene and not report.get("text"):
            problems.append("nothing shown")
        raise ValueError("the view fails in a browser: " + "; ".join(map(str, problems))[:2000])
    return report


@site_app.command("check")
def site_check(
    run: Path = typer.Argument(
        ..., exists=True, file_okay=False, help="The finished run's folder."
    ),
    artifact: str | None = typer.Option(
        None, "--artifact", help="The page's path in the run, when it holds more than one view."
    ),
    licence: str | None = typer.Option(
        None,
        "--licence",
        help=_LICENCE_HELP + " Made from the view's licence name by default.",
    ),
    screenshot: Path | None = typer.Option(
        None, "--screenshot", dir_okay=False, help="Also save the opened view as a PNG here."
    ),
) -> None:
    """Open the run's 3-D view in a headless browser, as the site would serve it, and report its
    errors, WebGL, canvas and toolbar; exit 1 where it fails. Nothing is copied to a server."""

    from mining_pipeline.engine.publication.view_check import check_view
    from mining_pipeline.engine.publication.web_site import sealed_release

    try:
        view, shelf = sealed_release(run, artifact)
        path, scene = _site_path(view, licence, shelf)
        report = check_view(view, path, scene=scene, screenshot=screenshot)
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    _echo(report)
    if report["ok"] is not True:
        raise typer.Exit(1)


@site_app.command("preview")
def site_preview(
    view: Path = typer.Argument(
        ...,
        exists=True,
        help="A run's folder, or its scientific folder, holding one 3-D view; or a view's page.",
    ),
    port: int = typer.Option(8765, "--port", help="The port on this machine to serve it at."),
    compile_typescript: bool = typer.Option(
        True,
        "--compile/--no-compile",
        help="Compile the viewer's TypeScript (npm run build) whenever a .ts file changes.",
    ),
) -> None:
    """Serve a 3-D view on this machine with the viewer as the working tree holds it, and draw it
    again on every change to the viewer: its TypeScript, its compiled scripts, the page's
    template, colours, drill-hole style or glossary. The open page then opens again with its
    camera, layers and panel as they were. The view's scene is read once and never changes; the
    run is not touched and nothing is sealed or published. Stop it with Ctrl+C."""

    import tempfile

    from mining_pipeline.engine.publication.view_preview import serve

    def ready(address: str) -> None:
        _echo({"address": address, "view": str(view), "stop": "Ctrl+C"})

    with tempfile.TemporaryDirectory(prefix="mining-pipeline-preview-") as folder:
        try:
            serve(
                view,
                Path(folder),
                port=port,
                compile_typescript=compile_typescript,
                ready=ready,
            )
        except (ValueError, OSError) as exc:
            _abort(exc)


@site_app.command("documents")
def site_documents(
    deliverables: str = typer.Argument(
        ...,
        help="The licence's path on the site, such as nudengiin-khar, whose final deliverables "
        "are config/deliverables/nudengiin_khar.json; or a deliverables file.",
    ),
    licence: str | None = typer.Option(
        None,
        "--licence",
        help=_LICENCE_HELP + " Made from the deliverables file's name by default.",
    ),
    servers: Path = _SERVERS,
    site: str | None = _SITE,
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Check the runs and the site, zip the projects and show the release; copy nothing.",
    ),
    dispositions: Path | None = _RELEASE_DISPOSITIONS,
) -> None:
    """Copy a licence's documents to /documents/<licence>/ on the site, check them, show them.

    The documents are the licence QGIS project (zipped) and the package PDFs of the runs the
    licence's deliverables list, each checked against its run's seal; an entry marked historical
    offers none. The current set they list, beside every other register's, must stand on one run
    of each design step (release_set). The licence's 3-D view must be shown already; its view
    lists them under its Documents button. Earlier documents releases stay for rollback (site
    rollback --documents). The report lists the limits the documents' runs rest on, their own and
    those they inherit (`qualifications`); with `--dispositions` a limit without the owner's
    disposition refuses the release.
    """
    from mining_pipeline.engine.chain.release_set import check_release, registered_products
    from mining_pipeline.engine.publication.site_documents import (
        deliverables_file,
        load_deliverables,
        publish_documents,
        sealed_documents,
    )

    try:
        path = deliverables_file(deliverables)
        own, others = registered_products(path)
        check_release(own, others, refusal="so its documents are not published")
        listed = load_deliverables(path, licence)
        target, server = _site(servers, site)
        with tempfile.TemporaryDirectory(prefix="site-documents-") as workspace:
            documents = sealed_documents(listed, Path(workspace))
            qualifications = _release_qualifications(
                [document.run for document in documents.documents],
                dispositions,
                "so its documents are not published",
            )
            report = publish_documents(documents, target, server, Path(workspace), dry_run=dry_run)
            _echo({**report, "qualifications": qualifications})
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)


@site_app.command("status")
def site_status(
    licence: str | None = typer.Option(None, "--licence", help=_LICENCE_HELP),
    servers: Path = _SERVERS,
    site: str | None = _SITE,
) -> None:
    """Show each licence's view and documents shown, the runs they came from and those kept."""
    from mining_pipeline.engine.publication.web_site import status

    try:
        target, server = _site(servers, site)
        _echo(status(target, server, licence))
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)


@site_app.command("rollback")
def site_rollback(
    licence: str | None = typer.Option(
        None, "--licence", help=_LICENCE_HELP + " Needed when the site holds several."
    ),
    to: str | None = typer.Option(
        None, "--to", help="The release to show; the one before the shown release by default."
    ),
    documents: bool = typer.Option(
        False, "--documents", help="Roll back the licence's documents rather than its 3-D view."
    ),
    ranking: bool = typer.Option(
        False,
        "--ranking",
        help="Roll back a ranking page; --licence then names the page under /ranking/.",
    ),
    servers: Path = _SERVERS,
    site: str | None = _SITE,
) -> None:
    """Show an earlier release of a licence's view, of its documents, or of a ranking page."""
    from mining_pipeline.engine.publication.web_site import DOCUMENTS, RANKINGS, VIEWS, rollback

    try:
        if documents and ranking:
            raise ValueError("--documents and --ranking name different shelves; give one")
        shelf = DOCUMENTS if documents else RANKINGS if ranking else VIEWS
        target, server = _site(servers, site)
        _echo(rollback(target, server, licence, to, shelf=shelf))
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)


@site_app.command("refresh")
def site_refresh(servers: Path = _SERVERS, site: str | None = _SITE) -> None:
    """Write the site's manifest and front page again, after a change of its default licence."""
    from mining_pipeline.engine.publication.web_site import refresh

    try:
        target, server = _site(servers, site)
        _echo(refresh(target, server))
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)


satellite_app = typer.Typer(
    no_args_is_help=True,
    help="Find public satellite scenes over an area and turn downloaded ones into specifications.",
)
app.add_typer(satellite_app, name="satellite")


@satellite_app.command("search")
def satellite_search(
    area: Path = typer.Option(
        ..., "--area", exists=True, help="Area polygons in a vector file with a declared CRS."
    ),
    out: Path = typer.Option(..., "--out", file_okay=False, help="Folder for the search tables."),
    start: datetime | None = typer.Option(None, "--start", formats=["%Y-%m-%d"]),
    end: datetime | None = typer.Option(None, "--end", formats=["%Y-%m-%d"]),
    sensors: list[str] | None = typer.Option(
        None,
        "--sensors",
        help="SENTINEL2, ASTER, ASTER_GED, EMIT, ECOSTRESS or a product key such as AST_L1B; "
        "comma-separated or repeated. Default: all.",
    ),
    max_per_product: int = typer.Option(
        500, "--max-per-product", min=1, max=2000, help="Scenes listed per collection."
    ),
) -> None:
    """Search NASA CMR and Copernicus Data Space, without a login, for scenes over the area.

    Writes Scene_Search.csv, Scene_Search.json and Download_List.txt. Nothing is downloaded.
    """
    from mining_pipeline.core.remote_sensing import catalogue

    try:
        names = [part for value in sensors or () for part in value.split(",")]
        search = catalogue.search_scenes(
            catalogue.read_area(area),
            start=start.date() if start else None,
            end=end.date() if end else None,
            sensors=names,
            max_per_product=max_per_product,
        )
        paths = catalogue.write_search(search, out)
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    counts: dict[str, int] = {}
    for scene in search.scenes:
        label = f"{scene.product} v{scene.version}" if scene.version else scene.product
        counts[label] = counts.get(label, 0) + 1
    _echo(
        {
            "outputs": {name: str(path) for name, path in paths.items()},
            "scenes": counts,
            "incomplete": list(search.incomplete),
            "errors": list(search.errors),
        }
    )
    if search.errors:
        typer.echo("Some catalogue searches failed; their scenes are not listed.", err=True)
        raise typer.Exit(1)


@satellite_app.command("specs")
def satellite_specs(
    area: Path = typer.Option(
        ..., "--area", exists=True, help="Area polygons in a vector file with a declared CRS."
    ),
    folder: Path = typer.Option(
        ..., "--folder", exists=True, file_okay=False, help="Folder of downloaded products."
    ),
    out: Path = typer.Option(..., "--out", file_okay=False, help="Folder for the specifications."),
    project: str = typer.Option(..., "--project"),
    epsg: int = typer.Option(..., "--epsg", help="Projected EPSG code of the project."),
) -> None:
    """Write remote-sensing.process and ASTER geological-mapping specifications for downloads.

    Products are recognised by their provider file names; anything else is listed, not guessed.
    """
    from mining_pipeline.core.remote_sensing.download_specs import build_specs

    try:
        summary = build_specs(area, folder, out, project=project, epsg=epsg)
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    _echo(summary)
    if not (summary["satellite_spec"] or summary["aster_geology_spec"]):
        typer.echo("No supported product was recognised; see the README.", err=True)
        raise typer.Exit(1)


app.add_typer(intake_app, name="intake")
app.add_typer(pipeline_app, name="pipeline")
app.command("update")(update)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            cast(Any, stream).reconfigure(encoding="utf8", errors="replace")
    app()


if __name__ == "__main__":
    main()
