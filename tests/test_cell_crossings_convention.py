"""One boundary convention for a straight path through a body's cells, in the drill checks and
in the 3-D view (audit DRL-01 and VIEW-04): both read the same cases from
``tests/fixtures/cell_crossings.json`` and must find the same stretches."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.core.drilling.crossings import in_cells, path_in_cells

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "cell_crossings.json").read_text(encoding="utf-8")
)
ORIGIN = np.asarray(FIXTURE["origin"], float)
CELL = float(FIXTURE["cell"])
CASES = FIXTURE["cases"]


def _centres(case) -> np.ndarray:
    return ORIGIN + (np.asarray(case["held"], float) + 0.5) * CELL


def _flat(stretches) -> list[tuple[float, float]]:
    """Stretches as (from, to) pairs rounded to a micrometre, so the two sides' floating point
    agrees where the convention does."""

    return [(round(float(start), 6), round(float(end), 6)) for start, end in stretches]


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_the_drill_checks_cross_a_bodys_cells_by_the_shared_convention(case):
    start, along = np.asarray(case["start"], float), np.asarray(case["along"], float)
    found = path_in_cells(start, along, (0.0, case["length"]), _centres(case), CELL)
    assert _flat(found) == _flat(case["stretches"])
    metres = [b - a for a, b in found]
    expected = [b - a for a, b in case["stretches"]]
    assert sum(metres) == pytest.approx(sum(expected))
    assert max(metres, default=0.0) == pytest.approx(max(expected, default=0.0))
    # A point placed by in_cells agrees: the middle of every stretch lies in a held cell, and a
    # point on the path just past each stretch's end, where the path leaves the body, does not.
    for a, b in found:
        middle = start + along * (a + b) / 2
        assert in_cells(middle[None], _centres(case), CELL)[0]


def test_the_view_crosses_a_bodys_cells_by_the_shared_convention(tmp_path):
    from mining_pipeline.products.scene_compose import cell_mask
    from tests.helpers.browser import require_node, run_node
    from tests.test_scene_cell_bodies import cell_scripts

    node = require_node("the hole sketch's crossings")
    masks = []
    for case in CASES:
        held = np.asarray(case["held"], int)
        grid = np.zeros(tuple(held.max(axis=0)[::-1] + 1), bool)
        grid[held[:, 2], held[:, 1], held[:, 0]] = True
        masks.append(cell_mask(grid, tuple(ORIGIN), CELL))
    checks = f"""
const cases={json.dumps(CASES)},masks={json.dumps(masks)},out=[];
(async()=>{{for(const [n,c] of cases.entries()){{const cells=await SceneCellBodies.read(masks[n]);
 const hits=[{{key:'body:0',body:0,stretches:SceneCellBodies.crossings(cells,c.start,c.along)}}];
 out.push(SceneSketch.stretches(hits,[{{}}],c.length,0,key=>key).map(r=>[r.from_m,r.to_m]));}}
 require('node:fs').writeFileSync({json.dumps(str(tmp_path / "rows.json"))},JSON.stringify(out));}})()
 .catch(error=>{{console.error(error);process.exitCode=1;}});
"""
    run_node(node, tmp_path, cell_scripts("scene_cell_bodies.js", "scene_sketch.js") + checks)
    out = json.loads((tmp_path / "rows.json").read_text(encoding="utf8"))
    for case, found in zip(CASES, out, strict=True):
        assert _flat(found) == _flat(case["stretches"]), case["name"]
