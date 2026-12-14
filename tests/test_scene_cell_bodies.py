"""The page's reading of a body's cells (``SceneCellBodies``) against the pipeline's writing of
them (``scene_compose.cell_mask``): the bits read back as written, bit (k x ny + j) x nx + i;
the faces drawn are the outer faces of the cells, those beyond the depth of investigation only
where they face no held cell, as ``scene_compose.mask_surface`` exports them; the pieces are
the cells joined through their faces, numbered as ``scene_solids.cell_pieces`` numbers them; a
line's crossings and a dropper's top are read on the cells."""

from __future__ import annotations

import json

import numpy as np

from mining_pipeline.products.scene_compose import cell_mask, mask_cells, mask_surface
from mining_pipeline.products.scene_solids import cell_pieces
from tests.helpers.browser import require_node, run_node, viewer_scripts


def cell_scripts(*names: str) -> str:
    """The viewer scripts ``names`` with the asset loader before them, for node: the loader
    sets ``window.SceneAssets``, and node's ``window`` is its global object."""

    return "globalThis.window=globalThis;\n" + viewer_scripts("scene_asset_loader.js", *names)


def _read(tmp_path, masks: dict, script: str) -> dict:
    """What ``script`` (JavaScript, given ``cells``, each mask of ``masks`` read by the page)
    sets on ``out``, as JSON."""

    checks = f"""
const masks={json.dumps(masks)},out={{}};
(async()=>{{const cells={{}};for(const [name,mask] of Object.entries(masks))cells[name]=await SceneCellBodies.read(mask);
{script}
console.log(JSON.stringify(out));}})().catch(error=>{{console.error(error);process.exitCode=1;}});
"""
    node = require_node("the page's reading of a body's cells")
    result = run_node(node, tmp_path, cell_scripts("scene_cell_bodies.js") + checks)
    return json.loads(result.stdout.strip().splitlines()[-1])


def _triangles(positions, faces) -> set[tuple]:
    """Triangles as their corners' coordinates, each turned to start at its least corner so
    that two lists of one winding compare equal whatever their corners' numbering."""

    points = np.round(np.asarray(positions, float).reshape(-1, 3), 6)
    found = set()
    for triangle in np.asarray(faces, int).reshape(-1, 3):
        corners = [tuple(points[n]) for n in triangle]
        first = corners.index(min(corners))
        found.add(tuple(corners[first:] + corners[:first]))
    return found


def test_the_page_reads_a_bodys_cells_as_the_pipeline_wrote_them(tmp_path):
    rng = np.random.default_rng(7)
    held = rng.random((3, 4, 5)) < 0.5
    # Its corners held, so the box of held cells is the whole grid.
    held[0, 0, 0] = held[-1, -1, -1] = True
    beyond = held & (rng.random(held.shape) < 0.4)
    mask = cell_mask(held, (100.0, 200.0, -50.0), 5.0, beyond=beyond)
    out = _read(
        tmp_path,
        {"body": mask},
        """const c=cells.body,bit=(bits,n)=>(bits[n>>3]>>(n&7)&1)===1,count=c.nx*c.ny*c.nz;
out.shape=[c.nx,c.ny,c.nz];out.origin=c.origin;out.cell=c.cell;
out.held=[...Array(count).keys()].map(n=>bit(c.held,n));out.beyond=[...Array(count).keys()].map(n=>bit(c.beyond,n));
out.bounds=SceneCellBodies.bounds(c);""",
    )
    # Bit (k x ny + j) x nx + i is cell (i, j, k): the (z, y, x) grid's own order.
    assert out["shape"] == [5, 4, 3] and out["origin"] == [100.0, 200.0, -50.0] and out["cell"] == 5
    assert out["held"] == held.ravel().tolist()
    assert out["beyond"] == beyond.ravel().tolist()
    read_held, read_beyond, _, _ = mask_cells(mask)
    assert np.array_equal(read_held, held) and np.array_equal(read_beyond, beyond)
    assert out["bounds"] == [100.0, 200.0, -50.0, 125.0, 220.0, -35.0]


def test_a_body_is_drawn_as_its_cells_outer_faces(tmp_path):
    """Two cells side by side draw ten faces, none between them; a column of three whose lowest
    cell is beyond the depth of investigation draws its two cells inside as one closed solid and
    the cell beyond on the five faces that face no held cell. Every face is wound outward, and
    the faces are those the pipeline exports (``mask_surface``)."""

    pair = cell_mask(np.ones((1, 1, 2), bool), (0.0, 0.0, 0.0), 10.0)
    column = cell_mask(
        np.ones((3, 1, 1), bool),
        (0.0, 0.0, -30.0),
        10.0,
        beyond=np.array([True, False, False])[:, None, None],
    )
    held = np.zeros((3, 3, 3), bool)
    held[1] = True
    held[:, 1, 1] = True
    beyond = np.zeros_like(held)
    beyond[0] = True
    cross = cell_mask(held, (0.0, 0.0, 0.0), 10.0, beyond=beyond)
    masks = {"pair": pair, "column": column, "cross": cross}
    out = _read(
        tmp_path,
        masks,
        """const plain=s=>s&&{positions:[...s.positions],faces:[...s.faces]};
for(const [name,c] of Object.entries(cells)){const made=SceneCellBodies.surfaces(c);out[name]={inside:plain(made.inside),beyond:plain(made.beyond)};}""",
    )
    assert len(out["pair"]["inside"]["faces"]) == 3 * 2 * 10 and out["pair"]["beyond"] is None
    # Twelve corners: the two cells' shared face adds none of its own.
    assert len(out["pair"]["inside"]["positions"]) == 3 * 12
    assert len(out["column"]["inside"]["faces"]) == 3 * 2 * 10
    assert len(out["column"]["beyond"]["faces"]) == 3 * 2 * 5
    for name, mask in masks.items():
        for part in ("inside", "beyond"):
            drawn = out[name][part]
            exported = mask_surface(mask, part)
            if drawn is None:
                assert len(exported[1]) == 0, (name, part)
                continue
            assert _triangles(drawn["positions"], drawn["faces"]) == _triangles(*exported), (
                name,
                part,
            )
            # Outward: each triangle's normal points away from its own cell's middle, which lies
            # half a cell behind the face.
            points = np.asarray(drawn["positions"]).reshape(-1, 3)
            for a, b, c in np.asarray(drawn["faces"]).reshape(-1, 3):
                normal = np.cross(points[b] - points[a], points[c] - points[a])
                inward = (points[a] + points[b] + points[c]) / 3 - 5.0 * normal / np.linalg.norm(
                    normal
                )
                own = np.floor((inward - mask["origin"]) / 10.0).astype(int)
                k, j, i = own[2], own[1], own[0]
                cells = mask_cells(mask)
                member = (cells[0] & ~cells[1]) if part == "inside" else cells[1]
                assert member[k, j, i], (name, part, own)


def test_a_bodys_pieces_are_numbered_as_the_pipeline_numbers_them(tmp_path):
    """Cells joined through a face are one piece; cells meeting at an edge or a corner are two.
    The piece of the most cells comes first, pieces of as many cells in the order of their first
    cell (x fastest, then y, then z), as ``scene_solids.cell_pieces`` numbers them."""

    held = np.zeros((3, 5, 7), bool)
    held[2, 4, 0:3] = True  # three cells in the top layer
    held[0, 0, 4:7] = True  # three cells, the first of all
    held[0, 2, 0:3] = True  # three cells, in a later row
    held[2, 0, 5:7] = True  # two cells
    held[1, 1, 4] = True  # one cell meeting the first piece at an edge
    held[1, 3, 3] = True  # one cell meeting the row at y = 2 at a corner
    mask = cell_mask(held, (0.0, 0.0, 0.0), 1.0)
    out = _read(
        tmp_path,
        {"body": mask},
        "const found=SceneCellBodies.pieces(cells.body);out.labels=[...found.labels];out.counts=found.counts;",
    )
    expected = np.full(held.size, -1)
    pieces = cell_pieces(mask_cells(mask)[0])
    for label, flat in enumerate(pieces):
        expected[flat] = label
    assert out["labels"] == expected.tolist()
    assert out["counts"] == [len(flat) for flat in pieces] == [3, 3, 3, 2, 1, 1]
    # Of the three pieces of three cells, the first is the one whose first cell comes first.
    firsts = [int(flat[0]) for flat in pieces[:3]]
    assert firsts == sorted(firsts)


#: JavaScript: ``ends``, a line's stretches inside a body (``SceneCellBodies.crossings``) as
#: the distances at which it passes in and out, nearest first.
ENDS = "const ends=found=>found.flatMap(s=>[s.from,s.to]);"


def test_a_line_crosses_the_cells_and_a_dropper_rises_from_the_shallowest_top(tmp_path):
    """A line along a row of cells with a gap passes in and out at the cells' faces, in metres
    from its start; one starting inside a held cell is in from its start; a slanting one enters
    and leaves a block where its faces are. A dropper rises from the middle of the top face of
    the cell whose top lies least far below the ground, never from one above it."""

    row = np.zeros((1, 1, 4), bool)
    row[0, 0, [0, 1, 3]] = True
    block = np.ones((6, 10, 10), bool)
    columns = np.zeros((4, 1, 3), bool)
    columns[:2, 0, 0] = True  # its top at RL -20
    columns[:4, 0, 1] = True  # its top at RL 0, above the ground
    columns[:3, 0, 2] = True  # its top at RL -10
    masks = {
        "row": cell_mask(row, (0.0, 0.0, 0.0), 10.0),
        "block": cell_mask(block, (-50.0, -50.0, -80.0), 10.0),
        "columns": cell_mask(columns, (0.0, 0.0, -40.0), 10.0),
    }
    out = _read(
        tmp_path,
        masks,
        f"""const B=SceneCellBodies,r=Math.SQRT1_2;{ENDS}
out.along=ends(B.crossings(cells.row,[-5,5,5],[1,0,0]));
out.inside=ends(B.crossings(cells.row,[15,5,5],[1,0,0]));
out.back=ends(B.crossings(cells.row,[45,5,5],[-1,0,0]));
out.slant=ends(B.crossings(cells.block,[-60,0,0],[r,0,-r]));
out.miss=ends(B.crossings(cells.block,[-60,0,10],[1,0,0]));
out.top=B.top(cells.columns,()=>-5);out.none=B.top(cells.columns,()=>-100);""",
    )
    assert out["along"] == [5, 25, 35, 45]
    assert out["inside"] == [0, 5, 15, 25]
    assert out["back"] == [5, 15, 25, 45]
    # From (-60, 0) east at 45 degrees down, in through the top at RL -20 and out through the
    # base at RL -80.
    assert np.allclose(out["slant"], [20 * 2**0.5, 80 * 2**0.5])
    assert out["miss"] == []
    # Under ground at RL -5 the top at RL 0 stands above it; of the others RL -10 lies nearest.
    assert out["top"] == [25.0, 5.0, -10.0]
    assert out["none"] is None


def test_a_stretch_is_split_where_its_cells_lie_beyond_the_depth_of_investigation(tmp_path):
    """A line along three held cells, only the middle one beyond the depth of investigation,
    passes through one stretch of 30 m in three parts, within, beyond and within, whose lengths
    add to the stretch's, read either way along the line; two cells beyond side by side are one
    part. A body whose record carries no depth of investigation of its cells (a deposit body's,
    ``cell_record``) is one stretch of one part, none of it marked beyond."""

    from mining_pipeline.products.scene_compose import cell_record

    row = np.ones((1, 1, 3), bool)
    middle = np.zeros_like(row)
    middle[0, 0, 1] = True
    four = np.ones((1, 1, 4), bool)
    inner = np.zeros_like(four)
    inner[0, 0, 1:3] = True
    masks = {
        "middle": cell_mask(row, (0.0, 0.0, 0.0), 10.0, beyond=middle),
        "inner": cell_mask(four, (0.0, 0.0, 0.0), 10.0, beyond=inner),
        "deposit": cell_record([[5.0, 5.0, 5.0], [15.0, 5.0, 5.0], [25.0, 5.0, 5.0]], 10.0),
    }
    out = _read(
        tmp_path,
        masks,
        """const B=SceneCellBodies,parts=found=>found.map(s=>[s.from,s.to,s.parts.map(p=>[p.from,p.to,p.beyond])]);
out.middle=parts(B.crossings(cells.middle,[-5,5,5],[1,0,0]));
out.back=parts(B.crossings(cells.middle,[35,5,5],[-1,0,0]));
out.inner=parts(B.crossings(cells.inner,[-5,5,5],[1,0,0]));
out.deposit=parts(B.crossings(cells.deposit,[-5,5,5],[1,0,0]));""",
    )
    assert out["middle"] == [
        [5, 35, [[5, 15, False], [15, 25, True], [25, 35, False]]],
    ]
    assert out["back"] == [[5, 35, [[5, 15, False], [15, 25, True], [25, 35, False]]]]
    for stretch in (*out["middle"], *out["back"]):
        assert sum(to - start for start, to, _ in stretch[2]) == stretch[1] - stretch[0] == 30
    assert out["inner"] == [[5, 45, [[5, 15, False], [15, 35, True], [35, 45, False]]]]
    assert out["deposit"] == [[5, 35, [[5, 35, False]]]]


def test_a_cell_holds_its_lower_faces_and_a_line_through_an_edge_or_corner_is_not_cut(tmp_path):
    """A cell holds the faces on its lower sides and not those on its upper ones, as a point is
    found in a cell (``SceneCellBodies.cellAt``, ``SceneModelCells.locate``): a line along the
    face two neighbouring bodies share lies in the upper body only, either way along it, and one
    a millimetre to either side in the body on that side, for each face and each axis along it.
    A line passing from one held cell to another through their shared edge or corner is one
    stretch, not two that touch, whichever axis the walk steps first; one grazing a held cell's
    edge or corner crosses none. So on cells of 1 m and of 25 m at a licence's coordinates."""

    cases, wanted = {}, {}
    for scale, origin in ((1.0, (0.0, 0.0, 0.0)), (25.0, (350000.5, 5010000.25, 1200.0))):
        o = np.asarray(origin)
        # Two single-cell bodies, the second above the first along ``face``.
        for face in range(3):
            step = np.eye(3)[face] * scale
            lower = cell_mask(np.ones((1, 1, 1), bool), tuple(o), scale)
            upper = cell_mask(np.ones((1, 1, 1), bool), tuple(o + step), scale)
            for axis in (a for a in range(3) if a != face):
                other = 3 - face - axis
                for offset in (0.0, -1e-3, 1e-3):
                    for sense in (1, -1):
                        start = o.copy()
                        start[other] += scale / 2
                        start[face] += scale + offset
                        start[axis] += -scale if sense == 1 else 2 * scale
                        along = np.eye(3)[axis] * sense
                        holder = "upper" if offset >= 0 else "lower"
                        for name, mask in (("lower", lower), ("upper", upper)):
                            key = f"{scale}:{face}:{axis}:{offset}:{sense}:{name}"
                            cases[key] = (mask, start.tolist(), along.tolist())
                            wanted[key] = [scale, 2 * scale] if name == holder else []
        # Two held cells meeting at an edge (along each pair of axes) or a corner, passed
        # through either way; and a held cell whose edge or corner the line only grazes.
        for axes in ((0, 1), (0, 2), (1, 2), (0, 1, 2)):
            shape = [1, 1, 1]
            for a in axes:
                shape[a] = 2
            diagonal = np.zeros(shape[::-1], bool)
            diagonal[0, 0, 0] = diagonal[tuple(1 if a in axes else 0 for a in (2, 1, 0))] = True
            grazed = np.zeros(shape[::-1], bool)
            grazed[tuple(1 if a == axes[0] else 0 for a in (2, 1, 0))] = True
            unit = np.array([1.0 if a in axes else 0.0 for a in range(3)])
            unit /= np.linalg.norm(unit)
            middle = np.array([0.0 if a in axes else 0.5 for a in range(3)]) * scale
            through = np.sqrt(len(axes)) * scale
            for sense in (1, -1):
                start = o + middle + (unit * np.sqrt(len(axes)) * scale * (-1 if sense == 1 else 3))
                for name, held in (("diagonal", diagonal), ("grazed", grazed)):
                    key = f"{scale}:{axes}:{sense}:{name}"
                    cases[key] = (
                        cell_mask(held, tuple(o), scale),
                        start.tolist(),
                        (unit * sense).tolist(),
                    )
                    wanted[key] = [through, 3 * through] if name == "diagonal" else []
    script = f"""{ENDS}const cases={json.dumps(cases)};
for(const [key,[mask,start,along]] of Object.entries(cases)){{const c=await SceneCellBodies.read(mask);out[key]=ends(SceneCellBodies.crossings(c,start,along));}}"""
    out = _read(tmp_path, {}, script)
    for key, want in wanted.items():
        found = out[key]
        assert len(found) == len(want) and np.allclose(found, want, atol=1e-6), (key, found, want)
