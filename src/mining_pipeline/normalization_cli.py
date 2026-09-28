"""Build inspectable observation datasets without running inversions or interpretation."""

import json
from pathlib import Path
from typing import Literal

import typer


def normalize_data(
    domain: Literal[
        "ip", "pxrf", "assays", "sampling", "drilling", "ground-magnetics", "magnetic-base"
    ],
    source: Path = typer.Argument(..., exists=True),
    cache_root: Path | None = typer.Option(
        None,
        "--cache-root",
        help="Dataset output root; defaults to MINING_PIPELINE_NORMALIZED_CACHE or the user cache.",
    ),
    projected_epsg: int | None = typer.Option(None, help="Declared pXRF projected coordinate CRS."),
    native_unit: str | None = typer.Option(
        None, help="Declared pXRF native units where the export omits them."
    ),
    sheet: str | None = typer.Option(None, help="Explicit pXRF native-table sheet."),
) -> None:
    """Supported acquisition → validated Parquet tables, with no numerical reprocessing."""
    from mining_pipeline.core.geochemistry.assay_lab import AssayLabError
    from mining_pipeline.core.geochemistry.pxrf import PXRFError
    from mining_pipeline.core.geochemistry.rock_sampling import RockSamplingError

    from .core.drilling.normalization import normalize_drilling
    from .core.geochemistry.normalization import (
        normalize_assays,
        normalize_pxrf,
        normalize_sampling,
    )
    from .core.ip.normalization import normalize_ip
    from .core.magnetics.contracts import MagneticCampaignError
    from .core.magnetics.ground_normalization import normalize_base, normalize_ground

    try:
        if domain == "pxrf":
            data = normalize_pxrf(
                source,
                cache_root=cache_root,
                projected_epsg=projected_epsg,
                native_unit=native_unit,
                sheet_name=sheet,
                native_table=sheet is not None,
            )
        else:
            if projected_epsg is not None or native_unit is not None or sheet is not None:
                raise ValueError("pXRF declarations are only applicable to the pxrf adapter")
            reader = {
                "ip": normalize_ip,
                "assays": normalize_assays,
                "sampling": normalize_sampling,
                "drilling": normalize_drilling,
                "ground-magnetics": normalize_ground,
                "magnetic-base": normalize_base,
            }[domain]
            data = reader(source, cache_root=cache_root)
    except (
        ValueError,
        OSError,
        AssayLabError,
        PXRFError,
        RockSamplingError,
        MagneticCampaignError,
    ) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(
        json.dumps(
            {
                "family": data.family,
                "dataset": str(data.directory),
                "cache_reused": data.cache_reused,
                "tables": {name: len(frame) for name, frame in data.tables.items()},
            },
            indent=2,
        )
    )
