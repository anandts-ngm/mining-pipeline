"""The 2-D magnetic grid suite: edge detectors, second derivative, pseudo-gravity, their colour
styles and tags, and the PNG map sheets, checked on synthetic sources at the pole."""

from __future__ import annotations

import json

import numpy as np
import pytest

from mining_pipeline.core.magnetics import interpretation
from mining_pipeline.products import color_ramps, magnetic_grids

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
    finite_difference = (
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


@pytest.mark.parametrize(
    ("name", "normalization", "limits"),
    [
        ("residual_tmi", "symmetric", None),
        ("reduced_to_pole", "symmetric", None),
        ("first_vertical_derivative", "symmetric", None),
        ("second_vertical_derivative", "symmetric", None),
        ("pseudo_gravity", "symmetric", None),
        ("upward_50m", "symmetric", None),
        ("horizontal_gradient", "linear", None),
        ("analytic_signal", "linear", None),
        ("tilt_derivative", "symmetric", (-90.0, 90.0)),
        ("horizontal_tilt_angle", "linear", (0.0, 90.0)),
        ("theta_map", "linear", (0.0, 1.0)),
    ],
)
def test_every_grid_has_a_registered_colour_style(name, normalization, limits):
    values = np.linspace(0.1, 0.7, 50) if limits is not None else np.linspace(-3.0, 5.0, 50)
    scale = magnetic_grids.scale(name, values)

    assert scale.normalization == normalization
    assert scale.palette == ("diverging" if normalization == "symmetric" else "sequential")
    assert scale.unit == interpretation.grid_product(name).unit
    if limits is not None:
        assert (scale.minimum, scale.maximum) == limits
        assert scale.limits_basis == color_ramps.PHYSICAL_LIMITS_BASIS
    else:
        assert "percentile" in scale.limits_basis
    assert color_ramps.color_scale_from_dict(scale.as_dict()) == scale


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
    assert records["residual_tmi"]["color_scale"]["palette_name"] == "coolwarm"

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
