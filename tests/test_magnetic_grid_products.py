"""The 2-D magnetic grid suite: edge detectors, second derivative, pseudo-gravity, their colour
styles and tags, and the PNG map sheets, checked on synthetic sources at the pole."""

from __future__ import annotations

import json

import numpy as np
import pytest

from mining_pipeline.core.magnetics import interpretation
from mining_pipeline.products import color_ramps, magnetic_grids, map_sheets

EPSG = 32649
SPACING = 10.0
HALF = 635.0
EDGE = 200.0


def _axes():
    coordinates = np.arange(-HALF, HALF + SPACING / 2, SPACING)
    return coordinates, coordinates


def _grid(values, eastings, northings):
    import xarray as xr

    return xr.DataArray(
        values, coords={"northing": northings, "easting": eastings}, dims=("northing", "easting")
    )


def _prism_field(height: float = 0.0, *, top: float = -20.0):
    """TMI of a 400 m square vertical prism at the pole, magnetised along the vertical field."""

    hm = pytest.importorskip("harmonica")
    eastings, northings = _axes()
    xx, yy = np.meshgrid(eastings, northings)
    prism = [-EDGE, EDGE, -EDGE, EDGE, -500.0, top]
    field = hm.prism_magnetic(
        (xx, yy, np.full_like(xx, height)),
        [prism],
        (np.array([0.0]), np.array([0.0]), np.array([-1.0])),
        field="b",
    )
    return _grid(hm.total_field_anomaly(field, 90.0, 0.0), eastings, northings)


def _dipole_field(depth: float = 120.0, *, centre=(60.0, -40.0)):
    hm = pytest.importorskip("harmonica")
    eastings, northings = _axes()
    xx, yy = np.meshgrid(eastings, northings)
    b_e, b_n, b_u = hm.dipole_magnetic(
        (xx.ravel(), yy.ravel(), np.zeros(xx.size)),
        (centre[0], centre[1], -depth),
        np.array([0.0, 0.0, -2.0e7]),
        field="b",
    )
    tmi = hm.total_field_anomaly((b_e, b_n, b_u), 90.0, 0.0).reshape(xx.shape)
    return _grid(tmi, eastings, northings)


def _interior(array, margin: int = 16):
    return np.asarray(array)[margin:-margin, margin:-margin]


def test_tdx_and_theta_stay_in_their_ranges_and_peak_over_the_prism_edge():
    products = interpretation.derivative_products(_prism_field())
    eastings, _ = _axes()
    centre = len(eastings) // 2
    tdx = np.asarray(products["horizontal_tilt_angle"])
    theta = np.asarray(products["theta_map"])

    assert np.nanmin(tdx) >= 0.0 and np.nanmax(tdx) <= 90.0
    assert np.nanmin(theta) >= 0.0 and np.nanmax(theta) <= 1.0
    profile_tdx, profile_theta = tdx[centre], theta[centre]
    for half in (slice(0, centre), slice(centre, None)):
        edge = abs(eastings[half][np.argmax(profile_theta[half])])
        assert abs(edge - EDGE) <= 1.5 * SPACING
        assert abs(abs(eastings[half][np.argmax(profile_tdx[half])]) - EDGE) <= 1.5 * SPACING
    # Over the middle of the body the vertical derivative dominates: both measures are low.
    assert profile_tdx[centre] < 10.0 and profile_theta[centre] < 0.2
    # A cell centre rarely falls exactly where the vertical derivative changes sign, so the
    # sampled peak sits a little short of 90 degrees and 1.
    assert np.max(profile_tdx) > 75.0 and np.max(profile_theta) > 0.95
    assert np.nanmax(tdx) > 89.0 and np.nanmax(theta) > 0.999
    # TDX and theta are one quantity on two scales: cos(theta) = sin(TDX).
    np.testing.assert_allclose(np.sin(np.radians(tdx)), theta, atol=1e-9)


def test_second_vertical_derivative_matches_differences_of_the_first_between_heights():
    step = 5.0
    above = interpretation.derivative_products(_prism_field(step, top=-60.0))
    below = interpretation.derivative_products(_prism_field(-step, top=-60.0))
    here = interpretation.derivative_products(_prism_field(0.0, top=-60.0))
    # The first derivative is taken downward, so the difference upward between heights is minus
    # the second derivative.
    finite_difference = -(
        np.asarray(above["first_vertical_derivative"])
        - np.asarray(below["first_vertical_derivative"])
    ) / (2 * step)
    second = np.asarray(here["second_vertical_derivative"])

    expected, computed = _interior(finite_difference), _interior(second)
    assert np.corrcoef(expected.ravel(), computed.ravel())[0, 1] > 0.995
    relative = np.sqrt(np.mean((expected - computed) ** 2)) / np.sqrt(np.mean(expected**2))
    assert relative < 0.08


def test_pseudo_gravity_of_an_induced_pole_anomaly_peaks_over_its_source():
    hm = pytest.importorskip("harmonica")
    centre = (60.0, -40.0)
    products = interpretation.derivative_products(
        _dipole_field(centre=centre), inclination_deg=90.0, declination_deg=0.0
    )
    eastings, northings = _axes()
    pseudo = np.asarray(products["pseudo_gravity"])
    row, column = np.unravel_index(np.argmax(pseudo), pseudo.shape)

    assert abs(eastings[column] - centre[0]) <= SPACING
    assert abs(northings[row] - centre[1]) <= SPACING
    assert pseudo[row, column] > 0 and np.isfinite(pseudo).all()
    # Differentiating the integral downward gives the reduced field back (less its mean).
    reduced = np.asarray(products["reduced_to_pole"])
    recovered = -np.asarray(hm.derivative_upward(products["pseudo_gravity"]))
    assert np.corrcoef(_interior(recovered).ravel(), _interior(reduced).ravel())[0, 1] > 0.99


def test_pseudo_gravity_needs_the_reduction_to_the_pole():
    products = interpretation.derivative_products(_dipole_field())
    assert "reduced_to_pole" not in products and "pseudo_gravity" not in products
    assert list(products) == interpretation.derivative_product_names(reduced_to_pole=False)


def test_vertical_integral_leaves_the_zero_wavenumber_out():
    eastings, northings = _axes()
    flat = _grid(np.full((len(northings), len(eastings)), 7.0), eastings, northings)
    assert np.allclose(np.asarray(interpretation._vertical_integral(flat)), 0.0)


def test_merged_derivatives_keep_the_merged_outline_and_reduce_to_the_pole():
    import geopandas as gpd
    from affine import Affine

    from mining_pipeline.core.magnetics.contracts import CampaignSettings

    field = np.asarray(_dipole_field())
    field[:20, :] = np.nan
    field[:, -15:] = np.nan
    eastings, northings = _axes()
    x0, y0 = 600_000.0, 5_100_000.0
    transform = Affine(SPACING, 0.0, x0 + eastings[0] - 5, 0.0, -SPACING, y0 + northings[-1] + 5)
    readings = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"igrf_inclination_deg": [65.0, 65.2], "igrf_declination_deg": [-2.0, -2.1]},
        geometry=gpd.points_from_xy([x0, x0 + 100.0], [y0, y0 + 100.0]),
        crs=EPSG,
    )
    grids, metrics = interpretation.merged_derivative_products(
        {"field": field, "transform": transform},
        readings,
        None,
        CampaignSettings(target_epsg=EPSG),
    )

    assert set(grids) == set(
        interpretation.derivative_product_names((25.0, 50.0, 100.0), reduced_to_pole=True)
    )
    for name, values in grids.items():
        assert np.isnan(values[:20]).all() and np.isnan(values[:, -15:]).all(), name
        assert np.isfinite(values[25:-20, 5:-20]).all(), name
    assert metrics["merged_rtp_computed"] == 1
    assert json.loads(metrics["merged_rtp_field_basis"])["declination_reference"] == (
        "projected grid north"
    )


def test_vertical_derivatives_and_tilt_are_positive_over_the_source_and_tilt_zero_at_edges():
    products = interpretation.derivative_products(_prism_field(top=-60.0))
    eastings, _ = _axes()
    centre = len(eastings) // 2
    first = np.asarray(products["first_vertical_derivative"])[centre]
    second = np.asarray(products["second_vertical_derivative"])[centre]
    tilt = np.asarray(products["tilt_derivative"])[centre]
    over = np.abs(eastings) < EDGE / 2

    assert (first[over] > 0).all() and (tilt[over] > 0).all()
    assert second[centre] > 0
    # Over the edge the tilt crosses zero; outside the body it is negative.
    for half in (slice(0, centre), slice(centre, None)):
        crossing = eastings[half][np.argmin(np.abs(tilt[half]))]
        assert abs(abs(crossing) - EDGE) <= 3 * SPACING
    assert tilt[np.abs(eastings) > EDGE + 150].max() < 0


def test_euler_depths_are_unchanged_by_the_downward_derivative_convention():
    from mining_pipeline.core.magnetics import euler

    hm = pytest.importorskip("harmonica")
    field = _dipole_field(depth=80.0)
    products = interpretation.derivative_products(field)
    eastings, northings = _axes()
    terrain = lambda e, n: np.zeros(np.shape(e))  # noqa: E731
    convention = euler.solutions_for_grids(
        {name: np.asarray(products[name]) for name in products},
        eastings,
        northings,
        plane_elevation_m=0.0,
        terrain_of=terrain,
        structural_indices=(3.0,),
    )
    # The same solutions from harmonica's upward derivative passed straight to the solver.
    upward = np.asarray(hm.derivative_upward(field))
    direct = euler.euler_solutions(
        np.asarray(field), eastings, northings, vertical_derivative_up=upward, structural_index=3.0
    )
    assert len(convention) == len(direct) > 0
    np.testing.assert_allclose(
        np.sort(convention["depth_below_plane_m"]),
        np.sort([row["depth_below_plane_m"] for row in direct]),
        rtol=0.05,
    )
    assert float(convention["depth_below_plane_m"].median()) == pytest.approx(80.0, rel=0.2)


def test_euler_reads_a_draped_surface_under_each_solution():
    from mining_pipeline.core.magnetics import euler

    field = _dipole_field(depth=80.0, centre=(-200.0, 0.0)) + _dipole_field(
        depth=80.0, centre=(200.0, 0.0)
    )
    products = interpretation.derivative_products(field)
    eastings, northings = _axes()
    surface = np.full(np.shape(field), 1_000.0)
    surface[:, eastings > 0] = 1_050.0
    solutions = euler.solutions_for_grids(
        {name: np.asarray(products[name]) for name in products},
        eastings,
        northings,
        plane_elevation_m=surface,
        terrain_of=lambda e, n: np.full(np.shape(e), 995.0),
        structural_indices=(3.0,),
    )
    east = solutions["easting"].to_numpy(float) > 5
    west = solutions["easting"].to_numpy(float) < -5
    assert east.any() and west.any()
    assert (solutions.loc[east, "plane_elevation_m"] == 1_050.0).all()
    assert (solutions.loc[west, "plane_elevation_m"] == 1_000.0).all()
    np.testing.assert_allclose(
        solutions["source_elevation_m"],
        solutions["plane_elevation_m"] - solutions["depth_below_plane_m"],
    )


def test_a_draped_surface_follows_smoothed_terrain_and_stays_above_the_sources():
    import pandas as pd

    eastings = np.arange(5.0, 400.0, 10.0)
    xx, yy = np.meshgrid(eastings, eastings)

    def terrain(e, n):
        # A 30 m staircase, as a nearest-cell sample of a 30 m DEM would give.
        return 1_000.0 + 10.0 * np.floor(np.asarray(e) / 30.0)

    terrain.resolution_m = 30.0  # ty: ignore[unresolved-attribute]
    readings = pd.DataFrame(
        {
            "easting_m": [100.0, 300.0],
            "northing_m": [200.0, 200.0],
            # The second reading was flown 120 m above the ground, over a valley.
            "altitude_m": [terrain(100.0, 0) + 30.0, terrain(300.0, 0) + 120.0],
        }
    )
    elevation, raised = interpretation.prediction_surface(
        xx, yy, terrain_of=terrain, clearance_m=30.0, readings=readings, source_depth_m=40.0
    )
    steps = np.diff(elevation[20, :15])
    assert steps.max() < 10.0, "the staircase is smoothed"
    assert raised > 0
    floor = readings["altitude_m"].iloc[1] - 20.0
    assert (elevation[:, eastings > 250] >= floor - 1e-9).all()
    assert np.allclose(
        elevation[:, 10:13] - (1_000.0 + 10.0 * np.floor(xx[:, 10:13] / 30)), 30, atol=6
    )


@pytest.mark.parametrize(
    ("name", "normalization", "palette", "limits"),
    [
        ("residual_tmi", "linear", "magnetic_field", None),
        ("reduced_to_pole", "linear", "magnetic_field", None),
        ("first_vertical_derivative", "symmetric", "signed_geophysics", None),
        ("second_vertical_derivative", "symmetric", "signed_geophysics", None),
        ("pseudo_gravity", "symmetric", "signed_geophysics", None),
        ("upward_50m", "linear", "magnetic_field", None),
        ("horizontal_gradient", "linear", "magnetic_field", None),
        ("analytic_signal", "linear", "magnetic_field", None),
        ("tilt_derivative", "symmetric", "signed_geophysics", (-90.0, 90.0)),
        ("horizontal_tilt_angle", "linear", "magnitude", (0.0, 90.0)),
        ("theta_map", "linear", "magnitude", (0.0, 1.0)),
    ],
)
def test_every_grid_has_a_registered_colour_style(name, normalization, palette, limits):
    values = np.linspace(0.1, 0.7, 50) if limits is not None else np.linspace(-3.0, 5.0, 50)
    scale = magnetic_grids.scale(name, values)

    assert scale.normalization == normalization
    assert scale.palette == palette
    assert scale.unit == interpretation.grid_product(name).unit
    if limits is not None:
        assert (scale.minimum, scale.maximum) == limits
        assert scale.limits_basis == color_ramps.PHYSICAL_LIMITS_BASIS
    else:
        assert "percentile" in scale.limits_basis
    assert color_ramps.color_scale_from_dict(scale.as_dict()) == scale


def test_fields_with_a_datum_take_the_rainbow_on_their_percentile_stretch():
    values = np.linspace(-160.0, -25.0, 200)
    scale = magnetic_grids.scale("residual_tmi", values)
    # A block below the reference field's zero is drawn across the whole rainbow, its values
    # unshifted: the stretch is the 2nd-98th percentiles, with no centre.
    low, high = np.percentile(values, color_ramps.STRETCH_PERCENTILES)
    assert (scale.minimum, scale.maximum) == pytest.approx((low, high))
    assert scale.as_dict()["center"] is None and "percentile" in scale.limits_basis
    ends = color_ramps.colourize([low, high], scale)[:, :3]
    np.testing.assert_array_equal(ends, color_ramps.lut("magnetic_field", 257)[[0, 256]])
    tags = magnetic_grids.grid_tags("residual_tmi", values)
    assert "colour_center" not in tags and "geophysics rainbow" in tags["colour_style"]
    # The QGIS style carries the same scale.
    from mining_pipeline.products import qgis_project

    assert qgis_project.style_from_scale(scale).color_scale == scale


def test_grid_tags_state_quantity_unit_definition_reference_and_style():
    for name in interpretation.derivative_product_names((25.0,), reduced_to_pole=True):
        tags = magnetic_grids.grid_tags(name)
        assert tags["product"] == name
        for key in ("quantity", "units", "definition", "method", "reference", "colour_style"):
            assert tags[key], (name, key)
        assert tags["colour_style_version"] == color_ramps.STYLE_VERSION
    assert magnetic_grids.grid_tags("second_vertical_derivative")["units"] == "nT/m²"
    assert "THDR/|AS|" in magnetic_grids.grid_tags("theta_map")["definition"]
    assert magnetic_grids.grid_tags("horizontal_tilt_angle")["colour_limits"] == "0,90"
    assert "not mGal" in magnetic_grids.grid_tags("pseudo_gravity")["definition"]


def test_campaign_rasters_are_recognised_by_product_and_ordered_by_the_registry():
    from pathlib import Path

    names = [
        "X_Phase11_Magnetic_upward_100m_v01.tif",
        "X_Phase11_Magnetic_theta_map_v01.tif",
        "X_Phase11_Magnetic_upward_25m_v01.tif",
        "X_Phase11_Magnetic_tilt_derivative_v01.tif",
        "X_Phase11_Magnetic_horizontal_tilt_angle_v01.tif",
        "X_Phase11_Magnetic_Merged_residual_tmi_v01.tif",
    ]
    products = [magnetic_grids.product_of(Path(name)) for name in names]
    assert products == [
        "upward_100m",
        "theta_map",
        "upward_25m",
        "tilt_derivative",
        "horizontal_tilt_angle",
        "residual_tmi",
    ]
    assert sorted((name or "" for name in products), key=magnetic_grids.order_key) == [
        "residual_tmi",
        "tilt_derivative",
        "horizontal_tilt_angle",
        "theta_map",
        "upward_25m",
        "upward_100m",
    ]
    assert magnetic_grids.product_of(Path("X_Magnetic_Merged_Distance_To_Reading_v01.tif")) is None


def test_map_sheets_are_a4_pngs_with_the_shared_colour_bar(tmp_path):
    import geopandas as gpd
    from affine import Affine
    from PIL import Image
    from shapely.geometry import box

    products = {
        name: np.asarray(values)
        for name, values in interpretation.derivative_products(
            _dipole_field(), inclination_deg=90.0, declination_deg=0.0
        ).items()
    }
    eastings, northings = _axes()
    x0, y0 = 600_000.0, 5_100_000.0
    transform = Affine(SPACING, 0.0, x0 + eastings[0] - 5, 0.0, -SPACING, y0 + northings[-1] + 5)
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["MAG-B01", "MAG-B02"]},
        geometry=[box(x0 - 500, y0 - 500, x0 + 300, y0 + 500), box(x0 + 2e4, y0, x0 + 3e4, y0 + 1)],
        crs=EPSG,
    )
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]}, geometry=[box(x0 - 900, y0 - 900, x0 + 900, y0 + 900)], crs=EPSG
    )
    selected = {name: products[name] for name in ("residual_tmi", "theta_map")}
    outputs = magnetic_grids.write_map_sheets(
        tmp_path,
        "SYN",
        project_name="Synthetic",
        run_id="run-1",
        epsg=EPSG,
        boundary=boundary,
        scopes=magnetic_grids.block_scopes(selected, transform, coverage, label="Airborne block"),
    )

    sheets = [path for path in outputs if path.suffix == ".png"]
    # The second block lies off the grid, so it has nothing to draw and gets no sheet.
    assert [path.name for path in sheets] == [
        "MAG-B01_01_residual_tmi.png",
        "MAG-B01_02_theta_map.png",
    ]
    assert all(path.parent == magnetic_grids.sheet_directory(tmp_path, "SYN") for path in sheets)
    methods = json.loads((sheets[0].parent / "Map_Methods.json").read_text(encoding="utf-8"))
    records = {record["product"]: record for record in methods["sheets"]}
    assert records["theta_map"]["color_scale"]["minimum"] == 0.0
    assert records["theta_map"]["color_scale"]["maximum"] == 1.0
    assert records["residual_tmi"]["color_scale"]["palette_name"] == "geophysics rainbow"
    assert set(methods["palettes"]) == {"geophysics rainbow", "cividis"}
    # Each grid is drawn between its cell centres and contoured at the interval the processing
    # standard's rule gives its colour stretch (the owner's decision of 2 December 2026).
    from mining_pipeline.products import between_centres

    stretch = records["residual_tmi"]["color_scale"]
    assert records["residual_tmi"]["contours"]["interval"] == between_centres.nice_interval(
        stretch["minimum"], stretch["maximum"]
    )
    assert records["residual_tmi"]["contours"]["levels"] > 0
    assert methods["drawing"] == magnetic_grids.BETWEEN_CENTRES_NOTE
    assert "owner" not in methods["drawing"]

    for sheet, record in zip(sheets, methods["sheets"], strict=True):
        with Image.open(sheet) as image:
            assert image.size == (2338, 1654)
            pixels = np.asarray(image.convert("RGB")).astype(int)
        ramp = color_ramps.lut(record["color_scale"]["palette"], 257).astype(int)
        # The colour bar sits at figure x 0.715-0.743, y 0.48-0.86 (from the bottom); its top
        # and bottom rows carry the ramp's ends exactly as the map was coloured.
        column = int(0.729 * 2338)
        top, bottom = int((1 - 0.8585) * 1654), int((1 - 0.4815) * 1654)
        expected_top, expected_bottom = ramp[-1], ramp[0]
        assert np.abs(pixels[top, column] - expected_top).max() <= 6
        assert np.abs(pixels[bottom, column] - expected_bottom).max() <= 6


def test_equivalent_sources_sit_at_least_one_line_spacing_below_the_readings():
    from mining_pipeline.core.magnetics.contracts import CampaignSettings

    settings = CampaignSettings(target_epsg=EPSG)
    assert interpretation.equivalent_source_depth(settings) == 20.0
    assert interpretation.equivalent_source_depth(settings, 90.9) == pytest.approx(90.9)
    assert interpretation.equivalent_source_depth(settings, 12.0) == 20.0
    assert interpretation.equivalent_source_depth(settings, float("nan")) == 20.0


def test_a_block_note_goes_on_that_blocks_sheets_only():
    import geopandas as gpd
    from affine import Affine
    from shapely.geometry import box

    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["MAG-B01", "MAG-B02"]}, geometry=[box(0, 0, 1, 1), box(2, 0, 3, 1)], crs=EPSG
    )

    first, second = magnetic_grids.block_scopes(
        {"residual_tmi": np.zeros((2, 2))},
        Affine(1.0, 0.0, 0.0, 0.0, -1.0, 2.0),
        coverage,
        label="Airborne block",
        notes=("Shared.",),
        block_notes={"MAG-B01": "Tie-line levelling partly accepted."},
    )

    assert first.notes == ("Shared.", "Tie-line levelling partly accepted.")
    assert second.notes == ("Shared.",)


def test_a_grid_sheet_draws_its_field_between_cell_centres_with_its_contours():
    """A grid's sheet draws it interpolated between its cell centres, not as blocks, and its
    contours over it: dark lines at the stated interval, the index contours heavier and labelled,
    a signed grid's below zero dashed, none entering a blank cell."""

    import shapely
    from shapely.geometry import box

    from mining_pipeline.core.magnetics.interpretation import grid_product

    x = np.linspace(-1.0, 1.0, 24)
    values = 300.0 * np.exp(-(x[None, :] ** 2 + x[:, None] ** 2) * 3.0) - 60.0
    values[:4, :4] = np.nan
    extent = (0.0, 240.0, 0.0, 240.0)
    scale = magnetic_grids.scale("residual_tmi", values)
    figure, axes = magnetic_grids.draw_sheet(
        values=values, extent=extent, product=grid_product("residual_tmi"), colour_scale=scale,
        boundary=[], outline=box(0.0, 0.0, 240.0, 240.0), outline_label="coverage",
        header="Synthetic", footer="", status_note="", epsg=EPSG,
    )  # fmt: skip
    (image,) = axes.get_images()
    # The 10 m cells are drawn as several squares each, interpolated between their centres.
    assert image.get_array().shape[0] > values.shape[0]
    contours = magnetic_grids.grid_contours(values, extent, scale, product="residual_tmi")
    assert contours.interval and contours.lines
    blank = box(0.0, 200.0, 40.0, 240.0)
    for level, index, geometry in contours.lines:
        assert shapely.intersection(geometry, blank.buffer(-1e-6)).length == 0.0
        assert index == (round(level / contours.interval) % 5 == 0)
    assert any(level < 0 for level, _index, _geometry in contours.lines)
    labels = {text.get_text() for text in axes.texts}
    assert {map_sheets.tick_label(level) for level, index, _ in contours.lines if index} & labels
    legend = [text.get_text() for text in figure.legends[0].get_texts()]
    interval = map_sheets.plain_number(contours.interval)
    assert f"Contour every {interval} nT" in legend
    notes = " ".join(text.get_text() for text in figure.texts).replace("\n", " ")
    assert "Drawn between cell centres" in notes and f"every {interval} nT" in notes
    # A field drawn on a sequential scale keeps solid lines; a signed grid dashes below zero.
    assert not contours.signed
    signed = magnetic_grids.grid_contours(
        values, extent, magnetic_grids.scale("reduced_to_pole", values), product="reduced_to_pole"
    )
    assert not signed.signed
    derivative = magnetic_grids.grid_contours(
        values,
        extent,
        magnetic_grids.scale("first_vertical_derivative", values),
        product="first_vertical_derivative",
    )
    assert derivative.signed


def test_a_contours_value_keeps_clear_of_the_picks_and_no_furniture_hides_one():
    """Urtiin Gol's contour values '0' and '100' were written over its pick GN-008, and Zuun's
    scale bar hid its pick AN-014: the picks are marked before the contours' values are written,
    which keep clear of them, and over the map's furniture."""

    import geopandas as gpd
    from shapely.geometry import Point, box

    from mining_pipeline.core.magnetics.interpretation import grid_product
    from mining_pipeline.products import magnetics_package, map_sheets

    x = np.linspace(-1.0, 1.0, 24)
    values = 300.0 * np.exp(-(x[None, :] ** 2 + x[:, None] ** 2) * 3.0) - 60.0
    extent = (0.0, 240.0, 0.0, 240.0)
    scale = magnetic_grids.scale("residual_tmi", values)
    contours = magnetic_grids.grid_contours(values, extent, scale, product="residual_tmi")
    # Picks where each labelled contour would carry its value, and one in the scale bar's corner.
    points = [
        geometry.interpolate(share, normalized=True)
        for _level, index, geometry in contours.lines
        if index
        for share in (0.4, 0.5, 0.6)
    ]
    points.append(Point(8.0, 6.0))
    picks = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"anomaly_id": [f"AN-{i:03d}" for i in range(len(points))], "polarity": "positive"},
        geometry=points, crs=f"EPSG:{EPSG}",
    )  # fmt: skip
    figure, axes = magnetic_grids.draw_sheet(
        values=values, extent=extent, product=grid_product("residual_tmi"), colour_scale=scale,
        boundary=[], outline=box(*extent[::2], *extent[1::2]), outline_label="coverage",
        header="Synthetic", footer="", status_note="", epsg=EPSG,
        marks=lambda axes: magnetics_package._mark_picks(axes, picks),
    )  # fmt: skip
    renderer = figure.canvas.get_renderer()
    marks = [line for line in axes.lines if line.get_marker() == "^"]
    assert len(marks) == len(points)
    levels = {f"{level:g}" for level, index, _ in contours.lines if index}
    written = [text for text in axes.texts if text.get_text() in levels]
    assert written
    for text in written:
        extent_of = text.get_window_extent(renderer)
        assert not [mark for mark in marks if mark.get_window_extent(renderer).overlaps(extent_of)]
    assert min(mark.get_zorder() for mark in marks) > map_sheets.FURNITURE_ZORDER + 0.1


def test_a_grid_of_large_values_writes_its_levels_and_ticks_with_thousands_separated():
    """Nudengiin Khar's pseudo-gravity sheet said 'Contours every 50000 nT·m', labelled its
    index contours '250000' and its colour bar '180000' (documents audit of 5 December 2026):
    a sheet writes its levels and ticks as its tables write numbers, '50,000'."""

    import re

    from mining_pipeline.products import magnetics_package_layers

    x = np.linspace(-1.0, 1.0, 24)
    values = 6.0e5 * np.exp(-(x[None, :] ** 2 + x[:, None] ** 2) * 3.0) - 2.5e5
    extent = (0.0, 240.0, 0.0, 240.0)
    scale, axes, legend, notes = _sheet("pseudo_gravity", values, extent)
    contours = magnetic_grids.grid_contours(values, extent, scale, product="pseudo_gravity")
    assert contours.interval is not None and contours.interval >= 10_000
    figure = axes.figure
    figure.canvas.draw()
    ticks = [
        label.get_text()
        for bar in figure.axes
        if bar is not axes
        for label in bar.get_yticklabels()
        if label.get_text()
    ]
    words = [*legend, notes, *(text.get_text() for text in axes.texts), *ticks]
    bare = [word for word in words if re.search(r"(?<![\d,.])[−-]?\d{5,}(?![\d,])", word)]
    assert not bare
    assert any(re.fullmatch(r"−?\d{1,3}(,\d{3})+", tick) for tick in ticks)
    assert f"Contour every {map_sheets.plain_number(contours.interval)}" in " ".join(legend)
    assert "," in magnetics_package_layers._spacing(contours, "nT·m")


def _sheet(product: str, values, extent):
    from shapely.geometry import box

    from mining_pipeline.core.magnetics.interpretation import grid_product

    scale = magnetic_grids.scale(product, values)
    figure, axes = magnetic_grids.draw_sheet(
        values=values, extent=extent, product=grid_product(product), colour_scale=scale,
        boundary=[], outline=box(*extent[::2], *extent[1::2]), outline_label="coverage",
        header="Synthetic", footer="", status_note="", epsg=EPSG,
    )  # fmt: skip
    legend = [text.get_text() for text in figure.legends[0].get_texts()]
    notes = " ".join(text.get_text() for text in figure.texts)
    return scale, axes, legend, " ".join(notes.split())


@pytest.mark.parametrize(
    "product", ["first_vertical_derivative", "second_vertical_derivative", "tilt_derivative"]
)
def test_a_derivative_is_contoured_at_zero_alone(product):
    """Nergui Undur's second vertical derivative, contoured at its colour stretch's interval,
    was drawn almost black (documents audit of 4 December 2026): a vertical derivative and the
    tilt are contoured at zero alone, the line near the edges of the sources, stated so on the
    sheet, its layer and the 3-D view."""

    from mining_pipeline.products import scene_magnetic_drapes

    x = np.linspace(-1.0, 1.0, 40)
    values = np.exp(-(x[None, :] ** 2 + x[:, None] ** 2) * 6.0) - 0.2
    values += 0.02 * np.sin(17.0 * x[None, :]) * np.cos(13.0 * x[:, None])
    extent = (0.0, 400.0, 0.0, 400.0)

    scale, axes, legend, notes = _sheet(product, values, extent)
    contours = magnetic_grids.grid_contours(values, extent, scale, product=product)

    assert contours.contouring == "zero" and contours.lines
    assert {(level, index) for level, index, _ in contours.lines} == {(0.0, False)}
    unit = magnetic_grids.unit_text(interpretation.grid_product(product).unit)
    assert f"Zero contour (0{unit})" in legend
    assert not [text for text in legend if text.startswith(("Contour every", "Index contour"))]
    assert " ".join(magnetic_grids.ZERO_NOTE.split()) in notes
    drape = scene_magnetic_drapes.magnetic_contours(product, values, scale)
    assert drape.levels == (0.0,) and drape.record(log=False) is not None
    outline = scene_magnetic_drapes.magnetic_outline(
        product, values, extent[::2] + extent[1::2], scale, "nT", 10.0
    )
    assert outline is not None
    assert [entry["label"] for entry in outline["classes"]] == ["0 nT"]
    positive = magnetic_grids.grid_contours(values + 1.0, extent, scale, product=product)
    assert not positive.lines
    words = magnetic_grids.contour_words(positive, "nT")
    assert words.endswith("The grid does not cross zero here.") and "contours too" not in words


@pytest.mark.parametrize(
    "product", ["horizontal_gradient", "analytic_signal", "horizontal_tilt_angle", "theta_map"]
)
def test_an_edge_detector_is_drawn_without_contours(product):
    """The grids that mark edges by their highs have no level that marks a boundary; contoured,
    they ring every high, so their sheets, layers and drapes draw none and say why."""

    from mining_pipeline.products import scene_magnetic_drapes

    x = np.linspace(-1.0, 1.0, 40)
    values = np.exp(-(x[None, :] ** 2 + x[:, None] ** 2) * 6.0)
    extent = (0.0, 400.0, 0.0, 400.0)

    scale, axes, legend, notes = _sheet(product, values, extent)
    contours = magnetic_grids.grid_contours(values, extent, scale, product=product)

    assert contours.contouring == "none" and not contours.lines
    assert not [text for text in legend if "ontour" in text]
    assert magnetic_grids.UNCONTOURED_NOTE in notes and "contours too" not in notes
    assert scene_magnetic_drapes.magnetic_contours(product, values, scale).record(log=False) is None
    assert (
        scene_magnetic_drapes.magnetic_outline(
            product, values, extent[::2] + extent[1::2], scale, "nT", 10.0
        )
        is None
    )
