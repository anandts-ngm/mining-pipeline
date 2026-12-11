"""Reading a GeoPackage of the raw archive reads its latest commit and leaves its folder as it was
(``vector_io.readable``).

QField leaves the returns it syncs in write-ahead-log mode: the latest commits lie in the
``-wal`` file beside the database until a checkpoint copies them into it. The fixture builds such
a file: a value edited from 1 to 99 and committed, with the edit only in the log.
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import Point, box

from mining_pipeline.core.spatial import vector_io

EPSG = 32647


def _write(folder: Path, name: str = "return.gpkg") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    # No spatial index: its triggers call GDAL's SQL functions, which plain SQLite lacks.
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"observation_id": ["A", "B"], "rock_type": ["tuff", "tuff"], "value": [1, 2]},
        geometry=[Point(274_000.0, 5_013_800.0), Point(274_010.0, 5_013_810.0)],
        crs=f"EPSG:{EPSG}",
    ).to_file(path, layer="observations", SPATIAL_INDEX="NO")
    return path


def _edit_in_log(path: Path) -> None:
    """Edit observation A (``value`` 99, ``rock_type`` granite) and commit it to the write-ahead
    log, leaving the log beside the file as a device that has not checkpointed it would."""

    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
    connection.execute("PRAGMA wal_autocheckpoint=0")
    connection.execute(
        "UPDATE observations SET value = 99, rock_type = 'granite' WHERE observation_id = 'A'"
    )
    connection.commit()
    connection.close()


@pytest.fixture
def logged(tmp_path) -> Path:
    path = _write(tmp_path / "archive")
    _edit_in_log(path)
    assert path.with_name(path.name + "-wal").stat().st_size > 0
    return path


def _state(folder: Path) -> dict[str, str]:
    return {
        item.name: hashlib.sha256(item.read_bytes()).hexdigest()
        for item in sorted(folder.iterdir())
    }


def _value_of_a(frame) -> int:
    return int(frame.loc[frame.observation_id == "A", "value"].iloc[0])


READERS = {
    "read_layer_in": lambda path: _value_of_a(vector_io.read_layer_in(path, "observations", EPSG)),
    "read_layer_as_written": lambda path: _value_of_a(
        vector_io.read_layer_as_written(path, "observations")
    ),
    "read_attributes": lambda path: _value_of_a(vector_io.read_attributes(path, "observations")),
    "read_records": lambda path: next(
        row["value"]
        for row in vector_io.read_records(path, "observations")
        if row["observation_id"] == "A"
    ),
    "layer_info": lambda path: vector_io.layer_info(path, "observations").feature_count,
    "layer_fields": lambda path: vector_io.layer_fields(path, "observations"),
    "layers": lambda path: vector_io.layers(path),
}
EXPECTED = {
    "layer_info": 2,
    "layer_fields": ("observation_id", "rock_type", "value"),
    "layers": [("observations", "Point")],
}


@pytest.mark.parametrize("reader", sorted(READERS))
def test_a_logged_return_is_read_at_its_latest_commit_and_its_folder_is_left_as_it_was(
    logged, reader
):
    before = _state(logged.parent)

    assert READERS[reader](logged) == EXPECTED.get(reader, 99)
    assert _state(logged.parent) == before


@pytest.mark.parametrize("journal", ["delete", "wal"])
def test_a_geopackage_with_nothing_beside_it_is_read_in_place_and_left_as_it_was(tmp_path, journal):
    """Without a log, the main file holds every commit: it is opened immutable, not copied."""

    path = _write(tmp_path / "run")
    if journal == "wal":
        _edit_in_log(path)
        # A checkpoint folds the log in, and closing the last connection removes it, as a
        # finished write does.
        connection = sqlite3.connect(path)
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.close()
        assert not vector_io.sqlite_sidecars(path)
    before = _state(path.parent)

    with vector_io.readable(path) as (source, options):
        assert source == path
        assert options == {"IMMUTABLE": "YES"}
    frame = vector_io.read_layer_in(path, "observations", EPSG)

    assert _value_of_a(frame) == (99 if journal == "wal" else 1)
    assert vector_io.layer_names(path) == ["observations"]
    assert _state(path.parent) == before


def test_a_copy_carries_every_sqlite_file_beside_the_geopackage(logged, tmp_path):
    (logged.parent / "unrelated.txt").write_text("not copied", encoding="utf-8")

    copy = vector_io.copy_geopackage(logged, tmp_path / "scratch")

    assert copy == tmp_path / "scratch" / logged.name
    assert sorted(item.name for item in copy.parent.iterdir()) == sorted(
        item.name for item in (logged, *vector_io.sqlite_sidecars(logged))
    )
    assert {item.name for item in vector_io.sqlite_sidecars(logged)} == {
        "return.gpkg-wal",
        "return.gpkg-shm",
    }


def test_reading_in_place_is_what_the_copy_prevents(logged):
    """The premise of :func:`vector_io.readable`, as GDAL 3.12 behaves: opened in place, even
    immutable, a logged GeoPackage reads without its log and its folder is changed."""

    import pyogrio

    before = _state(logged.parent)

    frame = pyogrio.read_dataframe(logged, layer="observations", IMMUTABLE="YES")

    assert _value_of_a(frame) == 1
    assert _state(logged.parent) != before


def test_a_licence_boundary_in_a_logged_geopackage_is_read_without_changing_it(tmp_path):
    path = tmp_path / "boundary" / "licence.gpkg"
    path.parent.mkdir()
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["L1"]}, geometry=[box(0.0, 0.0, 10.0, 10.0)], crs=f"EPSG:{EPSG}"
    ).to_file(path, layer="licence", SPATIAL_INDEX="NO")
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
    connection.execute("UPDATE licence SET name = 'L2'")
    connection.commit()
    connection.close()
    before = _state(path.parent)

    boundary = vector_io.read_boundary(path)

    assert boundary["name"].tolist() == ["L2"]
    assert _state(path.parent) == before


def test_field_observations_are_read_from_a_logged_return_without_changing_it(logged):
    from mining_pipeline.core.geology.geology_inputs import read_observations

    before = _state(logged.parent)

    frame, record = read_observations(
        [{"path": str(logged.parent), "glob": "*.gpkg", "layer": "observations"}],
        resolve=Path,
        fingerprint=lambda path, role: None,
        epsg=EPSG,
        aoi=box(273_000.0, 5_013_000.0, 275_000.0, 5_015_000.0),
    )

    assert record["sources"] == [{"source": str(logged), "records": 2}]
    assert dict(zip(frame.observation_id, frame.rock_type, strict=True)) == {
        "A": "granite",
        "B": "tuff",
    }
    assert _state(logged.parent) == before
