import json
from dataclasses import replace

import geopandas as gpd
import pytest
import rasterio

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.geology.geological_campaign import (
    materialize,
    source_files,
    verify_result,
)
from mining_pipeline.core.remote_sensing import aster_spectral
from tests.helpers.aster import synthetic_scene


@pytest.fixture
def campaign(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    scenes = []
    for i in range(2):
        directory = root / str(i)
        directory.mkdir()
        source, geometry = synthetic_scene(
            directory, monkeypatch, origin=(500000 + i * 45, 5400360)
        )
        source.write_bytes(f"independent analytical acquisition {i}".encode())
        supplied_gdal = aster_spectral.subprocess.run

        def anomalous_pixels(command, _supplied_gdal=supplied_gdal, **kwargs):
            result = _supplied_gdal(command, **kwargs)
            if command[1] != "-json":
                band = command[-2].split("ImageData")[-1]
                if band in {"2", "11"}:
                    with rasterio.open(command[-1], "r+") as dataset:
                        values = dataset.read(1)
                        if band == "2":
                            values[12:16, 12:16] = 31
                        else:
                            values[2, 2] = 31
                        dataset.write(values, 1)
            return result

        monkeypatch.setattr(aster_spectral.subprocess, "run", anomalous_pixels)
        _, frame, spectral = aster_spectral.process_scene(
            source, directory / "spectral", geometry, epsg=32649, min_area_m2=100
        )
        assert len(frame) == 1
        path = directory / "Geological_Mapping.gpkg"
        frame.to_file(path, layer="alteration_hypothesis", driver="GPKG")
        scenes.append(
            {
                "id": str(i),
                "source_sha256": sha256_file(source),
                "artifacts": [
                    {
                        "path": artifact.relative_to(root).as_posix(),
                        "sha256": sha256_file(artifact),
                    }
                    for artifact in sorted(directory.rglob("*"))
                    if artifact.is_file()
                ],
                "metadata": {"aster": spectral},
            }
        )
    manifest = root / "Geological_Campaign.json"
    manifest.write_text(json.dumps({"scenes": scenes}), encoding="utf8")
    return root, manifest, path


def test_temporal_scenes_form_one_evidence_footprint_and_verify_delivered_inputs(
    campaign, tmp_path
):
    root, manifest, path = campaign
    assert len(source_files(root)) > 3
    output = tmp_path / "output"
    produced = materialize(root, output, epsg=32649)
    package, _ = produced
    assert len(produced.acquisition_ids) == 2
    assert verify_result(produced) is produced
    result = gpd.read_file(package, layer="aster_high_alteration_support")
    assert len(result) == 1
    assert result.area_m2.iloc[0] == 12150
    assert result.scene_ids.iloc[0] == "0;1"
    assert result.evidence_family.iloc[0] == "remote_sensing"
    path.write_bytes(path.read_bytes() + b"modified")
    with pytest.raises(ValueError, match="changed"):
        materialize(root, output, epsg=32649)
    escaped = json.loads(manifest.read_text())
    escaped["scenes"][0]["artifacts"][0]["path"] = "../outside.gpkg"
    manifest.write_text(json.dumps(escaped))
    with pytest.raises(ValueError, match="escapes"):
        source_files(root)


def test_legacy_campaign_is_inspectable_but_cannot_be_promoted(campaign, tmp_path):
    root, manifest, _ = campaign
    document = json.loads(manifest.read_text(encoding="utf8"))
    document["scenes"][0]["metadata"]["aster"].pop("canonical_source_manifest")
    manifest.write_text(json.dumps(document), encoding="utf8")
    assert source_files(root)
    with pytest.raises(ValueError, match="Legacy.*regenerate"):
        materialize(root, tmp_path / "output", epsg=32649)
    assert manifest.is_file()
    assert not (tmp_path / "output").exists()


def test_campaign_inventory_must_capture_every_consumed_canonical_payload(campaign, tmp_path):
    root, manifest, _ = campaign
    document = json.loads(manifest.read_text(encoding="utf8"))
    scene = document["scenes"][0]
    scene["artifacts"] = [
        item for item in scene["artifacts"] if not item["path"].endswith("VNIR_Ferric_Proxy.tif")
    ]
    manifest.write_text(json.dumps(document), encoding="utf8")
    with pytest.raises(ValueError, match="omits.*dependency"):
        materialize(root, tmp_path / "output", epsg=32649)


@pytest.mark.parametrize(
    "mutation", ["spectral_payload", "output_polygon", "source_manifest", "descriptor"]
)
def test_verified_campaign_rejects_changes_before_consumption(campaign, tmp_path, mutation):
    root, manifest, _ = campaign
    produced = materialize(root, tmp_path / "output", epsg=32649)
    if mutation == "spectral_payload":
        path = root / "0/spectral/VNIR_Ferric_Proxy.tif"
        path.write_bytes(path.read_bytes() + b"changed")
    elif mutation == "output_polygon":
        path = produced.polygon_file
        path.write_bytes(path.read_bytes() + b"changed")
    elif mutation == "source_manifest":
        manifest.write_text(manifest.read_text(encoding="utf8") + "\n", encoding="utf8")
    else:
        produced = replace(produced, polygon_file=tmp_path / produced.polygon_file.name)
    with pytest.raises(ValueError, match="changed|descriptor"):
        verify_result(produced)
