"""Current IP results must match the survey membership and survive failed reruns."""

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString

from mining_pipeline.core.ip import workflow
from mining_pipeline.core.ip.contracts import LineInversion
from mining_pipeline.core.ip.survey import IpLineSupport, inversion_coverage


def _support(tmp_path, ids):
    rows, stations = [], []
    for index, line_id in enumerate(ids):
        raw = tmp_path / f"{line_id}.bin"
        raw.write_bytes(b"receiver")
        east, north = 600000.0, 5400000.0 + index * 100
        rows.append(
            {
                "line_id": line_id,
                "source_file": str(raw),
                "electrode_spacing_m": 50,
                "geometry": LineString([(east, north), (east + 100, north)]),
            }
        )
        for station in (0, 50, 100):
            stations.append(
                {
                    "line_id": line_id,
                    "station_m": station,
                    "easting": east + station,
                    "northing": north,
                    "elevation_m": 1000.0,
                }
            )
    frame = pd.DataFrame(stations)
    return IpLineSupport(
        gpd.GeoDataFrame(rows, crs=32649),  # ty: ignore[no-matching-overload]
        gpd.GeoDataFrame(
            frame, geometry=gpd.points_from_xy(frame.easting, frame.northing), crs=32649
        ),  # ty: ignore[no-matching-overload]
        gpd.GeoDataFrame(),
    )


@pytest.fixture
def writer_stub(monkeypatch):
    def solve(readings, topo, *, line_id, **kwargs):
        return LineInversion(
            line_id,
            "pole-pole",
            pd.DataFrame({"pseudo_x_m": [25.0]}),
            pd.DataFrame(
                {
                    "along_m": [25.0],
                    "depth_m": [10.0],
                    "elevation_m": [990.0],
                    "cell_m": [10.0],
                    "resistivity_ohm_m": [100.0],
                    "chargeability_mv_v": [5.0],
                }
            ),
            pd.DataFrame(),
            {
                "line_id": line_id,
                "array": "pole-pole",
                "readings": 1,
                "dc": {"normalised_rms": 1.0, "status": "FIT"},
                "ip": {"normalised_rms": 1.0, "status": "FIT"},
                "mesh": {"depth_m": 100},
                "depth_of_investigation": {"constrained_fraction_of_core": 0.5},
                "chargeable_zones": {"threshold_mv_v": 8},
            },
            qc_readings=pd.DataFrame({"use_dc": [True]}),
        )

    monkeypatch.setattr(
        workflow,
        "read_elrec_bin",
        lambda path: ({}, pd.DataFrame({"x_a": [0, 100], "z_a": [1000, 1000]})),
    )
    monkeypatch.setattr(workflow, "invert_line", solve)
    return solve


def _write(support, output):
    return workflow.invert_delivered_lines(support, output, data_prefix="Test", target_epsg=32649)


def test_reduced_rerun_does_not_load_removed_lines(tmp_path, writer_stub):
    output = tmp_path / "output"
    _write(_support(tmp_path, ["A", "B"]), output)
    _write(_support(tmp_path, ["A"]), output)
    loaded = workflow.load_ip_inversion(output, "Test")
    assert loaded is not None
    assert [item.line_id for item in loaded.lines] == ["A"]
    assert inversion_coverage(output, "Test")[0] == frozenset({"A"})
    assert not any("_B_" in path.name for path in loaded.outputs)


def test_failed_rerun_preserves_previous_complete_results(tmp_path, writer_stub, monkeypatch):
    output = tmp_path / "output"
    _write(_support(tmp_path, ["A", "B"]), output)

    def fail(readings, topo, *, line_id, **kwargs):
        if line_id == "B":
            raise ValueError("solver failed")
        result = writer_stub(readings, topo, line_id=line_id, **kwargs)
        result.cells["depth_m"] = 99.0
        return result

    monkeypatch.setattr(workflow, "invert_line", fail)
    with pytest.raises(ValueError, match="solver failed"):
        _write(_support(tmp_path, ["A", "B"]), output)
    loaded = workflow.load_ip_inversion(output, "Test")
    assert loaded is not None
    assert [item.line_id for item in loaded.lines] == ["A", "B"]
    assert loaded.lines[0].cells["depth_m"].tolist() == [10.0]


def test_undeclared_station_coordinates_are_rejected(tmp_path):
    from mining_pipeline.core.ip.survey import IpLineDelivery, read_stations

    path = tmp_path / "stations.xlsx"
    pd.DataFrame(
        {"Station": [0, 50], "X": [113.5, 113.6], "Y": [49.2, 49.2], "Z": [1000, 1000]}
    ).to_excel(path, index=False)
    delivery = IpLineDelivery("A", tmp_path, None, path, None, None)
    with pytest.raises(ValueError, match="CRS"):
        read_stations(delivery, epsg=32649)


def test_station_coordinates_transform_explicit_source_crs(tmp_path):
    from pyproj import Transformer

    from mining_pipeline.core.ip.survey import IpLineDelivery, read_stations

    path = tmp_path / "stations.xlsx"
    pd.DataFrame(
        {"Station": [0, 50], "X": [113.5, 113.6], "Y": [49.2, 49.2], "Z": [1000, 1000]}
    ).to_excel(path, index=False)
    delivery = IpLineDelivery("A", tmp_path, None, path, None, None)
    result = read_stations(delivery, epsg=32649, source_crs=4326)
    east, north = Transformer.from_crs(4326, 32649, always_xy=True).transform(
        [113.5, 113.6], [49.2, 49.2]
    )
    np.testing.assert_allclose(result.easting, east)
    np.testing.assert_allclose(result.northing, north)
    assert result.crs.to_epsg() == 32649


def test_collection_detects_changed_product(tmp_path, writer_stub):
    output = tmp_path / "output"
    result = _write(_support(tmp_path, ["A"]), output)
    model = next(path for path in result.outputs if path.name.endswith("_Model_v01.parquet"))
    frame = pd.read_parquet(model)
    frame["depth_m"] = 1234.0
    frame.to_parquet(model, index=False)
    with pytest.raises(ValueError, match="member changed"):
        workflow.load_ip_inversion(output, "Test")


def test_legacy_geopackage_membership_excludes_orphan_line_files(tmp_path, writer_stub):
    import shutil

    output = tmp_path / "output"
    result = _write(_support(tmp_path, ["A", "B"]), output)
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    for path in result.outputs:
        if path.name != "IP_Collection.json":
            shutil.copy2(path, legacy / path.name)
    lines = gpd.read_file(result.geopackage, layer="ip_inversion_line")
    gpd.GeoDataFrame(lines[lines.line_id == "A"]).to_file(
        legacy / result.geopackage.name, layer="ip_inversion_line", driver="GPKG"
    )
    loaded = workflow.load_ip_inversion(legacy, "Test")
    assert loaded is not None
    assert [line.line_id for line in loaded.lines] == ["A"]

    import json

    from mining_pipeline.core.ip.campaign import write_run_inventory

    inventory = json.loads(write_run_inventory(legacy, "Test").read_text())
    assert any("_A_Model_" in name for name in inventory["products"])
    assert not any("_B_" in name for name in inventory["products"])


def test_same_output_cannot_replace_another_campaign(tmp_path, writer_stub):
    output = tmp_path / "output"
    _write(_support(tmp_path, ["A"]), output)
    with pytest.raises(ValueError, match="identity"):
        workflow.invert_delivered_lines(
            _support(tmp_path, ["B"]), output, data_prefix="Other", target_epsg=32649
        )
    loaded = workflow.load_ip_inversion(output, "Test")
    assert loaded is not None
    assert [line.line_id for line in loaded.lines] == ["A"]


@pytest.fixture
def volume_stub(monkeypatch):
    from mining_pipeline.core.ip import inversion_3d
    from mining_pipeline.core.ip.contracts import Ip3DResult

    def write(support, directory, *, data_prefix, settings, **kwargs):
        scope = directory / "inversion" / "IP_3D"
        scope.mkdir(parents=True)
        model = scope / "IP_3D_Chargeability_Model_v01.vtu"
        metadata = scope / "IP_3D_Inversion_Metadata_v01.json"
        model.write_bytes(b"model")
        metadata.write_text('{"lines":[{"line_id":"A"}]}')
        data = directory / f"{data_prefix}_Phase11_IP_Inversion_3D_Data_v01.parquet"
        package = directory / f"{data_prefix}_Phase11_IP_Inversion_3D_v01.gpkg"
        qc = directory / f"{data_prefix}_Phase11_IP_Inversion_3D_QC_v01.parquet"
        for path in (data, package, qc):
            path.write_bytes(b"complete")
        slices = []
        quantities = ["Chargeability"] + (["Chargeability_Sparse"] if settings.sparse_ip else [])
        for quantity in quantities:
            for depth in settings.slice_depths_m:
                path = scope / f"IP_3D_{quantity}_Depth_{int(depth):03d}m_v01.tif"
                path.write_bytes(b"slice")
                slices.append(path)
        return Ip3DResult(
            scope,
            model,
            metadata,
            package,
            data,
            (),
            tuple(slices),
            ("A",),
            1,
            1,
            1,
            1,
            1,
            8,
            qc=qc,
        )

    monkeypatch.setattr(inversion_3d, "_invert_lines_3d", write)
    return write


def test_volume_rerun_removes_old_depth_and_sparse_membership(tmp_path, volume_stub):
    from mining_pipeline.core.ip.contracts import Settings3D
    from mining_pipeline.core.ip.inversion_3d import invert_lines_3d
    from mining_pipeline.core.ip.storage import verify_collection

    output = tmp_path / "output"
    from typing import Any

    common: dict[str, Any] = {
        "data_prefix": "Test",
        "target_epsg": 32649,
        "terrain_of": lambda e, n: np.zeros_like(e),
    }
    invert_lines_3d(
        None, output, settings=Settings3D(sparse_ip=True, slice_depths_m=(25, 50)), **common
    )
    current = invert_lines_3d(
        None, output, settings=Settings3D(sparse_ip=False, slice_depths_m=(25,)), **common
    )
    assert current is not None
    names = set(verify_collection(current.scope_dir)["files"])
    assert not any("Sparse" in name or "050m" in name for name in names)
    assert "IP_3D_Chargeability_Depth_025m_v01.tif" in names
    assert all(path.is_file() for path in current.outputs)
    assert current.geopackage.parent == current.scope_dir


def test_failed_volume_rerun_preserves_previous_inventory(tmp_path, volume_stub, monkeypatch):
    from mining_pipeline.core.ip import inversion_3d
    from mining_pipeline.core.ip.storage import verify_collection

    output = tmp_path / "output"
    from typing import Any

    common: dict[str, Any] = {
        "data_prefix": "Test",
        "target_epsg": 32649,
        "terrain_of": lambda e, n: np.zeros_like(e),
    }
    current = inversion_3d.invert_lines_3d(None, output, **common)
    assert current is not None
    before = verify_collection(current.scope_dir)

    def fail(*args, **kwargs):
        volume_stub(*args, **kwargs)
        raise ValueError("slice write failed")

    monkeypatch.setattr(inversion_3d, "_invert_lines_3d", fail)
    with pytest.raises(ValueError, match="slice write failed"):
        inversion_3d.invert_lines_3d(None, output, **common)
    assert verify_collection(current.scope_dir) == before


def test_station_shapefile_without_crs_requires_declaration(tmp_path):
    from shapely.geometry import Point

    from mining_pipeline.core.ip.survey import IpLineDelivery, read_stations

    path = tmp_path / "stations.shp"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"Station": [0, 50], "Z": [1000, 1000]}, geometry=[Point(113.5, 49.2), Point(113.6, 49.2)]
    ).to_file(path)
    delivery = IpLineDelivery("A", tmp_path, None, path, None, None)
    with pytest.raises(ValueError, match="CRS"):
        read_stations(delivery, epsg=32649)
    located = read_stations(delivery, epsg=32649, source_crs=4326)
    assert located.easting.min() > 500000


def test_station_units_and_invalid_northing(tmp_path):
    from mining_pipeline.core.ip.survey import IpLineDelivery, read_stations

    path = tmp_path / "stations.xlsx"
    frame = pd.DataFrame(
        {"Station": [0, 50], "X": [600000, 600050], "Y": [5400000, 5400000], "Z": [1000, 1000]}
    )
    frame.to_excel(path, index=False)
    delivery = IpLineDelivery("A", tmp_path, None, path, None, None)
    located = read_stations(
        delivery, epsg=32649, source_crs=32649, elevation_unit="ft", vertical_datum="survey-local"
    )
    np.testing.assert_allclose(located.elevation_m, [304.8, 304.8])
    assert set(located.vertical_datum) == {"survey-local"}
    frame["Y"] = frame["Y"].astype(float)
    frame.loc[1, "Y"] = float("inf")
    frame.to_excel(path, index=False)
    with pytest.raises(ValueError, match="nonfinite"):
        read_stations(delivery, epsg=32649, source_crs=32649)


def test_campaign_identity_checked_after_competing_publication(tmp_path, monkeypatch):
    from mining_pipeline.core.ip import storage

    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "a.dat").write_bytes(b"first campaign")
    (second / "b.dat").write_bytes(b"competing campaign")
    output = tmp_path / "output"
    original_install = storage.install_directory
    injected = False

    def competing_install(stage, destination, verify, **kwargs):
        nonlocal injected
        if not injected:
            injected = True
            storage.publish_collection(second, output, "Other", "2D", ["B"])
        return original_install(stage, destination, verify, **kwargs)

    monkeypatch.setattr(storage, "install_directory", competing_install)
    with pytest.raises(ValueError, match="identity"):
        storage.publish_collection(first, output, "Test", "2D", ["A"])
    current = storage.verify_collection(output / "inversion" / "IP_2D")
    assert current["prefix"] == "Other"
    assert set(current["files"]) == {"b.dat"}


@pytest.mark.parametrize("ids", [["A-B", "A_B"], ["ZN L1", "ZN-L1"], ["--", "B"]])
def test_line_ids_that_share_a_file_token_are_refused_before_any_write(tmp_path, writer_stub, ids):
    """Two acquisitions must never share products; one with no usable token has no file name."""

    output = tmp_path / "output"
    with pytest.raises(ValueError, match="collide in output filenames"):
        _write(_support(tmp_path, ids), output)
    assert not output.exists() or not any(output.rglob("*_Metadata_v01.json"))


def test_a_line_id_with_spaces_round_trips_through_the_loader(tmp_path, writer_stub):
    output = tmp_path / "output"
    _write(_support(tmp_path, ["ZN L9", "ZN-L8"]), output)
    loaded = workflow.load_ip_inversion(output, "Test")
    assert loaded is not None
    assert sorted(item.line_id for item in loaded.lines) == ["ZN L9", "ZN-L8"]
