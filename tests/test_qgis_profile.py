import hashlib
import json
import shutil
import xml.etree.ElementTree as ET
import zipfile

import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.datasets.run_artifacts import sha256_file
from mining_pipeline.engine.publication.deliverables import verify_delivery
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.products.qgis_profile import ProjectProfile, write_project_profile
from mining_pipeline.products.qgis_project import (
    QgzLayer,
    gray_style,
    read_qgz_layers,
    write_layered_qgz,
)
from tests.helpers.delivery import scientific_run as scientific_run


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


def test_export_cli_writes_a_profile_from_a_sealed_run(scientific_run, project, tmp_path):
    _config, source, _values, layout = scientific_run
    _config, _register, work = project
    before = {path: sha256_file(path) for path in layout.run_dir.rglob("*") if path.is_file()}
    source_hash = sha256_file(source)
    spec = tmp_path / "profile.json"
    spec.write_text(
        json.dumps(
            {
                "project": "phases/06/project.qgz",
                "profile": {
                    "title": "Measured evidence",
                    "layers": [
                        {
                            "source": "observations.gpkg|layername=observations",
                            "name": "Measured locations",
                            "group": "Coverage",
                            "visible": True,
                        }
                    ],
                },
            },
            indent=3,
        ),
        encoding="utf8",
    )
    target = tmp_path / "delivery"
    result = CliRunner().invoke(
        app,
        [
            "export",
            layout.run_id,
            "--config",
            str(work / "config/areas/buduunkhad.json"),
            "--destination",
            str(target),
            "--profile",
            str(spec),
        ],
    )
    assert result.exit_code == 0, result.output
    document = verify_delivery(target)
    recorded = document["profile"]
    metadata = recorded["writer_metadata"]
    native = target / "profile.qgz"
    assert recorded["project"] == "phases/06/project.qgz"
    assert recorded["source_project"] == "data/06/project.qgz"
    assert recorded["specification_sha256"] == hashlib.sha256(spec.read_bytes()).hexdigest()
    assert (target / recorded["specification_path"]).read_bytes() == spec.read_bytes()
    assert metadata["source_project_sha256"] == sha256_file(target / "data/06/project.qgz")
    assert metadata["profile_project_sha256"] == sha256_file(native)
    assert metadata["source_layers"] == metadata["profile_layers"] == 1
    assert metadata["layers"] == ["Measured locations"]
    assert len(list(target.rglob("*.pdf"))) == 1
    assert not list(target.rglob("*.docx"))
    assert {row["path"] for row in document["files"]} >= {
        "profile.qgz",
        "profile_specification.json",
    }
    assert read_qgz_layers(native)[0]["datasource"] == (
        "data/06/observations.gpkg|layername=observations"
    )
    assert before == {path: sha256_file(path) for path in before}
    assert sha256_file(source) == source_hash
    load_run_manifest(layout)
    moved = tmp_path / "portable"
    shutil.move(target, moved)
    verify_delivery(moved)


@pytest.mark.parametrize(
    ("project_path", "source"),
    [
        ("../outside.qgz", "observations.gpkg|layername=observations"),
        ("data/06/project.qgz", "observations.gpkg|layername=observations"),
        ("phases/06/missing.qgz", "observations.gpkg|layername=observations"),
        ("phases/06/project.qgz", "unrecorded.gpkg|layername=observations"),
    ],
)
def test_export_rejects_invalid_profiles_before_publication(
    scientific_run, project, tmp_path, project_path, source
):
    _config, _source, _values, layout = scientific_run
    _config, _register, work = project
    original = layout.manifest_path.read_bytes()
    spec = tmp_path / "profile.json"
    spec.write_text(
        json.dumps(
            {
                "project": project_path,
                "profile": {
                    "title": "Selected evidence",
                    "layers": [{"source": source, "name": "Observed", "group": "Coverage"}],
                },
            }
        ),
        encoding="utf8",
    )
    target = tmp_path / "delivery"
    result = CliRunner().invoke(
        app,
        [
            "export",
            layout.run_id,
            "--config",
            str(work / "config/areas/buduunkhad.json"),
            "--destination",
            str(target),
            "--profile",
            str(spec),
        ],
    )
    assert result.exit_code == 2, result.output
    assert not target.exists()
    assert not list(target.parent.glob(".delivery-*"))
    assert layout.manifest_path.read_bytes() == original
    load_run_manifest(layout)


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
