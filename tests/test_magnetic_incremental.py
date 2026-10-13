import json
from dataclasses import asdict

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point, box

from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.engine.workflows import magnetic_refresh as incremental


def _models(source, scope):
    import pyvista as pv

    source.mkdir(parents=True, exist_ok=True)
    model = pv.ImageData(dimensions=(3, 3, 3)).cast_to_unstructured_grid()
    for quantity in (
        "susceptibility_si",
        "sensitivity",
        "magnetization_x_si",
        "magnetization_y_si",
        "magnetization_z_si",
        "magnetization_amplitude_si",
    ):
        model.cell_data[quantity] = np.ones(model.n_cells)
    for suffix in ("MVI_Model.vtu", "Scalar_Model.vtu"):
        model.save(source / (scope + "_" + suffix))
    (source / f"{scope}_Inversion_Metadata.json").write_text(
        json.dumps({"scope": scope, "observations": 1})
    )


def test_constraint_bytes_are_part_of_the_numerical_identity(tmp_path):
    constraint = tmp_path / "susceptibility.csv"
    constraint.write_text("susceptibility_si\n0.01\n")
    first = incremental.cache.solver_identity(None, constraint_paths=[constraint])
    constraint.write_text("susceptibility_si\n0.02\n")
    assert incremental.cache.solver_identity(None, constraint_paths=[constraint]) != first
    assert incremental.cache.solver_identity(None) != first


def test_overlapping_constraint_precedence_invalidates_cached_models(tmp_path):
    from types import SimpleNamespace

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
    original = incremental.cache.solver_identity(None, constraint_paths=paths)
    reversed_order = incremental.cache.solver_identity(None, constraint_paths=paths[::-1])
    source = tmp_path / "inversion"
    _models(source, "block_B01")
    incremental.cache.seal_scope(source, prepared_sha256="observations", identity=original)
    assert incremental.cache.verified_scope(
        source, prepared_sha256="observations", identity=original
    )
    assert not incremental.cache.verified_scope(
        source, prepared_sha256="observations", identity=reversed_order
    )
    assert incremental.cache.solver_identity(None, constraint_paths=[*paths, paths[0]]) != original

    relocated = tmp_path / "relocated"
    relocated.mkdir()
    moved_paths = []
    for path in paths:
        moved = relocated / path.name
        moved.write_bytes(path.read_bytes())
        moved_paths.append(moved)
    assert incremental.cache.solver_identity(None, constraint_paths=moved_paths) == original


@pytest.mark.parametrize(
    "damage", [None, "model", "metadata", "solver", "terrain", "legacy", "rebuild"]
)
def test_all_reused_refresh_recomputes_current_campaign_summary(tmp_path, monkeypatch, damage):
    previous, campaign = tmp_path / "old", tmp_path / "current"
    campaign.mkdir()
    source = previous / "inversion" / "block_B01"
    source.mkdir(parents=True)
    _models(source, "block_B01")
    settings = asdict(
        CampaignSettings(
            target_epsg=32646,
            inversion_mode="both",
            depth_of_investigation=True,
            max_inversion_observations=4000,
            inversion_observation_selection="block",
        )
    )
    old = {
        "settings": settings,
        "metrics": {
            "block_B01_scalar_rmse_nt": 3.5,
            "inversion_skipped_blocks": "REMOVED_BLOCK",
            "inversion_mode": "both",
        },
    }
    current = {
        "settings": settings,
        "metrics": {"inversion_mode": "none"},
        "status": "READY",
        "checks": {"inversion_completed": True},
        "stage": "INVERSION_READY",
        "data_gaps": [],
    }
    (campaign / "campaign.json").write_text(json.dumps(current))
    old_frame, frame = pd.DataFrame({"value": [1]}), pd.DataFrame({"value": [1]})

    def read(root):
        return (
            root / "campaign.json",
            old if root == previous else current,
            {
                "magnetic_observations_10hz": old_frame if root == previous else frame,
                "survey_coverage": None,
                "ground_magnetic_observations": None,
                "ground_magnetic_coverage": None,
            },
        )

    def scopes(observations, *args):
        before = observations is old_frame
        return [
            ("block_B01" if before else "block_B02", observations, 250, True, box(0, 0, 100, 100))
        ], ("REMOVED_BLOCK" if before else "NEW_SHORT_BLOCK",)

    monkeypatch.setattr(incremental, "_campaign", read)
    monkeypatch.setattr(incremental.inversion, "_regional_inversion_scopes", scopes)
    monkeypatch.setattr(incremental.inversion, "_mesh_resolution", lambda *a, **k: (25, 50, 30))
    prepared = {
        k: np.array([1.0])
        for k in (
            "locations",
            "topography",
            "observed",
            "uncertainty",
            "amplitude",
            "inclination",
            "declination",
        )
    }
    monkeypatch.setattr(incremental.inversion, "_prepare", lambda *args: prepared)
    dem = tmp_path / "dem.tif"
    dem.write_bytes(b"terrain fixture")
    identity = incremental.cache.solver_identity(dem, settings=CampaignSettings(**settings))
    sealed = incremental.cache.seal_scope(
        source,
        prepared_sha256=incremental.prepared_digest(
            prepared, (25, 50, 30), 250, box(0, 0, 100, 100)
        ),
        identity=identity,
    )
    if damage == "model":
        (source / "block_B01_MVI_Model.vtu").write_text("{}")
    elif damage == "metadata":
        (source / "block_B01_Inversion_Metadata.json").write_text("{}")
    elif damage == "terrain":
        dem.write_bytes(b"changed terrain")
    elif damage == "solver":
        monkeypatch.setattr(
            incremental.cache,
            "solver_identity",
            lambda *a, **k: {**identity, "code_sha256": "changed"},
        )
    elif damage == "legacy":
        sealed.unlink()
    recalculated = []

    def recompute(*args, **kwargs):
        assert damage is not None, "unchanged verified inversion should be reused"
        recalculated.extend(kwargs["scope_names"])
        destination = campaign / "inversion" / "block_B02"
        _models(destination, "block_B02")
        seal = incremental.cache.seal_scope(
            destination,
            prepared_sha256=incremental.prepared_digest(
                prepared, (25, 50, 30), 250, box(0, 0, 100, 100)
            ),
            identity=incremental.cache.solver_identity(dem, settings=args[3]),
        )
        return (seal,), {"block_B02_scalar_rmse_nt": 2.0}

    monkeypatch.setattr(incremental.inversion, "run_inversions", recompute)
    from mining_pipeline.products import magnetic_inversion

    rebuilt = []

    def rebuild(*args):
        if damage == "rebuild":
            raise RuntimeError("rebuild interrupted")
        rebuilt.append(args[0])

    monkeypatch.setattr(magnetic_inversion, "rebuild_scope", rebuild)
    if damage == "rebuild":
        with pytest.raises(RuntimeError, match="rebuild interrupted"):
            incremental.refresh(campaign, previous=previous, dem=dem)
        written = json.loads((campaign / "campaign.json").read_text())
        assert written["checks"]["inversion_completed"] is False
        assert written["stage"] == "INTERPRETATION_READY"
        return
    decisions = incremental.refresh(campaign, previous=previous, dem=dem)
    assert decisions[0]["action"] == ("REUSED" if damage is None else "REINVERTED")
    assert recalculated == ([] if damage is None else ["block_B02"])
    assert len(rebuilt) == (1 if damage is None else 0)
    assert current["metrics"]["block_B02_scalar_rmse_nt"] == (3.5 if damage is None else 2.0)
    assert current["metrics"]["inversion_mode"] == "both"
    assert current["metrics"]["inversion_skipped_blocks"] == "NEW_SHORT_BLOCK"
    assert current["metrics"]["inversion_scopes"] == 1


def test_reused_scopes_keep_their_inversion_metrics_under_their_current_name():
    document = {"metrics": {"block_B02_observations": 7}}
    old = {
        "metrics": {
            "block_B01_scalar_rmse_nt": 3.5,
            "block_B01_observations": 9,
            "block_B09_scalar_rmse_nt": 1.0,
            "inversion_mode": "both",
            "inversion_skipped_blocks": "B03",
        }
    }
    decisions = [
        {"scope": "block_B02", "previous_scope": "block_B01", "action": "REUSED"},
        {"scope": "block_B05", "previous_scope": None, "action": "REINVERTED"},
    ]
    incremental._carry_reused_metrics(document, old, decisions)
    metrics = document["metrics"]
    assert metrics["block_B02_scalar_rmse_nt"] == 3.5
    assert metrics["block_B02_observations"] == 7  # this run's own value stays
    assert "block_B09_scalar_rmse_nt" not in metrics and "block_B05_scalar_rmse_nt" not in metrics
    assert "inversion_mode" not in metrics and "inversion_skipped_blocks" not in metrics


def test_incremental_inversion_signature_changes_for_data_and_error_bars():
    prepared = {
        name: np.ones((3, 3)) if name in {"locations", "topography"} else np.ones(3)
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
    original = incremental.prepared_digest(prepared, (25, 50, 20), 250, None)
    changed = {k: v.copy() for k, v in prepared.items()}
    changed["uncertainty"][0] = 2
    assert incremental.prepared_digest(changed, (25, 50, 20), 250, None) != original
    assert not incremental.equivalent_prepared(changed, prepared)
    changed = {k: v.copy() for k, v in prepared.items()}
    changed["locations"][0, 2] += 26
    assert incremental.prepared_digest(changed, (25, 50, 20), 250, None) != original
    assert not incremental.equivalent_prepared(changed, prepared)
    changed = {k: v.copy() for k, v in prepared.items()}
    changed["observed"] += 1e-11
    assert incremental.equivalent_prepared(changed, prepared)


def test_reused_inversion_survives_block_renumbering(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    (old / "block_B01_Model.vtu").write_bytes(b"unchanged model")
    (old / "block_B01_Metadata.json").write_text(json.dumps({"scope": "block_B01"}))
    for _ in range(2):
        incremental._copy_scope(old, new, "block_B01", "block_B02")
    assert (new / "block_B02_Model.vtu").read_bytes() == b"unchanged model"
    assert json.loads((new / "block_B02_Metadata.json").read_text())["scope"] == "block_B02"
    assert not (new / "block_B01_Model.vtu").exists()
    assert json.loads((old / "block_B01_Metadata.json").read_text())["scope"] == "block_B01"


def test_refresh_uses_the_same_conservative_uncertainty_as_initial_inversion(tmp_path, monkeypatch):
    manifest = tmp_path / "Test_Magnetic_Campaign_Manifest_v01.json"
    document = {
        "settings": asdict(CampaignSettings(target_epsg=32646, inversion_mode="none")),
        "metrics": {"lolo_rmse_nt": 90.0},
        "status": "PROVISIONAL_NON_SCORING",
        "checks": {},
        "data_gaps": ["No inversion was run: mode none", "No base coverage"],
    }
    frame = gpd.GeoDataFrame(
        pd.DataFrame({"uncertainty_nt": [2.0], "line_id": ["L1"], "geometry": [Point(1, 2)]}),
        crs=32646,
    )  # ty: ignore[no-matching-overload]
    frames = {"magnetic_observations_10hz": frame}
    monkeypatch.setattr(incremental, "_campaign", lambda _: (manifest, document, frames))
    monkeypatch.setattr(incremental, "_scopes", lambda *args: ([], ()))
    incremental.refresh(tmp_path, previous=None, dem=tmp_path / "dem.tif")
    delivered = gpd.read_file(tmp_path / "Test_Magnetic_Campaign_Data_v01.gpkg")
    assert delivered.uncertainty_nt.tolist() == [90.0]
    assert (
        json.loads(manifest.read_text())["metrics"]["provisional_inversion_uncertainty_floor_nt"]
        == 90
    )
    assert "No base coverage" in document["data_gaps"]
    assert "No inversion was run: mode none" in document["data_gaps"]


def test_refresh_does_not_select_disabled_ground_inversion(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("disabled ground inversion must not prepare or select ground scopes")

    monkeypatch.setattr(incremental.inversion, "ground_inversion_frame", unexpected)
    scopes, skipped = incremental._scopes(
        {
            "magnetic_observations_10hz": None,
            "ground_magnetic_observations": pd.DataFrame({"value": [1]}),
        },
        CampaignSettings(target_epsg=32649, invert_ground_survey=False),
        None,
    )
    assert scopes == []
    assert skipped == ()


def test_refresh_with_no_qualified_scopes_preserves_the_data_gap(tmp_path, monkeypatch):
    document = {
        "settings": asdict(CampaignSettings(target_epsg=32649, inversion_min_lines_per_scope=4)),
        "metrics": {},
        "status": "PROVISIONAL_NON_SCORING",
        "stage": "INVERSION_READY",
        "checks": {"inversion_completed": True},
        "data_gaps": ["No inversion was run: insufficient lines"],
    }
    ground = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": ["L1", "L2"], "block_id": ["GROUND-B1"] * 2, "gps_altitude_m": [100.0, 100.0]},
        geometry=[Point(500_000, 5_500_000), Point(500_010, 5_500_000)],
        crs=32649,
    )
    frames = {
        "magnetic_observations_10hz": None,
        "survey_coverage": None,
        "ground_magnetic_observations": ground,
        "ground_magnetic_coverage": None,
    }
    manifest = tmp_path / "campaign.json"
    monkeypatch.setattr(incremental, "_campaign", lambda _: (manifest, document, frames))

    decisions = incremental.refresh(tmp_path, previous=None, dem=tmp_path / "missing.tif")

    assert decisions == []
    written = json.loads(manifest.read_text())
    assert written["checks"]["inversion_completed"] is False
    assert written["stage"] != "INVERSION_READY"
    assert written["metrics"]["inversion_scopes"] == 0
    assert written["metrics"]["inversion_skipped_blocks"] == "GROUND-B1"
    assert "No inversion was run: insufficient lines" in written["data_gaps"]


@pytest.mark.parametrize("products", ["absent", "unsealed", "verified", "stale", "raises"])
def test_refresh_requires_returned_verified_products_to_claim_completion(
    tmp_path, monkeypatch, products
):
    document = {
        "settings": asdict(CampaignSettings(target_epsg=32649)),
        "metrics": {},
        "status": "PRODUCTION",
        "stage": "INVERSION_READY",
        "checks": {"inversion_completed": True},
        "data_gaps": ["No inversion was run: mode none"],
    }
    frames = dict.fromkeys(
        (
            "magnetic_observations_10hz",
            "survey_coverage",
            "ground_magnetic_observations",
            "ground_magnetic_coverage",
        )
    )
    manifest = tmp_path / "campaign.json"
    monkeypatch.setattr(incremental, "_campaign", lambda _: (manifest, document, frames))
    geometry = box(0, 0, 100, 100)
    monkeypatch.setattr(
        incremental,
        "_scopes",
        lambda *args: ([("regional", pd.DataFrame({"value": [1]}), 250, True, geometry)], ()),
    )
    prepared = {
        key: np.array([1.0])
        for key in (
            "locations",
            "topography",
            "observed",
            "uncertainty",
            "amplitude",
            "inclination",
            "declination",
        )
    }
    monkeypatch.setattr(incremental.inversion, "_prepare", lambda *args: prepared)
    monkeypatch.setattr(
        incremental.inversion, "_mesh_resolution", lambda *args, **kwargs: (25, 50, 30)
    )
    dem = tmp_path / "missing.tif"
    scope = tmp_path / "inversion" / "regional"

    def run(*args, **kwargs):
        if products == "raises":
            raise RuntimeError("inversion interrupted")
        if products != "absent":
            _models(scope, "regional")
        if products in {"verified", "stale"}:
            incremental.cache.seal_scope(
                scope,
                prepared_sha256=incremental.prepared_digest(prepared, (25, 50, 30), 250, geometry),
                identity=incremental.cache.solver_identity(dem, settings=args[3]),
            )
        outputs = tuple(scope.glob("*")) if products in {"verified", "unsealed"} else ()
        return outputs, {}

    monkeypatch.setattr(incremental.inversion, "run_inversions", run)
    if products == "raises":
        with pytest.raises(RuntimeError, match="inversion interrupted"):
            incremental.refresh(tmp_path, previous=None, dem=dem)
        written = json.loads(manifest.read_text())
        assert written["checks"]["inversion_completed"] is False
        assert written["stage"] == "INTERPRETATION_READY"
        assert written["inversion_refresh"][0]["action"] == "PENDING_INVERSION"
        return
    decisions = incremental.refresh(tmp_path, previous=None, dem=dem)
    completed = products == "verified"
    written = json.loads(manifest.read_text())
    assert written["checks"]["inversion_completed"] is completed
    assert (written["stage"] == "INVERSION_READY") is completed
    assert written["metrics"]["inversion_scopes"] == int(completed)
    assert (decisions[0]["action"] == "REINVERTED") is completed
    assert ("No inversion was run: mode none" not in written["data_gaps"]) is completed
