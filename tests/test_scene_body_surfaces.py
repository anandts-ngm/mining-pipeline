"""The surface every body of the 3-D view is drawn as unless the reader asks for its blocks (the
owner's decision of 10 December 2026, ``scene_solids.cell_surface``): contoured between the cell
centres on the model as inverted, nothing smoothed, it holds exactly the centres of the cells the
blocks draw, each piece a closed surface of its own, and comes in its part inside and its part
beyond the depth of investigation by the cell each triangle lies by. A coincidence's and a
deposit body's are contoured on a field whose cells at or above 1 are exactly theirs; a field
that does not reproduce the cells gives way to the cells themselves. The page's record carries
the surface beside the cells (test_scene_solid_pieces), and Show bodies as blocks, under Display,
switches between them (test_scene_three_engine)."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.datasets.scientific_scene import (
    compressed_geometry,
    decode_display_surface,
)
from mining_pipeline.products.scene_compose import body_surface, cell_mask, cell_record, mask_cells
from mining_pipeline.products.scene_solids import (
    CELL_LEVEL,
    _contoured_values,
    cell_pieces,
    cell_surface,
)

ORIGIN = (1000.0, 2000.0, 300.0)
CELL = 10.0


def drawn_surface(mask: dict) -> dict:
    """A body's surface as a shell's is made, on a field of 2 in each of the mask's cells and 0.2
    in every other, contoured at 1."""

    held, _, origin, cell = mask_cells(mask)
    return _surface(mask, (np.where(held, 2.0, 0.2), origin, cell, 1.0))


def _surface(mask: dict, field=None) -> dict:
    surface = cell_surface(mask, field)
    assert surface is not None
    return surface


def _inside(mask: dict, field=None) -> tuple[np.ndarray, np.ndarray]:
    return decode_display_surface(_surface(mask, field)["inside"])


def _winding(points: np.ndarray, faces: np.ndarray, queries: np.ndarray) -> np.ndarray:
    """How many times the closed triangles wind round each query point (1 inside a surface
    wound outward, 0 outside): the sum of the solid angles they subtend over 4 pi (Van Oosterom
    and Strackee, 1983)."""

    a, b, c = (points[faces[:, n]][None] - queries[:, None] for n in range(3))
    la, lb, lc = (np.linalg.norm(v, axis=2) for v in (a, b, c))

    def dot(u, v):
        return np.einsum("qti,qti->qt", u, v)

    turned = dot(a, np.cross(b, c))
    below = la * lb * lc + dot(a, b) * lc + dot(b, c) * la + dot(c, a) * lb
    return np.arctan2(turned, below).sum(axis=1) / (2 * np.pi)


def _centres(shape, origin=ORIGIN, cell=CELL) -> np.ndarray:
    k, j, i = np.indices(shape).reshape(3, -1)
    return np.asarray(origin) + (np.column_stack((i, j, k)) + 0.5) * cell


def _groups(part: dict) -> list[tuple[np.ndarray, np.ndarray]]:
    """Each piece's corners and triangles of one part of a surface."""

    points, faces = decode_display_surface(part)
    ends = np.cumsum([0, *part["triangle_groups"]])
    return [(points, faces[ends[k] : ends[k + 1]]) for k in range(len(ends) - 1)]


def test_each_piece_holds_exactly_the_centres_of_its_own_cells():
    """On a field of random values every piece's surface winds once round the centre of each of
    its cells and round no other cell's, those of the pieces it meets at an edge or a corner
    included; a lone cell is wrapped on its own."""

    rng = np.random.default_rng(10)
    values = rng.random((5, 6, 7))
    values[1:4, 2:5, 2:5][values[1:4, 2:5, 2:5] >= 0.6] = 0.1
    values[2, 3, 3] = 0.95  # a lone cell in a hollow of low values
    held = values >= 0.6
    mask = cell_mask(held, ORIGIN, CELL)
    surface = _surface(mask, (values, ORIGIN, CELL, 0.6))
    assert set(surface) == {"inside"}
    pieces = cell_pieces(held)
    assert len(surface["inside"]["triangle_groups"]) == len(pieces) > 5
    centres = _centres(held.shape)
    lone = int(np.ravel_multi_index((2, 3, 3), held.shape))
    assert [lone] in [flat.tolist() for flat in pieces]
    for flat, (points, faces) in zip(pieces, _groups(surface["inside"]), strict=True):
        assert len(faces)
        expected = np.zeros(held.size)
        expected[flat] = 1.0
        assert np.allclose(_winding(points, faces, centres), expected, atol=1e-6)


def test_pieces_meeting_at_an_edge_or_a_corner_stay_two_surfaces():
    """Two cells meeting along an edge, with the two cells beside both just short of the level,
    contour as one surface where the field is contoured whole; contoured piece by piece, each is
    a surface of its own round its own centre, as its blocks are pieces of their own. So is a
    third cell meeting one of them at a corner."""

    from mining_pipeline.core.magnetics import isosurfaces

    values = np.full((3, 4, 4), 0.2)
    values[1, 1, 1] = values[1, 2, 2] = 2.0  # meet along an edge
    values[1, 1, 2] = values[1, 2, 1] = 0.9  # beside both, just short of 1
    values[2, 3, 3] = 2.0  # meets the second at a corner
    held = values >= 1.0
    whole = isosurfaces.contour_triangles(
        *isosurfaces.contour_samples(values, ORIGIN, CELL, 2), 1.0
    )
    assert whole is not None
    joined = _winding(*whole, _centres(held.shape)[np.flatnonzero(held)])
    assert np.allclose(joined, 1.0, atol=1e-6)  # one surface round all three
    surface = _surface(cell_mask(held, ORIGIN, CELL), (values, ORIGIN, CELL, 1.0))
    groups = _groups(surface["inside"])
    assert len(groups) == 3 and all(len(faces) for _, faces in groups)
    centres = _centres(held.shape)[np.flatnonzero(held)]
    windings = np.array([_winding(points, faces, centres) for points, faces in groups])
    assert np.allclose(windings, np.eye(3), atol=1e-6)


def test_a_surface_is_split_inside_and_beyond_the_depth_of_investigation_by_its_cells():
    """A column of four cells whose lower two lie beyond the depth of investigation, and a lone
    cell wholly beyond it: each triangle is in the part of the cell of its piece nearest it, so
    the column's surface parts where its cells do, and the lone cell's surface is all beyond."""

    held = np.zeros((6, 3, 5), bool)
    held[1:5, 1, 1] = True
    held[2, 1, 3] = True
    beyond = np.zeros_like(held)
    beyond[1:3] = True
    mask = cell_mask(held, ORIGIN, CELL, beyond=beyond)
    surface = drawn_surface(mask)
    assert surface["inside"]["triangle_groups"][1] == 0
    assert all(surface["beyond"]["triangle_groups"])
    # The column's cells inside lie above RL 300 + 3 x 10; those beyond below it.
    parting = ORIGIN[2] + 3 * CELL
    (inside, _), (beyond_column, beyond_lone) = (
        _groups(surface["inside"]),
        _groups(surface["beyond"]),
    )
    for (points, faces), above in ((inside, True), (beyond_column, False)):
        middles = points[faces].mean(axis=1)
        assert len(middles) and ((middles[:, 2] > parting) == above).all()
    # Together the column's parts are one closed surface round its four cells; the lone cell's
    # part beyond is one round its own. Held cells in (z, y, x) order: the column's lowest two,
    # the lone cell, the column's upper two.
    centres = _centres(held.shape)[np.flatnonzero(held)]
    points, more = inside[0], beyond_column[0]
    column = np.vstack((points, more)), np.vstack((inside[1], beyond_column[1] + len(points)))
    assert np.allclose(_winding(*column, centres), [1, 1, 0, 1, 1], atol=1e-6)
    assert np.allclose(_winding(*beyond_lone, centres), [0, 0, 1, 0, 0], atol=1e-6)
    # A reader that is not the page takes both parts together, or the cells' faces where the
    # record holds no surface.
    whole, triangles = body_surface({"cell_mask": mask, "surface": surface})
    assert len(triangles) == sum(surface["inside"]["triangle_groups"]) + sum(
        surface["beyond"]["triangle_groups"]
    )
    assert len(body_surface({"cell_mask": mask})[1]) == 2 * (4 * 4 + 2 + 6)


def test_the_surface_keeps_its_pieces_runs_through_meshoptimizer():
    """The scene's codecs put each piece's triangles in the vertex cache's order within its own
    run, so the runs the page finds the pieces by still hold their pieces' triangles."""

    held = np.zeros((4, 5, 6), bool)
    held[1, 1, 1:4] = True
    held[2, 3, 4] = True
    surface = drawn_surface(cell_mask(held, ORIGIN, CELL))
    (body,) = compressed_geometry({"bodies": [{"surface": surface}]})["bodies"]
    packed = body["surface"]["inside"]
    assert packed["geometry_codec"] == "meshopt"
    assert packed["triangle_groups"] == surface["inside"]["triangle_groups"]
    for (before, faces), (after, packed_faces) in zip(
        _groups(surface["inside"]), _groups(packed), strict=True
    ):
        assert {tuple(sorted(map(tuple, np.round(before[t], 3)))) for t in faces} == {
            tuple(sorted(map(tuple, np.round(after[t], 3)))) for t in packed_faces
        }
    # Runs that do not count the surface's triangles are refused, not reordered across.
    wrong = {**surface["inside"], "triangle_groups": [1, *surface["inside"]["triangle_groups"]]}
    with pytest.raises(ValueError, match="triangle groups"):
        compressed_geometry({"bodies": [{"surface": {"inside": wrong}}]})


def test_a_field_that_does_not_hold_the_cells_gives_way_to_the_cells_themselves():
    """The field contoured must reproduce the mask: a held cell short of the level, or a field on
    another lattice, gives way to the cells themselves, 1 in each held cell and 0 in every other,
    at CELL_LEVEL. A cell at or above the level that the mask does not hold, another body's, is
    blank, so the surface closes at the face of the last held cell, not between the centres."""

    held = np.zeros((3, 3, 4), bool)
    held[1, 1, 1] = True
    mask = cell_mask(held, ORIGIN, CELL)
    values = np.where(held, 2.0, 0.2)
    origin = np.asarray(ORIGIN)
    assert _contoured_values(held, origin, CELL, (values, ORIGIN, CELL, 1.0))[1] == 1.0
    short = values.copy()
    short[1, 1, 1] = 0.9
    shifted = (ORIGIN[0] + CELL / 2, ORIGIN[1], ORIGIN[2])
    for field in (None, (short, ORIGIN, CELL, 1.0), (values, shifted, CELL, 1.0)):
        found, level = _contoured_values(held, origin, CELL, field)
        assert level == CELL_LEVEL and np.array_equal(found, np.pad(held, 1).astype(float))
    # Another body's cell east of it: the surface stops on the face between them, within the
    # 2.5 cm a stored corner may move; beside a cell below the level it crosses beyond the face,
    # between the two cells' centres.
    other = values.copy()
    other[1, 1, 2] = 2.0
    points, _ = _inside(mask, (other, ORIGIN, CELL, 1.0))
    face = ORIGIN[0] + 2 * CELL
    assert abs(points[:, 0].max() - face) <= 0.025
    points, _ = _inside(mask, (values, ORIGIN, CELL, 1.0))
    assert points[:, 0].max() > face + 0.05 * CELL


@pytest.mark.parametrize("kind", ["coincidence", "deposit"])
def test_a_coincidence_and_a_deposit_body_are_contoured_on_fields_holding_their_cells(
    tmp_path, kind
):
    """A coincidence is contoured on the smaller of each model's value over its own level, a
    deposit (inventory) body on its model's value over its level (``body_coincidence``), each at
    1: the field reproduces the body's cells, so the surface follows the models between the
    centres rather than the cells' own 0 and 1, and holds exactly the body's centres."""

    from mining_pipeline.core.interpretation.body_coincidence import coincidences
    from tests.test_body_coincidence import _bodies

    magnetic, chargeable = _bodies(tmp_path, ((7, 11), (4, 8), (6, 9)))
    if kind == "coincidence":
        (body,) = coincidences(magnetic, chargeable)
        centres, cell = body.centres, body.cell
    else:
        (body,) = magnetic
        cell = body.painted.cell
        centres = body.painted.anchor + (body.index + 0.5) * cell
    mask = cell_record(centres, cell)
    held, _, origin, _ = mask_cells(mask)
    grid, corner, spacing = body.field()
    assert _contoured_values(held, origin, cell, (grid, corner, spacing, 1.0))[1] == 1.0
    points, faces = _inside(mask, (grid, corner, spacing, 1.0))
    cells_only, _ = _inside(mask)
    assert points.shape != cells_only.shape or not np.allclose(points, cells_only)
    everywhere = _centres(np.pad(held, 1).shape, origin - cell, cell)
    expected = np.pad(held, 1).ravel().astype(float)
    assert np.allclose(_winding(points, faces, everywhere), expected, atol=1e-6)
