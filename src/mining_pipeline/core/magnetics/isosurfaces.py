"""The surface a level of a model is drawn as: the model, painted on a regular grid and masked
(``bodies.build_regular_grid``), smoothed, cut to the cells its masks keep, sampled finer and
contoured with marching cubes.

A run's shells (``bodies.write_scope_bodies``), the 3-D view's solids of them
(``products.scene_solids``) and its coincidences (``products.scene_coincidence``) are all
contoured here on the same samples, so where a mask blanks the next cell each closes at the face
of the last cell it wraps.
"""

from __future__ import annotations

import numpy as np

MAX_TRIANGLES = 40_000
#: How many times finer than its model's cells a shell, and the view's solid of it, is contoured
#: (:func:`refine_grid`). On the cells themselves a surface cuts every cell corner, and where a
#: mask blanks the next cell it closes at the centre of the last cell it wraps; on samples
#: interpolated between the cell centres it follows the field and closes at that cell's face, so
#: a cell above the level is wrapped whole.
CONTOUR_REFINE = 2
#: The most samples a grid is contoured on: a grid whose finer samples would exceed this is
#: contoured on its own cells (:func:`contour_refine`), so a whole-area model does not cost
#: gigabytes. It is counted after the grid is cut to the cells its masks keep.
REFINED_SAMPLES = 20_000_000
#: Cells kept around the masked model when its grid is cut for contouring
#: (:func:`crop_to_finite`): the Gaussian of one cell a percentile level is smoothed with reads
#: four cells (four standard deviations) away.
CROP_MARGIN_CELLS = 4
#: The surface pass a shell contoured on a smoothed model takes (:func:`_tidy_surface`): this
#: many iterations of a Taubin filter with this pass band, which the 3-D view states beside the
#: shell.
TAUBIN_ITERATIONS = 20
TAUBIN_PASS_BAND = 0.1


def smooth_grid(grid: np.ndarray, sigma_cells: float = 1.0) -> np.ndarray:
    """Normalised Gaussian smoothing that ignores NaN cells and leaves them NaN."""

    from scipy import ndimage

    if sigma_cells <= 0:
        return grid
    finite = np.isfinite(grid)
    filled = np.where(finite, grid, 0.0)
    numerator = ndimage.gaussian_filter(filled, sigma_cells, mode="nearest")
    weight = ndimage.gaussian_filter(finite.astype(float), sigma_cells, mode="nearest")
    with np.errstate(invalid="ignore", divide="ignore"):
        smoothed = numerator / weight
    smoothed[~finite] = np.nan
    return smoothed


def crop_to_finite(grid: np.ndarray, origin, cell: float, *others: np.ndarray, margin: int):
    """``grid``, and ``others`` of its shape, cut to the box of its finite cells widened by
    ``margin`` cells on every side (as far as the grid reaches), with the cut grid's origin.

    A model painted whole spans its padding, kilometres of cells its masks then blank. Cut to
    the cells left, the same surface is contoured from a small part of the samples. A margin at
    least as wide as a smoothing's reach leaves the smoothing unchanged, since every cell it
    reads beyond the box is blank either way. A grid with no finite cell is returned whole.
    """

    finite = np.isfinite(grid)
    if not finite.any():
        return grid, tuple(float(value) for value in origin), others
    box = []
    for axis in range(grid.ndim):
        present = np.flatnonzero(finite.any(axis=tuple(a for a in range(grid.ndim) if a != axis)))
        box.append(
            slice(
                max(int(present[0]) - margin, 0),
                min(int(present[-1]) + 1 + margin, grid.shape[axis]),
            )
        )
    # The grid's axes run (z, y, x); its origin is (x, y, z).
    shifted = (
        float(origin[0]) + box[2].start * cell,
        float(origin[1]) + box[1].start * cell,
        float(origin[2]) + box[0].start * cell,
    )
    window = tuple(box)
    return grid[window], shifted, tuple(other[window] for other in others)


def refine_grid(
    grid: np.ndarray, origin, cell: float, refine: int
) -> tuple[np.ndarray, tuple[float, ...], float]:
    """``grid`` sampled ``refine`` times finer for contouring a display, with the finer grid's
    origin and cell: a sample at every cell centre and ``refine - 1`` between each pair of
    neighbouring centres.

    Values are interpolated linearly between the cell centres, so a surface follows the field
    between cells instead of cutting each cell corner. Every centre is itself a sample, so a
    cell keeps its own value. Sampled only between the centres a lone cell loses to its
    neighbours: twice as fine, its eight nearest samples each take 27/64 of it, and a cell at
    twice a level falls below it.

    A sample is read only from those of its cells that hold a value, each keeping its share of
    the interpolation and the shares scaled to sum to one, and is blank only where all of them
    are blank. So a sample beside blank cells (below a sensitivity floor, outside a footprint,
    above the ground) is neither dragged towards a fill value nor lent a value from beyond them,
    and a surface closes at the face of the last cell it wraps: the samples on the face between
    a cell and a blank one take that cell's value, so a level the cell does not reach is not
    reached there either.
    """

    finite = np.isfinite(grid)
    if refine <= 1 or not finite.any():
        return grid, tuple(float(value) for value in origin), cell
    total = np.where(finite, grid, 0.0)
    weight = finite.astype(float)
    for axis, size in enumerate(grid.shape):
        sample = np.arange((size - 1) * refine + 1)
        below, above = sample // refine, -(-sample // refine)
        share = ((sample % refine) / refine).reshape(
            [-1 if other == axis else 1 for other in range(grid.ndim)]
        )
        total = np.take(total, below, axis) * (1.0 - share) + np.take(total, above, axis) * share
        weight = np.take(weight, below, axis) * (1.0 - share) + np.take(weight, above, axis) * share
    with np.errstate(divide="ignore", invalid="ignore"):
        fine = np.where(weight > 0.0, total / weight, np.nan)
    # The first sample is the first cell's centre, so the finer grid starts short of the grid's
    # corner by the difference of their half cells.
    shift = (cell - cell / refine) / 2.0
    return fine, tuple(float(value) + shift for value in origin), cell / refine


def contour_refine(grid: np.ndarray) -> int:
    """How many times finer than its cells ``grid`` is contoured: ``CONTOUR_REFINE``, or 1 where
    its finer samples would exceed ``REFINED_SAMPLES``.

    A run's shells and the view's solids of them decide by this one rule on the same grid, cut to
    the cells its masks keep (:func:`crop_to_finite`), so a shell and its solid are contoured on
    the same samples and close at the same place where a mask blanks the next cell.
    """

    return CONTOUR_REFINE if grid.size * CONTOUR_REFINE**3 <= REFINED_SAMPLES else 1


def contour_samples(
    grid: np.ndarray, origin, cell: float, refine: int
) -> tuple[np.ndarray, tuple[float, ...], float]:
    """The samples a shell or a solid of ``grid`` is contoured on, with their origin and spacing:
    ``grid`` with one blank cell added on every side, sampled ``refine`` times finer
    (:func:`refine_grid`); ``grid`` itself where ``refine`` is 1.

    The finer samples run from the first cell's centre to the last one's, so without the blank
    cells a surface would close at the centres of the cells on the grid's own edge, such as the
    highest cells of a model whose top is the ground, and at the faces of every other cell a
    blank one ends. With them every cell is closed at its face. Model cell ``k`` along an axis
    is sample ``refine * (k + 1)``.
    """

    if refine <= 1:
        return grid, tuple(float(value) for value in origin), float(cell)
    padded = np.pad(grid, 1, mode="constant", constant_values=np.nan)
    return refine_grid(padded, tuple(float(value) - cell for value in origin), cell, refine)


def extract_isosurface(grid: np.ndarray, origin, cell: float, level: float, *, smooth: bool = True):
    """Closed triangulated surface (E, N, Z vertices) where the grid exceeds ``level``.

    The surface crosses between the centre of each cell above the level and the centre of its
    neighbour below, so it lies within half a cell of the faces of the cells it wraps. A blank
    cell counts as far below the level, so beside one the surface closes near the centre of the
    last cell it wraps. On the samples of :func:`contour_samples` the last sample beside a blank
    model cell lies on the face of the model cell it is read from, so there the surface closes
    at that face. With ``smooth`` it then takes the surface pass (:func:`_tidy_surface`), which
    is for a model already smoothed: the surface of a model as inverted is left as contoured.
    """

    from skimage import measure

    finite = np.isfinite(grid)
    if not finite.any() or np.nanmax(grid) <= level:
        return None
    floor = min(float(np.nanmin(grid)), level) - abs(level) - 1.0
    volume = np.where(finite, grid, floor)
    volume = np.pad(volume, 1, mode="constant", constant_values=floor)
    try:
        vertices, faces, _normals, _values = measure.marching_cubes(
            volume, level=level, spacing=(cell, cell, cell), allow_degenerate=False
        )
    except ValueError, RuntimeError:
        return None
    if not len(faces):
        return None
    # Samples lie at cell centres; remove the padding and retain the half-cell offset.
    world = np.column_stack(
        (
            origin[0] + vertices[:, 2] - cell / 2,
            origin[1] + vertices[:, 1] - cell / 2,
            origin[2] + vertices[:, 0] - cell / 2,
        )
    )
    return _tidy_surface(world, faces, smooth=smooth)


def _tidy_surface(vertices: np.ndarray, faces: np.ndarray, *, smooth: bool = True):
    """The contoured triangles as one clean surface, thinned to ``MAX_TRIANGLES`` and, with
    ``smooth``, passed through a Taubin filter.

    The filter is a low-pass several cells wide, so it also shrinks whatever is as narrow as the
    cells. Measured on blocks of cells contoured as inverted, it leaves a single cell 0.00 of
    its contoured volume, a rod one cell wide 0.13, a cube two cells wide 0.76 and a cube three
    cells wide 0.97. A narrow strong body is what a fixed level exists to show, so the surface
    of a model as inverted is not filtered; a model already smoothed holds nothing that narrow.
    """

    import pyvista as pv

    cells = np.column_stack((np.full(len(faces), 3), faces)).ravel()
    surface = pv.PolyData(vertices, cells).clean()
    # Cleaning merges coincident points, which can collapse a sliver triangle into a line or a
    # vertex cell; keep polygon cells only, then make sure every polygon is a triangle.
    surface = pv.PolyData(surface.points, faces=surface.faces).clean().triangulate()
    if surface.n_cells == 0 or not surface.is_all_triangles:
        return None
    try:
        if surface.n_cells > MAX_TRIANGLES:
            surface = surface.decimate_pro(
                1.0 - MAX_TRIANGLES / surface.n_cells, preserve_topology=True
            )
        if smooth:
            surface = surface.smooth_taubin(n_iter=TAUBIN_ITERATIONS, pass_band=TAUBIN_PASS_BAND)
    except ValueError, RuntimeError:
        # Decimation or smoothing is cosmetic; a body that resists them is still a body.
        pass
    surface = surface.compute_normals(consistent_normals=True, auto_orient_normals=True)
    return surface
