"""Structural lines from independent sources, compared piece by piece; trench and core attitudes."""

from __future__ import annotations

import math
import zipfile

import numpy as np
import pandas as pd
import pytest
from shapely.geometry import LineString

from mining_pipeline.core.drilling import structure_map as sm


def _lines(*rows):
    return pd.DataFrame([{"source": source, "geometry": geometry} for source, geometry in rows])


def test_a_line_is_corroborated_only_by_another_source_running_beside_it_in_its_strike():
    lines = _lines(
        ("magnetic edge", LineString([(0, 0), (0, 400)])),
        # 30 m east and parallel: corroborates the magnetic edge.
        ("terrain lineament", LineString([(30, 0), (30, 400)])),
        # Same source beside it: corroborates nothing.
        ("magnetic edge", LineString([(20, 0), (20, 400)])),
        # Crosses it at right angles: not the same structure.
        ("ASTER edge", LineString([(-200, 200), (200, 200)])),
    )
    pieces = sm.corroborate(sm.pieces(lines, 100.0), distance_m=50.0, azimuth_tolerance_deg=20.0)
    by_line = pieces.groupby("line").corroborated_by.agg(lambda s: set(", ".join(s).split(", ")))
    assert by_line[0] == {"terrain lineament"}
    assert by_line[1] == {"magnetic edge"}
    assert by_line[3] == {""}
    assert pieces[pieces.line == 0].strike_deg.tolist() == pytest.approx([0.0] * 4)


def test_each_pair_of_sources_is_set_against_the_share_chance_alone_gives():
    north = [(100.0, 100.0), (600.0, 500.0), (300.0, 650.0)]
    lines = _lines(
        *(("mapped fault", LineString([(x, y), (x, y + 300)])) for x, y in north),
        # A draft every 50 m in the same strike lies beside any line, wherever it is moved.
        *(("terrain lineament", LineString([(x, 0), (x, 1000)])) for x in range(25, 1000, 50)),
        # Three lines 30 m from the faults: beside them, and seldom beside them by chance.
        *(("magnetic edge", LineString([(x + 30, y), (x + 30, y + 300)])) for x, y in north),
        # Lines across the faults' strike are never beside them.
        *(("ASTER edge", LineString([(0, y), (1000, y)])) for y in (150, 550, 800)),
    )
    pieces = sm.corroborate(sm.pieces(lines, 100.0), distance_m=50.0, azimuth_tolerance_deg=20.0)
    table = sm.chance_rates(
        pieces, (0.0, 1000.0, 0.0, 1000.0), distance_m=50.0, azimuth_tolerance_deg=20.0
    )
    rate = {(row["source"], row["beside"]): row for row in table.to_dict("records")}
    dense = rate[("mapped fault", "terrain lineament")]
    edge = rate[("mapped fault", "magnetic edge")]
    across = rate[("mapped fault", "ASTER edge")]
    assert dense["share"] == pytest.approx(1.0)
    assert dense["excess"] == pytest.approx(1.0, abs=0.05)
    assert edge["share"] == pytest.approx(1.0) and edge["excess"] > 2.5
    assert edge["p_value"] < 0.5 < dense["p_value"]
    assert across["share"] == 0.0 and math.isnan(across["excess"])
    # The label beside says only that a line runs near; it is met on every fault piece here.
    faults = pieces[pieces.source == "mapped fault"]
    assert (faults.corroborated_by != "").all()


def test_the_tilt_derivative_zero_line_follows_the_edge_of_the_magnetised_ground(tmp_path):
    import rasterio
    from rasterio.transform import from_origin

    path = tmp_path / "tilt.tif"
    x = 600000.0 + 10.0 * (np.arange(100) + 0.5)
    tilt = np.tile(np.clip((x - 600480.0) / 2.0, -80, 80), (60, 1)).astype("float32")
    profile = {"driver": "GTiff", "width": 100, "height": 60, "count": 1, "dtype": "float32",
               "crs": "EPSG:32649", "transform": from_origin(600000.0, 5400600.0, 10.0, 10.0)}  # fmt: skip
    with rasterio.open(path, "w", **profile) as target:
        target.write(tilt, 1)
    window, lines = sm.tilt_zero_lines(
        path, (600000.0, 601000.0, 5400000.0, 5400600.0), minimum_length_m=300.0
    )
    assert window is not None and len(lines) == 1
    xs = np.asarray(lines[0].xy[0])
    assert xs == pytest.approx(600480.0, abs=1.0) and lines[0].length > 500


def test_trench_attitudes_are_read_from_house_tables_and_from_a_digitisation_archive(tmp_path):
    house = tmp_path / "Interval Tables" / "K-10" / "csv"
    house.mkdir(parents=True)
    pd.DataFrame({"HOLE_ID": ["K-10"], "AT": [27.4], "AZ": [235.0], "DIP": [50.0]}).to_csv(
        house / "K-10_STRUCT.csv", index=False
    )
    archive_folder = tmp_path / "Snapshot" / "К-15" / "interval table"
    archive_folder.mkdir(parents=True)
    table = "TRENCH,AT_M,AZIMUTH_DEG,DIP_DEG\nK-15,983.4,96,25\nK-15,999.1,98,25\n"
    with zipfile.ZipFile(archive_folder / "K15.zip", "w") as archive:
        archive.writestr("K15/STRUCT.csv", table)
    k10, sources = sm.trench_attitudes([tmp_path / "Interval Tables"], "K-10")
    assert k10.values.tolist() == [[27.4, 235.0, 50.0]] and sources[0].name == "K-10_STRUCT.csv"
    # The archive sits in a folder written with a Cyrillic К.
    k15, _ = sm.trench_attitudes([tmp_path / "Snapshot"], "K-15")
    assert k15.at_m.tolist() == [983.4, 999.1] and k15.dip_deg.tolist() == [25.0, 25.0]


def test_only_crushed_brecciated_or_faulted_core_is_logged_structure():
    hole = {
        "hole_id": "H1",
        "md": np.array([0.0, 50.0, 100.0]),
        "te": np.array([600000.0, 600000.0, 600000.0]),
        "tn": np.array([5400000.0, 5400000.0, 5400000.0]),
    }
    logged = pd.DataFrame(
        {
            "hole_id": ["H1", "H1", "H1"],
            "from_m": [0.0, 13.5, 40.0],
            "to_m": [3.0, 19.4, 60.0],
            "text": ["Трещиноватые гранодиориты", "Зона дробления, ожелезнения", "fault gouge"],
        }
    )
    found = sm.logged_structure(logged, [hole])
    assert found[["from_m", "to_m"]].values.tolist() == [[13.5, 19.4], [40.0, 60.0]]
