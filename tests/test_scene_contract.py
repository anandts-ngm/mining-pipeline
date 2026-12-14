"""The contract between the pipeline's scene writers and the 3-D viewer, which `scene_types.d.ts`
declares and nothing else checks (the scene transport checks only the binary assets).

Every field the viewer reads is declared there and written by the pipeline, or is one the viewer
still reads from pages written before the pipeline stopped writing it (``LEGACY``, each named in
BACKLOG.md); and every field a scene built through the real writers holds is declared, so a
renamed or retired field cannot leave the viewer reading what nothing writes."""

from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np

from tests.test_interpretation_scene import EPSG, SOUTH, WEST, _pxrf_run, _spec

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "mining_pipeline"
VIEWER = SOURCE / "products" / "viewer"

#: Fields the viewer reads only from pages written before the pipeline stopped writing them,
#: which `view_frames.with_viewer` still opens with the current viewer: the record of a proposed
#: trench on an overlay's ring, written until 30 November 2026, when proposed trenches became
#: their own collection (`proposed_trenches`).
LEGACY = {"proposed_trench"}

#: The modules that write a drill hole of the view, every kind (``SceneDrillhole``): a drilled
#: hole of a database run, a historical hole of a register or a drill specification, a designed
#: hole of a drill calculation, its crossings of the deposit bodies and its logs. A field of a
#: drill hole is so common a word (``body``, ``stage``, ``rig``) that the pipeline writes it
#: elsewhere, so a hole's fields are held to these modules alone.
HOLE_WRITERS = (
    "products/drill_database.py",
    "products/historical_holes.py",
    "products/proposed_holes.py",
    "products/scene_deposits.py",
    "engine/workflows/interpretation_scene.py",
    "engine/workflows/drill_logs.py",
)


def _declarations() -> dict[str, str]:
    """Each type `scene_types.d.ts` declares, by name, as the text after its `=`, comments left
    out."""

    text = (VIEWER / "scene_types.d.ts").read_text(encoding="utf-8")
    text = re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", text, flags=re.S))
    types = {}
    for found in re.finditer(r"^type (\w+)(?:<[^=]*>)?\s*=", text, flags=re.M):
        depth, end = 0, found.end()
        while end < len(text) and not (text[end] == ";" and depth == 0):
            depth += {"{": 1, "(": 1, "[": 1, "<": 1, "}": -1, ")": -1, "]": -1, ">": -1}.get(
                text[end], 0
            )
            end += 1
        types[found.group(1)] = text[found.end() : end]
    return types


def _fields(text: str) -> set[str]:
    return set(re.findall(r"(?:^|[{;,\n])\s*(\w+)\??\s*:", text))


def _scene_types(types: dict[str, str]) -> set[str]:
    """The types a scene document is made of: `SceneDocument` and every type its fields name,
    at any depth."""

    found, waiting = set(), ["SceneDocument"]
    while waiting:
        name = waiting.pop()
        if name not in found:
            found.add(name)
            waiting += [ref for ref in re.findall(r"\b([A-Z]\w+)\b", types[name]) if ref in types]
    return found


def _type_fields(name: str, types: dict[str, str]) -> set[str]:
    """The fields a record of type ``name`` may hold: its own, at any depth, and those of the
    types it joins (`A & B & {...}`, `Partial<A>`)."""

    text = types[name]
    joined = re.findall(r"(?:^|&)\s*(?:Partial<)?\s*([A-Z]\w+)", text)
    return _fields(text).union(*(_type_fields(ref, types) for ref in joined if ref in types))


def _viewer_reads() -> set[str]:
    """Every name the viewer's code reads as a property, `.name` or `?.name`, or holds as a
    string, as a key it looks up is held."""

    found = set()
    for path in VIEWER.glob("*.ts"):
        if not path.name.endswith(".d.ts"):
            text = path.read_text(encoding="utf-8")
            found |= set(re.findall(r"\.(\w+)", text)) | set(re.findall(r"[\"'](\w+)[\"']", text))
    return found


def _python_writes(paths) -> set[str]:
    """Every name the code of ``paths`` could write as a key: a string, a keyword argument and a
    field of a record class."""

    found = set()
    for path in paths:
        text = path.read_text(encoding="utf-8")
        found |= set(re.findall(r"[\"'](\w+)[\"']", text))
        found |= set(re.findall(r"\b(\w+)\s*=", text))
        found |= set(re.findall(r"^\s+(\w+)\s*:", text, flags=re.M))
    return found


def _magnetics_run(folder: Path) -> Path:
    """A magnetics run whose one scope holds a susceptibility model and the records of its
    inversion, from which the view contours its shells."""

    import geopandas as gpd
    import pyvista as pv
    from shapely.geometry import box

    scope = folder / "inversion" / "block_GROUND_B01"
    scope.mkdir(parents=True)
    grid = pv.ImageData(
        dimensions=(21, 21, 11), spacing=(20.0, 20.0, 20.0), origin=(WEST + 200, SOUTH + 200, 700)
    )
    mesh = grid.cast_to_unstructured_grid()
    centres = np.asarray(mesh.cell_centers().points)
    blob = np.exp(-(((centres - [WEST + 400, SOUTH + 400, 850.0]) / 80.0) ** 2).sum(axis=1))
    mesh.cell_data["susceptibility_si"] = 0.001 + 0.05 * blob
    mesh.cell_data["sensitivity"] = np.ones(mesh.n_cells)
    mesh.cell_data["sensitivity_doi_index"] = np.full(mesh.n_cells, 0.1)
    mesh.save(scope / "block_GROUND_B01_Scalar_Susceptibility_Model_v01.vtu")
    (scope / "block_GROUND_B01_Inversion_Metadata_v01.json").write_text(
        json.dumps(
            {
                "body_absolute_levels_si": [0.02],
                "inducing_field": {
                    "amplitude_nt": 59_000.0,
                    "inclination_deg": 69.0,
                    "declination_deg": -10.0,
                },
                "depth_of_investigation": {
                    "status": "ESTIMATED",
                    "basis": "reference_pair",
                    "threshold": 0.3,
                },
            }
        ),
        encoding="utf-8",
    )
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["GROUND-B01"]},
        geometry=[box(WEST + 200, SOUTH + 200, WEST + 600, SOUTH + 600)],
        crs=EPSG,
    ).to_file(folder / "XV1_Phase11_Magnetic_Campaign_Data_v01.gpkg", layer="survey_coverage")
    return folder


def test_every_field_the_viewer_reads_is_declared_and_written():
    types = _declarations()
    declared = set().union(*(_fields(types[name]) for name in _scene_types(types)))
    read = declared & _viewer_reads()
    unwritten = read - _python_writes(SOURCE.rglob("*.py")) - LEGACY
    assert not unwritten, f"the viewer reads fields no writer writes: {sorted(unwritten)}"
    hole = _fields(types["SceneDrillhole"].split("&", 1)[1]) & read
    unwritten = hole - _python_writes(SOURCE / path for path in HOLE_WRITERS)
    assert not unwritten, f"hole fields no hole writer writes: {sorted(unwritten)}"
    assert read >= LEGACY, f"no longer read, so no longer legacy: {sorted(LEGACY - read)}"
    backlog = (ROOT / "BACKLOG.md").read_text(encoding="utf-8")
    assert all(f"`{name}`" in backlog for name in LEGACY)


def test_a_scene_built_by_the_writers_holds_only_declared_fields(tmp_path):
    """A view of a licence's samples, sub-areas and a magnetic model's shells, drawn by the
    operation, holds only fields its type declares, at its top level and in each record of its
    collections."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from mining_pipeline.engine.workflows.interpretation_scene import execute

    facts = execute(
        _spec(tmp_path),
        tmp_path / "out",
        pxrf_run=_pxrf_run(tmp_path / "pxrf"),
        magnetics_runs=[_magnetics_run(tmp_path / "mag")],
    )
    scene = read_scene_payload(tmp_path / "out" / facts["html"], hydrate=False)
    types = _declarations()
    document = _type_fields("SceneDocument", types)
    assert not set(scene) - document, sorted(set(scene) - document)
    collections = dict(
        re.findall(r"(?:^|[{;\n])\s*(\w+)\??\s*:\s*([A-Z]\w+)\[\]", types["SceneDocument"])
    )
    checked = set()
    for key, element in collections.items():
        allowed = _type_fields(element, types)
        for record in scene.get(key) or []:
            extra = set(record) - allowed
            assert not extra, f"{key} ({element}) holds undeclared fields: {sorted(extra)}"
            checked.add(key)
    assert {"bodies", "textured", "overlays"} <= checked


def test_the_pieces_of_a_shell_hold_only_declared_fields_and_name_their_bodies(tmp_path):
    """A view of a deposit-hypotheses run's bodies, drawn by the operation: each body record
    holds only the fields its type declares, and each shell's pieces (``SceneSolidPieces``) too,
    the deposit bodies each piece holds (``deposits``, the owner's decision of 14 December 2026)
    among them, named by the ``node_id`` of a body the page draws."""

    from mining_pipeline.core.datasets.scene_transport import read_scene_payload
    from tests.test_scene_deposits import _view

    facts, out = _view(tmp_path)
    scene = read_scene_payload(out / facts["html"], hydrate=False)
    types = _declarations()
    allowed = _type_fields("SceneBody", types)
    pieces = _type_fields("SceneSolidPieces", types)
    assert "deposits" in pieces
    nodes = {body["node_id"] for body in scene["bodies"] if "deposit" in body}
    named = set()
    for body in scene["bodies"]:
        assert not set(body) - allowed, sorted(set(body) - allowed)
        extra = set(body.get("solid_pieces") or {}) - pieces
        assert not extra, sorted(extra)
        for held in (body.get("solid_pieces") or {}).get("deposits", []):
            named.update(held)
    assert named == nodes and len(nodes) == 2
