"""Configured pXRF screening and delivery updates."""

from pathlib import Path

import typer

pxrf_app = typer.Typer(no_args_is_help=True, help="pXRF ingestion, sample screening and QA/QC.")


@pxrf_app.command("process")
def process(
    spec: Path = typer.Option(..., exists=True, dir_okay=False),
    output: Path = typer.Option(..., file_okay=False),
    input_root: Path | None = typer.Option(None, exists=True, file_okay=False),
) -> None:
    """Write samples, controls, screening, styled GeoPackage, QGIS and PDF from a campaign."""
    from mining_pipeline.core.geochemistry.pxrf_campaign import load_spec, process_campaign
    from mining_pipeline.products.pxrf import write_delivery

    try:
        result = write_delivery(process_campaign(load_spec(spec, input_root=input_root)), output)
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.echo(f"{result['samples']} samples; {len(result['layers'])} layers. Delivery: {output}")


@pxrf_app.command("refresh")
def refresh(
    spec: Path = typer.Option(..., exists=True, dir_okay=False),
    delivery_spec: Path = typer.Option(..., exists=True, dir_okay=False),
    base: Path = typer.Option(..., exists=True, file_okay=False),
    output: Path = typer.Option(..., file_okay=False),
    input_root: Path | None = typer.Option(None, exists=True, file_okay=False),
) -> None:
    """Add pXRF products and layers to a new copy of a completed delivery; retain its models."""
    from mining_pipeline.core.geochemistry.pxrf_campaign import load_spec, process_campaign
    from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import RefreshSpec
    from mining_pipeline.engine.publication.delivery_refresh import (
        clone_delivery,
        contained,
        seal_refresh,
    )
    from mining_pipeline.products.pxrf import scene_overlays, write_delivery
    from mining_pipeline.products.qgis_merge import add_group
    from mining_pipeline.products.qgis_project import read_qgz_layers
    from mining_pipeline.products.scene_update import update_overlays
    from mining_pipeline.strict_json import load_json

    try:
        layout = RefreshSpec.model_validate(load_json(delivery_spec))
        base, output = base.resolve(), output.resolve()
        for relative in layout.scenes + layout.qgis_projects:
            if not contained(base, relative).is_file():
                raise ValueError(f"refresh target does not exist: {relative}")
        if contained(base, layout.product_directory).exists():
            raise ValueError("choose a new product directory for this refresh")
        data = process_campaign(load_spec(spec, input_root=input_root))
        previous = clone_delivery(base, output)
        products = contained(output, layout.product_directory)
        result = write_delivery(data, products)
        details = {"pxrf": result, "scenes": {}, "projects": {}}
        for relative in layout.scenes:
            details["scenes"][relative.as_posix()] = update_overlays(
                contained(output, relative),
                scene_overlays(data),
                epsg=data.spec.epsg,
                replace_prefixes=layout.replace_overlay_prefixes,
            )
        for relative in layout.qgis_projects:
            details["projects"][relative.as_posix()] = add_group(
                contained(output, relative),
                products / "pXRF_Field_Screening.qgz",
                replace_groups=layout.replace_qgis_groups,
            )
        for project in output.rglob("*.qgz"):
            for layer in read_qgz_layers(project):
                source = Path(layer["datasource"].split("|")[0])
                resolved = (project.parent / source).resolve()
                if (
                    source.is_absolute()
                    or not resolved.is_relative_to(output)
                    or not resolved.is_file()
                ):
                    raise ValueError(
                        f"QGIS datasource is missing or outside delivery: {project.name}: {source}"
                    )
        result = seal_refresh(
            base,
            output,
            previous,
            changed={p.as_posix() for p in layout.scenes + layout.qgis_projects},
            details=details,
        )
    except (OSError, ValueError, KeyError) as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(2) from exc
    typer.echo(
        f"pXRF refreshed; {result['preserved_files']} existing files unchanged. Delivery: {output}"
    )
