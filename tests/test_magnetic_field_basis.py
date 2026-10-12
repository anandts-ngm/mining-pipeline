"""Geographic observations must drive fields in the projected model axes."""

import geopandas as gpd
import numpy as np
import pytest
from pyproj import Geod, Transformer

from mining_pipeline.core.magnetics import cache, numerical_inversion, solvers
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError


def _frame(easting=685_524.0, northing=5_452_380.7, declination=-8.8):
    east, north = np.meshgrid(np.linspace(-60, 60, 5), np.linspace(-60, 60, 5))
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "line_id": np.repeat(np.arange(5), 5).astype(str),
            "levelled_nt": np.sin(east.ravel() / 30.0),
            "gps_altitude_m": np.full(25, 25.0),
            "terrain_m": np.zeros(25),
            "agl_m": np.full(25, 25.0),
            "uncertainty_nt": np.ones(25),
            "igrf_total_nt": np.full(25, 59_200.0),
            "igrf_inclination_deg": np.full(25, 69.0),
            "igrf_declination_deg": np.full(25, declination),
        },
        geometry=gpd.points_from_xy(east.ravel() + easting, north.ravel() + northing),
        crs=32649,
    )


def _projected_bearings(frame):
    """Project symmetric geodesic steps rather than using production convergence code."""
    inverse = Transformer.from_crs(frame.crs, 4326, always_xy=True)
    project = Transformer.from_crs(4326, frame.crs, always_xy=True)
    lon, lat = inverse.transform(frame.geometry.x, frame.geometry.y)
    distance = np.ones(len(frame))
    geod = Geod(ellps="WGS84")
    xf, yf = project.transform(*geod.fwd(lon, lat, frame["igrf_declination_deg"], distance)[:2])
    xb, yb = project.transform(*geod.fwd(lon, lat, frame["igrf_declination_deg"], -distance)[:2])
    return np.degrees(np.arctan2(np.asarray(xf) - xb, np.asarray(yf) - yb))


@pytest.mark.parametrize("selection", ["index", "block"])
@pytest.mark.parametrize("easting", [315_000.0, 500_000.0, 685_524.0])
def test_prepared_source_matches_geodesic_field_on_both_sides_of_central_meridian(
    selection, easting
):
    frame = _frame(easting=easting)
    expected_declination = float(np.median(_projected_bearings(frame)))
    prepared = numerical_inversion._prepare(
        frame, CampaignSettings(target_epsg=32649, inversion_observation_selection=selection)
    )
    assert prepared["declination"] == pytest.approx(expected_declination, abs=2e-7)
    survey, _ = solvers._survey(prepared)
    inc, dec = np.radians([69.0, expected_declination])
    expected = np.array([np.cos(inc) * np.sin(dec), np.cos(inc) * np.cos(dec), -np.sin(inc)])
    np.testing.assert_allclose(survey.source_field.b0 / 59_200.0, expected, rtol=0, atol=2e-9)
    assert frame["igrf_declination_deg"].eq(-8.8).all()
    metadata = prepared["field_metadata"]
    assert metadata["true_declination_deg"] == pytest.approx(-8.8)
    assert metadata["declination_reference"] == "projected grid north"
    assert metadata["crs"] == "EPSG:32649"
    assert metadata["spatial_approximation"].startswith("Uniform field")
    assert (
        metadata["meridian_convergence_range_deg"][0]
        <= metadata["meridian_convergence_deg"]
        <= metadata["meridian_convergence_range_deg"][1]
    )


@pytest.mark.parametrize("selection", ["index", "block"])
def test_georeferenced_induced_prism_matches_independent_harmonica(selection):
    import harmonica as hm
    from discretize import TensorMesh
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    frame = _frame()
    prepared = numerical_inversion._prepare(
        frame, CampaignSettings(target_epsg=32649, inversion_observation_selection=selection)
    )
    grid_declination = np.radians(float(np.median(_projected_bearings(frame))))
    inclination = np.radians(69.0)
    direction = np.array(
        [
            np.cos(inclination) * np.sin(grid_declination),
            np.cos(inclination) * np.cos(grid_declination),
            -np.sin(inclination),
        ]
    )
    easting, northing = 685_524.0, 5_452_380.7
    mesh = TensorMesh([[40.0], [40.0], [40.0]], x0=(easting - 20, northing - 20, -60))
    susceptibility = 0.03
    magnetisation = susceptibility * 59_200e-9 / (4 * np.pi * 1e-7) * direction
    expected = (
        np.column_stack(
            hm.prism_magnetic(
                tuple(prepared["locations"].T),
                [[easting - 20, easting + 20, northing - 20, northing + 20, -60, -20]],
                tuple(np.array([v]) for v in magnetisation),
                field="b",
                parallel=False,
            )
        )
        @ direction
    )
    survey, _ = solvers._survey(prepared)
    simulation = magnetics.simulation.Simulation3DIntegral(
        survey=survey,
        mesh=mesh,
        active_cells=np.ones(1, dtype=bool),
        chiMap=maps.IdentityMap(nP=1),
        engine="choclo",
    )
    np.testing.assert_allclose(simulation.dpred(np.array([susceptibility])), expected, atol=1e-6)


@pytest.mark.parametrize("selection", ["index", "block"])
@pytest.mark.parametrize(
    "crs,target,reason",
    [
        (None, 32649, "declared CRS"),
        (32647, 32649, "configured target"),
        (4326, 4326, "projected"),
        (2277, 2277, "metre"),
        (26915, 26915, "WGS 84"),
        (6933, 6933, "conformal"),
        (3857, 3857, "ellipsoidal conformal"),
    ],
)
def test_preparation_refuses_unknown_or_incompatible_coordinate_basis(
    selection, crs, target, reason
):
    frame = _frame()
    frame = frame.set_crs(None, allow_override=True) if crs is None else frame.to_crs(crs)
    with pytest.raises(MagneticCampaignError, match=reason):
        numerical_inversion._prepare(
            frame, CampaignSettings(target_epsg=target, inversion_observation_selection=selection)
        )


@pytest.mark.parametrize("selection", ["index", "block"])
def test_uniform_declination_does_not_average_opposing_angle_representations_to_zero(selection):
    frame = _frame(easting=500_000.0)
    frame["igrf_declination_deg"] = np.resize([179.9, -179.9], len(frame))
    prepared = numerical_inversion._prepare(
        frame, CampaignSettings(target_epsg=32649, inversion_observation_selection=selection)
    )
    assert abs(prepared["declination"]) > 179.0
    assert abs(prepared["field_metadata"]["true_declination_deg"]) > 179.0


@pytest.mark.parametrize("selection", ["index", "block"])
@pytest.mark.parametrize("declinations", [(0.0, 179.0, -179.0), (179.0, 0.0, -179.0)])
def test_preparation_refuses_ambiguous_uniform_field_directions(selection, declinations):
    frame = _frame()
    frame["igrf_declination_deg"] = np.resize(declinations, len(frame))
    with pytest.raises(MagneticCampaignError, match="less than 180"):
        numerical_inversion._prepare(
            frame, CampaignSettings(target_epsg=32649, inversion_observation_selection=selection)
        )


def test_field_coordinate_metadata_participates_in_numerical_cache_identity():
    prepared = numerical_inversion._prepare(_frame(), CampaignSettings(target_epsg=32649))
    original = cache.prepared_digest(prepared, (25, 50, 25), 250, None)
    changed = {**prepared, "field_metadata": {**prepared["field_metadata"], "crs": "EPSG:32647"}}
    assert cache.prepared_digest(changed, (25, 50, 25), 250, None) != original


def test_ellipsoidal_mercator_is_supported_and_matches_geodesic_bearings():
    frame = _frame().to_crs(3395)
    prepared = numerical_inversion._prepare(frame, CampaignSettings(target_epsg=3395))
    assert prepared["declination"] == pytest.approx(
        float(np.median(_projected_bearings(frame))), abs=2e-7
    )
    assert prepared["field_metadata"]["crs"] == "EPSG:3395"


@pytest.mark.parametrize("selection", ["index", "block"])
@pytest.mark.parametrize(
    "column,value",
    [
        ("igrf_declination_deg", np.nan),
        ("igrf_inclination_deg", np.inf),
        ("igrf_total_nt", 0.0),
        ("igrf_inclination_deg", 91.0),
    ],
)
def test_preparation_refuses_invalid_inducing_field(selection, column, value):
    frame = _frame()
    frame.loc[0, column] = value
    with pytest.raises(MagneticCampaignError, match="inducing.field"):
        numerical_inversion._prepare(
            frame, CampaignSettings(target_epsg=32649, inversion_observation_selection=selection)
        )


@pytest.mark.parametrize("workflow", ["campaign", "trial"])
def test_rtp_filter_receives_grid_direction_and_preserves_geographic_source(monkeypatch, workflow):
    import json

    import harmonica as hm
    import pandas as pd
    from shapely.geometry import LineString

    from mining_pipeline.core.magnetics import interpretation, processing

    first = _frame()
    second = _frame(easting=685_674.0)
    second["line_id"] = "second-" + second["line_id"]
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.concat([first, second], ignore_index=True), crs=32649
    )
    frame["block_id"] = "B1"
    frame["easting_m"] = frame.geometry.x
    frame["northing_m"] = frame.geometry.y
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [
            {"block_id": "B1", "geometry": LineString(group.geometry.tolist())}
            for _, group in frame.groupby("line_id")
        ],
        crs=32649,
    )
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        [{"block_id": "B1", "geometry": lines.geometry.union_all().buffer(30)}],
        crs=32649,
    )

    class AnalyticalGrid:
        def fit(self, *_args):
            return self

        def predict(self, coordinates):
            x, y, _z = coordinates
            return np.sin((x - 685_524.0) / 40) + np.cos((y - 5_452_380.7) / 30)

    monkeypatch.setattr(interpretation, "_gridder", lambda *_a, **_kw: AnalyticalGrid())
    monkeypatch.setattr(
        interpretation,
        "select_equivalent_source_parameters",
        lambda *_a: ({"depth": 20, "damping": 1}, {}, []),
    )
    captured = []
    original = hm.reduction_to_pole

    def filter_in_grid_coordinates(data, *, inclination, declination):
        captured.append((inclination, declination))
        return original(data, inclination=inclination, declination=declination)

    monkeypatch.setattr(hm, "reduction_to_pole", filter_in_grid_coordinates)
    if workflow == "campaign":
        grids, _transform, _cv, metrics = interpretation.build_interpretation_grids(
            frame,
            lines,
            coverage,
            CampaignSettings(target_epsg=32649),
            induced_magnetization_supported=False,
        )
    else:
        wmm = processing._WmmField(
            total_nt=59200.0,
            inclination_deg=69.0,
            declination_deg=-8.8,
            latitude=49.0,
            longitude=108.0,
            altitude_m=1000.0,
            date="2026-10-05",
        )
        frame["tmi_residual_nt"] = frame["levelled_nt"]
        monkeypatch.setattr(hm, "EquivalentSources", lambda **_kw: AnalyticalGrid())
        grids, _transform, _cv, metrics = interpretation.build_interpretation_grids(
            frame,
            lines,
            coverage,
            CampaignSettings(target_epsg=32649),
            induced_magnetization_supported=False,
            diagnostic_settings=processing.MagneticTrialSettings(target_epsg=32649),
            wmm=wmm,
        )
        assert wmm.declination_deg == -8.8
    assert np.isfinite(grids["reduced_to_pole"]).any()
    assert captured[0][1] == pytest.approx(float(np.median(_projected_bearings(frame))), abs=2e-7)
    assert frame["igrf_declination_deg"].eq(-8.8).all()
    if workflow == "campaign":
        assert metrics["rtp_assumption_supported"] is False
    basis = json.loads(metrics["rtp_field_basis"])
    assert basis[0]["block_id"] == "B1"
    assert basis[0]["declination_reference"] == "projected grid north"


@pytest.mark.parametrize("workflow", ["airborne", "ground", "trial"])
def test_rtp_cogs_preserve_true_and_grid_field_references(tmp_path, workflow):
    import json
    from types import SimpleNamespace

    import rasterio
    from affine import Affine

    from mining_pipeline.products import magnetics

    frame = _frame()
    basis = [
        {
            "block_id": "B1",
            **numerical_inversion._prepare(frame, CampaignSettings(target_epsg=32649))[
                "field_metadata"
            ],
        }
    ]
    grids = {"reduced_to_pole": np.arange(16.0).reshape(4, 4)}
    transform = Affine(10, 0, 685_500, 0, -10, 5_452_400)
    settings = CampaignSettings(target_epsg=32649)
    if workflow == "airborne":
        state = SimpleNamespace(
            status=SimpleNamespace(value="PROVISIONAL_NON_SCORING"),
            stage=SimpleNamespace(value="QA_VALID"),
            metrics={"rtp_field_basis": json.dumps(basis), "rtp_assumption_supported": False},
        )
        outputs = magnetics.write_rasters(
            tmp_path, "test", 32649, grids, transform, state, settings
        )
    elif workflow == "ground":
        ground = SimpleNamespace(
            grids=grids,
            transform=transform,
            metrics={
                "stage": "QA_VALID",
                "base_coverage_fraction": 0.0,
                "grid_rtp_field_basis": json.dumps(basis),
                "grid_rtp_assumption_supported": False,
            },
        )
        outputs = magnetics.write_ground_rasters(tmp_path, "test", 32649, ground, settings)
    else:
        trial_settings = CampaignSettings(target_epsg=32649, grid_spacing_m=25)
        transform = Affine(25, 0, 685_500, 0, -25, 5_452_400)
        wmm = SimpleNamespace(
            date="2026-10-05", total_nt=59200, inclination_deg=69, declination_deg=-8.8
        )
        trial_grids = dict.fromkeys(
            ("tmi_residual", "reduced_to_pole", "total_gradient_amplitude", "tilt_angle"),
            grids["reduced_to_pole"],
        )
        outputs = magnetics.write_rasters(
            tmp_path,
            "test",
            32649,
            trial_grids,
            transform,
            SimpleNamespace(),
            settings,
            trial=magnetics.TrialProducts(
                observations=None,
                lines=None,
                readiness=None,
                grids=trial_grids,
                wmm=wmm,
                settings=trial_settings,
                gaps=None,
                crossovers=None,
                rtp_field_basis=basis,
            ),
        )
        outputs = [path for path in outputs if "RTP_" in path.name]
    with rasterio.open(outputs[0]) as dataset:
        assert dataset.crs.to_epsg() == 32649
        tags = dataset.tags()
        assert tags["declination_reference"] == "projected grid north"
        assert json.loads(tags["rtp_field_basis"]) == basis
        np.testing.assert_array_equal(dataset.read(1), np.flipud(grids["reduced_to_pole"]))
        if workflow == "trial":
            assert float(tags["grid_spacing_m"]) == 25
            assert dataset.res == (25, 25)
            assert float(tags["wmm_declination_deg"]) == -8.8
            assert tags["wmm_declination_reference"] == "geographic north"
        else:
            assert tags["induced_magnetization_supported"] == "false"


def test_public_inversion_output_retains_inducing_field_basis(tmp_path, monkeypatch):
    import json

    from discretize import TensorMesh

    frame = _frame()
    mesh = TensorMesh([[40.0], [40.0], [40.0]], x0=(685_504, 5_452_360.7, -60))
    active = np.ones(1, dtype=bool)
    driver = numerical_inversion
    monkeypatch.setattr(
        driver, "_regional_inversion_scopes", lambda *_a: ([("test", frame, 100, True, None)], ())
    )
    monkeypatch.setattr(driver, "_mesh", lambda *_a: (mesh, active))
    monkeypatch.setattr(driver.constraint_models, "build_for_scope", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        driver, "estimate_scalar_doi", lambda *_a, **_kw: ({}, {"status": "DISABLED"})
    )
    monkeypatch.setattr(
        driver,
        "_scalar_inversion",
        lambda _m, _a, prepared, **_kw: (np.array([0.03]), prepared["observed"].copy(), np.ones(1)),
    )
    outputs, _metrics = driver.run_inversions(
        frame,
        None,
        tmp_path,
        CampaignSettings(target_epsg=32649),
        mode="scalar",
        render_products=lambda *_a, **_kw: (),
    )
    metadata = json.loads(
        next(path for path in outputs if "Inversion_Metadata" in path.name).read_text()
    )
    field = metadata["inducing_field"]
    assert field["declination_deg"] == pytest.approx(
        float(np.median(_projected_bearings(frame))), abs=2e-7
    )
    assert field["declination_reference"] == "projected grid north"
    assert field["true_declination_deg"] == pytest.approx(-8.8)
    assert field["coordinate_axes"] == "x grid easting; y grid northing; z up"


def test_standalone_mvi_vtk_records_grid_north_without_rotating_components(tmp_path):
    import pyvista as pv
    from discretize import TensorMesh

    mesh = TensorMesh([[10.0], [10.0], [10.0]])
    path = numerical_inversion._write_model(
        mesh,
        np.ones(1, dtype=bool),
        {"magnetization_declination_deg": np.array([15.0])},
        tmp_path / "model.vtu",
        32649,
    )
    saved = pv.read(path)
    assert saved.cell_data["magnetization_declination_deg"].tolist() == [15.0]
    assert str(saved.field_data["magnetization_declination_reference"][0]) == "projected grid north"
    assert (
        str(saved.field_data["magnetization_coordinate_axes"][0])
        == "x grid easting; y grid northing; z up"
    )
