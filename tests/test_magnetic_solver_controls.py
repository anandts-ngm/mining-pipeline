"""Public solver controls must reach SimPEG without silently changing defaults."""

from types import SimpleNamespace

import numpy as np
import pytest

from mining_pipeline.core.magnetics import cache, solvers
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError


def test_exact_vector_sensitivity_code_is_bound_into_public_solver_identity():
    from mining_pipeline.core.datasets.code_identity import static_dependency_records

    records = static_dependency_records(("mining_pipeline.core.magnetics.numerical_inversion",))
    assert "mining_pipeline.core.magnetics.sensitivity" in {record.module for record in records}


@pytest.mark.parametrize("kind,expected", [("scalar", 30), ("vector", 15)])
def test_default_and_configured_cg_controls_reach_actual_optimizer(monkeypatch, kind, expected):
    from discretize import TensorMesh
    from simpeg import optimization

    mesh = TensorMesh([[20.0] * 2] * 3, x0="CCC")
    active = np.ones(mesh.n_cells, dtype=bool)
    prepared = {
        "locations": np.array([[3.0, 4.0, 50.0], [25.0, 5.0, 55.0]]),
        "observed": np.array([1.0, 2.0]),
        "uncertainty": np.ones(2),
        "amplitude": 50_000.0,
        "inclination": 65.0,
        "declination": 5.0,
    }
    captures = []

    def capture(**kwargs):
        captures.append(kwargs)
        raise RuntimeError("captured before inversion")

    monkeypatch.setattr(optimization, "ProjectedGNCG", capture)
    solve = solvers._scalar_inversion if kind == "scalar" else solvers._vector_inversion
    for settings in (
        CampaignSettings(target_epsg=32649),
        SimpleNamespace(
            inversion_scalar_cg_max_iterations=31,
            inversion_vector_cg_max_iterations=37,
            inversion_cg_relative_tolerance=2e-4,
            inversion_line_search_max_iterations=19,
            inversion_gradient_tolerance=0.04,
            inversion_function_tolerance=0.03,
            inversion_step_tolerance=0.02,
        ),
    ):
        with pytest.raises(RuntimeError, match="captured before inversion"):
            solve(mesh, active, prepared, settings=settings)
    assert captures[0]["cg_maxiter"] == expected
    assert captures[0]["cg_rtol"] == 1e-3
    assert captures[0]["maxIterLS"] == 12
    assert not ({"tolG", "tolF", "tolX"} & captures[0].keys())
    assert captures[1]["cg_maxiter"] == (31 if kind == "scalar" else 37)
    assert captures[1]["cg_rtol"] == 2e-4
    assert captures[1]["maxIterLS"] == 19
    assert captures[1]["tolG"] == 0.04
    assert captures[1]["tolF"] == 0.03
    assert captures[1]["tolX"] == 0.02


@pytest.mark.parametrize("mode", ["ram", "disk", "forward_only"])
def test_explicit_storage_mode_is_not_silently_replaced(mode):
    settings = SimpleNamespace(
        inversion_sensitivity_storage=mode, inversion_sensitivity_memory_gib=1.0
    )
    assert solvers.sensitivity_storage(10, 20, settings)["sensitivity_storage"] == mode


@pytest.mark.parametrize(
    "key,value",
    [
        ("inversion_scalar_cg_max_iterations", 0),
        ("inversion_vector_cg_max_iterations", True),
        ("inversion_line_search_max_iterations", 1.5),
        ("inversion_cg_relative_tolerance", float("nan")),
        ("inversion_cg_relative_tolerance", 0.0),
        ("inversion_cg_relative_tolerance", None),
        ("inversion_gradient_tolerance", "wrong"),
        ("inversion_gradient_tolerance", -1.0),
        ("inversion_function_tolerance", float("inf")),
        ("inversion_step_tolerance", True),
        ("inversion_numba_threads", 0),
        ("inversion_sensitivity_storage", "unknown"),
        ("inversion_sensitivity_storage", "disk"),
        ("inversion_sensitivity_disk_reserve_gib", -1.0),
        ("inversion_validation_batch_size", False),
        ("inversion_sensitivity_directory", " "),
        ("inversion_sensitivity_memory_gib", True),
    ],
)
def test_invalid_solver_controls_fail_at_configuration(key, value):
    with pytest.raises(MagneticCampaignError):
        CampaignSettings(target_epsg=32649, **{key: value})


def test_selected_median_data_and_error_bars_participate_in_prepared_identity():
    prepared: dict = {
        name: np.ones((2, 3)) if name in {"locations", "topography"} else np.ones(2)
        for name in (
            "locations",
            "topography",
            "observed",
            "uncertainty",
            "amplitude",
            "inclination",
            "declination",
        )
    }
    prepared["removed_median_nt"] = 13.0
    original = cache.prepared_digest(prepared, (10, 20, 30), 250, None)
    changed = {**prepared, "removed_median_nt": 14.0}
    assert cache.prepared_digest(changed, (10, 20, 30), 250, None) != original
    changed = {key: np.array(value, copy=True) for key, value in prepared.items()}
    changed["uncertainty"][0] = 2
    assert cache.prepared_digest(changed, (10, 20, 30), 250, None) != original
    changed = {key: np.array(value, copy=True) for key, value in prepared.items()}
    changed["locations"][0, 2] += 26
    assert cache.prepared_digest(changed, (10, 20, 30), 250, None) != original


def test_constraint_bytes_are_part_of_the_numerical_identity(tmp_path):
    constraint = tmp_path / "susceptibility.csv"
    constraint.write_text("susceptibility_si\n0.01\n")
    first = cache.solver_identity(None, constraint_paths=[constraint])
    constraint.write_text("susceptibility_si\n0.02\n")
    assert cache.solver_identity(None, constraint_paths=[constraint]) != first
    assert cache.solver_identity(None) != first


def test_overlapping_constraint_precedence_is_part_of_the_numerical_identity(tmp_path):
    import pandas as pd

    from mining_pipeline.core.magnetics.constraints import build_for_scope

    paths = []
    for name, susceptibility in (("first", 0.01), ("second", 0.1)):
        path = tmp_path / f"{name}_susceptibility.csv"
        pd.DataFrame(
            {
                "easting": [500000.0],
                "northing": [5000000.0],
                "elevation_m": [100.0],
                "susceptibility_si": [susceptibility],
            }
        ).to_csv(path, index=False)
        paths.append(path)
    references = []
    for order in (paths, paths[::-1]):
        constraints = build_for_scope(
            SimpleNamespace(cell_centers=np.array([[500000.0, 5000000.0, 100.0]])),
            np.array([True]),
            order,
            epsg=32646,
            terrain_of=lambda x, y: np.full(len(x), 110.0),
            cell=25,
            core_depth_m=100,
        )
        assert constraints is not None
        references.append(constraints.reference[0])
    assert references == [0.1, 0.01]
    original = cache.solver_identity(None, constraint_paths=paths)
    assert cache.solver_identity(None, constraint_paths=paths[::-1]) != original
    assert cache.solver_identity(None, constraint_paths=[*paths, paths[0]]) != original

    relocated = tmp_path / "relocated"
    relocated.mkdir()
    moved_paths = []
    for path in paths:
        moved = relocated / path.name
        moved.write_bytes(path.read_bytes())
        moved_paths.append(moved)
    assert cache.solver_identity(None, constraint_paths=moved_paths) == original


def test_solver_controls_and_path_roundtrip_and_change_cache_identity(tmp_path):
    import json
    from dataclasses import replace

    settings = CampaignSettings(
        target_epsg=32649,
        inversion_sensitivity_storage="disk",
        inversion_sensitivity_directory=tmp_path,
    )
    restored = CampaignSettings(**json.loads(json.dumps(settings.to_dict())))
    assert restored.inversion_sensitivity_directory == tmp_path
    assert restored.to_dict() == settings.to_dict()
    identity = cache.solver_identity(None, settings=settings)
    for name, value in (
        ("inversion_scalar_cg_max_iterations", 31),
        ("inversion_vector_cg_max_iterations", 31),
        ("inversion_line_search_max_iterations", 22),
        ("inversion_cg_relative_tolerance", 1e-4),
        ("inversion_sensitivity_storage", "forward_only"),
        ("inversion_numba_threads", 1),
        ("inversion_validate_original_response", True),
    ):
        assert cache.solver_identity(None, settings=replace(settings, **{name: value})) != identity
