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
):
    """Join configured geochemistry and 3-D models; publish collars, QGIS and WebGL."""
    from mining_pipeline.core.interpretation.drill_programme import execute

    execute(spec, output)
