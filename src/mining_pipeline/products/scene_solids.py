"""The closed solid each shell of the 3-D view makes inside its model's depth of investigation.

A run's shell is its model contoured at one level wherever the inversion put values, most of it
below the depth the data resolve. The view gives each shell the solid the same model makes at the
same level once every cell beyond the depth of investigation, above the ground, below the core
depth, outside the footprint or below the run's sensitivity floor is blanked (:func:`doi_solids`),
contoured by the run's own rules
(``core.magnetics.contour_levels``) on the model the shell records (``scene_models``). A magnetic
shell also gains its part beyond the depth of investigation, held by every other limit, which the
view draws only on the reader's demand.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from pathlib import Path

import numpy as np

from mining_pipeline.core.datasets.values import finite_float, optional_finite
from mining_pipeline.products.scene_compose import surface_smoothing
from mining_pipeline.products.scene_models import (
    QUANTITY_FIELDS,
    above_sensitivity_floor,
    doi_fields,
    recorded_doi_level,
    shell_model,
)

#: How many times finer than its display cell a solid is contoured. On a model's own cells (50 m
#: for a joint 3-D IP model) a surface cuts every cell corner and reads as faceted; on a grid
#: interpolated between them it follows the field. The voxel shares are counted on the cells. A
#: grid that would exceed ``REFINED_SAMPLES`` samples is contoured on its own cells, so a
#: whole-area magnetic model does not cost the view gigabytes.
SOLID_REFINE = 2
REFINED_SAMPLES = 20_000_000
#: The Gaussian, in cells, a solid's model is smoothed by where its shell's level is of the
#: smoothed model, as the run smoothed it.
SOLID_SMOOTHING_CELLS = 1.0
#: Cells kept around the masked model when its grid is cut for contouring: the Gaussian of one
#: cell a percentile level is smoothed with reads four cells (four standard deviations) away.
CROP_MARGIN_CELLS = 4
#: How a solid is cut where the resolved ground ends (the depth of investigation, the ground, the
#: core depth and the footprint): ``cells``, at the last sample inside, so the cut faces step with
#: the contouring grid; or ``interpolated``, where each limit falls between the samples, read
#: linearly between them as the model's values are, so the cut faces slope as the limits do.
SOLID_CUTS = ("cells", "interpolated")


def doi_solids(
    shells: Sequence[dict],
    terrain,
    *,
    magnetic: float | None = None,
    ip: float | None = None,
    cut: str = "cells",
    beyond: Collection[str] = (),
) -> None:
    """Give each shell the closed solid its model makes inside its depth of investigation.

    A run's shell is its model contoured at one level wherever the inversion put values, most of
    it below the depth the data resolve. The solid is the same model contoured at the same level
    once every cell beyond the depth of investigation is blanked: a DOI index above the level
    the model's own inversion judged its depth of investigation at (``recorded_doi_level``), on
    the chargeability's index for chargeability, the resistivity's for a joint model's
    conductors and resistors and the magnetic index otherwise, read from the fields the model
    check reads. Where a model records no level, ``ip`` or ``magnetic`` stands for it where
    given, and otherwise the shell gains no solid.

    The solid is made by the run's own steps: painted onto a regular grid of the shell's display
    cell standing on the model's own cells (its model's median cell where the shell records
    none; ``bodies.build_regular_grid``), blanked above the ground, below its core depth and
    outside the footprint the run contoured its bodies within (``footprint_wkt``: an IP model's
    lines widened by half their spacing, a magnetic model's survey coverage or its area's own
    ground), and contoured on a grid ``SOLID_REFINE`` times finer, interpolated between the
    cells. The values are prepared as the run prepared them (``contour_levels.contour_values``):
    on the scale the shell records (``contour_scale``, a joint model's conductors on ``log10``),
    blank in the cells its inversion held at a bound it was given, which the model marks in the
    field the shell names (``held_at_bound_field``), and blank in the cells below the sensitivity
    floor the run cut the shell's model at (``sensitivity_floor``,
    ``scene_models.above_sensitivity_floor``), so a solid never reaches ground its shell leaves
    out.
    They are taken from the model the shell's level is of (``level_model``): the model as
    inverted for a fixed level, so the solid wraps every resolved cell at or above it, and the
    model smoothed by one cell for a percentile level and for a shell recorded before the record
    existed, which its run contoured that way whatever its level; the surface of a solid from
    the smoothed model then takes the run's Taubin pass (``bodies.extract_isosurface``). A
    blanked cell counts as below the level, so the solid closes where the resolved ground ends,
    as the shell closes at the ground, and around a held cell, which is unknown.

    With ``cut`` ``interpolated`` (:data:`SOLID_CUTS`) the solid is instead the surface where the
    least of five margins, each measured in the contouring grid's samples, is nil: the model's
    value above the level, the DOI index below the level it is judged at, the height below the
    ground, the height above the core depth and the distance inside the footprint. Each is read
    linearly between the samples, so a solid cut by the ground follows it and one cut by the depth
    of investigation follows the index, where the ``cells`` cut steps at the last sample inside;
    the values, the levels and what counts as resolved are the same, and the voxel shares are
    counted on the cells either way.

    The shell stays the run's and gains its solid (``doi_solid``, points and triangles, empty
    where nothing above the level is resolved), how the solid was drawn (``doi_solid_surface``:
    how many times finer than the cells it was contoured, the Gaussian the model was smoothed by
    in cells, the Taubin pass its surface took, none for a model as inverted, and the cut where it
    is ``interpolated``), the share of its voxels above the level that are resolved and the index
    and level it was judged by. A shell whose model is not at hand gains nothing.

    A shell of a quantity in ``beyond`` also gains its part beyond the depth of investigation
    (``beyond_doi``, where it has one) and the index and level that part lies beyond
    (``beyond_doi_basis``): the same model at the same level, contoured the same way within the
    same ground, core depth, footprint and sensitivity floor, on the cells the solid leaves out as
    unresolved. The two meet where the solid is cut and together make the run's shell within
    those limits. A certainty shell (``certainty``, ``scene_certainty``) gains none, since its
    extents are of the ground inside the depth of investigation.
    """

    if cut not in SOLID_CUTS:
        raise ValueError(f"a solid is cut by {' or '.join(SOLID_CUTS)}, not {cut!r}")

    import pyvista as pv
    from shapely import wkt

    from mining_pipeline.core.drilling.package_models import MAGNETIC_DOI_FIELDS
    from mining_pipeline.core.magnetics import bodies, contour_levels

    by_model: dict[str, list[dict]] = {}
    for shell in shells:
        model = shell_model(shell)
        if model is not None:
            by_model.setdefault(str(model), []).append(shell)
    for model, group in by_model.items():
        mesh = pv.read(model)
        centres = np.asarray(mesh.cell_centers().points, float)
        volumes = mesh.compute_cell_sizes(length=False, area=False, volume=True)
        sizes = np.cbrt(np.abs(np.asarray(volumes.cell_data["Volume"], float)))
        painted: dict[tuple, tuple] = {}
        contoured: dict[tuple, tuple] = {}
        limits: dict[tuple, tuple] = {}
        for shell in group:
            quantity = str(shell.get("quantity") or "").casefold()
            values_field = shell.get("quantity_field") or QUANTITY_FIELDS.get(quantity)
            fields = doi_fields(quantity)
            fallback = magnetic if fields is MAGNETIC_DOI_FIELDS else ip
            recorded = recorded_doi_level(Path(model), quantity)
            level = recorded if recorded is not None else fallback
            if level is None:
                continue
            field = next((name for name in fields if name in mesh.cell_data), None)
            # The run's own contouring, as the shell records it: bodies recorded before a record
            # existed were contoured on the linear scale, with no cell left out, on the smoothed
            # model, and are contoured again that way.
            scale = shell.get("contour_scale") or "linear"
            held_field = shell.get("held_at_bound_field") or None
            as_inverted = shell.get("level_model") == contour_levels.UNSMOOTHED_MODEL
            threshold = finite_float(shell.get("level"))
            contour = (
                float(contour_levels.to_contour_scale(threshold, scale))
                if scale in contour_levels.CONTOUR_SCALES
                else float("nan")
            )
            if (
                field is None
                or values_field is None
                or values_field not in mesh.cell_data
                or (held_field is not None and held_field not in mesh.cell_data)
                or not np.isfinite(contour)
            ):
                continue
            cell = optional_finite(shell.get("display_cell_m"))
            depth = optional_finite(shell.get("core_depth_m"))
            outline = shell.get("footprint_wkt") or None
            floor = optional_finite(shell.get("sensitivity_floor"))
            key = (values_field, field, cell, depth, outline, scale, held_field, floor)
            if key not in painted:
                values = contour_levels.contour_values(
                    mesh.cell_data[values_field],
                    scale=scale,
                    held=None
                    if held_field is None
                    else np.asarray(mesh.cell_data[held_field], float) > 0.5,
                )
                seen = above_sensitivity_floor(shell, mesh.cell_data)
                if seen is not None:
                    values = np.where(seen, values, np.nan)
                active = np.isfinite(values)
                spacing = cell if cell is not None and cell > 0 else float(np.median(sizes[active]))
                widths = np.repeat(sizes[active][:, None], 3, axis=1)
                grid, origin, spacing = bodies.build_regular_grid(
                    centres[active], widths, values[active], cell=spacing
                )
                index = np.asarray(mesh.cell_data[field], float)[active]
                doi = bodies.build_regular_grid(
                    centres[active], widths, index, cell=spacing, lattice=(origin, grid.shape)
                )[0]
                footprint = None if outline is None else wkt.loads(outline)
                unmasked = grid
                grid = bodies.mask_above_terrain(grid, origin, spacing, terrain)
                grid = bodies.mask_outside_core(grid, origin, spacing, terrain, depth, footprint)
                # Painted whole, a model spans its padding, and the grid was too large to be
                # contoured on finer samples (REFINED_SAMPLES): the solids were contoured on the
                # cells and the surface pass shrank thin bodies to a fraction of the cells above
                # their level. Only the cells inside the masks can be wrapped.
                grid, origin, (doi, unmasked) = bodies.crop_to_finite(
                    grid, origin, spacing, doi, unmasked, margin=CROP_MARGIN_CELLS
                )
                painted[key] = (grid, np.isfinite(doi) & (doi <= level), origin, spacing)
                limits[key] = (unmasked, doi, footprint, depth, level)
            grid, resolved, origin, spacing = painted[key]
            smoothing = 0.0 if as_inverted else SOLID_SMOOTHING_CELLS
            refine = SOLID_REFINE if grid.size * SOLID_REFINE**3 <= REFINED_SAMPLES else 1
            if (key, as_inverted) not in contoured:
                whole = bodies.smooth_grid(grid, smoothing)
                kept = bodies.smooth_grid(np.where(resolved, grid, np.nan), smoothing)
                contoured[key, as_inverted] = (
                    whole,
                    *bodies.refine_grid(kept, origin, spacing, refine),
                )
            whole, fine_kept, fine_origin, fine = contoured[key, as_inverted]
            above = np.isfinite(whole) & (whole >= contour)
            sides = (False, True) if quantity in beyond and "certainty" not in shell else (False,)
            surfaces = {}
            for outside in sides:
                if cut == "interpolated":
                    unmasked, index_grid, footprint, depth, judged = limits[key]
                    margin = _cut_margin(
                        bodies.smooth_grid(unmasked, smoothing),
                        index_grid,
                        contour,
                        judged,
                        origin,
                        spacing,
                        refine,
                        terrain,
                        depth,
                        footprint,
                        beyond=outside,
                    )
                    surfaces[outside] = bodies.extract_isosurface(
                        margin, *margin_frame(origin, spacing, refine), 0.0, smooth=not as_inverted
                    )
                    continue
                if not outside:
                    samples, start, step = fine_kept, fine_origin, fine
                else:
                    if (key, as_inverted, "beyond") not in contoured:
                        left = np.where(_beyond_cells(grid, resolved, refine), grid, np.nan)
                        contoured[key, as_inverted, "beyond"] = bodies.refine_grid(
                            bodies.smooth_grid(left, smoothing), origin, spacing, refine
                        )
                    samples, start, step = contoured[key, as_inverted, "beyond"]
                surfaces[outside] = bodies.extract_isosurface(
                    samples, start, step, contour, smooth=not as_inverted
                )
            shell["doi_solid"] = _triangles(surfaces[False])
            shell["doi_solid_surface"] = surface_smoothing(
                smoothing, smoothed_surface=not as_inverted, refine=refine
            ) | ({"cut": cut} if cut != "cells" else {})
            shell["inside_doi_fraction"] = (
                float((above & resolved).sum()) / float(above.sum()) if above.any() else 0.0
            )
            shell["inside_doi_basis"] = f"{field} at most {level:g}"
            if surfaces.get(True) is not None:
                shell["beyond_doi"] = _triangles(surfaces[True])
                shell["beyond_doi_basis"] = f"{field} > {level:g}"
        del mesh


def _triangles(surface) -> tuple[np.ndarray, np.ndarray]:
    """A contoured surface's points and triangles, both empty where there is no surface."""

    if surface is None:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)
    return np.asarray(surface.points, float), surface.faces.reshape(-1, 4)[:, 1:]


def _beyond_cells(grid: np.ndarray, resolved: np.ndarray, refine: int) -> np.ndarray:
    """The cells holding a value of ``grid`` that a shell's part beyond the depth of
    investigation is contoured on: those not ``resolved``. Contoured on samples finer than the
    cells (``refine`` above 1), the solid and the part beyond each close at the face between
    their last cells, so they meet there. On the cells themselves each would close near the
    centre of its own last cell, a cell short of the other, so the part beyond also takes in the
    resolved cells beside it and closes where the solid does."""

    from scipy import ndimage

    present = np.isfinite(grid)
    outside = present & ~resolved
    if refine <= 1:
        outside |= ndimage.binary_dilation(outside) & present
    return outside


def margin_frame(origin, cell: float, refine: int) -> tuple[tuple[float, ...], float]:
    """The origin and spacing of a grid ``refine`` times finer than one of ``cell`` at
    ``origin`` (``bodies.refine_grid``'s): its first sample at the first cell's centre."""

    shift = (cell - cell / refine) / 2.0 if refine > 1 else 0.0
    return tuple(float(value) + shift for value in origin), cell / refine


def _cut_margin(
    values, index, level, judged, origin, cell, refine, terrain, depth, footprint, *, beyond=False
) -> np.ndarray:
    """The least of a solid's five margins at every sample of the grid ``refine`` times finer
    than ``values`` (``doi_solids`` with ``cut`` ``interpolated``), each in samples: positive
    inside the solid, nil on its surface, blank where the model holds no value. With ``beyond``
    the DOI index's margin is turned about, so the surface is the shell's part beyond the depth
    of investigation, which meets the solid where the index crosses its judged level.

    The value and the DOI index are interpolated between the cell centres and divided by the
    steepest change of each from one sample to the next about the sample (itself and its
    neighbours), so each reads as the distance in samples to where it meets its level, as the
    heights and the distance inside the footprint do (metres divided by the sample spacing), and
    both ends of an edge it crosses its level on take one divisor, which keeps the crossing where
    the values put it. Where two margins meet, the surface takes the lesser, as the intersection
    of the two solids. A field that hardly changes (a DOI index flat across the resolved ground)
    is far from its level everywhere and never undercuts another margin; divided by a fixed step
    instead, it would draw the surface off the ground it crosses.
    """

    from scipy import ndimage
    from shapely import contains_xy, distance, points

    from mining_pipeline.core.magnetics import bodies

    fine_values = bodies.refine_grid(values, origin, cell, refine)[0]
    fine_index = bodies.refine_grid(index, origin, cell, refine)[0]
    start, fine = margin_frame(origin, cell, refine)

    def in_samples(margin: np.ndarray) -> np.ndarray:
        slope = np.sqrt(sum(step**2 for step in np.gradient(np.nan_to_num(margin))))
        steepest = ndimage.maximum_filter(slope, size=3, mode="nearest")
        with np.errstate(divide="ignore", invalid="ignore"):
            return margin / np.maximum(steepest, 1e-12)

    index_margin = fine_index - judged if beyond else judged - fine_index
    margins = [in_samples(fine_values - level), in_samples(index_margin)]
    nz, ny, nx = fine_values.shape
    # Each sample stands at the middle of its own cell of the finer grid, as the contouring
    # places it (`bodies.extract_isosurface`).
    xs = start[0] + (np.arange(nx) + 0.5) * fine
    ys = start[1] + (np.arange(ny) + 0.5) * fine
    zs = start[2] + (np.arange(nz) + 0.5) * fine
    xx, yy = np.meshgrid(xs, ys)
    ground = np.asarray(terrain(xx.ravel(), yy.ravel()), dtype=float).reshape(ny, nx)
    margins.append((ground[None, :, :] - zs[:, None, None]) / fine)
    if depth is not None:
        margins.append((zs[:, None, None] - (ground[None, :, :] - float(depth))) / fine)
    if footprint is not None and not footprint.is_empty:
        flat = points(xx.ravel(), yy.ravel())
        inside = contains_xy(footprint, xx.ravel(), yy.ravel())
        reach = distance(footprint.boundary, flat) * np.where(inside, 1.0, -1.0)
        margins.append(np.broadcast_to(reach.reshape(ny, nx)[None, :, :] / fine, fine_values.shape))
    # A blank margin (no model value, no ground height) leaves the sample outside every solid.
    least = margins[0]
    for margin in margins[1:]:
        least = np.minimum(least, margin)
    return least
