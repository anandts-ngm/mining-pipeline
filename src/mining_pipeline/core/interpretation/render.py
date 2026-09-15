"""Render every single-band data raster in a tree to a standalone colour GeoTIFF.

The originals stay where they are - these are pictures, and the numbers are still next door.
The tree's shape is kept so two files of the same name stay apart, and each picture's name
says which instrument produced its data, because nothing in the delivered filenames does.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from mining_pipeline.products import raster_render

__all__ = ["RenderTreeResult", "render_tree"]

log = logging.getLogger(__name__)

#: Already colour: rendering a three-band composite through a one-band ramp would destroy it.
SKIP: tuple[str, ...] = ("satellite", "composite", "_rgb", "bedrock")

#: Render every grid onto a common picture cell. The sources are 10 m (campaign grids) and
#: ~25 m (inversion mesh), so an inversion depth slice is 84 x 84 pixels - unreadable on a
#: screen and worse once somebody enlarges it. Resampling adds nothing and every file says so
#: in its own tags; it exists so the picture is usable at the size it will be looked at.
TARGET_CELL_M = 2.0

#: Which instrument produced a grid, from the campaign it belongs to. Nothing in the delivered
#: filenames says this, so a folder of them reads as one survey - which is how the ground
#: campaign came to look absent when 18 of its grids were sitting there.
#: Order matters: the ground patterns are checked before the airborne ones, or every
#: `Ground_Magnetic_*` grid would match "magnetic" and be filed under the wrong instrument.
#: The `block_*` entries are the 3-D inversions, named for the block they inverted.
INSTRUMENTS: tuple[tuple[str, str], ...] = (
    # Merged first: it contains "magnetic" too, and would otherwise be filed under the
    # airborne instrument alone when it is both.
    ("magnetic_merged", "MagArrow+GEM"),
    ("ground_magnetic", "GEM-GSM19W"),
    ("block_ground", "GEM-GSM19W"),
    ("block_mag", "MagArrow"),
    ("magnetic", "MagArrow"),
)


@dataclass(frozen=True)
class RenderTreeResult:
    output_dir: Path
    index: Path
    rendered: int
    skipped: int
    failed: int
    by_role: dict[str, int]
    total_bytes: int


def instrument_for(name: str) -> str:
    lowered = name.casefold()
    for token, label in INSTRUMENTS:
        if token in lowered:
            return label
    return ""


def render_tree(
    source_root: Path,
    output_dir: Path,
    *,
    target_cell_m: float | None = TARGET_CELL_M,
    skip: tuple[str, ...] = SKIP,
) -> RenderTreeResult:
    import rasterio

    source_root = Path(source_root)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    candidates = sorted(
        p
        for p in source_root.rglob("*.tif")
        if not any(token in p.name.casefold() for token in skip)
    )
    log.info("%d candidate raster(s) under %s", len(candidates), source_root)

    done: list[raster_render.RenderedRaster] = []
    skipped: list[tuple[str, str]] = []
    failed: list[tuple[str, str]] = []
    for path in candidates:
        try:
            with rasterio.open(path) as reader:
                bands = reader.count
        except Exception as exc:  # noqa: BLE001 - an unreadable raster is a fact to report
            failed.append((path.name, f"open: {exc}"))
            continue
        if bands != 1:
            skipped.append((path.name, f"{bands} bands - already colour or multi-band"))
            continue
        relative = path.relative_to(source_root)
        instrument = instrument_for(path.name)
        stem = f"{instrument}__{path.stem}" if instrument else path.stem
        destination = output_dir / relative.parent / f"{stem}_colour.tif"
        try:
            result = raster_render.render_rgb(path, destination, target_cell_m=target_cell_m)
        except Exception as exc:  # noqa: BLE001
            failed.append((path.name, f"render: {exc}"))
            continue
        done.append(result)

    by_role: dict[str, int] = {}
    for item in done:
        by_role[item.role] = by_role.get(item.role, 0) + 1
    index = output_dir / "RENDER_INDEX.json"
    index.write_text(
        json.dumps(
            {
                "what": (
                    "colour GeoTIFFs rendered from the single-band data rasters beside them; "
                    "the colour is in the pixels so they open anywhere, and the values are gone"
                ),
                "ramp_standard": "core/color_ramps.ROLES - one ramp per kind of quantity",
                "stretch": {
                    "magnitude/elevation": "2nd-98th percentile",
                    "signed": "symmetric about zero, so the diverging midpoint is zero",
                    "direction": "0-360, the full circle",
                    "hillshade": "greyscale, because shaded relief is light not a quantity",
                },
                "rendered": [
                    {
                        "file": str(item.path.relative_to(output_dir)),
                        "source": item.source.name,
                        "role": item.role,
                        "ramp": item.ramp,
                        "min": item.minimum,
                        "max": item.maximum,
                        "transparent_pixels": item.transparent_pixels,
                    }
                    for item in done
                ],
                "skipped": [{"file": n, "why": w} for n, w in skipped],
                "failed": [{"file": n, "why": w} for n, w in failed],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    total = sum(p.stat().st_size for p in output_dir.rglob("*.tif"))
    log.info("rendered %d; skipped %d; failed %d", len(done), len(skipped), len(failed))
    return RenderTreeResult(
        output_dir=output_dir,
        index=index,
        rendered=len(done),
        skipped=len(skipped),
        failed=len(failed),
        by_role=by_role,
        total_bytes=total,
    )
