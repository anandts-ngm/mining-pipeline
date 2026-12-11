"""The model cells each shell of the 3-D view holds, as the inversion computed them, and the
surface every body of the view is drawn as.

A run's shell is its model contoured at one level. The view takes the same level on the model's
own cells: every cell whose value is at or above the shell's level, painted on a lattice standing
on the model's cells, above the ground, within the core depth and the footprint its run drew its
bodies within, at or above its run's sensitivity floor and not held at a bound of the inversion
(:func:`shell_cells`). Nothing is cut at the depth of investigation: each cell records whether its
model's judged depth of investigation holds it, and the page draws the cells beyond it faint. The
cells are carried as one bit each (``scene_compose.cell_mask``), the record every body of the
view is measured, characterised and drawn from.

The page draws each body as the surface where its cells' values cross the level between the cell
centres, nothing smoothed, or as the cells themselves while the reader asks for blocks (the
owner's decision of 10 December 2026, blocks alone since 9 December). The surface
(:func:`cell_surface`) holds exactly the centres of the cells the blocks draw, piece by piece.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import numpy as np

from mining_pipeline.core.datasets.values import optional_finite
from mining_pipeline.products.scene_compose import cell_mask, mask_cells
from mining_pipeline.products.scene_models import (
    ShellReading,
    shell_model,
    shell_reading,
    shell_values,
)

__all__ = [
    "CELL_LEVEL",
    "PIECE_DIMENSIONS",
    "cell_pieces",
    "cell_surface",
    "pieces_extent",
    "shell_cells",
]

#: The dimensions each piece of a shell records, as ``body_dimensions.BodyDimensions`` names them.
PIECE_DIMENSIONS = (
    "depth_to_top_m",
    "depth_to_base_m",
    "vertical_extent_m",
    "mean_vertical_thickness_m",
    "plan_length_m",
    "plan_width_m",
    "long_axis_bearing_deg",
)
#: The level a body's cells are contoured at where no field of values reproduces them
#: (:func:`cell_surface`): each held cell counts 1 and every other 0, so the surface crosses
#: halfway between their centres, on the face between them.
CELL_LEVEL = 0.5


def shell_cells(
    shells: Sequence[dict],
    terrain,
    *,
    magnetic: float | None = None,
    ip: float | None = None,
    cells: list[tuple[dict, np.ndarray]] | None = None,
) -> None:
    """Give each shell the model cells it holds (``cell_mask``) and its pieces.

    The cells are painted onto a regular grid standing on the model's own cells
    (``bodies.build_regular_grid``, at the shell's display cell, else its model's median cell),
    so each model cell of that size is one grid cell and a larger one several. A cell is held
    where the shell's values (``scene_models.shell_values``: on its run's contour scale, blank
    where its inversion held the cell at a bound or below the sensitivity floor its run cut the
    model at) reach the shell's level on the model as inverted, and where its centre lies under
    the ground, above the shell's core depth and inside the footprint its run drew its bodies
    within (``footprint_wkt``; a licence-wide magnetic model's less the ground the view's area
    models cover, ``drawn_within_wkt``). A held cell whose depth-of-investigation index exceeds
    the level its own inversion judged it at (``recorded_doi_level``, the chargeability's index for
    chargeability, the resistivity's for a joint model's conductors and resistors, the magnetic
    index otherwise; ``ip`` or ``magnetic`` stand for a model that records none) is beyond the
    depth of investigation, and the mask marks it so (``beyond``).

    Each shell also gains the surface where its values cross its level between the cell centres
    (:func:`cell_surface`, ``surface``), the share of its held cells inside the depth of investigation and the
    index and level judged by (``inside_doi_fraction``, ``inside_doi_basis``), and its pieces
    (:func:`cell_pieces`, ``solid_pieces``), each measured and characterised on its cells; where
    the run drew the same quantity of the same model at other levels, each piece names the pieces
    of those levels it shares cells with (``levels``). Where ``cells`` is given, each
    characterised piece is added to it with its cells' centres, for what the view's models read
    there (``scene_characteristics.read_properties``). A shell whose model is not at hand, or
    that holds no cell, gains no mask.
    """

    import pyvista as pv
    from shapely import wkt

    from mining_pipeline.core.magnetics import bodies, isosurfaces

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
        painted: dict[tuple, tuple | None] = {}
        # Each shell's pieces' cells on its painted grid, by the grid, for the pieces of the
        # other levels each piece shares cells with.
        made: dict[tuple, list[tuple[dict, list[np.ndarray]]]] = {}
        for shell in group:
            reading = shell_reading(shell, mesh.cell_data, Path(model), magnetic=magnetic, ip=ip)
            if reading is None:
                continue
            values_field, field, level = reading.values_field, reading.doi_field, reading.doi_level
            cell = optional_finite(shell.get("display_cell_m"))
            depth = optional_finite(shell.get("core_depth_m"))
            outline = shell.get("drawn_within_wkt") or shell.get("footprint_wkt") or None
            floor = optional_finite(shell.get("sensitivity_floor"))
            key = (values_field, field, cell, depth, outline, reading.scale, reading.held_field)
            key += (floor,)
            if key not in painted:
                values = shell_values(shell, mesh.cell_data, reading)
                active = np.isfinite(values)
                if not active.any():
                    painted[key] = None
                    continue
                spacing = cell if cell is not None and cell > 0 else float(np.median(sizes[active]))
                widths = np.repeat(sizes[active][:, None], 3, axis=1)
                grid, origin, spacing = bodies.build_regular_grid(
                    centres[active], widths, values[active], cell=spacing
                )
                lattice = (origin, grid.shape)
                index = bodies.build_regular_grid(
                    centres[active],
                    widths,
                    np.asarray(mesh.cell_data[field], float)[active],
                    cell=spacing,
                    lattice=lattice,
                )[0]
                least = _ensemble_least(shell, mesh, reading)
                others = (index,)
                if least is not None:
                    others += (
                        bodies.build_regular_grid(
                            centres[active], widths, least[active], cell=spacing, lattice=lattice
                        )[0],
                    )
                footprint = None if outline is None else wkt.loads(outline)
                grid = bodies.mask_above_terrain(grid, origin, spacing, terrain)
                grid = bodies.mask_outside_core(grid, origin, spacing, terrain, depth, footprint)
                grid, origin, others = isosurfaces.crop_to_finite(
                    grid, origin, spacing, *others, margin=0
                )
                index = others[0]
                resolved = np.isfinite(index) & (index <= level)
                painted[key] = (
                    grid,
                    resolved,
                    origin,
                    spacing,
                    others[1] if least is not None else None,
                )
            found = painted[key]
            if found is None:
                continue
            grid, resolved, origin, spacing, least = found
            with np.errstate(invalid="ignore"):
                held = np.isfinite(grid) & (grid >= reading.contour)
            basis = f"{field} at most {level:g}"
            shell["inside_doi_basis"] = basis
            shell["inside_doi_fraction"] = (
                float((held & resolved).sum()) / float(held.sum()) if held.any() else 0.0
            )
            mask = cell_mask(held, origin, spacing, beyond=held & ~resolved)
            if mask is None:
                continue
            shell["cell_mask"] = mask
            surface = cell_surface(mask, (grid, origin, spacing, reading.contour))
            if surface is not None:
                shell["surface"] = surface
            with np.errstate(invalid="ignore"):
                ensemble = (
                    None
                    if least is None or "certainty" in shell
                    else np.isfinite(least) & (least >= reading.contour)
                )
            shell["solid_pieces"], flats = _pieces(
                held, (origin, spacing), terrain, grid=grid, resolved=resolved,
                doi_basis=basis, ensemble=ensemble,
            )  # fmt: skip
            if "certainty" not in shell:
                made.setdefault(key, []).append((shell, flats))
            if cells is not None:
                start = np.asarray(origin, dtype=float)
                for character, flat in zip(
                    shell["solid_pieces"]["characteristics"], flats, strict=True
                ):
                    k, j, i = np.unravel_index(flat, grid.shape)
                    cells.append((character, start + (np.column_stack((i, j, k)) + 0.5) * spacing))
        for levels in made.values():
            _other_levels(levels)
        del mesh


def _ensemble_least(shell: dict, mesh, reading: ShellReading):
    """The least value the members of a model's sensitivity ensemble give each of its cells
    (``<field>_ensemble_min``, the certain core's field, ``scene_certainty``), prepared as the
    shell's own values are (``scene_models.shell_values``); ``None`` where the model keeps
    none."""

    name = f"{reading.values_field}_ensemble_min"
    if name not in mesh.cell_data:
        return None
    return shell_values(shell, mesh.cell_data, reading, field=name)


def _other_levels(shells: Sequence[tuple[dict, list[np.ndarray]]]) -> None:
    """Give each piece of each of ``shells`` (the shells of one quantity of one model, painted on
    one grid, each with its pieces' cells there) the pieces of each other level it shares cells
    with (``levels``): how many, the shallowest top and deepest base of them and their volume
    (:func:`pieces_extent`), or none, so a reader sees how its depth and extent move with the
    level its run drew it at."""

    if len(shells) < 2:
        return
    owners = []
    for _, flats in shells:
        if not flats:
            owners.append((np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)))
            continue
        ids = np.concatenate(
            [np.full(len(flat), k, dtype=np.int64) for k, flat in enumerate(flats)]
        )
        joined = np.concatenate(flats)
        order = np.argsort(joined, kind="stable")
        owners.append((joined[order], ids[order]))
    for at, (shell, flats) in enumerate(shells):
        for k, character in enumerate(shell["solid_pieces"]["characteristics"]):
            levels = []
            for other, ((other_shell, _), (joined, ids)) in enumerate(
                zip(shells, owners, strict=True)
            ):
                if other == at:
                    continue
                spot = np.searchsorted(joined, flats[k])
                inside = spot < len(joined)
                inside[inside] = joined[spot[inside]] == flats[k][inside]
                shared = sorted(set(ids[spot[inside]].tolist()))
                levels.append(
                    {
                        "level": other_shell.get("level"),
                        **pieces_extent(other_shell["solid_pieces"], shared),
                    }
                )
            character["levels"] = sorted(levels, key=lambda item: float(item["level"]))


def pieces_extent(pieces: dict, which: Sequence[int] | None = None) -> dict:
    """How many of a shell's pieces (its ``solid_pieces``) ``which`` names, every one where it
    names none, and the shallowest top, the deepest base and the volume of them, each counted on
    their cells as each piece's is (``body_dimensions.of_cells``). A top or base is unknown where
    any of theirs is, since the piece not measured could lie shallower or deeper."""

    chosen = range(len(pieces["cells"])) if which is None else list(which)
    tops = [pieces["depth_to_top_m"][k] for k in chosen]
    bases = [pieces["depth_to_base_m"][k] for k in chosen]
    return {
        "pieces": len(chosen),
        "depth_to_top_m": min(tops) if tops and None not in tops else None,
        "depth_to_base_m": max(bases) if bases and None not in bases else None,
        "volume_m3": sum(pieces["cells"][k] for k in chosen) * pieces["cell_m"] ** 3,
    }


def cell_pieces(held: np.ndarray) -> list[np.ndarray]:
    """The pieces of a set of cells (``held``, (z, y, x)): the sets of cells joined through their
    faces, each as the flat (z, y, x) indices of its cells in order, the piece of the most cells
    first and pieces of as many cells in the order of their first cell. The page finds the pieces
    of a body's cells by the same rule and order (``SceneCellBodies.pieces``), so a piece picked
    on the page is this list's piece of the same place."""

    from scipy import ndimage

    labels, count = ndimage.label(held, structure=ndimage.generate_binary_structure(3, 1))
    if not count:
        return []
    flat = labels.ravel()
    order = np.argsort(flat, kind="stable")
    sorted_labels = flat[order]
    starts = np.searchsorted(sorted_labels, np.arange(1, count + 2))
    groups = [order[starts[n] : starts[n + 1]] for n in range(count)]
    # Each group's indices ascend, so its first is its first cell in the page's scan order.
    ranked = sorted(range(count), key=lambda n: (-len(groups[n]), int(groups[n][0])))
    return [groups[n] for n in ranked]


def cell_surface(mask: dict, field=None) -> dict | None:
    """The surface the page draws a body of ``mask``'s cells as, unless the reader asks for its
    blocks (the owner's decision of 10 December 2026): ``field`` (a (z, y, x) grid, its lower
    corner, its cell and its level) contoured at its level between the cell centres, nothing
    smoothed (``isosurfaces.contour_triangles`` on ``isosurfaces.contour_samples``, as finely as
    ``isosurfaces.contour_refine`` allows for each piece's box). A shell's field is the values
    its cells were cut from; a coincidence's or a deposit body's is a field whose cells at or
    above its level are exactly the body's (``body_coincidence``).

    The surface holds exactly the centres of the cells the mask holds: each of them reaches the
    level, and every other cell falls short of it or is blank. A cell at or above the level that
    the mask does not hold, another body's, is blank, and the surface closes on the face of the
    last held cell beside it (``close_at_faces``), as it does wherever a mask blanks the next
    cell (the ground, the core depth, a footprint), where the cell's block does. Each piece of the
    cells (:func:`cell_pieces`) is contoured alone, the other pieces' cells blank, so two pieces
    meeting only at an edge or a corner stay two surfaces, as their blocks stay two pieces. Where
    ``field`` does not reproduce the mask (none given, another lattice, or a held cell short of
    its level), the cells themselves are contoured, 1 in each held cell and 0 in every other, at
    :data:`CELL_LEVEL`.

    The surface comes in its part inside the depth of investigation and its part beyond it
    (``inside``, ``beyond``), as the mask marks its cells: a triangle is in the part of the cell
    of its piece nearest its middle, which is the cell it lies in where it lies in one of them.
    Each part is a display surface (``scientific_scene.encode_display_surface``) holding the
    triangles of each piece in turn, with how many each piece has (``triangle_groups``, in the
    pieces' order, none for a piece wholly in the other part), so the page finds a piece's
    triangles. A part without triangles is left out; ``None`` where no piece gives any.
    """

    from scipy.spatial import KDTree

    from mining_pipeline.core.magnetics import isosurfaces

    held, beyond, origin, cell = mask_cells(mask)
    values, level = _contoured_values(held, origin, cell, field)
    around = np.pad(held, 1)
    parts: dict[str, list] = {"inside": [], "beyond": []}
    for flat in cell_pieces(held):
        k, j, i = (axis + 1 for axis in np.unravel_index(flat, held.shape))
        box = tuple(slice(int(axis.min()) - 1, int(axis.max()) + 2) for axis in (k, j, i))
        piece = values[box].copy()
        own = np.zeros(piece.shape, dtype=bool)
        own[k - box[0].start, j - box[1].start, i - box[2].start] = True
        piece[around[box] & ~own] = np.nan
        # ``values`` starts one cell before the mask's box.
        corner = origin + (np.array([box[2].start, box[1].start, box[0].start]) - 1) * cell
        samples = isosurfaces.contour_samples(
            piece, corner, cell, isosurfaces.contour_refine(piece)
        )
        found = isosurfaces.contour_triangles(*samples, level, close_at_faces=True)
        if found is None:
            parts["inside"].append(None)
            parts["beyond"].append(None)
            continue
        points, faces = found
        far = beyond[k - 1, j - 1, i - 1]
        if far.all() or not far.any():
            side = np.full(len(faces), bool(far.all()))
        else:
            centres = origin + (np.column_stack((i, j, k)) - 0.5) * cell
            side = far[KDTree(centres).query(points[faces].mean(axis=1))[1]]
        parts["inside"].append((points, faces[~side]))
        parts["beyond"].append((points, faces[side]))
    joined = {name: _joined(pieces) for name, pieces in parts.items()}
    surface = {name: part for name, part in joined.items() if part is not None}
    return surface or None


def _contoured_values(held: np.ndarray, origin, cell: float, field) -> tuple[np.ndarray, float]:
    """The values :func:`cell_surface` contours, on the lattice of ``held`` widened by one cell on
    every side (all a surface needs to cross to the next cell), with their level: ``field`` where
    it reproduces ``held``, blank where it does not reach and in each cell at or above its level
    that ``held`` does not hold; else the cells themselves at :data:`CELL_LEVEL`."""

    around = np.pad(held, 1)
    cells = (around.astype(float), CELL_LEVEL)
    if field is None:
        return cells
    grid, corner, spacing, level = field
    steps = (np.asarray(origin, dtype=float) - np.asarray(corner, dtype=float)) / cell
    if not np.isclose(float(spacing), cell) or np.abs(steps - np.rint(steps)).max() > 1e-3:
        return cells
    # The grid's cell under the widened box's first cell, along z, y and x.
    start = np.rint(steps).astype(np.int64)[::-1] - 1
    source = tuple(
        slice(max(int(first), 0), min(int(first) + size, length))
        for first, size, length in zip(start, around.shape, grid.shape, strict=True)
    )
    if any(part.stop <= part.start for part in source):
        return cells
    values = np.full(around.shape, np.nan)
    values[
        tuple(
            slice(part.start - int(first), part.stop - int(first))
            for part, first in zip(source, start, strict=True)
        )
    ] = grid[source]
    with np.errstate(invalid="ignore"):
        reaches = values >= level
    if not reaches[around].all():
        return cells
    values[reaches & ~around] = np.nan
    return values, float(level)


def _joined(pieces: list) -> dict | None:
    """One part of a body's surface from each piece's corners and its triangles of that part
    (``None`` for a piece that gave no surface): the corners the triangles use, each piece's
    triangles in turn and how many each piece has (``triangle_groups``); ``None`` where no piece
    has one."""

    from mining_pipeline.core.datasets.scientific_scene import encode_display_surface

    corners, triangles, groups, start = [], [], [], 0
    for item in pieces:
        if item is None or not len(item[1]):
            groups.append(0)
            continue
        points, faces = item
        used, local = np.unique(faces.ravel(), return_inverse=True)
        corners.append(points[used])
        triangles.append(local.reshape(-1, 3) + start)
        start += len(used)
        groups.append(len(faces))
    if not triangles:
        return None
    surface = encode_display_surface(np.vstack(corners), np.vstack(triangles))
    return {**surface, "triangle_groups": groups}


def _pieces(
    held: np.ndarray,
    lattice,
    terrain,
    *,
    grid: np.ndarray | None = None,
    resolved: np.ndarray | None = None,
    doi_basis: str | None = None,
    ensemble: np.ndarray | None = None,
) -> tuple[dict, list[np.ndarray]]:
    """A shell's pieces (:func:`cell_pieces`), each measured on its cells by the rule every body of
    cells is measured by (``body_dimensions.of_cells``) on the ground ``terrain`` gives, and
    characterised (``body_characteristics.of_cells``), with each piece's flat cell indices. The
    record (``cells``, the cell size ``cell_m`` and each of :data:`PIECE_DIMENSIONS`) lists the
    pieces as columns, which keeps a shell of many small pieces small on the page."""

    from mining_pipeline.core.interpretation.body_dimensions import of_cells

    origin, cell = np.asarray(lattice[0], dtype=float), float(lattice[1])
    record: dict = {"cell_m": cell, "cells": []} | {name: [] for name in PIECE_DIMENSIONS}
    record["characteristics"] = []
    flats = cell_pieces(held)
    for flat in flats:
        k, j, i = np.unravel_index(flat, held.shape)
        centres = origin + (np.column_stack((i, j, k)) + 0.5) * cell
        record["cells"].append(len(flat))
        measured = of_cells(centres, cell, terrain_of=terrain).record()
        for name in PIECE_DIMENSIONS:
            value = measured[name]
            record[name].append(None if value is None else round(float(value), 1))
        record["characteristics"].append(
            _piece_characteristics(centres, cell, (k, j, i), grid, resolved, doi_basis, ensemble)
        )
    return record, flats


def _piece_characteristics(centres, cell, index, grid, resolved, doi_basis, ensemble) -> dict:
    """One piece's characteristics (``body_characteristics.of_cells``): a geophysical anomaly
    body, with the share of its columns open at depth (the cell below each column's lowest cell
    holding no value of the painted ``grid``, or lying on the grid's floor), of its cells inside
    the depth of investigation (``resolved``, judged by ``doi_basis``) and of its cells every
    ensemble member holds (``ensemble``), each where it can be read."""

    from mining_pipeline.core.interpretation.body_characteristics import ANOMALY_BODY
    from mining_pipeline.core.interpretation.body_characteristics import of_cells as characterise
    from mining_pipeline.core.interpretation.body_inventory import open_base_fraction

    k, j, i = index
    open_share = None
    if grid is not None:
        # The piece's box and the layer under it: open_base_fraction reads the cell below each
        # column's lowest cell, and a column on the grid's floor is open.
        box = (
            slice(max(int(k.min()) - 1, 0), int(k.max()) + 1),
            slice(int(j.min()), int(j.max()) + 1),
            slice(int(i.min()), int(i.max()) + 1),
        )
        mask = np.zeros(grid[box].shape, dtype=bool)
        mask[k - box[0].start, j - box[1].start, i - box[2].start] = True
        open_share = open_base_fraction(mask, grid[box])
    found = {"kind": ANOMALY_BODY, **characterise(centres, cell, open_fraction=open_share)}
    if resolved is not None:
        found["inside_doi_share"] = round(float(np.mean(resolved[k, j, i])), 3)
        found["doi_basis"] = doi_basis
    if ensemble is not None:
        found["ensemble_share"] = round(float(np.mean(ensemble[k, j, i])), 3)
    return found
