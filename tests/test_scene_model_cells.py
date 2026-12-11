"""A 3-D model's cells as the licence view carries them for its sections and volumes
(``scene_model_cells``): every cell at its own size with its value and what the view's shells
judge of it, read back exactly, and moved beside the page."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from mining_pipeline.core.datasets.scene_transport import MODEL_CELL_FIELDS
from mining_pipeline.products.scene_model_cells import (
    FLAG_BEYOND,
    FLAG_INSIDE,
    FLAG_RESOLVED,
    FLAG_SECTION,
    FLAG_VALUE,
    MODEL_STRETCH_NOTE,
    model_cells,
    octree,
    read_model_cells,
)
from tests.helpers.scenes import record_doi_levels

WEST, SOUTH, BASE = 683_000.0, 5_452_000.0, 600.0
GROUND_M = 745.0
CORE_DEPTH_M = 120.0
#: The index the fixture's cells centred above 680 m are resolved by, and the level they are
#: judged at.
DOI_LEVEL = 0.5
FOOTPRINT = (
    f"POLYGON(({WEST} {SOUTH}, {WEST + 120} {SOUTH}, {WEST + 120} {SOUTH + 160}, "
    f"{WEST} {SOUTH + 160}, {WEST} {SOUTH}))"
)


def _ground(east, north):
    return np.full(np.shape(east), GROUND_M)


def _boxes() -> tuple[np.ndarray, np.ndarray]:
    """An inversion's octree over 160 m by 160 m from 600 to 760 m: 20 m cells in its upper
    western corner (80 m by 80 m from 680 m up), 40 m cells everywhere else, so cells of two
    sizes meet across faces, edges and corners."""

    fine = np.stack(
        np.meshgrid(np.arange(0, 80, 20), np.arange(0, 80, 20), np.arange(80, 160, 20)), -1
    ).reshape(-1, 3)
    coarse = np.stack(
        np.meshgrid(np.arange(0, 160, 40), np.arange(0, 160, 40), np.arange(0, 160, 40)), -1
    ).reshape(-1, 3)
    coarse = coarse[~((coarse[:, 0] < 80) & (coarse[:, 1] < 80) & (coarse[:, 2] >= 80))]
    low = np.r_[fine, coarse].astype(float) + [WEST, SOUTH, BASE]
    side = np.r_[np.full(len(fine), 20.0), np.full(len(coarse), 40.0)]
    # The mesh's cells in an order of their own, not the octree's.
    shuffled = np.random.default_rng(11).permutation(len(low))
    return low[shuffled], (low + side[:, None])[shuffled]


def _write(path: Path, fields: dict[str, np.ndarray], low=None, high=None) -> Path:
    import pyvista as pv

    if low is None or high is None:
        low, high = _boxes()
    corners = np.array([[x, y, z] for z in (0, 1) for y in (0, 1) for x in (0, 1)], dtype=float)
    points = (low[:, None, :] + corners[None] * (high - low)[:, None, :]).reshape(-1, 3)
    cells = np.column_stack((np.full(len(low), 8), np.arange(8 * len(low)).reshape(-1, 8)))
    grid = pv.UnstructuredGrid(cells.ravel(), np.full(len(low), pv.CellType.VOXEL), points)
    for name, values in fields.items():
        grid.cell_data[name] = values
    path.parent.mkdir(parents=True, exist_ok=True)
    grid.save(path)
    return path


def _centres() -> np.ndarray:
    low, high = _boxes()
    return (low + high) / 2.0


def _magnetic_model(tmp_path: Path) -> Path:
    centres = _centres()
    blob = np.exp(-(((centres - [WEST + 60, SOUTH + 60, 700.0]) / 60.0) ** 2).sum(axis=1))
    values = 0.001 + 0.05 * blob
    values[3] = np.nan
    return _write(
        tmp_path / "block_GROUND_B01" / "block_GROUND_B01_Scalar_Susceptibility_Model_v01.vtu",
        {
            "susceptibility_si": values,
            "sensitivity_doi_index": np.where(centres[:, 2] > 680.0, 0.1, 0.6),
        },
    )


def _shell(path: Path, quantity: str, level: float, **more) -> dict:
    return {
        "scope": "run-1: block_GROUND_B01",
        "quantity": quantity,
        "level": level,
        "unit": "SI",
        "authoritative_vtu": {"path": str(path)},
        "core_depth_m": CORE_DEPTH_M,
        "footprint_wkt": FOOTPRINT,
        **more,
    }


def _rank_of(read, low: np.ndarray) -> np.ndarray:
    """Where each of the mesh's cells is met in the carried octree."""

    at = {tuple(np.round(corner, 3)): rank for rank, corner in enumerate(read.low)}
    return np.array([at[tuple(np.round(corner, 3))] for corner in low])


def test_a_model_s_cells_are_carried_as_its_own_octree_and_read_back_exactly(tmp_path):
    """Every cell comes back at its own corner and size, with its value, its DOI index and the
    level a section's line of it is drawn by, and its flags as the view's shells judge it. A
    section is drawn as the cells themselves (the owner's decision of 9 December 2026), so no
    cell carries a tent, nor the line a running median."""

    import pyvista as pv

    from mining_pipeline.core.spatial.model_cells import cell_boxes

    path = _magnetic_model(tmp_path)
    notes: list[str] = []
    shells = [_shell(path, "susceptibility", 0.01), _shell(path, "susceptibility", 0.02)]
    record_doi_levels(shells, magnetic=DOI_LEVEL)
    (record,) = model_cells(shells, _ground, notes=notes)
    assert notes == []
    assert record["key"] == "run-1: block_GROUND_B01|susceptibility"
    assert record["scale"] == "susceptibility" and record["log"] is False
    assert not {"beyond_doi", "doi_median"} & set(record)
    assert set(record["cells"]) == set(MODEL_CELL_FIELDS)
    mesh = pv.read(path)
    low, high = cell_boxes(mesh)
    read = read_model_cells(record["cells"])
    assert record["cells"]["count"] == len(read.side) == mesh.n_cells
    rank = _rank_of(read, low)
    assert sorted(rank.tolist()) == list(range(mesh.n_cells))
    assert read.side[rank] == pytest.approx((high - low)[:, 0])
    raw = np.asarray(mesh.cell_data["susceptibility_si"])
    assert np.array_equal(read.values[rank], raw.astype(np.float32).astype(float), equal_nan=True)
    index = np.asarray(mesh.cell_data["sensitivity_doi_index"], dtype=np.float32)
    assert np.array_equal(read.doi[rank], index.astype(float), equal_nan=True)
    assert record["doi_level"] == DOI_LEVEL
    # A cell is inside where it has a value, is resolved, lies under the ground, above the core
    # depth and inside the footprint; beyond where only the depth of investigation leaves it out.
    centres = (low + high) / 2.0
    resolved = centres[:, 2] > 680.0
    limited = (
        (centres[:, 2] <= GROUND_M)
        & (centres[:, 2] >= GROUND_M - CORE_DEPTH_M)
        & (centres[:, 0] < WEST + 120)
    )
    held = np.isfinite(raw) & limited
    flags = read.flags[rank]
    assert np.array_equal(flags & FLAG_VALUE > 0, np.isfinite(raw))
    assert np.array_equal(flags & FLAG_RESOLVED > 0, resolved)
    assert np.array_equal(flags & FLAG_INSIDE > 0, held & resolved)
    assert np.array_equal(flags & FLAG_BEYOND > 0, held & ~resolved)
    assert record["inside"] == int((held & resolved).sum()) > 0
    assert (held & ~resolved).any() and (np.isfinite(raw) & ~limited).any()
    # A section draws every cell holding a value in the footprint reaching above the core depth,
    # as the packages draw a model, whatever its depth of investigation, and leaves the ground
    # and the core depth to the ground the view draws: the cells centred above the ground are
    # drawn up to it, and those centred below the core depth up from it.
    drawn = np.isfinite(raw) & (high[:, 2] > GROUND_M - CORE_DEPTH_M) & (centres[:, 0] < WEST + 120)
    assert np.array_equal(flags & FLAG_SECTION > 0, drawn)
    assert (drawn & ~resolved).any() and (drawn & (centres[:, 2] > GROUND_M)).any()
    assert (drawn & (centres[:, 2] < GROUND_M - CORE_DEPTH_M)).any()
    assert record["core_depth_m"] == CORE_DEPTH_M


def test_each_model_carries_its_own_stretch_over_its_cells_inside_in_its_palette(tmp_path):
    """A model's section and volume open on the model's own 2nd-98th percentile stretch over
    its cells inside, in its quantity's palette's full colour, as the packages draw a model:
    the geophysics rainbow for susceptibility, plasma for chargeability and viridis on a log for
    resistivity, with the band of 257 colours a value's place on it indexes."""

    import base64

    from mining_pipeline.products import color_ramps

    magnetic_shells = [_shell(_magnetic_model(tmp_path), "susceptibility", 0.01)]
    record_doi_levels(magnetic_shells, magnetic=DOI_LEVEL)
    (magnetic,) = model_cells(magnetic_shells, _ground)
    centres = _centres()
    path = _write(
        tmp_path / "IP_3D" / "IP_3D_Chargeability_Model_v01.vtu",
        {
            # A chargeability of 2 to 10 mV/V: on the shells' scale of 1 to 100 mV/V, a third of
            # its colours.
            "chargeability_mv_v": 2.0 + 8.0 * (centres[:, 2] - BASE) / 160.0,
            "resistivity_ohm_m": 10.0 ** (1.0 + (centres[:, 0] - WEST) / 80.0),
            "doi_ip_index": np.full(len(centres), 0.1),
            "doi_dc_index": np.full(len(centres), 0.1),
        },
    )
    shells = [
        _shell(path, "chargeability", 6.0, scope="ip-run: IP_3D", unit="mV/V"),
        _shell(path, "resistivity", 900.0, scope="ip-run: IP_3D_Resistors", unit="ohm-m"),
    ]
    record_doi_levels(shells, ip=0.5)
    records = {record["quantity"]: record for record in model_cells(shells, _ground)}
    expected = {
        "susceptibility": (magnetic, "geophysics rainbow", "linear", "SI"),
        "chargeability": (records["chargeability"], "plasma", "linear", "mV/V"),
        "resistivity": (records["resistivity"], "viridis", "log", "ohm m"),
    }
    for quantity, (record, palette, normalization, unit) in expected.items():
        stretch = record["stretch"]
        read = read_model_cells(record["cells"])
        inside = read.values[(read.flags & FLAG_INSIDE > 0) & (read.flags & FLAG_VALUE > 0)]
        assert len(inside) == record["inside"] > 10, quantity
        low, high = np.percentile(inside, [2.0, 98.0])
        assert (stretch["minimum"], stretch["maximum"]) == pytest.approx((low, high), rel=1e-6)
        assert stretch["palette"] == palette, quantity
        assert stretch["normalization"] == normalization and stretch["units"] == unit
        assert stretch["note"] == MODEL_STRETCH_NOTE
        style = color_ramps.quantity_style(quantity, unit=record["unit"])
        band = np.frombuffer(base64.b64decode(stretch["band"]), dtype=np.uint8).reshape(-1, 3)
        assert np.array_equal(band, color_ramps.lut(style.ramp, color_ramps.SHELL_BAND_SIZE))
    charge = records["chargeability"]["stretch"]
    assert 2.0 <= charge["minimum"] < charge["maximum"] <= 10.0


def test_a_joint_ip_model_carries_its_chargeability_and_its_resistivity_in_log10(tmp_path):
    """A joint 3-D IP model gives a model for each quantity its shells were drawn on, judged by
    its own index, its cells beyond the depth of investigation marked to be drawn faint, and a
    resistivity of zero or less is no value the section colours."""

    centres = _centres()
    resistivity = np.full(len(centres), 300.0)
    resistivity[:5] = 0.0
    path = _write(
        tmp_path / "IP_3D" / "IP_3D_Chargeability_Model_v01.vtu",
        {
            "chargeability_mv_v": np.linspace(1.0, 40.0, len(centres)),
            "resistivity_ohm_m": resistivity,
            "doi_ip_index": np.where(centres[:, 2] > 680.0, 0.1, 0.6),
            "doi_dc_index": np.where(centres[:, 2] > 640.0, 0.1, 0.6),
        },
    )
    shells = [
        _shell(path, "chargeability", 12.5, scope="ip-run: IP_3D", unit="mV/V"),
        _shell(path, "resistivity", 900.0, scope="ip-run: IP_3D_Resistors", unit="ohm-m"),
        _shell(path, "conductivity", 3.0, scope="ip-run: IP_3D_Conductors", unit="mS/m"),
    ]
    record_doi_levels(shells, ip=0.5)
    records = {record["quantity"]: record for record in model_cells(shells, _ground)}
    assert set(records) == {"chargeability", "resistivity"}
    assert records["resistivity"]["log"] is True and records["chargeability"]["log"] is False
    assert records["resistivity"]["key"] == "ip-run: IP_3D_Resistors|resistivity"
    chargeability = read_model_cells(records["chargeability"]["cells"])
    resistive = read_model_cells(records["resistivity"]["cells"])
    assert records["chargeability"]["unit"] == "mV/V"
    assert records["resistivity"]["unit"] == "ohm m"
    for read in (chargeability, resistive):
        held = read.flags & (FLAG_INSIDE | FLAG_BEYOND) > 0
        assert np.array_equal(
            read.flags & FLAG_BEYOND > 0, held & (read.flags & FLAG_RESOLVED == 0)
        )
    assert int((resistive.flags & FLAG_VALUE == 0).sum()) == 5
    assert (chargeability.flags & FLAG_VALUE > 0).all()
    # Each quantity is judged by its own index: the resistivity's resolves 40 m deeper.
    assert (resistive.flags & FLAG_RESOLVED > 0).sum() > (
        chargeability.flags & FLAG_RESOLVED > 0
    ).sum()


def test_a_model_that_is_no_octree_is_not_carried_and_the_view_says_so(tmp_path):
    low, _ = _boxes()
    flat = low + [[0.0, 0.0, 0.0]]
    high = flat + [20.0, 20.0, 10.0]
    path = _write(
        tmp_path / "block_X" / "block_X_Scalar_Susceptibility_Model_v01.vtu",
        {"susceptibility_si": np.full(len(low), 0.02), "sensitivity_doi_index": np.zeros(len(low))},
        flat,
        high,
    )
    notes: list[str] = []
    record_doi_levels([_shell(path, "susceptibility", 0.01)], magnetic=0.5)
    assert model_cells([_shell(path, "susceptibility", 0.01)], _ground, notes=notes) == []
    assert len(notes) == 1 and "not carried for sections" in notes[0]
    with pytest.raises(ValueError, match="lattice"):
        octree(
            np.array([[0.0, 0.0, 0.0], [30.0, 0.0, 0.0]]), np.array([[20.0, 20, 20], [50, 20, 20]])
        )


def test_a_view_s_model_cells_wait_beside_the_page_and_read_back_whole(tmp_path):
    """However small the view, a model's cells are written to a file of their own beside the
    page, read only when asked for, and read back as written; a record missing a field is
    refused. A view written before 9 December 2026 carried each cell's tent too (its reaches and
    the cells cutting it): its record is still read, for the recorded deliverables that hold it,
    but one holding only part of the tent is refused."""

    from mining_pipeline.core.datasets import scene_transport
    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.products.scene_assets import write_scene_document

    path = _magnetic_model(tmp_path)
    record_doi_levels([_shell(path, "susceptibility", 0.01)], magnetic=DOI_LEVEL)
    models = model_cells([_shell(path, "susceptibility", 0.01)], _ground)
    scene = {
        "epsg": 32649,
        "origin": [WEST, SOUTH, GROUND_M],
        "bounds": {"emin": WEST, "emax": WEST + 160, "nmin": SOUTH, "nmax": SOUTH + 160,
                   "zmin": BASE, "zmax": 760.0},
        "bodies": [],
        "surface_elevation_m": GROUND_M,
        "models": models,
    }  # fmt: skip
    page = write_scene_document(tmp_path / "view" / "view.html", scene)
    stored = read_scene_payload(page, hydrate=False)
    reference = stored["models"][0]["cells"]["scene_asset"]
    assert reference["kind"] == "model_cells"
    assert (page.parent / reference["path"]).is_file()
    assert read_scene_payload(page)["models"] == models
    broken = dict(models[0]["cells"])
    del broken["doi"]
    with pytest.raises(ValueError, match="cell fields"):
        scene_transport._validate_payload(broken, "model_cells")
    earlier = models[0]["cells"] | {"reach": "AAAA", "cuts": "AAAA"}
    assert set(earlier) == set(scene_transport.EARLIER_MODEL_CELL_FIELDS)
    scene_transport._validate_payload(earlier, "model_cells")
    with pytest.raises(ValueError, match="cell fields"):
        scene_transport._validate_payload(models[0]["cells"] | {"reach": "AAAA"}, "model_cells")
    with pytest.raises(ValueError, match="base64"):
        scene_transport._validate_payload(earlier | {"cuts": "not base64!"}, "model_cells")
