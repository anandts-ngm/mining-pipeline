"""Scene identifiers name output directories, on file systems that ignore case (GEOL-05), and a
scene with nothing to map is left out of the campaign with its reason, its folder not left behind,
rather than stopping the other scenes (2 December 2026)."""

from __future__ import annotations

import json

import geopandas as gpd
import pytest
from shapely.geometry import box

from mining_pipeline.core.remote_sensing.satellite_common import NoUsableData
from mining_pipeline.engine.workflows import geological_mapping


def _spec(tmp_path, scene_ids, *, sources=None):
    for name, geometry in (
        ("licence.gpkg", box(0, 0, 1000, 1000)),
        ("analysis.gpkg", box(-500, -500, 1500, 1500)),
    ):
        frame = gpd.GeoDataFrame(geometry=[geometry], crs="EPSG:32647")  # ty: ignore[no-matching-overload]
        frame.to_file(tmp_path / name, driver="GPKG")
    scenes = []
    for index, scene_id in enumerate(scene_ids):
        source = tmp_path / (sources[index] if sources else f"scene_{index}.hdf")
        if not source.exists():
            source.write_bytes(f"acquisition {index}".encode())
        scenes.append({"id": scene_id, "path": source.name})
    spec = {
        "project": "test",
        "epsg": 32647,
        "boundary": "licence.gpkg",
        "analysis_boundary": "analysis.gpkg",
        "scenes": scenes,
    }
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


@pytest.fixture
def no_processing(monkeypatch):
    """Scene processing is not under test here, only what happens before anything is written."""

    empty = gpd.GeoDataFrame(geometry=[], crs="EPSG:32647")  # ty: ignore[no-matching-overload]
    monkeypatch.setattr(
        geological_mapping,
        "process_scene",
        lambda source, destination, *a, **k: (
            destination.mkdir(parents=True, exist_ok=True),
            [],
            empty,
            {"polygons": 0},
        )[1:],
    )
    monkeypatch.setattr(geological_mapping, "build_mapping", lambda *a, **k: ([], {}, {}))


@pytest.mark.parametrize("ids", [("Scene_A", "scene_a"), ("Pé", "Pé"), ("A", "a ".strip())])
def test_identifiers_that_name_one_directory_are_refused_before_any_write(tmp_path, ids):
    spec = _spec(tmp_path, ids)
    output = tmp_path / "out"
    with pytest.raises(ValueError, match="one directory"):
        geological_mapping.execute(spec, output, render=False)
    assert not output.exists()


def test_an_exact_rerun_writes_again_and_records_each_source_hash(tmp_path, no_processing):
    spec = _spec(tmp_path, ["SceneA"])
    output = tmp_path / "out"
    first = geological_mapping.execute(spec, output, render=False)
    again = geological_mapping.execute(spec, output, render=False)
    assert first["scenes"][0]["source_sha256"] == again["scenes"][0]["source_sha256"]
    assert (output / "SceneA").is_dir()


def test_a_folder_made_from_another_acquisition_is_not_overwritten(tmp_path, no_processing):
    spec = _spec(tmp_path, ["SceneA"])
    output = tmp_path / "out"
    geological_mapping.execute(spec, output, render=False)
    (tmp_path / "scene_0.hdf").write_bytes(b"a different acquisition under the same name")
    with pytest.raises(ValueError, match="different acquisition"):
        geological_mapping.execute(spec, output, render=False)


def _as_written_before_scenes_recorded_their_source(output):
    path = output / geological_mapping.INVENTORY
    inventory = json.loads(path.read_text(encoding="utf-8"))
    for scene in inventory["scenes"]:
        scene.pop("source", None)
        scene.pop("source_sha256", None)
    path.write_text(json.dumps(inventory), encoding="utf-8")


def test_an_older_inventory_still_ties_each_folder_to_its_own_acquisition(tmp_path, no_processing):
    """Real Zuun: the delivered inventory predates per-scene hashes. Asking only whether a hash
    is one of the campaign's let two scenes swap acquisitions unnoticed."""

    output = tmp_path / "out"
    geological_mapping.execute(_spec(tmp_path, ["SceneA", "SceneB"]), output, render=False)
    _as_written_before_scenes_recorded_their_source(output)
    geological_mapping.execute(_spec(tmp_path, ["SceneA", "SceneB"]), output, render=False)
    _as_written_before_scenes_recorded_their_source(output)
    swapped = _spec(tmp_path, ["SceneA", "SceneB"], sources=["scene_1.hdf", "scene_0.hdf"])
    with pytest.raises(ValueError, match="different acquisition"):
        geological_mapping.execute(swapped, output, render=False)


def test_a_folder_differing_only_by_case_is_not_written_into(tmp_path, no_processing):
    output = tmp_path / "out"
    geological_mapping.execute(_spec(tmp_path, ["SCENE"]), output, render=False)
    with pytest.raises(ValueError, match="case-insensitive"):
        geological_mapping.execute(_spec(tmp_path, ["scene"]), output, render=False)


def test_a_folder_no_inventory_records_is_not_written_into(tmp_path, no_processing):
    output = tmp_path / "out"
    (output / "SceneA").mkdir(parents=True)
    with pytest.raises(ValueError, match="no campaign inventory"):
        geological_mapping.execute(_spec(tmp_path, ["SceneA"]), output, render=False)


SCREENED = "no pixel inside the analysis boundary passes the VNIR screen"


def _screening_out(scene_id, monkeypatch):
    """The scene ``scene_id`` writes part of its folder and finds nothing to map."""

    working = geological_mapping.process_scene

    def process(source, destination, *args, **kwargs):
        if destination.parent.name != scene_id:
            return working(source, destination, *args, **kwargs)
        destination.mkdir(parents=True)
        (destination / "ASTER_VNIR_QA_Bits.tif").write_bytes(b"written before the screen")
        raise NoUsableData(
            f"{SCREENED}, so the scene has no spectral indicator: NDVI > 0.3 100.0 %"
        )

    monkeypatch.setattr(geological_mapping, "process_scene", process)


def test_a_scene_with_nothing_to_map_is_left_out_of_the_campaign_with_its_reason(
    tmp_path, no_processing, monkeypatch
):
    _screening_out("Summer", monkeypatch)
    spec, output = _spec(tmp_path, ["Autumn", "Summer"]), tmp_path / "out"

    inventory = geological_mapping.execute(spec, output, render=False)

    assert [scene["id"] for scene in inventory["scenes"]] == ["Autumn"]
    [left_out] = inventory["unavailable_scenes"]
    assert left_out["id"] == "Summer" and left_out["reason"].startswith(SCREENED)
    assert left_out["source_sha256"] == next(
        item["sha256"] for item in inventory["sources"] if item["path"] == left_out["source"]
    )
    assert (output / "Autumn").is_dir() and not (output / "Summer").exists()
    written = json.loads((output / geological_mapping.INVENTORY).read_text(encoding="utf-8"))
    assert written["unavailable_scenes"] == inventory["unavailable_scenes"]
    # A rerun into the same folder is not refused for the scene that wrote nothing.
    assert geological_mapping.execute(spec, output, render=False)["unavailable_scenes"]


def test_a_campaign_none_of_whose_scenes_has_anything_to_map_stops(
    tmp_path, no_processing, monkeypatch
):
    _screening_out("Summer", monkeypatch)
    output = tmp_path / "out"
    with pytest.raises(
        NoUsableData, match=f"no ASTER acquisition has anything to map: Summer: {SCREENED}"
    ):
        geological_mapping.execute(_spec(tmp_path, ["Summer"]), output, render=False)
    assert not (output / geological_mapping.INVENTORY).exists()
    assert not (output / "Summer").exists()
