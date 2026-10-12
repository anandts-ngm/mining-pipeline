import json
from types import SimpleNamespace

import pytest

from mining_pipeline.products.qgis2threejs_export import (
    file_sha256,
    load_export_job,
    require_physical_dem,
)


def test_export_job_rejects_changed_source_and_missing_qualifications(tmp_path):
    source = tmp_path / "terrain.tif"
    source.write_bytes(b"physical terrain")
    plugin = tmp_path / "Qgis2threejs"
    plugin.mkdir()
    (plugin / "metadata.txt").write_text("[general]\nversion=3.2.1\n")
    record = {"path": str(source), "sha256": file_sha256(source)}
    job = {
        "format_version": "1.0.0",
        "project": record,
        "settings": record,
        "sources": [record],
        "plugin_directory": str(plugin),
        "qualifications": ["Historical collars are map-derived"],
    }
    path = tmp_path / "job.json"
    path.write_text(json.dumps(job))
    assert load_export_job(path)["sources"] == [record]
    source.write_bytes(b"different terrain")
    with pytest.raises(ValueError, match="content changed"):
        load_export_job(path)
    job["qualifications"] = []
    path.write_text(json.dumps(job))
    with pytest.raises(ValueError, match="qualifications"):
        load_export_job(path)


@pytest.mark.parametrize(
    "scale,offset,unit", [(0.1, 0, "m"), (1, 100, "m"), (1, 0, "ft"), (1, 0, "")]
)
def test_plugin_dem_reader_rejects_encoded_or_undeclared_elevations(scale, offset, unit):
    band = SimpleNamespace(
        GetScale=lambda: scale, GetOffset=lambda: offset, GetUnitType=lambda: unit
    )
    dataset = SimpleNamespace(RasterCount=1, GetRasterBand=lambda _: band)
    with pytest.raises(ValueError, match="physical metres|metre elevation"):
        require_physical_dem(dataset)


def test_plugin_dem_reader_accepts_declared_physical_metres():
    band = SimpleNamespace(GetScale=lambda: 1, GetOffset=lambda: 0, GetUnitType=lambda: "m")
    require_physical_dem(SimpleNamespace(RasterCount=1, GetRasterBand=lambda _: band))
