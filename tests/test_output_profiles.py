"""Essential products retain scientific values without duplicate presentation work."""

import zipfile
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import LineString, box

from mining_pipeline.core.magnetics.contracts import CampaignSettings, CampaignStatus
from mining_pipeline.products import magnetic_inversion, magnetic_maps, magnetics
from tests.helpers.rasters import write_raster


def project_sources(path):
    with zipfile.ZipFile(path) as archive:
        root = ET.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )
    return [item.findtext("datasource") for item in root.findall("projectlayers/maplayer")]


def test_essential_models_skip_display_exports_and_preserve_support(tmp_path, monkeypatch):
    from mining_pipeline.core.magnetics import bodies

    def forbidden(*args, **kwargs):
        pytest.fail("optional depth/voxel export ran in Essentials")

    monkeypatch.setattr(magnetic_inversion, "_write_depth_slices", forbidden)
    monkeypatch.setattr(magnetic_inversion, "_write_voxel_geopackage", forbidden)
    captured = {}

    def extract(**kwargs):
        captured.update(kwargs)
        return (tmp_path / "body.ply",)

    monkeypatch.setattr(bodies, "write_scope_bodies", extract)
    centres = np.array([[0.0, 0.0, -10.0], [20.0, 0.0, -10.0]])
    mesh = SimpleNamespace(cell_centers=centres, h_gridded=np.full((2, 3), 20.0))
    scalar = np.array([0.01, 0.02])
    sensitivity = np.array([0.5, 1.0])
    doi = np.array([0.1, 0.8])
    vector = np.column_stack((scalar, scalar * 0, scalar * 0))
    result = magnetic_inversion._write_qgis_products(
        mesh,
        np.ones(2, bool),
        scalar,
        sensitivity,
        vector,
        sensitivity,
        None,
        box(-10, -10, 30, 10),
        tmp_path,
        "synthetic",
        100.0,
        CampaignSettings(target_epsg=32649),
        None,
        {},
        doi_index=doi,
    )
    assert result == (tmp_path / "body.ply",)
    np.testing.assert_array_equal(captured["centres"], centres)
    np.testing.assert_array_equal(captured["quantities"]["susceptibility"], scalar)
    np.testing.assert_array_equal(captured["quantities"]["mvi_amplitude"], scalar)
    assert captured["sensitivity"]["susceptibility"] is sensitivity
    assert captured["doi_index"]["susceptibility"] is doi
    assert captured["vector_components"] is vector
    assert captured["doi_threshold"] == 0.2


def test_models_only_renders_nothing_even_in_the_technical_profile(tmp_path, monkeypatch):
    from mining_pipeline.core.magnetics import bodies

    def forbidden(*args, **kwargs):
        pytest.fail("a model rendering ran with inversion_models_only")

    for owner, name in (
        (magnetic_inversion, "_write_depth_slices"),
        (magnetic_inversion, "_write_voxel_geopackage"),
        (bodies, "write_scope_bodies"),
    ):
        monkeypatch.setattr(owner, name, forbidden)
    scalar = np.array([0.01, 0.02])
    mesh = SimpleNamespace(
        cell_centers=np.array([[0.0, 0.0, -10.0], [20.0, 0.0, -10.0]]),
        h_gridded=np.full((2, 3), 20.0),
    )
    result = magnetic_inversion._write_qgis_products(
        mesh,
        np.ones(2, bool),
        scalar,
        scalar,
        np.column_stack((scalar, scalar, scalar)),
        scalar,
        None,
        box(-10, -10, 30, 10),
        tmp_path,
        "synthetic",
        100.0,
        CampaignSettings(target_epsg=32649, output_profile="technical", inversion_models_only=True),
        None,
        {},
    )
    assert result == ()
    assert not list(tmp_path.iterdir())


def test_essential_magnetic_project_uses_original_fields_and_measured_paths(tmp_path, monkeypatch):
    import pandas as pd

    def forbidden(*args, **kwargs):
        pytest.fail("detailed cartographic variants ran in Essentials")

    monkeypatch.setattr(magnetic_maps, "write_maps", forbidden)
    package = tmp_path / "campaign.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["A"]}, geometry=[LineString([(500005, 5100005), (500005, 5100015)])], crs=32649
    ).to_file(package, layer="flight_lines")
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["A"]}, geometry=[box(500000, 5100000, 500020, 5100020)], crs=32649
    ).to_file(package, layer="survey_coverage")
    observations = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "levelled_nt": [-10.0, 10.0],
            "line_id": ["A", "A"],
            "timestamp_utc": pd.date_range("2026-09-17", periods=2, freq="s"),
        },
        geometry=gpd.points_from_xy([500005, 500005], [5100005, 5100015]),
        crs=32649,
    )
    observations.to_file(package, layer="magnetic_observations_10hz")
    rasters = []
    for kind in ("residual_tmi", "reduced_to_pole", "tilt_derivative", "upward_100m"):
        path = write_raster(
            tmp_path / f"SYN_Magnetic_{kind}_v01.tif",
            np.array([[-10.0, 0.0], [10.0, -9999.0]], dtype="float32"),
            crs=32649,
            transform=from_origin(500000, 5100020, 10, 10),
            nodata=-9999.0,
        )
        rasters.append(path)
    original = {p: p.read_bytes() for p in rasters}
    project = magnetics.write_qgis(
        tmp_path,
        "Synthetic",
        "SYN",
        32649,
        package,
        tuple(rasters),
        (),
        CampaignStatus.PROVISIONAL_NON_SCORING,
    )
    sources = project_sources(project)
    paths_index = next(
        i for i, source in enumerate(sources) if source.endswith("layername=flight_lines")
    )
    field_index = next(
        i
        for i, source in enumerate(sources)
        if source.endswith("SYN_Magnetic_residual_tmi_v01.tif")
    )
    assert paths_index < field_index, "opaque field rasters must not hide measured survey paths"
    for kind in ("residual_tmi", "reduced_to_pole", "tilt_derivative"):
        assert any(s.endswith(f"SYN_Magnetic_{kind}_v01.tif") for s in sources)
    assert not any("upward_100m" in s for s in sources)
    observed = next(s for s in sources if "airborne_observed" in s)
    with rasterio.open(tmp_path / observed) as ds:
        assert sorted(ds.read(1, masked=True).compressed()) == [-10.0, 10.0]
    assert all(p.read_bytes() == data for p, data in original.items())
    assert not list(tmp_path.rglob("*_smooth.tif"))
    assert not list(tmp_path.rglob("Detailed_Magnetic_Maps.gpkg"))


@pytest.mark.parametrize("profile", ["essentials", "technical"])
def test_aster_essentials_keep_themes_and_hide_intermediate_bands(tmp_path, monkeypatch, profile):
    from mining_pipeline.products import geological_mapping

    area = box(500000, 5100000, 500100, 5100100)
    polygon = gpd.GeoDataFrame({"class_id": [1], "tir_domain_id": [1]}, geometry=[area], crs=32646)  # ty: ignore[no-matching-overload]
    trace = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"trace_id": ["S1"]},
        geometry=[LineString([(500000, 5100000), (500100, 5100100)])],
        crs=32646,
    )
    frames = dict.fromkeys(
        (
            "aster_alteration",
            "aster_spectral_coincidence",
            "aster_tir_domains",
            "geological_mapping",
            "licence_boundary",
        ),
        polygon,
    )
    frames["aster_structure"] = trace
    band = tmp_path / "spectral" / "band01.tif"
    evidence = {
        "frames": frames,
        "rasters": [
            {
                "name": "VNIR band 1",
                "path": str(band),
                "group": "Raw bands",
                "minimum": 0,
                "maximum": 1,
            }
        ],
    }
    geological_mapping.write_delivery(
        tmp_path,
        evidence,
        boundary=polygon,
        project="Synthetic",
        epsg=32646,
        output_profile=profile,
    )
    sources = project_sources(tmp_path / "Geological_Mapping.qgz")
    for key in (
        "geological_mapping",
        "aster_tir_domains",
        "aster_alteration",
        "aster_spectral_coincidence",
        "aster_structure",
    ):
        assert any(s.endswith("layername=" + key) for s in sources)
    assert any("band01.tif" in s for s in sources) == (profile == "technical")


def test_technical_geological_mapping_styles_rasters_without_a_recorded_range(tmp_path):
    import numpy as np
    from rasterio.transform import from_origin
    from shapely.geometry import box

    from mining_pipeline.products import geological_mapping, qgis_project
    from tests.helpers.rasters import write_raster

    index = tmp_path / "spectral" / "SWIR_AlOH_Proxy.tif"
    index.parent.mkdir()
    write_raster(
        index,
        np.linspace(0.9, 1.3, 16, dtype="float32").reshape(4, 4),
        crs="EPSG:32646",
        transform=from_origin(500_000, 5_100_000, 30, 30),
    )
    polygon = gpd.GeoDataFrame(geometry=[box(500_000, 5_099_880, 500_120, 5_100_000)], crs=32646)  # ty: ignore[no-matching-overload]
    evidence = {
        "frames": {"licence_boundary": polygon},
        "rasters": [
            {"name": "SWIR AlOH proxy", "path": str(index), "group": "ASTER indices"},
            {
                "name": "ASTER VNIR QA bits",
                "path": str(index),
                "group": "ASTER quality",
                "units": "bitfield",
            },
        ],
    }

    geological_mapping.write_delivery(
        tmp_path,
        evidence,
        boundary=polygon,
        project="Synthetic",
        epsg=32646,
        output_profile="technical",
    )

    assert any(
        "SWIR_AlOH_Proxy.tif" in s for s in project_sources(tmp_path / "Geological_Mapping.qgz")
    )
    assert geological_mapping.raster_style(evidence["rasters"][1]) == qgis_project.gray_style(
        0.0, 255.0
    )


def test_invalid_output_profile_is_rejected():
    with pytest.raises(ValueError):
        CampaignSettings(target_epsg=32649, output_profile="essentails")


def test_essential_ip_slices_use_nearest_available_depth_and_keep_doi():
    from pathlib import Path

    from mining_pipeline.products.ip import _essential_depth_slices

    paths = [
        Path(f"IP_3D_{kind}_Depth_{depth:03d}m_v01.tif")
        for kind in ("Chargeability", "Resistivity", "IP_DOI", "DC_DOI")
        for depth in (50, 150, 250)
    ]
    selected = _essential_depth_slices(paths, 120)
    assert selected == {p for p in paths if "150m" in p.name}
    with pytest.raises(ValueError):
        _essential_depth_slices(paths, float("nan"))
