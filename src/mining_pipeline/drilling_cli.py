"""Reusable drill-programme entry point."""

from pathlib import Path

import typer

drilling_app = typer.Typer(
    no_args_is_help=True, help="Rank and deliver rig-constrained exploration holes."
)


@drilling_app.command("inspect-depth")
def inspect_depth(
    scene: Path = typer.Option(..., exists=True, dir_okay=False),
    dem: Path = typer.Option(..., exists=True, dir_okay=False),
    output: Path = typer.Option(..., file_okay=False),
    hole_id: str = typer.Option(...),
    reported_depth: float | None = typer.Option(None),
    model_profile: Path | None = typer.Option(None, exists=True, dir_okay=False),
    intersections: Path | None = typer.Option(None, exists=True, dir_okay=False),
    photo_predictions: Path | None = typer.Option(None, exists=True, dir_okay=False),
):
    """Inspect a planned hole against the existing terrain and model profiles."""
    from mining_pipeline.engine.workflows.drill_depth import execute

    execute(
        scene,
        dem,
        output,
        hole_id=hole_id,
        reported_depth_m=reported_depth,
        model_profile=model_profile,
        intersections=intersections,
        photo_predictions=photo_predictions,
    )
    typer.echo(f"Depth inspection: {output / 'Drill_Depth_Review.html'}")


@drilling_app.command("predict-core")
def predict_core(
    photo_root: Path = typer.Option(..., "--input", exists=True, file_okay=False),
    catalogue: Path = typer.Option(..., exists=True, file_okay=False),
    specification: Path = typer.Option(..., "--spec", exists=True, dir_okay=False),
    model_directory: Path = typer.Option(..., "--model", exists=True, file_okay=False),
    output: Path = typer.Option(..., file_okay=False),
):
    """Retrieve visual reference classes using an already downloaded frozen DINO model."""
    from mining_pipeline.engine.workflows.core_prediction import execute

    result = execute(photo_root, catalogue, specification, model_directory, output)
    typer.echo(f"{result['tiles']} core tiles. Review: {output / 'Core_Prediction_Review.html'}")


@drilling_app.command("log-scene")
def log_scene(
    scene: Path = typer.Option(..., exists=True, dir_okay=False),
    output: Path = typer.Option(..., dir_okay=False),
    specification: Path | None = typer.Option(None, exists=True, dir_okay=False),
    core_photos: list[Path] | None = typer.Option(None, exists=True, file_okay=False),
):
    """Colour exact drill intervals in an existing WebGL scene; reuse its models."""
    from mining_pipeline.engine.workflows.drill_logs import execute

    result = execute(scene, output, specification=specification, core_photos=core_photos)
    typer.echo(f"{result['channels']} channels; {result['interval_spans']} intervals. {output}")


@drilling_app.command("core-photos")
def core_photos(
    input_dir: Path = typer.Option(..., "--input", exists=True, file_okay=False),
    output: Path = typer.Option(..., file_okay=False),
    hole_id: str = typer.Option(
        ..., help="Declared collection identifier; retain tray aliases separately."
    ),
    annotations: Path | None = typer.Option(None, exists=True, dir_okay=False),
    source_manifest: Path | None = typer.Option(None, exists=True, dir_okay=False),
):
    """Normalize core photographs and produce an offline row/depth review catalogue."""
    from mining_pipeline.engine.workflows.core_logging import execute

    result = execute(
        input_dir, output, hole_id=hole_id, annotations=annotations, source_manifest=source_manifest
    )
    typer.echo(
        f"{result['unique_photos']} unique photos; {result['rows']} rows; "
        f"{result['depth_referenced_rows']} depth-referenced rows. Review: {output / 'Core_Photo_Review.html'}"
    )


@drilling_app.command("plan")
def plan(
    spec: Path = typer.Option(..., exists=True, dir_okay=False),
    output: Path = typer.Option(..., file_okay=False),
    reuse_search: bool = typer.Option(
        False, help="Rebuild products from a completed search after verifying its input hashes."
    ),
):
    """Join configured geochemistry and 3-D models; publish collars, QGIS and WebGL."""
    from mining_pipeline.engine.workflows.drill_programme import execute

    execute(spec, output, reuse_search=reuse_search)


@drilling_app.command("refresh")
def refresh(
    delivery: Path = typer.Option(..., exists=True, file_okay=False),
    output: Path = typer.Option(..., file_okay=False),
    options: Path = typer.Option(..., exists=True, dir_okay=False),
    work: Path = typer.Option(..., file_okay=False),
    reuse_search: bool = typer.Option(False),
    publish_only: bool = typer.Option(
        False, help="Publish a completed, input-verified programme without recalculating it."
    ),
):
    """Re-rank trenches and holes and update a delivery using its existing models."""
    from mining_pipeline.phases.exploration_programme import refresh as execute_refresh

    execute_refresh(
        delivery, output, options, work, reuse_search=reuse_search, publish_only=publish_only
    )
