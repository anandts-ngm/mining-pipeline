"""Additive keyless AI-to-QGIS command group.

Heavy geospatial and provider modules are imported only inside commands so ordinary
configuration loading, legacy runs, and dry runs remain unchanged and offline.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import cast

import typer

ai_app = typer.Typer(
    add_completion=False,
    help="Prepare, ingest, process, and evaluate inspectable AI_DRAFT GIS work.",
    no_args_is_help=True,
)

phase03_ai_app = typer.Typer(
    add_completion=False,
    help="Package validated AI_DRAFT geometry for human Phase 03 review and promotion.",
    no_args_is_help=True,
)
ai_app.add_typer(phase03_ai_app, name="phase03")


def _context(config_path: Path, ai_config_path: Path | None = None):
    from mining_pipeline.config import load_config
    from mining_pipeline.geospatial_ai.path_safety import StorageRoots
    from mining_pipeline.runtime_env import load_repository_env

    load_repository_env(config_path)
    config = load_config(config_path, ai_config_path=ai_config_path)
    return config, StorageRoots.from_environment(
        raw_root=config.raw_root,
        project_root=config.project_root,
    )


def _abort(exc: Exception) -> None:
    typer.secho(str(exc), fg="red", err=True)
    raise typer.Exit(2) from exc


@ai_app.command("snapshot-create")
def snapshot_create(
    run_id: str = typer.Option(..., "--run-id"),
    source_root: Path = typer.Option(..., "--source-root", exists=True, file_okay=False),
    source_root_id: str = typer.Option(..., "--source-root-id"),
    manifest: Path | None = typer.Option(None, "--manifest"),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
) -> None:
    """Create a write-once checksum manifest for a configured protected source root."""

    from mining_pipeline.geospatial_ai.snapshots import SourceRootId, create_snapshot_manifest

    try:
        _config, roots = _context(config)
        destination = (
            manifest or roots.run_directory(run_id, create=True) / "snapshot-manifest.json"
        )
        result = create_snapshot_manifest(
            source_root,
            destination,
            source_root_id=cast(SourceRootId, source_root_id),
            roots=roots,
            run_id=run_id,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    typer.echo(f"Created immutable manifest with {len(result.entries)} entries: {destination}")


@ai_app.command("snapshot-verify")
def snapshot_verify(
    source_root: Path = typer.Option(..., "--source-root", exists=True, file_okay=False),
    source_root_id: str = typer.Option(..., "--source-root-id"),
    manifest: Path = typer.Option(..., "--manifest", exists=True, dir_okay=False),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
) -> None:
    """Re-hash a protected source tree against an immutable snapshot manifest."""

    from mining_pipeline.geospatial_ai.snapshots import SourceRootId, verify_snapshot_manifest

    try:
        _config, roots = _context(config)
        result = verify_snapshot_manifest(
            source_root,
            manifest,
            source_root_id=cast(SourceRootId, source_root_id),
            roots=roots,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    if not result.valid:
        typer.secho(result.model_dump_json(indent=2), fg="red")
        raise typer.Exit(1)
    typer.secho("Snapshot verification passed.", fg="green")


@phase03_ai_app.command("import-snapshot-source")
def phase03_import_snapshot_source(
    source: Path = typer.Option(..., "--source", exists=True, dir_okay=False),
    source_id: str = typer.Option(..., "--source-id"),
    role: str = typer.Option(..., "--role", help="legend or georeferenced-map."),
    actor: str = typer.Option(..., "--actor", help="Person importing the exact source bytes."),
    reason: str = typer.Option(..., "--reason", help="Auditable reason for the snapshot import."),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
) -> None:
    """Copy one exact local Phase 03 source into immutable snapshot storage."""

    from mining_pipeline.geospatial_ai.snapshots import (
        import_phase03_snapshot_source,
    )

    try:
        if role not in {"legend", "georeferenced-map"}:
            raise ValueError("Phase 03 snapshot role must be legend or georeferenced-map")
        _project, roots = _context(config)
        destination, authority = import_phase03_snapshot_source(
            source,
            source_id=source_id,
            role=role,
            imported_by=actor,
            import_reason=reason,
            roots=roots,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    typer.secho("Imported immutable Phase 03 snapshot source.", fg="green")
    typer.echo(f"Source ID: {authority.source_id}")
    typer.echo(f"SHA-256: {authority.original_sha256}")
    typer.echo(
        f"Configured path: {destination.relative_to(roots.require_snapshot_root()).as_posix()}"
    )


@ai_app.command("prepare")
def prepare(
    source: Path = typer.Option(..., "--source", exists=True, dir_okay=False),
    run_id: str = typer.Option(..., "--run-id"),
    task: str = typer.Option("geological-feature-proposal", "--task"),
    provider: str | None = typer.Option(None, "--provider"),
    model: str | None = typer.Option(None, "--model"),
    reasoning_effort: str | None = typer.Option(None, "--reasoning-effort"),
    tile_size: int = typer.Option(1024, "--tile-size", min=1),
    overlap: int = typer.Option(128, "--overlap", min=0),
    page_number: int = typer.Option(1, "--page-number", min=1),
    render_scale: float = typer.Option(1.0, "--render-scale", min=0.01),
    estimated_cost: float = typer.Option(0.0, "--estimated-cost", min=0),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
    ai_config: Path | None = typer.Option(
        None,
        "--ai-config",
        exists=True,
        dir_okay=False,
        help="Optional standalone AI profile; never contains credentials.",
    ),
) -> None:
    """Render a source and create an inspectable request package without executing AI."""

    from mining_pipeline.ai.contracts import TaskType
    from mining_pipeline.geospatial_ai.requests import (
        PreparedProvider,
        PreparedReasoningEffort,
        prepare_request_package,
    )
    from mining_pipeline.geospatial_ai.tiles import TileParameters

    try:
        project, roots = _context(config, ai_config)
        directory, package = prepare_request_package(
            source,
            roots=roots,
            run_id=run_id,
            task_type=TaskType(task.replace("-", "_")),
            target_crs=project.crs.target_authority,
            provider=cast(PreparedProvider, provider or project.ai.provider.value),
            model=model or project.ai.provider_model,
            reasoning_effort=cast(
                PreparedReasoningEffort | None,
                reasoning_effort
                or (
                    project.ai.reasoning_effort.value
                    if project.ai.reasoning_effort is not None
                    else None
                ),
            ),
            reasoning_mode=(
                project.ai.reasoning_mode.value if project.ai.reasoning_mode is not None else None
            ),
            text_verbosity=(
                project.ai.text_verbosity.value if project.ai.text_verbosity is not None else None
            ),
            store_response=project.ai.store_responses,
            tile_parameters=TileParameters(width=tile_size, height=tile_size, overlap=overlap),
            estimated_cost_usd=Decimal(str(estimated_cost)),
            page_number=page_number,
            render_scale=render_scale,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    typer.echo(f"Prepared request package: {directory}")
    typer.echo(f"Fingerprint: {package.request_fingerprint}")
    typer.echo("No provider was contacted.")


@ai_app.command("approve-egress")
def approve_egress(
    package: Path = typer.Option(..., "--package", exists=True, file_okay=False),
    approved_by: str = typer.Option(..., "--approved-by"),
    note: str = typer.Option(..., "--note"),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
) -> None:
    """Record one source-egress approval after inspecting an exact prepared package."""

    from mining_pipeline.geospatial_ai.requests import approve_request_package_egress

    try:
        _project, roots = _context(config)
        output = approve_request_package_egress(
            package,
            roots=roots,
            approved_by=approved_by,
            note=note,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    typer.echo(f"Recorded immutable source-egress approval: {output}")


@ai_app.command("execute")
def execute(
    package: Path = typer.Option(..., "--package", exists=True, file_okay=False),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
    ai_config: Path | None = typer.Option(
        None,
        "--ai-config",
        exists=True,
        dir_okay=False,
        help="Optional standalone AI profile; never contains credentials.",
    ),
) -> None:
    """Execute one approved prepared package through the configured optional provider."""

    from mining_pipeline.geospatial_ai.execution import execute_request_package

    try:
        project, roots = _context(config, ai_config)
        output = execute_request_package(package, config=project.ai, roots=roots)
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    typer.echo(f"Saved provider response: {output}")


@ai_app.command("ingest-response")
def ingest_response(
    package: Path = typer.Option(..., "--package", exists=True, file_okay=False),
    response: Path = typer.Option(..., "--response", exists=True, dir_okay=False),
    recover_late_response: bool = typer.Option(
        False,
        "--recover-late-response",
        help=(
            "Reconcile a response that arrived after this exact job was marked failed by a "
            "local command timeout."
        ),
    ),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
) -> None:
    """Validate an externally supplied response without claiming local provider execution."""

    from mining_pipeline.geospatial_ai.responses import ingest_saved_response

    try:
        _project, roots = _context(config)
        output, record = ingest_saved_response(
            package,
            response,
            roots=roots,
            recover_late_response=recover_late_response,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    typer.echo(f"Validated saved response: {output}")
    typer.echo(f"Imported without current execution: {record.imported_without_current_execution}")


@ai_app.command("process-response")
def process_response(
    package: Path = typer.Option(..., "--package", exists=True, file_okay=False),
    response: Path = typer.Option(..., "--response", exists=True, dir_okay=False),
    repair: bool = typer.Option(False, "--repair"),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
) -> None:
    """Transform a validated response into an AI_DRAFT GeoPackage and QGIS project."""

    from mining_pipeline.geospatial_ai.draft_gpkg import process_validated_response
    from mining_pipeline.geospatial_ai.qgis_output import write_ai_draft_qgz
    from mining_pipeline.geospatial_ai.requests import load_request_package, verify_package_source

    try:
        project, roots = _context(config)
        manifest = load_request_package(package)
        gpkg = process_validated_response(
            package,
            response,
            roots=roots,
            expected_target_crs=project.crs.target_authority,
            repair=repair,
        )
        source = verify_package_source(manifest, roots=roots)
        qgz = write_ai_draft_qgz(
            gpkg.with_suffix(".qgz"),
            gpkg=gpkg,
            source_raster=source,
            epsg=project.target_epsg,
            roots=roots,
            run_id=manifest.request.run_id,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    typer.echo(f"AI_DRAFT GeoPackage: {gpkg}")
    typer.echo(f"Portable QGIS project: {qgz}")


@ai_app.command("evaluate")
def evaluate(
    run_id: str = typer.Option(..., "--run-id"),
    candidate: Path = typer.Option(..., "--candidate", exists=True, dir_okay=False),
    reference: Path = typer.Option(..., "--reference", exists=True, dir_okay=False),
    layers: str = typer.Option(..., "--layers", help="Comma-separated layer names."),
    match_distance: float = typer.Option(..., "--match-distance", min=0),
    line_buffer: float = typer.Option(..., "--line-buffer", min=0),
    minimum_iou: float = typer.Option(..., "--minimum-iou", min=0, max=1),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
) -> None:
    """Compare draft layers with an untracked reference dataset under the eval root."""

    from mining_pipeline.geospatial_ai.evaluation import EvaluationSettings, evaluate_geopackages

    selected = tuple(item.strip() for item in layers.split(",") if item.strip())
    if not selected:
        _abort(ValueError("at least one evaluation layer is required"))
    try:
        _project, roots = _context(config)
        json_path, csv_path = evaluate_geopackages(
            candidate,
            reference,
            layers=selected,
            settings=EvaluationSettings(
                match_distance=match_distance,
                line_buffer=line_buffer,
                minimum_iou=minimum_iou,
            ),
            roots=roots,
            run_id=run_id,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    typer.echo(f"Evaluation JSON: {json_path}")
    typer.echo(f"Evaluation CSV: {csv_path}")


@ai_app.command("inspect-job")
def inspect_job(
    run_id: str = typer.Option(..., "--run-id"),
    job_id: str = typer.Option(..., "--job-id"),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
) -> None:
    """Inspect append-only execution-bookkeeping events for one job."""

    from mining_pipeline.geospatial_ai.ledger import AIJobLedger

    try:
        _project, roots = _context(config)
        run_directory = roots.run_directory(run_id)
        ledger = AIJobLedger(run_directory / "ai_jobs.sqlite", roots=roots, run_id=run_id)
        view = ledger.inspect(job_id)
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    typer.echo(view.model_dump_json(indent=2))


@phase03_ai_app.command("import-ai-draft")
def phase03_import_ai_draft(
    run_id: str = typer.Option(..., "--run-id"),
    draft: Path = typer.Option(..., "--draft", exists=True, dir_okay=False),
    review_package: Path = typer.Option(..., "--review-package", file_okay=False),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
) -> None:
    """Create an isolated Phase 03 QGIS review package from one authoritative AI draft."""

    from mining_pipeline.core import naming, paths
    from mining_pipeline.geospatial_ai.phase03_handoff import import_ai_draft_review_package

    try:
        project, roots = _context(config)
        evidence_directory = (
            paths.phase_dir(project.output_root, "03") / "09_Geological_Evidence_Layers_GPKG"
        )
        expected_name = naming.data_name(
            project.data_prefix,
            "Geological_Evidence_Layers",
            version=1,
            ext="gpkg",
        )
        existing = evidence_directory / expected_name
        manifest = import_ai_draft_review_package(
            draft,
            review_package,
            roots=roots,
            run_id=run_id,
            expected_target_crs=project.crs.target_authority,
            existing_evidence=existing if existing.is_file() else None,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    typer.echo(f"Phase 03 review package: {review_package}")
    typer.echo(f"Review package ID: {manifest.package_id}")
    typer.echo("Original AI_DRAFT and authoritative Phase 03 evidence were not modified.")


@phase03_ai_app.command("prepare-source")
def phase03_prepare_source(
    source: Path = typer.Option(..., "--source", exists=True, dir_okay=False),
    run_id: str = typer.Option(..., "--run-id"),
    provider: str | None = typer.Option(None, "--provider"),
    model: str | None = typer.Option(None, "--model"),
    reasoning_effort: str | None = typer.Option(None, "--reasoning-effort"),
    tile_size: int = typer.Option(1024, "--tile-size", min=1),
    overlap: int = typer.Option(128, "--overlap", min=0),
    page_number: int = typer.Option(1, "--page-number", min=1),
    render_scale: float = typer.Option(1.0, "--render-scale", min=0.01),
    estimated_cost: float = typer.Option(0.0, "--estimated-cost", min=0),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
    ai_config: Path | None = typer.Option(
        None,
        "--ai-config",
        exists=True,
        dir_okay=False,
        help="Optional standalone AI profile; never contains credentials.",
    ),
) -> None:
    """Prepare locked legend and feature-proposal packages for one Phase 03 source."""

    from mining_pipeline.geospatial_ai.phase03_source_workflow import (
        prepare_phase03_source_workflow,
    )
    from mining_pipeline.geospatial_ai.requests import (
        PreparedProvider,
        PreparedReasoningEffort,
    )
    from mining_pipeline.geospatial_ai.tiles import TileParameters

    try:
        project, roots = _context(config, ai_config)
        output, manifest = prepare_phase03_source_workflow(
            source,
            roots=roots,
            run_id=run_id,
            target_crs=project.crs.target_authority,
            provider=cast(PreparedProvider, provider or project.ai.provider.value),
            model=model or project.ai.provider_model,
            reasoning_effort=cast(
                PreparedReasoningEffort | None,
                reasoning_effort
                or (
                    project.ai.reasoning_effort.value
                    if project.ai.reasoning_effort is not None
                    else None
                ),
            ),
            reasoning_mode=(
                project.ai.reasoning_mode.value if project.ai.reasoning_mode is not None else None
            ),
            text_verbosity=(
                project.ai.text_verbosity.value if project.ai.text_verbosity is not None else None
            ),
            store_response=project.ai.store_responses,
            tile_parameters=TileParameters(width=tile_size, height=tile_size, overlap=overlap),
            estimated_cost_usd=Decimal(str(estimated_cost)),
            page_number=page_number,
            render_scale=render_scale,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    typer.echo(f"Phase 03 source workflow: {output}")
    typer.echo(f"Workflow ID: {manifest.workflow_id}")
    typer.echo("No provider was contacted.")


@phase03_ai_app.command("run-ai-first")
def phase03_run_ai_first(
    run_id: str = typer.Option(..., "--run-id", help="Exact sealed Phase 00-03/04 run ID."),
    ai_run_id: str | None = typer.Option(
        None,
        "--ai-run-id",
        help="Optional retry-attempt ID; a fresh UUIDv7 is generated by default.",
    ),
    approved_by: str | None = typer.Option(
        None,
        "--approved-by",
        help="Named person authorizing the configured source package egress.",
    ),
    approval_note: str = typer.Option(
        "Run-scoped approval for the configured Phase 03 AI-first source packages.",
        "--approval-note",
    ),
    source_id: list[str] | None = typer.Option(
        None,
        "--source-id",
        help=(
            "Configured source ID to execute; repeatable. Required when the profile contains "
            "multiple sources."
        ),
    ),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
    ai_config: Path | None = typer.Option(
        None,
        "--ai-config",
        exists=True,
        dir_okay=False,
        help="AI profile; defaults to sibling ai.openai.yaml when that file exists.",
    ),
) -> None:
    """Execute configured Phase 03 AI tasks and build source-specific QGIS reviews."""

    from mining_pipeline.geospatial_ai.ai_first import (
        run_phase03_ai_first,
        run_phase03_ai_first_batch,
    )

    try:
        resolved_ai_config = ai_config
        if resolved_ai_config is None:
            candidate = config.with_name("ai.openai.yaml")
            if candidate.is_file():
                resolved_ai_config = candidate
        project, _roots = _context(config, resolved_ai_config)
        if not (approved_by or "").strip():
            raise ValueError("AI-first Phase 03 requires --approved-by for this exact run")
        workflow = project.ai.phase03_workflow
        if workflow is None:
            raise ValueError("AI-first Phase 03 sources are not configured")
        if source_id:
            selected_ids = tuple(source_id)
        elif len(workflow.configured_sources) == 1:
            selected_ids = (workflow.configured_sources[0].source_id,)
        else:
            raise ValueError(
                "AI profile contains multiple Phase 03 sources; select each intended source "
                "with --source-id"
            )
        if len(selected_ids) != len(set(selected_ids)):
            raise ValueError("--source-id values must be unique")
        if len(selected_ids) == 1:
            output, manifest = run_phase03_ai_first(
                project,
                pipeline_run_id=run_id,
                ai_run_id=ai_run_id,
                approved_by=cast(str, approved_by),
                approval_note=approval_note,
                source_id=selected_ids[0],
            )
            run_directory = project.runs_root / manifest.ai_run_id
            typer.secho("AI-first Phase 03 completed.", fg="green")
            typer.echo(f"Pipeline run: {manifest.pipeline_run_id}")
            typer.echo(f"AI attempt: {manifest.ai_run_id}")
            typer.echo(f"Manifest: {output}")
            typer.echo(f"Review package: {run_directory / manifest.review_package_path}")
            typer.echo(
                f"Integrated QGIS project: {run_directory / manifest.integrated_project_path}"
            )
            return
        output, batch = run_phase03_ai_first_batch(
            project,
            pipeline_run_id=run_id,
            batch_run_id=ai_run_id,
            approved_by=cast(str, approved_by),
            approval_note=approval_note,
            source_ids=selected_ids,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    typer.secho("AI-first Phase 03 batch completed.", fg="green")
    typer.echo(f"Pipeline run: {batch.pipeline_run_id}")
    typer.echo(f"Batch manifest: {output}")
    for session in batch.sessions:
        typer.echo(f"{session.source_id}: AI attempt {session.ai_run_id}")
        typer.echo(f"  Review package: {project.runs_root / session.review_package_path}")
        typer.echo(f"  QGIS project: {project.runs_root / session.integrated_project_path}")


@phase03_ai_app.command("review-overlaps")
def phase03_review_overlaps(
    draft: Path = typer.Option(..., "--draft", exists=True, dir_okay=False),
    run_id: str = typer.Option(..., "--run-id"),
    output: Path = typer.Option(..., "--output", dir_okay=False),
    duplicate_threshold: float = typer.Option(0.8, "--duplicate-threshold", min=0, max=1),
    conflict_threshold: float = typer.Option(0.2, "--conflict-threshold", min=0, max=1),
    continuity_tolerance: float = typer.Option(0.0, "--continuity-tolerance", min=0),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
) -> None:
    """Report duplicate, conflicting, and possibly continuous draft features without editing."""

    from mining_pipeline.geospatial_ai.phase03_source_workflow import (
        review_phase03_draft_overlaps,
    )

    try:
        _project, roots = _context(config)
        report = review_phase03_draft_overlaps(
            draft,
            roots=roots,
            run_id=run_id,
            output=output,
            duplicate_overlap_threshold=duplicate_threshold,
            conflict_overlap_threshold=conflict_threshold,
            continuity_tolerance=continuity_tolerance,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    typer.echo(f"Phase 03 overlap review: {output}")
    typer.echo(f"Review report ID: {report.report_id}")
    typer.echo(f"Human resolution required: {report.review_required}")


@phase03_ai_app.command("promote-reviewed")
def phase03_promote_reviewed(
    review_package: Path = typer.Option(..., "--review-package", exists=True, file_okay=False),
    output: Path = typer.Option(..., "--output", dir_okay=False),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
) -> None:
    """Promote only explicitly accepted human-reviewed features into standalone evidence."""

    from mining_pipeline.geospatial_ai.phase03_handoff import promote_reviewed_evidence

    try:
        project, roots = _context(config)
        result = promote_reviewed_evidence(
            review_package,
            output,
            roots=roots,
        )
        from mining_pipeline.core.evidence_manifest import register_phase03_promotion_evidence

        evidence_manifest = register_phase03_promotion_evidence(
            output=result.output,
            audit_ledger=result.audit_ledger,
            runs_root=project.runs_root,
            evidence_root=project.evidence_root,
            target_epsg=project.target_epsg,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    action = "Created" if result.created else "Verified existing"
    typer.echo(f"{action} accepted Phase 03 evidence: {result.output}")
    typer.echo(f"Promoted features: {len(result.promoted_feature_ids)}")
    typer.echo(f"Append-only promotion audit: {result.audit_ledger}")
    typer.echo(f"Accepted-evidence manifest: {evidence_manifest.manifest_id}")


@phase03_ai_app.command("build-run-review")
def phase03_build_run_review(
    pipeline_run_id: str = typer.Option(..., "--pipeline-run-id"),
    ai_run_id: str = typer.Option(..., "--ai-run-id"),
    review_package: list[Path] = typer.Option(
        ...,
        "--review-package",
        exists=True,
        file_okay=False,
        help="Repeat for each validated Phase 03 AI review package in the AI run.",
    ),
    output: Path = typer.Option(..., "--output", dir_okay=False),
    config: Path = typer.Option("config/areas/buduunkhad.yaml", "--config", "-c"),
) -> None:
    """Build one QGIS review view over sealed Phase 01-03 and AI proposal layers."""

    from mining_pipeline.geospatial_ai.integrated_review import (
        build_integrated_phase03_review_project,
    )

    try:
        project, roots = _context(config)
        result = build_integrated_phase03_review_project(
            runs_root=project.runs_root,
            pipeline_run_id=pipeline_run_id,
            ai_run_id=ai_run_id,
            review_packages=tuple(review_package),
            output=output,
            roots=roots,
            target_epsg=project.target_epsg,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        _abort(exc)
    typer.echo(f"Integrated Phase 03 QGIS review project: {result}")
    typer.echo("Sealed pipeline results remain read-only; AI review layers remain proposals.")
