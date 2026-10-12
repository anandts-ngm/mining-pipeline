from __future__ import annotations

import hashlib
from pathlib import Path

import geopandas as gpd
import pandas as pd
from PIL import Image
from pyproj import CRS
from shapely.geometry import Point

from mining_pipeline.core.datasets.files import dataset_files
from mining_pipeline.core.ip import survey as ip_survey
from mining_pipeline.core.magnetics import acquisition, constraints
from mining_pipeline.engine.input_discovery import phase_input_candidates
from mining_pipeline.engine.input_snapshot import InputHashCache, InputStatus, build_input_snapshot
from mining_pipeline.phases.phase11_followup import Phase11Followup


def _configured(config, roots, ip_roots=None):
    return config.model_copy(
        update={
            "paths": config.paths.model_copy(
                update={"phase11_magnetic_source": roots, "phase11_ip_source": ip_roots}
            )
        }
    )


def _candidates(config, register):
    return phase_input_candidates(config, register, Phase11Followup(), raw_index={}, dry_run=False)


def _snapshot(config, register, cache):
    return build_input_snapshot("11", _candidates(config, register), cache=cache)


def _entry_path(entry):
    return Path(entry.resolved_path.removeprefix("\\\\?\\"))


def _write_ip(folder):
    folder.mkdir(parents=True)
    stations = folder / "Literal-L1_point.xlsx"
    pd.DataFrame(
        {
            "Station": [0, 100, 200],
            "X": [600000, 600100, 600200],
            "Y": [5000000, 5000000, 5000000],
            "Z": [1000, 1000, 1000],
        }
    ).to_excel(stations, index=False)
    readings = folder / "Literal-L1_data.xlsx"
    pd.DataFrame(
        {"X": [50, 150], "Y": [990, 990], "Resistivity": [100, 200], "I.P.": [5, 10]}
    ).to_excel(readings, index=False)
    topo = folder / "Literal-L1_topo.txt"
    topo.write_text("Station,X,Y,Z\n0,600000,5000000,1000\n", encoding="utf8")
    raw = folder / "Literal-L1.bin"
    raw.write_bytes(b"\x02\x00\x00\x80\x08 Elrec Pro \x00at 9/6/2026 8:49:51 PM\x00" + bytes(64))
    picture = folder / "Literal-L1_res2d.png"
    Image.new("RGB", (2, 2), (100, 20, 30)).save(picture)
    return stations, readings, topo, raw, picture


def test_every_magnetic_root_is_snapshotted_and_changed_second_root_invalidates_identity(project):
    config, register, temporary = project
    roots = [temporary / "first", temporary / "second"]
    paths = []
    for root, content in zip(roots, (b"literal-first", b"literal-second"), strict=True):
        root.mkdir()
        path = root / "Acquisition.magdata"
        path.write_bytes(content)
        paths.append(path)
    assert set(acquisition.discover_campaign(roots).consumed) == set(paths)
    configured = _configured(config, roots)
    with InputHashCache(temporary / "hashes.sqlite3") as cache:
        initial = _snapshot(configured, register, cache)
        resolved = {_entry_path(entry): entry for entry in initial.entries if entry.resolved_path}
        for path, content in zip(paths, (b"literal-first", b"literal-second"), strict=True):
            assert resolved[path].status is InputStatus.CONSUMED
            assert resolved[path].sha256 == hashlib.sha256(content).hexdigest()
        assert (
            resolved[config.register_path].sha256
            == hashlib.sha256(config.register_path.read_bytes()).hexdigest()
        )
        paths[1].write_bytes(b"literal-second-changed")
        changed = _snapshot(configured, register, cache)
    assert changed.snapshot_sha256 != initial.snapshot_sha256


def test_separate_ip_sources_bound_actual_georeferenced_support_and_snapshot_identity(project):
    config, register, temporary = project
    magnetic = temporary / "magnetic"
    magnetic.mkdir()
    (magnetic / "acquisition.magdata").write_bytes(b"native")
    ip_root = temporary / "ip"
    sources = _write_ip(ip_root)
    configured = _configured(config, [magnetic], [ip_root])
    delivered = ip_survey.build_ip_line_support(
        [ip_root],
        temporary / "before",
        data_prefix="Literal",
        target_epsg=32649,
        station_source_crs=32649,
    )
    assert delivered is not None and set(delivered.source_files) == set(sources)
    assert delivered.stations.geometry.x.tolist() == [600000, 600100, 600200]
    with InputHashCache(temporary / "hashes.sqlite3") as cache:
        before = _snapshot(configured, register, cache)
        entries = {_entry_path(item): item for item in before.entries if item.resolved_path}
        assert set(sources) <= entries.keys()
        assert all(entries[path].status is InputStatus.CONSUMED for path in sources)
        table = pd.read_excel(sources[0])
        table["X"] += 2000
        table.to_excel(sources[0], index=False)
        after = _snapshot(configured, register, cache)
    moved = ip_survey.build_ip_line_support(
        [ip_root],
        temporary / "after",
        data_prefix="Literal",
        target_epsg=32649,
        station_source_crs=32649,
    )
    assert moved is not None and moved.stations.geometry.x.tolist() == [602000, 602100, 602200]
    assert before.snapshot_sha256 != after.snapshot_sha256


def test_consumed_point_components_reports_and_constraints_are_bound(project):
    config, register, temporary = project
    source = temporary / "source"
    source.mkdir()
    native = source / "acquisition.magdata"
    native.write_bytes(b"native")
    points = source / "survey_points.shp"
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"Mag": [50000.0]}, geometry=[Point(600000, 5000000)], crs=32649
    )
    frame.to_file(points)
    report = source / "magnetic_qaqc_report.pdf"
    report.write_bytes(b"literal report identity; discovery does not parse report contents")
    constraint = source / "susceptibility.xlsx"
    pd.DataFrame(
        {"easting": [600000], "northing": [5000000], "susceptibility_si": [0.01]}
    ).to_excel(constraint, index=False)
    campaign = acquisition.discover_campaign(source)
    assert points in campaign.point_survey and report in campaign.reports
    assert constraints.discover_constraints(source) == (constraint,)
    expected = {native, *dataset_files(points), report, constraint}
    configured = _configured(config, [source])
    with InputHashCache(temporary / "hashes.sqlite3") as cache:
        initial = _snapshot(configured, register, cache)
        entries = {_entry_path(item): item for item in initial.entries if item.resolved_path}
        assert expected <= entries.keys()
        assert all(entries[path].status is InputStatus.CONSUMED for path in expected)
        points.with_suffix(".prj").write_text(
            CRS.from_epsg(32648).to_wkt(version="WKT1_ESRI"), encoding="utf8"
        )
        changed = _snapshot(configured, register, cache)
    assert initial.snapshot_sha256 != changed.snapshot_sha256


def test_registered_boundary_dem_and_context_are_selected_without_unrelated_raw_inputs(raw_archive):
    config, register, raw_root = raw_archive
    source = raw_root.parent / "magnetic"
    source.mkdir()
    (source / "acquisition.magdata").write_bytes(b"native")
    configured = _configured(config, [source])
    configured = configured.model_copy(
        update={"paths": configured.paths.model_copy(update={"raw_archive": raw_root})}
    )
    candidates = _candidates(configured, register)
    consumed = {
        item.path for item in candidates if item.path and item.status is InputStatus.CONSUMED
    }
    boundary = next(record for record in register if record.no == config.boundary.input_no)
    dem = next(
        record
        for record in register
        if "alos" in record.filename.casefold()
        and "dem" in record.filename.casefold()
        and record.filename.casefold().endswith((".tif", ".tiff"))
    )
    assert raw_root / boundary.evidence_group / boundary.filename in consumed
    assert raw_root / dem.evidence_group / dem.filename in consumed
    context_dem = next(record for record in register if record.processing_role == "dem-elevation")
    assert raw_root / context_dem.evidence_group / context_dem.filename in consumed
    unrelated = next(record for record in register if record.file_type == "image_scan")
    assert raw_root / unrelated.evidence_group / unrelated.filename not in consumed


def test_missing_later_magnetic_and_separate_ip_roots_have_explicit_dispositions(project):
    config, register, temporary = project
    first = temporary / "first"
    first.mkdir()
    (first / "native.magdata").write_bytes(b"native")
    missing_magnetic = temporary / "missing-magnetic"
    missing_ip = temporary / "missing-ip"
    configured = _configured(config, [first, missing_magnetic], [missing_ip])
    candidates = _candidates(configured, register)
    missing = {
        Path(item.configured_path) for item in candidates if item.status is InputStatus.MISSING
    }
    assert {missing_magnetic, missing_ip} <= missing
