"""Standalone, configurable IP survey processing."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Literal

import typer

ip_app = typer.Typer(no_args_is_help=True, help="DC/IP acquisition, inversion and delivery.")


@ip_app.command("plan")
def plan(
    spec: Path = typer.Option(..., "--spec", exists=True, dir_okay=False),
    output: Path = typer.Option(..., "--output", file_okay=False),
    input_root: Path = typer.Option(..., "--input-root", exists=True, file_okay=False),
    work_root: Path = typer.Option(..., "--work-root", exists=True, file_okay=False),
) -> None:
    """Design target-based IP lines, electrode coordinates, a schedule, maps and QGIS."""
    from mining_pipeline.engine.workflows.ip_plan import execute

    try:
        result = execute(spec, output, input_root=input_root, work_root=work_root)
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.echo(
        f"{result['line_count']} IP lines / {result['line_km']:.2f} km; "
        f"{result['supported_targets_crossed']} supported targets crossed. Delivery: {output}"
    )


@ip_app.command("process")
def process(
    config: Path = typer.Option(..., "--config", exists=True, dir_okay=False),
    output: Path = typer.Option(..., "--output", file_okay=False),
    source: list[Path] | None = typer.Option(None, "--source", exists=True, file_okay=False),
    sections: bool = typer.Option(True, "--sections/--no-sections"),
    three_d: bool = typer.Option(True, "--3d/--no-3d"),
    doi: bool = typer.Option(
        True, "--doi/--no-doi", help="Separate DC and conditional IP reference-model comparisons."
    ),
    sparse_ip: bool = typer.Option(False, "--sparse-ip"),
    sensitivity_ensemble: bool = typer.Option(
        False,
        "--sensitivity-ensemble",
        help="Nine sequential error/regularization scenarios; records fit-qualified model ranges.",
    ),
    data_loss: Literal["l2", "huber"] = typer.Option("l2", "--data-loss"),
    linear_solver: Literal["auto", "scipy", "pardiso"] = typer.Option("auto", "--linear-solver"),
    sensitivity_mode: Literal["dense", "bounded"] = typer.Option(
        "dense", "--sensitivity-mode", help="3-D Jacobian in RAM, or exact disk-backed row blocks."
    ),
    sensitivity_batch_rows: int = typer.Option(
        64, "--sensitivity-batch-rows", min=1, help="Maximum 3-D sensitivity rows per disk block."
    ),
    sensitivity_directory: Path | None = typer.Option(
        None,
        "--sensitivity-directory",
        exists=True,
        file_okay=False,
        help="Parent for owned temporary 3-D sensitivity blocks.",
    ),
    max_iterations: int = typer.Option(40, "--max-iterations", min=1),
    cell_fraction: float = typer.Option(0.5, "--cell-fraction", min=0.1, max=2),
    section_cell_fraction: float = typer.Option(0.25, "--section-cell-fraction", min=0.1, max=2),
    padding: float = typer.Option(1500, "--padding", min=100),
    dc_relative_error: float = typer.Option(0.05, "--dc-relative-error", min=0.001),
    ip_relative_error: float = typer.Option(0.03, "--ip-relative-error", min=0.001),
    ip_noise_floor: float = typer.Option(
        0.2, "--ip-noise-floor", min=0.001, help="Chargeability uncertainty floor, mV/V."
    ),
    line: list[str] | None = typer.Option(None, "--line"),
) -> None:
    """Invert located raw acquisitions and write sections, volume, QC, PDF and QGIS products."""
    from dataclasses import replace

    from mining_pipeline.core.ip import campaign
    from mining_pipeline.core.ip.contracts import InversionSettings, Settings3D
    from mining_pipeline.pipeline import load_project
    from mining_pipeline.products.ip import write_delivery

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    try:
        cfg, register = load_project(config)
        roots = tuple(source) if source else cfg.phase11_ip_roots
        if not roots:
            raise ValueError("Set paths.phase11_ip_source or pass --source")
        common = {
            "doi": doi,
            "sparse_ip": sparse_ip,
            "sensitivity_ensemble": sensitivity_ensemble,
            "data_loss": data_loss,
            "linear_solver": linear_solver,
            "max_iterations": max_iterations,
            "padding_m": padding,
            "dc_relative_error": dc_relative_error,
            "ip_relative_error": ip_relative_error,
            "ip_noise_floor_mv_v": ip_noise_floor,
        }
        result = campaign.process(
            roots,
            output,
            cfg=cfg,
            register=register,
            section_settings=replace(
                InversionSettings(), cell_fraction=section_cell_fraction, **common
            )
            if sections
            else None,
            volume_settings=replace(
                Settings3D(),
                cell_fraction=cell_fraction,
                sensitivity_mode=sensitivity_mode,
                sensitivity_batch_rows=sensitivity_batch_rows,
                sensitivity_directory=str(sensitivity_directory)
                if sensitivity_directory is not None
                else None,
                **common,
            )
            if three_d
            else None,
            line_ids=tuple(line) if line else None,
        )
        write_delivery(
            output,
            prefix=cfg.data_prefix,
            project_name=cfg.project.name,
            epsg=cfg.target_epsg,
            support=result.support,
            sections=result.sections,
            volume=result.volume,
        )
        campaign.write_run_inventory(output, cfg.data_prefix, roots=roots, dem_path=result.dem_path)
        typer.echo(json.dumps(result.fit_status, indent=2))
        typer.echo(f"IP delivery: {output}")
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc


@ip_app.command("report")
def report(
    config: Path = typer.Option(..., "--config", exists=True, dir_okay=False),
    output: Path = typer.Option(..., "--output", exists=True, file_okay=False),
) -> None:
    """Rebuild the PDF and QGIS project from saved numerical products without re-inversion."""
    from mining_pipeline.core.ip.campaign import write_run_inventory
    from mining_pipeline.core.ip.survey import load_ip_support
    from mining_pipeline.core.ip.workflow import load_ip_inversion
    from mining_pipeline.pipeline import load_project
    from mining_pipeline.products.ip import write_delivery

    cfg, _ = load_project(config)
    support = load_ip_support(output, cfg.data_prefix)
    if support is None:
        raise typer.BadParameter("No IP support found in output")
    for path in write_delivery(
        output,
        prefix=cfg.data_prefix,
        project_name=cfg.project.name,
        epsg=cfg.target_epsg,
        support=support,
        sections=load_ip_inversion(output, cfg.data_prefix),
    ):
        typer.echo(str(path))
    typer.echo(str(write_run_inventory(output, cfg.data_prefix)))
