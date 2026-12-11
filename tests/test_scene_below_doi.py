"""A model beyond its depth of investigation in the 3-D view (the owner's decisions of 9 December
2026): a shell is drawn as every cell of its model that reaches its level, nothing cut at the
depth of investigation, and the cells beyond the depth its own inversion judged are marked so the
page draws them faint (``scene_solids.shell_cells``)."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from mining_pipeline.products.scene_compose import mask_cells
from tests.helpers.scenes import record_doi_levels

EPSG = 32649
WEST, SOUTH = 683_000.0, 5_452_000.0
GROUND_M = 800.0
#: The data resolve the fixture's ground above this elevation only.
DOI_M = 720.0


def _ground(east, north):
    return np.full(np.shape(east), GROUND_M)


def _model(tmp_path: Path, threshold: float = 0.2):
    """A susceptible blob centred at the depth of investigation on 20 m cells, whose index
    judges the cells centred above 720 m resolved (0.1) and those below not (0.6), with the
    record beside it of the level its inversion judged the index at."""

    import json

    import pyvista as pv

    scope = tmp_path / "block_GROUND_B01"
    scope.mkdir(exist_ok=True)
    grid = pv.ImageData(
        dimensions=(21, 21, 11), spacing=(20.0, 20.0, 20.0), origin=(WEST, SOUTH, 600.0)
    )
    mesh = grid.cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    blob = np.exp(-(((centres - [WEST + 200, SOUTH + 200, DOI_M]) / 80.0) ** 2).sum(axis=1))
    mesh.cell_data["susceptibility_si"] = 0.001 + 0.05 * blob
    mesh.cell_data["sensitivity_doi_index"] = np.where(centres[:, 2] > DOI_M, 0.1, 0.6)
    mesh.save(scope / "block_GROUND_B01_Scalar_Susceptibility_Model_v01.vtu")
    (scope / "block_GROUND_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps({"depth_of_investigation": {"status": "ESTIMATED", "threshold": threshold}}),
        encoding="utf-8",
    )
    return scope, centres, np.asarray(mesh.cell_data["susceptibility_si"])


def _magnetic_shells(tmp_path: Path, threshold: float = 0.2) -> list[dict]:
    """The 0.01 and 0.02 SI shells of the blob, each about half inside the depth of
    investigation and half beyond."""

    from mining_pipeline.products.licence_scene import model_shells

    scope, _, _ = _model(tmp_path, threshold)
    return model_shells(scope, tmp_path / "shells", _ground, EPSG, levels_si=(0.01, 0.02))


def _unrecorded(tmp_path: Path) -> list[dict]:
    """The blob's shells, contoured as their run recorded them, whose model then has no record
    of the level its inversion judged its depth of investigation at."""

    shells = _magnetic_shells(tmp_path)
    (tmp_path / "block_GROUND_B01" / "block_GROUND_B01_Inversion_Metadata_v01.json").unlink()
    return shells


def _centres(mask: dict) -> np.ndarray:
    held, _, origin, cell = mask_cells(mask)
    k, j, i = np.nonzero(held)
    return origin + (np.column_stack((i, j, k)) + 0.5) * cell


def test_a_shell_holds_every_model_cell_at_its_level_and_marks_those_beyond_the_doi(tmp_path):
    """Each shell holds exactly the model's cells whose susceptibility reaches its level, as
    inverted (no contouring between cells, no smoothing), the cells below the depth of
    investigation among them; those whose index exceeds the judged level are marked beyond, and
    the shell records the share inside and the index it was judged by."""

    from mining_pipeline.products.scene_solids import shell_cells

    shells = _magnetic_shells(tmp_path)
    _, centres, values = _model(tmp_path)
    record_doi_levels(shells, magnetic=0.2)
    shell_cells(shells, _ground)
    for shell in shells:
        expected = centres[values >= shell["level"]]
        drawn = _centres(shell["cell_mask"])
        assert sorted(map(tuple, np.round(drawn, 6))) == sorted(map(tuple, np.round(expected, 6)))
        held, beyond, _, _ = mask_cells(shell["cell_mask"])
        k, j, i = np.nonzero(held)
        below = drawn[:, 2] < DOI_M
        assert below.any() and (~below).any()
        assert (beyond[k, j, i] == below).all()
        assert shell["inside_doi_fraction"] == (~below).sum() / len(drawn)
        assert shell["inside_doi_basis"] == "sensitivity_doi_index at most 0.2"


def test_a_model_resolved_throughout_marks_no_cell_beyond(tmp_path):
    """Judged at 0.7, every cell of the model is resolved: the shell's cells carry no part
    beyond and all of them are inside."""

    from mining_pipeline.products.scene_solids import shell_cells

    shells = _magnetic_shells(tmp_path, threshold=0.7)
    shell_cells(shells, _ground)
    for shell in shells:
        assert "beyond" not in shell["cell_mask"]
        assert shell["inside_doi_fraction"] == 1.0


def test_a_shell_whose_model_records_no_judged_doi_gains_no_cells(tmp_path):
    """Without a depth of investigation its inversion judged, and none given for it, a shell has
    no cells the view can say are inside or beyond, so it gains none and is not drawn."""

    from mining_pipeline.products.scene_solids import shell_cells

    shells = _unrecorded(tmp_path)
    shell_cells(shells, _ground)
    assert all("cell_mask" not in shell for shell in shells)


def test_a_shell_the_view_cannot_draw_is_named_among_those_not_drawn(tmp_path):
    """A shell at a level the view declares that gains no cells, its model recording no judged
    depth of investigation, is left out of the view and named by its model, quantity and level
    in the note on the shells not drawn."""

    from mining_pipeline.engine.workflows.interpretation_scene import SceneSpec, _opening_shells

    shells = _unrecorded(tmp_path)
    spec = SceneSpec(project="Below", epsg=EPSG, terrain="terrain.tif", boundary="licence.gpkg")
    drawn, _, certain, _, undrawn = _opening_shells(shells, spec, {}, [], _ground)
    assert drawn == [] and certain == []
    assert undrawn == ["block_GROUND_B01 susceptibility at 0.01"]


def test_the_page_carries_each_shells_cells_shifted_with_it(tmp_path):
    """The page's record of a shell holds its cells, its box raised by the shell's elevation
    shift, with the share inside the depth of investigation and its basis; the scene carries the
    fractions of the opacity the page draws the cells beyond at (0.3) and a shell's certainty
    layers at (0.35); a shell that opens hidden keeps its cells on the page, which reads back
    the same written with its assets beside it."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.products import scene_compose
    from mining_pipeline.products.scene_assets import write_scene_document
    from mining_pipeline.products.scene_solids import shell_cells

    shells = _magnetic_shells(tmp_path)
    record_doi_levels(shells, magnetic=0.2)
    shell_cells(shells, _ground)
    shells[1] |= {"visible_default": False, "elevation_shift_m": 5.0}
    page = scene_compose.write_scene_html(
        tmp_path / "view",
        "BELOW",
        project_name="Below the depth of investigation",
        run_id="below-doi",
        epsg=EPSG,
        bodies=shells,
        surface_elevation_m=GROUND_M,
        boundary=None,
        status="TEST",
    )
    scene = read_scene_payload(page)
    assert scene["faint"] == {"beyond_doi": 0.3, "ensemble": 0.35}
    for shell, record in zip(shells, scene["bodies"], strict=True):
        shift = float(shell.get("elevation_shift_m", 0.0))
        mask = record["cell_mask"]
        assert mask["origin"] == [*shell["cell_mask"]["origin"][:2], shell["cell_mask"]["origin"][2] + shift]  # fmt: skip
        assert {key: mask[key] for key in ("held", "beyond", "shape", "cell")} == {
            key: shell["cell_mask"][key] for key in ("held", "beyond", "shape", "cell")
        }
        assert record["inside_doi_fraction"] == shell["inside_doi_fraction"]
        assert record["inside_doi_basis"] == "sensitivity_doi_index at most 0.2"
        assert "vertices" not in record and "doi_solid" not in record
    beside = tmp_path / "beside" / "scene.html"
    beside.parent.mkdir()
    write_scene_document(beside, scene, asset_threshold_bytes=0)
    assert read_scene_payload(beside) == scene
