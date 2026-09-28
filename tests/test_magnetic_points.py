"""Vector additions retain new acquisition times without repeating native readings."""

from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.magnetics import acquisition, points, qaqc
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError


def test_point_clock_recovers_only_a_matching_gga_hour():
    frame = pd.DataFrame(
        {
            "Date": ["11/2/2025"] * 4,
            "Time": ["59:01.0", "3:17:00", "59:03.0", "00:00.0"],
            "GgaSentence": ["'$GNGGA", "", "'$GNGGA", "$GPGGA,000000.0,0,N"],
            "RmcSentence": [45901, None, 50003, None],
        }
    )
    result = points.timestamps(frame)
    assert result.iloc[0] == pd.Timestamp("2025-11-02T04:59:01Z")
    assert result.iloc[1] == pd.Timestamp("2025-11-02T03:17:00Z")
    assert pd.isna(result.iloc[2])
    assert result.iloc[3] == pd.Timestamp("2025-11-02T00:00:00Z")


def test_point_duplicates_require_the_acquisition_and_the_reading():
    native = pd.DataFrame(
        {
            "Date": ["2025/11/02"],
            "Counter": [1000],
            "Mag": [58000.0],
            "Latitude": [46.0],
            "Longitude": [92.0],
        }
    )
    added = pd.concat([native] * 4, ignore_index=True)
    added.loc[0, "Latitude"] = 46.000004
    added.loc[1, "Mag"] = 58005.0
    added.loc[2, "Date"] = "2025/11/03"
    added.loc[3, "Longitude"] = 92.01
    retained, count = points.deduplicate(added, native)
    assert count == 1
    assert retained.index.tolist() == [1, 2, 3]


def _point_file(tmp_path, *, missing_time=False):
    from pyproj import Transformer

    n = 200
    lon, lat = Transformer.from_crs(32646, 4326, always_xy=True).transform(
        np.full(n, 450000), 5100000 + np.arange(n) * 5
    )
    frame = gpd.GeoDataFrame(
        pd.DataFrame(
            {
                "Counter": np.arange(n) * 1000,
                "Date": ["11/2/2025"] * n,
                "Time": pd.date_range("2025-11-02T04:00:00Z", periods=n, freq="s").strftime(
                    "%H:%M:%S"
                ),
                "Mag": 58000 + np.sin(np.arange(n) / 20),
                "MagValid": np.ones(n, dtype=int),
                "Track": np.zeros(n),
                "Altitude": np.full(n, 1100.0),
                "SpeedOverG": np.full(n, 9.7),
            }
        ),
        geometry=gpd.points_from_xy(lon, lat),
        crs=4326,
    )  # ty: ignore[no-matching-overload]
    if missing_time:
        frame["Time"] = "00:00.0"
    path = tmp_path / "mag_points.shp"
    frame.to_file(path)
    return path


def test_vector_discovery_keeps_additions_beside_native_and_rejects_unresolved_time(tmp_path):
    path = _point_file(tmp_path, missing_time=True)
    native = tmp_path / "flight.magdata"
    native.write_bytes(b"native archive")
    inputs = acquisition.discover_campaign(tmp_path)
    assert inputs.point_survey == (path,) and inputs.survey == (native,)
    assert path in inputs.consumed
    with pytest.raises(MagneticCampaignError, match="timestamps cannot be resolved"):
        points.load_frames([path], {}, {path: path.stem})


def test_point_only_campaign_detects_lines_at_the_actual_sampling_rate(tmp_path):
    path = _point_file(tmp_path)
    inputs = acquisition.discover_campaign(tmp_path)
    boundary = gpd.GeoDataFrame(
        pd.DataFrame({"geometry": [box(449900, 5099900, 450100, 5101100)]}), crs=32646
    )  # ty: ignore[no-matching-overload]
    settings = CampaignSettings(
        target_epsg=32646,
        production_speed_max_knots=20,
        line_min_duration_s=45,
        line_min_length_m=500,
    )
    observations, lines, _, _, _, _, metrics = qaqc.prepare_survey(
        inputs, (), boundary=boundary, dem_path=None, settings=settings
    )
    assert len(observations) == 200 and len(lines) == 1
    assert set(observations.sampling_rate_hz) == {1.0}
    assert not observations.source_file.str.contains("magdata").any()
    assert metrics["point_survey_new_rows"] == 200
    digest, components = points.fingerprint(path)
    assert len(digest) == 64 and {Path(c["name"]).suffix for c in components} >= {
        ".dbf",
        ".shp",
        ".prj",
    }


@pytest.mark.parametrize("internal_repeats", [0, 3])
def test_a_point_re_export_is_cited_without_new_rows_or_a_false_gap(tmp_path, internal_repeats):
    """The same survey saved again as a GeoPackage adds nothing and must not read as a failed flight."""

    import json

    from mining_pipeline.engine.workflows import magnetics as workflow

    path = _point_file(tmp_path)
    if internal_repeats:
        frame = gpd.read_file(path)
        pd.concat([frame, frame.iloc[:internal_repeats]], ignore_index=True).to_file(path)
    copy = tmp_path / "zz_field_points.gpkg"  # sorts after the shapefile, so it is the repeat
    gpd.read_file(path).rename(columns={"SpeedOverG": "SpeedOverGround"}).to_file(
        copy, layer="Geophysics_Measurement_Points", driver="GPKG"
    )
    inputs = acquisition.discover_campaign(tmp_path)
    assert inputs.point_survey == (path, copy)
    boundary = gpd.GeoDataFrame(
        pd.DataFrame({"geometry": [box(449900, 5099900, 450100, 5101100)]}), crs=32646
    )  # ty: ignore[no-matching-overload]
    settings = CampaignSettings(
        target_epsg=32646,
        production_speed_max_knots=20,
        line_min_duration_s=45,
        line_min_length_m=500,
    )
    observations, lines, _, _, _, _, metrics = qaqc.prepare_survey(
        inputs, (), boundary=boundary, dem_path=None, settings=settings
    )
    records = json.loads(metrics["point_survey_sources"])
    assert len(observations) == 200 and metrics["point_survey_new_rows"] == 200
    assert [r["new_rows"] for r in records] == [200, 0]
    assert records[1]["native_duplicates"] == 200 + internal_repeats
    assert workflow._re_exports(inputs, records) == [copy.stem]
    rows = {
        r["source_file"]: r
        for r in workflow._provenance(inputs, (), lines, observations, None, point_records=records)
    }
    assert rows[path.name]["processing_disposition"] == "RETAINED_FOR_INTERPRETATION"
    assert rows[path.name]["new_rows"] == 200 and rows[path.name]["production_lines"] == 1
    assert rows[path.name]["rows_repeating_earlier_inputs"] == 0
    assert rows[path.name].get("within_file_duplicate_rows", 0) == internal_repeats
    assert rows[copy.name]["processing_disposition"] == "DUPLICATE_RE_EXPORT_NO_NEW_ROWS"
    assert (
        rows[copy.name]["new_rows"] == 0
        and rows[copy.name]["rows_repeating_earlier_inputs"] == 200 + internal_repeats
    )


def test_coverage_audit_includes_vector_attributes(tmp_path):
    from mining_pipeline.core.magnetics.coverage import audit_sources

    path = _point_file(tmp_path)
    manifest = {"sources": [{"sha256": points.fingerprint(path)[0], "source_file": path.name}]}
    audit = audit_sources(tmp_path, manifest)
    assert audit.loc[audit.role == "point_survey", "represented_by_hash"].all()
    assert audit.loc[audit.role == "point_survey", "required"].all()
    frame = gpd.read_file(path)
    frame.loc[0, "Mag"] += 1
    frame.to_file(path)
    with pytest.raises(ValueError, match="Campaign is stale"):
        audit_sources(tmp_path, manifest)
