"""Geological interpretations retain measured support, screened gaps and unknown ages."""

import json
from pathlib import Path
from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point, box

from mining_pipeline.core.geology.geology_inputs import read_observations, stratigraphic_context
from mining_pipeline.core.remote_sensing.aster_geology import (
    LITHOLOGY,
    attribute_ground_evidence,
    build_mapping,
    domain_polygons,
    relative_high,
    response_classes,
    spectral_structures,
)
from mining_pipeline.products.geological_mapping import interactive_layers, stratigraphy_pages
from mining_pipeline.products.qgis_project import categorized_qml


def frame(records):
    return gpd.GeoDataFrame(pd.DataFrame(records), geometry="geometry", crs=32646)  # ty: ignore[no-matching-overload]


def test_constant_surface_has_no_anomalies_and_invalid_is_not_background():
    high, _ = relative_high(np.ones((8, 8)), 90)
    assert not high.any()
    valid = np.ones_like(high)
    valid[2:4, 2:4] = False
    high[0, 0] = True
    other = np.zeros_like(high)
    other[0, 0] = other[0, 1] = True
    classes = response_classes([high, other, np.zeros_like(high)], valid)
    assert classes[0, 0] == 4
    assert classes[0, 1] == 2
    assert classes[7, 7] == 0
    assert np.all(classes[2:4, 2:4] == 255)
    with pytest.raises(ValueError, match="no screened"):
        relative_high(np.full((2, 2), np.nan), 90)


def test_polygon_domains_preserve_area_holes_and_ground_evidence():
    classes = np.zeros((8, 8), "uint8")
    classes[2:4, 2:4] = 255
    classes[5:, 5:] = 1
    profile = {"crs": "EPSG:32646", "transform": from_origin(500000, 5100000, 90, 90)}
    aoi = box(500000, 5099280, 500720, 5100000)
    domains = domain_polygons(classes, profile, aoi, LITHOLOGY, "TEST")
    observations = frame(
        {"observation_id": ["F1"], "rock_type": ["Gneiss"], "geometry": [Point(500045, 5099955)]}
    )
    assays = frame(
        {"sample_id": ["A1", "A2"], "geometry": [Point(500045, 5099955), Point(500225, 5099775)]}
    )
    result = attribute_ground_evidence(domains, observations, assays, frame({"geometry": []}))
    assert result.area_ha.sum() * 10000 == pytest.approx(60 * 90 * 90)
    assert result.field_observations.sum() == 1
    assert result.metal_anomaly_samples.sum() == 1  # A2 is inside the screened gap.
    assert set(result.age) == {"Unknown"}
    assert "Gneiss" in result.observed_rocks.to_list()


def test_spectral_edges_trace_a_contact_but_not_mask_boundaries():
    profile = {"crs": "EPSG:32646", "transform": from_origin(500000, 5100000, 30, 30)}
    values = np.ones((100, 100))
    values[:, 50:] = 2
    valid = np.ones(values.shape, bool)
    valid[35:45, 10:20] = False
    values[~valid] = np.nan
    result = spectral_structures([values, values * 2], profile, valid, minimum_length_m=300)
    assert len(result) > 0
    assert result.length_m.sum() > 2000
    assert result.geometry.bounds.minx.min() > 501400
    assert result.geometry.bounds.maxx.max() < 501600
    assert result.dip_deg.isna().all()
    flat = np.where(valid, 1.0, np.nan)
    assert spectral_structures([flat, flat], profile, valid).empty


def test_loose_field_database_resync_uses_latest_observation_and_keeps_id_conflicts(tmp_path):
    for name, day, rock, point in [
        ("a", "2026-09-11", "Granite", Point(500000, 5100000)),
        ("b", "2026-09-12", "Gneiss", Point(500000, 5100000)),
        ("c", "2026-09-13", "Schist", Point(500030, 5100000)),
    ]:
        frame(
            {"observation_id": ["F1"], "work_date": [day], "rock_type": [rock], "geometry": [point]}
        ).to_file(tmp_path / f"{name}.gpkg", layer="observation")
    records, audit = read_observations(
        [{"path": str(tmp_path), "glob": "*.gpkg", "layer": "observation"}],
        resolve=Path,
        fingerprint=lambda *a: None,
        epsg=32646,
        aoi=box(499000, 5099000, 501000, 5101000),
    )
    assert len(records) == 2
    assert set(records.rock_type) == {"Gneiss", "Schist"}
    assert audit["duplicates"] == 1
    assert audit["identifier_conflicts"] == ["F1"]


def test_stratigraphy_requires_a_real_source_and_does_not_invent_thickness(tmp_path):
    source = tmp_path / "source.tif"
    source.write_bytes(b"source fingerprint fixture")
    spec = {
        "sources": [{"id": "historic", "path": str(source)}],
        "units": [
            {
                "source_id": "historic",
                "age": "Devonian",
                "order_youngest_first": 1,
                "description": "Historical metamorphic unit",
            }
        ],
    }
    context = stratigraphic_context(spec, resolve=Path, fingerprint=lambda *a: None)
    pages = stratigraphy_pages({"stratigraphy": context})
    assert "Devonian" in pages[0].content
    assert "no measured thickness" in pages[0].content
    spec["units"][0]["source_id"] = "unresolved"
    with pytest.raises(ValueError, match="resolvable source"):
        stratigraphic_context(spec, resolve=Path, fingerprint=lambda *a: None)


def test_categorical_geological_renderer_and_interactive_attributes_are_preserved():
    qml = categorized_qml(
        "class_id",
        [
            ("0", "Unknown", ("fill", {"color": "200,200,200,255"})),
            ("1", "Quartz-rich", ("fill", {"color": "250,200,100,255"})),
        ],
        geometry_type=2,
    )
    root = ET.fromstring(qml)
    renderer = root.find("renderer-v2")
    assert renderer is not None
    assert renderer.get("type") == "categorizedSymbol"
    assert [s.get("name") for s in root.findall("renderer-v2/symbols/symbol")] == ["0", "1"]
    data = frame(
        {
            "rock_type": ["Gneiss"],
            "work_date": pd.to_datetime(["2026-09-11"]),
            "geometry": [Point(500000, 5100000)],
        }
    )
    layers = interactive_layers({"field_geology_observation": data})
    assert layers[0]["features"][0]["properties"]["rock_type"] == "Gneiss"
    json.dumps(layers, allow_nan=False)


def test_general_mapping_runs_without_ip_or_stratigraphic_sources(tmp_path):
    profile = {
        "driver": "GTiff",
        "width": 40,
        "height": 40,
        "count": 1,
        "dtype": "float32",
        "nodata": -9999,
        "crs": "EPSG:32646",
        "transform": from_origin(500000, 5100000, 90, 90),
    }
    y, x = np.mgrid[:40, :40]
    fields = {
        "TIR_Quartz_Index": 1 + x / 40,
        "TIR_Carbonate_Index": 1 + y / 40,
        "TIR_Mafic_Index": 2 - x / 40,
        "VNIR_Ferric_Proxy": 1 + x / 40,
        "SWIR_AlOH_Proxy": 1 + y / 40,
        "SWIR_Argillic_Proxy": 1 + y / 40,
        "SWIR_MgOH_Carbonate_Proxy": 1 + x / 40,
    }
    fields.update({f"ASTER_B{band}_TOA_Reflectance": 1 + x / 40 for band in ("1", "3N", "4", "6")})
    rasters = []
    for name, values in fields.items():
        source = tmp_path / f"{name}.tif"
        values = values.astype("float32")
        values[10:13, 10:13] = -9999
        with rasterio.open(source, "w", **profile) as ds:
            ds.write(values, 1)
        rasters.append({"path": str(source)})
    products, frames, metadata = build_mapping(
        rasters,
        tmp_path / "output",
        aoi=box(500000, 5096400, 503600, 5100000),
        epsg=32646,
        spec={},
        resolve=Path,
        fingerprint=lambda *a: None,
    )
    assert len(products) == 3
    assert not frames["aster_lithology"].empty
    assert not frames["aster_mineralization"].empty
    assert frames["geological_mapping"].area_ha.sum() * 10000 == pytest.approx((1600 - 9) * 8100)
    assert set(frames["geological_mapping"].age) == {"Unknown"}
    assert metadata["stratigraphy"]["units"] == []
    with rasterio.open(products[0]["class_path"]) as ds:
        assert ds.read(1, masked=True).mask[10:13, 10:13].all()
