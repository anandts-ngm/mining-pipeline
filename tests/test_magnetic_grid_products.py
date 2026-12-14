"""The 2-D magnetic grid suite: derivatives taken from the field's model on a level or draped
surface, pseudo-gravity, their colour styles and tags, and the PNG map sheets, checked on
synthetic sources at the pole."""

from __future__ import annotations

import json

import numpy as np
import pytest

from mining_pipeline.core.magnetics import equivalent_sources, interpretation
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


def _prism_model(*, top: float = -20.0):
    """TMI of a 400 m square vertical prism at the pole, magnetised along the vertical field,
    at any points: the field a derivative suite is taken from."""

    hm = pytest.importorskip("harmonica")
    prism = [-EDGE, EDGE, -EDGE, EDGE, -500.0, top]

    def predict(east, north, up):
        field = hm.prism_magnetic(
            (east, north, up),
            [prism],
            (np.array([0.0]), np.array([0.0]), np.array([-1.0])),
            field="b",
        )
        return hm.total_field_anomaly(field, 90.0, 0.0)

    return predict


def _dipole_model(depth: float = 120.0, *, centre=(60.0, -40.0)):
    hm = pytest.importorskip("harmonica")

    def predict(east, north, up):
        shape = np.shape(east)
        b_e, b_n, b_u = hm.dipole_magnetic(
            (np.ravel(east), np.ravel(north), np.ravel(up)),
            (centre[0], centre[1], -depth),
            np.array([0.0, 0.0, -2.0e7]),
            field="b",
        )
        return hm.total_field_anomaly((b_e, b_n, b_u), 90.0, 0.0).reshape(shape)

    return predict


def _nodes(surface=None):
    """The grid's nodes, on ``surface(east, north)`` or level at zero."""

    eastings, northings = _axes()
    xx, yy = np.meshgrid(eastings, northings)
    elevation = np.zeros_like(xx) if surface is None else np.asarray(surface(xx, yy), dtype=float)
    return xx, yy, elevation


def _suite(predict, surface=None, **options):
    xx, yy, elevation = _nodes(surface)
    return interpretation.derivative_products(
        predict, xx, yy, elevation, np.ones(xx.shape, dtype=bool), **options
    )


def _interior(array, margin: int = 16):
    return np.asarray(array)[margin:-margin, margin:-margin]


def test_the_suite_has_the_registered_products_and_no_edge_angles():
    products = _suite(_dipole_model())
    assert list(products) == interpretation.derivative_product_names(reduced_to_pole=False)
    assert "horizontal_tilt_angle" not in products and "theta_map" not in products


def test_on_a_level_grid_the_derivatives_agree_with_the_fourier_operators():
    """On a level grid the model's own derivatives and harmonica's Fourier derivatives of the
    gridded field measure the same thing; away from the rim the two agree closely."""

    hm = pytest.importorskip("harmonica")
    import xarray as xr

    predict = _prism_model(top=-60.0)
    products = _suite(predict)
    eastings, northings = _axes()
    grid = xr.DataArray(
        products["residual_tmi"],
        coords={"northing": northings, "easting": eastings},
        dims=("northing", "easting"),
    )
    for name, fourier in (
        ("first_vertical_derivative", -hm.derivative_upward(grid)),
        ("second_vertical_derivative", hm.derivative_upward(grid, order=2)),
    ):
        expected, computed = _interior(fourier), _interior(products[name])
        assert np.corrcoef(expected.ravel(), computed.ravel())[0, 1] > 0.99, name
        relative = np.sqrt(np.mean((expected - computed) ** 2)) / np.sqrt(np.mean(expected**2))
        assert relative < 0.1, name


def test_on_a_draped_surface_the_derivatives_are_the_fields_at_the_surface():
    """Walked 2 m over hills, a grid is predicted on the drape, and its derivatives are those
    of the field at each node: a 1 m difference of the model matches a far finer one, and the
    upward continuation is the field that height above the drape."""

    predict = _prism_model(top=-60.0)

    def hills(east, north):
        return 40.0 * np.sin(east / 150.0) * np.cos(north / 210.0)

    products = _suite(predict, hills, upward_heights_m=(25.0,))
    xx, yy, elevation = _nodes(hills)
    step = 0.01
    vertical = (predict(xx, yy, elevation - step) - predict(xx, yy, elevation + step)) / (2 * step)
    east = (predict(xx + step, yy, elevation) - predict(xx - step, yy, elevation)) / (2 * step)
    north = (predict(xx, yy + step, elevation) - predict(xx, yy - step, elevation)) / (2 * step)
    for name, expected in (
        ("first_vertical_derivative", vertical),
        ("horizontal_gradient", np.hypot(east, north)),
        ("upward_25m", predict(xx, yy, elevation + 25.0)),
    ):
        error = np.max(np.abs(products[name] - expected)) / np.max(np.abs(expected))
        assert error < 0.01, name
    np.testing.assert_allclose(
        products["tilt_derivative"], np.degrees(np.arctan2(vertical, np.hypot(east, north))),
        atol=1.0,
    )  # fmt: skip


def test_a_draped_grid_s_note_names_as_fourier_only_the_grids_a_fourier_operator_computes():
    """After 9 December 2026 the derivatives were the equivalent-source model's own, yet the
    sheets still said "derivatives treat the draped grid as level" (review of the Nudengiin Khar
    packages, approved 14 December 2026). The raster caveat names as Fourier operators exactly
    the grids whose registered method is Fourier, and each sheet's note says its own grid's
    method: every other grid, derivatives and continuations included, is the model's."""

    from mining_pipeline.engine.workflows.magnetics import MERGED_FILL_NOTE

    names = interpretation.derivative_product_names((25.0,), reduced_to_pole=True)
    methods = {name: interpretation.grid_product(name).method for name in names}
    fourier = {name for name, method in methods.items() if method == interpretation.FOURIER_METHOD}
    assert set(interpretation.FOURIER_GRIDS) == fourier == {"reduced_to_pole", "pseudo_gravity"}
    for name in set(names) - fourier - {"residual_tmi"}:
        assert "equivalent-source model" in methods[name], name
    words = interpretation.DRAPED_OPERATORS
    titles = {name: interpretation.grid_product(name).title.lower() for name in names}
    assert all(titles[name] in words for name in fourier)
    assert not any(titles[name] in words for name in set(names) - fourier)
    assert "derivatives and upward continuations" in words
    for text in (words, interpretation.DRAPED_SURFACE_CAVEAT, MERGED_FILL_NOTE):
        assert "derivatives treat" not in text
    assert words in interpretation.DRAPED_SURFACE_CAVEAT
    # One note for the run's sheets and the package's, from metrics or a raster's tags alike.
    record = {
        "prediction_surface": "terrain-draped",
        "prediction_clearance_m": json.dumps({"A": 2.0, "B": 4.0, "C": 30.0}),
    }
    draped = "on the terrain draped 4 m above the smoothed DEM"
    for name in names:
        note = interpretation.prediction_note(record, block="B", grid=name)
        assert note == (
            f"A Fourier operator on the field predicted {draped}, taken as level."
            if name in fourier
            else f"Taken from the equivalent-source model {draped}."
        ), name
    assert interpretation.prediction_note(record, block="B") == f"Predicted {draped}."
    # A block the record does not hold, or none, reads the blocks' median.
    for block in (None, "D"):
        assert interpretation.prediction_note(record, block=block) == (
            f"Predicted {draped} (the median clearance)."
        )
    merged = {"merged_prediction_surface": "terrain-draped", "merged_prediction_clearance_m": 26.1}
    assert interpretation.prediction_note(merged, prefix="merged_", grid="tilt_derivative") == (
        "Taken from the equivalent-source model on the terrain draped 26 m above the smoothed DEM."
    )
    level = {"prediction_surface": "constant elevation", "prediction_height_m": "2150"}
    assert interpretation.prediction_note(level, grid="reduced_to_pole") == (
        "Predicted at a constant 2,150 m elevation, above every reading, so the lower readings "
        "are in effect upward-continued."
    )
    assert interpretation.prediction_note({"prediction_surface": "constant elevation"}) == (
        interpretation.PREDICTION_SURFACE_CAVEAT
    )
    assert interpretation.prediction_note({}) == ""


def test_a_run_s_sheets_give_each_grid_its_own_notes_before_the_scope_s(monkeypatch, tmp_path):
    """A scope's ``grid_notes`` reach each grid's sheet by its name, and a block's by its id,
    before the notes every sheet of the scope carries."""

    import geopandas as gpd
    from affine import Affine
    from shapely.geometry import box

    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["B01", "B02"]}, geometry=[box(0, 0, 50, 50), box(50, 0, 100, 50)]
    )
    grids = {"residual_tmi": np.arange(50.0).reshape(5, 10), "tilt_derivative": np.ones((5, 10))}
    scopes = magnetic_grids.block_scopes(
        grids, Affine(10.0, 0.0, 0.0, 0.0, -10.0, 50.0), coverage, label="Block",
        notes=("shared",), grid_notes=lambda name, block: (f"{name} in {block}",),
    )  # fmt: skip
    drawn = []

    def draw(**kwargs):
        drawn.append(tuple(kwargs["notes"]))
        raise _Drawn

    class _Drawn(Exception):
        pass

    monkeypatch.setattr(magnetic_grids, "draw_sheet", draw)
    for scope in scopes:
        with pytest.raises(_Drawn):
            magnetic_grids.write_map_sheets(
                tmp_path, "T", project_name="P", run_id="r", epsg=32647, boundary=None,
                scopes=[scope],
            )  # fmt: skip
    assert drawn == [("residual_tmi in B01", "shared"), ("residual_tmi in B02", "shared")]


def test_pseudo_gravity_of_an_induced_pole_anomaly_peaks_over_its_source():
    hm = pytest.importorskip("harmonica")
    import xarray as xr

    centre = (60.0, -40.0)
    products = _suite(_dipole_model(centre=centre), inclination_deg=90.0, declination_deg=0.0)
    eastings, northings = _axes()
    pseudo = np.asarray(products["pseudo_gravity"])
    row, column = np.unravel_index(np.argmax(pseudo), pseudo.shape)

    assert abs(eastings[column] - centre[0]) <= SPACING
    assert abs(northings[row] - centre[1]) <= SPACING
    assert pseudo[row, column] > 0 and np.isfinite(pseudo).all()
    # Differentiating the integral downward gives the reduced field back (less its mean).
    reduced = np.asarray(products["reduced_to_pole"])
    recovered = -np.asarray(
        hm.derivative_upward(
            xr.DataArray(
                pseudo,
                coords={"northing": northings, "easting": eastings},
                dims=("northing", "easting"),
            )
        )
    )
    assert np.corrcoef(_interior(recovered).ravel(), _interior(reduced).ravel())[0, 1] > 0.99


def test_pseudo_gravity_needs_the_reduction_to_the_pole():
    products = _suite(_dipole_model())
    assert "reduced_to_pole" not in products and "pseudo_gravity" not in products
    assert list(products) == interpretation.derivative_product_names(reduced_to_pole=False)


def test_vertical_integral_leaves_the_zero_wavenumber_out():
    eastings, northings = _axes()
    flat = _grid(np.full((len(northings), len(eastings)), 7.0), eastings, northings)
    assert np.allclose(np.asarray(interpretation._vertical_integral(flat)), 0.0)


def test_merged_derivatives_keep_the_merged_outline_and_reduce_to_the_pole():
    import geopandas as gpd
    from affine import Affine

    from mining_pipeline.core.magnetics.anomalies import grid_axes
    from mining_pipeline.core.magnetics.contracts import CampaignSettings

    eastings, northings = _axes()
    x0, y0 = 600_000.0, 5_100_000.0
    transform = Affine(SPACING, 0.0, x0 + eastings[0] - 5, 0.0, -SPACING, y0 + northings[-1] + 5)
    predict = _dipole_model(centre=(x0 + 60.0, y0 - 40.0))
    shape = (len(northings), len(eastings))
    xx, yy = np.meshgrid(*grid_axes(shape, transform))
    mask = np.ones(shape, dtype=bool)
    mask[:20, :] = False
    mask[:, -15:] = False
    surface = np.where(mask, 0.0, np.nan)
    field = np.where(mask, predict(xx, yy, np.zeros(shape)), np.nan)
    readings = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"igrf_inclination_deg": [65.0, 65.2], "igrf_declination_deg": [-2.0, -2.1]},
        geometry=gpd.points_from_xy([x0, x0 + 100.0], [y0, y0 + 100.0]),
        crs=EPSG,
    )
    grids, metrics = interpretation.merged_derivative_products(
        {"field": field, "transform": transform, "mask": mask, "surface": surface,
         "predict": predict},
        readings,
        None,
        CampaignSettings(target_epsg=EPSG),
    )  # fmt: skip

    assert set(grids) == set(
        interpretation.derivative_product_names((25.0, 50.0, 100.0), reduced_to_pole=True)
    )
    for name, values in grids.items():
        assert np.isnan(values[:20]).all() and np.isnan(values[:, -15:]).all(), name
        assert np.isfinite(values[25:-20, 5:-20]).all(), name
    np.testing.assert_array_equal(grids["residual_tmi"], field)
    assert metrics["merged_rtp_computed"] == 1
    assert json.loads(metrics["merged_rtp_field_basis"])["declination_reference"] == (
        "projected grid north"
    )


def test_vertical_derivatives_and_tilt_are_positive_over_the_source_and_tilt_zero_at_edges():
    products = _suite(_prism_model(top=-60.0))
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

    predict = _dipole_model(depth=80.0)
    products = _suite(predict)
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
    # The same solutions from the model's upward derivative passed straight to the solver.
    xx, yy, elevation = _nodes()
    upward = (predict(xx, yy, elevation + 1.0) - predict(xx, yy, elevation - 1.0)) / 2.0
    direct = euler.euler_solutions(
        np.asarray(products["residual_tmi"]),
        eastings,
        northings,
        vertical_derivative_up=upward,
        structural_index=3.0,
    )
    assert len(convention) == len(direct) > 0
    np.testing.assert_allclose(
        np.sort(convention["depth_below_plane_m"]),
        np.sort([row["depth_below_plane_m"] for row in direct]),
        rtol=1e-6,
    )
    assert float(convention["depth_below_plane_m"].median()) == pytest.approx(80.0, rel=0.2)


def test_euler_reads_a_draped_surface_under_each_solution():
    from mining_pipeline.core.magnetics import euler

    west, east = (
        _dipole_model(depth=80.0, centre=(-200.0, 0.0)),
        _dipole_model(depth=80.0, centre=(200.0, 0.0)),
    )
    products = _suite(lambda e, n, u: west(e, n, u) + east(e, n, u))
    eastings, northings = _axes()
    surface = np.full(np.shape(products["residual_tmi"]), 1_000.0)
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
    assert magnetic_grids.grid_tags("tilt_derivative")["colour_limits"] == "-90,90"
    assert (
        "central differences of the equivalent-source model"
        in (magnetic_grids.grid_tags("first_vertical_derivative")["method"])
    )
    assert "above the prediction surface" in magnetic_grids.grid_tags("upward_25m")["definition"]
    assert "not mGal" in magnetic_grids.grid_tags("pseudo_gravity")["definition"]


def test_campaign_rasters_are_recognised_by_product_and_ordered_by_the_registry():
    from pathlib import Path

    names = [
        "X_Phase11_Magnetic_upward_100m_v01.tif",
        "X_Phase11_Magnetic_analytic_signal_v01.tif",
        "X_Phase11_Magnetic_upward_25m_v01.tif",
        "X_Phase11_Magnetic_tilt_derivative_v01.tif",
        "X_Phase11_Magnetic_Merged_residual_tmi_v01.tif",
    ]
    products = [magnetic_grids.product_of(Path(name)) for name in names]
    assert products == [
        "upward_100m",
        "analytic_signal",
        "upward_25m",
        "tilt_derivative",
        "residual_tmi",
    ]
    assert sorted((name or "" for name in products), key=magnetic_grids.order_key) == [
        "residual_tmi",
        "analytic_signal",
        "tilt_derivative",
        "upward_25m",
        "upward_100m",
    ]
    # The edge angles were withdrawn on 9 December 2026; a file of theirs is no campaign grid.
    with pytest.raises(KeyError):
        interpretation.grid_product("theta_map")
    assert magnetic_grids.product_of(Path("X_Magnetic_Merged_Distance_To_Reading_v01.tif")) is None


def test_map_sheets_are_a4_pngs_with_the_shared_colour_bar(tmp_path):
    import geopandas as gpd
    from affine import Affine
    from PIL import Image
    from shapely.geometry import box

    products = {
        name: np.asarray(values)
        for name, values in _suite(
            _dipole_model(), inclination_deg=90.0, declination_deg=0.0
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
    selected = {name: products[name] for name in ("residual_tmi", "tilt_derivative")}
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
        "MAG-B01_02_tilt_derivative.png",
    ]
    assert all(path.parent == magnetic_grids.sheet_directory(tmp_path, "SYN") for path in sheets)
    methods = json.loads((sheets[0].parent / "Map_Methods.json").read_text(encoding="utf-8"))
    records = {record["product"]: record for record in methods["sheets"]}
    assert records["tilt_derivative"]["color_scale"]["minimum"] == -90.0
    assert records["tilt_derivative"]["color_scale"]["maximum"] == 90.0
    assert records["residual_tmi"]["color_scale"]["palette_name"] == "geophysics rainbow"
    assert set(methods["palettes"]) == {
        "geophysics rainbow",
        color_ramps.PALETTE_NAMES["signed_geophysics"],
    }
    # Each grid is drawn between its cell centres as an image alone, without contours, so no
    # sheet records any.
    assert not [record for record in methods["sheets"] if "contours" in record]
    assert methods["drawing"] == magnetic_grids.BETWEEN_CENTRES_NOTE
    assert "contour" not in methods["drawing"]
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
    assert equivalent_sources.equivalent_source_depth(settings) == 20.0
    assert equivalent_sources.equivalent_source_depth(settings, 90.9) == pytest.approx(90.9)
    assert equivalent_sources.equivalent_source_depth(settings, 12.0) == 20.0
    assert equivalent_sources.equivalent_source_depth(settings, float("nan")) == 20.0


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


def test_a_grid_sheet_draws_its_field_between_cell_centres_as_an_image_without_contours():
    """A grid's sheet draws it interpolated between its cell centres, not as blocks, as an image
    alone: no contour entry in its key or notes. Its map is the shared map page's. Nothing draws
    a magnetic grid's contours: the 3-D view draws no outline of an interpolated field (the
    owner's decisions of 9 December 2026)."""

    from shapely.geometry import box

    from mining_pipeline.core.magnetics.interpretation import grid_product
    from mining_pipeline.products import sheet_labels, sheet_package

    x = np.linspace(-1.0, 1.0, 24)
    values = 300.0 * np.exp(-(x[None, :] ** 2 + x[:, None] ** 2) * 3.0) - 60.0
    values[:4, :4] = np.nan
    extent = (0.0, 240.0, 0.0, 240.0)
    scale = magnetic_grids.scale("residual_tmi", values)
    figure, axes = magnetic_grids.draw_sheet(
        values=values, extent=extent, product=grid_product("residual_tmi"), colour_scale=scale,
        boundary=[box(-20.0, -20.0, 260.0, 260.0)], outline=box(0.0, 0.0, 240.0, 240.0),
        outline_label="coverage", project="Synthetic", epsg=EPSG,
    )  # fmt: skip
    (image,) = axes.get_images()
    # The 10 m cells are drawn as several squares each, interpolated between their centres.
    assert image.get_array().shape[0] > values.shape[0]
    assert axes.get_position().bounds == pytest.approx(sheet_package.MAP_RECT, abs=1e-3)
    # The map's own words are its area names and furniture alone: no contour value.
    assert not [text for text in axes.texts if text.get_gid() != sheet_labels.FURNITURE]
    legend = [text.get_text() for text in figure.legends[0].get_texts()]
    assert legend[:2] == [map_sheets.LICENCE_KEY, "coverage"]
    assert not [text for text in legend if "ontour" in text]
    notes = " ".join(text.get_text() for text in figure.texts).replace("\n", " ")
    assert "Drawn between cell centres" in notes and "ontour" not in notes


def test_the_picks_stand_over_the_maps_furniture_and_the_area_names_keep_clear_of_them():
    """Zuun's scale bar hid its pick AN-014: a grid sheet's picks are drawn over the map's
    furniture, and marked before the areas are named, whose names keep clear of them."""

    import geopandas as gpd
    from shapely.geometry import Point, box

    from mining_pipeline.core.magnetics.interpretation import grid_product
    from mining_pipeline.products import magnetics_package

    x = np.linspace(-1.0, 1.0, 24)
    values = 300.0 * np.exp(-(x[None, :] ** 2 + x[:, None] ** 2) * 3.0) - 60.0
    extent = (0.0, 240.0, 0.0, 240.0)
    scale = magnetic_grids.scale("residual_tmi", values)
    area = box(80.0, 80.0, 160.0, 160.0)
    # A pick in the scale bar's corner and a row of them just above the area, where its name
    # would stand.
    points = [Point(8.0, 6.0), *(Point(x, 172.0) for x in np.linspace(80.0, 160.0, 9))]
    picks = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"anomaly_id": [f"AN-{i:03d}" for i in range(len(points))], "polarity": "positive"},
        geometry=points, crs=f"EPSG:{EPSG}",
    )  # fmt: skip
    figure, axes = magnetic_grids.draw_sheet(
        values=values, extent=extent, product=grid_product("residual_tmi"), colour_scale=scale,
        boundary=[], outline=box(*extent[::2], *extent[1::2]), outline_label="coverage",
        project="Synthetic", epsg=EPSG, areas=[("Centre", area)],
        marks=lambda axes: magnetics_package._mark_picks(axes, picks),
    )  # fmt: skip
    renderer = figure.canvas.get_renderer()
    marks = [line for line in axes.lines if line.get_marker() == "^"]
    assert len(marks) == len(points)
    assert min(mark.get_zorder() for mark in marks) > map_sheets.FURNITURE_ZORDER + 0.1
    (name,) = [text for text in axes.texts if text.get_text() == "Centre"]
    written = name.get_window_extent(renderer)
    assert not [mark for mark in marks if mark.get_window_extent(renderer).overlaps(written)]


def test_a_grid_of_large_values_writes_its_ticks_with_thousands_separated():
    """Nudengiin Khar's pseudo-gravity sheet labelled its colour bar '180000' (documents audit
    of 5 December 2026): a sheet writes its ticks and words as its tables write numbers,
    '50,000'."""

    import re

    x = np.linspace(-1.0, 1.0, 24)
    values = 6.0e5 * np.exp(-(x[None, :] ** 2 + x[:, None] ** 2) * 3.0) - 2.5e5
    extent = (0.0, 240.0, 0.0, 240.0)
    _scale, axes, legend, notes = _sheet("pseudo_gravity", values, extent)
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


def _sheet(product: str, values, extent):
    from shapely.geometry import box

    from mining_pipeline.core.magnetics.interpretation import grid_product

    scale = magnetic_grids.scale(product, values)
    figure, axes = magnetic_grids.draw_sheet(
        values=values, extent=extent, product=grid_product(product), colour_scale=scale,
        boundary=[], outline=box(*extent[::2], *extent[1::2]), outline_label="coverage",
        project="Synthetic", epsg=EPSG,
    )  # fmt: skip
    legend = [text.get_text() for text in figure.legends[0].get_texts()]
    notes = " ".join(text.get_text() for text in figure.texts)
    return scale, axes, legend, " ".join(notes.split())


@pytest.mark.parametrize(
    "product",
    [
        "first_vertical_derivative",
        "second_vertical_derivative",
        "tilt_derivative",
        "horizontal_gradient",
        "analytic_signal",
    ],
)
def test_a_derivative_or_edge_detector_sheet_draws_no_contours(product):
    """Nergui Undur's second vertical derivative, contoured at its colour stretch's interval,
    was drawn almost black (documents audit of 4 December 2026), and the edge detectors' contours
    ring every high: no sheet contours a derivative or an edge detector, in its key or its
    notes."""

    x = np.linspace(-1.0, 1.0, 40)
    values = np.exp(-(x[None, :] ** 2 + x[:, None] ** 2) * 6.0) - 0.2
    values += 0.02 * np.sin(17.0 * x[None, :]) * np.cos(13.0 * x[:, None])
    extent = (0.0, 400.0, 0.0, 400.0)

    _scale, _axes, legend, notes = _sheet(product, values, extent)

    assert not [text for text in legend if "ontour" in text] and "ontour" not in notes
