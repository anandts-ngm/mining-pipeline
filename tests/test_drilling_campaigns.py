import json
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.run_artifacts import sha256_file as sha256_of
from mining_pipeline.core.drilling.inputs import source_records, verify_magnetic_campaigns


def test_multiple_campaigns_keep_their_own_vertical_references(tmp_path):
    acquisition = tmp_path / "survey.magdata"
    acquisition.write_bytes(b"measured field")
    spec = {"source_roots": [str(tmp_path)], "volumes": [], "magnetic_campaign_manifests": {}}
    for name, offset in (("north", 26), ("south", 23)):
        model = tmp_path / f"{name}.vtu"
        model.write_bytes(b"model bytes tracked by source inventory")
        manifest = tmp_path / f"{name}.json"
        manifest.write_text(
            json.dumps(
                {
                    "sources": [
                        {"source_path": str(acquisition), "sha256": sha256_of(acquisition)}
                    ],
                    "metrics": {
                        "dem_vertical_offset_applied": True,
                        "dem_vertical_offset_m": offset,
                    },
                }
            )
        )
        spec["magnetic_campaign_manifests"][name] = str(manifest)
        spec["volumes"].append(
            {
                "name": name,
                "path": str(model),
                "family": "magnetic",
                "magnetic_campaign": name,
                "elevation_shift_m": -offset,
            }
        )
    assert verify_magnetic_campaigns(spec, resolve=Path) == 1
    records = source_records(dict(spec, source_roots=[]), resolve=Path)
    assert {r["path"] for r in records} >= set(spec["magnetic_campaign_manifests"].values())
    assert str(acquisition) in {r["path"] for r in records}
    spec["volumes"][1]["elevation_shift_m"] = -26
    with pytest.raises(ValueError, match="reference offset: south"):
        verify_magnetic_campaigns(spec, resolve=Path)
    spec["volumes"][1]["elevation_shift_m"] = -23
    acquisition.write_bytes(b"changed measurement")
    with pytest.raises(ValueError, match="acquisition changed"):
        verify_magnetic_campaigns(spec, resolve=Path)


def test_unrepresented_acquisition_is_not_hidden_by_multiple_campaigns(tmp_path):
    (tmp_path / "new.magdata").write_bytes(b"new")
    manifest = tmp_path / "campaign.json"
    manifest.write_text(json.dumps({"sources": [], "metrics": {}}))
    spec = {
        "source_roots": [str(tmp_path)],
        "volumes": [],
        "magnetic_campaign_manifests": {"north": str(manifest)},
    }
    with pytest.raises(ValueError, match="1 magnetic acquisitions are absent"):
        verify_magnetic_campaigns(spec, resolve=Path)
