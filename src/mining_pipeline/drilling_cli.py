"""Reusable drill-programme entry point."""

from pathlib import Path

import typer

drilling_app = typer.Typer(
    no_args_is_help=True, help="Rank and deliver rig-constrained exploration holes."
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
    from mining_pipeline.core.interpretation.drill_programme import execute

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
