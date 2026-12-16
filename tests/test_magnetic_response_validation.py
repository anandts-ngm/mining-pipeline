"""Independent prisms expose centroid averaging error and preserve the fitted baseline."""

import geopandas as gpd
import numpy as np
import pytest

from mining_pipeline.core.magnetics import base_fits, numerical_inversion
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError


def _prism_case(selection="block"):
    from discretize import TensorMesh
    from geoana.em.static import MagneticPrism
    from scipy.constants import mu_0

    from mining_pipeline.core.magnetics.units import field_unit_vector

    locations = np.array([[0.3, 0.4, 9.0], [4.6, 4.7, 11.0], [10.2, 0.5, 9.5], [14.6, 4.8, 10.5]])
    field = (59_200.0, 69.0, -8.8)
    direction = field_unit_vector(field[1], field[2])
    mesh = TensorMesh([[10.0], [10.0], [10.0]], x0=(-5.0, -5.0, -15.0))
    prism = MagneticPrism(
        [-5.0, -5.0, -15.0], [5.0, 5.0, -5.0], 0.2 * (field[0] * 1e-9 / mu_0) * direction
    )
    response = prism.magnetic_flux_density(locations) @ direction * 1e9
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "levelled_nt": response + 713.0,
            "gps_altitude_m": locations[:, 2],
            "terrain_m": np.zeros(4),
            "agl_m": np.ones(4),
            "line_id": ["A", "A", "B", "B"],
            "uncertainty_nt": np.ones(4),
            "igrf_total_nt": field[0],
            "igrf_inclination_deg": field[1],
            "igrf_declination_deg": field[2],
            "source_id": ["known-source"] * 4,
            "source_record": ["1", "2", "3", "4"],
        },
        geometry=gpd.points_from_xy(locations[:, 0], locations[:, 1]),
        crs=32649,
    )
    settings = CampaignSettings(target_epsg=32649, inversion_observation_selection=selection)
    return mesh, frame, settings, locations, field, response


def test_public_preparation_retains_exact_original_row_to_bin_weights(monkeypatch):
    mesh, frame, settings, _, _, _ = _prism_case()
    monkeypatch.setattr(numerical_inversion, "_base_cell", lambda *args, **kwargs: 5.0)
    prepared = numerical_inversion._prepare(frame, settings)
    np.testing.assert_array_equal(prepared["source_row_to_observation"], [0, 0, 1, 1])
    np.testing.assert_array_equal(prepared["source_weights"], [0.5] * 4)


def test_fitted_original_response_compares_true_means_without_changing_median(monkeypatch):
    from mining_pipeline.core.magnetics.response_validation import validate_original_response

    mesh, frame, settings, locations, field, expected = _prism_case()
    monkeypatch.setattr(numerical_inversion, "_base_cell", lambda *args, **kwargs: 5.0)
    prepared = numerical_inversion._prepare(frame, settings)
    prepared.update(amplitude=field[0], inclination=field[1], declination=field[2])
    result = validate_original_response(
        mesh,
        np.ones(1, dtype=bool),
        np.array([0.2]),
        frame,
        prepared,
        model_type="scalar",
        batch_size=1,
    )
    np.testing.assert_allclose(result.original["predicted_nt"], expected, rtol=0, atol=1e-8)
    np.testing.assert_allclose(
        result.aggregates["pooled_predicted_nt"],
        [expected[:2].mean(), expected[2:].mean()],
        atol=1e-8,
    )
    assert result.summary["removed_median_nt"] == prepared["removed_median_nt"]
    np.testing.assert_allclose(
        result.original["residual_nt"], 713.0 - prepared["removed_median_nt"], atol=1e-8
    )
    assert np.abs(result.aggregates["centroid_minus_pooled_nt"]).max() > 1.0
    assert result.summary["aggregation_adequacy"]["status"] == "EXCEEDS_TOLERANCE"
    # A bin's representation error widens what the fit must match, not the test of the binning:
    # the binning is judged against the readings' own uncertainty however wide the bin's is.
    widened = dict(prepared, uncertainty=np.full_like(prepared["uncertainty"], 1e6))
    again = validate_original_response(
        mesh, np.ones(1, dtype=bool), np.array([0.2]), frame, widened, model_type="scalar",
        batch_size=1,
    )  # fmt: skip
    assert again.summary["aggregation_adequacy"]["status"] == "EXCEEDS_TOLERANCE"
    assert result.summary["validation_scope"] == "ALL_ORIGINAL_OBSERVATIONS"
    assert list(result.original["source_record"]) == ["1", "2", "3", "4"]
    np.testing.assert_array_equal(
        np.column_stack((frame.geometry.x, frame.geometry.y, frame.gps_altitude_m)), locations
    )


def test_partial_validation_never_claims_incomplete_bin_mean(monkeypatch):
    from mining_pipeline.core.magnetics.response_validation import validate_original_response

    mesh, frame, settings, _, field, _ = _prism_case()
    monkeypatch.setattr(numerical_inversion, "_base_cell", lambda *args, **kwargs: 5.0)
    prepared = numerical_inversion._prepare(frame, settings)
    prepared.update(amplitude=field[0], inclination=field[1], declination=field[2])
    result = validate_original_response(
        mesh,
        np.ones(1, bool),
        np.array([0.2]),
        frame,
        prepared,
        model_type="scalar",
        original_indices=np.array([0, 1, 2]),
        selection_basis="fixed held-out rows",
    )
    assert result.summary["validation_scope"] == "PARTIAL_ORIGINAL_OBSERVATIONS"
    assert result.summary["original_rows_evaluated"] == 3
    assert result.summary["complete_aggregate_rows_evaluated"] == 1
    assert result.summary["selection_basis"] == "fixed held-out rows"
    assert list(result.aggregates["observation_ordinal"]) == [0]


@pytest.mark.parametrize("vector", [[0.03, -0.06, 0.08], [-0.1, 0.0, 0.0], [0, 0.07, 0]])
def test_vector_original_kernel_and_exact_total_field_match_independent_geoana(vector):
    from geoana.em.static import MagneticPrism
    from scipy.constants import mu_0

    from mining_pipeline.core.magnetics.response_validation import predict_response
    from mining_pipeline.core.magnetics.units import field_unit_vector

    mesh, _, _, locations, field, _ = _prism_case()
    prism = MagneticPrism([-5, -5, -15], [5, 5, -5], np.array(vector) * (field[0] * 1e-9 / mu_0))
    expected = prism.magnetic_flux_density(locations) * 1e9
    predicted = predict_response(
        mesh,
        np.ones(1, bool),
        np.array([vector]),
        locations,
        field,
        model_type="vector",
        batch_size=2,
        components=("tmi", "bx", "by", "bz"),
    )
    np.testing.assert_allclose(predicted[:, 1:], expected, atol=1e-8)
    direction = field_unit_vector(field[1], field[2])
    np.testing.assert_allclose(predicted[:, 0], expected @ direction, atol=1e-8)


def test_validator_rejects_lost_original_lineage(monkeypatch):
    from mining_pipeline.core.magnetics.response_validation import validate_original_response

    mesh, frame, settings, _, field, _ = _prism_case()
    monkeypatch.setattr(numerical_inversion, "_base_cell", lambda *args, **kwargs: 5.0)
    prepared = numerical_inversion._prepare(frame, settings)
    prepared.update(amplitude=field[0], inclination=field[1], declination=field[2])
    frame.loc[2, "source_record"] = ""
    with pytest.raises(MagneticCampaignError, match="locator"):
        validate_original_response(
            mesh, np.ones(1, bool), np.array([0.2]), frame, prepared, model_type="scalar"
        )


def test_total_field_diagnostic_keeps_raw_errors_and_matches_independent_norm(monkeypatch):
    from geoana.em.static import MagneticPrism
    from scipy.constants import mu_0

    from mining_pipeline.core.magnetics.response_validation import validate_original_response
    from mining_pipeline.core.magnetics.units import field_unit_vector

    mesh, frame, settings, locations, field, _ = _prism_case()
    frame["uncertainty_nt"] = [0.1, 0.2, 1.0, 2.0]
    monkeypatch.setattr(numerical_inversion, "_base_cell", lambda *args, **kwargs: 5.0)
    prepared = numerical_inversion._prepare(frame, settings)
    prepared.update(amplitude=field[0], inclination=field[1], declination=field[2])
    vector = np.array([[0.4, -0.2, 0.1]])
    result = validate_original_response(
        mesh,
        np.ones(1, bool),
        vector,
        frame,
        prepared,
        model_type="vector",
        include_total_field_diagnostic=True,
    )
    direction = field_unit_vector(field[1], field[2])
    prism = MagneticPrism([-5, -5, -15], [5, 5, -5], vector[0] * field[0] * 1e-9 / mu_0)
    magnetic = prism.magnetic_flux_density(locations) * 1e9
    expected = np.linalg.norm(field[0] * direction + magnetic, axis=1) - field[0]
    np.testing.assert_allclose(result.original["exact_total_field_anomaly_nt"], expected, atol=1e-8)
    np.testing.assert_array_equal(
        result.original["original_declared_uncertainty_nt"], frame["uncertainty_nt"]
    )
    np.testing.assert_array_equal(
        result.original["effective_model_uncertainty_nt"], [0.25, 0.25, 1.0, 2.0]
    )
    np.testing.assert_allclose(
        result.original["total_field_residual_nt"],
        frame.levelled_nt - prepared["removed_median_nt"] - expected,
        atol=1e-8,
    )
    assert result.summary["total_field_minus_linear_nt"]["absolute_p50_p90_p95_p99_max"][-1] > 0


def test_common_rigid_vertical_translation_does_not_change_predictions():
    from discretize import TensorMesh

    from mining_pipeline.core.magnetics.response_validation import predict_response

    mesh, _, _, locations, field, _ = _prism_case()
    shifted_mesh = TensorMesh(mesh.h, x0=np.asarray(mesh.origin) + [0, 0, 24])
    first = predict_response(mesh, np.ones(1, bool), np.array([0.2]), locations, field)
    second = predict_response(
        shifted_mesh, np.ones(1, bool), np.array([0.2]), locations + [0, 0, 24], field
    )
    np.testing.assert_allclose(first, second, atol=1e-10, rtol=0)


def test_same_means_with_changed_original_geometry_or_locators_invalidate_preparation(monkeypatch):
    from mining_pipeline.core.magnetics import cache

    mesh, frame, settings, _, _, _ = _prism_case()
    monkeypatch.setattr(numerical_inversion, "_base_cell", lambda *args, **kwargs: 5.0)
    first = numerical_inversion._prepare(frame, settings)
    changed = frame.copy()
    changed.loc[0, "source_record"] = "changed-record"
    second = numerical_inversion._prepare(changed, settings)
    np.testing.assert_array_equal(first["locations"], second["locations"])
    assert cache.prepared_digest(first, (5, 10, 10), 250, None) != cache.prepared_digest(
        second, (5, 10, 10), 250, None
    )


def test_public_scalar_workflow_emits_model_bound_original_validation(monkeypatch, tmp_path):
    import json
    from dataclasses import replace

    import pandas as pd
    from geoana.em.static import MagneticPrism
    from scipy.constants import mu_0

    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.core.magnetics.units import field_unit_vector

    mesh, frame, settings, _, _, _ = _prism_case()
    settings = replace(settings, inversion_validate_original_response=True)
    monkeypatch.setattr(numerical_inversion, "_base_cell", lambda *args, **kwargs: 5.0)
    monkeypatch.setattr(
        numerical_inversion, "_mesh_resolution", lambda *args, **kwargs: (5.0, 10.0, 10.0)
    )
    monkeypatch.setattr(
        "mining_pipeline.core.magnetics.inversion_scopes._regional_inversion_scopes",
        lambda *args: ([("tiny", frame, 250, True, None)], ()),
    )
    monkeypatch.setattr(numerical_inversion, "_mesh", lambda *args: (mesh, np.ones(1, bool)))

    def analytic_fit(mesh, active, prepared, **kwargs):
        amplitude, inclination, declination = [
            prepared[name] for name in ("amplitude", "inclination", "declination")
        ]
        direction = field_unit_vector(inclination, declination)
        prism = MagneticPrism([-5, -5, -15], [5, 5, -5], 0.2 * amplitude * 1e-9 / mu_0 * direction)
        prediction = prism.magnetic_flux_density(prepared["locations"]) @ direction * 1e9
        return np.array([0.2]), prediction, np.ones(1)

    monkeypatch.setattr(base_fits, "_scalar_inversion", analytic_fit)
    outputs, _ = numerical_inversion.run_inversions(
        frame,
        None,
        tmp_path,
        settings,
        mode="scalar",
        render_products=lambda *args, **kwargs: [],
        context={"campaign_status": "PROVISIONAL_NON_SCORING"},
    )
    metadata_path = next(path for path in outputs if "Inversion_Metadata" in path.name)
    metadata = json.loads(metadata_path.read_text(encoding="utf8"))
    validation = metadata["original_response_validation"]["scalar"]
    assert validation["status"] == "COMPLETED"
    assert validation["validation_scope"] == "ALL_ORIGINAL_OBSERVATIONS"
    assert metadata["campaign_status"] == "PROVISIONAL_NON_SCORING"
    assert metadata["mvi_depth_of_investigation"]["status"] == "NOT_ESTIMATED"
    fitted = metadata_path.parent / validation["fitted_model"]["path"]
    assert sha256_file(fitted) == validation["fitted_model"]["sha256"]
    for binding in validation["artifacts"]:
        path = metadata_path.parent / binding["path"]
        assert sha256_file(path) == binding["sha256"]
    original = pd.read_parquet(
        next(path for path in outputs if "Original_Data_Residuals" in path.name)
    )
    assert original.source_record.tolist() == frame.source_record.tolist()
    assert original.source_row_ordinal.tolist() == list(range(len(frame)))


@pytest.mark.parametrize("crs", [None, 4326, 2277])
def test_original_response_rejects_undeclared_geographic_and_foot_coordinates(monkeypatch, crs):
    from mining_pipeline.core.magnetics.response_validation import validate_original_response

    mesh, frame, settings, _, field, _ = _prism_case()
    monkeypatch.setattr(numerical_inversion, "_base_cell", lambda *args, **kwargs: 5.0)
    prepared = numerical_inversion._prepare(frame, settings)
    prepared.update(amplitude=field[0], inclination=field[1], declination=field[2])
    prepared.pop("original_observation_sha256")
    frame = frame.set_crs(crs, allow_override=True)
    with pytest.raises(MagneticCampaignError, match="declared projected or engineering metre CRS"):
        validate_original_response(mesh, np.ones(1, bool), np.array([0.2]), frame, prepared)


def test_declared_local_engineering_metre_frame_is_supported_without_assigned_epsg(monkeypatch):
    from pyproj import CRS

    from mining_pipeline.core.magnetics.response_validation import validate_original_response

    mesh, frame, settings, _, field, _ = _prism_case()
    monkeypatch.setattr(numerical_inversion, "_base_cell", lambda *args, **kwargs: 5.0)
    prepared = numerical_inversion._prepare(frame, settings)
    prepared.update(amplitude=field[0], inclination=field[1], declination=field[2])
    prepared.pop("original_observation_sha256")
    prepared.pop("field_metadata")
    local = CRS.from_wkt(
        'LOCAL_CS["Declared local grid",LOCAL_DATUM["Site grid",0],UNIT["metre",1],AXIS["Easting",EAST],AXIS["Northing",NORTH]]'
    )
    frame = frame.set_crs(local, allow_override=True)
    result = validate_original_response(mesh, np.ones(1, bool), np.array([0.2]), frame, prepared)
    assert result.summary["crs"] == str(local)
    assert local.to_epsg() is None
    assert result.summary["validation_scope"] == "ALL_ORIGINAL_OBSERVATIONS"


def _known_bins(monkeypatch, locations, *, field, model, model_type="scalar", bin_m=5.0,
                lower=(-5.0, -5.0, -15.0), lines=None):  # fmt: skip
    """Readings over one known prism (``lower`` its lower corner, 10 m a side) whose field is
    geoana's, block-averaged into ``bin_m`` bins, and the original-response check of them on the
    prism's own model: the exact pooled response of each bin beside its centre's."""

    from discretize import TensorMesh
    from geoana.em.static import MagneticPrism
    from scipy.constants import mu_0

    from mining_pipeline.core.magnetics.response_validation import validate_original_response
    from mining_pipeline.core.magnetics.units import field_unit_vector

    locations = np.asarray(locations, dtype=float)
    direction = field_unit_vector(field[1], field[2])
    vector = np.asarray(model, float)[0] if model_type == "vector" else model[0] * direction
    prism = MagneticPrism(lower, np.add(lower, 10.0), vector * (field[0] * 1e-9 / mu_0))

    def analytic(points):
        return prism.magnetic_flux_density(np.atleast_2d(points)) @ direction * 1e9

    count = len(locations)
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "levelled_nt": analytic(locations) + 713.0,
            "gps_altitude_m": locations[:, 2],
            "terrain_m": np.zeros(count),
            "agl_m": locations[:, 2],
            "line_id": lines if lines is not None else ["A"] * count,
            "uncertainty_nt": np.ones(count),
            "igrf_total_nt": field[0],
            "igrf_inclination_deg": field[1],
            "igrf_declination_deg": field[2],
            "source_id": ["known-source"] * count,
            "source_record": [str(row) for row in range(count)],
        },
        geometry=gpd.points_from_xy(locations[:, 0], locations[:, 1]),
        crs=32649,
    )
    monkeypatch.setattr(numerical_inversion, "_base_cell", lambda *args, **kwargs: bin_m)
    prepared = numerical_inversion._prepare(
        frame, CampaignSettings(target_epsg=32649, inversion_observation_selection="block")
    )
    prepared.update(amplitude=field[0], inclination=field[1], declination=field[2])
    mesh = TensorMesh([[10.0], [10.0], [10.0]], x0=lower)
    result = validate_original_response(
        mesh, np.ones(1, bool), np.asarray(model, float), frame, prepared, model_type=model_type
    )
    return result, prepared, analytic


@pytest.mark.parametrize(
    ("model_type", "model"), [("scalar", [0.2]), ("vector", [[0.03, -0.06, 0.08]])]
)
def test_a_bin_of_readings_taken_at_one_place_reads_its_centre_exactly(monkeypatch, model_type,
                                                                        model):  # fmt: skip
    """MAG-01, the identical-position control: where a bin's readings share one position, its
    centre is that position, and the centre's response is the pooled response, whatever the
    model."""

    locations = [[2.0, 2.0, 9.0], [2.0, 2.0, 9.0], [12.0, 2.0, 10.0], [12.0, 2.0, 10.0]]
    result, _, analytic = _known_bins(
        monkeypatch, locations, field=(59_200.0, 69.0, -8.8), model=model, model_type=model_type
    )
    aggregates = result.aggregates
    np.testing.assert_allclose(aggregates["centroid_minus_pooled_nt"], 0.0, atol=1e-9)
    np.testing.assert_allclose(
        aggregates["pooled_predicted_nt"], analytic([[2, 2, 9], [12, 2, 10]]), atol=1e-8
    )
    assert result.summary["aggregation_adequacy"]["status"] == "WITHIN_TESTED_TOLERANCE"
    assert result.summary["centroid_error_against_bin_errors"]["beyond_representation_term"] == 0


def test_a_symmetric_bin_over_a_peak_reads_less_than_its_centre_which_its_error_cannot_see(
    monkeypatch,
):
    """MAG-01, curvature across a symmetric bin: four readings set square about the centre of a
    prism under a vertical field all read the same, below the peak over the centre. The bin's
    mean is their pooled response, which its centre overstates; the representation term, their
    scatter about a plane fitted to them, is nil, so the error the fit adds to the bin cannot
    allow for the centre's bias. The check reports the bin beyond its representation term."""

    centre = np.array([10.0, 10.0, 9.0])
    offsets = np.array([[-4.0, 0, 0], [4.0, 0, 0], [0, -4.0, 0], [0, 4.0, 0]])
    readings = centre + offsets
    result, prepared, analytic = _known_bins(
        monkeypatch,
        readings,
        field=(59_200.0, 90.0, 0.0),
        model=[0.2],
        bin_m=20.0,
        lower=(5.0, 5.0, -15.0),
    )
    row = result.aggregates.iloc[0]
    assert row["pooled_predicted_nt"] == pytest.approx(analytic(readings).mean(), abs=1e-8)
    assert row["centroid_predicted_nt"] == pytest.approx(analytic(centre)[0], abs=1e-8)
    assert row["centroid_minus_pooled_nt"] > 1.0
    assert prepared["representation_uncertainty"][0] == pytest.approx(0.0, abs=1e-9)
    assert row["representation_uncertainty_nt"] == pytest.approx(0.0, abs=1e-9)
    against = result.summary["centroid_error_against_bin_errors"]
    assert against["beyond_representation_term"] == 1
    assert against["beyond_bin_uncertainty"] == 1
    assert against["complete_bins"] == 1


def test_the_pooled_response_of_a_bin_does_not_depend_on_the_order_of_its_readings(monkeypatch):
    """MAG-01, original input permutation: the same readings in another order make the same bins
    with the same centre and pooled responses."""

    rng = np.random.default_rng(11)
    readings = np.column_stack(
        (rng.uniform(-9.5, 9.5, 24), rng.uniform(-9.5, 9.5, 24), rng.uniform(8.0, 12.0, 24))
    )
    lines = np.array(["A", "B", "C"] * 8)
    vector = [[0.05, 0.02, -0.04]]
    field = (59_200.0, 69.0, -8.8)

    def by_place(result, prepared):
        order = np.lexsort(np.asarray(prepared["locations"])[:, :2].T)
        rows = result.aggregates.set_index("observation_ordinal").loc[order]
        return rows[["centroid_predicted_nt", "pooled_predicted_nt"]].to_numpy()

    first = by_place(
        *_known_bins(
            monkeypatch, readings, field=field, model=vector, model_type="vector", lines=lines
        )[:2]  # fmt: skip
    )
    order = rng.permutation(len(readings))
    second = by_place(
        *_known_bins(
            monkeypatch,
            readings[order],
            field=field,
            model=vector,
            model_type="vector",
            lines=lines[order],
        )[:2]  # fmt: skip
    )
    assert first.shape == second.shape and len(first) >= 4
    np.testing.assert_allclose(first, second, rtol=0, atol=1e-9)


def test_each_reading_of_a_bin_is_placed_by_itself_where_the_ground_lifts_some_of_them():
    """MAG-01, terrain steps with mixed lift: one reading of a bin lies inside a ground cell and
    is raised to stand its recorded height over the ground; the other stands clear. The pooled
    response is the mean of the field at the readings as placed, not as recorded nor at the
    bin's mean position."""

    import pandas as pd
    from discretize import TensorMesh
    from geoana.em.static import MagneticPrism
    from scipy.constants import mu_0

    from mining_pipeline.core.magnetics.receiver_heights import stand_above_ground
    from mining_pipeline.core.magnetics.response_validation import validate_original_response
    from mining_pipeline.core.magnetics.units import field_unit_vector

    field = (59_200.0, 69.0, -8.8)
    direction = field_unit_vector(field[1], field[2])
    mesh = TensorMesh([[10.0, 10.0], [10.0], [10.0, 10.0]], x0=(0.0, 0.0, -20.0))
    active = np.ones(mesh.n_cells, bool)
    model = np.array([0.0, 0.0, 0.1, 0.0])
    prism = MagneticPrism([0, 0, -10], [10, 10, 0], 0.1 * direction * field[0] * 1e-9 / mu_0)
    recorded = np.array([[5.0, 5.0, -3.0], [15.0, 5.0, 8.0]])
    terrain = np.array([-6.0, -6.0])
    placed, record = stand_above_ground(recorded, terrain, mesh, active)
    assert record["raised"] == 1 and placed[0, 2] == pytest.approx(3.0)
    centre, _ = stand_above_ground(recorded.mean(axis=0, keepdims=True), terrain[:1], mesh, active)
    assert centre[0, 2] == pytest.approx(2.5)

    def analytic(points):
        return prism.magnetic_flux_density(points) @ direction * 1e9

    measured = analytic(placed)
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "levelled_nt": measured,
            "gps_altitude_m": recorded[:, 2],
            "terrain_m": terrain,
            "line_id": ["A", "B"],
            "uncertainty_nt": [1.0, 1.0],
            "source_id": ["known-source"] * 2,
            "source_record": ["1", "2"],
        },
        geometry=gpd.points_from_xy(recorded[:, 0], recorded[:, 1]),
        crs=32649,
    )
    prepared = {
        "observed": np.array([measured.mean()]),
        "removed_median_nt": 0.0,
        "locations": centre,
        "uncertainty": np.array([1.0]),
        "source_row_to_observation": np.array([0, 0]),
        "source_weights": np.array([0.5, 0.5]),
        "amplitude": field[0],
        "inclination": field[1],
        "declination": field[2],
    }
    result = validate_original_response(mesh, active, model, frame, prepared)
    original = pd.DataFrame(result.original)
    np.testing.assert_allclose(original["model_altitude_m"], [3.0, 8.0])
    np.testing.assert_allclose(original["predicted_nt"], measured, atol=1e-8)
    row = result.aggregates.iloc[0]
    assert row["pooled_predicted_nt"] == pytest.approx(measured.mean(), abs=1e-8)
    assert row["centroid_predicted_nt"] == pytest.approx(analytic(centre)[0], abs=1e-8)
    assert row["pooled_residual_nt"] == pytest.approx(0.0, abs=1e-8)
    assert "representation_uncertainty_nt" not in result.aggregates
    assert result.summary["centroid_error_against_bin_errors"]["beyond_representation_term"] is None
