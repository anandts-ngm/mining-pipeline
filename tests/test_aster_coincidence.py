"""An ASTER scene whose SWIR and TIR are valid on different ground has no cell where the ferric,
hydroxyl and quartz responses can be counted together. Its coincidence count is left out and
said to be, and the scene's other products and every reader of the run stand without it."""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import pytest

from mining_pipeline.core.remote_sensing import aster_spectral
from mining_pipeline.core.remote_sensing.aster_spectral import COINCIDENCE
from mining_pipeline.core.remote_sensing.satellite_common import NoUsableData
from tests.helpers.aster import synthetic_scene

#: SWIR covers the western half of the 360 m scene (its 30 m columns 0-5) and TIR the eastern
#: half (its 90 m columns 2-3), so no 90 m cell holds both.
APART = {"SWIR": slice(6, None), "TIR": slice(0, 2)}


def _stems(products) -> set[str]:
    return {Path(item["path"]).stem for item in products}


def test_a_scene_with_no_cell_of_every_group_leaves_out_only_the_coincidence(tmp_path, monkeypatch):
    source, geometry = synthetic_scene(tmp_path, monkeypatch, missing_columns=APART)
    output = tmp_path / "products"

    products, polygons, scene = aster_spectral.process_scene(source, output, geometry, epsg=32649)

    assert not (output / f"{COINCIDENCE}.tif").exists()
    assert COINCIDENCE not in _stems(products)
    assert {"VNIR_Ferric_Proxy", "SWIR_AlOH_Proxy", "TIR_Quartz_Index"} <= _stems(products)
    assert polygons.empty
    record = json.loads((output / "ASTER_Processing.json").read_text(encoding="utf-8"))
    assert record == json.loads(json.dumps(scene))
    assert record["coincidence_analysis"] == "left_out"
    # The first thermal cell holds the scene's one empty VNIR and SWIR pixel.
    assert (
        "No 90 m thermal cell of the analysis boundary holds every band group valid: 8 hold "
        "valid TIR bands under screened VNIR and 7 are wholly covered by valid SWIR bands, none "
        f"of them both. The ferric, hydroxyl and quartz responses cannot be counted together "
        f"anywhere, so {COINCIDENCE} is not written"
    ) in record["coincidence_left_out"]

    # Asked for by name, it is left out in the same way rather than refused as missing.
    named = tmp_path / "named"
    products, _, scene = aster_spectral.process_scene(
        source, named, geometry, epsg=32649, products=(COINCIDENCE, "TIR_Quartz_Index")
    )
    assert scene["coincidence_analysis"] == "left_out"
    assert "TIR_Quartz_Index" in _stems(products) and COINCIDENCE not in _stems(products)


def test_a_scene_whose_groups_meet_still_counts_them(tmp_path, monkeypatch):
    source, geometry = synthetic_scene(tmp_path, monkeypatch)
    output = tmp_path / "products"

    products, _, scene = aster_spectral.process_scene(source, output, geometry, epsg=32649)

    assert COINCIDENCE in _stems(products)
    assert scene["coincidence_analysis"] == "performed"
    assert "coincidence_left_out" not in scene


def test_any_other_product_with_no_valid_pixel_still_stops_the_scene(tmp_path, monkeypatch):
    source, geometry = synthetic_scene(tmp_path, monkeypatch, missing_columns={"TIR": slice(None)})
    with pytest.raises(NoUsableData, match="no valid pixels: ASTER_B10_Radiance"):
        aster_spectral.process_scene(source, tmp_path / "products", geometry, epsg=32649)


def test_the_mapping_and_the_readers_of_its_run_take_a_scene_without_the_coincidence(
    tmp_path, monkeypatch
):
    """The geological mapping maps and draws the scene, and the mineral-system mapping and its
    package read the run's products, as they do a scene that has the count."""

    from mining_pipeline.core.remote_sensing.mineral_inputs import geology_products
    from mining_pipeline.engine.workflows import geological_mapping
    from mining_pipeline.products.mineral_systems import evidence_rasters

    source, geometry = synthetic_scene(tmp_path, monkeypatch, missing_columns=APART)
    gpd.GeoDataFrame(geometry=[geometry], crs="EPSG:32649").to_file(  # ty: ignore[no-matching-overload]
        tmp_path / "licence.gpkg", driver="GPKG"
    )
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "project": "test",
                "epsg": 32649,
                "boundary": "licence.gpkg",
                "analysis_boundary": "licence.gpkg",
                "scenes": [{"id": "ASTER_X", "path": source.name}],
            }
        ),
        encoding="utf-8",
    )
    run = tmp_path / "run"

    inventory = geological_mapping.execute(spec, run)

    (scene,) = inventory["scenes"]
    assert scene["metadata"]["aster"]["coincidence_analysis"] == "left_out"
    mapping = scene["metadata"]["geological_mapping"]
    assert mapping["counts"]["aster_spectral_coincidence"] == 0
    assert mapping["counts"]["aster_tir_domains"] > 0
    assert any(gap.startswith("No thermal cell holds valid TIR") for gap in mapping["data_gaps"])
    read = {product.key for product in geology_products(run)}
    assert "TIR_Quartz_Index" in read and COINCIDENCE not in read
    # The scene declares no surface product, so its optical indices are read from L1B and are
    # named so (a scene whose bands come from AST_07XT is named ``ASTER AST_07XT``).
    assert {product.sensor for product in geology_products(run)} == {"ASTER L1B"}
    rasters, _ = evidence_rasters(tmp_path / "package", geology_run=run)
    titles = {raster.title for raster in rasters}
    assert "ASTER_X: TIR Quartz Index" in titles
    assert not any("Coincident" in title for title in titles)
