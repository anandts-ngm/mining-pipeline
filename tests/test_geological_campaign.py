import hashlib
import json

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.geology.geological_campaign import materialize, source_files


def test_temporal_scenes_form_one_evidence_footprint_and_verify_delivered_inputs(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    scenes = []
    for i in range(2):
        directory = root / str(i)
        directory.mkdir()
        path = directory / "Geological_Mapping.gpkg"
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            pd.DataFrame({"geometry": [box(500000 + i * 50, 5400000, 500100 + i * 50, 5400100)]}),
            geometry="geometry",
            crs=32649,
        )
        frame.to_file(path, layer="alteration_hypothesis", driver="GPKG")
        scenes.append(
            {
                "id": str(i),
                "artifacts": [
                    {
                        "path": path.relative_to(root).as_posix(),
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    }
                ],
                "metadata": {"aster": {"polygons": 1, "acquisition_date": f"200{i}-09-01"}},
            }
        )
    manifest = root / "Geological_Campaign.json"
    manifest.write_text(json.dumps({"scenes": scenes}))
    assert len(source_files(root)) == 3
    output = tmp_path / "output"
    package, _ = materialize(root, output, epsg=32649)
    result = gpd.read_file(package, layer="aster_high_alteration_support")
    assert len(result) == 1
    assert result.area_m2.iloc[0] == 15000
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
