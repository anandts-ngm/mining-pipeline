"""One display stretch per quantity kind, and drapes whose transparency follows their data."""

from __future__ import annotations

from types import SimpleNamespace
from xml.etree import ElementTree as ET

import numpy as np
import pytest
from affine import Affine

from mining_pipeline.products import color_ramps, magnetic_maps, map_sheets
from tests.helpers.rasters import write_raster as _write_test_raster

EPSG = 32647


def test_magnitude_stretch_spans_the_2nd_to_98th_percentiles_of_finite_values():
    values = np.r_[np.arange(101, dtype=float), np.nan, np.inf]
    assert color_ramps.stretch_limits(values) == pytest.approx((2.0, 98.0))
    assert color_ramps.stretch_limits(values, "elevation") == pytest.approx((2.0, 98.0))


def test_signed_stretch_is_the_magnitude_span_widened_symmetrically_about_zero():
    values = np.r_[np.linspace(-20.0, 0.0, 50), np.linspace(0.0, 300.0, 50)]
    low, high = color_ramps.stretch_limits(values)
    signed = color_ramps.stretch_limits(values, "signed")
    assert signed[0] == -signed[1]
    assert signed[1] == pytest.approx(max(abs(low), abs(high)))
    # A signed stretch never clips harder than a magnitude stretch of the same values.
    assert signed[0] <= low and signed[1] >= high


def test_empty_and_flat_fields_still_get_a_usable_span():
    assert color_ramps.stretch_limits([]) == (0.0, 1.0)
    assert color_ramps.stretch_limits([np.nan], "signed") == (-1.0, 1.0)
    low, high = color_ramps.stretch_limits(np.full(10, 42.0))
    assert low == 42.0 and high > low
    assert color_ramps.stretch_limits(np.zeros(10), "signed") == (-1.0, 1.0)


def test_vector_and_raster_styles_share_the_stretch():
    import geopandas as gpd
    from shapely.geometry import Point

    from mining_pipeline.products import qgis_project

    values = np.r_[np.linspace(-20.0, 0.0, 50), np.linspace(0.0, 300.0, 50)]
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"residual_nt": values},
        geometry=[Point(float(index), 0.0) for index in range(len(values))],
        crs=f"EPSG:{EPSG}",
    )
    document = qgis_project.value_style(frame, "residual_nt", quantity="residual_nt")
    ranges = ET.fromstring(document.split("\n", 1)[-1]).findall(".//range")
    low, high = color_ramps.stretch_limits(values, "signed")
    assert float(ranges[0].get("lower", "nan")) == pytest.approx(low)
    assert float(ranges[-1].get("upper", "nan")) == pytest.approx(high)


def _plane(rows: int, columns: int, slope: tuple[float, float]) -> np.ndarray:
    """Elevation (m) on 20 m cells rising ``slope`` metres per metre along rows and columns."""

    row_slope, column_slope = slope
    return np.add.outer(np.arange(rows) * row_slope, np.arange(columns) * column_slope) * 20.0


def _bright_slope() -> tuple[float, float]:
    """A sunlit plane whose hillshade lands exactly on the atlas background grey."""

    # On a north-up grid, elevation rising along both rows (southward) and columns (eastward) is a
    # slope facing north-west, which the default 315-degree light shades brightest; some steepness
    # of it shades to exactly the background grey.
    for gradient in np.linspace(0.01, 2.0, 2000):
        slope = (gradient, gradient)
        shade = map_sheets.hillshade(_plane(8, 8, slope), 20.0)[4, 4]
        if round(120 + shade * 135) == magnetic_maps.BACKGROUND[0]:
            return slope
    raise AssertionError("no plane gives the background grey")


def _sloping_dem(path, *, rises_towards: str) -> None:
    """A north-up GeoTIFF on 20 m cells: a plane rising 0.5 m per metre both along the east and
    along the north component of one diagonal compass point, a 35.3-degree slope."""

    east, north = {"south-east": (1.0, -1.0), "north-west": (-1.0, 1.0)}[rises_towards]
    rows, columns = np.mgrid[:40, :40]
    # Row 0 is the northern edge, so northing falls as the row index grows.
    elevation = 2_000.0 + 0.5 * 20.0 * (east * columns - north * rows)
    _write_test_raster(
        path,
        width=40,
        height=40,
        count=1,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=Affine(20.0, 0.0, 500_000.0, 0.0, -20.0, 5_000_800.0),
        nodata=np.nan,
        values=elevation.astype("float32"),
        indexes=1,
    )


def test_dem_underlay_lights_the_slope_facing_the_light(tmp_path):
    """Lit from the north-west at 45 degrees, a 35.3-degree slope facing north-west is bright.

    Its normal is 9.7 degrees from the light, so its illumination is cos(9.7) = 0.986; the
    opposite slope gets cos(80.3) = 0.169. The atlas once swapped the gradient's east and north
    components, which lit the map from the south-east and inverted the relief.
    """

    extent = SimpleNamespace(xmin=500_000.0, ymin=5_000_000.0, xmax=500_800.0, ymax=5_000_800.0)
    grey = {}
    for facing, rises in (("north-west", "south-east"), ("south-east", "north-west")):
        path = tmp_path / f"faces_{facing}.tif"
        _sloping_dem(path, rises_towards=rises)
        underlay = magnetic_maps._underlay_image(magnetic_maps.AtlasContext(dem=path), extent, EPSG)
        assert underlay is not None
        image, ground = underlay
        # The terrain's own 20 m cells, all 40 by 40 of them, over the ground they cover.
        assert (image.width, image.height) == (40, 40)
        assert ground == (500_000.0, 5_000_000.0, 500_800.0, 5_000_800.0)
        rgb = np.frombuffer(image.rgb, dtype=np.uint8).reshape(image.height, image.width, 3)
        grey[facing] = int(np.median(rgb[5:-5, 5:-5, 0]))
    expected = {"north-west": 0.986, "south-east": 0.169}
    for facing, shade in expected.items():
        assert grey[facing] == pytest.approx(120 + 135 * shade, abs=1.0)


def _geographic(path, values) -> None:
    """``values`` on 0.00025-degree cells from 98.0 E, 46.0 N, as GEDTM30 is stored."""

    rows, columns = values.shape
    _write_test_raster(
        path, values.astype("float32"), crs="EPSG:4326", nodata=np.nan,
        transform=Affine(0.00025, 0.0, 98.0, 0.0, -0.00025, 46.0), width=columns, height=rows,
        count=1, dtype="float32", indexes=1,
    )  # fmt: skip


def _frame_of(path, epsg: int, inset: float):
    from rasterio.warp import transform_bounds

    west, south, east, north = transform_bounds("EPSG:4326", f"EPSG:{epsg}", *_bounds(path))
    return (west + inset, east - inset, south + inset, north - inset)


def _bounds(path):
    import rasterio

    with rasterio.open(path) as dataset:
        return dataset.bounds


def test_an_image_shaded_by_the_terrain_takes_the_shade_interpolated_bilinearly_at_its_pixels(
    tmp_path,
):
    """The satellite background and the 3-D view's natural colour are shaded on their own
    pixels. The heights are shaded on the terrain's own cells, never resampled first, and the
    shade, a picture, is interpolated bilinearly at each pixel's centre: at a terrain cell's
    centre the cell's own shade, between two centres the mean of theirs, never beyond them."""

    path = tmp_path / "rough.tif"
    heights = 2_000.0 + 30.0 * np.random.default_rng(5).random((40, 40))
    _write_test_raster(
        path, heights.astype("float32"), crs=f"EPSG:{EPSG}", nodata=np.nan,
        transform=Affine(20.0, 0.0, 500_000.0, 0.0, -20.0, 5_000_800.0), width=40, height=40,
        count=1, dtype="float32", indexes=1,
    )  # fmt: skip
    frame = (500_040.0, 500_760.0, 5_000_040.0, 5_000_760.0)
    relief = map_sheets.terrain_relief(path, frame, EPSG)
    assert relief is not None
    cells = relief.shade[2:-2, 2:-2]
    # 36 pixels of 20 m centred on the cells' centres, then 72 of 10 m, every other one between
    # two cells' centres.
    on_centres = map_sheets.frame_hillshade(path, frame, EPSG, pixels=36)
    assert on_centres is not None and np.allclose(on_centres, cells)
    x = 500_050.0 + 20.0 * np.arange(35) + 10.0
    between = relief.at(x, np.full(35, 5_000_750.0))
    assert between == pytest.approx((cells[0, :-1] + cells[0, 1:]) / 2)
    shade = map_sheets.frame_hillshade(path, frame, EPSG, pixels=144)
    assert shade is not None and shade.shape == (144, 144)
    assert np.nanmin(shade) >= np.nanmin(relief.shade) and np.nanmax(shade) <= np.nanmax(
        relief.shade
    )


def test_a_latitude_longitude_raster_keeps_every_cell_when_moved_onto_the_map(tmp_path):
    """GEDTM30's 0.00025-degree cells are 19 by 28 m this far north; moved onto squares of about
    their own size, one column in ten went missing. Every cell inside the frame keeps a place."""

    path = tmp_path / "cells.tif"
    _geographic(path, np.arange(60 * 80, dtype=float).reshape(60, 80))
    frame = _frame_of(path, EPSG, 200.0)
    read = map_sheets.raster_window(path, [1], frame, EPSG)
    assert read is not None
    values, (west, east, south, north) = read
    assert west <= frame[0] and east >= frame[1] and south <= frame[2] and north >= frame[3]
    from pyproj import Transformer

    to_degrees = Transformer.from_crs(EPSG, 4326, always_xy=True)
    corners = to_degrees.transform([frame[0], frame[1]], [frame[3], frame[2]])
    first_column = int((corners[0][0] - 98.0) / 0.00025) + 1
    last_column = int((corners[0][1] - 98.0) / 0.00025) - 1
    first_row = int((46.0 - corners[1][0]) / 0.00025) + 1
    last_row = int((46.0 - corners[1][1]) / 0.00025) - 1
    inside = {
        row * 80 + column
        for row in range(first_row, last_row + 1)
        for column in range(first_column, last_column + 1)
    }
    assert inside <= set(np.unique(values[0][np.isfinite(values[0])]).astype(int))


def test_a_picture_is_moved_between_coordinate_systems_bilinearly_and_data_cell_for_cell(
    tmp_path,
):
    """Moved from latitude and longitude onto the map, data keep the values of their cells and
    nothing between them; a picture (the hillshade, a natural colour) is interpolated
    bilinearly, between its cells' values and never beyond them."""

    from mining_pipeline.products.image_kinds import ImageKind

    path = tmp_path / "cells.tif"
    source = np.arange(60 * 80, dtype=float).reshape(60, 80)
    _geographic(path, source)
    frame = _frame_of(path, EPSG, 200.0)
    data = map_sheets.raster_window(path, [1], frame, EPSG)
    picture = map_sheets.raster_window(path, [1], frame, EPSG, kind=ImageKind.PICTURE)
    assert data is not None and picture is not None
    held = data[0][np.isfinite(data[0])]
    assert set(np.unique(held)) <= set(source.ravel())
    blended = picture[0][np.isfinite(picture[0])]
    assert not set(np.unique(blended)) <= set(source.ravel())
    assert source.min() <= blended.min() and blended.max() <= source.max()


def test_a_latitude_longitude_terrain_is_shaded_on_the_ground_where_it_is_stored(tmp_path):
    """A 35.3-degree slope facing the north-west sun reads 0.986 however its cells are stored:
    in degrees, each cell's width and height on the ground set the gradient."""

    from pyproj import Geod

    geod = Geod(ellps="WGS84")
    across = geod.inv(98.0075, 45.9925, 98.00775, 45.9925)[2]
    down = geod.inv(98.0075, 45.9925, 98.0075, 45.99225)[2]
    rows, columns = np.mgrid[:60, :60]
    path = tmp_path / "slope.tif"
    _geographic(path, 2_000.0 + 0.5 * (columns * across) + 0.5 * (rows * down))
    relief = map_sheets.terrain_relief(path, _frame_of(path, EPSG, 300.0), EPSG)
    assert relief is not None
    assert float(np.nanmedian(relief.shade)) == pytest.approx(0.986, abs=0.01)


@pytest.mark.parametrize("azimuth", [0.0, 45.0, 90.0, 135.0, 225.0, 315.0])
def test_atlas_and_terrain_hillshades_shade_one_surface_alike(azimuth):
    """The atlas underlay and the terrain stack (drill packages) use one illumination."""

    from mining_pipeline.core.terrain import dem

    rows, columns = np.mgrid[:30, :30]
    elevation = 1_000.0 + 40.0 * np.sin(columns / 4.0) * np.cos(rows / 6.0) + 3.0 * rows
    atlas = map_sheets.hillshade(elevation, 10.0, azimuth=azimuth)
    terrain = dem.hillshade(elevation, 10.0, 10.0, azimuth=azimuth).astype(float) / 255.0
    inner = (slice(1, -1), slice(1, -1))
    assert np.abs(atlas[inner] - terrain[inner]).max() <= 1.0 / 255.0 + 1e-9


def test_voxel_percentile_classes_follow_the_susceptibility_ramp(tmp_path):
    import geopandas as gpd
    from shapely.geometry import Point

    from mining_pipeline.products import magnetics

    package = tmp_path / "scope_Inversion_Voxels_v01.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "susceptibility_percentile": [96.0, 99.95],
            "scalar_sensitivity_percentile": [80.0, 90.0],
            "cell_dx_m": [25.0, 25.0],
            "cell_dy_m": [25.0, 25.0],
            "cell_dz_m": [12.5, 12.5],
        },
        geometry=[Point(0.0, 0.0), Point(25.0, 0.0)],
        crs=f"EPSG:{EPSG}",
    ).to_file(package, layer="inversion_voxels", driver="GPKG")

    _subset, style = magnetics._voxel_qgis_display(((package, "voxels"),), model_kind="scalar")

    colours = [rule.color for rule in style.color_rules]
    expected = [
        ",".join(
            str(round(channel * 255)) for channel in color_ramps.sample("susceptibility", position)
        )
        + ",255"
        for position in (0.0, 0.25, 0.5, 0.75, 1.0)
    ]
    assert colours == expected
    # The geophysics rainbow: its most magnetic colour is the magenta peak.
    assert colours[-1] == "184,38,161,255"


def test_a_terrain_stored_in_feet_or_decimetres_shades_as_the_same_ground_in_metres(tmp_path):
    """The relief reads heights in metres through the terrain's band scale, offset and declared
    unit (``raster_writers.read_elevation``); read as stored, a terrain in feet would shade 3.28
    times steeper than the same ground in metres."""

    heights = 2_000.0 + 30.0 * np.random.default_rng(7).random((40, 40))
    transform = Affine(20.0, 0.0, 500_000.0, 0.0, -20.0, 5_000_800.0)
    stored = {
        "m": (heights, [1.0], "m"),
        "ft": (heights / 0.3048, [1.0], "ft"),
        "dm": (heights * 10.0, [0.1], "m"),
    }
    paths = {
        name: _write_test_raster(
            tmp_path / f"{name}.tif",
            values.astype("float64"),
            crs=f"EPSG:{EPSG}",
            transform=transform,
            scales=scales,
            offsets=[0.0],
            units=unit,
        )  # fmt: skip
        for name, (values, scales, unit) in stored.items()
    }
    frame = (500_040.0, 500_760.0, 5_000_040.0, 5_000_760.0)
    reference = map_sheets.terrain_relief(paths["m"], frame, EPSG)
    assert reference is not None
    for path in (paths["ft"], paths["dm"]):
        relief = map_sheets.terrain_relief(path, frame, EPSG)
        assert relief is not None
        assert np.allclose(relief.shade, reference.shade, equal_nan=True)
