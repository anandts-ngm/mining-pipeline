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

#: The Gaussian, in cells, a solid's model is smoothed by where its shell's level is of the
#: smoothed model, as the run smoothed it.
SOLID_SMOOTHING_CELLS = 1.0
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
    cells: list[tuple[dict, np.ndarray]] | None = None,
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
    ground; a licence-wide magnetic model's less the ground the view's area models cover,
    ``drawn_within_wkt``, ``licence_scene.licence_wide_ground``), cut to the cells those masks keep (``isosurfaces.crop_to_finite``) and contoured
    on samples ``isosurfaces.contour_refine`` times finer, interpolated between the cells
    (``isosurfaces.contour_samples``), as the run contoured the shell, so the two close at the
    same face of the last cell a mask leaves; the voxel shares are counted on the cells. The values
    are prepared as the run prepared them (``contour_levels.contour_values``): on the scale the
    shell records (``contour_scale``, a joint model's conductors on ``log10``), blank in the
    cells its inversion held at a bound it was given, which the model marks in the field the
    shell names (``held_at_bound_field``), and blank in the cells below the sensitivity floor
    the run cut the shell's model at (``sensitivity_floor``,
    ``scene_models.above_sensitivity_floor``), so a solid never reaches ground its shell leaves
    out.
    They are taken from the model the shell's level is of (``level_model``): the model as
    inverted for a fixed level, so the solid wraps every resolved cell at or above it, and the
    model smoothed by one cell for a percentile level and for a shell recorded before the record
    existed, which its run contoured that way whatever its level; the surface of a solid from
    the smoothed model then takes the run's Taubin pass (``isosurfaces.extract_isosurface``). A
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

    Each piece of a solid is measured and characterised where it is made (:func:`solid_pieces`):
    its shape and attitude, the share of it inside the depth of investigation and open at depth,
    the share every member of the model's sensitivity ensemble holds where the model keeps their
    least value, and where its run drew the same quantity of the same model at other levels, the
    pieces of those levels' solids it shares cells with (``levels``), so a reader sees how its
    depth and extent move with the level. Where ``cells`` is given, each characterised piece is
    added to it with the centres of its cells, for what the view's models read there
    (``scene_characteristics.read_properties``).
    """

    if cut not in SOLID_CUTS:
        raise ValueError(f"a solid is cut by {' or '.join(SOLID_CUTS)}, not {cut!r}")

    import pyvista as pv
    from shapely import wkt

    from mining_pipeline.core.drilling.package_models import MAGNETIC_DOI_FIELDS
    from mining_pipeline.core.magnetics import bodies, contour_levels, isosurfaces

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
        ensembles: dict[tuple, np.ndarray | None] = {}
        # Each shell's pieces' cells on its painted grid, by the grid, for the pieces of the
        # other levels each piece shares cells with.
        made: dict[tuple, list[tuple[dict, list[np.ndarray]]]] = {}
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
            outline = shell.get("drawn_within_wkt") or shell.get("footprint_wkt") or None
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
                least = _ensemble_least(mesh, values_field, scale, held_field, seen)
                others = (doi, unmasked)
                if least is not None:
                    others += (
                        bodies.build_regular_grid(
                            centres[active],
                            widths,
                            least[active],
                            cell=spacing,
                            lattice=(origin, grid.shape),
                        )[0],
                    )
                grid = bodies.mask_above_terrain(grid, origin, spacing, terrain)
                grid = bodies.mask_outside_core(grid, origin, spacing, terrain, depth, footprint)
                # Painted whole, a model spans its padding, and the grid was too large to be
                # contoured on finer samples (isosurfaces.REFINED_SAMPLES): the solids were
                # contoured on the cells and the surface pass shrank thin bodies to a fraction of
                # the cells above their level. Only the cells inside the masks can be wrapped, and
                # the run cuts its shells' grid the same way (bodies.write_scope_bodies).
                grid, origin, others = isosurfaces.crop_to_finite(
                    grid, origin, spacing, *others, margin=isosurfaces.CROP_MARGIN_CELLS
                )
                doi, unmasked = others[:2]
                painted[key] = (grid, np.isfinite(doi) & (doi <= level), origin, spacing)
                limits[key] = (unmasked, doi, footprint, depth, level)
                ensembles[key] = others[2] if len(others) > 2 else None
            grid, resolved, origin, spacing = painted[key]
            smoothing = 0.0 if as_inverted else SOLID_SMOOTHING_CELLS
            refine = isosurfaces.contour_refine(grid)
            if (key, as_inverted) not in contoured:
                whole = isosurfaces.smooth_grid(grid, smoothing)
                kept = isosurfaces.smooth_grid(np.where(resolved, grid, np.nan), smoothing)
                contoured[key, as_inverted] = (
                    whole,
                    *isosurfaces.contour_samples(kept, origin, spacing, refine),
                )
            whole, fine_kept, fine_origin, fine = contoured[key, as_inverted]
            above = np.isfinite(whole) & (whole >= contour)
            sides = (False, True) if quantity in beyond and "certainty" not in shell else (False,)
            surfaces = {}
            for outside in sides:
                if cut == "interpolated":
                    unmasked, index_grid, footprint, depth, judged = limits[key]
                    margin = _cut_margin(
                        isosurfaces.smooth_grid(unmasked, smoothing),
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
                    surfaces[outside] = isosurfaces.extract_isosurface(
                        margin, *margin_frame(origin, spacing, refine), 0.0, smooth=not as_inverted
                    )
                    continue
                if not outside:
                    samples, start, step = fine_kept, fine_origin, fine
                else:
                    if (key, as_inverted, "beyond") not in contoured:
                        left = np.where(_beyond_cells(grid, resolved, refine), grid, np.nan)
                        contoured[key, as_inverted, "beyond"] = isosurfaces.contour_samples(
                            isosurfaces.smooth_grid(left, smoothing), origin, spacing, refine
                        )
                    samples, start, step = contoured[key, as_inverted, "beyond"]
                surfaces[outside] = isosurfaces.extract_isosurface(
                    samples, start, step, contour, smooth=not as_inverted
                )
            least = ensembles.get(key)
            shell["doi_solid"], shell["solid_pieces"], flats = _solid_pieces(
                _triangles(surfaces[False]),
                (origin, spacing, grid.shape),
                terrain,
                grid=grid,
                resolved=resolved,
                doi_basis=f"{field} at most {level:g}",
                ensemble=None
                if least is None or "certainty" in shell
                else isosurfaces.smooth_grid(least, smoothing) >= contour,
            )
            if "certainty" not in shell:
                made.setdefault(key, []).append((shell, flats))
            if cells is not None:
                lattice_origin = np.asarray(origin, dtype=float)
                for character, flat in zip(
                    shell["solid_pieces"]["characteristics"], flats, strict=True
                ):
                    if character is not None:
                        k, j, i = np.unravel_index(flat, grid.shape)
                        cells.append(
                            (
                                character,
                                lattice_origin + (np.column_stack((i, j, k)) + 0.5) * spacing,
                            )
                        )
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
        for levels in made.values():
            _other_levels(levels)
        del mesh


def _triangles(surface) -> tuple[np.ndarray, np.ndarray]:
    """A contoured surface's points and triangles, both empty where there is no surface."""

    if surface is None:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)
    return np.asarray(surface.points, float), surface.faces.reshape(-1, 4)[:, 1:]


#: The dimensions each piece of a solid records, as ``body_dimensions.BodyDimensions`` names them.
PIECE_DIMENSIONS = (
    "depth_to_top_m",
    "depth_to_base_m",
    "vertical_extent_m",
    "mean_vertical_thickness_m",
    "plan_length_m",
    "plan_width_m",
    "long_axis_bearing_deg",
)
#: How many faces of a solid are tested against the cell columns at once, which bounds the
#: memory the test takes on a whole-area shell.
PIECE_TEST_FACES = 8_192


def _ensemble_least(mesh, field: str, scale: str, held_field: str | None, seen):
    """The least value the members of a model's sensitivity ensemble give each of its cells
    (``<field>_ensemble_min``, which the certain core is contoured from, ``scene_certainty``),
    prepared as the shell's own values are: on its scale, blank where its fit held a cell at a
    bound and below the sensitivity floor its run cut the model at; ``None`` where the model
    keeps none."""

    from mining_pipeline.core.magnetics import contour_levels

    name = f"{field}_ensemble_min"
    if name not in mesh.cell_data:
        return None
    values = contour_levels.contour_values(
        mesh.cell_data[name],
        scale=scale,
        held=None if held_field is None else np.asarray(mesh.cell_data[held_field], float) > 0.5,
    )
    return values if seen is None else np.where(seen, values, np.nan)


def _other_levels(shells: Sequence[tuple[dict, list[np.ndarray]]]) -> None:
    """Give each characterised piece of each of ``shells`` (the shells of one quantity of one
    model, painted on one grid, each with its pieces' cells there) the pieces of each other
    level's solid it shares cells with (``levels``): how many, the shallowest top and deepest
    base of them and their volume, or none, so a reader sees how its depth and extent move with
    the level its run drew it at."""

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
            if character is None:
                continue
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


def solid_pieces(surface, lattice, terrain) -> tuple[tuple[np.ndarray, np.ndarray], dict]:
    """A solid's surface with its pieces in order, and each piece's size and depth below ground.

    A shell's solid is often several separate pieces, and the 3-D view names the piece the
    reader picks with that piece's own dimensions. A piece is a set of triangles joined through
    their corners, as the page's "Hide pieces" switch counts them, with the inner face of any
    hollow in it: the cells inside a hollow are not the piece's, and a piece inside the hollow is
    a piece of its own. Each is measured on the cells of ``lattice`` (``(origin, cell, (nz, ny,
    nx))``, the grid the solid was painted on, its origin at the corner of its first cell) whose
    centres it encloses, by the rule every body of cells is measured by
    (``body_dimensions.of_cells``) on the ground ``terrain`` gives: so the numbers are of the
    solid as drawn, cut at the depth of investigation, not of the run's whole shell. A piece
    that encloses no cell's centre (a sliver thinner than a cell) is listed with its faces and
    no dimensions.

    The surface comes back with its points and triangles regrouped piece by piece, largest
    (most cells) first, so a renderer finds each piece's points and triangles as one run of
    them (any point no triangle uses comes last); the record (``faces`` and ``vertices``, each
    piece's triangle and point counts in that order, ``cells``, the cell size ``cell_m`` and
    each of :data:`PIECE_DIMENSIONS`) lists the pieces as columns, which keeps a shell of many
    small pieces small on the page. Each piece is characterised too (``characteristics``, one
    record per piece, ``None`` for one enclosing no cell's centre:
    ``body_characteristics.of_cells``).
    """

    surface, record, _ = _solid_pieces(surface, lattice, terrain)
    return surface, record


def _solid_pieces(
    surface,
    lattice,
    terrain,
    *,
    grid: np.ndarray | None = None,
    resolved: np.ndarray | None = None,
    doi_basis: str | None = None,
    ensemble: np.ndarray | None = None,
) -> tuple[tuple[np.ndarray, np.ndarray], dict, list[np.ndarray]]:
    """:func:`solid_pieces`, with the flat (z, y, x) indices of each piece's cells on
    ``lattice`` in the record's order. Each piece's characteristics also give, where the painted
    ``grid`` (blank where a mask blanks it) and the cells inside the depth of investigation
    (``resolved``, judged by ``doi_basis``) are given, the share of its columns that end on
    ground the solid could not hold and the share of its cells inside the depth of
    investigation; and where ``ensemble`` marks the cells every member of the model's ensemble
    puts at or above the level, the share of its cells they hold."""

    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    from mining_pipeline.core.interpretation.body_dimensions import of_cells

    points, faces = (np.asarray(item) for item in surface)
    origin, cell, shape = lattice
    cell = float(cell)
    record: dict = {"cell_m": cell, "faces": [], "vertices": [], "cells": []} | {
        name: [] for name in PIECE_DIMENSIONS
    }
    record["characteristics"] = []
    flats: list[np.ndarray] = []
    if not len(faces):
        return (points, faces), record, flats
    faces = faces.astype(np.int64)
    corners = faces.ravel()
    following = faces[:, [1, 2, 0]].ravel()
    graph = coo_matrix(
        (np.ones(len(corners), dtype=bool), (corners, following)), shape=(len(points),) * 2
    )
    label = connected_components(graph, directed=False)[1]
    face_piece = np.unique(label[faces[:, 0]], return_inverse=True)[1]
    count = int(face_piece.max()) + 1
    enclosed, hollow_of = _enclosed_cells(points, faces, face_piece, count, origin, cell, shape)
    # The face of a hollow owns no cell and is drawn as the inside of the piece around it.
    joined = np.arange(count)
    for piece in np.flatnonzero((hollow_of >= 0) & ~np.array([len(c) for c in enclosed], bool)):
        joined[piece] = hollow_of[piece]
    for _ in range(count):
        if np.array_equal(joined[joined], joined):
            break
        joined = joined[joined]
    pieces, merged = np.unique(joined, return_inverse=True)
    face_piece = merged[face_piece]
    enclosed = [enclosed[piece] for piece in pieces]
    face_counts = np.bincount(face_piece, minlength=len(pieces))
    counts = np.array([len(cells) for cells in enclosed], dtype=np.int64)
    order = np.lexsort((np.arange(len(pieces)), -face_counts, -counts))

    rank = np.empty(len(pieces), dtype=np.int64)
    rank[order] = np.arange(len(pieces))
    face_order = np.lexsort((np.arange(len(faces)), rank[face_piece]))
    point_rank = np.full(len(points), len(pieces), dtype=np.int64)
    point_rank[corners] = rank[face_piece].repeat(3)
    point_order = np.lexsort((np.arange(len(points)), point_rank))
    renumbered = np.empty(len(points), dtype=np.int64)
    renumbered[point_order] = np.arange(len(points))
    vertex_counts = np.bincount(point_rank, minlength=len(pieces) + 1)

    origin = np.asarray(origin, dtype=float)
    nz, ny, nx = (int(value) for value in shape)
    for piece in order:
        record["faces"].append(int(face_counts[piece]))
        record["vertices"].append(int(vertex_counts[rank[piece]]))
        record["cells"].append(int(counts[piece]))
        flats.append(np.asarray(enclosed[piece], dtype=np.int64))
        if not counts[piece]:
            for name in PIECE_DIMENSIONS:
                record[name].append(None)
            record["characteristics"].append(None)
            continue
        k, j, i = np.unravel_index(enclosed[piece], (nz, ny, nx))
        centres = origin + (np.column_stack((i, j, k)) + 0.5) * cell
        measured = of_cells(centres, cell, terrain_of=terrain).record()
        for name in PIECE_DIMENSIONS:
            value = measured[name]
            record[name].append(None if value is None else round(float(value), 1))
        record["characteristics"].append(
            _piece_characteristics(centres, cell, (k, j, i), grid, resolved, doi_basis, ensemble)
        )
    return (points[point_order], renumbered[faces[face_order]]), record, flats


def _piece_characteristics(centres, cell, index, grid, resolved, doi_basis, ensemble) -> dict:
    """One piece's characteristics (``body_characteristics.of_cells``): a geophysical anomaly
    body, with the share of its columns open at depth, of its cells inside the depth of
    investigation and of its cells every ensemble member holds, each where it can be read."""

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
        ground = grid[box] if resolved is None else np.where(resolved[box], grid[box], np.nan)
        mask = np.zeros(ground.shape, dtype=bool)
        mask[k - box[0].start, j - box[1].start, i - box[2].start] = True
        open_share = open_base_fraction(mask, ground)
    found = {"kind": ANOMALY_BODY, **characterise(centres, cell, open_fraction=open_share)}
    if resolved is not None:
        found["inside_doi_share"] = round(float(np.mean(resolved[k, j, i])), 3)
        found["doi_basis"] = doi_basis
    if ensemble is not None:
        found["ensemble_share"] = round(float(np.mean(ensemble[k, j, i])), 3)
    return found


def _enclosed_cells(
    points, faces, face_piece, count, origin, cell, shape
) -> tuple[list[np.ndarray], np.ndarray]:
    """The flat (z, y, x) indices of the cells of the lattice whose centres each of ``count``
    pieces of a closed surface encloses, a cell enclosed by several pieces going to the
    innermost of them and none where an even number enclose it (the hollow of a piece); and for
    each piece that is the face of such a hollow the piece around it, else -1.

    A vertical line through each column's centre is crossed by every piece's triangles; between
    the first crossing and the second, the third and the fourth and so on it is inside the
    piece. The lines stand a thousandth of a cell off the centres, by irrational fractions of a
    cell, since a surface contoured on samples finer than the cells has corners right over the
    centres, where a line would cross two triangles at once or none."""

    ox, oy, oz = (float(value) for value in origin)
    nz, ny, nx = (int(value) for value in shape)
    dx, dy = 1e-3 * np.sqrt(2.0) * cell, 1e-3 * np.sqrt(3.0) * cell
    triangles = np.asarray(points, dtype=float)[faces]
    crossing_piece, crossing_column, crossing_z = [], [], []
    for start in range(0, len(faces), PIECE_TEST_FACES):
        block = triangles[start : start + PIECE_TEST_FACES]
        low, high = block[:, :, :2].min(axis=1), block[:, :, :2].max(axis=1)
        first_i = np.clip(np.ceil((low[:, 0] - ox - dx) / cell - 0.5), 0, nx).astype(np.int64)
        last_i = np.clip(np.floor((high[:, 0] - ox - dx) / cell - 0.5), -1, nx - 1).astype(np.int64)
        first_j = np.clip(np.ceil((low[:, 1] - oy - dy) / cell - 0.5), 0, ny).astype(np.int64)
        last_j = np.clip(np.floor((high[:, 1] - oy - dy) / cell - 0.5), -1, ny - 1).astype(np.int64)
        wide = np.maximum(last_i - first_i + 1, 0)
        tall = np.maximum(last_j - first_j + 1, 0)
        tested = np.repeat(np.arange(len(block)), wide * tall)
        if not len(tested):
            continue
        offset = np.arange(len(tested)) - np.repeat(
            np.cumsum(wide * tall) - wide * tall, wide * tall
        )
        i = first_i[tested] + offset % wide[tested]
        j = first_j[tested] + offset // wide[tested]
        px, py = ox + (i + 0.5) * cell + dx, oy + (j + 0.5) * cell + dy
        a, b, c = (block[tested, corner] for corner in range(3))
        area = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1])
        with np.errstate(divide="ignore", invalid="ignore"):
            share_a = ((b[:, 0] - px) * (c[:, 1] - py) - (c[:, 0] - px) * (b[:, 1] - py)) / area
            share_b = ((c[:, 0] - px) * (a[:, 1] - py) - (a[:, 0] - px) * (c[:, 1] - py)) / area
            share_c = 1.0 - share_a - share_b
        hit = (area != 0) & (share_a >= 0) & (share_b >= 0) & (share_c >= 0)
        crossing_piece.append(face_piece[start + tested[hit]])
        crossing_column.append(j[hit] * nx + i[hit])
        crossing_z.append(
            share_a[hit] * a[hit, 2] + share_b[hit] * b[hit, 2] + share_c[hit] * c[hit, 2]
        )
    if not crossing_piece:
        return [np.zeros(0, dtype=np.int64)] * count, np.full(count, -1, dtype=np.int64)
    piece = np.concatenate(crossing_piece)
    column = np.concatenate(crossing_column)
    z = np.concatenate(crossing_z)
    order = np.lexsort((z, column, piece))
    piece, column, z = piece[order], column[order], z[order]
    # A line through an edge two triangles share crosses both at one height: it crosses once.
    same = (piece[1:] == piece[:-1]) & (column[1:] == column[:-1])
    repeated = np.concatenate(([False], same & (np.diff(z) <= 1e-6 * cell)))
    piece, column, z = piece[~repeated], column[~repeated], z[~repeated]
    starts = np.flatnonzero(
        np.concatenate(([True], (piece[1:] != piece[:-1]) | (column[1:] != column[:-1])))
    )
    position = np.arange(len(z)) - np.repeat(starts, np.diff(np.append(starts, len(z))))
    entering = np.flatnonzero(position % 2 == 0)
    # A line left inside at its last crossing met an open edge: that last crossing is dropped.
    paired = entering[
        (entering + 1 < len(z))
        & (piece[np.minimum(entering + 1, len(z) - 1)] == piece[entering])
        & (column[np.minimum(entering + 1, len(z) - 1)] == column[entering])
    ]
    bottom = np.clip(np.ceil((z[paired] - oz) / cell - 0.5), 0, nz).astype(np.int64)
    top = np.clip(np.ceil((z[paired + 1] - oz) / cell - 0.5), 0, nz).astype(np.int64)
    layers = np.maximum(top - bottom, 0)
    inside_piece = np.repeat(piece[paired], layers)
    first = np.repeat(np.cumsum(layers) - layers, layers)
    layer = np.repeat(bottom, layers) + np.arange(len(inside_piece)) - first
    inside_cell = layer * ny * nx + np.repeat(column[paired], layers)

    # The innermost of the pieces enclosing a cell is the one of the smallest box.
    box_low = np.full((count, 3), np.inf)
    box_high = np.full((count, 3), -np.inf)
    np.minimum.at(box_low, face_piece, triangles.min(axis=1))
    np.maximum.at(box_high, face_piece, triangles.max(axis=1))
    smallest = np.argsort(np.prod(box_high - box_low, axis=1), kind="stable")
    innermost = np.empty(count, dtype=np.int64)
    innermost[smallest] = np.arange(count)
    order = np.lexsort((innermost[inside_piece], inside_cell))
    inside_piece, inside_cell = inside_piece[order], inside_cell[order]
    cells, first, enclosing = np.unique(inside_cell, return_index=True, return_counts=True)
    odd = enclosing % 2 == 1
    owner = inside_piece[first[odd]]
    by_owner = np.argsort(owner, kind="stable")
    bounds = np.searchsorted(owner[by_owner], np.arange(1, count))
    # In a hollow the innermost piece enclosing a cell is the hollow's face and the next its body.
    hollow = first[~odd & (enclosing > 1)]
    hollow_of = np.full(count, -1, dtype=np.int64)
    hollow_of[inside_piece[hollow]] = inside_piece[hollow + 1]
    return np.split(cells[odd][by_owner], bounds), hollow_of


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
    ``origin`` (``isosurfaces.refine_grid``'s): its first sample at the first cell's centre."""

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

    from mining_pipeline.core.magnetics import isosurfaces

    fine_values = isosurfaces.refine_grid(values, origin, cell, refine)[0]
    fine_index = isosurfaces.refine_grid(index, origin, cell, refine)[0]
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
    # places it (`isosurfaces.extract_isosurface`).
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
