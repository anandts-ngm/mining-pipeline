"""Trenches logged as QField wall panels enter the structural source like the trench tables."""

import hashlib
import shutil
import sqlite3

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.hole_evidence import HoleEvidence
from mining_pipeline.core.drilling.structure_zones import crush_zones
from mining_pipeline.core.drilling.trench_panels import (
    fit_centreline,
    panel_source_files,
    panel_trenches,
)

ORIGIN = (684000.0, 5452000.0)


def _panels(rows, path, *, trench_id="TR26-ZH-TR01", **options):
    """A wall-panel layer: ``rows`` are (panel_id, ch_from, notes, updated_at[, point])."""

    import geopandas as gpd
    from shapely.geometry import Point

    records, points = [], []
    for row in rows:
        panel_id, start, notes, updated = row[:4]
        x, y = row[4] if len(row) > 4 else (ORIGIN[0] + start + 0.5, ORIGIN[1])
        records.append(
            {
                "uuid": f"uuid-{panel_id}",
                "panel_id": panel_id,
                "trench_id": trench_id if panel_id is not None else None,
                "wall": "LW",
                "ch_from": float(start),
                "ch_to": float(start) + 1.0,
                "notes": notes,
                "created_at": "2026-10-13 10:00:00",
                "updated_at": updated,
            }
        )
        points.append(Point(x, y))
    path.parent.mkdir(parents=True, exist_ok=True)
    gpd.GeoDataFrame(records, geometry=points, crs=32649).to_file(  # ty: ignore[no-matching-overload]
        path, layer="wall_panel", driver="GPKG", **options
    )
    return path


def _spec(root, **changes):
    return {
        "path": str(root),
        "glob": "**/NU_wall_panel.gpkg",
        "layer": "wall_panel",
        "trench_ids": ["TR26-ZH-TR01"],
        "text_columns": ["notes"],
        "zones": {"CRUSH": ["хагарал", "мелонит"]},
        "depth_m": 2.0,
        "position_sd_m": 5.0,
        "maximum_residual_m": 5.0,
        **changes,
    }


def _returns(root):
    granite = "0.0-0.4м-т Шимт хөрс\n0.4-2.3м-т боржин"
    first = [(f"P{c:03d}", c, granite, "2026-10-13 12:00:00") for c in range(20)]
    # The second return edits P010 into a fault and logs P011 as mylonite; a panel saved without
    # trench id or chainage, and one whose GPS fix lies 30 m from its chainage, come with it.
    second = [
        ("P010", 10, "1.8-2.7м-т тектоник хагарал 10-12м", "2026-10-15 09:00:00"),
        ("P011", 11, "2.0-2.5м-т мелонит", "2026-10-15 09:05:00"),
        (None, 0, "хагарал", "2026-10-15 09:10:00", (ORIGIN[0] + 15.5, ORIGIN[1])),
        ("P099", 2, "хагарал", "2026-10-15 09:20:00", (ORIGIN[0] + 32.5, ORIGIN[1])),
    ]
    _panels(first, root / "20261013_TR-CH-0-20" / "data" / "NU_wall_panel.gpkg")
    _panels(second, root / "20261015_TR-CH-10-12" / "data" / "NU_wall_panel.gpkg")


def test_wall_panels_become_trench_zones_on_a_centre_line_fitted_to_their_points(tmp_path):
    _returns(tmp_path)
    trenches, records = panel_trenches(
        _spec(tmp_path), resolve=lambda value: tmp_path / value, maximum_gap_m=2.0, epsg=32649
    )
    (trench,) = trenches
    # P010's later edit replaced its first version, so it and P011 make one crushed zone.
    assert trench.log.zones[["FROM", "TO", "ZONE"]].to_numpy().tolist() == [[10.0, 12.0, "CRUSH"]]
    assert trench.log.structures.empty
    # The panel whose fix lies 30 m from its chainage is left out of the fit and the zones.
    assert records[0]["panels_off_line"] == 1 and trench.panels == 20
    assert trench.fit.azimuth_deg == pytest.approx(90.0)
    assert trench.line.coords[0] == pytest.approx(ORIGIN)
    assert trench.line.length == pytest.approx(20.0)
    assert trench.sd_m == pytest.approx(5.0)


def test_a_centre_line_is_fitted_with_chainage_as_metres_along_it():
    chainage = np.arange(0.5, 50.0, 1.0)
    points = np.column_stack((100.0 + 0.6 * chainage, 200.0 + 0.8 * chainage))
    points[::2] += [0.3, -0.4]
    points = np.vstack((points, [[400.0, 400.0]]))
    fit = fit_centreline(np.r_[chainage, 3.5], points, maximum_residual_m=5.0)
    assert fit.direction == pytest.approx([0.6, 0.8], abs=1e-3)
    # The fix 300 m off the line is left out; every other point lies 0.25 m from it.
    assert fit.used.tolist() == [True] * len(chainage) + [False]
    assert fit.rms_m == pytest.approx(0.25, rel=0.05)
    assert fit.at(10.0) == pytest.approx([106.15, 207.8], abs=0.05)


def test_reading_panels_takes_the_write_ahead_log_and_leaves_the_source_bytes_alone(tmp_path):
    staging = tmp_path / "staging" / "NU_wall_panel.gpkg"
    # Without a spatial index, plain SQLite can edit the layer: its triggers call SpatiaLite.
    rows = [(f"P{c:03d}", c, "боржин", "2026-10-13 12:00:00") for c in range(5)]
    _panels(rows, staging, SPATIAL_INDEX="NO")
    source = tmp_path / "returns" / "20261016" / "data" / "NU_wall_panel.gpkg"
    source.parent.mkdir(parents=True)
    connection = sqlite3.connect(staging)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute("UPDATE wall_panel SET notes = 'хагарал' WHERE panel_id = 'P002'")
        connection.commit()
        # Copied while the edit is still only in the log, as a phone hands a return over.
        shutil.copyfile(staging, source)
        shutil.copyfile(
            staging.with_name(staging.name + "-wal"), source.with_name(source.name + "-wal")
        )
    finally:
        connection.close()
    import geopandas as gpd

    alone = tmp_path / "without_log" / "NU_wall_panel.gpkg"
    alone.parent.mkdir()
    shutil.copyfile(source, alone)
    assert "хагарал" not in gpd.read_file(alone, layer="wall_panel").notes.tolist()
    spec = _spec(tmp_path / "returns")
    files = panel_source_files(spec, resolve=lambda value: tmp_path / value)
    assert [path.name for path in files] == ["NU_wall_panel.gpkg", "NU_wall_panel.gpkg-wal"]
    before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}

    (trench,), _ = panel_trenches(spec, resolve=lambda value: tmp_path / value, maximum_gap_m=2.0)

    assert trench.log.zones[["FROM", "TO"]].to_numpy().tolist() == [[2.0, 3.0]]
    assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in files} == before


def test_the_structural_source_places_wall_panel_zones_like_trench_table_zones(tmp_path):
    import geopandas as gpd
    from shapely.geometry import LineString

    _returns(tmp_path / "returns")
    (tmp_path / "tables").mkdir()
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"hole_id": ["K-1"], "status": ["PLACED"], "sd_m": [15.0]},
        geometry=[LineString([(0, 0), (100, 0)])],
        crs=32649,
    ).to_file(tmp_path / "lines.gpkg", layer="trench_centrelines", driver="GPKG")
    structure = {
        "trench_tables": "tables",
        "trench_centrelines": {
            "path": "lines.gpkg",
            "layer": "trench_centrelines",
            "statuses": ["PLACED"],
        },
        "trench_panels": _spec(tmp_path / "returns"),
        "trench_zones": ["CRUSH"],
        "trench_depth_m": 1.2,
        "crush_tokens": ["дроблен"],
        "maximum_gap_m": 2.0,
        "located_length_m": 10.0,
        "position_draws": 8,
        "attitude_types": ["fault"],
        "attitude_tolerance_m": 5.0,
    }
    holes = HoleEvidence(
        records=[],
        holes=pd.DataFrame(),
        classes=pd.DataFrame(columns=["hole_id", "from_m", "to_m", "text"]),
        analyses=pd.DataFrame(),
        composites=pd.DataFrame(),
        rules=(),
    )

    def run(**changes):
        return crush_zones(
            {**structure, **changes},
            holes,
            terrain=lambda e, n: np.full(np.broadcast(np.asarray(e), np.asarray(n)).shape, 900.0),
            resolve=lambda value: tmp_path / value,
            seed=1,
            epsg=32649,
        )

    zones, attitudes, table = run()
    (zone,) = zones
    assert zone.group == "trench TR26-ZH-TR01" and zone.bounded
    # Chainage 11 m east of the trench's west end, 2 m below the 900 m ground.
    assert zone.at(11.0) == pytest.approx((ORIGIN[0] + 11.0, ORIGIN[1], 898.0))
    assert zone.dip_deg is None and zone.position_sd_m == pytest.approx(5.0)
    assert table.placement.iloc[0].startswith("wall panels on a centre-line fitted to 20")
    assert len(attitudes) == 0
    assert run(observations=["holes"])[0] == []


def test_a_wall_panel_trench_is_drawn_beside_the_holes_and_bound_as_an_input(tmp_path):
    import json

    from mining_pipeline.core.drilling import hole_support
    from mining_pipeline.engine.workflows.drill_targeting import hole_source_paths
    from tests.helpers.historical import write_drill_specification

    origin = (500_000.0, 5_500_000.0)
    path = write_drill_specification(tmp_path, epsg=32649, origin=origin)
    rows = [
        (f"P{c:03d}", c, "боржин", "2026-10-13 12:00:00", (origin[0] + c + 0.5, origin[1] + 80))
        for c in range(30)
    ]
    database = _panels(rows, tmp_path / "inputs" / "returns" / "a" / "NU_wall_panel.gpkg")
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec["structure"]["maximum_gap_m"] = 2.0
    spec["structure"]["trench_panels"] = _spec("../inputs/returns")
    path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")

    support = hole_support.read_drill_holes(
        path,
        epsg=32649,
        bounds=(origin[0] - 100.0, origin[1] - 100.0, origin[0] + 300.0, origin[1] + 300.0),
        terrain=lambda e, n: np.full(np.broadcast(np.asarray(e), np.asarray(n)).shape, 1000.0),
    )
    trenches = support.trenches.set_index("trench_id")
    assert list(trenches.index) == ["K-1", "TR26-ZH-TR01"]
    assert trenches.loc["TR26-ZH-TR01"].status == "FITTED TO WALL PANELS"
    assert trenches.loc["TR26-ZH-TR01"].length_m == pytest.approx(30.0)
    assert database.resolve() in hole_source_paths(spec, path.parent)
