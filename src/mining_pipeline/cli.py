"""Typer CLI for the Buduunkhad pipeline.

mining_pipeline list                 # show the phase registry
mining_pipeline info                 # show project constants
mining_pipeline validate             # check raw inputs are present
mining_pipeline workflow-catalog     # render the intake/product contract
mining_pipeline run --dry-run        # build the full tree + scaffolding (no data)
mining_pipeline run --from 00 --to 01
mining_pipeline results --run-id ID  # curate declared outputs from one sealed run
mining_pipeline phase00 / phase01 / ... --dry-run   # run a single phase
"""

from __future__ import annotations

import contextlib
import json
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Literal, Never, cast

import typer

from mining_pipeline.config import ProjectConfig, migrate_config_file
from mining_pipeline.core.datasets.code_identity import CodeIdentityError
from mining_pipeline.core.datasets.raw_guard import RawIntegrityError
from mining_pipeline.core.execution_policy import (
    ExecutionMode,
    ExecutionPolicyError,
)
from mining_pipeline.drilling_cli import drilling_app
from mining_pipeline.engine.input_snapshot import InputSnapshotError
from mining_pipeline.engine.phase_registry import PHASE_SPECS
from mining_pipeline.engine.storage.evidence_manifest import (
    EvidenceAuthorityResolver,
    EvidenceExecutionMode,
    EvidenceManifestError,
    EvidenceOrigin,
    EvidenceRole,
    register_pipeline_evidence,
)
from mining_pipeline.engine.storage.run_storage import RunStorageError
from mining_pipeline.engine.storage.storage_maintenance import (
    StorageAudit,
    StorageMaintenanceError,
    TreeUsage,
    apply_storage_gc,
    audit_storage,
    plan_storage_gc,
)
from mining_pipeline.engine.workflows.local_evidence_intake import register_local_evidence
from mining_pipeline.ip_cli import ip_app
from mining_pipeline.normalization_cli import normalize_data
from mining_pipeline.pipeline import (
    MissingRawDataError,
    PathTooLongError,
    SelectionError,
    load_project,
    run_pipeline,
    select_phase_ids,
    validate_raw_inputs,
)
from mining_pipeline.readiness_cli import readiness_app

# Run-start failures that should surface as a clean red message + non-zero exit.
_RUN_ERRORS = (
    MissingRawDataError,
    PathTooLongError,
    RawIntegrityError,
    SelectionError,
    RunStorageError,
    EvidenceManifestError,
    ExecutionPolicyError,
    InputSnapshotError,
    CodeIdentityError,
)
_PHASE_COMMAND_ERRORS = (ValueError,) + _RUN_ERRORS


def _use_utf8_console() -> None:
    """Print filenames as they are, whatever the console's default codepage.

    A Windows console defaults to a legacy codepage - cp1252 here - and Python raises
    UnicodeEncodeError rather than substituting when a name will not fit in it. Exploration data
    is not ASCII: one area's geochemistry ships as ``NU26_XRF_нэгдсэн_үр_дүн20260804.xlsx``, and
    printing a run summary that mentioned it replaced the real error with a codec traceback.
    Errors are replaced rather than raised, because a console that cannot render a glyph is not a
    reason to fail a run that has already done its work.
    """

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            # pragma: no cover - a stream that refuses reconfiguration keeps its own encoding
            with contextlib.suppress(OSError, ValueError):
                reconfigure(encoding="utf-8", errors="replace")


_use_utf8_console()

app = typer.Typer(
    add_completion=False,
    help="Buduunkhad / XV-023222 exploration workflow pipeline (phases 00-99).",
    no_args_is_help=True,
)
app.add_typer(readiness_app, name="readiness")
app.add_typer(ip_app, name="ip")
app.add_typer(drilling_app, name="drilling")
app.command("normalize")(normalize_data)

from mining_pipeline.pxrf_cli import pxrf_app  # noqa: E402

app.add_typer(pxrf_app, name="pxrf")
evidence_app = typer.Typer(
    add_completion=False,
    help="Verify immutable evidence authority selected by manifest identity.",
)
app.add_typer(evidence_app, name="evidence")
config_app = typer.Typer(
    add_completion=False,
    help=(
        "Inspect and migrate project configuration. Machine paths may live in an adjacent "
        "<name>.local.json path-only overlay."
    ),
    no_args_is_help=True,
)
app.add_typer(config_app, name="config")
storage_app = typer.Typer(
    add_completion=False,
    help="Audit pipeline storage and explicitly apply safe cleanup plans.",
    no_args_is_help=True,
)
app.add_typer(storage_app, name="storage")
magnetics_app = typer.Typer(
    add_completion=False,
    help="Process acquired UAV magnetic campaigns and optional inversions.",
    no_args_is_help=True,
)
app.add_typer(magnetics_app, name="magnetics")
interpret_app = typer.Typer(
    add_completion=False,
    help="Interpret a campaign's inversions into drill targets and reports; re-inverts nothing.",
    no_args_is_help=True,
)
app.add_typer(interpret_app, name="interpret")

_CONFIG_OPT = typer.Option(
    "config/areas/buduunkhad.json", "--config", "-c", help="Path to project JSON."
)
_PHASE_IDS = frozenset(spec.id for spec in PHASE_SPECS)


def _echo_manifest(manifest, runs_root: Path) -> None:
    typer.echo(f"\nRun {manifest.run_id}  (dry_run={manifest.dry_run})")
    typer.echo("-" * 72)
    for p in manifest.phases:
        gate = p.gate_status or "-"
        if p.gate_provisional:
            gate = f"{gate} (provisional)"
        line = (
            f"  {p.phase_id}  {p.status:<16} mode={p.execution_mode.value:<18} "
            f"gate={gate:<20} {p.name}"
        )
        typer.echo(line)
        if p.gate_provisional and p.gate_reason:
            typer.echo(f"        · {p.gate_reason}")
        if p.error:
            typer.echo(f"        ! {p.error}")
    for w in manifest.warnings:
        typer.secho(f"  ! warning: {w}", fg="yellow")
    if manifest.stopped_at:
        typer.echo(f"\nStopped at phase {manifest.stopped_at}.")
    typer.echo(f"\nManifest: {runs_root / manifest.run_id / 'run_manifest.json'}")
    typer.echo(f"Log:      {runs_root / manifest.run_id / 'logs' / 'run.log'}")
    if manifest.error:
        typer.secho(f"Run failed: {manifest.error}", fg="red", err=True)
        raise typer.Exit(2)


def _curate_and_upload_results(
    cfg: ProjectConfig,
    *,
    run_id: str,
    upload: bool,
    prefer_complete_chain: bool = True,
):
    from mining_pipeline.engine.publication.results_upload import (
        ResultsUploadError,
        ResultsUploadResult,
        upload_results_view,
    )
    from mining_pipeline.engine.publication.results_view import (
        materialize_results_view,
        select_results_run,
    )

    selected_run_id = (
        select_results_run(cfg.runs_root, preferred_run_id=run_id).run_id
        if prefer_complete_chain
        else run_id
    )

    direct_mirror = cfg.results_mirror_root is not None
    result = materialize_results_view(
        project_name=cfg.project.name,
        storage_path=str(cfg.storage_path),
        raw_root=cfg.raw_root,
        output_root=cfg.output_root,
        runs_root=cfg.runs_root,
        results_root=cfg.results_mirror_root if direct_mirror else cfg.results_root,
        run_id=selected_run_id,
        view_path=str(cfg.storage_path) if direct_mirror else "latest",
        preserved_drone_root=cfg.phase99_drone_results_root,
    )
    protected_roots = (
        cfg.raw_root,
        cfg.output_root,
        cfg.runs_root,
        cfg.evidence_root,
        cfg.results_root,
    ) + ((cfg.phase05_source_root,) if cfg.phase05_source_root is not None else ())
    mirrored = (
        ResultsUploadResult(
            destination=result.root,
            manifest=result.manifest,
            created=result.created,
        )
        if direct_mirror
        else None
    )
    try:
        uploaded = (
            upload_results_view(
                mirrored.destination if mirrored is not None else result.root,
                cfg.results_upload_root,
                protected_roots=protected_roots
                + ((cfg.results_mirror_root,) if cfg.results_mirror_root is not None else ()),
            )
            if upload and cfg.results_upload_root is not None
            else None
        )
    except ResultsUploadError as exc:
        if mirrored is not None:
            raise ResultsUploadError(
                f"local mirror remains verified at {mirrored.destination}; "
                f"Drive delivery failed: {exc}"
            ) from exc
        raise
    return result, mirrored, uploaded


@app.command("list")
def list_phases() -> None:
    """List the registered phases in workflow order."""
    typer.echo("Registered phases (00 -> 99):")
    for spec in PHASE_SPECS:
        built = "BUILD" if spec.mode == "build" else "ORCH "
        status = spec.implementation.value.upper()
        typer.echo(f"  {spec.id}  [{built}]  [{status:<9}]  {spec.name}")


@app.command("info")
def info(config: Path = _CONFIG_OPT) -> None:
    """Show project constants and resolved paths."""
    cfg, register = load_project(config)
    typer.echo(
        f"Project:        {cfg.project.name} ({cfg.project.project_code} / {cfg.project.license_code})"
    )
    typer.echo(f"Config schema:  {cfg.schema_version}")
    typer.echo(f"Project slug:   {cfg.project.storage_slug}")
    if cfg.project_root is not None:
        typer.echo(f"Project root:   {cfg.project_root}")
    typer.echo(f"Target CRS:     {cfg.crs.target_name} ({cfg.crs.target_authority})")
    typer.echo(f"Raw root:       {cfg.raw_root}")
    typer.echo(f"Output root:    {cfg.output_root}")
    typer.echo(f"Runs root:      {cfg.runs_root}")
    typer.echo(f"Evidence root:  {cfg.evidence_root}")
    typer.echo(f"Results root:   {cfg.results_root}")
    if cfg.results_mirror_root is not None:
        typer.echo(f"Local mirror:   {cfg.results_mirror_root / cfg.project.name}")
    if cfg.results_upload_root is not None:
        typer.echo(f"Drive target:   {cfg.results_upload_root / cfg.project.name}")
    typer.echo(f"Register:       {cfg.register_path}  ({len(register)} inputs)")
    typer.echo(f"Buffers (m):    {cfg.boundary.buffers_m}")
    typer.echo(f"Master layers:  {len(cfg.master_gpkg_layers)}")
    implemented = sum(spec.implementation.value == "automated" for spec in PHASE_SPECS)
    typer.echo(f"Phases:         {implemented}/{len(PHASE_SPECS)} implemented")


@app.command("workflow-catalog")
def workflow_catalog(
    config: Path = _CONFIG_OPT,
    output: Path | None = typer.Option(
        None,
        "--output",
        help="Write the generated catalog atomically; omit to print it.",
    ),
    check: Path | None = typer.Option(
        None,
        "--check",
        help="Fail when this saved catalog differs from the current runtime contracts.",
    ),
) -> None:
    """Render the complete configured-intake and phase-product catalog."""

    from mining_pipeline.engine.workflow_catalog import CatalogError, render_catalog

    if output is not None and check is not None:
        typer.secho("Use either --output or --check, not both.", fg="red", err=True)
        raise typer.Exit(2)

    cfg, register = load_project(config)
    repository_root = Path.cwd().resolve()
    try:
        config_reference = config.resolve().relative_to(repository_root).as_posix()
    except ValueError:
        config_reference = config.name
    try:
        rendered = render_catalog(
            cfg,
            register,
            config_reference=config_reference,
        )
    except (CatalogError, OSError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc

    if check is not None:
        try:
            current = check.read_text(encoding="utf-8")
        except OSError as exc:
            typer.secho(str(exc), fg="red", err=True)
            raise typer.Exit(2) from exc
        if current != rendered:
            typer.secho(f"OUTDATED: {check}", fg="red", err=True)
            raise typer.Exit(1)
        typer.secho(f"OK: {check}", fg="green")
        return

    if output is None:
        typer.echo(rendered, nl=False)
        return

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f".{output.name}.tmp")
    try:
        temporary.write_text(rendered, encoding="utf-8")
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    typer.secho(f"Wrote: {output}", fg="green")


@app.command("toolchain")
def toolchain_status() -> None:
    """Show installed, integrated, optional and future workflow tools."""

    from mining_pipeline.core import toolchain

    for item in toolchain.capabilities():
        detail = f" | {item.version}" if item.version else ""
        typer.echo(f"{item.name:<28} {item.status:<20} {item.importance:<22} {item.role}{detail}")


@app.command("drone-previews")
def drone_previews(
    output: Path = typer.Option(
        ..., "--output", help="Directory for the portable preview package."
    ),
    config: Path = _CONFIG_OPT,
) -> None:
    """Build Phase 05 imagery from configured previews without rerunning LiDAR processing."""
    from mining_pipeline.core.remote_sensing import ortho_previews
    from mining_pipeline.core.terrain import drone_survey

    cfg, _ = load_project(config)
    try:
        for path in cfg.phase05_ortho_preview_sources.values():
            drone_survey.validate_source_separation(path, output)
        products = ortho_previews.write_package(
            cfg.phase05_ortho_preview_sources,
            output,
            target_epsg=cfg.target_epsg,
            prefix=cfg.register_prefix,
            compress=cfg.phase05_survey.ortho_compression,
            quality=cfg.phase05_survey.ortho_quality,
        )
    except (drone_survey.Phase05DataError, ValueError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    for path in products:
        typer.echo(str(path))


@app.command("magnetics-trial")
def magnetics_trial(
    config: Path = _CONFIG_OPT,
    source: Path | None = typer.Option(
        None,
        "--source",
        help="Native MagArrow acquisition; defaults to paths.phase10_magnetic_source.",
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        help="Trial deliverable folder; defaults to the configured project work root.",
    ),
    converter: Path | None = typer.Option(
        None,
        "--converter",
        help="Official MagArrowConverter executable; otherwise discovered locally.",
    ),
    reuse_exports: bool = typer.Option(
        True,
        "--reuse-exports/--refresh-exports",
        help="Reuse current official 10/100 Hz exports or regenerate them.",
    ),
) -> None:
    """Build a provisional, non-scoring Phase 10 UAV magnetic trial package."""

    from mining_pipeline.core.magnetics.processing import (
        MagneticProcessingError,
        resolve_registered_support,
    )
    from mining_pipeline.engine.workflows.magnetic_trial import run_magnetic_trial

    try:
        cfg, register = load_project(config)
        source_root = source or cfg.phase10_magnetic_root
        if source_root is None:
            raise MagneticProcessingError("no Phase 10 magnetic source is configured")
        source_root = Path(source_root)
        project_root = cfg.project_root or cfg.output_root
        trial_root = project_root / "trials" / "phase10_magnetics" / source_root.name
        output_dir = output or trial_root / "deliverables"
        boundary, dem_path = resolve_registered_support(cfg, register)
        result = run_magnetic_trial(
            source_root=source_root,
            output_dir=output_dir,
            project_name=cfg.project.name,
            data_prefix=cfg.data_prefix,
            target_epsg=cfg.target_epsg,
            boundary=boundary,
            dem_path=dem_path,
            run_id=f"trial-{source_root.name.replace('.', '')}",
            converter_path=converter,
            export_cache=trial_root / "exports",
            reuse_exports=reuse_exports,
        )
    except (MagneticProcessingError, OSError, ValueError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.secho("Magnetic trial completed.", fg="green")
    typer.echo(f"Deliverables: {result.output_dir}")
    typer.echo(
        f"Production: {result.production_line_count} lines, "
        f"{result.production_observation_count} valid 10 Hz observations"
    )
    typer.echo(f"Crossovers:  {result.crossover_count}")
    typer.echo("Status:      PROVISIONAL_NON_SCORING; 3D inversion NOT READY")
    typer.echo(f"QGIS:        {result.qgis_project}")
    typer.echo(f"QA/QC:       {result.qaqc_workbook}")


@magnetics_app.command("coverage")
def magnetics_coverage(
    campaign: Path = typer.Option(
        ..., "--campaign", help="Existing processed campaign delivery folder."
    ),
    source: Path = typer.Option(
        ..., "--source", help="Acquisition folder to verify against the campaign."
    ),
    output: Path = typer.Option(..., "--output"),
    min_area_m2: float = typer.Option(2500.0, "--min-area-m2", min=0.0),
    min_width_m: float = typer.Option(20.0, "--min-width-m", min=0.0),
):
    """Export verified cumulative flight gaps, red maps and field coordinates."""
    from mining_pipeline.core.magnetics.coverage import execute

    try:
        result = execute(campaign, source, output, min_area_m2=min_area_m2, min_width_m=min_width_m)
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.echo(
        f"{result['field_gap_polygons']} field gaps / {result['airborne_gap_km2']:.2f} km2; {result['source_hashes_verified']} consumed sources hash-verified. Delivery: {output}"
    )


@magnetics_app.command("normalize")
def magnetics_normalize(
    source: list[Path] = typer.Option(
        ..., "--source", help="Acquisition folders; repeat for several."
    ),
    output: Path = typer.Option(
        ..., "--output", help="Normalized dataset manifest and cache folder."
    ),
    cache: Path | None = typer.Option(None, "--cache", help="Existing magnetic conversion cache."),
    converter: Path | None = typer.Option(None, "--converter"),
):
    """Normalize airborne magnetic observations without gridding or inversion."""
    from mining_pipeline.core.magnetics import acquisition
    from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
    from mining_pipeline.core.magnetics.normalization import normalize_campaign

    try:
        inputs = acquisition.discover_campaign(source)
        if not inputs.survey and not inputs.point_survey:
            raise MagneticCampaignError(
                "No airborne observations; ground surveys use the ground campaign workflow."
            )
        cache_root = cache or output / "cache"
        exports = acquisition.build_export_cache(inputs, cache_root, converter_path=converter)
        normalized = normalize_campaign(inputs, exports, cache_root=cache_root / "normalized")
        manifest = normalized.write_manifest(output / "Normalized_Magnetics.json")
    except (OSError, ValueError, MagneticCampaignError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.echo(
        f"{sum(r['new_rows'] for r in normalized.records):,} unique rows from {len(normalized.records)} sources. Manifest: {manifest}"
    )


@magnetics_app.command("process")
def magnetics_process(
    config: Path = _CONFIG_OPT,
    source: list[Path] | None = typer.Option(
        None,
        "--source",
        help="Campaign folder(s); repeat for several. Defaults to paths.phase11_magnetic_source.",
    ),
    output: Path | None = typer.Option(None, "--output"),
    converter: Path | None = typer.Option(None, "--converter"),
    refresh_cache: bool = typer.Option(False, "--refresh-cache"),
    cache_root: Path | None = typer.Option(
        None, "--cache-root", help="Reuse an existing converter cache across survey-area runs."
    ),
    inversion: Literal["auto", "off", "scalar", "both"] = typer.Option("auto", "--inversion"),
    max_inversion_observations: int = typer.Option(
        12_000,
        "--max-inversion-observations",
        min=40,
        help="Maximum evenly indexed observations used in each inversion scope.",
    ),
    inversion_memory_gib: float | None = typer.Option(
        None,
        "--inversion-memory-gib",
        min=0.1,
        help="Memory the dense sensitivity kernel may occupy; larger kernels are not stored. "
        "Default: 60% of the installed physical memory.",
    ),
    inversion_storage: Literal["auto", "ram", "disk", "forward_only"] = typer.Option(
        "auto",
        "--inversion-storage",
        help="Magnetic sensitivity storage. auto preserves the RAM budget selection; disk stores the exact kernel in an owned temporary file.",
    ),
    inversion_disk_directory: Path | None = typer.Option(
        None,
        "--inversion-disk-directory",
        file_okay=False,
        help="Parent for temporary magnetic sensitivity files.",
    ),
    scalar_cg_iterations: int = typer.Option(12, "--scalar-cg-iterations", min=1),
    vector_cg_iterations: int = typer.Option(15, "--vector-cg-iterations", min=1),
    cg_relative_tolerance: float = typer.Option(
        1e-3, "--cg-relative-tolerance", min=1e-12, max=1.0
    ),
    line_search_iterations: int = typer.Option(12, "--line-search-iterations", min=1),
    gradient_tolerance: float | None = typer.Option(None, "--gradient-tolerance", min=1e-12),
    function_tolerance: float | None = typer.Option(None, "--function-tolerance", min=1e-12),
    step_tolerance: float | None = typer.Option(None, "--step-tolerance", min=1e-12),
    inversion_numba_threads: int | None = typer.Option(None, "--inversion-numba-threads", min=1),
    validate_original_response: bool = typer.Option(
        False,
        "--validate-original-response",
        help="Evaluate the fitted model at original receiver positions in bounded batches, including block-average fidelity.",
    ),
    validation_batch_size: int = typer.Option(256, "--validation-batch-size", min=1),
    inversion_depth: float = typer.Option(
        250.0,
        "--inversion-depth",
        min=10.0,
        help="Core inversion depth below topography, in metres.",
    ),
    inversion_selection: Literal["index", "block"] = typer.Option(
        "index",
        "--inversion-selection",
        help="index: every n-th record of the ordered survey; block: mesh-cell block averages.",
    ),
    inversion_noise_floor: float | None = typer.Option(
        None,
        "--inversion-noise-floor",
        min=0.1,
        help="Per-datum noise floor in nT; omit to keep the leave-one-line-out RMSE floor.",
    ),
    inversion_iterations: int = typer.Option(
        40, "--inversion-iterations", min=1, help="Gauss-Newton iterations per inversion stage."
    ),
    inversion_irls_iterations: int = typer.Option(
        10, "--inversion-irls-iterations", min=0, help="Sparse-norm (IRLS) iterations per stage."
    ),
    ground_inversion: bool = typer.Option(
        True,
        "--ground-inversion/--no-ground-inversion",
        help="Invert the walking-magnetometer blocks beside the flown ones, each as its own scope.",
    ),
    ground_sensor_height: float = typer.Option(
        2.0,
        "--ground-sensor-height",
        min=0.5,
        max=5.0,
        help="Height of the walking sensor above ground, m; its elevation is DEM + this.",
    ),
    induced_magnetization: bool = typer.Option(
        False,
        "--induced-magnetization",
        help="Enable RTP only when geology or petrophysics supports the induced-field assumption.",
    ),
    doi: bool = typer.Option(
        False,
        "--doi",
        help=(
            "Estimate depth of investigation: re-run the scalar inversion against a second "
            "reference model and write a doi_index field plus a DOI depth. Doubles scalar cost."
        ),
    ),
    production_speed_min_knots: float | None = typer.Option(
        None,
        "--production-speed-min",
        help=(
            "Slowest ground speed counted as a production line, knots. Below it the aircraft is "
            "turning or holding, not surveying."
        ),
    ),
    output_profile: Literal["essentials", "technical"] = typer.Option(
        "essentials", help="Essential maps and bodies, or all diagnostic display exports."
    ),
    survey_selection: Literal["production_lines", "all_valid"] = typer.Option(
        "production_lines",
        "--survey-selection",
        help="Use production traverses, or all valid georeferenced measurements including short, slow and curved acquisition paths.",
    ),
    minimum_terrain_clearance_m: float | None = typer.Option(
        None,
        "--minimum-clearance",
        help=(
            "With --survey-selection all_valid, drop readings closer to the terrain than this, "
            "metres. This is a quality cutoff, not proof of ground activity. Default 0 disables it."
        ),
    ),
    terrain_clearance_basis: str = typer.Option(
        "",
        "--clearance-basis",
        help="Evidence or explicit assumption supporting a clearance cutoff when height references are unvalidated.",
    ),
    map_support_distance_m: float | None = typer.Option(
        None,
        "--map-support-distance",
        help="Maximum distance in metres to a measurement bin before a merged-map cell is marked inferred.",
    ),
    production_speed_max_knots: float | None = typer.Option(
        None,
        "--production-speed-max",
        help=(
            "Fastest ground speed counted as a production line, knots. Above it the aircraft is "
            "in transit. Platforms differ: set it from the survey's own speed distribution."
        ),
    ),
    line_min_length_m: float | None = typer.Option(
        None,
        "--line-min-length",
        help="Shortest run of straight flight accepted as a line, metres.",
    ),
    line_min_duration_s: float | None = typer.Option(
        None,
        "--line-min-duration",
        help="Shortest run of straight flight accepted as a line, seconds.",
    ),
    line_buffer_m: float | None = typer.Option(
        None,
        "--line-buffer",
        help=(
            "Half-width attributed to a line, metres. Lines within 3.25 times this join into one "
            "inversion block, so it must exceed the survey's line spacing or every line stands "
            "alone and no block has enough lines to invert."
        ),
    ),
    dem: Path | None = typer.Option(
        None,
        "--dem",
        exists=True,
        dir_okay=False,
        help=(
            "Terrain raster to use instead of the registered one. For a survey no DEM covers, "
            "this is how a surface recovered from a draped flight is supplied."
        ),
    ),
    dem_vertical_offset: float | None = typer.Option(
        None,
        "--dem-vertical-offset",
        help="Explicit offset added to DEM elevations to match the observation vertical datum.",
    ),
    vertical_reference_validated: bool = typer.Option(
        False,
        "--vertical-reference-validated",
        help="Confirm that observation elevations, DEM datum, and sensor height are reconciled.",
    ),
    sensor_qaqc_validated: bool = typer.Option(
        False,
        "--sensor-qaqc-validated",
        help="Confirm campaign-wide spike, dropout, motion, temperature, and interference QA/QC.",
    ),
    tune_equivalent_sources: bool = typer.Option(
        False,
        "--tune-equivalent-sources",
        help="Select source depth and damping on held-out lines; assess on separate lines (up to 1500 reduced observations per block).",
    ),
    sensitivity_ensemble: bool = typer.Option(
        False,
        "--sensitivity-ensemble",
        help="Run nine sequential error-scale/regularization scenarios for each inverted scope.",
    ),
) -> None:
    """Process Phase 11 magnetics; explicit inversion modes may remain non-scoring."""

    from mining_pipeline.core.magnetics import (
        CampaignSettings,
        MagneticCampaignError,
        process_campaign,
    )
    from mining_pipeline.core.magnetics.processing import resolve_registered_support
    from mining_pipeline.products import magnetic_atlas

    try:
        cfg, register = load_project(config)
        source_roots = tuple(Path(item) for item in source) if source else ()
        if not source_roots:
            source_roots = cfg.phase11_magnetic_roots
        if not source_roots and cfg.phase10_magnetic_root is not None:
            source_roots = (cfg.phase10_magnetic_root,)
        if not source_roots:
            raise MagneticCampaignError("no Phase 11 magnetic source is configured")
        run_name = "+".join(root.name for root in source_roots)
        project_root = cfg.project_root or cfg.output_root
        work = project_root / "trials" / "phase11_magnetics" / run_name
        boundary, dem_path = resolve_registered_support(cfg, register)
        if dem is not None:
            dem_path = Path(dem)
        result = process_campaign(
            source_root=source_roots,
            output_dir=output or work / "deliverables",
            cache_root=cache_root
            or project_root / "cache" / "magnetics" / cfg.project.storage_slug,
            project_name=cfg.project.name,
            data_prefix=cfg.data_prefix,
            ip_station_options=cfg.ip_survey.station_options(),
            target_epsg=cfg.target_epsg,
            boundary=boundary,
            dem_path=dem_path,
            run_id=f"magnetic-{run_name.replace('.', '')}",
            converter_path=converter,
            refresh_exports=refresh_cache,
            settings=CampaignSettings(
                target_epsg=cfg.target_epsg,
                inversion_mode=inversion,
                survey_selection=survey_selection,
                output_profile=output_profile,
                equivalent_source_parameter_search=tune_equivalent_sources,
                inversion_sensitivity_ensemble=sensitivity_ensemble,
                target_depth_m=inversion_depth,
                max_inversion_observations=max_inversion_observations,
                inversion_sensitivity_memory_gib=inversion_memory_gib,
                inversion_sensitivity_storage=inversion_storage,
                inversion_sensitivity_directory=inversion_disk_directory,
                inversion_scalar_cg_max_iterations=scalar_cg_iterations,
                inversion_vector_cg_max_iterations=vector_cg_iterations,
                inversion_cg_relative_tolerance=cg_relative_tolerance,
                inversion_line_search_max_iterations=line_search_iterations,
                inversion_gradient_tolerance=gradient_tolerance,
                inversion_function_tolerance=function_tolerance,
                inversion_step_tolerance=step_tolerance,
                inversion_numba_threads=inversion_numba_threads,
                inversion_validate_original_response=validate_original_response,
                inversion_validation_batch_size=validation_batch_size,
                dem_vertical_offset_m=dem_vertical_offset,
                dem_vertical_offset_basis=(
                    "explicit command-line offset"
                    if dem_vertical_offset is not None
                    else "unresolved"
                ),
                vertical_reference_validated=vertical_reference_validated,
                sensor_qaqc_validated=sensor_qaqc_validated,
                inversion_observation_selection=inversion_selection,
                inversion_noise_floor_nt=inversion_noise_floor,
                inversion_max_iterations=inversion_iterations,
                inversion_irls_iterations=inversion_irls_iterations,
                invert_ground_survey=ground_inversion,
                ground_sensor_height_m=ground_sensor_height,
                depth_of_investigation=doi,
                # Each falls back to the dataclass default, so an unset flag changes nothing and
                # the defaults stay stated in one place rather than copied into the CLI.
                production_speed_min_knots=(
                    production_speed_min_knots
                    if production_speed_min_knots is not None
                    else CampaignSettings.production_speed_min_knots
                ),
                production_speed_max_knots=(
                    production_speed_max_knots
                    if production_speed_max_knots is not None
                    else CampaignSettings.production_speed_max_knots
                ),
                line_min_length_m=(
                    line_min_length_m
                    if line_min_length_m is not None
                    else CampaignSettings.line_min_length_m
                ),
                line_min_duration_s=(
                    line_min_duration_s
                    if line_min_duration_s is not None
                    else CampaignSettings.line_min_duration_s
                ),
                line_buffer_m=(
                    line_buffer_m if line_buffer_m is not None else CampaignSettings.line_buffer_m
                ),
                minimum_terrain_clearance_m=(
                    minimum_terrain_clearance_m
                    if minimum_terrain_clearance_m is not None
                    else CampaignSettings.minimum_terrain_clearance_m
                ),
                terrain_clearance_basis=terrain_clearance_basis,
                map_support_distance_m=map_support_distance_m,
            ),
            induced_magnetization_supported=induced_magnetization,
            atlas_context=magnetic_atlas.resolve_atlas_context_for_config(cfg, register),
            historical_source_selection=_historical_sources(cfg),
        )
    except (MagneticCampaignError, OSError, ValueError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.secho("Magnetic campaign completed.", fg="green")
    typer.echo(f"Deliverables: {result.output_dir}")
    typer.echo(f"Status:       {result.status.value}")
    typer.echo(f"Stage:        {result.stage.value}")
    typer.echo(f"Lines/points: {result.production_line_count}/{result.observation_count_10hz}")
    typer.echo(f"QGIS:         {result.qgis_project}")


def _ground_coverage_frames(campaign_dir: Path, prefix: str):
    """``(coverage, lines)`` for the walking survey, read back from a finished campaign folder.

    Returns ``(None, None)`` for an airborne-only campaign, which the scene overlay treats as
    nothing to draw.
    """

    import geopandas as gpd

    gpkg = campaign_dir / f"{prefix}_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    if not gpkg.is_file():
        return None, None
    frames = []
    for layer in ("ground_magnetic_coverage", "ground_magnetic_lines"):
        try:
            frames.append(gpd.read_file(gpkg, layer=layer))
        except Exception:  # noqa: BLE001 - an airborne-only campaign has neither layer
            frames.append(None)
    return frames[0], frames[1]


def _historical_sources(cfg):
    from mining_pipeline.core.drilling.historical_workings import configured_historical_sources

    return configured_historical_sources(cfg)


@magnetics_app.command("refresh-inversions")
def magnetics_refresh_inversions(
    campaign: Path = typer.Option(..., exists=True, file_okay=False),
    dem: Path = typer.Option(..., exists=True, dir_okay=False),
    previous: Path | None = typer.Option(None, exists=True, file_okay=False),
    max_observations: int = typer.Option(4000, min=40),
) -> None:
    """Invert a processed campaign, reusing scopes whose numerical inputs and settings match."""
    from mining_pipeline.engine.workflows.magnetic_refresh import refresh

    refresh(campaign, previous=previous, dem=dem, maximum_observations=max_observations)


@magnetics_app.command("atlas")
def magnetics_atlas(
    config: Path = _CONFIG_OPT,
    deliverables: Path = typer.Option(
        ...,
        "--deliverables",
        exists=True,
        file_okay=False,
        help="A Phase 11 magnetic campaign deliverables folder written by `magnetics process`.",
    ),
) -> None:
    """Pick anomalies and write the PDF anomaly atlas for an existing campaign folder."""

    from mining_pipeline.core.magnetics import MagneticCampaignError
    from mining_pipeline.core.magnetics.processing import resolve_registered_support
    from mining_pipeline.products import magnetic_atlas

    try:
        cfg, register = load_project(config)
        boundary, dem_path = resolve_registered_support(cfg, register)
        outputs = magnetic_atlas.build_atlas_from_deliverables(
            deliverables,
            boundary=boundary,
            epsg=cfg.target_epsg,
            project_name=cfg.project.name,
            context=magnetic_atlas.resolve_atlas_context_for_config(cfg, register),
            dem_path=dem_path,
        )
    except (MagneticCampaignError, OSError, ValueError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.secho("Anomaly atlas written.", fg="green")
    for path in outputs:
        typer.echo(str(path))


@magnetics_app.command("translate")
def magnetics_translate(
    deliverables: Path = typer.Option(
        ...,
        "--deliverables",
        exists=True,
        file_okay=False,
        help="A Phase 11 magnetic campaign deliverables folder.",
    ),
    language: str = typer.Option(
        "mn", "--language", help="Language to write, by its glossary in config/glossary_<lang>.csv."
    ),
    glossary: Path | None = typer.Option(
        None, "--glossary", exists=True, dir_okay=False, help="An alternative glossary CSV."
    ),
) -> None:
    """Write Mongolian copies of the QGIS project and the 3-D view beside the English ones.

    The wording comes from ``config/glossary_mn.csv``, which is meant to be corrected by whoever
    reads the products: fix a term there and run this again. The English originals stay put, so
    the provenance chain and every file name they carry are unchanged.
    """

    from mining_pipeline.core.magnetics import MagneticCampaignError
    from mining_pipeline.products import translations

    try:
        manifest = sorted(Path(deliverables).glob("*_Phase11_Magnetic_Campaign_Manifest_v01.json"))
        if not manifest:
            raise MagneticCampaignError(
                f"no Phase 11 campaign manifest under {deliverables}; nothing to translate"
            )
        prefix = manifest[0].name.removesuffix("_Phase11_Magnetic_Campaign_Manifest_v01.json")
        written = translations.translate_deliverables(
            Path(deliverables), prefix, language=language, glossary_file=glossary
        )
    except (MagneticCampaignError, FileNotFoundError, OSError, ValueError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    if not written:
        typer.secho("nothing to translate: no QGIS project and no 3-D scene", fg="yellow")
        raise typer.Exit(1)
    typer.secho(f"{len(written)} file(s) written in {language}.", fg="green")
    for path in written:
        typer.echo(str(path))


@magnetics_app.command("project")
def magnetics_project(
    config: Path = _CONFIG_OPT,
    output_profile: Literal["essentials", "technical"] = typer.Option("essentials"),
    deliverables: Path = typer.Option(
        ...,
        "--deliverables",
        exists=True,
        file_okay=False,
        help="A Phase 11 magnetic campaign deliverables folder written by `magnetics process`.",
    ),
    link_external_context: bool = typer.Option(
        True,
        "--link-external-context/--portable",
        help="Link registered terrain/imagery, or keep the project self-contained.",
    ),
) -> None:
    """Rebuild the QGIS project for a finished campaign folder, imagery and terrain included.

    ``magnetics bodies`` does this as well, but only where an inversion ran. A ground-only
    campaign has no inversion and still wants its registered context and 3D terrain.
    """

    from mining_pipeline.core.magnetics import MagneticCampaignError
    from mining_pipeline.core.magnetics.processing import resolve_registered_support
    from mining_pipeline.products import magnetic_atlas
    from mining_pipeline.products import magnetics as magnetic_products

    try:
        cfg, register = load_project(config)
        _boundary, dem_path = resolve_registered_support(cfg, register)
        project = magnetic_products.rebuild_qgis_from_deliverables(
            deliverables,
            project_name=cfg.project.name,
            epsg=cfg.target_epsg,
            output_profile=output_profile,
            dem_path=dem_path if link_external_context else None,
            context=magnetic_atlas.resolve_atlas_context_for_config(cfg, register)
            if link_external_context
            else None,
        )
    except (MagneticCampaignError, OSError, ValueError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.secho("QGIS project rebuilt.", fg="green")
    typer.echo(str(project))


@magnetics_app.command("bodies")
def magnetics_bodies(
    config: Path = _CONFIG_OPT,
    deliverables: Path = typer.Option(
        ...,
        "--deliverables",
        exists=True,
        file_okay=False,
        help="A Phase 11 magnetic campaign deliverables folder that holds an inversion/ tree.",
    ),
) -> None:
    """Extract smooth 3-D bodies from saved inversion models; refresh scene, atlas and QGIS project."""

    from mining_pipeline.core import ip_survey
    from mining_pipeline.core.interpretation import delivered_vectors
    from mining_pipeline.core.magnetics import MagneticCampaignError, bodies, ground
    from mining_pipeline.core.magnetics.processing import resolve_registered_support
    from mining_pipeline.products import magnetic_atlas, magnetic_followup
    from mining_pipeline.products import magnetics as magnetic_products

    try:
        cfg, register = load_project(config)
        boundary, dem_path = resolve_registered_support(cfg, register)
        inversion_dir = Path(deliverables) / "inversion"
        if not inversion_dir.is_dir():
            raise MagneticCampaignError(f"no inversion folder under {deliverables}")
        context = magnetic_atlas.resolve_atlas_context_for_config(cfg, register)
        terrain = bodies.terrain_sampler(
            dem_path,
            epsg=cfg.target_epsg,
            fallback_elevation=float("nan"),
            vertical_offset_m=bodies.campaign_dem_vertical_offset(Path(deliverables)),
        )
        outputs = list(
            bodies.bodies_from_models(inversion_dir, epsg=cfg.target_epsg, terrain_of=terrain)
        )
        records = bodies.load_bodies(inversion_dir)
        if records:
            manifest = sorted(
                Path(deliverables).glob("*_Phase11_Magnetic_Campaign_Manifest_v01.json")
            )
            prefix = (
                manifest[0].name.removesuffix("_Phase11_Magnetic_Campaign_Manifest_v01.json")
                if manifest
                else cfg.data_prefix
            )
            residual = magnetic_atlas.residual_raster(Path(deliverables), prefix)
            surface_rgb = surface_extent = None
            surface_name = "Residual magnetic field"
            extra_drapes: list = []
            if residual is not None:
                surface_rgb, surface_extent = magnetic_atlas.raster_drape(residual)
                surface_name = magnetic_atlas.field_drape_name(residual)
                # When the merged field leads, keep the UAV-only field beside it for comparison.
                airborne = Path(deliverables) / f"{prefix}_Phase11_Magnetic_residual_tmi_v01.tif"
                walked = (
                    Path(deliverables) / f"{prefix}_Phase11_Ground_Magnetic_residual_tmi_v01.tif"
                )
                # The walking survey gets a drape of its own beside the UAV one: inside the merged
                # model its contrast is set by the far larger flown area, so it cannot be read
                # there on its own.
                for field in (airborne, walked):
                    if field.is_file() and field != residual:
                        rgba, extent = magnetic_atlas.raster_drape(field)
                        extra_drapes.append((magnetic_atlas.field_drape_name(field), rgba, extent))
            # Interpretation delivered beside the survey (a digitised anomaly map, mapped
            # bodies) is copied into the folder and drawn on the ground in the scene.
            delivered = (
                delivered_vectors.build_delivered_vector_support(
                    cfg.phase11_magnetic_roots,
                    Path(deliverables),
                    data_prefix=prefix,
                    target_epsg=cfg.target_epsg,
                )
                if cfg.phase11_magnetic_roots
                else delivered_vectors.load_delivered_vectors(Path(deliverables), prefix)
            )
            if delivered is not None:
                outputs.extend(delivered.outputs)
            from mining_pipeline.core.drilling import historical_workings
            from mining_pipeline.core.geology import geological_model

            selection = _historical_sources(cfg)
            historical_roots = sorted({*cfg.phase11_magnetic_roots, *selection.roots})
            historical = (
                historical_workings.build_historical_workings(
                    historical_roots,
                    Path(deliverables),
                    data_prefix=prefix,
                    target_epsg=cfg.target_epsg,
                    extent_xy=surface_extent,
                    terrain_of=bodies.terrain_sampler(
                        dem_path,
                        epsg=cfg.target_epsg,
                        fallback_elevation=bodies.surface_elevation_for(records),
                        vertical_offset_m=bodies.campaign_dem_vertical_offset(Path(deliverables)),
                    ),
                    registered_sources=selection.records,
                    source_diagnostics=selection.diagnostics,
                )
                if historical_roots or selection.records or selection.diagnostics
                else historical_workings.load_historical_workings(Path(deliverables), prefix)
            )
            if historical is not None:
                outputs.extend(historical.outputs)
            drapes = (
                *extra_drapes,
                *(
                    magnetic_atlas.context_drapes(context, surface_extent, epsg=cfg.target_epsg)
                    if surface_extent is not None and not context.is_empty
                    else ()
                ),
                *magnetic_atlas.historical_map_drapes(
                    historical, surface_extent, epsg=cfg.target_epsg
                ),
            )
            # The proposal (and the atlas and project that carry it) is re-derived before the
            # scene, so the scene shows the proposed holes that rest on these bodies.
            if magnetic_followup.proposal_path(Path(deliverables), prefix).is_file():
                # A proposal already rests on these bodies; re-derive it so the chain stays in
                # order (bodies, then proposal, then the atlas and project that carry both).
                _proposal, refreshed = magnetic_followup.run_followup(
                    Path(deliverables),
                    boundary=boundary,
                    epsg=cfg.target_epsg,
                    project_name=cfg.project.name,
                    dem_path=dem_path,
                    context=context,
                    source_root=cfg.phase11_magnetic_roots or None,
                    ip_station_options=cfg.ip_survey.station_options(),
                    historical_source_selection=selection,
                )
                outputs.extend(refreshed)
            else:
                outputs.extend(
                    magnetic_atlas.build_atlas_from_deliverables(
                        deliverables,
                        boundary=boundary,
                        epsg=cfg.target_epsg,
                        project_name=cfg.project.name,
                        context=context,
                        dem_path=dem_path,
                    )
                )
                # The project must list the body surfaces so QGIS's 3D map shows them by default.
                outputs.append(
                    magnetic_products.rebuild_qgis_from_deliverables(
                        deliverables,
                        project_name=cfg.project.name,
                        epsg=cfg.target_epsg,
                        dem_path=dem_path,
                        context=context,
                    )
                )
            proposal = magnetic_followup.load_proposal(Path(deliverables), prefix)
            walked_coverage, walked_lines = _ground_coverage_frames(Path(deliverables), prefix)
            outputs.append(
                bodies.write_scene_html(
                    Path(deliverables),
                    prefix,
                    project_name=cfg.project.name,
                    run_id=prefix,
                    epsg=cfg.target_epsg,
                    bodies=records,
                    surface_rgb=surface_rgb,
                    surface_extent=surface_extent,
                    surface_elevation_m=bodies.surface_elevation_for(records),
                    boundary=boundary.to_crs(epsg=cfg.target_epsg),
                    status="PROVISIONAL_NON_SCORING",
                    context_drapes=drapes,
                    surface_name=surface_name,
                    overlays=[
                        *ip_survey.scene_overlays(
                            ip_survey.load_ip_support(Path(deliverables), prefix),
                            *ip_survey.inversion_coverage(Path(deliverables), prefix),
                            bounds=surface_extent,
                        ),
                        *ground.scene_overlays(walked_coverage, walked_lines, surface_extent),
                        *delivered_vectors.scene_overlays(delivered, bounds=surface_extent),
                        *historical_workings.scene_overlays(historical, surface_extent),
                    ],
                    drillholes=[
                        *historical_workings.scene_drillholes(historical, surface_extent),
                        *bodies.scene_proposed_holes(
                            proposal.collars if proposal is not None else None
                        ),
                    ],
                    geology=geological_model.scene_meshes(
                        geological_model.load_geological_model(Path(deliverables), prefix)
                    ),
                    terrain_of=terrain,
                    blocks=bodies.campaign_block_summaries(Path(deliverables), prefix),
                )
            )
    except (MagneticCampaignError, OSError, ValueError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.secho(f"{len(records)} body surface(s) written.", fg="green")
    for path in outputs:
        typer.echo(str(path))


@magnetics_app.command("ip")
def magnetics_ip(
    config: Path = _CONFIG_OPT,
    deliverables: Path = typer.Option(
        ...,
        "--deliverables",
        exists=True,
        file_okay=False,
        help="A Phase 11 campaign folder written by `magnetics process`; IP products go beside it.",
    ),
    source: list[Path] | None = typer.Option(
        None,
        "--source",
        help="Folder(s) holding the delivered IP lines; defaults to paths.phase11_ip_source.",
    ),
    sections: bool = typer.Option(
        True, "--sections/--no-sections", help="Re-invert every line in 2.5-D (per-line sections)."
    ),
    three_d: bool = typer.Option(
        True, "--3d/--no-3d", help="Invert acquired arrays jointly in 3-D on one octree."
    ),
    doi: bool = typer.Option(
        True,
        "--doi/--no-doi",
        help="Separate DC and conditional IP reference-model comparisons.",
    ),
    sparse_ip: bool = typer.Option(
        False, "--sparse-ip", help="Also fit a compact (sparse-norm, IRLS) 3-D chargeability model."
    ),
    line: list[str] | None = typer.Option(
        None, "--line", help="Restrict both inversion modes to these line ids (repeatable)."
    ),
    max_iterations: int = typer.Option(40, "--max-iterations", min=1),
    sensitivity_mode: Literal["dense", "bounded"] = typer.Option(
        "dense", "--sensitivity-mode", help="3-D Jacobian in RAM, or exact disk-backed row blocks."
    ),
    sensitivity_batch_rows: int = typer.Option(64, "--sensitivity-batch-rows", min=1),
    sensitivity_directory: Path | None = typer.Option(
        None, "--sensitivity-directory", exists=True, file_okay=False
    ),
    cell_fraction: float = typer.Option(
        0.5,
        "--cell-fraction",
        min=0.25,
        max=2.0,
        help="3-D core cell as a fraction of the electrode spacing; 1.0 quarters the memory of 0.5.",
    ),
    padding_m: float = typer.Option(1500.0, "--padding", min=200.0, help="3-D mesh padding, m."),
    output_profile: Literal["essentials", "technical"] = typer.Option("essentials"),
) -> None:
    """Invert the delivered IP lines: 2.5-D per line, and jointly in 3-D, into the campaign folder.

    Afterwards run `magnetics bodies --deliverables <folder>` so the scene, the QGIS project and
    the atlas carry the new bodies.
    """

    from mining_pipeline.core.ip.campaign import process
    from mining_pipeline.core.ip.contracts import InversionSettings, Settings3D
    from mining_pipeline.products.ip import write_delivery

    try:
        cfg, register = load_project(config)
        roots = tuple(source) if source else cfg.phase11_ip_roots
        result = process(
            roots,
            deliverables,
            cfg=cfg,
            register=register,
            section_settings=InversionSettings(
                doi=doi, sparse_ip=sparse_ip, max_iterations=max_iterations, padding_m=padding_m
            )
            if sections
            else None,
            volume_settings=Settings3D(
                doi=doi,
                sparse_ip=sparse_ip,
                max_iterations=max_iterations,
                cell_fraction=cell_fraction,
                padding_m=padding_m,
                sensitivity_mode=sensitivity_mode,
                sensitivity_batch_rows=sensitivity_batch_rows,
                sensitivity_directory=str(sensitivity_directory)
                if sensitivity_directory is not None
                else None,
            )
            if three_d
            else None,
            line_ids=tuple(line) if line else None,
        )
        products = write_delivery(
            deliverables,
            prefix=cfg.data_prefix,
            project_name=cfg.project.name,
            epsg=cfg.target_epsg,
            support=result.support,
            sections=result.sections,
            volume=result.volume,
            output_profile=output_profile,
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.echo(json.dumps(result.fit_status, indent=2))
    for path in (*result.outputs, *products):
        typer.echo(str(path))


@magnetics_app.command("followup")
def magnetics_followup(
    config: Path = _CONFIG_OPT,
    deliverables: Path = typer.Option(
        ...,
        "--deliverables",
        exists=True,
        file_okay=False,
        help="A Phase 11 magnetic campaign deliverables folder with anomaly picks (and bodies).",
    ),
    max_holes: int = typer.Option(
        4, "--max-holes", min=1, max=12, help="Cap on proposed scout holes, largest cores first."
    ),
    dip: float = typer.Option(
        -60.0, "--dip", min=-90.0, max=-30.0, help="Planned hole dip in degrees (negative down)."
    ),
) -> None:
    """Propose trenches and scout holes from the magnetics alone; refresh the atlas and project.

    The last step of the magnetics chain, the same one Phase 11 runs after a campaign. Every
    feature is stamped MAGNETICS_ONLY and PENDING: there is no Phase 10 decided target behind
    it, only the residual field and the inversion. It is a review proposal, not a plan.
    """

    from mining_pipeline.core.magnetics import MagneticCampaignError
    from mining_pipeline.core.magnetics.processing import resolve_registered_support
    from mining_pipeline.products import magnetic_atlas, magnetic_followup

    try:
        cfg, register = load_project(config)
        boundary, dem_path = resolve_registered_support(cfg, register)
        cell = magnetic_followup.base_cell_m(Path(deliverables))
        defaults = magnetic_followup.ProposalSettings()
        settings = magnetic_followup.ProposalSettings(
            surface_tolerance_m=cell or defaults.surface_tolerance_m,
            dip_deg=dip,
            max_holes=max_holes,
        )
        proposal, outputs = magnetic_followup.run_followup(
            Path(deliverables),
            boundary=boundary,
            epsg=cfg.target_epsg,
            project_name=cfg.project.name,
            dem_path=dem_path,
            context=magnetic_atlas.resolve_atlas_context_for_config(cfg, register),
            settings=settings,
            source_root=cfg.phase11_magnetic_roots or None,
            ip_station_options=cfg.ip_survey.station_options(),
            historical_source_selection=_historical_sources(cfg),
        )
    except (MagneticCampaignError, OSError, ValueError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    summary = proposal.summary()
    typer.secho(
        f"{summary['trenches']} trench(es), {summary['trench_metres']:.0f} m; "
        f"{summary['scout_holes']} scout hole(s), {summary['drill_metres']:.0f} m - "
        "MAGNETICS ONLY, for review.",
        fg="green",
    )
    for note in summary.get("notes", ()):
        typer.echo(f"  note: {note}")
    for path in outputs:
        typer.echo(str(path))


_DELIVERABLES_OPT = typer.Option(
    None,
    "--deliverables",
    exists=True,
    file_okay=False,
    help=(
        "A Phase 11 campaign folder written by `magnetics process`. Defaults to "
        "paths.phase11_magnetic_deliverables."
    ),
)


def _campaign_folder(cfg, deliverables: Path | None) -> Path:
    folder = deliverables or cfg.phase11_magnetic_deliverables_root
    if folder is None:
        raise ValueError(
            "no campaign folder: pass --deliverables or set paths.phase11_magnetic_deliverables"
        )
    return folder


@interpret_app.command("target-table")
def interpret_target_table(
    config: Path = _CONFIG_OPT,
    deliverables: Path | None = _DELIVERABLES_OPT,
    output: Path | None = typer.Option(
        None, "--output", help="Defaults to <interpretation root>/target_geometry."
    ),
    block: list[str] | None = typer.Option(
        None, "--block", help="Inverted block to read (repeatable); defaults to every one found."
    ),
) -> None:
    """Interpret the inversions into 3-D bodies, IP zones and their overlaps."""

    from mining_pipeline.core.interpretation import write_target_table

    try:
        cfg, _register = load_project(config)
        result = write_target_table(
            _campaign_folder(cfg, deliverables),
            output or cfg.interpretation_root / "target_geometry",
            data_prefix=cfg.data_prefix,
            epsg=cfg.target_epsg,
            blocks=tuple(block) if block else None,
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.secho(
        f"{result.bodies} 3-D bodies, {result.zones} IP zones, {result.overlaps} overlaps "
        f"from blocks {', '.join(result.blocks)}.",
        fg="green",
    )
    typer.echo(str(result.document))


@interpret_app.command("target-reports")
def interpret_target_reports(
    config: Path = _CONFIG_OPT,
    deliverables: Path | None = _DELIVERABLES_OPT,
    geometry: Path | None = typer.Option(
        None,
        "--geometry",
        exists=True,
        dir_okay=False,
        help="The target-geometry JSON `interpret target-table` wrote; defaults to its location.",
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Defaults to <interpretation root>/target_reports."
    ),
) -> None:
    """Render the licence drill-target report and one per area from the target table."""

    from mining_pipeline.engine.workflows.target_reports import AreaFacts, write_target_reports

    try:
        cfg, _register = load_project(config)
        if cfg.target_reports is None:
            raise ValueError(
                "the project declares no target_reports section, so bodies cannot be filed "
                "under areas"
            )
        declared = cfg.target_reports
        root = cfg.project_root or cfg.output_root
        facts = AreaFacts(
            areas=tuple(tuple(pair) for pair in declared.areas),
            block_area=dict(declared.block_area),
            line_area=dict(declared.line_area),
            coverage_area=dict(declared.coverage_area),
            own_campaigns={
                slug: (path if path.is_absolute() else root / path)
                for slug, path in declared.own_campaigns.items()
            },
            pick_tolerance_m=declared.pick_tolerance_m,
        )
        document = geometry or (
            cfg.interpretation_root / "target_geometry" / f"{cfg.data_prefix}_Target_Geometry.json"
        )
        result = write_target_reports(
            document,
            _campaign_folder(cfg, deliverables),
            output or cfg.interpretation_root / "target_reports",
            facts=facts,
            data_prefix=cfg.data_prefix,
            project_title=f"{cfg.project.project_code} {cfg.project.name}",
            licence_name=cfg.project.name,
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.secho(
        f"Licence report: {result.bodies} bodies, {result.zones} zones, {result.overlaps} "
        f"overlaps, {result.picks} picks; {len(result.per_area)} area report(s).",
        fg="green",
    )
    typer.echo(str(result.licence))
    for path in result.per_area.values():
        typer.echo(str(path))


def _ip_method_context(campaign: Path, cfg) -> dict[str, str]:
    """What the 3-D IP heading adds: the lines that were inverted together on one octree."""

    from mining_pipeline.core import ip_survey

    _two_d, three_d = ip_survey.inversion_coverage(campaign, cfg.data_prefix)
    if not three_d:
        return {}
    return {"IP3D": "one octree over " + ", ".join(sorted(three_d))}


def _ip_body_lines(campaign: Path, cfg, table: dict) -> dict[str, str]:
    """Per 3-D IP body, the line it stands on: where a 2.5-D zone agrees, else how far the
    nearest measured line is.

    Between lines a joint inversion is regularisation, so a body's distance from the nearest
    reading is what says how much of it was measured.
    """

    import geopandas as gpd

    from mining_pipeline.core import ip_survey

    package = campaign / f"{cfg.data_prefix}{ip_survey.IP_SUPPORT_SUFFIX}.gpkg"
    if not package.is_file():
        return {}
    try:
        lines = gpd.read_file(package, layer=ip_survey.LINE_LAYER)
    except (OSError, ValueError):
        return {}
    # A body a couple of electrode spacings off a line still sits inside that line's own
    # sensitivity; only further out is the model purely regularisation. The spacing comes from
    # the survey, so the judgement is the array's, not a round number of ours.
    reach = 150.0
    metadata = campaign / "inversion" / "IP_3D" / "IP_3D_Inversion_Metadata_v01.json"
    if metadata.is_file():
        try:
            spacing = json.loads(metadata.read_text(encoding="utf-8")).get("electrode_spacing_m")
        except (OSError, ValueError):
            spacing = None
        if isinstance(spacing, int | float) and spacing > 0:
            reach = 3.0 * float(spacing)
    agreeing: dict[str, set[str]] = {}
    for item in table.get("overlaps", ()):
        body = str(item.get("volume_target_id") or "")
        line = str(item.get("line_id") or "")
        if body and line:
            agreeing.setdefault(body, set()).add(line)
    phrases: dict[str, str] = {}
    for row in table.get("bodies", ()):
        target_id = str(row.get("target_id") or "")
        if not target_id.startswith("IP3D-"):
            continue
        shared = sorted(agreeing.get(target_id, ()))
        if shared:
            phrases[target_id] = "on " + " and ".join(shared) + " (the 2.5-D zones agree there)"
            continue
        east, north = row.get("centroid_easting_m"), row.get("centroid_northing_m")
        if east is None or north is None:
            continue
        distances = lines.geometry.distance(gpd.points_from_xy([east], [north])[0])
        nearest = int(distances.to_numpy().argmin())
        line_id = lines.iloc[nearest]["line_id"]
        offset = float(distances.iloc[nearest])
        phrases[target_id] = (
            f"beside {line_id}, {offset:,.0f} m off the line, but no 2.5-D zone there agrees"
            if offset <= reach
            else f"between lines - nearest {line_id} at {offset:,.0f} m, so the model there is "
            "regularisation"
        )
    return phrases


@interpret_app.command("fractionation")
def interpret_fractionation(
    config: Path = _CONFIG_OPT,
    source: Path = typer.Option(
        ...,
        "--source",
        exists=True,
        file_okay=False,
        help="Folder holding the SGS certificates; every one beneath it is read.",
    ),
    samples: Path | None = typer.Option(
        None,
        "--samples",
        help="Located sampling GeoPackage; defaults to the licence's Phase 07 database.",
    ),
    lithology: str = typer.Option(
        "PEGMATITE",
        "--lithology",
        help="Restrict the screen to samples whose logged lithology contains this.",
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Defaults to <interpretation root>/fractionation."
    ),
) -> None:
    """Screen a pegmatite field for rare-element fertility: K/Rb, Nb/Ta, Zr/Hf and contents."""

    from mining_pipeline.core.interpretation.fractionation import write_fractionation_screen

    try:
        cfg, _register = load_project(config)
        mirror = cfg.results_mirror_root
        located = samples
        if located is None and mirror is not None:
            located = (
                mirror
                / cfg.storage_path
                / "07_rock_chip_sampling"
                / "data"
                / f"{cfg.data_prefix}_Sampling_Database_EPSG{cfg.target_epsg}_v01.gpkg"
            )
        screen, written = write_fractionation_screen(
            Path(source),
            output or cfg.interpretation_root / "fractionation",
            data_prefix=cfg.data_prefix,
            samples=located if located is not None and Path(located).is_file() else None,
            lithology_contains=lithology.upper(),
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.secho(f"{screen.samples} sample(s): {screen.verdict}", fg="green")
    for name, entry in screen.summary.items():
        median = entry["median"]
        shown = "-" if median is None else f"{float(median):.1f}"
        typer.echo(
            f"  {name:6} measured {entry['measured']:3}  bounded {entry['bounded']:3}  "
            f"median {shown:>7}  fertile {entry['fertile_count']}/{entry['measured']}"
        )
    for path in written:
        typer.echo(str(path))


@interpret_app.command("sample-elements")
def interpret_sample_elements(
    config: Path = _CONFIG_OPT,
    source: Path = typer.Option(
        ...,
        "--source",
        exists=True,
        file_okay=False,
        help="Folder holding the SGS certificates; every one beneath it is read.",
    ),
    locations: list[Path] = typer.Option(
        [],
        "--locations",
        help=(
            "Sources that place the samples: a sampling GeoPackage, or a compiled assay "
            "workbook carrying EASTING/NORTHING. Repeatable; the first to place a sample wins. "
            "Defaults to the licence's Phase 07 database."
        ),
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Defaults to <interpretation root>/sample_elements."
    ),
) -> None:
    """Label located samples with the elements that stand above this campaign's own background."""

    from mining_pipeline.core.interpretation.sample_elements import write_element_points

    try:
        cfg, _register = load_project(config)
        sources = [Path(item) for item in locations]
        mirror = cfg.results_mirror_root
        if not sources and mirror is not None:
            sources = [
                mirror
                / cfg.storage_path
                / "07_rock_chip_sampling"
                / "data"
                / f"{cfg.data_prefix}_Sampling_Database_EPSG{cfg.target_epsg}_v01.gpkg"
            ]
        points, written = write_element_points(
            Path(source),
            output or cfg.interpretation_root / "sample_elements",
            data_prefix=cfg.data_prefix,
            location_sources=sources,
            target_epsg=cfg.target_epsg,
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc

    table = points.table
    anomalous = int((table["anomalous_count"] > 0).sum()) if len(table) else 0
    screened = int(points.thresholds["usable"].sum())
    typer.secho(
        f"{len(table)} located sample(s), {anomalous} carrying an anomaly, "
        f"{screened} element(s) screened",
        fg="green",
    )
    if points.unlocated:
        typer.echo(f"  assayed but not located: {len(points.unlocated)}")
    for row in table.nlargest(min(10, len(table)), "anomaly_strength").itertuples():
        if not row.elements_found:
            continue
        typer.echo(f"  {row.sample_id:>10}  {row.elements_found}")
    for path in written:
        typer.echo(str(path))


@interpret_app.command("ferric-oxide")
def interpret_ferric_oxide(
    config: Path = _CONFIG_OPT,
    orthos: list[Path] = typer.Option(
        [],
        "--ortho",
        help=(
            "Radiometrically harmonised orthomosaic(s). Repeatable, and a directory is searched "
            "for *_ORTHO_MASTER.tif. Harmonised imagery is required: one threshold across blocks "
            "is only meaningful once their illumination has been equalised."
        ),
    ),
    cell: float = typer.Option(1.0, "--cell", help="Working cell for the index, metres."),
    output: Path | None = typer.Option(
        None, "--output", help="Defaults to <interpretation root>/ferric_oxide."
    ),
) -> None:
    """Map ferric-oxide staining from drone imagery and outline it against its own background."""

    from mining_pipeline.core.interpretation.ferric_oxide import write_ferric_layer

    try:
        cfg, _register = load_project(config)
        paths: list[Path] = []
        for item in orthos:
            item = Path(item)
            if item.is_dir():
                paths.extend(sorted(item.rglob("*_ORTHO_MASTER.tif")))
            elif item.is_file():
                paths.append(item)
        if not paths:
            raise ValueError("no orthomosaic was found to read")
        layer = write_ferric_layer(
            paths,
            output or cfg.interpretation_root / "ferric_oxide",
            data_prefix=cfg.data_prefix,
            target_epsg=cfg.target_epsg,
            cell_m=cell,
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc

    typer.secho(
        f"{layer.blocks} block(s), fence {layer.fence:.3f}, {layer.anomaly_count} anomaly polygon(s) "
        f"covering {layer.anomaly_area_m2 / 10_000:.1f} ha",
        fg="green",
    )
    typer.echo(f"  masked (vegetation, shadow, glare): {100 * layer.masked_fraction:.0f}%")
    if layer.polygons is not None:
        typer.echo(str(layer.polygons))


@interpret_app.command("geological-mapping")
def interpret_geological_mapping(
    spec: Path = typer.Option(..., exists=True, dir_okay=False),
    output: Path = typer.Option(..., file_okay=False),
    output_profile: Literal["essentials", "technical"] | None = typer.Option(None),
):
    """Process configured ASTER scenes into geology layers, QGIS projects and reports."""
    from mining_pipeline.engine.workflows.geological_mapping import execute

    execute(spec, output, output_profile=output_profile)


@interpret_app.command("sample-targets")
def interpret_sample_targets(
    config: Path = _CONFIG_OPT,
    magnetic: Path | None = typer.Option(
        None, "--magnetic", help="Magnetic raster to read as the geophysical evidence line."
    ),
    magnetic_bodies: Path | None = typer.Option(
        None,
        "--magnetic-bodies",
        help=(
            "Inverted body footprints, preferred over a raster: a body is the campaign's own "
            "anomaly, carries its depth, and is buffered for the offset between a source at "
            "depth and its surface expression."
        ),
    ),
    ferric: Path | None = typer.Option(
        None, "--ferric", help="Ferric-oxide anomaly GeoPackage from `interpret ferric-oxide`."
    ),
    samples: Path | None = typer.Option(
        None, "--samples", help="Element points from `interpret sample-elements`."
    ),
    magnetic_support: list[Path] | None = typer.Option(
        None,
        "--magnetic-support",
        help=(
            "Where the magnetic survey looked: coverage polygons or a gridded raster "
            "(repeatable). Without it, ground outside the bodies is silent, not background."
        ),
    ),
    cell: float = typer.Option(25.0, "--cell", help="Working cell, metres."),
    output: Path | None = typer.Option(
        None, "--output", help="Defaults to <interpretation root>/sample_targets."
    ),
) -> None:
    """Rank rock-chip sites by how many independent evidence lines agree on the same ground."""

    from mining_pipeline.core.interpretation.sample_targets import write_sample_targets
    from mining_pipeline.core.magnetics.processing import (
        MagneticProcessingError,
        resolve_registered_support,
    )

    try:
        cfg, register = load_project(config)
        boundary, _dem = resolve_registered_support(cfg, register)
        # `interpret ferric-oxide` writes its index rasters beside the anomaly polygons, and they
        # are where the imagery looked; reading them keeps background from passing for silence.
        ferric_support = (
            tuple(sorted(ferric.parent.glob(f"{ferric.stem.removesuffix('_Anomalies')}_*.tif")))
            if ferric is not None
            else ()
        )
        result = write_sample_targets(
            output or cfg.interpretation_root / "sample_targets",
            data_prefix=cfg.data_prefix,
            target_epsg=cfg.target_epsg,
            magnetic_raster=magnetic,
            magnetic_bodies=magnetic_bodies,
            ferric_polygons=ferric,
            sample_points=samples,
            boundary=boundary,
            cell_m=cell,
            ferric_support=ferric_support,
            magnetic_support=tuple(magnetic_support or ()),
        )
    except (OSError, ValueError, KeyError, MagneticProcessingError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc

    lines = ", ".join(result.lines_available) or "none"
    typer.secho(f"{len(result.table)} target(s) from evidence lines: {lines}", fg="green")
    for name, basis in result.metadata["support"].items():
        typer.echo(f"  {name} support: {basis}")
    typer.echo(f"  where all three agree: {result.metadata['targets_three_line']}")
    typer.echo(f"  on ground not yet sampled: {result.metadata['targets_on_unsampled_ground']}")
    for row in result.table.head(10).itertuples():
        typer.echo(
            f"  {int(row.rank):>3}. {row.easting:.0f}, {row.northing:.0f}  "
            f"{int(row.lines_agreeing)}/{int(row.lines_available)} lines  {row.rationale}"
        )


@interpret_app.command("qgis-profile")
def interpret_qgis_profile(
    project: Path = typer.Option(..., "--project", exists=True, dir_okay=False),
    specification: Path = typer.Option(..., "--spec", exists=True, dir_okay=False),
    output: Path = typer.Option(..., "--output"),
):
    """Create a focused QGIS project from an explicit selection of completed layers."""
    from mining_pipeline.products.qgis_profile import ProjectProfile, write_project_profile

    profile = ProjectProfile.model_validate_json(specification.read_text(encoding="utf8"))
    result = write_project_profile(project, output, profile)
    from mining_pipeline.core.datasets.atomic import atomic_bytes

    atomic_bytes(output.with_suffix(".json"), json.dumps(result, indent=2).encode("utf8"))
    typer.echo(
        f"{result['profile_layers']} essential layers from {result['source_layers']}: {output}"
    )


@interpret_app.command("qgis")
def interpret_qgis(
    config: Path = _CONFIG_OPT,
    targets: Path | None = typer.Option(None, "--targets", help="Ranked rock-chip target layer."),
    samples: Path | None = typer.Option(None, "--samples", help="SGS element points."),
    ferric: Path | None = typer.Option(None, "--ferric", help="Ferric-oxide anomaly polygons."),
    magnetic_bodies: Path | None = typer.Option(None, "--magnetic-bodies", help="Inverted bodies."),
    magnetic_bodies_3d: Path | None = typer.Option(
        None, "--magnetic-bodies-3d", help="MultiPolygon Z body surfaces, for the 3D map view."
    ),
    magnetic_voxels_3d: Path | None = typer.Option(
        None, "--magnetic-voxels-3d", help="PointZ inversion voxels, for the 3D map view."
    ),
    magnetic_amplitude: Path | None = typer.Option(
        None, "--magnetic-amplitude", help="MVI amplitude raster."
    ),
    residual_tmi: Path | None = typer.Option(None, "--residual-tmi", help="Merged residual TMI."),
    euler: Path | None = typer.Option(None, "--euler", help="Euler depth solutions."),
    terrain: Path | None = typer.Option(None, "--terrain", help="Survey terrain raster."),
    hillshade: Path | None = typer.Option(None, "--hillshade", help="Drone DTM hillshade."),
    ortho: Path | None = typer.Option(
        None, "--ortho", help="Orthomosaic for display; prefer a coarse copy with overviews."
    ),
    ortho_detail: Path | None = typer.Option(
        None,
        "--ortho-detail",
        help="Full-resolution orthomosaic or VRT, added switched off for zooming in.",
    ),
    coverage: Path | None = typer.Option(None, "--coverage", help="Drone block coverage."),
    boundary: Path | None = typer.Option(None, "--boundary", help="Licence boundary vector."),
    boundary_layer: str = typer.Option(
        "license_boundary", "--boundary-layer", help="Layer name inside the boundary file."
    ),
    basemap: str | None = typer.Option(
        None,
        "--basemap",
        help=(
            "XYZ tile URL for a satellite basemap, e.g. Esri World Imagery. Added switched off "
            "and at the bottom of the tree."
        ),
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Defaults to <interpretation root>/qgis."
    ),
) -> None:
    """Assemble every evidence line behind the targets into one QGIS project."""

    from mining_pipeline.products.target_project import write_combined_project

    try:
        cfg, _register = load_project(config)
        destination = output or (
            cfg.interpretation_root / "qgis" / f"{cfg.data_prefix}_Targeting_Master.qgz"
        )
        if destination.is_dir():
            destination = destination / f"{cfg.data_prefix}_Targeting_Master.qgz"
        project = write_combined_project(
            destination,
            title=f"{cfg.project.name} - rock-chip targeting",
            target_epsg=cfg.target_epsg,
            targets=targets,
            sample_points=samples,
            ferric_anomalies=ferric,
            magnetic_bodies=magnetic_bodies,
            magnetic_bodies_3d=magnetic_bodies_3d,
            magnetic_voxels_3d=magnetic_voxels_3d,
            magnetic_amplitude=magnetic_amplitude,
            residual_tmi=residual_tmi,
            euler_solutions=euler,
            terrain=terrain,
            drone_hillshade=hillshade,
            orthomosaic=ortho,
            orthomosaic_detail=ortho_detail,
            block_coverage=coverage,
            boundary=boundary,
            boundary_layer=boundary_layer,
            basemap_url=basemap,
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc

    typer.secho(f"{len(project.layers)} layer(s) written", fg="green")
    for name in project.layers:
        typer.echo(f"  + {name}")
    for name in project.missing:
        typer.echo(f"  - {name} (not found, omitted)")
    typer.echo(str(project.path))


@interpret_app.command("targeting-report")
def interpret_targeting_report(
    config: Path = _CONFIG_OPT,
    targets: Path | None = typer.Option(None, "--targets", help="Ranked rock-chip target layer."),
    samples: Path | None = typer.Option(None, "--samples", help="SGS element points."),
    ferric: Path | None = typer.Option(None, "--ferric", help="Ferric-oxide anomaly polygons."),
    magnetic_bodies: Path | None = typer.Option(None, "--magnetic-bodies", help="Inverted bodies."),
    coverage: Path | None = typer.Option(None, "--coverage", help="Drone block coverage."),
    boundary: Path | None = typer.Option(None, "--boundary", help="Licence boundary vector."),
    boundary_layer: str | None = typer.Option(
        None, "--boundary-layer", help="Layer name inside the boundary file."
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Defaults to <interpretation root>/reports."
    ),
) -> None:
    """A PDF putting each evidence line on its own page, then the sites where they agree."""

    from mining_pipeline.products.targeting_report import write_targeting_report

    try:
        cfg, _register = load_project(config)
        destination = output or (
            cfg.interpretation_root / "reports" / f"{cfg.data_prefix}_Rock_Chip_Targeting.pdf"
        )
        if destination.is_dir():
            destination = destination / f"{cfg.data_prefix}_Rock_Chip_Targeting.pdf"
        report = write_targeting_report(
            destination,
            project_name=cfg.project.name,
            run_id="interpret-targeting",
            crs_label=f"EPSG:{cfg.target_epsg}",
            targets=targets,
            sample_points=samples,
            ferric_anomalies=ferric,
            magnetic_bodies=magnetic_bodies,
            boundary=boundary,
            boundary_layer=boundary_layer,
            drone_coverage=coverage,
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc

    typer.secho(f"{report.pages} page(s), {report.targets} target(s)", fg="green")
    for note in report.notes:
        typer.echo(f"  {note}")
    typer.echo(str(report.path))


@interpret_app.command("view-3d")
def interpret_view_3d(
    scene: Path = typer.Argument(
        ..., exists=True, dir_okay=False, help="Scene HTML/JSON or native drill export manifest."
    ),
    snapshot: Path | None = typer.Option(
        None, "--snapshot", help="Render an image instead of opening the native desktop viewer."
    ),
) -> None:
    """Open delivered models and drillholes with the shared PyVista/VTK display style."""
    from mining_pipeline.products.scene_viewer import open_scene

    try:
        open_scene(scene, snapshot=snapshot)
    except ImportError as exc:
        typer.secho(
            f"Native visualization dependencies unavailable: {exc}. Install mining-pipeline[visualization].",
            fg="red",
            err=True,
        )
        raise typer.Exit(2) from exc
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    if snapshot is not None:
        typer.echo(str(snapshot))


@interpret_app.command("scene")
def interpret_scene(
    config: Path = _CONFIG_OPT,
    inversion: Path | None = typer.Option(
        None, "--inversion", help="Campaign inversion folder holding the body surfaces."
    ),
    targets: Path | None = typer.Option(None, "--targets", help="Ranked rock-chip target layer."),
    samples: Path | None = typer.Option(None, "--samples", help="SGS element points."),
    ferric: Path | None = typer.Option(None, "--ferric", help="Ferric-oxide anomaly polygons."),
    magnetic_bodies: Path | None = typer.Option(
        None, "--magnetic-bodies", help="Body footprints, drawn as outlines on the ground."
    ),
    dtm: Path | None = typer.Option(
        None, "--dtm", help="Bare-earth DTM; the preferred elevation source where it has data."
    ),
    dsm: Path | None = typer.Option(
        None,
        "--dsm",
        help=(
            "Surface model, used after the DTM. It stands on vegetation and structures, so it "
            "raises the ground by whatever sits on it."
        ),
    ),
    terrain: Path | None = typer.Option(
        None, "--terrain", help="Coarse fallback terrain, used where the DTM has no data."
    ),
    terrain_cells: int = typer.Option(
        384, "--terrain-cells", min=8, help="Terrain grid resolution embedded in the page."
    ),
    previews: Path | None = typer.Option(
        None, "--previews", help="Block preview JPEGs, used for the embedded orthophoto."
    ),
    masters: Path | None = typer.Option(
        None, "--masters", help="Ortho masters, read only for the bounds that place each preview."
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Defaults to <interpretation root>/scene."
    ),
) -> None:
    """A self-contained WebGL page: inverted bodies at depth under the markers on the ground."""

    from mining_pipeline.core.magnetics.processing import resolve_registered_support
    from mining_pipeline.products.target_scene import write_target_scene

    try:
        cfg, register = load_project(config)
        boundary = None
        try:
            boundary, _dem = resolve_registered_support(cfg, register)
        except Exception:  # noqa: BLE001 - the scene is still readable without a boundary
            boundary = None
        scene = write_target_scene(
            output or cfg.interpretation_root / "scene",
            cfg.data_prefix,
            project_name=cfg.project.name,
            run_id="interpret-scene",
            target_epsg=cfg.target_epsg,
            inversion_dir=inversion,
            targets=targets,
            sample_points=samples,
            ferric_anomalies=ferric,
            magnetic_bodies=magnetic_bodies,
            dtm=dtm,
            dsm=dsm,
            terrain=terrain,
            terrain_cells=terrain_cells,
            preview_dir=previews,
            master_dir=masters,
            boundary=boundary,
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc

    typer.secho(
        f"{scene.bodies} body surface(s), {len(scene.overlays)} overlay(s), {scene.size_mb:.1f} MB",
        fg="green",
    )
    if scene.terrain_sources:
        typer.echo(f"  elevation from: {' then '.join(scene.terrain_sources)}")
    else:
        typer.echo("  no terrain source resolved; the page falls back to a flat sheet")
    if scene.drape_pixels is not None:
        typer.echo(f"  orthophoto drape: {scene.drape_pixels[0]} x {scene.drape_pixels[1]} px")
    for name in scene.overlays:
        typer.echo(f"  + {name}")
    typer.echo(str(scene.path))


@interpret_app.command("dimensions")
def interpret_dimensions(
    config: Path = _CONFIG_OPT,
    geometry: Path | None = typer.Option(
        None,
        "--geometry",
        exists=True,
        dir_okay=False,
        help="The target-geometry JSON `interpret target-table` wrote; defaults to its location.",
    ),
    output: Path | None = typer.Option(
        None,
        "--output",
        help="Defaults to <interpretation root>/target_reports/<prefix>_Body_Dimensions_v01.pdf.",
    ),
    include_scalar: bool = typer.Option(
        False, "--include-scalar", help="Add a page for the scalar susceptibility bodies too."
    ),
    deliverables: Path | None = _DELIVERABLES_OPT,
    figures: bool = typer.Option(
        True,
        "--figures/--no-figures",
        help="Add a page per body: the body drawn with its dimensions, and the fit's data graphs.",
    ),
) -> None:
    """One sheet per 3-D inversion: depth to the body, thickness, length, width, volume."""

    import json

    from mining_pipeline.core.interpretation.target_table import read_body_archive
    from mining_pipeline.products.body_figures import FigureSources
    from mining_pipeline.products.dimension_sheet import write_dimension_sheet

    try:
        cfg, _register = load_project(config)
        document = geometry or (
            cfg.interpretation_root / "target_geometry" / f"{cfg.data_prefix}_Target_Geometry.json"
        )
        table = json.loads(Path(document).read_text(encoding="utf-8"))
        bodies = table.get("bodies", [])
        body_cells = None
        sources = None
        if figures:
            archive = Path(document).with_name(
                str(table.get("bodies_archive") or f"{Path(document).stem}_Bodies.npz")
            )
            if not archive.is_file():
                raise ValueError(
                    f"no body archive beside the geometry table ({archive.name}); rerun "
                    "`interpret target-table` or pass --no-figures"
                )
            body_cells = read_body_archive(archive)
            sources = FigureSources(_campaign_folder(cfg, deliverables), cfg.data_prefix)
        destination = output or (
            cfg.interpretation_root
            / "target_reports"
            / f"{cfg.data_prefix}_Body_Dimensions_v01.pdf"
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        campaign = _campaign_folder(cfg, deliverables)
        result = write_dimension_sheet(
            destination,
            title=f"{cfg.project.project_code} {cfg.project.name} - 3-D body dimensions",
            subtitle=(
                "Depth from surface, thickness, length, width and volume of every interpreted "
                "3-D body, one table per inversion method. Interpreted estimates, not boundaries."
            ),
            bodies=bodies,
            methods=("MVI", "IP3D", "SCALAR") if include_scalar else ("MVI", "IP3D"),
            body_cells=body_cells,
            sources=sources,
            body_lines=_ip_body_lines(campaign, cfg, table),
            method_context=_ip_method_context(campaign, cfg),
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.secho(
        f"{result.pages} page(s), {result.figure_pages} figure page(s): "
        + ", ".join(f"{k} {v}" for k, v in result.bodies_by_method.items()),
        fg="green",
    )
    typer.echo(str(result.path))


@interpret_app.command("merged-field")
def interpret_merged_field(
    config: Path = _CONFIG_OPT,
    deliverables: Path | None = _DELIVERABLES_OPT,
    output: Path | None = typer.Option(
        None, "--output", help="Defaults to <interpretation root>/merged_field."
    ),
) -> None:
    """Derive the standard suite from the merged UAV + ground field, continuous across the join."""

    from mining_pipeline.engine.workflows.merged_field import write_merged_field_derivatives

    try:
        cfg, _register = load_project(config)
        result = write_merged_field_derivatives(
            _campaign_folder(cfg, deliverables),
            output or cfg.interpretation_root / "merged_field",
            data_prefix=cfg.data_prefix,
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    overlap = result.overlap_median_difference_nt
    typer.secho(
        f"{len(result.grids)} merged grid(s); RTP {'computed' if result.reduced_to_pole else 'not computed'}; "
        f"instrument overlap {overlap:.2f} nT."
        if overlap is not None
        else f"{len(result.grids)} merged grid(s); RTP {'computed' if result.reduced_to_pole else 'not computed'}.",
        fg="green",
    )
    typer.echo(str(result.document))


@interpret_app.command("render")
def interpret_render(
    config: Path = _CONFIG_OPT,
    source: Path = typer.Option(
        ..., "--source", exists=True, file_okay=False, help="A tree of single-band GeoTIFFs."
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Defaults to <interpretation root>/colour_rasters/<source name>."
    ),
    cell: float | None = typer.Option(
        2.0,
        "--cell",
        min=0.01,
        help="Picture cell in metres; a source already finer than this is left at its own.",
    ),
) -> None:
    """Render every data raster under a tree to a colour GeoTIFF, one ramp per kind of quantity."""

    from mining_pipeline.engine.workflows.render import render_tree

    try:
        cfg, _register = load_project(config)
        result = render_tree(
            source,
            output or cfg.interpretation_root / "colour_rasters" / source.name,
            target_cell_m=cell,
        )
    except (OSError, ValueError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.secho(
        f"rendered {result.rendered}; skipped {result.skipped}; failed {result.failed}; "
        f"{result.total_bytes / 2**20:,.0f} MiB; by role {result.by_role}.",
        fg="green" if not result.failed else "yellow",
    )
    typer.echo(str(result.index))


@interpret_app.command("evidence-stack")
def interpret_evidence_stack(
    config: Path = _CONFIG_OPT,
    deliverables: Path | None = _DELIVERABLES_OPT,
    soil: Path | None = typer.Option(
        None,
        "--soil",
        exists=True,
        dir_okay=False,
        help="Soil geochemistry GeoPackage; defaults to paths.soil_geochemistry_source.",
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Defaults to <interpretation root>/evidence_stack."
    ),
    block: list[str] | None = typer.Option(
        None, "--block", help="Inverted block to stack (repeatable); defaults to every one found."
    ),
) -> None:
    """Stack magnetics, geology, IP and soil per block, counting only what could have spoken."""

    from mining_pipeline.engine.workflows.evidence_stack import SoilSource, write_evidence_stack

    try:
        cfg, _register = load_project(config)
        settings = cfg.evidence_stack
        soil_path = soil or cfg.soil_geochemistry_root
        result = write_evidence_stack(
            _campaign_folder(cfg, deliverables),
            output or cfg.interpretation_root / "evidence_stack",
            data_prefix=cfg.data_prefix,
            epsg=cfg.target_epsg,
            blocks=tuple(block) if block else None,
            soil=SoilSource(
                path=soil_path,
                element_column=settings.soil_element_column,
                easting_column=settings.soil_easting_column,
                northing_column=settings.soil_northing_column,
                percentile=settings.soil_percentile,
                label=settings.soil_label,
            )
            if soil_path is not None
            else None,
            susceptibility_si=settings.susceptibility_si,
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.secho(
        "Corroborated cells per block: "
        + ", ".join(f"{b} {n}" for b, n in result.corroborated_cells.items())
        + ".",
        fg="green",
    )
    typer.echo(str(result.summary))


@interpret_app.command("drilling-3d")
def interpret_drilling_3d(
    config: Path = _CONFIG_OPT,
    deliverables: Path | None = _DELIVERABLES_OPT,
    halos: Path | None = typer.Option(
        None,
        "--halos",
        exists=True,
        dir_okay=False,
        help="Digitised geochemistry GeoPackage to carry through; defaults to "
        "paths.historical_geochemistry_source.",
    ),
    output: Path | None = typer.Option(
        None, "--output", help="Defaults to <interpretation root>/historical_drilling."
    ),
) -> None:
    """Historical drill holes in 3-D with grades at depth and downhole intercepts."""

    from mining_pipeline.engine.workflows.drilling_3d import write_drilling_3d

    try:
        cfg, _register = load_project(config)
        result = write_drilling_3d(
            _campaign_folder(cfg, deliverables),
            output or cfg.interpretation_root / "historical_drilling",
            data_prefix=cfg.data_prefix,
            epsg=cfg.target_epsg,
            halos=halos or cfg.historical_geochemistry_root,
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.secho(
        f"{result.collars} collars; {result.placed_samples} sample intervals placed in 3-D, "
        f"{result.unplaced_samples} unplaced; {result.intercepts} intercepts; "
        f"{result.halo_layers} halo layer(s) carried.",
        fg="green",
    )
    typer.echo(str(result.geopackage))


@interpret_app.command("licence-view")
def interpret_licence_view(
    config: Path = _CONFIG_OPT,
    output: Path | None = typer.Option(
        None,
        "--output",
        help="Delivery folder; defaults to <results mirror>/<storage path>/licence_<YYYYMMDD>.",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Resolve and report every source without writing anything."
    ),
) -> None:
    """Assemble the licence delivery: every area's sealed work plus the licence-wide products."""

    from datetime import UTC, datetime

    from mining_pipeline.engine.workflows.licence import assemble_licence_view, plan_licence_view

    try:
        cfg, _register = load_project(config)
        declared = cfg.licence_view
        if declared is None:
            raise ValueError("the project declares no licence_view section")
        root = cfg.project_root or cfg.output_root
        own = {
            slug: (path if path.is_absolute() else root / path)
            for slug, path in (
                cfg.target_reports.own_campaigns if cfg.target_reports else {}
            ).items()
        }
        areas = {}
        for slug, area in declared.areas.items():
            sub_config = config.with_name(f"{config.stem}-{slug}{config.suffix}")
            raw_root = geochemistry = None
            if sub_config.is_file():
                sub, _sub_register = load_project(sub_config)
                raw_root, geochemistry = sub.raw_root, sub.output_root
            areas[slug] = (
                area.name,
                raw_root,
                geochemistry,
                area.delivered,
                area.delivered_geophysics,
                dict(area.supporting),
                list(area.gaps),
            )
        plan = plan_licence_view(
            areas=areas,
            own_campaigns=own,
            licence_magnetics=cfg.phase11_magnetic_deliverables_root,
            interpretation_root=cfg.interpretation_root,
            interpretation_products=list(declared.interpretation_products),
        )
        for area in plan.areas:
            for label, path in area.missing():
                typer.secho(f"  ! {area.slug} {label} missing: {path}", fg="yellow", err=True)
        for label, folder in plan.skipped_interpretation:
            typer.secho(f"  - {label}: not built yet ({folder})", fg="yellow", err=True)
        if dry_run:
            for area in plan.areas:
                typer.echo(
                    f"{area.slug}: magnetics={area.magnetics} geochemistry={area.geochemistry}"
                )
                typer.echo(f"  delivered={area.delivered} geophysics={area.delivered_geophysics}")
                for label, path in area.supporting:
                    typer.echo(f"  {label}={path}")
            typer.echo(f"licence magnetics: {plan.licence_magnetics}")
            for label, folder in plan.interpretation:
                typer.echo(f"interpretation {label}: {folder}")
            return
        stamp = datetime.now(UTC).strftime("%Y%m%d")
        destination = output or (
            (cfg.results_mirror_root or cfg.results_root) / cfg.storage_path / f"licence_{stamp}"
        )
        view = assemble_licence_view(
            plan,
            destination,
            licence_name=cfg.project.name,
            project_code=cfg.project.project_code,
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    for note in declared.notes:
        typer.secho(f"note: {note}", fg="yellow")
    typer.secho(
        f"{view.files:,} files ({view.bytes / 1024**3:.2f} GiB), {len(view.areas)} areas, "
        f"{len(view.qgis_projects)} QGIS project(s), {len(view.scenes)} scene(s)"
        + (f"; {len(view.uncarried)} source(s) uncarried" if view.uncarried else "")
        + ".",
        fg="green",
    )
    typer.echo(str(view.root))
    typer.echo(str(view.report))


@config_app.command("migrate")
def migrate_project_config(
    config: Path = _CONFIG_OPT,
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Destination beside the source; defaults to <name>.v2.json.",
    ),
    in_place: bool = typer.Option(
        False,
        "--in-place",
        help="Explicitly replace the source using an atomic write.",
    ),
    overwrite: bool = typer.Option(
        False,
        "--overwrite",
        help="Allow replacement when --output already exists.",
    ),
) -> None:
    """Write canonical value-only JSON using the current config schema."""

    if in_place and output is not None:
        typer.secho("--in-place and --output are mutually exclusive", fg="red", err=True)
        raise typer.Exit(2)
    destination = config if in_place else output
    try:
        result = migrate_config_file(
            config,
            destination,
            overwrite=overwrite or in_place,
        )
    except (OSError, ValueError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.secho(f"Migrated config: {result.destination}", fg="green")
    typer.echo(
        f"Schema: {result.source_schema_version} -> {result.target_schema_version}; "
        f"content changed: {'yes' if result.changed else 'no'}"
    )


def _storage_audit(config: Path) -> StorageAudit:
    cfg, _register = load_project(config)
    return audit_storage(
        cfg.runs_root,
        cfg.output_root,
        cfg.results_root,
        cfg.evidence_root,
    )


def _json_default(value: object) -> str:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"cannot encode {type(value).__name__} as JSON")


def _echo_json(value: object) -> None:
    typer.echo(
        json.dumps(
            value,
            default=_json_default,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )


def _audit_json(audit: StorageAudit) -> dict[str, object]:
    payload = asdict(audit)
    payload.update(
        {
            "protected_run_ids": audit.protected_run_ids,
            "active_run_ids": audit.active_run_ids,
            "orphan_run_ids": tuple(entry.run_id for entry in audit.orphan_runs),
            "incomplete_staging_run_ids": tuple(entry.run_id for entry in audit.incomplete_staging),
        }
    )
    return payload


def _format_bytes(value: int) -> str:
    amount = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if amount < 1024.0 or unit == "TiB":
            return f"{amount:.1f} {unit}"
        amount /= 1024.0
    raise AssertionError("unreachable")


def _tree_line(label: str, usage: TreeUsage) -> str:
    state = "missing" if not usage.exists else f"{usage.file_count} files"
    return f"  {label:<8} {_format_bytes(usage.size_bytes):>11}  {state}"


def _abort_storage(exc: Exception) -> Never:
    typer.secho(str(exc), fg="red", err=True)
    raise typer.Exit(2) from exc


@storage_app.command("audit")
def storage_audit(
    config: Path = _CONFIG_OPT,
    as_json: bool = typer.Option(False, "--json", help="Render the complete audit as JSON."),
) -> None:
    """Inspect owned storage and durable run references without changing files."""

    try:
        audit = _storage_audit(config)
    except (OSError, ValueError, StorageMaintenanceError) as exc:
        _abort_storage(exc)
    if as_json:
        _echo_json(_audit_json(audit))
        return
    typer.echo(f"Storage audit {audit.audit_id}")
    typer.echo(_tree_line("runs", audit.runs_usage))
    typer.echo(_tree_line("current", audit.current_usage))
    typer.echo(_tree_line("results", audit.results_usage))
    typer.echo(_tree_line("evidence", audit.evidence_usage))
    typer.echo(f"  protected runs       {len(audit.protected_run_ids)}")
    typer.echo(f"  unreferenced runs    {len(audit.orphan_runs)}")
    typer.echo(f"  incomplete staging   {len(audit.incomplete_staging)}")
    typer.echo(f"  protection complete  {'yes' if audit.protection_complete else 'no'}")
    for warning in audit.warnings:
        typer.secho(f"  ! {warning}", fg="yellow")
    typer.echo("Read-only audit; no files changed.")


@storage_app.command("gc")
def storage_gc(
    config: Path = _CONFIG_OPT,
    target: list[str] | None = typer.Option(
        None,
        "--target",
        "--target-id",
        help="Exact target ID from this plan; repeat to select multiple targets.",
    ),
    apply: bool = typer.Option(
        False,
        "--apply",
        help="Delete only the explicitly selected target IDs after revalidation.",
    ),
    include_orphan_runs: bool = typer.Option(
        True,
        "--orphan-runs/--no-orphan-runs",
        help="Include unreferenced complete or failed run directories in the plan.",
    ),
    include_recoverable_staging: bool = typer.Option(
        False,
        "--include-recoverable-staging",
        help="Include staging from failed, incomplete, or invalid runs in the plan.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Render the plan and result as JSON."),
) -> None:
    """Plan cleanup; deletion requires both --apply and explicit --target IDs."""

    selected = tuple(target or ())
    if apply and not selected:
        _abort_storage(ValueError("--apply requires one or more explicit --target IDs"))
    try:
        audit = _storage_audit(config)
        plan = plan_storage_gc(
            audit,
            include_orphan_runs=include_orphan_runs,
            include_recoverable_staging=include_recoverable_staging,
        )
        result = apply_storage_gc(plan, target_ids=selected, apply=apply) if selected else None
    except (OSError, ValueError, StorageMaintenanceError) as exc:
        _abort_storage(exc)
    if as_json:
        _echo_json(
            {
                "mutated": bool(result and result.deleted_target_ids),
                "plan": asdict(plan),
                "result": asdict(result) if result is not None else None,
            }
        )
        return
    typer.echo(f"Storage cleanup plan {plan.plan_id}")
    if not plan.targets:
        typer.echo("  no eligible targets")
    for item in plan.targets:
        marker = "*" if item.target_id in selected else " "
        typer.echo(
            f" {marker} {item.target_id:<36} {_format_bytes(item.size_bytes):>11}  {item.reason}"
        )
    if result is None:
        typer.echo("Preview only; pass explicit --target IDs to select from this plan.")
    elif not apply:
        typer.echo(
            f"Preview only; selected {_format_bytes(result.planned_reclaim_bytes)}. "
            "No files changed."
        )
    else:
        typer.secho(
            f"Deleted {len(result.deleted_target_ids)} target(s); "
            f"reclaimed {_format_bytes(result.reclaimed_bytes)}.",
            fg="green",
        )


@storage_app.command("dedupe")
def storage_dedupe(
    config: Path = _CONFIG_OPT,
    as_json: bool = typer.Option(False, "--json", help="Render the report as JSON."),
) -> None:
    """Report potential copy overhead; never hash content or change files."""

    try:
        audit = _storage_audit(config)
    except (OSError, ValueError, StorageMaintenanceError) as exc:
        _abort_storage(exc)
    completed_staging_bytes = sum(
        entry.staging_usage.size_bytes
        for entry in audit.runs
        if entry.state == "complete" and entry.has_incomplete_staging
    )
    compatibility_view_bytes = audit.current_usage.size_bytes + audit.results_usage.size_bytes
    report = {
        "audit_id": audit.audit_id,
        "mode": "report-only",
        "mutated": False,
        "content_verified": False,
        "potential_copy_bytes": {
            "current_and_results_views": compatibility_view_bytes,
            "completed_run_staging": completed_staging_bytes,
        },
        "note": (
            "Metadata-only opportunity bounds; equal content is not claimed. "
            "No files were hashed, linked, moved, or deleted."
        ),
    }
    if as_json:
        _echo_json(report)
        return
    typer.echo("Storage dedupe opportunity report")
    typer.echo(
        f"  current/results compatibility views  {_format_bytes(compatibility_view_bytes):>11}"
    )
    typer.echo(
        f"  completed-run staging                {_format_bytes(completed_staging_bytes):>11}"
    )
    typer.echo(report["note"])


@app.command("intake")
def intake(
    source: Path = typer.Option(..., "--source", "-s", help="Delivery directory to survey."),
    config: Path = _CONFIG_OPT,
    out: Path | None = typer.Option(
        None, "--out", help="Where to write the proposal CSV. Defaults beside the work root."
    ),
    verify_content: bool = typer.Option(
        False,
        "--verify-content",
        help=(
            "Hash the delivery as well as the archive. Definitive, but reads every byte - on a "
            "network mount that costs the whole transfer. Default matches on name and size."
        ),
    ),
) -> None:
    """Survey a delivery against this area's raw archive and propose what to register.

    Reports only. Nothing is copied and nothing is registered - deciding what counts as an input is
    a judgement about the data, and a delivery containing a spreadsheet named "delete" is saying
    something no checksum can.
    """

    from mining_pipeline.core.datasets.intake import Disposition, survey, write_proposal

    cfg, _register = load_project(config)
    source = Path(source)
    if not source.is_dir():
        typer.secho(f"Source is not a directory: {source}", fg="red")
        raise typer.Exit(1)

    # The acquired campaign is held outside the raw archive, and a delivery normally contains it.
    # Counting it as held is what keeps the survey from reporting the whole campaign as new.
    also_held = tuple(p for p in (cfg.phase05_source_root,) if p is not None)
    typer.echo(f"Surveying {source}")
    typer.echo(f"  against  {cfg.raw_root}")
    for extra in also_held:
        typer.echo(f"           {extra}")
    proposal = survey(source, cfg.raw_root, also_held=also_held, verify_content=verify_content)

    counts = proposal.counts
    typer.echo("")
    for label, colour in (
        (Disposition.NEW, "green"),
        (Disposition.RENAMED, "yellow"),
        (Disposition.DUPLICATE, "yellow"),
        (Disposition.EXCLUDED, None),
        (Disposition.REGISTERED, None),
    ):
        typer.secho(f"  {label.value:<32} {counts[label.value]:>6}", fg=colour)
    typer.echo("")
    typer.echo(f"  new content: {proposal.new_bytes / 1e9:.2f} GB")

    conflicts = [c for c in proposal.of(Disposition.NEW) if c.matches]
    if conflicts:
        typer.echo("")
        typer.secho(
            f"  {len(conflicts)} file(s) share a name with something already held but differ "
            "in content - resolve before registering:",
            fg="red",
        )
        for candidate in conflicts[:10]:
            typer.echo(f"      {candidate.relative}")

    destination = out or (cfg.runs_root.parent / f"intake_proposal_{source.name}.csv")
    written = write_proposal(proposal, destination)
    typer.echo("")
    typer.secho(f"Proposal: {written}", fg="cyan")


@app.command("validate")
def validate(config: Path = _CONFIG_OPT) -> None:
    """Check that every registered raw input is present under raw_root."""
    cfg, register = load_project(config)

    # Manifest coverage (provenance + size cross-check) when a manifest is configured.
    if cfg.manifest_path and cfg.manifest_path.exists():
        from mining_pipeline.core.datasets.ingest import coverage, load_manifest

        manifest = load_manifest(cfg.manifest_path)
        cov = coverage(register, manifest, cfg.raw_root)
        typer.echo(
            f"Manifest: {len(manifest)} entries | local present {len(cov.present)}, "
            f"missing {len(cov.missing)}, size-mismatch {len(cov.size_mismatch)}"
        )
        for name, exp, got in cov.size_mismatch[:10]:
            typer.secho(f"  ~ size differs: {name} (manifest {exp}, local {got})", fg="yellow")

    missing = validate_raw_inputs(register, cfg.raw_root)
    if not missing:
        typer.secho(f"OK: all {len(register)} raw inputs present under {cfg.raw_root}", fg="green")
        raise typer.Exit(0)

    # Partition into acknowledged gaps (manifest-flagged absent, e.g. #23 EULA) vs unexpected
    # ones, mirroring run_pipeline: acknowledged -> yellow + exit 0; unexpected -> red + exit 1.
    acknowledged: set[str] = set()
    if cfg.manifest_path and cfg.manifest_path.exists():
        from mining_pipeline.core.datasets.ingest import acknowledged_absent, load_manifest

        acknowledged = acknowledged_absent(load_manifest(cfg.manifest_path))
    ack = [m for m in missing if m in acknowledged]
    unexpected = [m for m in missing if m not in acknowledged]

    if ack:
        typer.secho(f"{len(ack)} acknowledged data gap(s) (manifest-flagged absent):", fg="yellow")
        for name in ack:
            typer.echo(f"  ~ {name}")
    if unexpected:
        typer.secho(
            f"MISSING {len(unexpected)} / {len(register)} raw inputs under {cfg.raw_root}:",
            fg="red",
        )
        for name in unexpected:
            typer.echo(f"  - {name}")
        raise typer.Exit(1)
    typer.secho(
        f"OK: all raw inputs present or acknowledged-absent under {cfg.raw_root}", fg="green"
    )
    raise typer.Exit(0)


@app.command("publish")
def publish_deliverables(
    config: Path = _CONFIG_OPT,
    label: str = typer.Option(
        None, "--label", help="Version label for the published folder (default: timestamp)."
    ),
    supersedes: str | None = typer.Option(
        None,
        "--supersedes",
        help="Publication ID explicitly superseded by this package.",
    ),
    source_run: list[str] | None = typer.Option(
        None,
        "--source-run",
        help="Select an exact source run as PHASE=RUN_ID; repeat for multiple phases.",
    ),
    run_id: str | None = typer.Option(
        None,
        "--run-id",
        help="Publish one exact run-isolated source; required for new v2 run manifests.",
    ),
) -> None:
    """Copy one exact sealed run's deliverables to MINING_PIPELINE_PUBLISH_ROOT.

    New run-isolated manifests require ``--run-id`` and are read from ``runs/<id>/phases`` rather
    than the mutable output compatibility view. Legacy path-only manifests retain the existing
    per-phase selectors for backward compatibility. Raw working copies are always excluded.
    """
    cfg, _register = load_project(config)
    from mining_pipeline.engine.storage.storage_roots import PathSafetyError, StorageRoots

    try:
        publish_root = StorageRoots.from_environment(
            raw_root=cfg.raw_root,
            project_root=cfg.project_root,
        ).require_publish_root()
    except PathSafetyError as exc:
        typer.secho(
            str(exc),
            fg="red",
        )
        raise typer.Exit(2) from exc
    from mining_pipeline.engine.publication.publish import PublishError
    from mining_pipeline.engine.publication.publish import publish as do_publish

    label = label or datetime.now().strftime("%Y%m%dT%H%M%S")
    source_runs: dict[str, str] = {}
    for selector in source_run or []:
        phase_id, separator, source_run_id = selector.partition("=")
        if (
            separator != "="
            or phase_id not in _PHASE_IDS
            or not source_run_id
            or phase_id in source_runs
        ):
            typer.secho(
                "Each --source-run must be a unique registered PHASE=RUN_ID selector.", fg="red"
            )
            raise typer.Exit(2)
        source_runs[phase_id] = source_run_id
    try:
        result = do_publish(
            cfg.output_root,
            publish_root,
            label,
            runs_root=cfg.runs_root,
            project_config_path=config,
            superseded_publication_id=supersedes,
            source_runs=source_runs,
            run_id=run_id,
        )
    except PublishError as exc:
        typer.secho(str(exc), fg="red")
        raise typer.Exit(2) from exc
    typer.secho(f"Published {len(result.files)} deliverable(s) to:", fg="green")
    typer.echo(f"  {result.dest}")
    typer.echo(f"  (skipped {result.skipped_working_copies} raw working-copy file(s) by design)")
    typer.echo("Share that folder in Google Drive to give teammates access.")


@app.command("results")
def curate_results(
    run_id: str = typer.Option(
        ...,
        "--run-id",
        help="Exact sealed pipeline run to expose in results/latest.",
    ),
    upload: bool = typer.Option(
        True,
        "--upload/--no-upload",
        help="Copy the verified local mirror to the configured Drive root.",
    ),
    config: Path = _CONFIG_OPT,
) -> None:
    """Build the operator-facing results view from a declared sealed run chain."""

    from mining_pipeline.engine.publication.results_upload import ResultsUploadError
    from mining_pipeline.engine.publication.results_view import ResultsViewError

    cfg, _register = load_project(config)
    try:
        result, mirrored, uploaded = _curate_and_upload_results(
            cfg,
            run_id=run_id,
            upload=upload,
            prefer_complete_chain=False,
        )
    except (ResultsUploadError, ResultsViewError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    action = "Created" if result.created else "Verified"
    typer.secho(f"{action} curated results:", fg="green")
    typer.echo(f"  {result.root}")
    typer.echo(
        f"  {len(result.manifest.phases)} phase(s), "
        f"{len(result.manifest.files)} declared result file(s)"
    )
    typer.echo(f"  Source run: {result.manifest.source_run_id}")
    if mirrored is not None:
        mirror_action = "Copied" if mirrored.created else "Verified"
        typer.secho(f"{mirror_action} local results mirror:", fg="green")
        typer.echo(f"  {mirrored.destination}")
    if uploaded is not None:
        upload_action = "Copied" if uploaded.created else "Verified"
        typer.secho(f"{upload_action} Google Drive results:", fg="green")
        typer.echo(f"  {uploaded.destination}")


@app.command("backup-raw")
def backup_raw(
    config: Path = _CONFIG_OPT,
    label: str = typer.Option("v01", "--label", help="Version label for the raw backup folder."),
    overwrite: bool = typer.Option(
        False, "--overwrite", help="Overwrite an existing backup with this label."
    ),
) -> None:
    """Back up the COMPLETE raw archive to MINING_PIPELINE_PUBLISH_ROOT, checksum-verified.

    Creates ``Raw_Archive_Backup_<label>/`` with the full raw tree under ``0_Raw_Data/`` plus the
    Phase-00 checksum register + integrity artifacts, then re-hashes every file against the
    register. Unlike ``publish`` (deliverables only), this deliberately backs up the raw data so
    teammates have an immutable, verifiable copy separate from the working source. Raw stays
    read-only. Run Phase 00 first — it produces the checksum register.
    """
    from mining_pipeline.core.datasets import paths
    from mining_pipeline.engine.publication.publish import PublishError, backup_raw_archive
    from mining_pipeline.engine.storage.storage_roots import PathSafetyError, StorageRoots
    from mining_pipeline.pipeline import baseline_checksum_path

    cfg, _register = load_project(config)
    try:
        publish_root = StorageRoots.from_environment(
            raw_root=cfg.raw_root,
            project_root=cfg.project_root,
        ).require_publish_root()
    except PathSafetyError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    register_csv = baseline_checksum_path(cfg)
    p00 = paths.phase_dir(cfg.output_root, "00")
    prefix = cfg.register_prefix
    inventories = sorted(p00.glob(f"{prefix}_*Input_Master_Inventory.xlsx"))
    integrity = [
        inventories[-1] if inventories else p00 / f"{prefix}_Raw_Input_Master_Inventory.xlsx",
        p00 / f"{prefix}_Raw_Data_Integrity_Log.xlsx",
        p00 / f"{prefix}_Source_Data_Readme.docx",
    ]
    try:
        res = backup_raw_archive(
            cfg.raw_root,
            register_csv,
            publish_root,
            label,
            integrity_files=integrity,
            overwrite=overwrite,
        )
    except PublishError as exc:
        typer.secho(str(exc), fg="red")
        raise typer.Exit(1) from exc
    typer.secho(
        f"Raw backup: {res.files} file(s), {res.verified} verified byte-identical.", fg="green"
    )
    typer.echo(f"  {res.dest}")
    typer.echo("Share that folder in Google Drive to give teammates a verified, immutable copy.")


def _parse_input_run_selectors(selectors: list[str] | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for selector in selectors or []:
        phase_id, separator, run_id = selector.partition("=")
        if separator != "=" or phase_id not in _PHASE_IDS or not run_id or phase_id in result:
            raise SelectionError(
                "Each --input-run must be a unique registered predecessor PHASE=RUN_ID selector."
            )
        result[phase_id] = run_id
    return result


def _parse_phase_mode_selectors(selectors: list[str] | None) -> dict[str, ExecutionMode]:
    result: dict[str, ExecutionMode] = {}
    for selector in selectors or []:
        phase_id, separator, raw_mode = selector.partition("=")
        if separator != "=" or phase_id not in _PHASE_IDS or not raw_mode or phase_id in result:
            raise SelectionError("Each --phase-mode must be a unique selected PHASE=MODE selector.")
        try:
            result[phase_id] = ExecutionMode(raw_mode)
        except ValueError as exc:
            raise SelectionError(f"Unknown execution mode: {raw_mode}") from exc
    return result


@app.command("run")
def run(
    config: Path = _CONFIG_OPT,
    from_: str = typer.Option(None, "--from", help="First phase id (e.g. 00)."),
    to: str = typer.Option(None, "--to", help="Last phase id (e.g. 01)."),
    only: str = typer.Option(None, "--only", help="Comma-separated phase ids (e.g. 00,01)."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Build tree + scaffolding; no raw data needed."
    ),
    override: bool = typer.Option(
        False,
        "--override",
        help="Retired: using this flag fails; supply an exact scoped authorization instead.",
    ),
    resume: str | None = typer.Option(
        None,
        "--resume",
        help="Resume one exact run ID after revalidating all execution identities.",
    ),
    evidence_manifest: list[str] | None = typer.Option(
        None,
        "--evidence-manifest",
        help="Select one immutable evidence manifest ID (repeatable).",
    ),
    input_run: list[str] | None = typer.Option(
        None,
        "--input-run",
        help="Bind an external predecessor phase as PHASE=RUN_ID (repeatable).",
    ),
    phase_mode: list[str] | None = typer.Option(
        None,
        "--phase-mode",
        help="Request a phase purpose as PHASE=MODE (repeatable); defaults are conservative.",
    ),
    authorization: list[Path] | None = typer.Option(
        None,
        "--authorization",
        help="Load one immutable scoped execution-authorization JSON file (repeatable).",
    ),
    upload_results: bool = typer.Option(
        True,
        "--upload-results/--no-upload-results",
        help="After a real run, curate and upload outputs when an upload root is configured.",
    ),
) -> None:
    """Run the selected mining-exploration phases."""
    cfg, register = load_project(config)
    only_list = [s.strip() for s in only.split(",") if s.strip()] if only else None
    try:
        select_phase_ids(from_=from_, to=to, only=only_list)
        input_runs = _parse_input_run_selectors(input_run)
        phase_modes = _parse_phase_mode_selectors(phase_mode)
        manifest = run_pipeline(
            cfg,
            register,
            from_=from_,
            to=to,
            only=only_list,
            dry_run=dry_run,
            override=override,
            run_id=resume,
            resume=resume is not None,
            evidence_manifest_ids=evidence_manifest,
            input_phase_runs=input_runs,
            phase_modes=phase_modes,
            authorization_paths=authorization,
        )
    except _RUN_ERRORS as exc:
        typer.secho(str(exc), fg="red")
        raise typer.Exit(2) from exc
    _echo_manifest(manifest, cfg.runs_root)
    if not manifest.dry_run and (
        cfg.results_mirror_root is not None or cfg.results_upload_root is not None
    ):
        from mining_pipeline.engine.publication.results_upload import ResultsUploadError
        from mining_pipeline.engine.publication.results_view import ResultsViewError

        try:
            results, mirrored, uploaded = _curate_and_upload_results(
                cfg,
                run_id=manifest.run_id,
                upload=upload_results,
            )
        except (ResultsUploadError, ResultsViewError) as exc:
            typer.secho(f"Automatic results upload failed after the run: {exc}", fg="red")
            raise typer.Exit(2) from exc
        typer.echo(f"Curated results: {results.root}")
        if mirrored is not None:
            mirror_action = "Copied" if mirrored.created else "Verified"
            typer.echo(f"{mirror_action} local results mirror: {mirrored.destination}")
        if uploaded is not None:
            upload_action = "Copied" if uploaded.created else "Verified"
            typer.echo(f"{upload_action} Google Drive results: {uploaded.destination}")


def _make_phase_command(phase_id: str, phase_name: str):
    def _cmd(
        config: Path = _CONFIG_OPT,
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Build scaffolding; no raw data needed."
        ),
        override: bool = typer.Option(
            False,
            "--override",
            help="Retired: using this flag fails; supply an exact scoped authorization instead.",
        ),
        evidence_manifest: list[str] | None = typer.Option(
            None,
            "--evidence-manifest",
            help="Select one immutable evidence manifest ID (repeatable).",
        ),
        input_run: list[str] | None = typer.Option(
            None,
            "--input-run",
            help="Bind an external predecessor phase as PHASE=RUN_ID (repeatable).",
        ),
        execution_mode: str | None = typer.Option(
            None,
            "--execution-mode",
            help="Request the phase execution purpose; otherwise use the conservative default.",
        ),
        authorization: list[Path] | None = typer.Option(
            None,
            "--authorization",
            help="Load one immutable scoped execution-authorization JSON file (repeatable).",
        ),
    ) -> None:
        cfg, register = load_project(config)
        try:
            input_runs = _parse_input_run_selectors(input_run)
            requested_mode = (
                {phase_id: ExecutionMode(execution_mode)} if execution_mode is not None else None
            )
            manifest = run_pipeline(
                cfg,
                register,
                only=[phase_id],
                dry_run=dry_run,
                override=override,
                evidence_manifest_ids=evidence_manifest,
                input_phase_runs=input_runs,
                phase_modes=requested_mode,
                authorization_paths=authorization,
            )
        except _PHASE_COMMAND_ERRORS as exc:
            typer.secho(str(exc), fg="red")
            raise typer.Exit(2) from exc
        _echo_manifest(manifest, cfg.runs_root)

    _cmd.__doc__ = f"Run phase {phase_id} - {phase_name}."
    return _cmd


@evidence_app.command("verify")
def verify_evidence(
    manifest_id: list[str] = typer.Option(
        ...,
        "--manifest-id",
        help="Immutable evidence manifest ID to verify (repeatable).",
    ),
    config: Path = _CONFIG_OPT,
) -> None:
    """Reconcile selected evidence manifests with current source authority and bytes."""

    cfg, _register = load_project(config)
    try:
        resolved = EvidenceAuthorityResolver(
            runs_root=cfg.runs_root,
            evidence_root=cfg.evidence_root,
            target_epsg=cfg.target_epsg,
        ).resolve_selected(manifest_id)
    except EvidenceManifestError as exc:
        typer.secho(str(exc), fg="red")
        raise typer.Exit(2) from exc
    typer.echo(f"Verified {len(manifest_id)} evidence manifest(s), {len(resolved)} record(s).")


@evidence_app.command("register-run-layer")
def register_run_layer_evidence(
    source_run: str = typer.Option(..., "--source-run", help="Exact sealed source run ID."),
    artifact_path: str = typer.Option(
        ..., "--artifact-path", help="Run-relative sealed GeoPackage path."
    ),
    layer_name: str = typer.Option(..., "--layer", help="Exact source GeoPackage layer."),
    role: str = typer.Option(..., "--role", help="Explicit evidence role."),
    phase: list[str] = typer.Option(
        ..., "--phase", help="Eligible phase ID (03 or 04; repeatable)."
    ),
    mode: list[str] = typer.Option(..., "--mode", help="Eligible execution mode (repeatable)."),
    target_layer: str | None = typer.Option(
        None, "--target-layer", help="Exact Phase 03 legacy-schema target layer, when applicable."
    ),
    origin: str = typer.Option(
        EvidenceOrigin.HUMAN_DIGITIZED.value,
        "--origin",
        help="deterministic-pipeline or human-digitized.",
    ),
    evidence_id: str | None = typer.Option(None, "--evidence-id"),
    actor: str = typer.Option(
        ...,
        "--actor",
        help="Identity of the person registering this support-evidence role and eligibility.",
    ),
    reason: str = typer.Option(
        ...,
        "--reason",
        help="Auditable reason for registering this exact support-evidence use.",
    ),
    limitation: list[str] | None = typer.Option(
        None, "--limitation", help="Evidence limitation (repeatable)."
    ),
    config: Path = _CONFIG_OPT,
) -> None:
    """Register one exact sealed run layer as support evidence; never as scientific approval."""

    cfg, _register = load_project(config)
    try:
        if not phase or any(value not in {"03", "04"} for value in phase):
            raise ValueError("eligible phases must contain only 03 or 04")
        eligible_phases = cast(tuple[Literal["03", "04"], ...], tuple(phase))
        manifest = register_pipeline_evidence(
            runs_root=cfg.runs_root,
            evidence_root=cfg.evidence_root,
            target_epsg=cfg.target_epsg,
            source_run_id=source_run,
            artifact_path=artifact_path,
            layer_name=layer_name,
            evidence_role=EvidenceRole(role),
            origin=EvidenceOrigin(origin),
            eligible_phases=eligible_phases,
            eligible_modes=tuple(EvidenceExecutionMode(value) for value in mode),
            target_layer_name=target_layer,
            evidence_id=evidence_id,
            limitations=tuple(limitation or ()),
            registered_by=actor,
            registration_reason=reason,
        )
    except (EvidenceManifestError, ValueError) as exc:
        typer.secho(str(exc), fg="red")
        raise typer.Exit(2) from exc
    typer.echo(f"Registered sealed support evidence: {manifest.manifest_id}")
    typer.echo("This record does not claim scientific approval or Phase 04 authority.")


@evidence_app.command("import-local-layer")
def import_local_layer_evidence(
    source: Path = typer.Option(..., "--source", help="Local GeoPackage or shapefile to copy."),
    layer_name: str | None = typer.Option(
        None, "--layer", help="Exact source layer; required for a multi-layer GeoPackage."
    ),
    role: str = typer.Option(..., "--role", help="Explicit evidence role."),
    phase: list[str] = typer.Option(
        ..., "--phase", help="Eligible phase ID (03 or 04; repeatable)."
    ),
    mode: list[str] = typer.Option(..., "--mode", help="Eligible execution mode (repeatable)."),
    target_layer: str | None = typer.Option(
        None, "--target-layer", help="Exact Phase 03 target layer, when applicable."
    ),
    origin: str = typer.Option(
        EvidenceOrigin.HUMAN_DIGITIZED.value,
        "--origin",
        help="deterministic-pipeline or human-digitized.",
    ),
    evidence_id: str | None = typer.Option(None, "--evidence-id"),
    actor: str = typer.Option(..., "--actor", help="Person registering this local evidence."),
    reason: str = typer.Option(..., "--reason", help="Auditable registration reason."),
    limitation: list[str] | None = typer.Option(
        None, "--limitation", help="Evidence limitation (repeatable)."
    ),
    config: Path = _CONFIG_OPT,
) -> None:
    """Copy one local GIS layer into immutable evidence authority and register it."""

    cfg, _register = load_project(config)
    try:
        if not phase or any(value not in {"03", "04"} for value in phase):
            raise ValueError("eligible phases must contain only 03 or 04")
        eligible_phases = cast(tuple[Literal["03", "04"], ...], tuple(phase))
        manifest = register_local_evidence(
            runs_root=cfg.runs_root,
            evidence_root=cfg.evidence_root,
            target_epsg=cfg.target_epsg,
            source_path=source,
            source_layer=layer_name,
            evidence_role=EvidenceRole(role),
            origin=EvidenceOrigin(origin),
            eligible_phases=eligible_phases,
            eligible_modes=tuple(EvidenceExecutionMode(value) for value in mode),
            target_layer_name=target_layer,
            evidence_id=evidence_id,
            limitations=tuple(limitation or ()),
            registered_by=actor,
            registration_reason=reason,
        )
    except (EvidenceManifestError, ValueError) as exc:
        typer.secho(str(exc), fg="red")
        raise typer.Exit(2) from exc
    typer.echo(f"Registered immutable local support evidence: {manifest.manifest_id}")
    typer.echo("The source was copied; this record does not claim scientific approval.")


# Register one command per phase: phase00, phase01, ... phase99.
for _spec in PHASE_SPECS:
    app.command(f"phase{_spec.id}")(_make_phase_command(_spec.id, _spec.name))


def main() -> None:  # pragma: no cover - console-script entry
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
