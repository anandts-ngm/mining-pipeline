"""Ranked rock-chip sites from the evidence lines that agree."""

from __future__ import annotations

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import Polygon

from mining_pipeline.core.interpretation import sample_targets as st
from tests.helpers.rasters import write_raster as _write_test_raster

EPSG = 32646
LEFT, BOTTOM = 450_000.0, 5_100_000.0
CELL = 25.0
N = 40
TOP = BOTTOM + N * CELL
RIGHT = LEFT + N * CELL


def _magnetic_raster(path, hot_cells):
    values = np.full((N, N), 1.0, dtype="float32")
    for row, column in hot_cells:
        values[row - 1 : row + 2, column - 1 : column + 2] = 50.0
    _write_test_raster(
        path,
        width=N,
        height=N,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(LEFT, TOP, CELL, CELL),
        nodata=-9999.0,
        values=values,
        indexes=1,
    )
    return path


def _cell_polygon(row, column, size=1):
    x = LEFT + column * CELL
    y = TOP - (row + size) * CELL
    return Polygon(
        [(x, y), (x + size * CELL, y), (x + size * CELL, y + size * CELL), (x, y + size * CELL)]
    )


def _ferric(path, cells):
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"ferric_index_max": [0.4] * len(cells)},
        geometry=[_cell_polygon(row, column, size=2) for row, column in cells],
        crs=f"EPSG:{EPSG}",
    )
    frame.to_file(path, layer="ferric_oxide_anomaly", driver="GPKG")
    return path


def _samples(path, cells, strength=2.0):
    points = [(LEFT + (column + 0.5) * CELL, TOP - (row + 0.5) * CELL) for row, column in cells]
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "sample_id": [f"S{i}" for i in range(len(points))],
            "anomaly_strength": [strength] * len(points),
        },
        geometry=gpd.points_from_xy([p[0] for p in points], [p[1] for p in points]),
        crs=f"EPSG:{EPSG}",
    )
    frame.to_file(path, layer="sample_element_point", driver="GPKG")
    return path


def test_doi_screen_prefers_supported_bodies_over_regularization_dominated_bodies(tmp_path):
    bodies = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "doi_constrained_fraction": [0.9, 0.1],
            "fit_status": ["scalar FIT_TARGET_REACHED"] * 2,
            "doi_state": ["computed"] * 2,
            "decision_use": ["eligible"] * 2,
            "decision_basis": ["Recorded successful fit and computed DOI"] * 2,
        },
        geometry=[_cell_polygon(8, 8, 3), _cell_polygon(30, 30, 3)],
        crs=f"EPSG:{EPSG}",
    )
    source = tmp_path / "bodies.gpkg"
    bodies.to_file(source, layer="magnetic_body")
    result = st.write_sample_targets(
        tmp_path / "targets",
        data_prefix="TEST",
        target_epsg=EPSG,
        magnetic_bodies=source,
        ferric_polygons=_ferric(tmp_path / "ferric.gpkg", [(8, 8), (30, 30)]),
        cell_m=CELL,
    )
    assert len(result.table) > 0
    assert (result.table.easting < LEFT + 20 * CELL).all()
    assert result.metadata["min_doi_constrained_fraction"] == 0.5


def test_external_ferric_polygons_need_no_retired_index_column(tmp_path):
    """Ferric polygons now come from outside the pipeline; an outline alone marks the line."""

    magnetic = _magnetic_raster(tmp_path / "mag.tif", hot_cells=[(10, 10), (30, 30)])
    samples = _samples(tmp_path / "samples.gpkg", cells=[(10, 10)])
    with_index = _ferric(tmp_path / "indexed.gpkg", cells=[(10, 10)])
    outline_only = tmp_path / "outline.gpkg"
    gpd.read_file(with_index).drop(columns="ferric_index_max").to_file(
        outline_only, layer="ferric_oxide_anomaly", driver="GPKG"
    )
    tables = [
        st.write_sample_targets(
            tmp_path / name,
            data_prefix="TEST",
            target_epsg=EPSG,
            magnetic_raster=magnetic,
            ferric_polygons=ferric,
            sample_points=samples,
            cell_m=CELL,
        ).table
        for name, ferric in (("indexed", with_index), ("outline", outline_only))
    ]
    columns = ["rank", "easting", "northing", "lines_agreeing"]
    assert len(tables[1]) > 0
    assert tables[1][columns].equals(tables[0][columns])


def test_three_agreeing_lines_outrank_one_loud_line(tmp_path):
    """Methods that fail in different ways are why agreement outranks one loud line."""

    # Site A: all three lines. Site B: magnetics alone, and much stronger.
    magnetic = _magnetic_raster(tmp_path / "mag.tif", hot_cells=[(10, 10), (30, 30)])
    ferric = _ferric(tmp_path / "ferric.gpkg", cells=[(10, 10)])
    samples = _samples(tmp_path / "samples.gpkg", cells=[(10, 10)])

    result = st.write_sample_targets(
        tmp_path / "out",
        data_prefix="XV022905_Test",
        target_epsg=EPSG,
        magnetic_raster=magnetic,
        ferric_polygons=ferric,
        sample_points=samples,
        cell_m=CELL,
    )
    table = result.table
    assert len(table) >= 1
    best = table.iloc[0]
    assert best["rank"] == 1
    assert best["lines_agreeing"] >= 2
    # The top site is the one near the coincidence, not the isolated magnetic high.
    assert abs(best["easting"] - (LEFT + 10.5 * CELL)) < 4 * CELL
    assert abs(best["northing"] - (TOP - 10.5 * CELL)) < 4 * CELL


def test_a_line_that_could_not_see_a_place_is_silent_not_negative(tmp_path):
    """lines_available says what could speak, so two of two is not confused with two of three."""

    magnetic = _magnetic_raster(tmp_path / "mag.tif", hot_cells=[(10, 10)])
    ferric = _ferric(tmp_path / "ferric.gpkg", cells=[(10, 10)])

    result = st.write_sample_targets(
        tmp_path / "out",
        data_prefix="XV022905_Test",
        target_epsg=EPSG,
        magnetic_raster=magnetic,
        ferric_polygons=ferric,
        sample_points=None,
        cell_m=CELL,
    )
    assert "geochemistry" not in result.lines_available
    assert set(result.lines_available) == {"magnetics", "ferric oxide"}
    if len(result.table):
        assert (result.table["lines_available"] <= 2).all()


def test_ground_already_sampled_is_flagged_rather_than_hidden(tmp_path):
    """A site beside an existing chip may still be worth revisiting; the caller decides."""

    magnetic = _magnetic_raster(tmp_path / "mag.tif", hot_cells=[(10, 10)])
    ferric = _ferric(tmp_path / "ferric.gpkg", cells=[(10, 10)])
    samples = _samples(tmp_path / "samples.gpkg", cells=[(10, 10)])

    result = st.write_sample_targets(
        tmp_path / "out",
        data_prefix="XV022905_Test",
        target_epsg=EPSG,
        magnetic_raster=magnetic,
        ferric_polygons=ferric,
        sample_points=samples,
        cell_m=CELL,
    )
    assert "already_sampled" in result.table.columns
    assert bool(result.table.iloc[0]["already_sampled"])
    assert result.table.iloc[0]["nearest_sample_m"] < st.SAMPLE_INFLUENCE_M


def test_fusing_nothing_is_refused(tmp_path):
    with pytest.raises(ValueError, match="nothing to fuse"):
        st.write_sample_targets(
            tmp_path / "out", data_prefix="XV022905_Test", target_epsg=EPSG, cell_m=CELL
        )


def test_the_written_products_carry_the_ranking_and_its_reasoning(tmp_path):
    magnetic = _magnetic_raster(tmp_path / "mag.tif", hot_cells=[(10, 10)])
    ferric = _ferric(tmp_path / "ferric.gpkg", cells=[(10, 10)])
    samples = _samples(tmp_path / "samples.gpkg", cells=[(10, 10)])

    out = tmp_path / "out"
    result = st.write_sample_targets(
        out,
        data_prefix="XV022905_Test",
        target_epsg=EPSG,
        magnetic_raster=magnetic,
        ferric_polygons=ferric,
        sample_points=samples,
        cell_m=CELL,
    )
    package = out / "XV022905_Test_Rock_Chip_Targets.gpkg"
    assert package.is_file()
    frame = gpd.read_file(package, layer="rock_chip_target")
    assert frame.crs.to_epsg() == EPSG
    assert "rationale" in frame.columns
    assert "evidence lines agree" in frame.iloc[0]["rationale"]
    # The method statement travels with the product, not only in the code.
    assert "deliberately not produced" in result.metadata["ranking"]


def test_breadth_of_agreement_picks_the_site_before_intensity_does():
    """In one connected cluster a three-line cell outranks two louder two-line neighbours."""

    shape = (5, 8)
    magnetic, ferric, geochemical = (np.zeros(shape) for _ in range(3))
    # Cluster A, one connected run on row 2: a weak cell where all three lines agree beside two
    # loud cells where only magnetics and ferric oxide do.
    magnetic[2, 1] = ferric[2, 1] = geochemical[2, 1] = 1.5
    magnetic[2, 2:4] = ferric[2, 2:4] = 10.0
    # Cluster B, separate: two loud two-line cells and nothing broader.
    magnetic[0, 6:8] = ferric[0, 6:8] = 10.0
    distance = np.full(shape, 5.0)

    rows, agree, _spoke = st.rank_targets(
        magnetic=magnetic,
        ferric=ferric,
        geochemical=geochemical,
        sample_distance=distance,
        grid=(0.0, 0.0, 80.0, 50.0, 10.0),
        magnetic_fence=1.0,
        ferric_fence=1.0,
        geochemical_fence=1.0,
    )

    assert int(agree[2, 1]) == 3
    first, second = rows[0], rows[1]
    assert first["lines_agreeing"] == 3
    assert (first["easting"], first["northing"]) == (15.0, 25.0)
    assert second["lines_agreeing"] == 2 and second["northing"] == 45.0


def _noisy_magnetic_raster(path, hot_cells):
    """A field with measurement noise, so its background has a spread a fence can be set on."""

    values = np.random.default_rng(7).normal(1.0, 0.05, (N, N)).astype("float32")
    for row, column in hot_cells:
        values[row - 1 : row + 2, column - 1 : column + 2] = 50.0
    _write_test_raster(
        path,
        width=N,
        height=N,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(LEFT, TOP, CELL, CELL),
        nodata=-9999.0,
        values=values,
        indexes=1,
    )
    return path


def _index_raster(path, value=0.3):
    """A ferric-index raster that saw the whole grid and found only background."""

    _write_test_raster(
        path,
        width=N,
        height=N,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(LEFT, TOP, CELL, CELL),
        nodata=-9999.0,
        values=np.full((N, N), value, dtype="float32"),
        indexes=1,
    )
    return path


def _site(table, row, column):
    near = (abs(table["easting"] - (LEFT + (column + 0.5) * CELL)) <= 2 * CELL) & (
        abs(table["northing"] - (TOP - (row + 0.5) * CELL)) <= 2 * CELL
    )
    assert near.any(), "no target near the coincidence"
    return table[near].iloc[0]


def test_imagery_that_looked_and_saw_background_is_a_line_that_spoke(tmp_path):
    """A ferric polygon is only the anomaly; the index raster says where the imagery looked."""

    magnetic = _noisy_magnetic_raster(tmp_path / "mag.tif", hot_cells=[(20, 20)])
    ferric = _ferric(tmp_path / "ferric.gpkg", cells=[(5, 5)])
    samples = _samples(tmp_path / "samples.gpkg", cells=[(20, 20)])

    def fuse(output, support=()):
        return st.write_sample_targets(
            output,
            data_prefix="XV022905_Test",
            target_epsg=EPSG,
            magnetic_raster=magnetic,
            ferric_polygons=ferric,
            sample_points=samples,
            cell_m=CELL,
            ferric_support=support,
        )

    silent = fuse(tmp_path / "silent")
    spoke = fuse(tmp_path / "spoke", (_index_raster(tmp_path / "index.tif"),))

    # Without a footprint the ground outside the anomaly says nothing either way.
    assert _site(silent.table, 20, 20)["lines_available"] == 2
    # With it, the imagery looked there and found background: two of three, not two of two.
    site = _site(spoke.table, 20, 20)
    assert (site["lines_agreeing"], site["lines_available"]) == (2, 3)
    assert "ferric oxide" in spoke.metadata["support"]


def test_equivalent_sources_in_another_crs_place_the_same_targets(tmp_path):
    """Bounds, buffers and grids are all taken in the project CRS, whatever a source declares."""

    bodies = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "doi_constrained_fraction": [0.9],
            "fit_status": ["scalar FIT_TARGET_REACHED"],
            "doi_state": ["computed"],
            "decision_use": ["eligible"],
            "decision_basis": ["Recorded successful fit and computed DOI"],
        },
        geometry=[_cell_polygon(18, 18, 5)],
        crs=f"EPSG:{EPSG}",
    )
    native = {
        "magnetic_bodies": tmp_path / "bodies.gpkg",
        "ferric_polygons": _ferric(tmp_path / "ferric.gpkg", cells=[(19, 19)]),
        "sample_points": _samples(tmp_path / "samples.gpkg", cells=[(20, 20)]),
    }
    bodies.to_file(native["magnetic_bodies"], layer="magnetic_body")
    foreign = {}
    for name, path in native.items():
        frame = gpd.read_file(path)
        foreign[name] = tmp_path / f"wgs84_{path.name}"
        frame.to_crs(epsg=4326).to_file(foreign[name], driver="GPKG")

    common = {"data_prefix": "T", "target_epsg": EPSG, "cell_m": CELL}
    expected = st.write_sample_targets(tmp_path / "native", **native, **common).table
    actual = st.write_sample_targets(tmp_path / "foreign", **foreign, **common).table

    assert len(expected) and len(actual) == len(expected)
    for column in ("lines_agreeing", "lines_available"):
        assert actual[column].tolist() == expected[column].tolist()
    assert np.allclose(actual["easting"], expected["easting"], atol=CELL)
    assert np.allclose(actual["northing"], expected["northing"], atol=CELL)


def test_a_concave_licence_proposes_nothing_in_its_notch(tmp_path):
    """The licence clips the final sites, not only the box drawn around it."""

    # An L-shaped licence: the north-east quarter of the grid is outside it.
    notch_row, notch_column = 8, 32
    licence = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[
            Polygon(
                [
                    (LEFT, BOTTOM),
                    (RIGHT, BOTTOM),
                    (RIGHT, TOP - 20 * CELL),
                    (LEFT + 20 * CELL, TOP - 20 * CELL),
                    (LEFT + 20 * CELL, TOP),
                    (LEFT, TOP),
                ]
            )
        ],
        crs=f"EPSG:{EPSG}",
    )
    result = st.write_sample_targets(
        tmp_path / "out",
        data_prefix="T",
        target_epsg=EPSG,
        magnetic_raster=_noisy_magnetic_raster(
            tmp_path / "mag.tif", hot_cells=[(notch_row, notch_column), (30, 10)]
        ),
        ferric_polygons=_ferric(
            tmp_path / "ferric.gpkg", cells=[(notch_row, notch_column), (30, 10)]
        ),
        boundary=licence,
        cell_m=CELL,
    )

    sites = gpd.points_from_xy(result.table["easting"], result.table["northing"])
    assert len(result.table) >= 1
    assert all(licence.geometry.iloc[0].covers(point) for point in sites)
