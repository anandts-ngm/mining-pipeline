"""Public entrypoints for scientific exploration, satellite scene intake and verified delivery."""

from __future__ import annotations

import json
import sys
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Never, cast

import typer

from mining_pipeline.core.datasets.run_artifacts import (
    has_symlink_component,
    require_regular_file_under,
)
from mining_pipeline.engine.phase_registry import PHASE_ORDER, PHASE_SPECS
from mining_pipeline.engine.publication.deliverables import export_run, verify_delivery
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.normalization_cli import normalize_data
from mining_pipeline.pipeline import load_project, run_pipeline

app = typer.Typer(
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    help="Scientific exploration: canonical inputs, sealed runs, local delivery.",
)
_CONFIG = typer.Option(
    Path("config/areas/nergui_undur.json"), "--config", exists=True, dir_okay=False
)


def _echo(value: object) -> None:
    typer.echo(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def _abort(exc: Exception) -> Never:
    typer.echo(f"{type(exc).__name__}: {exc}", err=True)
    raise typer.Exit(2) from exc


@app.command("list")
def list_workflows() -> None:
    """List numbered phases and the scientific operations registered under them."""
    from mining_pipeline.engine.phase_registry import scientific_operations

    _echo(
        {
            "phases": [
                {
                    "id": item.id,
                    "name": item.name,
                    "implementation": item.implementation.value,
                    "required_predecessors": sorted(item.required_predecessors),
                    "external_sources": item.external_sources,
                }
                for item in PHASE_SPECS
            ],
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
def validate(config: Path = _CONFIG) -> None:
    """Resolve configured inputs and report missing data without fabricating products.

    An input the raw manifest records as absent from the canonical archive is an acknowledged
    gap: it is reported but does not fail validation. Any other missing registered input does.
    """
    from mining_pipeline.core.datasets.ingest import acknowledged_absent, coverage, load_manifest
    from mining_pipeline.core.datasets.raw_guard import registered_input_index
    from mining_pipeline.engine.input_discovery import phase_input_candidates
    from mining_pipeline.engine.input_snapshot import InputStatus
    from mining_pipeline.engine.phase_registry import build_registry

    try:
        cfg, register = load_project(config)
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
        gaps = []
        for phase in build_registry():
            try:
                candidates = phase_input_candidates(
                    cfg, register, phase, raw_index=index, dry_run=False
                )
                gaps.extend(
                    {
                        "phase_id": phase.id,
                        "path": item.configured_path,
                        "status": item.status.value,
                        "reason": item.reason,
                    }
                    for item in candidates
                    if item.status in {InputStatus.MISSING, InputStatus.FAILED}
                )
            except Exception as exc:
                gaps.append({"phase_id": phase.id, "status": "failed", "reason": str(exc)})
        _echo(
            {
                "project": cfg.project.name,
                "schema_version": cfg.schema_version,
                "registered_inputs": len(register),
                "resolved_inputs": len(index),
                "missing_registered_inputs": unexpected,
                "acknowledged_absent_inputs": [name for name in missing if name in documented],
                "manifest_coverage": manifest_coverage,
                "configured_gaps": gaps,
            }
        )
    except (ValueError, OSError, RuntimeError) as exc:
        _abort(exc)
    if unexpected or any(item["status"] == "failed" for item in gaps):
        raise typer.Exit(1)


app.command("normalize")(normalize_data)


def _input_runs(values: list[str] | None) -> dict[str, str]:
    selectors: dict[str, str] = {}
    for value in values or ():
        phase, separator, run_id = value.partition("=")
        phase = phase.zfill(2)
        if not separator or phase not in PHASE_ORDER or not run_id or phase in selectors:
            raise ValueError("--input-run must be a unique PHASE=RUN_ID binding")
        selectors[phase] = run_id
    return selectors


@app.command("run")
def run(
    config: Path = _CONFIG,
    from_: str | None = typer.Option(None, "--from"),
    to: str | None = typer.Option(None, "--to"),
    only: str | None = typer.Option(None, "--only", help="Comma-separated numbered phases."),
    workflow: str | None = typer.Option(None, "--workflow", help="Registered domain.operation."),
    spec: Path | None = typer.Option(None, "--spec", exists=True, dir_okay=False),
    run_id: str | None = typer.Option(None, "--run-id"),
    resume: bool = typer.Option(False, "--resume"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Plan and inventory inputs; create no scientific products."
    ),
    input_run: list[str] | None = typer.Option(
        None, "--input-run", help="Exact predecessor PHASE=RUN_ID; repeat as needed."
    ),
    authorization: list[Path] | None = typer.Option(
        None,
        "--authorization",
        exists=True,
        dir_okay=False,
        help="Immutable scoped execution-authorization JSON record; repeat as needed.",
    ),
) -> None:
    """Execute a phase selection or one scientific operation using the same sealed lifecycle."""
    try:
        cfg, register = load_project(config)
        manifest = run_pipeline(
            cfg,
            register,
            from_=from_,
            to=to,
            only=only.split(",") if only is not None else None,
            workflow=workflow,
            spec=spec,
            run_id=run_id,
            resume=resume,
            dry_run=dry_run,
            input_phase_runs=_input_runs(input_run),
            authorization_paths=authorization,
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
    config: Path = _CONFIG,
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
        cfg, _ = load_project(config)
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


@app.command("export")
def export(
    run_id: str = typer.Argument(...),
    destination: Path = typer.Option(..., "--destination", file_okay=False),
    config: Path = _CONFIG,
    profile: Path | None = typer.Option(None, "--profile", exists=True, dir_okay=False),
) -> None:
    """Assemble one verified local package and one PDF from sealed scientific results."""
    try:
        cfg, _ = load_project(config)
        path = export_run(cfg, run_id, destination, profile_path=profile)
        _echo(
            {
                "delivery": str(path),
                "manifest": str(path / "manifest.json"),
                "report": str(path / "report.pdf"),
            }
        )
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


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            cast(Any, stream).reconfigure(encoding="utf8", errors="replace")
    app()


if __name__ == "__main__":
    main()
