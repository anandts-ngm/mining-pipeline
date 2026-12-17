"""The geological scenarios' magnetic likelihood and the weights' effective sample size."""

import json
import math
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.geology.drill_ensemble import VoxelUnits
from mining_pipeline.core.geology.magnetic_likelihood import (
    class_prior,
    magnetic_likelihood,
    marginal_log_likelihood,
    regional_columns,
    unit_fractions,
)
from mining_pipeline.core.geology.scenario_weighting import (
    effective_size,
    effective_size_record,
    tempered_update,
)


def _problem(seed=3, readings=5):
    rng = np.random.default_rng(seed)
    design = rng.normal(0.0, 200.0, (readings, 2))
    mean = np.array([0.01, 0.02])
    variance = np.array([1e-4, 4e-4])
    sd = np.full(readings, 2.0)
    observed = design @ np.array([0.015, 0.01]) + rng.normal(0.0, 2.0, readings)
    return design, observed, sd, mean, variance


def _dense(design, observed, sd, mean, variance, extra=None):
    """log N(d; A mu, A Sigma A' + C_d + extra), the readings' full covariance."""

    covariance = design @ np.diag(variance) @ design.T + np.diag(sd**2)
    if extra is not None:
        covariance = covariance + extra
    residual = observed - design @ mean
    _, log_det = np.linalg.slogdet(covariance)
    return -0.5 * (
        len(observed) * math.log(2 * math.pi)
        + log_det
        + residual @ np.linalg.solve(covariance, residual)
    )


def test_the_closed_form_is_the_marginal_over_the_susceptibility_priors():
    design, observed, sd, mean, variance = _problem()
    closed = marginal_log_likelihood(design, observed, sd, mean, variance).log_likelihood
    assert closed == pytest.approx(_dense(design, observed, sd, mean, variance), abs=1e-9)
    # Monte Carlo: the readings' density averaged over susceptibilities drawn from their priors.
    from scipy.special import logsumexp

    rng = np.random.default_rng(11)
    draws = 400_000
    chi = rng.normal(mean, np.sqrt(variance), (draws, 2))
    residual = observed[None, :] - chi @ design.T
    log_density = (
        -0.5 * np.sum((residual / sd) ** 2, axis=1)
        - np.log(sd).sum()
        - 0.5 * len(observed) * math.log(2 * math.pi)
    )
    estimate = logsumexp(log_density) - math.log(draws)
    weights = np.exp(log_density - log_density.max())
    relative_se = math.sqrt(np.var(weights) / draws) / weights.mean()
    assert abs(closed - estimate) < 4 * relative_se + 1e-3


def test_the_fitted_susceptibilities_are_the_posterior_mean():
    design, observed, sd, mean, variance = _problem()
    fitted = marginal_log_likelihood(design, observed, sd, mean, variance)
    prior = np.diag(variance)
    gain = prior @ design.T @ np.linalg.inv(design @ prior @ design.T + np.diag(sd**2))
    assert fitted.fitted == pytest.approx(mean + gain @ (observed - design @ mean))
    covariance = prior - gain @ design @ prior
    assert fitted.fitted_sd == pytest.approx(np.sqrt(np.diag(covariance)))


def test_the_regional_level_and_plane_are_marginalised_away():
    design, observed, sd, mean, variance = _problem(readings=8)
    xy = np.random.default_rng(5).uniform(0.0, 2000.0, (8, 2))
    for kind, shift in (("level", [350.0]), ("plane", [350.0, -40.0, 15.0])):
        regional = regional_columns(xy, kind)
        base = marginal_log_likelihood(design, observed, sd, mean, variance, regional)
        moved = marginal_log_likelihood(
            design, observed + regional @ np.array(shift), sd, mean, variance, regional
        )
        # A regional field of any size changes neither the likelihood nor the susceptibilities.
        assert moved.log_likelihood == pytest.approx(base.log_likelihood, abs=1e-8)
        assert moved.fitted == pytest.approx(base.fitted)
        assert moved.regional - base.regional == pytest.approx(shift)
        # The flat prior is the limit of a Gaussian one as it widens, less the constant every
        # scenario sharing the regional terms shares.
        terms = regional.shape[1]
        gaps = [
            abs(
                _dense(design, observed, sd, mean, variance, tau**2 * regional @ regional.T)
                + 0.5 * terms * math.log(2 * math.pi * tau**2)
                - base.log_likelihood
            )
            for tau in (1e2, 1e3)
        ]
        assert gaps[1] < gaps[0] and gaps[1] < 1e-3


def test_a_regional_term_must_be_a_level_or_a_plane():
    with pytest.raises(ValueError, match="level"):
        regional_columns(np.zeros((3, 2)), "quadratic")


def test_a_rock_class_prior_is_its_rows_moment_matched():
    granite = {"rock": "granite", "range_si": [0.0, 0.05], "average_si": 0.0025}
    assert class_prior([granite]) == pytest.approx((0.0025, 0.0125**2))
    gabbro = {"rock": "gabbro", "range_si": [0.001, 0.09], "average_si": 0.07}
    diorite = {"rock": "diorite", "range_si": [0.0006, 0.12], "average_si": 0.085}
    mean, variance = class_prior([gabbro, diorite])
    assert mean == pytest.approx(0.0775)
    sds = np.array([0.089, 0.1194]) / 4
    means = np.array([0.07, 0.085])
    assert variance == pytest.approx(np.mean(sds**2 + means**2) - 0.0775**2)
    with pytest.raises(ValueError, match="outside its range"):
        class_prior([{"rock": "x", "range_si": [0.0, 0.01], "average_si": 0.02}])


def test_the_effective_sample_size_of_known_weights():
    assert effective_size([1, 1, 1, 1]) == pytest.approx(4.0)
    assert effective_size([5, 0, 0, 0]) == pytest.approx(1.0)
    assert effective_size([2, 1, 1]) == pytest.approx(16 / 6)
    assert effective_size([0.5, 0.25, 0.25]) == pytest.approx(16 / 6)


def test_a_tempered_update_keeps_the_floor_and_records_the_untempered_size():
    prior = np.full(8, 1 / 8)
    log_likelihood = np.array([0.0, -50.0, -60.0, -80.0, -90.0, -100.0, -120.0, -200.0])
    weights, ess, alpha, untempered = tempered_update(
        prior, log_likelihood, minimum_ess_fraction=0.25
    )
    assert untempered == pytest.approx(1.0)
    assert 0 < alpha < 1 and ess == pytest.approx(2.0, rel=1e-6)
    assert effective_size(weights) == pytest.approx(ess)
    # A likelihood that leaves enough in play is not tempered.
    gentle = tempered_update(prior, 0.01 * log_likelihood, minimum_ess_fraction=0.25)
    assert gentle[2] == 1.0 and gentle[1] == pytest.approx(gentle[3])


def test_the_divergence_from_the_prior_of_known_weights():
    from mining_pipeline.core.drilling.information import realised_information

    assert realised_information([0.25, 0.25, 0.25, 0.25]) == 0.0
    assert realised_information([0.7, 0.2, 0.1], [7, 2, 1]) == pytest.approx(0.0, abs=1e-12)
    assert realised_information([1.0, 0.0, 0.0, 0.0]) == pytest.approx(math.log(4))
    assert realised_information([0.5, 0.5, 0.0, 0.0]) == pytest.approx(math.log(2))
    closed = 0.8 * math.log(0.8 / 0.6) + 0.2 * math.log(0.2 / 0.4)
    assert realised_information([4.0, 1.0], [0.6, 0.4]) == pytest.approx(closed)
    assert realised_information([0.5, 0.5], [1.0, 0.0]) == math.inf


def test_weights_worth_few_scenarios_are_flagged_with_the_reason():
    even = np.full(64, 1 / 64)
    quiet = effective_size_record({"drill_logs": even}, {}, flag_fraction=0.5)
    assert quiet["flagged"] == [] and quiet["finding"] is None and quiet["flag_below"] == 32.0
    # Weights the evidence did not move have nothing to read.
    assert quiet["drill_logs_kl_nats"] == 0.0 and quiet["reading"] is None
    assert quiet["kl_ceiling_nats"] == pytest.approx(math.log(64))
    narrow = np.r_[np.full(16, 1 / 16), np.zeros(48)]
    record = effective_size_record(
        {"drill_logs": even, "with_magnetics": narrow},
        {"with_magnetics": (1.3, 0.004)},
        flag_fraction=0.5,
    )
    assert record["drill_logs"] == pytest.approx(64.0)
    assert record["with_magnetics"] == pytest.approx(16.0)
    assert record["with_magnetics_kl_nats"] == pytest.approx(math.log(4))
    assert record["flagged"] == ["with_magnetics"]
    assert record["with_magnetics_untempered"] == 1.3
    assert record["with_magnetics_temperature"] == 0.004
    assert "16.0 of 64" in record["finding"] and "leave 1.3" in record["finding"]
    assert "too narrow" in record["finding"]
    assert "1.39 nats" in record["reading"] and "worth 16.0 of 64" in record["reading"]
    assert "large divergence with a small effective sample size" in record["reading"]


def _block_units(fields, cell=50.0, origin=(0.0, 0.0, 800.0), shape=(8, 8, 4)):
    """A voxel block of ``fields`` (scenarios, cells in image order) with no air above it."""

    nx, ny, nz = shape
    lower = np.array(origin)

    def locate(points):
        ijk = np.floor((np.asarray(points) - lower) / cell).astype(int)
        inside = ((ijk >= 0) & (ijk < np.array(shape))).all(axis=1)
        return np.where(inside, (ijk[:, 2] * ny + ijk[:, 1]) * nx + ijk[:, 0], -1)

    return VoxelUnits(
        locate=locate,
        units=lambda scenario, located: np.asarray(fields[scenario])[located],
        scenarios=len(fields),
        cell_m=cell,
        bounds=(
            lower[0],
            lower[0] + nx * cell,
            lower[1],
            lower[1] + ny * cell,
            lower[2],
            lower[2] + nz * cell,
        ),
    )


def _halves(shape=(8, 8, 4), cell=50.0):
    """Two scenarios of a block, unit 0 west of a north-south contact and unit 1 east of it:
    the contact at x = 200 m, then at x = 100 m."""

    nx, ny, nz = shape
    x = (np.arange(nx) + 0.5) * cell
    return [
        np.broadcast_to((x >= contact).astype(int), (nz, ny, nx)).ravel() for contact in (200, 100)
    ]


def test_each_cell_takes_its_share_of_each_unit():
    voxels = _block_units(_halves())
    centres = np.array([[200.0, 100.0, 900.0], [100.0, 100.0, 900.0], [900.0, 100.0, 900.0]])
    sizes = np.array([[100.0, 100.0, 100.0], [25.0, 25.0, 25.0], [100.0, 100.0, 100.0]])
    shares = unit_fractions(centres, sizes, voxels, 2).toarray()
    # Columns: scenario 0's units 0, 1 and unmodelled ground, then scenario 1's.
    assert shares[0] == pytest.approx([0.5, 0.5, 0.0, 0.0, 1.0, 0.0])
    assert shares[1] == pytest.approx([1.0, 0.0, 0.0, 0.0, 1.0, 0.0])
    assert shares[2] == pytest.approx([0.0, 0.0, 1.0, 0.0, 0.0, 1.0])


# --------------------------------------------------------------------------- a sealed scope

GRANITE, VOLCANIC = 0.001, 0.03
FIELD = {"amplitude_nt": 57000.0, "inclination_deg": 65.0, "declination_deg": 2.0}


def _scope_mesh():
    """A 25 m octree under flat ground at 1,000 m, refined about the ground as a scope's is."""

    from discretize import TreeMesh
    from discretize.utils import active_from_xyz

    from mining_pipeline.core.magnetics.inversion_mesh import refine_ground

    mesh = TreeMesh(
        [np.full(32, 25.0), np.full(32, 25.0), np.full(32, 25.0)],
        origin=(-200.0, -200.0, 600.0),
        diagonal_balance=True,
    )
    gx, gy = np.meshgrid(np.arange(-190.0, 600.0, 20.0), np.arange(-190.0, 600.0, 20.0))
    ground = np.column_stack([gx.ravel(), gy.ravel(), np.full(gx.size, 1000.0)])
    refine_ground(mesh, ground, levels=0)
    return mesh, active_from_xyz(mesh, ground)


def _true_model(mesh, active):
    """Scenario 0 of :func:`_halves` with granite west of 200 m and volcanic rock east of it,
    no susceptibility outside the block."""

    centres = np.asarray(mesh.cell_centers)[active]
    inside = (
        (centres[:, 0] > 0)
        & (centres[:, 0] < 400)
        & (centres[:, 1] > 0)
        & (centres[:, 1] < 400)
        & (centres[:, 2] > 800)
    )
    return np.where(inside, np.where(centres[:, 0] < 200, GRANITE, VOLCANIC), 0.0)


def _readings():
    gx, gy = np.meshgrid(12.3 + 45.0 * np.arange(9), 17.1 + 45.0 * np.arange(9))
    return np.column_stack([gx.ravel(), gy.ravel(), np.full(gx.size, 1002.0)])


def _forward(mesh, active, receivers, model):
    from simpeg import maps
    from simpeg.potential_fields import magnetics

    receiver = magnetics.receivers.Point(receivers, components=["tmi"])
    source = magnetics.sources.UniformBackgroundField(
        receiver_list=[receiver],
        amplitude=FIELD["amplitude_nt"],
        inclination=FIELD["inclination_deg"],
        declination=FIELD["declination_deg"],
    )
    simulation = magnetics.simulation.Simulation3DIntegral(
        survey=magnetics.survey.Survey(source),
        mesh=mesh,
        chiMap=maps.IdentityMap(nP=int(active.sum())),
        active_cells=active,
        engine="choclo",
        store_sensitivities="forward_only",
    )
    return np.asarray(simulation.dpred(model))


def _sealed_scope(root, *, campaign_status=None, tile_size_m=None):
    """A scope folder as a magnetic run writes it, its readings made from the true model with
    2 nT of noise. Returns the scalar model's path."""

    mesh, active = _scope_mesh()
    model = _true_model(mesh, active)
    receivers = _readings()
    predicted = _forward(mesh, active, receivers, model)
    observed = predicted + np.random.default_rng(7).normal(0.0, 2.0, len(predicted))
    folder = root / "inversion" / "block_TEST"
    folder.mkdir(parents=True)
    full = np.full(mesh.n_cells, np.nan)
    full[active] = model
    path = folder / "block_TEST_Scalar_Susceptibility_Model_v01.vtu"
    mesh.to_vtk({"susceptibility_si": full}).save(path)
    pd.DataFrame(
        {
            "easting_m": receivers[:, 0],
            "northing_m": receivers[:, 1],
            "gps_altitude_m": receivers[:, 2],
            "terrain_m": np.full(len(receivers), 1000.0),
            "observed_nt": observed,
            "uncertainty_nt": np.full(len(receivers), 2.0),
            "predicted_nt": predicted,
        }
    ).to_parquet(folder / "block_TEST_Scalar_Data_Residuals_v01.parquet")
    metadata = {
        "inducing_field": FIELD,
        "base_cell_m": 25.0,
        "settings": {"inversion_tile_size_m": tile_size_m, "inversion_tile_buffer_m": 100.0},
        "model_quality": {"scalar": {"status": "FIT_TARGET_REACHED"}},
        "depth_of_investigation": {"status": "ESTIMATED", "basis": "sensitivity"},
        **({} if campaign_status is None else {"campaign_status": campaign_status}),
    }
    (folder / "block_TEST_Inversion_Metadata_v01.json").write_text(
        json.dumps(metadata), encoding="utf-8"
    )
    return path


def test_a_sealed_scope_is_rebuilt_and_forward_models_its_own_model(tmp_path):
    from mining_pipeline.core.magnetics.sealed_scope import (
        operator_check,
        read_scope,
        scope_response,
    )

    path = _sealed_scope(tmp_path)
    mesh, active = _scope_mesh()
    scope = read_scope(path)
    assert scope.mesh.n_cells == mesh.n_cells and scope.cells == int(active.sum())
    assert np.allclose(scope.mesh.cell_centers, mesh.cell_centers)
    assert scope.support.eligible
    response, tiles = scope_response(scope, scope.susceptibility)
    assert tiles == 0
    check = operator_check(scope, response[:, 0])
    assert check["rms_difference_nt"] < 0.01


def test_a_scope_fitted_with_pooled_bins_is_not_rebuilt_as_a_centre_operator(tmp_path):
    """Its residual table holds the bins at their centres, which is not its operator
    (``pooled_bins.py``)."""

    from mining_pipeline.core.magnetics.sealed_scope import read_scope

    path = _sealed_scope(tmp_path)
    record = path.parent / "block_TEST_Inversion_Metadata_v01.json"
    metadata = json.loads(record.read_text(encoding="utf-8"))
    metadata["settings"]["inversion_bin_operator"] = "pooled"
    record.write_text(json.dumps(metadata), encoding="utf-8")
    with pytest.raises(ValueError, match="pooled operator"):
        read_scope(path)


def test_a_tiled_scope_forward_models_with_the_inversions_tiles(tmp_path):
    from mining_pipeline.core.magnetics.sealed_scope import read_scope, scope_response

    path = _sealed_scope(tmp_path, tile_size_m=200.0)
    scope = read_scope(path)
    response, tiles = scope_response(scope, scope.susceptibility)
    assert tiles > 1
    # Tiles coarsen the ground far from their readings, so they differ a little from the
    # untiled operator the readings were made with.
    difference = response[:, 0] - scope.predicted
    assert np.sqrt(np.mean(difference**2)) < 0.05 * np.sqrt(np.mean(scope.predicted**2))


RULES = [{"name": "granite", "map_codes": ["γ"]}, {"name": "volcanic", "map_codes": ["D₁ul"]}]


def _magnetic_ensemble(tmp_path, monkeypatch, *, block, notes):
    """The ensemble of two scenarios of an 8 x 8 x 4 block of 50 m cells, granite west of a
    contact and volcanic rock east of it: the contact at x = 200 m (the truth), or at 100 m."""

    import pyvista as pv

    from mining_pipeline.core.drilling.hole_evidence import class_rules, no_hole_evidence
    from mining_pipeline.core.geology import geological_model
    from mining_pipeline.core.geology.drill_ensemble import geology_ensemble
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    tmp_path.mkdir(parents=True, exist_ok=True)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"CODE": ["γ₂C₂b", "D₁ul"], "NAME": ["granite", "basalt"]},
        geometry=[box(0, 0, 200, 400), box(200, 0, 400, 400)],
        crs=32649,
    ).to_file(tmp_path / "map.gpkg", layer="geology", driver="GPKG")
    voxels = pv.ImageData(dimensions=(9, 9, 5), spacing=(50.0, 50.0, 50.0), origin=(0, 0, 800))
    for index, field in enumerate(_halves()):
        voxels.cell_data[f"scenario_{index:03d}"] = field
    voxels.cell_data["above_ground"] = np.zeros(voxels.n_cells, bool)
    voxels.cell_data["geological_support"] = np.ones(voxels.n_cells, np.uint8)
    path = tmp_path / "model.vtu"
    voxels.cast_to_unstructured_grid().save(path)
    model = SimpleNamespace(
        voxels=path,
        manifest_path=None,
        units=[SimpleNamespace(code="γ₂C₂b"), SimpleNamespace(code="D₁ul")],
        manifest={
            "scenarios": [{"field": "scenario_000", "id": 0}, {"field": "scenario_001", "id": 1}],
            "resolution": {"cell_m": 50.0},
        },
    )
    monkeypatch.setattr(geological_model, "build_geological_model", lambda *a, **k: model)
    spec = {
        "map": {
            "path": str(tmp_path / "map.gpkg"),
            "layer": "geology",
            "code_column": "CODE",
            "name_column": "NAME",
            "age_tokens": [["C₂b", "Middle Carboniferous"]],
        },
        "model_settings": {"cell_m": 50.0},
        "likelihood": {
            "sample_step_m": 5.0,
            "correlation_length_m": 10.0,
            "historical_error_rate": 0.2,
            "recent_error_rate": 0.1,
            "position_draws": 4,
            "minimum_ess_fraction": 0.25,
        },
        "effective_sample_size_flag_fraction": 0.5,
    }
    out = tmp_path / "geology"
    out.mkdir()
    # The block is bound to the likelihood and handed to the ensemble, as the workflow does it
    # (drill_targeting.geology_ensemble).
    geology = geology_ensemble(
        spec,
        no_hole_evidence(class_rules(RULES)),
        VoxelGrid(origin=(0.0, 0.0, 800.0), cell=50.0, shape=(8, 8, 4)),
        terrain=lambda e, n: np.full(np.broadcast(np.asarray(e), np.asarray(n)).shape, 1000.0),
        epsg=32649,
        out=out,
        resolve=lambda value: value,
        notes=notes,
        rng=np.random.default_rng(0),
        magnetic=None
        if block is None
        else partial(magnetic_likelihood, block, resolve=lambda value: value),
    )
    return geology, out


def _block(path):
    from mining_pipeline.core.processing_standard import operation_standard

    laid = operation_standard("drilling.calculate")["geology?"]["magnetic_likelihood?"]
    return {**laid, "models": [str(path)], "basis": "test"}


def test_the_true_two_unit_scenario_takes_the_weight(tmp_path, monkeypatch):
    notes = []
    path = _sealed_scope(tmp_path / "run")
    geology, out = _magnetic_ensemble(tmp_path, monkeypatch, block=_block(path), notes=notes)
    assert geology["weights"][0] > 0.99
    summary = geology["summary"]
    magnetic = summary["magnetic_likelihood"]
    assert magnetic["contributes"] and magnetic["temperature"] == 1.0
    assert magnetic["scopes"][0]["read"] and magnetic["readings"] == 81
    assert magnetic["scopes"][0]["operator_check"]["rms_difference_nt"] < 0.01
    effective = summary["scenario_weights_effective_size"]
    assert effective["drill_logs"] == pytest.approx(2.0)
    assert effective["with_magnetics"] == pytest.approx(1.0, abs=1e-3)
    # No hole moved the even prior; the readings moved it almost to one scenario of two.
    assert effective["drill_logs_kl_nats"] == 0.0
    assert effective["with_magnetics_kl_nats"] == pytest.approx(math.log(2), abs=1e-2)
    assert effective["reading"] in notes
    table = pd.read_csv(out / "Geology_Scenario_Weights.csv")
    assert table.weight_drill_logs.tolist() == [0.5, 0.5]
    assert table.magnetic_log_likelihood[0] > table.magnetic_log_likelihood[1] + 50
    fitted = pd.read_csv(out / "Geology_Magnetic_Susceptibilities.csv")
    truth = fitted[fitted.scenario == 0].set_index("unit")
    assert truth.loc["D₁ul", "fitted_si"] == pytest.approx(VOLCANIC, rel=0.1)
    assert truth.loc["γ₂C₂b", "fitted_si"] == pytest.approx(GRANITE, abs=0.003)
    assert truth.loc["γ₂C₂b", "rock_class"] == "granite"
    saved = np.load(out / "Geology_Classes.npz")
    assert saved["weights"] == pytest.approx(geology["weights"])
    assert saved["weights_drill_logs"].tolist() == [0.5, 0.5]


def test_a_diagnostic_magnetic_run_weighs_nothing(tmp_path, monkeypatch):
    notes = []
    path = _sealed_scope(tmp_path / "run", campaign_status="PROVISIONAL_NON_SCORING")
    geology, out = _magnetic_ensemble(tmp_path, monkeypatch, block=_block(path), notes=notes)
    assert geology["weights"].tolist() == [0.5, 0.5]
    assert geology["magnetic_log_likelihood"] is None
    magnetic = geology["summary"]["magnetic_likelihood"]
    assert not magnetic["contributes"] and not magnetic["scopes"][0]["read"]
    assert magnetic["scopes"][0]["decision_use"] == "diagnostic_only"
    assert any("diagnostic_only" in note and "do not weigh" in note for note in notes)
    assert any("no magnetic scope named is eligible" in note for note in notes)
    assert "with_magnetics" not in geology["summary"]["scenario_weights_effective_size"]
    assert not (out / "Geology_Magnetic_Susceptibilities.csv").exists()


def test_without_the_block_the_outputs_are_the_ones_written_before(tmp_path, monkeypatch):
    notes = []
    geology, out = _magnetic_ensemble(tmp_path / "plain", monkeypatch, block=None, notes=notes)
    table = (out / "Geology_Scenario_Weights.csv").read_bytes()
    assert pd.read_csv(out / "Geology_Scenario_Weights.csv").columns.tolist() == [
        "field",
        "scenario",
        "log_likelihood",
        "posterior_weight",
        "weight",
    ]
    saved = np.load(out / "Geology_Classes.npz")
    assert sorted(saved.files) == [
        "classes",
        "holes",
        "log_likelihood",
        "weighting_applied",
        "weights",
    ]
    assert "magnetic_likelihood" not in geology["summary"]
    assert geology["summary"]["scenario_weights_effective_size"]["drill_logs"] == 2.0
    assert notes == []
    # A block whose readings are diagnostic only changes none of the written weights either.
    path = _sealed_scope(tmp_path / "run", campaign_status="PROVISIONAL_NON_SCORING")
    _, diagnostic = _magnetic_ensemble(
        tmp_path / "diagnostic", monkeypatch, block=_block(path), notes=[]
    )
    assert (diagnostic / "Geology_Scenario_Weights.csv").read_bytes() == table
    again = np.load(diagnostic / "Geology_Classes.npz")
    assert sorted(again.files) == sorted(saved.files)
    for name in saved.files:
        assert np.array_equal(again[name], saved[name])


def test_the_run_binds_each_named_model_with_its_readings_and_record(tmp_path):
    from mining_pipeline.core.geology.magnetic_likelihood import source_paths

    path = _sealed_scope(tmp_path / "run")
    pattern = str(tmp_path / "run" / "inversion" / "*" / "*_Scalar_Susceptibility_Model_v01.vtu")
    found = {item.name for item in source_paths({"models": [pattern]}, lambda value: value)}
    assert found == {
        path.name,
        "block_TEST_Scalar_Data_Residuals_v01.parquet",
        "block_TEST_Inversion_Metadata_v01.json",
    }
    # A pattern that matches nothing is bound as named, so the run is refused for it.
    missing = str(tmp_path / "elsewhere" / "*.vtu")
    assert source_paths({"models": [missing]}, lambda value: value) == [Path(missing)]
    assert source_paths(None, lambda value: value) == []


def test_a_blind_model_weighs_the_geology_by_the_magnetics_after_withholding_logs(monkeypatch):
    from mining_pipeline.core.geology.scenario_weighting import posterior_weights
    from mining_pipeline.engine.workflows import drill_holdout

    captured = {}
    monkeypatch.setattr(
        drill_holdout,
        "target_model",
        lambda *args, geology_weights=None, **kwargs: captured.update(weights=geology_weights),
    )
    logs = np.array([[0.0, -1.0], [-2.0, 0.0], [-1.0, -1.0], [-3.0, -0.5]])
    magnetic = np.array([0.0, -0.5, -4.0, -1.0])
    geology = {"holes": ["A", "B"], "weighting_applied": True, "log_likelihood": logs}
    ctx = SimpleNamespace(spec={"geology": {"likelihood": {"minimum_ess_fraction": 0.25}}})

    def blind(geology):
        # The blind model reads only the shared geology before the target model, stubbed here.
        drill_holdout._blind_model(
            ctx,
            cast(Any, None),
            cast(Any, SimpleNamespace(geology=geology)),
            exclude=["A"],
            rng=None,
            label="test",
            realisations=None,
        )
        return captured["weights"]

    without_hole, _, _ = posterior_weights(logs, exclude=[0], minimum_ess_fraction=0.25)
    assert blind(geology) == pytest.approx(without_hole)
    expected, _, _, _ = tempered_update(without_hole, magnetic, minimum_ess_fraction=0.25)
    assert blind({**geology, "magnetic_log_likelihood": magnetic}) == pytest.approx(expected)


def test_a_class_without_a_published_range_is_refused(tmp_path, monkeypatch):
    path = _sealed_scope(tmp_path / "run")
    block = _block(path)
    block["susceptibility_si"] = {
        key: value for key, value in block["susceptibility_si"].items() if key != "volcanic"
    }
    with pytest.raises(ValueError, match="no published range for volcanic"):
        _magnetic_ensemble(tmp_path, monkeypatch, block=block, notes=[])


def _magnetic_runs(tmp_path) -> dict[str, str]:
    """Two sealed magnetic runs' scalar and MVI model files, each in its scope folder, as the
    patterns a specification names them by."""

    found = {}
    for run in ("run_a", "run_b"):
        scope = tmp_path / run / "phases" / "11" / "scientific" / "inversion" / "block_B01"
        scope.mkdir(parents=True)
        for kind in ("Scalar_Susceptibility", "MVI_Sparse_Spherical"):
            (scope / f"block_B01_{kind}_Model_v01.vtu").write_text("", encoding="utf-8")
        found[run] = str(scope.parent / "*" / "*_Model_v01.vtu")
    return found


def _dependence_spec(likelihood_run: str, source_run: str, groups) -> dict[str, Any]:
    scalar = likelihood_run.replace("*_Model_v01", "*_Scalar_Susceptibility_Model_v01")
    return {
        "geology": {"magnetic_likelihood": {"models": [scalar]}},
        "geophysics": {"magnetics": {"models": [{"pattern": source_run}]}},
        "targets": {
            "sources": {"geology": {}, "magnetics": {}},
            **({"dependent_sources": groups} if groups is not None else {}),
        },
    }


def test_a_magnetic_likelihood_over_the_magnetic_sources_run_must_be_declared_dependent(
    tmp_path,
):
    from mining_pipeline.engine.workflows.drill_dependence import check_dependent_sources

    runs = _magnetic_runs(tmp_path)
    # The same readings weighing the geology and read again as the magnetic source are refused.
    with pytest.raises(ValueError, match="count again as the magnetic source"):
        check_dependent_sources(_dependence_spec(runs["run_a"], runs["run_a"], None), Path)
    with pytest.raises(ValueError, match="dependent_sources"):
        check_dependent_sources(
            _dependence_spec(runs["run_a"], runs["run_a"], [["ip", "magnetics"]]), Path
        )
    # Grouped, the cautious rule combines them as one piece of evidence.
    check_dependent_sources(
        _dependence_spec(runs["run_a"], runs["run_a"], [["geology", "magnetics", "ip"]]), Path
    )
    # Another run's readings are other evidence.
    check_dependent_sources(_dependence_spec(runs["run_a"], runs["run_b"], None), Path)


def test_a_source_named_in_two_dependent_groups_is_refused(tmp_path):
    from mining_pipeline.engine.workflows.drill_dependence import check_dependent_sources

    runs = _magnetic_runs(tmp_path)
    groups = [["geology", "modelled_structure"], ["geology", "magnetics"]]
    with pytest.raises(ValueError, match="in two groups"):
        check_dependent_sources(_dependence_spec(runs["run_a"], runs["run_a"], groups), Path)
