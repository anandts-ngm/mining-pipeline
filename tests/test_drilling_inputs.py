import json

import pytest

from mining_pipeline.core.drilling.inputs import (
    SNAPSHOT_VERSION,
    source_records,
    validate_cached_inputs,
)


@pytest.mark.parametrize(
    "changed", ["dem.tif", "licence.shp", "licence.prj", "rig.json", "lines.gpkg", "footprint.gpkg"]
)
def test_changed_control_inputs_invalidate_reuse_before_loading_models(tmp_path, changed):
    from mining_pipeline.core.interpretation.drill_programme import execute

    for name in (
        "dem.tif",
        "licence.shp",
        "licence.shx",
        "licence.dbf",
        "licence.prj",
        "rig.json",
        "lines.gpkg",
        "footprint.gpkg",
    ):
        (tmp_path / name).write_text("original", encoding="utf8")
    spec = {
        "epsg": 32649,
        "terrain": "dem.tif",
        "boundary": "licence.shp",
        "equipment": "rig.json",
        "ip_lines": {"path": "lines.gpkg"},
        "magnetic_footprints": {"path": "footprint.gpkg"},
    }
    records = source_records(spec, resolve=lambda p: tmp_path / p)
    metadata = {"input_spec": spec, "sources": records, "input_snapshot_version": SNAPSHOT_VERSION}
    (tmp_path / "Drill_Programme.json").write_text(json.dumps(metadata), encoding="utf8")
    (tmp_path / "spec.json").write_text(json.dumps(spec), encoding="utf8")
    (tmp_path / changed).write_text("changed", encoding="utf8")
    with pytest.raises(ValueError, match="planning input changed"):
        execute(tmp_path / "spec.json", tmp_path, reuse_search=True)


def test_new_sidecar_and_legacy_incomplete_snapshot_are_rejected(tmp_path):
    (tmp_path / "licence.shp").write_text("geometry", encoding="utf8")
    spec = {"boundary": "licence.shp"}
    records = source_records(spec, resolve=lambda p: tmp_path / p)
    metadata = {"input_spec": spec, "sources": records, "input_snapshot_version": SNAPSHOT_VERSION}
    validate_cached_inputs(metadata, spec, records)
    (tmp_path / "licence.prj").write_text("projection", encoding="utf8")
    with pytest.raises(ValueError, match="planning input changed"):
        validate_cached_inputs(metadata, spec, source_records(spec, resolve=lambda p: tmp_path / p))
    metadata.pop("input_snapshot_version")
    with pytest.raises(ValueError, match="complete input snapshot"):
        validate_cached_inputs(metadata, spec, records)
