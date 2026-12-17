"""The sensitivity depth of investigation and the DOI each model is judged against."""

from __future__ import annotations

import json
from typing import Any

import numpy as np
import pytest

from mining_pipeline.core.sensitivity_doi import (
    DEFAULT_MODE,
    ELECTRICAL_CUTOFF,
    MAGNETIC_CUTOFF,
    doi_agreement,
    sensitivity_doi_index,
)
from tests.helpers.ip import ELIGIBLE_SUPPORT
from tests.helpers.magnetics import placeable_original_support


def _index(values, *, mode, cutoff, threshold=0.2, volumes=None, population=None):
    values = np.asarray(values, dtype=float)
    volumes = np.ones_like(values) if volumes is None else volumes
    return sensitivity_doi_index(
        values, volumes, mode=mode, cutoff=cutoff, threshold=threshold, population=population
    )


def test_each_mode_cuts_where_its_definition_says():
    rng = np.random.default_rng(4)
    values = rng.lognormal(0.0, 2.0, 5000)

    index, record = _index(values, mode="percentile", cutoff=30.0)
    cut = np.percentile(values, 30.0)
    clear = np.abs(values - cut) > 1e-9 * cut
    np.testing.assert_array_equal((index <= 0.2)[clear], (values >= cut)[clear])
    assert record["cutoff_sensitivity_per_unit_volume"] == pytest.approx(cut)

    linear = np.linspace(1.0, 100.0, 200)
    index, _ = _index(linear, mode="percent", cutoff=50.0)
    np.testing.assert_array_equal(index <= 0.2, (linear - 1.0) / 99.0 >= 0.5)

    decades = 10 ** np.linspace(-3.0, 1.0, 400)
    index, record = _index(decades, mode="log_percent", cutoff=25.0)
    np.testing.assert_array_equal(index <= 0.2, np.log10(decades) >= -2.0)
    assert record["cutoff_sensitivity_per_unit_volume"] == pytest.approx(1e-2)


def test_the_index_sits_on_the_reference_model_scale():
    values = np.array([0.0, 1e-3, 1e-2, 1e-1, 1.0, np.nan, 50.0])
    population = np.array([True, True, True, True, True, True, False])
    index, record = _index(
        values, mode="log_percent", cutoff=50.0, threshold=0.4, population=population
    )
    assert record["status"] == "ESTIMATED" and record["scale_cells"] == 4
    # Most sensitive 0, least sensitive 1, the cutoff on the threshold; zero sensitivity is
    # unconstrained and a cell above the scale is clipped, not extrapolated.
    assert index[4] == 0.0 and index[1] == 1.0 and index[0] == 1.0
    assert index[2] == pytest.approx(0.6) and index[3] == pytest.approx(0.4 / 1.5)
    assert index[6] == 0.0 and np.isnan(index[5])
    assert np.all(np.diff(index[1:5]) < 0)


def test_volume_normalisation_describes_the_ground_not_the_cell():
    sensitivity = np.array([1.0, 2.0, 4.0, 8.0])
    split, _ = _index(sensitivity, mode="percent", cutoff=40.0)
    # The last cell doubled in size with its sensitivity doubled: the same ground density.
    merged, _ = _index(
        np.array([1.0, 2.0, 4.0, 16.0]),
        mode="percent",
        cutoff=40.0,
        volumes=np.array([1.0, 1.0, 1.0, 2.0]),
    )
    np.testing.assert_allclose(split, merged)


@pytest.mark.parametrize(
    ("mode", "cutoff", "threshold"),
    [("max", 50.0, 0.2), ("percent", 0.0, 0.2), ("percent", 100.0, 0.2), ("percent", 5.0, 1.0)],
)
def test_invalid_cuts_are_refused(mode, cutoff, threshold):
    with pytest.raises(ValueError):
        _index(np.ones(3), mode=mode, cutoff=cutoff, threshold=threshold)


def test_nothing_sensitive_is_not_estimated_rather_than_constrained():
    index, record = _index(np.zeros(4), mode=DEFAULT_MODE, cutoff=MAGNETIC_CUTOFF)
    assert record["status"] == "NOT_ESTIMATED" and np.isnan(index).all()


def test_agreement_counts_each_kind_of_disagreement_by_volume():
    reference = np.array([0.1, 0.1, 0.9, 0.9])
    sensitivity = np.array([0.1, 0.9, 0.1, 0.9])
    record = doi_agreement(
        reference, sensitivity, threshold=0.2, weights=np.array([1.0, 1.0, 2.0, 4.0])
    )
    assert record["agreeing_fraction"] == pytest.approx(5 / 8)
    assert record["constrained_by_reference_pair_only_fraction"] == pytest.approx(1 / 8)
    assert record["constrained_by_sensitivity_only_fraction"] == pytest.approx(2 / 8)


def _uniform_survey(uncertainty=None):
    """A flat block under a square grid of readings 20 m above it."""

    from discretize import TensorMesh
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    from mining_pipeline.core.magnetics.solvers import _survey

    mesh = TensorMesh([[(20.0, 16)], [(20.0, 16)], [(20.0, 10)]], x0=(-160.0, -160.0, -200.0))
    active = np.ones(mesh.n_cells, dtype=bool)
    east, north = np.meshgrid(np.arange(-120.0, 121.0, 20.0), np.arange(-120.0, 121.0, 20.0))
    locations = np.column_stack((east.ravel(), north.ravel(), np.full(east.size, 20.0)))
    count = len(locations)
    prepared = {
        "locations": locations,
        "observed": np.zeros(count),
        "uncertainty": np.ones(count) if uncertainty is None else uncertainty(locations),
        "amplitude": 59_200.0,
        "inclination": 69.0,
        "declination": -8.8,
    }
    survey, data = _survey(prepared)
    simulation = magnetics.simulation.Simulation3DIntegral(
        survey=survey,
        mesh=mesh,
        chiMap=maps.IdentityMap(nP=mesh.n_cells),
        active_cells=active,
        engine="choclo",
        store_sensitivities="ram",
    )
    from scipy import sparse

    weights = sparse.diags(1.0 / data.standard_deviation)
    sensitivity = np.sqrt(simulation.getJtJdiag(np.zeros(mesh.n_cells), W=weights))
    centres = mesh.cell_centers
    core = (np.abs(centres[:, 0]) < 120) & (np.abs(centres[:, 1]) < 120)
    return mesh, sensitivity, core, prepared, simulation


def test_a_uniform_survey_is_constrained_from_the_top_down():
    pytest.importorskip("simpeg")
    mesh, sensitivity, core, _prepared, _simulation = _uniform_survey()
    index, _ = sensitivity_doi_index(
        sensitivity,
        mesh.cell_volumes,
        mode=DEFAULT_MODE,
        cutoff=MAGNETIC_CUTOFF,
        threshold=0.2,
        population=core,
    )
    centres = mesh.cell_centers
    constrained = index <= 0.2
    assert constrained[core].any() and not constrained[core].all()
    columns = 0
    for x in np.unique(centres[core, 0]):
        for y in np.unique(centres[core, 1]):
            column = np.flatnonzero((centres[:, 0] == x) & (centres[:, 1] == y))
            column = column[np.argsort(-centres[column, 2])]
            assert np.all(np.diff(index[column]) >= 0), "less constrained with depth"
            mask = constrained[column]
            # Constrained cells form an unbroken run from the top.
            assert not np.any(~mask[:-1] & mask[1:])
            columns += 1
    assert columns == 144


def test_uncertainties_weight_the_index_and_the_published_sensitivity():
    pytest.importorskip("simpeg")
    from mining_pipeline.core.magnetics.contracts import CampaignSettings
    from mining_pipeline.core.magnetics.solvers import _scalar_inversion

    mesh, uniform, core, _p, _s = _uniform_survey()
    _m, scaled, _c, _p, _s = _uniform_survey(lambda locations: np.full(len(locations), 3.0))
    noisy_east = _uniform_survey(lambda locations: np.where(locations[:, 0] > 0, 10.0, 1.0))
    volumes = mesh.cell_volumes

    def index(values):
        return sensitivity_doi_index(
            values, volumes, mode="log_percent", cutoff=50.0, threshold=0.2, population=core
        )[0]

    # One factor on every reading changes nothing; noisier readings over the east half see
    # less of the ground beneath them than the same readings over the west half.
    np.testing.assert_allclose(index(uniform), index(scaled), atol=1e-12)
    east = index(noisy_east[1])
    centres = mesh.cell_centers
    shallow = core & (centres[:, 2] > -60)
    mirror = {(round(x, 6), round(y, 6), round(z, 6)): i for i, (x, y, z) in enumerate(centres)}
    pairs = [
        (i, mirror[(round(-centres[i, 0], 6), round(centres[i, 1], 6), round(centres[i, 2], 6))])
        for i in np.flatnonzero(shallow & (centres[:, 0] > 40))
    ]
    assert all(east[i] > east[j] for i, j in pairs)

    # The solver publishes the same uncertainty-weighted column norm.
    prepared, simulation = noisy_east[3], noisy_east[4]
    prepared = dict(prepared, observed=simulation.dpred(np.full(mesh.n_cells, 0.01)))
    settings = CampaignSettings(
        target_epsg=32649,
        inversion_max_iterations=1,
        inversion_irls_iterations=0,
        inversion_sensitivity_storage="ram",
    )
    _model, _predicted, published = _scalar_inversion(
        mesh, np.ones(mesh.n_cells, bool), prepared, settings=settings, irls_iterations=0
    )
    explicit = np.sqrt(
        np.sum((np.asarray(simulation.G) / prepared["uncertainty"][:, None]) ** 2, axis=0)
    )
    np.testing.assert_allclose(published, explicit, rtol=1e-4)


def test_the_reference_pair_runs_only_where_the_method_asks_for_it(monkeypatch):
    from mining_pipeline.core.magnetics import depth_of_investigation as doi
    from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError

    def forbidden(*_args, **_kwargs):
        raise AssertionError("the reference pair must not run")

    monkeypatch.setattr(doi, "_doi_smooth_run", forbidden)
    for method, switch, requested in (
        ("reference_pair", False, False),
        ("reference_pair", True, True),
        ("both", False, True),
        ("sensitivity", True, False),
    ):
        settings = CampaignSettings(
            target_epsg=32649, doi_method=method, depth_of_investigation=switch
        )
        assert settings.reference_pair_requested is requested
        if not requested:
            fields, record = doi.estimate_scalar_doi(
                None,
                None,
                {},
                settings=settings,
                lower=0,
                upper=1,
                footprint=None,
                core_depth_m=100.0,
            )
            assert fields == {} and record["status"] == "NOT_REQUESTED"
    defaults = CampaignSettings(target_epsg=32649)
    assert (defaults.doi_method, defaults.doi_sensitivity_mode) == ("reference_pair", DEFAULT_MODE)
    assert defaults.doi_sensitivity_cutoff == MAGNETIC_CUTOFF
    invalid: tuple[dict[str, Any], ...] = (
        {"doi_method": "pair"},
        {"doi_sensitivity_mode": "decibel"},
        {"doi_sensitivity_cutoff": 100.0},
        {"doi_threshold": 0.0},
    )
    for bad in invalid:
        with pytest.raises(MagneticCampaignError):
            CampaignSettings(target_epsg=32649, **bad)


def test_ip_settings_choose_the_doi_method():
    from mining_pipeline.core.ip.contracts import InversionSettings, Settings3D

    assert InversionSettings().reference_pair_requested is True
    assert InversionSettings(doi=False).reference_pair_requested is False
    assert InversionSettings(doi=False, doi_method="both").reference_pair_requested is True
    assert InversionSettings(doi_method="sensitivity").reference_pair_requested is False
    assert Settings3D(doi_sensitivity_mode="percentile").doi_sensitivity_cutoff == ELECTRICAL_CUTOFF
    invalid: tuple[dict[str, Any], ...] = (
        {"doi_method": "reference"},
        {"doi_sensitivity_mode": "linear"},
        {"doi_sensitivity_cutoff": -1.0},
    )
    for bad in invalid:
        with pytest.raises(ValueError):
            InversionSettings(**bad)


def test_a_model_without_a_usable_pair_is_judged_against_its_sensitivity_doi():
    from mining_pipeline.core.magnetics.contracts import CampaignSettings
    from mining_pipeline.core.magnetics.depth_of_investigation import judged_doi

    settings = CampaignSettings(target_epsg=32649, depth_of_investigation=True)
    volumes, core = np.ones(4), np.ones(4, bool)
    sensitivity = (np.array([0.0, 0.1, 0.5, 1.0]), {"status": "ESTIMATED", "threshold": 0.2})
    pair_index = np.array([0.0, 0.0, 0.0, 0.0])

    fields, record = judged_doi(
        ({"doi_index": pair_index}, {"status": "ESTIMATED", "threshold": 0.2}),
        sensitivity,
        settings=settings,
        volumes=volumes,
        core=core,
    )
    assert record["basis"] == "reference_pair" and fields["doi_index"] is pair_index
    assert record["agreement"]["agreeing_fraction"] == pytest.approx(0.5)
    np.testing.assert_array_equal(fields["sensitivity_doi_index"], sensitivity[0])

    failed = {"status": "NOT_ESTIMATED", "reason": "the pair underfit"}
    fields, record = judged_doi(
        ({}, failed), sensitivity, settings=settings, volumes=volumes, core=core
    )
    assert record["basis"] == "sensitivity" and record["status"] == "ESTIMATED"
    assert record["reference_pair"] == failed and "reason" not in record
    assert fields["doi_index"] is sensitivity[0]


def _magnetic_record(**records):
    base = {
        "model_quality": {
            "scalar": {"status": "FIT_TARGET_REACHED"},
            "mvi": {"status": "FIT_TARGET_REACHED"},
        },
        "campaign_status": "PRODUCTION",
    }
    return {**base, **records}


def test_magnetic_decision_support_names_the_doi_it_was_judged_against():
    from mining_pipeline.core.magnetics.model_quality import (
        magnetic_doi_basis,
        magnetic_model_support,
    )

    sensitivity = {"status": "ESTIMATED", "basis": "sensitivity", "threshold": 0.2}
    failed_pair = {
        **sensitivity,
        "reference_pair": {"status": "NOT_ESTIMATED", "reason": "the pair underfit"},
    }
    record = _magnetic_record(
        depth_of_investigation=failed_pair, mvi_depth_of_investigation=sensitivity
    )
    for kind in ("scalar", "mvi"):
        support = magnetic_model_support(record, kind)
        assert support.doi_state == "computed" and support.eligible
        assert "sensitivity DOI" in support.decision_basis
        assert magnetic_doi_basis(record, kind) == "sensitivity"
    assert (
        "not usable: the pair underfit" in magnetic_model_support(record, "scalar").decision_basis
    )
    # Records from before the sensitivity DOI: the scalar pair, and no MVI depth support.
    legacy = _magnetic_record(
        depth_of_investigation={"status": "ESTIMATED", "threshold": 0.2},
        mvi_depth_of_investigation={"status": "NOT_ESTIMATED", "reason": "scalar only"},
    )
    assert magnetic_doi_basis(legacy, "scalar") == "reference_pair"
    assert magnetic_model_support(legacy, "mvi").doi_state == "not_estimated"
    assert "reference-model DOI" in magnetic_model_support(legacy, "scalar").decision_basis


def test_ip_decision_support_falls_back_to_the_sensitivity_doi():
    from mining_pipeline.core.ip.model_support import (
        electrical_cell_support,
        electrical_model_support,
        ip_doi_basis,
    )

    fits = {"dc": {"status": "FIT_TARGET_REACHED"}, "ip": {"status": "FIT_TARGET_REACHED"}}
    record = {
        **fits,
        "settings": {"doi": False},
        "depth_of_investigation": {
            "dc": {"usable": False, "method": "not computed"},
            "ip": {"usable": False, "method": "not computed"},
            "basis": {"dc": "sensitivity", "ip": "sensitivity"},
            "threshold": 0.4,
        },
    }
    support = electrical_model_support(record)
    assert support.doi_state == "computed" and support.eligible
    assert "sensitivity DOI" in support.decision_basis and ip_doi_basis(record) == "sensitivity"
    cells = {
        "easting": np.zeros(2),
        "northing": np.zeros(2),
        "elevation_m": np.zeros(2),
        "cell_m": np.ones(2),
        "chargeability_mv_v": np.ones(2),
        "in_core": np.ones(2),
        "doi_ip_index": np.array([0.3, 0.5]),
    }
    assert electrical_cell_support(cells, record).tolist() == [True, False]
    # A requested pair that failed is named, and the sensitivity DOI still judges the model.
    record["depth_of_investigation"]["ip"] = {
        "usable": False,
        "method": "Absolute model difference divided by reference difference",
        "reason": "Conductivity background did not achieve the configured fit target.",
    }
    failed = electrical_model_support(record)
    assert failed.doi_state == "computed" and failed.eligible
    assert "requested reference pair was not usable (Conductivity background" in (
        failed.decision_basis
    )
    # Without a sensitivity basis a switched-off pair is still only "disabled".
    del record["depth_of_investigation"]["basis"]
    assert electrical_model_support(record).doi_state == "disabled"


def test_electrical_models_judge_each_quantity_by_its_usable_doi():
    from mining_pipeline.core.ip.inversion import ElectricalModels
    from mining_pipeline.core.ip.solvers import FitResult

    pair, sensitivity = np.zeros(3), np.full(3, 0.5)
    fit = FitResult(np.zeros(3), np.zeros(1), np.ones(3), {})
    models = ElectricalModels(
        dc=fit,
        ip=fit,
        sparse_ip=None,
        dc_doi=pair,
        ip_doi=np.full(3, np.nan),
        doi_metadata={"dc": {"usable": True}, "ip": {"usable": False}},
        dc_uncertainty=np.ones(1),
        ip_uncertainty=np.ones(1),
        dc_floor=0.0,
        dc_sensitivity_doi=sensitivity,
        ip_sensitivity_doi=sensitivity,
        sensitivity_doi_metadata={"dc": {"status": "ESTIMATED"}, "ip": {"status": "ESTIMATED"}},
    )
    assert models.judged_doi("dc") == (pair, "reference_pair")
    assert models.judged_doi("ip") == (sensitivity, "sensitivity")


def _block_file(path, values: dict):
    import pyvista as pv

    grid = pv.ImageData(dimensions=(3, 3, 3), spacing=(10.0, 10.0, 10.0), origin=(0, 0, -20))
    grid = grid.cast_to_unstructured_grid()
    for name, value in values.items():
        grid.cell_data[name] = np.full(grid.n_cells, value, dtype=float)
    grid.save(path)
    return path


def test_magnetic_members_are_judged_against_the_sensitivity_doi(tmp_path):
    pytest.importorskip("pyvista")
    from mining_pipeline.core.interpretation.magnetic_members import magnetic_members
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    grid = VoxelGrid(origin=(0.0, 0.0, -20.0), cell=10.0, shape=(2, 2, 2))
    ground = np.zeros((2, 2))
    spec = {"doi_threshold": 0.2, "maximum_depth_m": 100.0, "sensitivity_percentile": 0.0}
    # The base model's reference pair says constrained, the sensitivity DOI says not.
    _block_file(
        tmp_path / "with_members.vtu",
        {
            "susceptibility_si": 0.01,
            "susceptibility_si_member_01": 0.02,
            "doi_index": 0.0,
            "sensitivity_doi_index": 0.9,
        },
    )
    _block_file(
        tmp_path / "base_only.vtu",
        {"susceptibility_si": 0.01, "doi_index": 0.0, "sensitivity_doi_index": 0.9},
    )
    found = {}
    for name in ("with_members", "base_only"):
        found[name] = magnetic_members(
            {
                **spec,
                "models": [
                    {"pattern": f"{name}.vtu", "quantity": "susceptibility_si", "kind": "scalar"}
                ],
            },
            grid,
            ground,
            resolve=lambda pattern: tmp_path / pattern,
        )
    members = found["with_members"]
    assert members["scopes"][0]["doi_field"] == "sensitivity_doi_index"
    assert not members["members"]["scalar"][0].supported.any()
    base = found["base_only"]
    assert base["scopes"][0]["doi_field"] == "doi_index"
    assert base["members"]["scalar"][0].supported.all()


def test_a_magnetic_run_gives_both_models_their_own_doi(tmp_path, monkeypatch):
    pytest.importorskip("simpeg")
    import pandas as pd
    import pyvista as pv

    from mining_pipeline.core.magnetics import numerical_inversion as driver
    from mining_pipeline.core.magnetics.contracts import CampaignSettings
    from mining_pipeline.core.magnetics.model_quality import magnetic_model_support

    east, north = np.meshgrid(np.arange(0.0, 201.0, 25.0), np.arange(0.0, 201.0, 25.0))
    locations = np.column_stack((east.ravel(), north.ravel(), np.full(east.size, 30.0)))
    topography = np.column_stack((east.ravel(), north.ravel(), np.zeros(east.size)))
    mesh, active = driver._mesh(locations, topography, 25.0, 100.0)
    count = len(locations)
    prepared = {
        "locations": locations,
        "topography": topography,
        "observed": 20.0 * np.exp(-((east.ravel() - 100) ** 2 + (north.ravel() - 100) ** 2) / 5e3),
        "uncertainty": np.full(count, 2.0),
        "amplitude": 59_200.0,
        "inclination": 69.0,
        "declination": -8.8,
        "indices": np.arange(count),
        "selection": "synthetic",
        "original_observation_sha256": "synthetic",
        "removed_median_nt": 0.0,
    }
    frame = pd.DataFrame({"line_id": np.repeat(np.arange(9), 9)})
    monkeypatch.setattr(
        "mining_pipeline.core.magnetics.inversion_scopes._regional_inversion_scopes",
        lambda *a: ([("test", frame, 100.0, True, None)], ()),
    )
    monkeypatch.setattr(driver, "_prepare", lambda *a, **k: prepared)
    monkeypatch.setattr(driver, "_mesh_resolution", lambda *a, **k: (25.0, 25.0, 30.0))
    monkeypatch.setattr(driver, "_mesh", lambda *a: (mesh, active))
    monkeypatch.setattr(driver.cache, "solver_identity", lambda *a, **k: None)
    monkeypatch.setattr(driver.cache, "prepared_digest", lambda *a, **k: "digest")
    monkeypatch.setattr(driver.constraint_models, "build_for_scope", lambda *a, **k: None)
    monkeypatch.setattr(driver, "write_residuals", lambda *a, **k: tmp_path / "residuals.parquet")
    monkeypatch.setattr(
        driver, "original_support", placeable_original_support(tmp_path / "members.parquet")
    )
    settings = CampaignSettings(
        target_epsg=32649,
        doi_method="sensitivity",
        depth_of_investigation=True,
        inversion_max_iterations=6,
        inversion_irls_iterations=1,
    )
    outputs, metrics = driver.run_inversions(
        frame, None, tmp_path, settings, mode="both", render_products=lambda *a, **k: ()
    )
    scope = tmp_path / "test"
    metadata = json.loads((scope / "test_Inversion_Metadata_v01.json").read_text("utf-8"))
    for stem, record_key, kind in (
        ("Scalar_Susceptibility", "depth_of_investigation", "scalar"),
        ("MVI_Sparse_Spherical", "mvi_depth_of_investigation", "mvi"),
    ):
        model = next(scope.glob(f"test_{stem}_Model_v01.vtu"))
        cells = pv.read(model).cell_data
        record = metadata[record_key]
        assert record["status"] == "ESTIMATED" and record["basis"] == "sensitivity"
        assert record["mode"] == DEFAULT_MODE and record["cutoff_percent"] == MAGNETIC_CUTOFF
        assert {"doi_index", "sensitivity_doi_index", "depth_below_surface_m"} <= set(cells)
        doi = np.asarray(cells["doi_index"])
        np.testing.assert_array_equal(doi, np.asarray(cells["sensitivity_doi_index"]))
        assert 0 < np.nanmean(doi <= record["threshold"]) < 1
        assert magnetic_model_support(metadata, kind).doi_state == "computed"
        assert metrics[f"test_{'doi' if kind == 'scalar' else 'mvi_doi'}_basis"] == "sensitivity"
    # Asked for sensitivity only, the run spent nothing on the reference pair.
    assert metadata["depth_of_investigation"]["reference_pair"]["status"] == "NOT_REQUESTED"
    assert "elapsed_seconds" not in metadata["depth_of_investigation"]["reference_pair"]


def _ip_members(tmp_path, base_dc_index=0.1, **declared):
    """Two accepted members of one section, judged as ``declared`` says.

    The base model's reference pair calls every cell constrained for chargeability, and for
    conductivity unless ``base_dc_index`` says otherwise; member 1's own sensitivity DOI calls
    none of the section constrained for IP, and member 2 has no DOI of its own. Neither member
    records its inversion bounds.
    """

    import pandas as pd

    from mining_pipeline.core.interpretation.ip_members import ip_section_members
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    along, elevation = np.meshgrid(np.arange(5.0, 40.0, 10.0), np.arange(-5.0, -40.0, -10.0))
    cells = pd.DataFrame(
        {
            "line_id": "L1",
            "along_m": along.ravel(),
            "easting": along.ravel(),
            "northing": 5.0,
            "elevation_m": elevation.ravel(),
            "cell_m": 10.0,
            "in_core": True,
            # The base model's reference pair says every cell is constrained.
            "doi_ip_index": 0.1,
            "doi_dc_index": base_dc_index,
            "chargeability_mv_v_member_01": along.ravel(),
            "chargeability_mv_v_member_02": along.ravel(),
            # Member 1 recovered a conductivity under which the data see none of the section.
            "sensitivity_doi_ip_index_member_01": 0.9,
            "sensitivity_doi_dc_index_member_01": 0.1,
        }
    )
    cells.to_parquet(tmp_path / "L1_Model_v01.parquet")
    # Pole-pole readings with electrodes at both ends of the section, so it is all measured.
    pd.DataFrame(
        {
            "x_a": [0.0, 20.0],
            "x_m": [20.0, 40.0],
            "x_b": 99999.99,
            "x_n": 99999.99,
            "remote_b": True,
            "remote_n": True,
            "use_ip": True,
        }
    ).to_parquet(tmp_path / "L1_Data_v01.parquet")
    members = [{"accepted": True, "member_field_suffix": f"member_{n:02d}"} for n in (1, 2)]
    (tmp_path / "L1_Metadata_v01.json").write_text(
        json.dumps(
            {
                "dc": {"status": "FIT_TARGET_REACHED"},
                "model_support": ELIGIBLE_SUPPORT,
                "ip": {"status": "FIT_TARGET_REACHED"},
                "sensitivity_ensemble": {"members": members},
            }
        ),
        encoding="utf-8",
    )
    grid = VoxelGrid(origin=(0.0, 0.0, -40.0), cell=10.0, shape=(4, 1, 4))
    return ip_section_members(
        {
            "section_models": ["*_Model_v01.parquet"],
            "lateral_support_m": 20.0,
            "doi_threshold": 0.4,
            **declared,
        },
        grid,
        np.zeros((4, 1)),
        resolve=lambda pattern: tmp_path / pattern,
        notes=[],
    )


def test_ip_section_members_are_judged_against_their_own_sensitivity_doi(tmp_path):
    found = _ip_members(tmp_path)
    first, second = found["members"]
    assert not first.supported.any()
    # Member 2 has no DOI of its own, so it shares the base model's.
    assert second.supported.all()
    (line,) = found["lines"]
    assert line["member_doi"] == "member_sensitivity"
    assert line["judged_by"] == ["base model's judged DOI", "member sensitivity DOI"]
    assert line["supported_section_cells_per_member"] == [0, 16]


def test_ip_section_members_can_be_judged_by_the_base_models_doi(tmp_path):
    found = _ip_members(tmp_path, member_doi="base_judged")
    # Every member now takes the base model's reference pair, whatever its own DOI says.
    assert all(member.supported.all() for member in found["members"])
    (line,) = found["lines"]
    assert line["member_doi"] == "base_judged"
    assert line["judged_by"] == ["base model's judged DOI"]
    with pytest.raises(ValueError, match="member_doi"):
        _ip_members(tmp_path, member_doi="reference")


def test_ip_section_members_can_be_judged_by_the_base_chargeability_doi_alone(tmp_path):
    # The conductivity pair calls the whole section unconstrained; the chargeability pair does not.
    both = _ip_members(tmp_path, base_dc_index=0.9, member_doi="base_judged")
    assert not any(member.supported.any() for member in both["members"])
    alone = _ip_members(tmp_path, base_dc_index=0.9, member_doi="base_judged_ip")
    assert all(member.supported.all() for member in alone["members"])
    (line,) = alone["lines"]
    assert line["member_doi"] == "base_judged_ip"
    assert line["judged_by"] == ["base model's judged chargeability DOI"]
