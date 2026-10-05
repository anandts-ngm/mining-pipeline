"""Historical drilling delivery preserves available evidence when a log is empty."""

import hashlib
import json

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import LineString, Point

from mining_pipeline.core.spatial.vector_io import write_attribute_table
from mining_pipeline.engine.workflows.drilling_3d import write_drilling_3d


@pytest.mark.parametrize("empty_layer", ["historical_lithology", "historical_sample"])
def test_empty_optional_log_preserves_other_drilling_outputs(tmp_path, empty_layer):
    source = tmp_path / "TEST_Phase11_Historical_Workings_v01.gpkg"
    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "hole_id": ["DDH-1"],
            "easting": [500000.0],
            "northing": [5100000.0],
            "elevation_m": [1000.0],
            "position_basis": ["survey"],
            "elevation_basis": ["survey"],
        },
        geometry=[Point(500000, 5100000)],
        crs=32649,
    )
    collars.to_file(source, layer="historical_collar")
    for layer in ("historical_sample", "historical_lithology"):
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {
                "hole_id": ["DDH-1"],
                "sample_id": ["S-1"],
                "from_m": [0.0],
                "to_m": [2.0],
                "cu_pct": [0.5],
            },
            geometry=[Point(500000, 5100000)],
            crs=32649,
        )
        if layer == empty_layer:
            frame = frame.iloc[:0]
        frame.to_file(source, layer=layer)
    trace = LineString([(500000, 5100000, 1000), (500000, 5100000, 998)])
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"hole_id": ["DDH-1"]}, geometry=[trace], crs=32649
    ).to_file(source, layer="historical_trace")

    result = write_drilling_3d(tmp_path, tmp_path / "delivery", data_prefix="TEST", epsg=32649)

    assert result.collars == 1
    has_samples = empty_layer == "historical_lithology"
    assert result.placed_samples == int(has_samples)
    assert result.intercepts == int(has_samples)
    populated = "drill_sample_interval_3d" if has_samples else "drill_lithology_interval_3d"
    intervals = gpd.read_file(result.geopackage, layer=populated)
    assert intervals.crs.to_epsg() == 32649
    assert intervals.hole_id.tolist() == ["DDH-1"]
    assert intervals.geometry.iloc[0].equals_exact(trace, tolerance=0)
    assert list(intervals.geometry.iloc[0].coords) == list(trace.coords)
    document = json.loads(result.document.read_text(encoding="utf8"))
    empty_geometry = "lithology_geometry" if has_samples else "sample_geometry"
    assert document[empty_geometry]["placed_intervals"] == 0
    if has_samples:
        intercepts = pd.read_csv(result.output_dir / "TEST_Historical_Drill_Intercepts.csv")
        copper = intercepts.loc[intercepts.element.eq("cu_pct")].iloc[0]
        assert copper.unit == "%"
        assert (copper.from_m, copper.to_m, copper.length_m, copper.grade) == (0, 2, 2, 0.5)


def _historical_source(directory, *, located=True):
    source = directory / "TEST_Phase11_Historical_Workings_v01.gpkg"
    if located:
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {
                "hole_id": ["001"],
                "easting": [500000.0],
                "northing": [5400000.0],
                "elevation_m": [900.0],
                "position_basis": ["survey"],
                "elevation_basis": ["survey"],
            },
            geometry=[Point(500000, 5400000)],
            crs=32649,
        ).to_file(source, layer="historical_collar")
    intervals = pd.DataFrame(
        {
            "hole_id": ["001"],
            "from_m": [0.0],
            "to_m": [2.0],
            "cu_pct": [0.5],
            "sample_id": ["S-001"],
            "source_row": [3],
            "source_file": ["register.xlsx"],
            "description": ["andesite"],
            "method": ["source spectral analysis"],
        }
    )
    for layer in ("historical_sample", "historical_lithology"):
        write_attribute_table(intervals, source, layer)
    write_attribute_table(
        pd.DataFrame(
            {
                "hole_id": ["001"],
                "original_hole_id": ["001"],
                "total_depth_m": [20.0],
                "source_file": ["register.xlsx"],
            }
        ),
        source,
        "historical_hole",
    )
    source.with_suffix(".json").write_text(
        json.dumps({"sources": [], "notes": ["OLD metadata"]}), encoding="utf8"
    )
    return source


def _published_hashes(directory):
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in directory.iterdir()
        if path.is_file()
    }


def test_all_unlocated_historical_delivery_retains_register_and_interval_values(tmp_path):
    _historical_source(tmp_path, located=False)
    result = write_drilling_3d(tmp_path, tmp_path / "delivery", data_prefix="TEST", epsg=32649)
    assert result.collars == result.placed_samples == 0
    assert result.unplaced_samples == result.intercepts == 1
    for suffix in ("Samples", "Lithology"):
        records = pd.read_csv(
            result.output_dir / f"TEST_Unplaced_Drill_{suffix}.csv", dtype={"hole_id": str}
        )
        assert records.hole_id.tolist() == ["001"]
        assert records.cu_pct.tolist() == [0.5]
        assert records.source_row.tolist() == [3]
        assert records.method.tolist() == ["source spectral analysis"]
        assert records.description.tolist() == ["andesite"]
        assert records[["from_m", "to_m"]].values.tolist() == [[0, 2]]
    holes = gpd.read_file(result.geopackage, layer="drill_hole_register")
    assert holes.original_hole_id.tolist() == ["001"]
    assert holes.total_depth_m.tolist() == [20]
    assert gpd.read_file(result.geopackage, layer="drill_collar").empty
    assert gpd.read_file(result.geopackage, layer="drill_sample_interval_3d").empty
    document = json.loads(result.document.read_text(encoding="utf8"))
    assert document["sample_geometry"]["unplaced_holes"] == ["001"]
    assert any("collar" in gap.lower() for gap in document["source_gaps"])


@pytest.mark.parametrize("manifest_change", ["replace", "remove", "appear"])
def test_historical_manifest_change_rejects_before_publishing_and_preserves_previous_delivery(
    tmp_path, monkeypatch, manifest_change
):
    from mining_pipeline.engine.workflows import drilling_3d

    source = _historical_source(tmp_path)
    manifest = source.with_suffix(".json")
    if manifest_change == "appear":
        manifest.unlink()
    output = tmp_path / "delivery"
    write_drilling_3d(tmp_path, output, data_prefix="TEST", epsg=32649)
    previous = _published_hashes(output)
    original = drilling_3d.drillholes.metal_summary

    def change_manifest(*args, **kwargs):
        summary = original(*args, **kwargs)
        if manifest_change == "remove":
            manifest.unlink(missing_ok=True)
        else:
            manifest.write_text(
                json.dumps({"sources": [], "notes": ["NEW metadata"]}), encoding="utf8"
            )
        return summary

    monkeypatch.setattr(drilling_3d.drillholes, "metal_summary", change_manifest)
    with pytest.raises(ValueError, match="manifest.*changed"):
        write_drilling_3d(tmp_path, output, data_prefix="TEST", epsg=32649)
    assert _published_hashes(output) == previous


def test_failed_drilling_candidate_preserves_previous_delivery(tmp_path, monkeypatch):
    _historical_source(tmp_path)
    output = tmp_path / "delivery"
    write_drilling_3d(tmp_path, output, data_prefix="TEST", epsg=32649)
    previous = _published_hashes(output)

    def fail_write(*args, **kwargs):
        raise OSError("injected candidate write failure")

    monkeypatch.setattr(gpd.GeoDataFrame, "to_file", fail_write)
    with pytest.raises(OSError, match="candidate write failure"):
        write_drilling_3d(tmp_path, output, data_prefix="TEST", epsg=32649)
    assert _published_hashes(output) == previous


def test_manifest_change_during_install_rolls_back_verified_previous_delivery(
    tmp_path, monkeypatch
):
    from mining_pipeline.engine.workflows import drilling_3d

    source = _historical_source(tmp_path)
    output = tmp_path / "delivery"
    write_drilling_3d(tmp_path, output, data_prefix="TEST", epsg=32649)
    unrelated = output / "field_note.txt"
    unrelated.write_text("Retain recorded observation", encoding="utf8")
    previous = _published_hashes(output)
    original = drilling_3d.install_directory

    def install_with_source_change(staging, destination, verify, **kwargs):
        def check(root):
            if root == destination:
                source.with_suffix(".json").write_text(
                    json.dumps({"sources": [], "notes": ["NEW metadata"]}), encoding="utf8"
                )
            verify(root)

        return original(staging, destination, check, **kwargs)

    monkeypatch.setattr(drilling_3d, "install_directory", install_with_source_change)
    with pytest.raises(ValueError, match="manifest.*changed"):
        write_drilling_3d(tmp_path, output, data_prefix="TEST", epsg=32649)
    assert _published_hashes(output) == previous


def test_unchanged_historical_manifest_hash_binds_retained_metadata_bytes(tmp_path):
    source = _historical_source(tmp_path)
    original_bytes = source.with_suffix(".json").read_bytes()
    result = write_drilling_3d(tmp_path, tmp_path / "delivery", data_prefix="TEST", epsg=32649)
    document = json.loads(result.document.read_text(encoding="utf8"))
    assert document["source_manifest_sha256"] == hashlib.sha256(original_bytes).hexdigest()
    assert document["inherited_source_gaps"] == ["OLD metadata"]
