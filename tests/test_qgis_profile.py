import hashlib
import json
import xml.etree.ElementTree as ET
import zipfile

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.products.qgis_profile import ProjectProfile, write_project_profile
from mining_pipeline.products.qgis_project import (
    QgzLayer,
    gray_style,
    read_qgz_layers,
    write_layered_qgz,
)


def root(path):
    with zipfile.ZipFile(path) as archive:
        return ET.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )


def full_project(tmp_path):
    for name in ("tmi.tif", "terrain.tif", "observations.gpkg"):
        (tmp_path / name).touch()
    return write_layered_qgz(
        tmp_path / "full.qgz",
        epsg=32649,
        title="Full",
        layers=[
            QgzLayer("TMI", "tmi.tif", "Raster", provider="gdal", raster_style=gray_style(1, 100)),
            QgzLayer("Terrain", "terrain.tif", "Raster", provider="gdal"),
            QgzLayer("Observations", "observations.gpkg|layername=points", "Point"),
            QgzLayer("Diagnostic", "missing-diagnostic.gpkg|layername=diagnostic", "Point"),
        ],
        terrain_layer_name="Terrain",
    )


def profile(**changes):
    data = {
        "title": "Essential evidence",
        "layers": [
            {
                "source": "tmi.tif",
                "name": "TMI anomaly (nT)",
                "group": "Magnetics",
                "visible": True,
            },
            {
                "source": "observations.gpkg|layername=points",
                "name": "Measured locations",
                "group": "Coverage",
            },
        ],
        "themes": {"TMI": ["TMI anomaly (nT)", "Measured locations"]},
    }
    data.update(changes)
    return ProjectProfile.model_validate(data)


def test_profile_preserves_styles_crs_sources_and_terrain_without_loading_diagnostics(tmp_path):
    full = full_project(tmp_path)
    original_bytes = full.read_bytes()
    target = tmp_path / "portable" / "essentials.qgz"
    result = write_project_profile(full, target, profile())
    rows = read_qgz_layers(target)
    assert result["profile_layers"] == 3
    assert {row["name"] for row in rows} == {
        "TMI anomaly (nT)",
        "Measured locations",
        "3D terrain source",
    }
    assert all(row["datasource"].startswith("../") for row in rows)
    assert full.read_bytes() == original_bytes
    source_root, target_root = root(full), root(target)
    assert ET.tostring(source_root.find("projectCrs")) == ET.tostring(
        target_root.find("projectCrs")
    )
    assert ET.tostring(source_root.find("./projectlayers/maplayer/pipe")) == ET.tostring(
        target_root.find("./projectlayers/maplayer/pipe")
    )
    retained = {r["id"] for r in rows}
    assert {
        n.get("id") for n in target_root.findall("./visibility-presets/visibility-preset/layer")
    } <= retained
    assert {n.get("id") for n in target_root.findall("./layerorder/layer")} == retained
    assert all(
        n.get("expanded") == "0" for n in target_root.findall("./layer-tree-group/layer-tree-group")
    )


def test_profile_requires_an_unambiguous_explicit_selection_and_leaves_output_untouched(tmp_path):
    full = full_project(tmp_path)
    target = tmp_path / "existing.qgz"
    target.write_bytes(b"previous valid delivery")
    bad = profile()
    bad.layers[0].source = "absent.tif"
    with pytest.raises(ValueError, match="expected one source layer"):
        write_project_profile(full, target, bad)
    assert target.read_bytes() == b"previous valid delivery"
    with pytest.raises(ValueError, match="differ"):
        write_project_profile(full, full, profile())
    with pytest.raises(ValueError, match="unknown"):
        profile(themes={"bad": ["omitted"]})


def test_profile_can_select_a_renderer_and_explicitly_combine_its_subset(tmp_path):
    (tmp_path / "bodies.gpkg").touch()
    full = write_layered_qgz(
        tmp_path / "full.qgz",
        epsg=32649,
        title="Bodies",
        layers=[
            QgzLayer(
                "Body A", "bodies.gpkg|layername=surface", "MultiPolygon", subset_string="id=1"
            ),
            QgzLayer(
                "Body B", "bodies.gpkg|layername=surface", "MultiPolygon", subset_string="id=2"
            ),
        ],
    )
    spec = profile(
        layers=[
            {
                "source": "bodies.gpkg|layername=surface|subset=id=1",
                "source_name": "Body A",
                "name": "Bodies",
                "group": "3D models",
                "subset": "id IN (1,2)",
            }
        ],
        themes={},
    )
    target = tmp_path / "selected.qgz"
    write_project_profile(full, target, spec)
    row = read_qgz_layers(target)[0]
    assert row["subset"] == "id IN (1,2)"
    assert row["datasource"].endswith("|subset=id IN (1,2)")


def test_qgis_profile_cli_writes_a_project_from_a_portable_specification(tmp_path):
    project = full_project(tmp_path)
    spec = tmp_path / "profile.json"
    spec.write_text(profile().model_dump_json(), encoding="utf8")
    target = tmp_path / "essentials.qgz"
    result = CliRunner().invoke(
        app,
        [
            "interpret",
            "qgis-profile",
            "--project",
            str(project),
            "--spec",
            str(spec),
            "--output",
            str(target),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "3 essential layers from 4" in result.output
    assert target.is_file()
    metadata = json.loads(target.with_suffix(".json").read_text(encoding="utf8"))
    assert metadata["source_project_sha256"] == hashlib.sha256(project.read_bytes()).hexdigest()
    assert metadata["profile_project_sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()


def test_replacing_a_subset_preserves_pipe_characters_inside_the_old_sql(tmp_path):
    (tmp_path / "bodies.gpkg").touch()
    full = write_layered_qgz(
        tmp_path / "full.qgz",
        epsg=32649,
        title="Bodies",
        layers=[
            QgzLayer(
                "Body",
                "bodies.gpkg|layername=surface",
                "MultiPolygon",
                subset_string="name='Full model | A'",
            ),
        ],
    )
    spec = profile(
        layers=[
            {
                "source": "bodies.gpkg|layername=surface|subset=name='Full model | A'",
                "name": "Bodies",
                "group": "Models",
                "subset": "quantity='mvi'",
            }
        ],
        themes={},
    )
    target = tmp_path / "selected.qgz"
    write_project_profile(full, target, spec)
    assert (
        read_qgz_layers(target)[0]["datasource"]
        == "bodies.gpkg|layername=surface|subset=quantity='mvi'"
    )
