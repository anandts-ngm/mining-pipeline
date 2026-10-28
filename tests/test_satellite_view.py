"""The default review view selects evidence by meaning and keeps diagnostic layers optional."""

import json
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import numpy as np
import pytest

from mining_pipeline.products import qgis_project, satellite
from tests.helpers.satellite import spectral_feature


def _record(root, scene, quantity, values):
    return dict(
        spectral_feature(
            root / scene,
            quantity=quantity,
            values=np.asarray(values, dtype="float32"),
            unit="K" if quantity == "surface_temperature" else "1",
        ),
        scene_id=scene,
    )


def test_essentials_choose_one_clear_optical_view_and_hide_thermal_uncertainty(tmp_path):
    cloudy = _record(tmp_path, "cloudy", "surface_reflectance", [[0.1, -9999], [-9999, -9999]])
    clear = _record(tmp_path, "clear", "surface_reflectance", [[0.1, 0.2], [0.3, 0.4]])
    geology = _record(tmp_path, "geology", "spectral_index", [[0.2, 0.8], [0.4, 0.7]])
    temperature = _record(
        tmp_path, "dated_temperature", "surface_temperature", [[280, 282], [284, 286]]
    )
    uncertainty = _record(
        tmp_path, "error", "reflectance_uncertainty", [[0.01, 0.02], [0.03, 0.04]]
    )
    result = satellite.write_project(
        [cloudy, clear, geology, temperature, uncertainty],
        tmp_path / "view",
        target_epsg=32649,
        base=tmp_path,
    )
    styles = json.loads(Path(result["styles"]).read_text(encoding="utf8"))
    visible = {row["scene_id"] for row in styles["layers"] if row["visible"]}
    assert visible == {"clear", "geology"}
    assert result["layer_count"] == result["visible_layer_count"] == 2
    assert result["inventory_layer_count"] == 5
    assert {row["purpose"] for row in result["excluded"]} >= {"thermal_context", "uncertainty"}
    assert not result["hidden"]
    assert styles["profile_binding"]["profile_layers"] == 2
    assert len(qgis_project.read_qgz_layers(Path(result["project"]))) == 2
    assert len(qgis_project.read_qgz_layers(Path(result["full_project"]))) == 5
    assert sum(row["within_profile"] for row in styles["layers"]) == 2


def test_area_coverage_overrides_whole_scene_clear_fraction_for_optical_selection(tmp_path):
    first = _record(tmp_path, "first", "surface_reflectance", [[0.1, 0.2], [0.3, 0.4]])
    second = _record(tmp_path, "second", "surface_reflectance", [[0.1, -9999], [-9999, -9999]])
    first["area_coverage"] = {"usable_fraction_of_overlap": 0.2}
    second["area_coverage"] = {"usable_fraction_of_overlap": 1.0}
    result = satellite.write_project(
        [first, second], tmp_path / "view", target_epsg=32649, base=tmp_path
    )
    styles = json.loads(Path(result["styles"]).read_text(encoding="utf8"))["layers"]
    assert [row["scene_id"] for row in styles if row["visible"]] == ["second"]


def test_exact_view_selection_can_show_temperature_without_turning_on_other_dates(tmp_path):
    first = _record(tmp_path, "first", "surface_temperature", [[280, 281]])
    second = _record(tmp_path, "second", "surface_temperature", [[283, 284]])
    result = satellite.write_project(
        [first, second],
        tmp_path / "view",
        target_epsg=32649,
        base=tmp_path,
        selection=[{"scene_id": "second", "product_name": "feature"}],
    )
    styles = json.loads(Path(result["styles"]).read_text(encoding="utf8"))["layers"]
    assert [row["scene_id"] for row in styles if row["visible"]] == ["second"]
    assert result["layer_count"] == 1
    with pytest.raises(ValueError, match="scene_id and product_name"):
        satellite.write_project(
            [first, second],
            tmp_path / "ambiguous",
            target_epsg=32649,
            base=tmp_path,
            selection=[{"product_name": "feature"}],
        )


def test_requested_hidden_layers_are_included_but_unrequested_layers_remain_only_in_inventory(
    tmp_path,
):
    first = _record(tmp_path, "first", "surface_temperature", [[280, 281]])
    second = _record(tmp_path, "second", "surface_temperature", [[283, 284]])
    result = satellite.write_project(
        [first, second],
        tmp_path / "view",
        target_epsg=32649,
        base=tmp_path,
        selection=[{"scene_id": "second", "product_name": "feature", "visible": False}],
    )
    assert result["layer_count"] == 1 and result["inventory_layer_count"] == 2
    assert result["visible_layer_count"] == 0
    assert result["hidden"][0]["scene_id"] == "second"
    assert result["excluded"][0]["scene_id"] == "first"


def test_provider_categories_get_discrete_palettes_instead_of_being_dropped(tmp_path):
    record = _record(tmp_path, "classes", "mineral_identification", [[0, 8], [8, 42]])
    result = satellite.write_project([record], tmp_path / "view", target_epsg=32649, base=tmp_path)
    assert result["layer_count"] == 1 and not result["not_rendered"]
    with ZipFile(result["project"]) as archive:
        document = ET.fromstring(
            archive.read(next(name for name in archive.namelist() if name.endswith(".qgs")))
        )
    renderer = document.find("./projectlayers/maplayer/pipe/rasterrenderer")
    assert renderer is not None and renderer.get("type") == "paletted"
    entries = renderer.findall("./colorPalette/paletteEntry")
    assert {item.get("value"): item.get("label") for item in entries} == {
        "0": "Provider code 0",
        "8": "Provider code 8",
        "42": "Provider code 42",
    }
    assert len({item.get("color") for item in entries}) == 3


@pytest.mark.parametrize(
    ("categories", "resampling"),
    [
        (((1, "first", "#112233"), (1, "duplicate", "#445566")), "nearest"),
        (((1, "class", "#112233"),), "bilinear"),
    ],
)
def test_categorical_rendering_refuses_interpolation_and_duplicate_codes(categories, resampling):
    with pytest.raises(ValueError, match="unique codes and nearest"):
        qgis_project.RasterStyle(kind="paletted", categories=categories, resampling=resampling)


def test_unavailable_scene_campaign_has_a_readable_empty_review_project(tmp_path):
    result = satellite.write_project([], tmp_path / "view", target_epsg=32649, base=tmp_path)
    assert result["layer_count"] == result["visible_layer_count"] == 0
    assert qgis_project.read_qgz_layers(Path(result["project"])) == []


# Sentinel-2's SAFE metadata gives each band its wavelength range and no centre.
@pytest.mark.parametrize("declared", ["centre", "range"])
def test_multiband_reflectance_uses_declared_visible_wavelengths_and_shared_rgb_limits(
    tmp_path, declared
):
    from rasterio.transform import from_origin

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.remote_sensing.satellite_common import publish_product
    from mining_pipeline.core.remote_sensing.spectral_contract import (
        SpectralBand,
        SpectralProcessing,
        SpectralStage,
    )
    from tests.helpers.rasters import write_raster

    records = []
    for scene, factor in (("first", 1.0), ("second", 2.0)):
        source = tmp_path / f"{scene}.tif"
        values = np.array([[[0.05, 0.1]], [[0.1, 0.2]], [[0.15, 0.3]]], dtype="float32") * factor
        write_raster(source, values, crs=32649, transform=from_origin(0, 100, 30, 30))
        output = tmp_path / f"{scene}_reflectance.tif"
        output.write_bytes(source.read_bytes())
        spectral = SpectralProcessing(
            sensor="hyperspectral fixture",
            source_product="surface",
            output_quantity="surface_reflectance",
            bands=tuple(
                SpectralBand(
                    band_id=f"B{index}",
                    region="VNIR",
                    radiometric_quantity="surface_reflectance",
                    source_asset_sha256=sha256_file(source),
                    source_record_locator=f"band:{index}",
                    native_resolution_m=30.0,
                    wavelength_center_um=wavelength if declared == "centre" else None,
                    wavelength_range_um=(wavelength - 0.02, wavelength + 0.02)
                    if declared == "range"
                    else None,
                    wavelength_basis="Analytical calibration",
                )
                for index, wavelength in enumerate((0.48, 0.56, 0.65), 1)
            ),
            stages=(
                SpectralStage(name="calibration", status="applied", basis="Physical fixture"),
                SpectralStage(
                    name="quality_mask", status="applied", basis="No missing fixture values"
                ),
            ),
            method="Analytical RGB fixture",
        )
        product = publish_product(
            output,
            processing=spectral,
            sources=[source],
            name="reflectance",
            unit="1",
            native_resolution_m=30,
            parameters={},
            evidence_role="surface_reflectance",
        )
        records.append(dict(product, scene_id=scene))
    result = satellite.write_project(records, tmp_path / "view", target_epsg=32649, base=tmp_path)
    styles = json.loads(Path(result["styles"]).read_text(encoding="utf8"))["layers"]
    assert all(row["bands"] == [3, 2, 1] for row in styles)
    assert styles[0]["band_limits"] == styles[1]["band_limits"]
    assert result["visible_layer_count"] == 1 and not result["not_rendered"]
