import json
import math

import numpy as np
import pytest

from mining_pipeline.core.datasets.scene_transport import SceneDocument
from mining_pipeline.core.drilling.interval_logs import build_scene_logs, historical_logs
from mining_pipeline.core.drilling.trajectories import minimum_curvature
from mining_pipeline.engine.workflows.drill_logs import execute


def station(depth, azimuth=0, dip=90):
    return {"depth_m": depth, "azimuth_deg": azimuth, "dip_deg_below_horizontal": dip}


def scene_with_logs(intervals, **changes):
    return {
        "epsg": 32648,
        "drillholes": [
            {
                "id": "H1",
                "e": 100,
                "n": 200,
                "z": 300,
                "e1": 100,
                "n1": 200,
                "z1": 200,
                "depth_m": 100,
                "kind": "historical",
                "path_basis": "Vertical display assumption",
                "logs": [
                    {
                        "key": "cu",
                        "label": "Copper",
                        "unit": "%",
                        "type": "numeric",
                        "intervals": intervals,
                    }
                ],
                **changes,
            }
        ],
    }


def test_minimum_curvature_matches_analytical_quarter_circle_and_last_tangent():
    radius = 100
    length = math.pi * radius / 2
    positions = minimum_curvature(
        [10, 20, 500], [station(0, dip=0), station(length)], [0, length / 2, length, length + 10]
    )
    np.testing.assert_allclose(
        positions,
        [
            [10, 20, 500],
            [10, 20 + radius / math.sqrt(2), 500 - radius * (1 - 1 / math.sqrt(2))],
            [10, 120, 400],
            [10, 120, 390],
        ],
        atol=1e-10,
    )
    np.testing.assert_allclose(
        minimum_curvature([0, 0, 0], [station(0, 90, 30)], [100]),
        [[50 * math.sqrt(3), 0, -50]],
        atol=1e-10,
    )


@pytest.mark.parametrize(
    "stations",
    [
        [station(1)],
        [station(0), station(0)],
        [station(0, 0, 0), station(50, 180, 0)],
        [station(0, dip=91)],
    ],
)
def test_invalid_surveys_are_not_silently_sorted_or_assumed(stations):
    with pytest.raises(ValueError):
        minimum_curvature([0, 0, 0], stations, [20])


def test_original_boundaries_gaps_zeros_qualifiers_and_conflicts_survive():
    data = build_scene_logs(
        scene_with_logs(
            [
                {"from_m": 0, "to_m": 10, "value": 0},
                {"from_m": 20, "to_m": 30, "value": 2},
                {"from_m": 25, "to_m": 35, "value": 3},
                {"from_m": 40, "to_m": 50, "value": 0.01, "qualifier": "<0.01"},
                {"from_m": 101, "to_m": 105, "value": 1000},
            ]
        )
    )
    spans = data["tracks"][0]["spans"]
    assert [(r["from_m"], r["to_m"], r["status"]) for r in spans] == [
        (0, 10, "value"),
        (20, 25, "value"),
        (25, 30, "conflict"),
        (30, 35, "value"),
        (40, 50, "qualified"),
    ]
    assert spans[0]["value"] == 0
    assert spans[2]["value"] is None and len(spans[2]["records"]) == 2
    assert spans[4]["records"][0]["qualifier"] == "<0.01"
    assert data["channels"][0]["minimum"] == 0 and data["channels"][0]["maximum"] == 3
    assert data["issues"][0]["reason"] == "outside_recorded_depth"
    assert spans[0]["points"] == [[100, 200, 300], [100, 200, 290]]


def test_missing_collar_never_projects_logs_onto_the_ground_plane():
    data = build_scene_logs(scene_with_logs([{"from_m": 0, "to_m": 10, "value": 2}], z=None))
    assert not data["tracks"]
    assert data["issues"][0]["reason"] == "unlocated_interval"


def test_curved_intervals_use_arc_positions_not_endpoint_interpolation():
    length = math.pi * 50
    scene = scene_with_logs(
        [{"from_m": length / 2, "to_m": length, "value": 1}],
        e=0,
        n=0,
        z=0,
        depth_m=length,
        azimuth_reference="grid",
        surveys=[station(0, dip=0), station(length)],
    )
    data = build_scene_logs(scene)
    np.testing.assert_allclose(
        data["tracks"][0]["spans"][0]["points"][0],
        [0, 100 / math.sqrt(2), -100 * (1 - 1 / math.sqrt(2))],
        atol=1e-10,
    )
    assert len(data["paths"]["0"]) > 2
    scene["drillholes"][0]["azimuth_reference"] = "magnetic"
    with pytest.raises(ValueError, match="grid north"):
        build_scene_logs(scene)


def test_tungsten_and_oxide_are_separate_even_in_shared_source_column():
    logs = historical_logs(
        {
            "assay_channels": [
                {"field": "w_pct", "label": "W (tungsten)", "unit": "%"},
                {"field": "w_pct", "label": "WO3 (tungsten trioxide) | source label", "unit": "%"},
            ],
            "samples": [
                {"from_m": 0, "to_m": 10, "w_pct": 1, "column_order": "W"},
                {"from_m": 10, "to_m": 20, "w_pct": 2, "column_order": "WO3"},
            ],
        }
    )
    assert [c["intervals"][0]["value"] for c in logs] == [1, 2]
    assert logs[0]["key"] != logs[1]["key"]


def test_log_refresh_preserves_models_and_rejects_measuring_a_proposal(tmp_path):
    scene = scene_with_logs([{"from_m": 1, "to_m": 5, "value": 2}])
    scene["bodies"] = [{"immutable": "unchanged model bytes"}]
    source = tmp_path / "source.html"
    source.write_text(
        '<script id="scene" type="application/json">' + json.dumps(scene) + "</script>",
        encoding="utf8",
    )
    output = tmp_path / "output.html"
    report = execute(source, output)
    content = output.read_text(encoding="utf8")
    doc = SceneDocument(content)
    assert json.loads(content[doc.start : doc.end]) == scene
    assert report["interval_spans"] == 1
    assert "const SceneDrillLogs" in content
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps({"version": 1, "epsg": 32648, "logs": [{"hole_id": "H1", "channels": []}]})
    )
    scene["drillholes"][0]["kind"] = "proposed"
    source.write_text(
        '<script id="scene" type="application/json">' + json.dumps(scene) + "</script>"
    )
    with pytest.raises(ValueError, match="measured or historical"):
        execute(source, output, specification=spec)


def test_photo_observations_require_explicit_depths_and_keep_provenance():
    from mining_pipeline.core.drilling.core_images.annotations import CoreRow
    from mining_pipeline.core.drilling.core_images.logs import photo_logs

    row = CoreRow(
        annotation_id="row1",
        photo_id="a" * 64,
        rectangle=(0, 0, 1, 1),
        weathering="Orange-brown staining",
        observation_basis="visual_draft",
    )
    assert photo_logs([row]) == []
    located = row.model_copy(
        update={"from_m": 5.0, "to_m": 8.0, "depth_record": "Run 3", "direction": "top_to_bottom"}
    )
    logs = photo_logs([located])
    assert logs[0]["intervals"][0]["from_m"] == 5
    assert logs[0]["intervals"][0]["source"] == "Run 3"
    assert "visual_draft" in logs[0]["intervals"][0]["method"]
    assert logs[0]["label"] == "Core photo · weathering"


def test_explicit_photo_projection_retains_the_planned_hole_and_its_basis(tmp_path):
    scene = scene_with_logs([], kind="proposed")
    source = tmp_path / "scene.html"
    source.write_text(
        '<script id="scene" type="application/json">' + json.dumps(scene) + "</script>"
    )
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "epsg": 32648,
                "logs": [
                    {
                        "hole_id": "H1",
                        "trajectory": "planned_projection",
                        "projection_basis": "Actual collar not yet surveyed; labelled photo run",
                        "channels": [
                            {
                                "key": "photo_appearance",
                                "label": "Photo draft",
                                "type": "categorical",
                                "intervals": [
                                    {
                                        "from_m": 17.1,
                                        "to_m": 20.1,
                                        "value": "Pale crystalline core",
                                        "method": "Visual draft",
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        )
    )
    output = tmp_path / "output.html"
    report = execute(source, output, specification=spec)
    page = output.read_text(encoding="utf8")
    document = SceneDocument(page)
    updated = json.loads(page[document.start : document.end])["drillholes"][0]
    assert updated["kind"] == "proposed"
    assert updated["e"] == scene["drillholes"][0]["e"]
    assert report["interval_spans"] == 1
    log = updated["logs"][0]
    assert log["key"] == "projected_photo_appearance"
    assert "projected onto plan" in log["label"]
    assert "Actual collar not yet surveyed" in log["intervals"][0]["notes"]


def test_core_catalogue_is_portable_and_does_not_attach_to_proposed_hole(tmp_path):
    from PIL import Image

    from mining_pipeline.engine.workflows.core_logging import execute as core_photos

    raw = tmp_path / "raw"
    raw.mkdir()
    Image.new("RGB", (100, 200), "grey").save(raw / "core.jpg")
    catalogue = tmp_path / "catalogue"
    core_photos(raw, catalogue, hole_id="H1")
    scene = scene_with_logs([], kind="proposed")
    source = tmp_path / "source.html"
    source.write_text(
        '<script id="scene" type="application/json">' + json.dumps(scene) + "</script>"
    )
    output = tmp_path / "delivery" / "scene.html"
    report = execute(source, output, core_photos=[catalogue])
    reference = report["core_collections"][0]
    assert reference["spatial_status"] == "awaiting_actual_collar"
    assert reference["depth_referenced_rows"] == 0
    copied = output.parent / reference["url"]
    assert copied.exists()
    assert not list(copied.parent.glob("*_Template.csv"))
    for name in ("Core_Photos.csv", "Core_Rows.csv", "Core_Sources.csv", "Core_Interval_Logs.json"):
        assert (copied.parent / name).read_bytes() == (catalogue / name).read_bytes()
    # Edits to a published source require renewed validation, rather than a stale seal.
    (catalogue / "Core_Interval_Logs.json").write_text("{}")
    with pytest.raises(ValueError, match="republish"):
        execute(source, output, core_photos=[catalogue])


def test_a_scene_exported_to_another_folder_takes_copies_of_everything_it_links_to(tmp_path):
    import shutil
    from urllib.parse import unquote, urlsplit

    from PIL import Image

    from mining_pipeline.engine.workflows.core_logging import execute as core_photos

    raw = tmp_path / "raw"
    raw.mkdir()
    Image.new("RGB", (100, 200), "grey").save(raw / "core.jpg")
    catalogue = tmp_path / "catalogue"
    core_photos(raw, catalogue, hole_id="H1")
    models = tmp_path / "models"
    models.mkdir()
    (models / "body.vtu").write_bytes(b"model bytes")
    delivery = tmp_path / "delivery"
    (delivery / "docs").mkdir(parents=True)
    (delivery / "docs" / "H1 log.pdf").write_bytes(b"log bytes")
    scene = scene_with_logs([{"from_m": 1, "to_m": 5, "value": 2}])
    scene["bodies"] = [{"authoritative_vtu": {"path": "../models/body.vtu", "sha256": "0" * 64}}]
    scene["drill_documents"] = [{"url": "docs/H1%20log.pdf#page=2"}]
    source = delivery / "source.html"
    source.write_text(
        '<script id="scene" type="application/json">' + json.dumps(scene) + "</script>",
        encoding="utf8",
    )
    published = delivery / "scene.html"
    execute(source, published, core_photos=[catalogue])
    handover = tmp_path / "handover" / "scene.html"

    report = execute(published, handover)

    # The export stands alone: with the folders it came from gone, every link still resolves.
    shutil.rmtree(delivery)
    shutil.rmtree(models)
    page = handover.read_text(encoding="utf8")
    document = SceneDocument(page)
    exported = json.loads(page[document.start : document.end])
    links = {
        "collection": exported["core_collections"][0]["url"],
        "hole photos": exported["drillholes"][0]["core_photos"],
        "document": exported["drill_documents"][0]["url"],
        "model": exported["bodies"][0]["authoritative_vtu"]["path"],
    }
    targets = {name: handover.parent / unquote(urlsplit(link).path) for name, link in links.items()}
    assert all(target.is_file() for target in targets.values())
    assert targets["document"].read_bytes() == b"log bytes"
    assert urlsplit(links["document"]).fragment == "page=2"
    assert targets["model"].read_bytes() == b"model bytes"
    assert links["model"].startswith("Linked_Assets/")
    # A core-photo page brings every file its portable manifest lists.
    portable = json.loads(
        (targets["collection"].parent / "Portable_Photo_Manifest.json").read_text()
    )
    for name in portable["files"]:
        assert (targets["collection"].parent / name).is_file()
    assert set(report["linked_assets_sha256"]) >= {
        "docs/H1 log.pdf",
        links["model"],
        unquote(urlsplit(links["collection"]).path),
    }
