"""Elevation for the WebGL scene, derived from the survey's own elevation models."""

from __future__ import annotations

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.products import target_scene as ts

EPSG = 32646
LEFT, TOP = 450_000.0, 5_100_000.0
EXTENT = (LEFT, TOP - 1000.0, LEFT + 1000.0, TOP)


def test_ground_overlay_accepts_xyz_flight_geometry():
    import geopandas as gpd
    from shapely.geometry import LineString

    coordinates = [(LEFT, TOP, 1900.0), (LEFT + 500, TOP - 50, 1920.0)]
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["MAG-L001"]}, geometry=[LineString(coordinates)], crs=EPSG
    )
    rings = ts._polygon_rings(frame, "flight")
    assert len(rings) == 1
    assert rings[0]["pts"] == [[LEFT, TOP], [LEFT + 500, TOP - 50]]
    assert rings[0]["attributes"]["line_id"] == "MAG-L001"
    assert list(frame.geometry.iloc[0].coords) == coordinates


def test_ground_overlay_keeps_every_part_of_a_multipart_flight_path():
    import geopandas as gpd
    from shapely.geometry import GeometryCollection, LineString, MultiLineString

    # Clipping a path to the licence splits it, and a GeoPackage layer holding any split
    # path stores every path as a MultiLineString.
    west = [(LEFT, TOP, 1900.0), (LEFT + 200, TOP, 1905.0)]
    east = [(LEFT + 400, TOP, 1910.0), (LEFT + 600, TOP, 1915.0)]
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["MAG-L001", "MAG-L002"]},
        geometry=[
            MultiLineString([west, east]),
            GeometryCollection([LineString(east)]),
        ],
        crs=EPSG,
    )
    rings = ts._polygon_rings(frame, "flight")
    assert [ring["pts"] for ring in rings] == [
        [[LEFT, TOP], [LEFT + 200, TOP]],
        [[LEFT + 400, TOP], [LEFT + 600, TOP]],
        [[LEFT + 400, TOP], [LEFT + 600, TOP]],
    ]
    assert [ring["attributes"]["line_id"] for ring in rings] == ["MAG-L001"] * 2 + ["MAG-L002"]


def _dem(path, *, cell, value_of, width, height, nodata=-9999.0, hole=None):
    columns, rows = np.meshgrid(np.arange(width), np.arange(height))
    x = LEFT + (columns + 0.5) * cell
    y = TOP - (rows + 0.5) * cell
    values = value_of(x, y).astype("float32")
    if hole is not None:
        r0, r1, c0, c1 = hole
        values[r0:r1, c0:c1] = nodata
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(LEFT, TOP, cell, cell),
        nodata=nodata,
    ) as sink:
        sink.write(values, 1)
    return path


def _ridge(x, y):
    return 1800.0 + 120.0 * np.sin((x - LEFT) / 200.0)


def _offset_plane(x, y):
    return np.full(x.shape, 1900.0)


def test_the_fine_model_answers_wherever_it_has_data(tmp_path):
    """A half-metre DTM and a coarse fallback disagree; the DTM is the one to believe."""

    fine = _dem(tmp_path / "dtm.tif", cell=5.0, value_of=_ridge, width=200, height=200)
    coarse = _dem(tmp_path / "terrain.tif", cell=50.0, value_of=_offset_plane, width=20, height=20)

    sample, used = ts.terrain_sampler(
        [("fine", fine), ("coarse", coarse)], EXTENT, target_epsg=EPSG
    )
    assert sample is not None
    assert used[0] == "fine"

    x = np.linspace(LEFT + 50, LEFT + 950, 40)
    y = np.full(x.shape, TOP - 500.0)
    got = sample(x, y)
    assert np.isfinite(got).all()
    # The ridge is recovered, not the plane the coarse model would have given.
    assert got.std() > 30.0
    assert abs(float(np.median(got)) - 1900.0) < 200.0


def test_only_the_coarse_model_is_used_where_the_fine_one_stops(tmp_path):
    # The fine model covers the western half only.
    fine = _dem(tmp_path / "dtm.tif", cell=5.0, value_of=_ridge, width=100, height=200)
    coarse = _dem(tmp_path / "terrain.tif", cell=50.0, value_of=_offset_plane, width=20, height=20)

    sample, _used = ts.terrain_sampler(
        [("fine", fine), ("coarse", coarse)], EXTENT, target_epsg=EPSG
    )
    east = sample(np.array([LEFT + 900.0]), np.array([TOP - 500.0]))
    assert np.isfinite(east).all()
    assert abs(float(east[0]) - 1900.0) < 5.0, "the coarse plane should answer in the east"


def test_a_hole_inside_surveyed_ground_is_interpolated_not_left_flat(tmp_path):
    """The scene flat-fills whatever it cannot sample, which is wrong under a hole in a block.

    Real imagery draped over a flat plateau at the median elevation reads as measured ground.
    A gap small enough to be a dropout is interpolated instead; ground far from any pass stays
    unsampled and is honestly flat.
    """

    holed = _dem(
        tmp_path / "dtm.tif",
        cell=5.0,
        value_of=_ridge,
        width=200,
        height=200,
        hole=(90, 110, 90, 110),
    )
    sample, used = ts.terrain_sampler([("fine", holed)], EXTENT, target_epsg=EPSG)
    assert "interpolated between passes" in used

    # The middle of the hole still gets an elevation, and one that follows the ridge.
    centre_x = np.array([LEFT + 500.0])
    centre_y = np.array([TOP - 500.0])
    got = sample(centre_x, centre_y)
    assert np.isfinite(got).all()
    expected = float(_ridge(centre_x, centre_y)[0])
    assert abs(float(got[0]) - expected) < 40.0


def test_no_readable_elevation_model_yields_no_sampler(tmp_path):
    sample, used = ts.terrain_sampler(
        [("absent", tmp_path / "nothing.tif")], EXTENT, target_epsg=EPSG
    )
    assert sample is None
    assert used == ()


def test_sampling_does_not_read_the_whole_raster(tmp_path):
    """The drone DTM is 561 megapixels; the sampler must decimate, not load it.

    A raster far larger than the sampling grid is read at the grid's own resolution, so the cost
    is set by the scene rather than by the survey.
    """

    big = _dem(tmp_path / "big.tif", cell=0.5, value_of=_ridge, width=2000, height=2000)
    sample, _used = ts.terrain_sampler([("big", big)], EXTENT, target_epsg=EPSG, max_side=128)
    assert sample is not None
    got = sample(np.array([LEFT + 500.0]), np.array([TOP - 500.0]))
    assert np.isfinite(got).all()


def _assay_frame():
    import geopandas as gpd
    from shapely.geometry import Point

    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "sample_id": ["13101", "13102", "13103"],
            "top_element": ["Au", "Cu", "Cu"],
            "top_element_ppm": [0.483, 4330.0, None],
            "elements_found": ["Au 0.483, Cu 229", "Cu 4,330, Cd 0.520", ""],
            "anomalous_count": [2, 2, 1],
        },
        geometry=[Point(LEFT + 100 * i, TOP - 100 * i) for i in range(3)],
        crs=f"EPSG:{EPSG}",
    )


def _body_frame():
    import geopandas as gpd
    from shapely.geometry import Polygon

    def square(offset, size):
        x = LEFT + offset
        return Polygon([(x, TOP - size), (x + size, TOP - size), (x + size, TOP), (x, TOP)])

    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "body": [
                "block_MAG_B05_mvi_amplitude_p90_Body_v01",
                "block_MAG_B41_susceptibility_p97_Body_v01",
            ],
            "quantity": ["mvi_amplitude", "susceptibility"],
            "percentile": [90.0, 97.0],
            "area_m2": [26_250.0, 8_750.0],
            "depth_to_top_m": [0.0, float("nan")],
            "level": [0.001961, 0.0102],
            "doi_constrained_fraction": [0.24, None],
        },
        geometry=[square(0, 200), square(400, 150)],
        crs=f"EPSG:{EPSG}",
    )


def test_each_anomalous_sample_is_labelled_with_its_strongest_element():
    """The label identifies the sample and says what is in it; the list goes in the detail.

    Written out in full, a hundred and fifty labels of four or five elements each would cover the
    ground they are meant to point at.
    """

    rings = ts._assay_rings(_assay_frame())
    labels = [ring["label"] for ring in rings]
    assert labels[0] == "13101 Au 0.483"
    assert labels[1] == "13102 Cu 4,330"
    # A sample with no usable value still identifies itself.
    assert labels[2] == "13103"
    assert len(set(labels)) == len(labels)
    assert "above background" in rings[0]["title"]


def test_a_body_label_names_its_block_so_the_bodies_are_told_apart():
    """Quantity and level alone are not a label: most bodies share both."""

    rings = ts._polygon_rings(_body_frame(), "body", label_of=ts._body_label)
    labels = [ring["label"] for ring in rings if ring.get("label")]
    assert labels == ["B05 MVI p90 2.62 ha", "B41 SUS p97 0.88 ha"]

    titles = [ring["title"] for ring in rings if ring.get("title")]
    assert "top at 0 m depth" in titles[0]
    assert "A/m" in titles[0]
    # A missing depth is stated, not guessed, and susceptibility carries its own unit.
    assert "depth to top unknown" in titles[1]
    assert "SI" in titles[1]
    assert "24% of model cells within the DOI criterion" in titles[0]


@pytest.mark.parametrize("fraction", [0.0, 0.24, 1.0])
def test_body_doi_label_preserves_the_supported_fraction(fraction):
    frame = _body_frame().iloc[:1].copy()
    frame["doi_constrained_fraction"] = fraction
    rings = ts._polygon_rings(frame, "body", label_of=ts._body_label)
    assert f"{100 * fraction:.0f}% of model cells within the DOI criterion" in rings[0]["title"]
    assert "past the depth of investigation" not in rings[0]["title"]


@pytest.mark.parametrize("missing", [0, 1, 2])
@pytest.mark.parametrize("empty_geometry", [False, True])
def test_assay_marker_keeps_the_identity_of_its_located_source_row(missing, empty_geometry):
    from shapely.geometry import Point

    frame = _assay_frame()
    frame.index = [101, 204, 507]
    frame.loc[frame.index[missing], "geometry"] = Point() if empty_geometry else None
    expected = [
        row for row in frame.itertuples() if row.geometry is not None and not row.geometry.is_empty
    ]
    rings = ts._assay_rings(frame)
    assert len(rings) == len(expected)
    for ring, row in zip(rings, expected, strict=True):
        assert ring["attributes"]["sample_id"] == row.sample_id
        assert ring["label"].split()[0] == row.sample_id
        assert ring.get("title", "").startswith(row.elements_found)
        assert ring["pts"][0] == [
            row.geometry.x - ts.MARKER_HALF_M,
            row.geometry.y - ts.MARKER_HALF_M,
        ]


def test_assay_markers_do_not_invent_locations_for_an_unlocated_table():
    frame = _assay_frame()
    frame["geometry"] = None
    assert ts._assay_rings(frame) == []


def test_written_scene_distinguishes_located_markers_from_unlocated_assay_records(
    tmp_path, monkeypatch
):
    from mining_pipeline.core.magnetics import bodies

    frame = _assay_frame()
    frame.loc[1, "geometry"] = None
    source = tmp_path / "samples.gpkg"
    frame.to_file(source, layer="sample_element_point", driver="GPKG")
    written = {}

    def capture_scene(output_dir, prefix, **kwargs):
        written.update(kwargs)
        path = output_dir / f"{prefix}.html"
        path.write_text("<html></html>", encoding="utf8")
        return path

    monkeypatch.setattr(bodies, "write_scene_html", capture_scene)
    ts.write_target_scene(
        tmp_path / "scene",
        "Assay",
        project_name="Test",
        run_id="test",
        target_epsg=EPSG,
        sample_points=source,
    )
    overlay = written["overlays"][0]
    assert overlay["classes"][0]["count"] == len(overlay["rings"]) == 2
    assert overlay["source_count"] == 3
    assert overlay["unlocated_count"] == 1
    assert "1 unlocated" in overlay["title"]


def test_a_multipart_body_is_labelled_once():
    """Repeating the text on every part would stack the same words over one body."""

    import geopandas as gpd
    from shapely.geometry import MultiPolygon, Polygon

    def square(offset):
        x = LEFT + offset
        return Polygon([(x, TOP - 100), (x + 100, TOP - 100), (x + 100, TOP), (x, TOP)])

    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "body": ["block_MAG_B05_mvi_amplitude_p90_Body_v01"],
            "quantity": ["mvi_amplitude"],
            "percentile": [90.0],
            "area_m2": [20_000.0],
            "depth_to_top_m": [10.0],
            "level": [0.002],
            "doi_constrained_fraction": [0.1],
        },
        geometry=[MultiPolygon([square(0), square(300)])],
        crs=f"EPSG:{EPSG}",
    )
    rings = ts._polygon_rings(frame, "body", label_of=ts._body_label)
    assert len(rings) == 2
    assert sum(1 for ring in rings if ring.get("label")) == 1


def test_body_outline_preserves_the_boundary_of_an_unoccupied_interior():
    from shapely.geometry import Polygon

    frame = _body_frame().iloc[:1].copy()
    outer = [(0, 0), (100, 0), (100, 100), (0, 100)]
    hole = [(25, 25), (25, 75), (75, 75), (75, 25)]
    frame["geometry"] = [Polygon(outer, [hole])]
    rings = ts._polygon_rings(frame, "body", label_of=ts._body_label)
    assert {tuple(map(tuple, ring["pts"])) for ring in rings} == {
        tuple(outer + [outer[0]]),
        tuple(hole + [hole[0]]),
    }
    assert sum("label" in ring for ring in rings) == 1
    assert all(ring["attributes"]["body"] == frame.iloc[0].body for ring in rings)


def _preview_pair(tmp_path, block, bounds, *, fill, size=64, margin=8):
    """A master carrying bounds, and a preview of it with a painted-in white margin."""

    import numpy as np
    import rasterio
    from PIL import Image
    from rasterio.transform import from_origin

    master = tmp_path / f"{block}_ORTHO_MASTER.tif"
    width = height = size
    cell = (bounds[2] - bounds[0]) / width
    with rasterio.open(
        master,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=3,
        dtype="uint8",
        crs=f"EPSG:{EPSG}",
        transform=from_origin(bounds[0], bounds[3], cell, (bounds[3] - bounds[1]) / height),
    ) as sink:
        sink.write(np.full((3, height, width), 128, dtype="uint8"))

    tile = np.full((size, size, 3), 255, dtype="uint8")
    tile[margin:-margin, margin:-margin] = fill
    previews = tmp_path / "previews"
    previews.mkdir(exist_ok=True)
    Image.fromarray(tile).save(previews / f"{block}_preview.jpg", quality=95)
    return previews


def test_a_preview_background_neither_paints_nor_claims_a_neighbours_ground(tmp_path):
    """A preview paints its nodata white instead of leaving it transparent.

    Treated as ground it paints over the neighbouring block and, worse, claims the ground so no
    later block may fill it - which carves the mosaic into strips separated by white bands.
    """

    # Two blocks side by side whose rectangles overlap across the shared edge.
    left_bounds = (LEFT, TOP - 400.0, LEFT + 400.0, TOP)
    right_bounds = (LEFT + 300.0, TOP - 400.0, LEFT + 700.0, TOP)
    previews = _preview_pair(tmp_path, "blk_B001", left_bounds, fill=(200, 150, 90))
    _preview_pair(tmp_path, "blk_B002", right_bounds, fill=(90, 150, 200))

    built = ts.preview_drape(previews, tmp_path, long_edge=256)
    assert built is not None
    rgb, extent, _skipped = built

    background = ts._is_background(rgb)
    painted = rgb.sum(axis=2) > 0
    # No white survives as if it were ground.
    assert not (background & painted).any(), "preview background was written into the mosaic"
    # Both blocks contributed their own colour.
    flat = rgb[painted]
    assert (flat[:, 0] > flat[:, 2]).any(), "the warm block is missing"
    assert (flat[:, 2] > flat[:, 0]).any(), "the cool block is missing"


def test_bright_ground_is_not_mistaken_for_the_background():
    """Brightly lit rock carries colour; the painted background does not."""

    import numpy as np

    rock = np.full((4, 4, 3), (252, 244, 228), dtype="uint8")
    paper = np.full((4, 4, 3), (253, 253, 252), dtype="uint8")
    assert not ts._is_background(rock).any()
    assert ts._is_background(paper).all()


def test_the_gis_mosaic_writes_background_as_nodata_not_white(tmp_path):
    """A white rectangle in a GIS hides whatever is beneath it; nodata shows through."""

    import numpy as np
    import rasterio

    bounds = (LEFT, TOP - 400.0, LEFT + 400.0, TOP)
    previews = _preview_pair(tmp_path, "blk_B001", bounds, fill=(200, 150, 90))

    destination, (width, height) = ts.write_preview_mosaic(
        previews, tmp_path, tmp_path / "out" / "mosaic.tif", target_epsg=EPSG, cell_m=4.0
    )
    assert destination.is_file()
    with rasterio.open(destination) as raster:
        assert raster.crs.to_epsg() == EPSG
        assert raster.nodata == 0
        assert raster.overviews(1), "a display layer needs overviews to open quickly"
        band = raster.read([1, 2, 3])
        # The block sits where its master says, at the asked cell.
        assert abs(raster.bounds.left - bounds[0]) < 8.0
        assert abs(raster.res[0] - 4.0) < 1.0

    rgb = np.transpose(band, (1, 2, 0))
    painted = rgb.sum(axis=2) > 0
    assert painted.any(), "nothing was written"
    assert not ts._is_background(rgb)[painted].any(), "white background reached the raster"
