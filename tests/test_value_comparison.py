"""Two files of one format compared value by value within a tolerance."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.datasets.value_comparison import (
    NOT_MATCHED,
    OWN_NAME,
    Quantity,
    Rules,
    Tolerance,
    compare_files,
    compare_records,
    compare_tables,
    value_form,
)


def _by_name(quantities: list[Quantity]) -> dict[str, Quantity]:
    return {quantity.name: quantity for quantity in quantities}


def _listing(folder: Path) -> list[tuple[str, int, int]]:
    return sorted(
        (str(path.relative_to(folder)), path.stat().st_size, path.stat().st_mtime_ns)
        for path in folder.rglob("*")
    )


def test_rows_in_another_order_are_matched_on_their_leading_columns(tmp_path) -> None:
    old = pd.DataFrame(
        {
            "line": ["L1", "L1", "L2", "L2"],
            "station": [0, 25, 0, 25],
            "rho": [100.0, 200.0, 300.0, 400.0],
        }
    )
    new = old.iloc[[3, 1, 2, 0]].copy()
    new.loc[new["station"].eq(25) & new["line"].eq("L2"), "rho"] = 440.0
    old.to_csv(tmp_path / "old.csv", index=False)
    new.to_csv(tmp_path / "new.csv", index=False)

    result = compare_files(tmp_path / "old.csv", tmp_path / "new.csv", Rules())

    rho = _by_name(result.quantities)["rho"]
    assert result.form == "table"
    assert result.shape == []
    assert rho.alignment == "by line, station, rows in another order"
    assert (rho.compared, rho.changed) == (4, 1)
    assert rho.largest_difference == pytest.approx(40.0)
    assert rho.largest_relative == pytest.approx(40.0 / 440.0)
    assert rho.mean_relative == pytest.approx(40.0 / 440.0 / 4)
    assert (rho.mean_old, rho.mean_new) == (pytest.approx(250.0), pytest.approx(260.0))
    assert (rho.old, rho.new) == ("400.0", "440.0")


def test_rows_one_table_holds_alone_are_counted_and_the_rest_compared() -> None:
    old = pd.DataFrame({"sample": ["A", "B", "C"], "au_ppm": [0.1, 0.2, 0.3]})
    new = pd.DataFrame({"sample": ["A", "B", "C", "D"], "au_ppm": [0.1, 0.2, 0.3, 0.4]})

    quantities, shape = compare_tables(old, new, Rules(), "assays")

    assert shape == [
        "assays: 3 rows against 4 matched on sample: 3 in both, 0 in the old file only, "
        "1 in the new file only"
    ]
    au = _by_name(quantities)["au_ppm"]
    assert (au.compared, au.changed, au.count_old, au.count_new) == (3, 0, 3, 4)


def test_columns_only_one_table_holds_are_a_change_of_shape() -> None:
    old = pd.DataFrame({"x": [1.0], "y": [2.0]})
    new = pd.DataFrame({"x": [1.0], "z": [3.0]})

    quantities, shape = compare_tables(old, new, Rules())

    assert shape == ["columns in the old file only: y", "columns in the new file only: z"]
    assert [quantity.name for quantity in quantities] == ["x"]


def test_the_tolerance_is_absolute_plus_relative_and_never_finer_than_single_precision() -> None:
    old = pd.DataFrame({"tmi": [55000.0, 0.0], "small": np.array([1.0, 2.0], dtype="float32")})
    new = pd.DataFrame(
        {
            "tmi": [55000.0 * (1 + 1e-10), 1e-13],
            "small": np.array([np.nextafter(np.float32(1.0), np.float32(2.0)), 2.0], "float32"),
        }
    )

    same, _ = compare_tables(old, new, Rules())
    assert _by_name(same)["tmi"].changed == 0
    # One unit of a single-precision number's last digit is within the tolerance however fine
    # the relative tolerance asked, since the file could not have held a finer change.
    assert _by_name(same)["small"].changed == 0

    strict, _ = compare_tables(old, new, Rules(Tolerance(absolute=0.0, relative=1e-12)))
    assert _by_name(strict)["tmi"].changed == 2
    assert _by_name(strict)["small"].changed == 0

    loose, _ = compare_tables(
        pd.DataFrame({"tmi": [100.0]}),
        pd.DataFrame({"tmi": [100.5]}),
        Rules(Tolerance(absolute=0.0, relative=0.01)),
    )
    assert _by_name(loose)["tmi"].changed == 0

    with pytest.raises(ValueError, match="finite number of at least 0"):
        Tolerance(relative=-1.0)


def test_missing_values_compare_as_the_same_and_one_sided_values_as_changes() -> None:
    old = pd.DataFrame({"v": [np.nan, 1.0, np.nan]})
    new = pd.DataFrame({"v": [np.nan, np.nan, 2.0]})

    quantities, _ = compare_tables(old, new, Rules())

    value = _by_name(quantities)["v"]
    assert (value.compared, value.changed) == (2, 2)
    assert value.mean_relative == pytest.approx(1.0)


def test_texts_naming_each_runs_own_folder_and_id_are_read_alike() -> None:
    old_folder = r"C:\work\runs\survey-r1"
    new_folder = r"C:\work\runs\survey-r2"
    rules = Rules(old_names=(old_folder, "survey-r1"), new_names=(new_folder, "survey-r2"))
    old = pd.DataFrame(
        {
            "written_to": [old_folder + r"\phases\11\a.csv", "survey-r1", "survey-r12"],
        }
    )
    new = pd.DataFrame(
        {
            "written_to": ["C:/work/runs/survey-r2/phases/11/a.csv", "SURVEY-R2", "survey-r12"],
        }
    )

    quantities, _ = compare_tables(old, new, rules)

    assert rules.text("survey-r1", 0) == OWN_NAME
    # survey-r1 is not a part of survey-r12: an id is replaced only where it stands whole.
    assert rules.text("survey-r12", 0) == "survey-r12"
    assert _by_name(quantities)["written_to"].changed == 1
    assert _by_name(quantities)["written_to"].kind == "text"


def _write_grid(path: Path, values: np.ndarray, origin_x: float = 500000.0) -> None:
    import rasterio
    from rasterio.transform import from_origin

    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=values.shape[1],
        height=values.shape[0],
        count=1,
        dtype=values.dtype,
        crs="EPSG:32647",
        transform=from_origin(origin_x, 5000000.0, 10.0, 10.0),
        nodata=-9999.0,
    ) as target:
        target.write(values, 1)


def test_grids_are_compared_cell_by_cell_and_no_data_is_missing(tmp_path) -> None:
    old = np.arange(12, dtype="float32").reshape(3, 4)
    new = old.copy()
    new[1, 2] = 60.0
    new[2, 3] = -9999.0
    _write_grid(tmp_path / "old.tif", old)
    _write_grid(tmp_path / "new.tif", new)
    before = _listing(tmp_path)

    result = compare_files(tmp_path / "old.tif", tmp_path / "new.tif", Rules())

    (band,) = result.quantities
    assert result.form == "grid"
    assert result.shape == []
    assert band.alignment == "cell by cell"
    assert (band.count_old, band.count_new, band.compared, band.changed) == (12, 11, 12, 2)
    assert band.largest_difference == pytest.approx(54.0)
    # Reading leaves no auxiliary statistics file beside either grid.
    assert _listing(tmp_path) == before


def test_grids_on_other_cells_are_compared_by_their_statistics_alone(tmp_path) -> None:
    values = np.ones((2, 2), dtype="float64")
    _write_grid(tmp_path / "old.tif", values)
    _write_grid(tmp_path / "new.tif", values, origin_x=500010.0)

    result = compare_files(tmp_path / "old.tif", tmp_path / "new.tif", Rules())

    (band,) = result.quantities
    assert result.differs
    assert result.shape[0].startswith("the grids differ: 2 by 2 cells of 10 by 10 from (500000,")
    assert band.alignment == NOT_MATCHED
    assert (band.compared, band.mean_old, band.mean_new) == (0, 1.0, 1.0)


def test_geopackage_layers_compare_values_and_how_far_geometries_moved(tmp_path) -> None:
    import geopandas as gpd
    from shapely.geometry import Point

    old = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"zone_id": [1, 2], "mean_mv_v": [8.0, 9.0]},
        geometry=[Point(500000, 5000000), Point(500100, 5000000)],
        crs="EPSG:32647",
    )
    new = old.copy()
    new["geometry"] = [Point(500000, 5000000), Point(500103, 5000004)]
    folder = tmp_path / "sealed"
    folder.mkdir()
    old.to_file(folder / "old.gpkg", layer="zones")
    new.to_file(folder / "new.gpkg", layer="zones")
    before = _listing(folder)

    result = compare_files(folder / "old.gpkg", folder / "new.gpkg", Rules())

    quantities = _by_name(result.quantities)
    assert quantities["mean_mv_v"].changed == 0
    geometry = quantities["geometry"]
    assert (geometry.part, geometry.kind, geometry.changed) == ("zones", "geometry", 1)
    assert geometry.largest_difference == pytest.approx(5.0)
    # Opened immutable: no journal, lock or write-ahead file appears and nothing is touched.
    assert _listing(folder) == before


def test_large_shapes_are_measured_through_a_tree_at_geos_distance() -> None:
    import shapely
    from shapely import affinity
    from shapely.geometry import LineString, MultiPoint, MultiPolygon, Point, Polygon

    from mining_pipeline.core.datasets.value_comparison import _hausdorff

    ring = Polygon(
        [(0, 0), (40, 0), (40, 30), (0, 30)], holes=[[(10, 10), (20, 10), (20, 20), (10, 20)]]
    )
    pairs = [
        (ring, affinity.translate(ring, 1.5, -0.5)),
        (ring, affinity.scale(ring, 1.1, 0.9)),
        (MultiPolygon([ring, affinity.translate(ring, 100, 0)]), ring),
        (LineString([(0, 0), (5, 7), (9, 2)]), LineString([(0, 1), (6, 6), (9, 3), (12, 0)])),
        (MultiPoint([(0, 0), (3, 4)]), LineString([(0, 0), (6, 8)])),
        (Point(3, 4), ring),
    ]
    left = np.array([a for a, _ in pairs], dtype=object)
    right = np.array([b for _, b in pairs], dtype=object)

    through_tree = _hausdorff(left, right, tree_pairs=0)

    assert through_tree == pytest.approx(shapely.hausdorff_distance(left, right), rel=1e-12)


def test_identical_shapes_are_not_measured(tmp_path, monkeypatch) -> None:
    import geopandas as gpd
    import shapely
    from shapely.geometry import Point

    from mining_pipeline.core.datasets import value_comparison

    circle = Point(500000, 5000000).buffer(200, quad_segs=10_000)
    assert shapely.get_num_coordinates(circle) > 40_000
    old = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"body": [1, 2]},
        geometry=[circle, Point(500000, 5000000)],
        crs="EPSG:32647",
    )
    new = old.copy()
    new["geometry"] = [circle, Point(500003, 5000004)]
    old.to_file(tmp_path / "old.gpkg", layer="bodies")
    new.to_file(tmp_path / "new.gpkg", layer="bodies")
    measured: list[int] = []
    measure = value_comparison._hausdorff

    def counting(left, right, *args):
        measured.append(len(left))
        return measure(left, right, *args)

    monkeypatch.setattr(value_comparison, "_hausdorff", counting)

    result = compare_files(tmp_path / "old.gpkg", tmp_path / "new.gpkg", Rules())

    geometry = _by_name(result.quantities)["geometry"]
    assert (geometry.changed, geometry.largest_difference) == (1, pytest.approx(5.0))
    assert measured == [1]


def test_a_large_shape_that_moved_is_measured_without_an_all_pairs_scan() -> None:
    from shapely import affinity
    from shapely.geometry import Point

    from mining_pipeline.core.datasets.value_comparison import _hausdorff

    circle = Point(0, 0).buffer(500, quad_segs=25_000)
    moved = affinity.translate(circle, 3, 4)

    distance = _hausdorff(np.array([circle], dtype=object), np.array([moved], dtype=object))

    assert distance[0] == pytest.approx(5.0, abs=1e-3)


def test_records_compare_key_by_key_with_named_items_and_lists_of_numbers() -> None:
    old = {
        "lines": [{"id": "L1", "rms": 1.0}, {"id": "L2", "rms": 2.0}],
        "history": [3.0, 2.0, 1.0],
        "label": "first",
        "dropped": 1,
    }
    new = {
        "lines": [{"id": "L2", "rms": 2.5}, {"id": "L1", "rms": 1.0}],
        "history": [3.0, 2.0, 1.0, 0.5],
        "label": "first",
        "added": "yes",
    }

    result = compare_records(old, new, Rules())

    quantities = _by_name(result.quantities)
    assert set(quantities) == {"lines[id=L2].rms", "history", "dropped", "added"}
    assert (quantities["lines[id=L2].rms"].old, quantities["lines[id=L2].rms"].new) == (
        "2.0",
        "2.5",
    )
    assert quantities["history"].alignment == NOT_MATCHED
    assert quantities["history"].note == "3 numbers against 4"
    assert quantities["dropped"].note == "in the old record only"
    assert quantities["added"].note == "in the new record only"
    # Each line's id and rms, the longer history's four numbers, label, dropped and added.
    assert result.values == 11
    assert result.differs


def test_meshes_are_compared_on_matching_cells(tmp_path) -> None:
    pyvista = pytest.importorskip("pyvista")

    grid = pyvista.ImageData(
        dimensions=(3, 3, 2), spacing=(10.0, 10.0, 5.0)
    ).cast_to_unstructured_grid()
    grid.cell_data["resistivity"] = np.array([100.0, 200.0, 300.0, 400.0])
    grid.save(tmp_path / "old.vtu")
    grid.cell_data["resistivity"] = np.array([100.0, 200.0, 330.0, 400.0])
    grid.save(tmp_path / "new.vtu")

    result = compare_files(tmp_path / "old.vtu", tmp_path / "new.vtu", Rules())

    cells = {q.name: q for q in result.quantities if q.part == "cells"}
    assert result.form == "mesh"
    assert cells["resistivity"].changed == 1
    assert cells["resistivity"].alignment.startswith("row by row")
    assert cells["centre_x"].changed == 0


def test_numpy_archives_are_compared_array_by_array(tmp_path) -> None:
    np.savez(tmp_path / "old.npz", same=np.arange(3), moved=np.array([1.0, 2.0]))
    np.savez(tmp_path / "new.npz", same=np.arange(3), moved=np.array([1.0, 2.5]), extra=np.zeros(1))

    result = compare_files(tmp_path / "old.npz", tmp_path / "new.npz", Rules())

    quantities = _by_name(result.quantities)
    assert quantities["same"].changed == 0
    assert quantities["moved"].changed == 1
    assert result.shape == ["array 'extra' in the new file only"]


def test_formats_not_read_by_value_are_left_to_their_bytes(tmp_path) -> None:
    assert value_form("figure.PNG") is None
    assert value_form("model.VTU") == "mesh"
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4")
    with pytest.raises(ValueError, match="not a format compared by value"):
        compare_files(tmp_path / "a.pdf", tmp_path / "a.pdf", Rules())
