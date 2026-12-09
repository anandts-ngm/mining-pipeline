"""The model cells each shell of the 3-D view holds, as the inversion computed them.

A run's shell is its model contoured at one level. The view draws the same level as the model's
own cells instead (the owner's decision of 9 December 2026: blocks on the cells, no contouring and
no smoothing): every cell whose value is at or above the shell's level, painted on a lattice
standing on the model's cells, above the ground, within the core depth and the footprint its run
drew its bodies within, at or above its run's sensitivity floor and not held at a bound of the
inversion (:func:`shell_cells`). Nothing is cut at the depth of investigation: each cell records
whether its model's judged depth of investigation holds it, and the page draws the cells beyond it
faint. The cells are carried as one bit each (``scene_compose.cell_mask``), the record every body
of the view is drawn from.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import numpy as np

from mining_pipeline.core.datasets.values import optional_finite
from mining_pipeline.products.scene_compose import cell_mask
from mining_pipeline.products.scene_models import (
    ShellReading,
    shell_model,
    shell_reading,
    shell_values,
)

__all__ = ["PIECE_DIMENSIONS", "cell_pieces", "shell_cells"]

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

    Each shell also gains the share of its held cells inside the depth of investigation and the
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
    with (``levels``): how many, the shallowest top and deepest base of them and their volume, or
    none, so a reader sees how its depth and extent move with the level its run drew it at."""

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
                record = other_shell["solid_pieces"]
                tops = [record["depth_to_top_m"][m] for m in shared]
                bases = [record["depth_to_base_m"][m] for m in shared]
                levels.append(
                    {
                        "level": other_shell.get("level"),
                        "pieces": len(shared),
                        "depth_to_top_m": min((v for v in tops if v is not None), default=None),
                        "depth_to_base_m": max((v for v in bases if v is not None), default=None),
                        "volume_m3": sum(record["cells"][m] for m in shared)
                        * record["cell_m"] ** 3,
                    }
                )
            character["levels"] = sorted(levels, key=lambda item: float(item["level"]))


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
