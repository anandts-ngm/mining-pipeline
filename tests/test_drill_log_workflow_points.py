import hashlib
import json

import pytest

from mining_pipeline.core.datasets.scene_transport import SceneDocument
from mining_pipeline.engine.workflows.drill_logs import execute


def write_scene(tmp_path, *, local=False):
    payload = {
        "epsg": None if local else 32649,
        "coordinate_mode": "local_hole" if local else "projected",
        "coordinate_basis": "Illustrative local frame; geographic position is unknown"
        if local
        else "Surveyed grid",
        "drillholes": [
            {
                "id": "FIELD-H1",
                "label": "FIELD-H1",
                "kind": "current",
                "e": 0,
                "n": 0,
                "z": 0,
                "e1": 10,
                "n1": 0,
                "z1": 0,
                "depth_m": 10,
                "path_basis": "Local straight illustration" if local else "Recorded straight path",
                "position_basis": "Local zero is not a geographic collar" if local else "Survey",
                "elevation_basis": "Local zero is not RL" if local else "Survey",
                "coordinate_mode": "local_hole" if local else "projected",
            },
            {"id": "DDH-01", "kind": "proposed", "depth_m": 100},
        ],
        "bodies": [] if local else [{"original_model": "retained"}],
    }
    if local:
        payload["drillholes"] = payload["drillholes"][:1]
    path = tmp_path / "source.html"
    path.write_text(
        '<script id="scene" type="application/json">' + json.dumps(payload) + "</script>",
        encoding="utf8",
    )
    return path, payload


def specification(tmp_path, *, local=False):
    payload = {
        "epsg": None if local else 32649,
        "coordinate_mode": "local_hole" if local else "projected",
        "logs": [
            {
                "hole_id": "FIELD-H1",
                "channels": [
                    {
                        "key": "lithology",
                        "label": "Recorded lithology",
                        "type": "categorical",
                        "intervals": [{"from_m": 0, "to_m": 5, "value": "granodiorite"}],
                    }
                ],
                "point_channels": [
                    {
                        "key": "vanta_cu",
                        "label": "Vanta Cu",
                        "unit": "ppm",
                        "instrument": "Vanta",
                        "points": [
                            {
                                "depth_m": 2,
                                "value": 10,
                                "sample_id": "repeat",
                                "source_locator": "CSV row 2",
                                "depth_basis": "Source naming rule",
                            },
                            {
                                "depth_m": 2,
                                "value": 20,
                                "sample_id": "repeat",
                                "source_locator": "CSV row 3",
                                "depth_basis": "Source naming rule",
                            },
                            {
                                "depth_m": 3,
                                "value": None,
                                "raw_value": "<LOD",
                                "qualifier": "<LOD",
                                "source_locator": "CSV row 4",
                            },
                        ],
                    }
                ],
                "trajectory": "local_illustration" if local else "recorded",
                "projection_basis": "Local straight depiction; CRS and actual survey are unknown"
                if local
                else "",
            }
        ],
    }
    path = tmp_path / "logs.json"
    path.write_text(json.dumps(payload), encoding="utf8")
    return path, payload


def output_scene(path):
    text = path.read_text(encoding="utf8")
    document = SceneDocument(text)
    return json.loads(text[document.start : document.end])


@pytest.mark.parametrize("local", [False, True])
def test_public_log_refresh_keeps_point_support_repeats_and_separate_plan(tmp_path, local):
    source, original = write_scene(tmp_path, local=local)
    spec, _ = specification(tmp_path, local=local)
    output = tmp_path / "result.html"
    before = source.read_bytes()
    report = execute(source, output, specification=spec)
    result = output_scene(output)
    assert source.read_bytes() == before
    assert result["bodies"] == original["bodies"]
    if not local:
        assert result["drillholes"][1] == original["drillholes"][1]
    else:
        assert [hole["id"] for hole in result["drillholes"]] == ["FIELD-H1"]
    hole = result["drillholes"][0]
    assert hole["logs"][0]["intervals"][0]["to_m"] == 5
    points = hole["point_logs"][0]["points"]
    assert [row["value"] for row in points] == [10, 20, None]
    assert points[0]["sample_id"] == points[1]["sample_id"] == "repeat"
    assert points[0]["source_locator"] != points[1]["source_locator"]
    assert points[2]["qualifier"] == "<LOD"
    assert all("from_m" not in row and "to_m" not in row for row in points)
    assert report["point_records"] == 3
    assert report["interval_spans"] == 1
    if local:
        assert result["epsg"] is None
        assert "Local" in hole["path_basis"]
        assert report["coordinate_mode"] == "local_hole"


def test_unlocated_instrument_results_are_retained_without_zero_depth_or_interval(tmp_path):
    source, _ = write_scene(tmp_path)
    spec, payload = specification(tmp_path)
    payload["logs"][0]["point_channels"] = [
        {
            "key": "bruker_cu",
            "label": "Bruker native Cu",
            "instrument": "Bruker",
            "points": [
                {
                    "depth_m": None,
                    "value": 0.03,
                    "reported_error": 0.004,
                    "sample_id": "later-reading",
                    "notes": "Unit and error convention unrecorded",
                }
            ],
        }
    ]
    spec.write_text(json.dumps(payload), encoding="utf8")
    output = tmp_path / "result.html"
    report = execute(source, output, specification=spec)
    point = output_scene(output)["drillholes"][0]["point_logs"][0]["points"][0]
    assert point["depth_m"] is None and point["value"] == 0.03
    assert point["reported_error"] == 0.004
    assert report["point_records"] == 1
    assert report["located_point_records"] == 0


@pytest.mark.parametrize("scene_local,spec_local", [(True, False), (False, True)])
def test_coordinate_mode_mismatch_cannot_publish_assumed_geographic_hole(
    tmp_path, scene_local, spec_local
):
    source, _ = write_scene(tmp_path, local=scene_local)
    spec, _ = specification(tmp_path, local=spec_local)
    output = tmp_path / "result.html"
    with pytest.raises(ValueError, match="coordinate|CRS|local"):
        execute(source, output, specification=spec)
    assert not output.exists()


@pytest.mark.parametrize("local,epsg", [(True, 32649), (False, None), (False, 4326)])
def test_local_and_projected_contracts_require_distinct_coordinate_authority(tmp_path, local, epsg):
    source, _ = write_scene(tmp_path, local=local)
    spec, payload = specification(tmp_path, local=local)
    payload["epsg"] = epsg
    spec.write_text(json.dumps(payload), encoding="utf8")
    with pytest.raises(ValueError):
        execute(source, tmp_path / "result.html", specification=spec)


def test_local_mode_does_not_accept_invented_measured_collar_or_model_alignment(tmp_path):
    source, _ = write_scene(tmp_path, local=True)
    spec, payload = specification(tmp_path, local=True)
    payload["holes"] = [
        {
            "id": "NEW",
            "e": 0,
            "n": 0,
            "z": 0,
            "depth_m": 10,
            "position_basis": "Invented",
            "elevation_basis": "Invented",
            "survey_record": "Invented",
            "surveys": [{"depth_m": 0, "azimuth_deg": 0, "dip_deg_below_horizontal": 90}],
        }
    ]
    spec.write_text(json.dumps(payload), encoding="utf8")
    with pytest.raises(ValueError, match="local|measured"):
        execute(source, tmp_path / "result.html", specification=spec)


def test_local_point_projection_requires_explicit_illustration_basis(tmp_path):
    source, _ = write_scene(tmp_path, local=True)
    spec, payload = specification(tmp_path, local=True)
    payload["logs"][0]["projection_basis"] = ""
    spec.write_text(json.dumps(payload), encoding="utf8")
    with pytest.raises(ValueError, match="basis"):
        execute(source, tmp_path / "result.html", specification=spec)


def test_core_catalogue_links_to_local_illustration_without_claiming_recorded_collar(tmp_path):
    source, _ = write_scene(tmp_path, local=True)
    catalogue = tmp_path / "photos"
    catalogue.mkdir()
    files = {
        "Core_Photo_Review.html": "<html>source photos</html>",
        "Core_Interval_Logs.json": json.dumps(
            {"version": 1, "hole_id": "FIELD-H1", "channels": []}
        ),
    }
    for name, content in files.items():
        (catalogue / name).write_text(content, encoding="utf8")
    (catalogue / "Core_Photo_Manifest.json").write_text(
        json.dumps(
            {
                "status": "complete",
                "hole_id": "FIELD-H1",
                "unique_photos": 0,
                "depth_referenced_rows": 0,
                "files": {
                    name: hashlib.sha256(content.encode()).hexdigest()
                    for name, content in files.items()
                },
            }
        ),
        encoding="utf8",
    )
    report = execute(source, tmp_path / "result.html", core_photos=[catalogue])
    assert report["core_collections"][0]["spatial_status"] == "linked_to_local_illustration"
