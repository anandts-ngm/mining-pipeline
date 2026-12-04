"""The 2-D grids of a magnetics run as ground images of the licence's 3-D view, as the magnetics
package draws them: each grid a surface drawn from its values between its cells' centres, in its
quantity's palette and stretch, contoured at the package's levels, with the same contours as an
outline layer beside it. Moved out of ``products.licence_scene``, whose ``legend``,
``layer_area`` and ``covered_area`` place and describe each image.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.products.licence_scene import covered_area, layer_area, legend
from mining_pipeline.products.scene_value_drape import DrapeContours, surface_drape

__all__ = [
    "CONTOUR_LABEL",
    "INDEX_LABEL",
    "MAGNETIC_DRAPE_GRIDS",
    "MAGNETIC_SURVEYS",
    "MERGED_SURVEYS",
    "magnetic_contours",
    "magnetic_field_drapes",
    "magnetic_outline",
]

#: The 2-D grids of a magnetics run the view lays on the ground, in this order, whichever the run
#: writes (``core.magnetics.interpretation.GRID_PRODUCTS``): the residual total magnetic
#: intensity (the total field less IGRF), its reduction to the pole, the first vertical
#: derivative, the tilt derivative and the analytic signal amplitude.
MAGNETIC_DRAPE_GRIDS = (
    "residual_tmi",
    "reduced_to_pole",
    "first_vertical_derivative",
    "tilt_derivative",
    "analytic_signal",
)
#: The surveys a run's grids are drawn from, the first a run gridded: the merged field, else the
#: flown survey, else the walking survey. A walking grid's name also ends in the flown grid's
#: suffix, so a flown grid is one that is not the walking grid.
MAGNETIC_SURVEYS = (
    ("_Magnetic_Merged_", "merged field"),
    ("_Magnetic_", "flown survey"),
    ("_Ground_Magnetic_", "walking survey"),
)
#: A merged field is named by what it merges, which its grids' tags record
#: (``merged_bins_ground``, the walking survey's share of the merge), as the run's sheets and the
#: magnetics package name it; a merged grid without that tag keeps the plain ``merged field``.
MERGED_SURVEYS = {True: "merged flown and walking field", False: "merged field of the flown blocks"}


def _grid_content(product: str, grid: np.ndarray, transform, crs) -> str:
    """A digest of what a magnetic grid shows: its product, its cells (missing cells as NaN) and
    where they lie."""

    import hashlib

    digest = hashlib.sha256()
    digest.update(product.encode())
    digest.update(str(grid.shape).encode())
    digest.update(np.ascontiguousarray(grid, dtype="<f8").tobytes())
    digest.update(repr(tuple(transform)[:6]).encode())
    digest.update(str(crs.to_wkt() if crs is not None else "").encode())
    return digest.hexdigest()


def magnetic_field_drapes(
    run: Path,
    label: str,
    seen: set[str] | None = None,
    areas: Sequence[tuple[str, Any]] = (),
    outlines: list[tuple[dict, dict]] | None = None,
) -> list[dict]:
    """The ground images of the 2-D grids a magnetics run wrote (``MAGNETIC_DRAPE_GRIDS``) from
    its first gridded survey (``MAGNETIC_SURVEYS``), each in its quantity's palette and stretch as
    the magnetics package draws it (``magnetic_grids.scale``), named by its quantity and unit,
    grouped by its survey (``group``; a merged field by what it merges, ``MERGED_SURVEYS``) and
    recording its run (``run_id``, which its legend's note also names).

    A merged field's cells its run marked as interpolated rather than measured (its inferred-cell
    mask, ``magnetic_maps.inferred_cells``) are left blank and its colour stretch is taken from
    the measured cells alone, as the run's sheets and the magnetics package draw it, and its
    legend's note says so; a run that wrote no mask, or whose mask marks no cell, is drawn as its
    grids hold it.

    Every image of the run is placed in one of the view's ``areas`` (``area``) by the cells its
    first grid draws (``covered_area``), else in the area holding its whole extent, else none, so
    the page lists it under that area's heading or licence-wide.

    A grid whose content ``seen`` already holds (the same field another run of the view wrote, as
    each area's 3-D run and a licence-wide 3-D run write the licence's walking grids again) is
    drawn once, from the first run given. Content is the grid's cells as written, their
    georeferencing and the product, not the file's bytes: runs of different code write the same
    cells under different metadata tags.

    Each image is a surface (``ImageKind.SURFACE``, the owner's decision of 2 December 2026): a
    magnetic grid is an interpolated continuous surface, so the page draws it from its values
    between its cells' centres, contoured as the magnetics package contours it
    (:func:`magnetic_contours`, ``scene_value_drape``). Where ``outlines`` is a list, each drawn
    grid's contours as the magnetics package draws them (``magnetic_grids.grid_contours``) are
    appended to it as an outline layer beside its image, (image, layer), for the caller to name
    once the images' headings are final; the layer is hidden when the page opens and names the
    image whose contours it draws (``contours_of``), so the page leaves it undrawn over that
    image while it draws the same contours on the image itself."""

    import rasterio
    from shapely.geometry import box

    from mining_pipeline.core.datasets.values import as_float
    from mining_pipeline.core.magnetics.interpretation import grid_product
    from mining_pipeline.products import magnetic_grids, magnetic_maps

    seen = set() if seen is None else seen
    walking = MAGNETIC_SURVEYS[-1][0]
    merged = MAGNETIC_SURVEYS[0][0]

    def written(marker: str) -> dict[str, Path]:
        return {
            product: path
            for product in MAGNETIC_DRAPE_GRIDS
            if (
                path := next(
                    (
                        candidate
                        for candidate in sorted(Path(run).glob(f"*{marker}{product}_v01.tif"))
                        if marker == walking or f"{walking}{product}_v01" not in candidate.name
                    ),
                    None,
                )
            )
            is not None
        }

    marker, survey, grids = next(
        (
            (marker, survey, grids)
            for marker, survey in MAGNETIC_SURVEYS
            if (grids := written(marker))
        ),
        ("", "", {}),
    )
    found = []
    area: str | None = None
    for index, (product, path) in enumerate(grids.items()):
        with rasterio.open(path) as source:
            grid = source.read(1, masked=True).filled(np.nan).astype(float)
            bounds, transform, tags = source.bounds, source.transform, source.tags()
            digest = _grid_content(product, grid, transform, source.crs)
        note = f"{path.name} of run {label}, as the magnetics package draws it, between the cell centres."
        if marker == merged:
            ground = as_float(tags.get("merged_bins_ground"))
            if np.isfinite(ground):
                survey = MERGED_SURVEYS[bool(ground > 0)]
            # The run names its merged grids <prefix>_Phase11_Magnetic_Merged_<product>_v01.tif
            # and their mask after the same prefix (magnetic_maps.merged_support_paths).
            prefix = path.name.removesuffix(f"_Phase11{marker}{product}_v01.tif")
            mask, _ = magnetic_maps.merged_support_paths(path.parent, prefix)
            blank = magnetic_maps.inferred_cells(
                mask if mask.is_file() else None, grid.shape, transform
            )
            if blank is not None and blank.any():
                grid[blank] = np.nan
                note = " ".join(filter(None, (note, magnetic_maps.inferred_note(tags))))
        extent = [bounds.left, bounds.bottom, bounds.right, bounds.top]
        if index == 0:
            area = layer_area(
                areas,
                declared=covered_area(np.isfinite(grid), transform, areas),
                within=box(*extent),
            )
        if digest in seen:
            continue
        seen.add(digest)
        scale = magnetic_grids.scale(product, grid)
        described = grid_product(product)
        key = f"magnetics:{label}:{product}"
        image = {
            "name": f"{described.title} ({described.unit})",
            "group": survey,
            **({"area": area} if area is not None else {}),
            "run_id": label,
            "extent": extent,
            # A GeoTIFF band is north-row-first, as the drape's values are, and each cell of
            # the grid is one of them.
            **surface_drape(
                grid, extent, scale, contours=magnetic_contours(product, grid, scale), key=key
            ),
            "role": "observation",
            "legend": legend(scale, note=note),
        }
        found.append(image)
        if outlines is not None:
            layer = magnetic_outline(product, grid, extent, scale, described.unit, transform.a)
            if layer is not None:
                outlines.append((image, layer | {"contours_of": key}))
    return found


#: What a magnetic grid's contour classes say: a contour, an index contour, and their spacing.
CONTOUR_LABEL = "contour every {0}"
INDEX_LABEL = "index contour every {0}"


def magnetic_contours(product: str, grid, scale) -> DrapeContours:
    """Grid ``product``'s contours as the page draws them on the grid (``scene_value_drape``):
    at the levels the magnetics package contours it at (``magnetic_grids.contour_levels``: its
    colour stretch's, zero alone for a derivative, none for an edge detector), every index
    contour heavier, in the sheets' dark greys, and below zero dashed where the grid is
    signed."""

    from mining_pipeline.products import between_centres, magnetic_grids

    levels = magnetic_grids.contour_levels(product, grid, scale)
    every = between_centres.display_standard().continuous_grids.index_every
    return DrapeContours(
        levels.levels,
        levels.index,
        colour=magnetic_grids.CONTOUR_COLOUR,
        heavier_colour=magnetic_grids.INDEX_COLOUR,
        dashed_below=0.0 if scale.normalization == "symmetric" else None,
        interval=levels.interval,
        heavier_interval=levels.interval * every if levels.interval is not None else None,
        outer_interval=levels.outer_interval,
        unit=magnetic_grids.unit_text(scale.unit),
    )


def magnetic_outline(product: str, grid, extent, scale, unit: str, cell_m: float) -> dict | None:
    """Grid ``product``'s contours (``magnetic_grids.grid_contours``) as an unnamed outline
    layer of the view: the contours and the index contours as two classes in the sheets' colours,
    or a derivative's zero contour as one class named by its level, each line simplified within
    the processing standard's share of a cell; ``None`` where the grid has none."""

    from shapely.geometry import MultiLineString

    from mining_pipeline.products import between_centres, magnetic_grids

    west, south, east, north = extent
    contours = magnetic_grids.grid_contours(
        grid, (west, east, south, north), scale, product=product
    )
    if not contours.lines:
        return None
    rule = between_centres.display_standard().continuous_grids
    unit_words = magnetic_grids.unit_text(unit)
    if contours.interval is None:
        # A level is a number the page shows as recorded, so the class needs no translation.
        lines = MultiLineString(
            [line for *_, geometry in contours.lines for line in geometry.geoms]
        )
        return between_centres.outline_layer(
            "",
            [("contour", f"0{unit_words}", magnetic_grids.CONTOUR_COLOUR, lines)],
            simplify_m=abs(float(cell_m)) * rule.scene_simplify_cells,
        )
    every = contours.interval * rule.index_every
    # The lines are gathered, not merged: they cross nothing, and merging thousands of them would
    # only node them again.
    parts = {
        kind: MultiLineString(
            [
                line
                for _level, index, geometry in contours.lines
                if index == (kind == "index")
                for line in geometry.geoms
            ]
        )
        for kind in ("contour", "index")
    }
    return between_centres.outline_layer(
        "",
        [
            ("contour", CONTOUR_LABEL.format(f"{contours.interval:g}{unit_words}"),
             magnetic_grids.CONTOUR_COLOUR, parts["contour"]),
            ("index", INDEX_LABEL.format(f"{every:g}{unit_words}"),
             magnetic_grids.INDEX_COLOUR, parts["index"]),
        ],
        simplify_m=abs(float(cell_m)) * rule.scene_simplify_cells,
    )  # fmt: skip
