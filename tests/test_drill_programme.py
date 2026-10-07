from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.contracts import Rig, Settings
from mining_pipeline.core.drilling.evidence import (
    UnsupportedVolumeError,
    Volume,
    read_geochemistry,
    read_volume,
)
from mining_pipeline.core.drilling.planning import directions, intervals, plan_holes


@pytest.mark.parametrize("valley_height", [700.0, np.nan])
def test_search_rejects_a_trajectory_crossing_air_or_unknown_terrain(monkeypatch, valley_height):
    from shapely.geometry import box

    from mining_pipeline.core.drilling import planning

    mesh = _mesh()
    volume = Volume(
        "IP",
        "ip",
        mesh,
        "chargeability_mv_v",
        np.ones(mesh.n_cells, bool),
        10,
        True,
        Path("synthetic.vtu"),
        qualification={
            "fit_status": "SYNTHETIC_ASSUMPTION",
            "doi_state": "synthetic_mask",
            "decision_use": "eligible",
            "decision_basis": "Analytical test fixture; no field validation claimed.",
        },
    )
    chemistry = pd.DataFrame(
        {
            "sample_id": ["sample"],
            "easting": [500210],
            "northing": [5400200],
            "method": ["laboratory"],
            "anomalous": [True],
        }
    )

    def terrain(e, n):
        return np.where((n >= 5400160) & (n <= 5400180), valley_height, 1000.0)

    settings = replace(
        Settings(),
        initial_holes=1,
        reserve_holes=0,
        candidate_limit=1,
        inclinations_deg=(60,),
        azimuth_step_deg=360,
        maximum_length_m=350,
    )
    aim = np.array([500200.0, 5400200.0, 875.0])
    monkeypatch.setattr(planning, "_seeds", lambda *args: [(True, 2, "IP", aim, 0)])
    with pytest.raises(ValueError, match="No supported targets"):
        plan_holes(
            [volume],
            chemistry,
            terrain=terrain,
            boundary=box(499500, 5399500, 500900, 5400900),
            epsg=32649,
            rigs=[Rig("rig", {"HQ": 800}, 1200)],
            settings=settings,
        )


def test_rig_envelope_uses_rope_and_downhole_length():
    rig = Rig("rig", {"HQ": 800, "NQ": 1300}, 1200)
    assert rig.limit("NQ") == 1200
    assert rig.accepts("HQ", 45, 800)
    assert not rig.accepts("NQ", 60, 1250)
    assert not rig.accepts("HQ", 40, 200)
    assert not rig.accepts("UNKNOWN", 60, 200)
    np.testing.assert_allclose(directions(90, 60) * 200, [100, 0, -np.sqrt(3) * 100], atol=1e-9)


def test_intersections_preserve_unmeasured_gaps():
    assert intervals(
        np.arange(2.5, 40, 5), [False, True, True, False, False, True, True, False], step=5, end=40
    ) == [(5, 15), (25, 35)]


def _mesh():
    import pyvista as pv

    mesh = pv.ImageData(
        dimensions=(17, 17, 13), spacing=(25, 25, 25), origin=(500000, 5400000, 700)
    ).cast_to_unstructured_grid()
    xyz = mesh.cell_centers().points
    distance = np.linalg.norm((xyz - [500200, 5400200, 875]) / [75, 75, 50], axis=1)
    mesh["chargeability_mv_v"] = 1 + 25 * np.exp(-(distance**2))
    mesh["doi_ip_index"] = np.full(mesh.n_cells, 0.1)
    mesh["doi_dc_index"] = np.full(mesh.n_cells, 0.2)
    mesh["sensitivity"] = np.ones(mesh.n_cells)
    mesh["in_core"] = np.ones(mesh.n_cells, dtype=np.uint8)
    return mesh


def test_volume_uses_both_doi_indices_and_no_extrapolation(tmp_path):
    mesh = _mesh()
    mesh["doi_dc_index"][0] = 0.8
    path = tmp_path / "model.vtu"
    mesh.save(path)
    volume = read_volume(
        {
            "path": path,
            "name": "test",
            "family": "ip",
            "quantity": "chargeability_mv_v",
            "doi_columns": ["doi_dc_index", "doi_ip_index"],
            "elevation_shift_m": -20,
        },
        terrain=lambda e, n: np.full(len(e), 1000),
        settings=Settings(),
    )
    assert not volume.valid[0]
    assert volume.centres[0, 2] == mesh.cell_centers().points[0, 2] - 20
    value, supported, indices = volume.sample([[499999, 5400100, 800]])
    assert indices[0] == -1 and not supported[0] and np.isnan(value[0])
    with pytest.raises(ValueError, match="both DC"):
        read_volume(
            {
                "path": path,
                "name": "test",
                "family": "ip",
                "quantity": "chargeability_mv_v",
                "doi_columns": ["doi_ip_index"],
            },
            terrain=lambda e, n: np.full(len(e), 1000),
            settings=Settings(),
        )


def test_geochemistry_retains_methods_units_censoring_and_excludes_controls(tmp_path):
    path = tmp_path / "samples.csv"
    pd.DataFrame(
        {
            "id": ["soil-1", "crm"],
            "e": [500000, 500005],
            "n": [5400000, 5400000],
            "type": ["Routine", "CRM"],
            "au": [50, 2000],
            "raw": ["<100", "2000"],
            "xrf": [0.05, 2],
            "xrf_raw": ["<0.05", "2"],
        }
    ).to_csv(path, index=False)
    spec = {
        "name": "population",
        "path": path,
        "epsg": 32649,
        "sample_id": "id",
        "easting": "e",
        "northing": "n",
        "routine_column": "type",
        "routine_values": ["Routine"],
        "elements": {
            "Au": {
                "laboratory": "au",
                "raw": "raw",
                "unit": "ppb",
                "pxrf": "xrf",
                "pxrf_raw": "xrf_raw",
                "pxrf_unit": "ppm",
            }
        },
    }
    values, thresholds = read_geochemistry([spec], target_epsg=32649)
    assert values.sample_id.unique().tolist() == ["soil-1"]
    assert set(values.method) == {"laboratory", "pxrf"}
    np.testing.assert_allclose(values.value_ppm, [0.05, 0.05])
    assert values.censored.all()
    np.testing.assert_allclose(values.detection_limit_ppm, [0.1, 0.05])
    assert values.raw_value.tolist() == ["<100", "<0.05"]
    assert not values.anomalous.any()
    assert set(thresholds.method) == {"laboratory", "pxrf"} and not thresholds.usable.any()


def test_pxrf_anomalies_are_struck_against_their_own_fence_and_stay_unscored(tmp_path):
    path = tmp_path / "screening.csv"
    count = 15
    pd.DataFrame(
        {
            "id": [f"s-{i}" for i in range(count)],
            "e": np.linspace(500000, 500700, count),
            "n": np.full(count, 5400000),
            "au": np.full(count, 50),
            "cu": [20, 22, 25, 21, 24, 26, 23, 22, 25, 24, 21, 23, 26, 22, 500],
        }
    ).to_csv(path, index=False)
    spec = {
        "name": "grid",
        "path": path,
        "epsg": 32649,
        "sample_id": "id",
        "easting": "e",
        "northing": "n",
        "elements": {
            "Au": {"laboratory": "au", "unit": "ppb"},
            "Cu": {"pxrf": "cu", "pxrf_unit": "ppm", "unit": "ppm"},
        },
    }
    values, thresholds = read_geochemistry([spec], target_epsg=32649)
    flagged = values[values.anomalous]
    assert flagged.method.tolist() == ["pxrf"] and flagged.sample_id.tolist() == ["s-14"]
    copper = thresholds[(thresholds.element == "Cu") & (thresholds.method == "pxrf")].iloc[0]
    assert copper.usable and 26 < copper.fence_ppm < 500
    assert not thresholds[thresholds.method == "laboratory"].usable.any()


def test_targeting_excludes_bad_fit_and_missing_requested_doi(tmp_path):
    path = tmp_path / "model.vtu"
    _mesh().save(path)
    spec = {
        "path": path,
        "name": "scalar",
        "family": "magnetic",
        "quantity": "chargeability_mv_v",
        "doi_columns": ["doi_index"],
        "normalized_rms": 3.3,
    }
    arguments = {"terrain": lambda e, n: np.full(len(e), 1000), "settings": Settings()}
    with pytest.raises(UnsupportedVolumeError, match="misfit"):
        read_volume(spec, **arguments)
    spec["normalized_rms"] = 1.05
    with pytest.raises(UnsupportedVolumeError, match="missing requested DOI"):
        read_volume(spec, **arguments)


def test_search_area_excludes_stronger_regional_targets_before_candidate_limit():
    from shapely.geometry import box

    from mining_pipeline.core.drilling.planning import _seeds

    mesh = _mesh()
    xyz = mesh.cell_centers().points
    mesh["chargeability_mv_v"] = np.where(xyz[:, 0] > 500200, 40.0, 15.0)
    volume = Volume(
        "IP",
        "ip",
        mesh,
        "chargeability_mv_v",
        np.ones(mesh.n_cells, bool),
        10,
        True,
        Path("synthetic.vtu"),
        qualification={
            "fit_status": "SYNTHETIC_ASSUMPTION",
            "doi_state": "synthetic_mask",
            "decision_use": "eligible",
            "decision_basis": "Analytical test fixture; no field validation claimed.",
        },
    )
    chemistry = pd.DataFrame(columns=["sample_id", "method", "anomalous"])
    arguments = (
        (volume,),
        lambda e, n: np.full(len(e), 1000),
        replace(Settings(), candidate_limit=1),
        chemistry,
    )
    assert _seeds(*arguments)[0][3][0] > 500200
    seeds = _seeds(*arguments, boundary=box(500000, 5400000, 500200, 5400400))
    assert len(seeds) == 1 and seeds[0][3][0] < 500200


def test_model_threshold_uses_only_the_selected_drill_area(tmp_path):
    from shapely.geometry import box

    mesh = _mesh()
    centres = mesh.cell_centers().points
    mesh["chargeability_mv_v"] = np.where(centres[:, 0] > 500200, 100.0, 15.0)
    path = tmp_path / "regional.vtu"
    mesh.save(path)
    volume = read_volume(
        {
            "path": path,
            "name": "IP",
            "family": "ip",
            "quantity": "chargeability_mv_v",
            "doi_columns": ["doi_dc_index", "doi_ip_index"],
            "planning_area": box(500000, 5400000, 500200, 5400400),
        },
        terrain=lambda e, n: np.full(len(e), 1000),
        settings=Settings(),
    )
    assert volume.threshold == 15
    assert (volume.centres[volume.valid, 0] < 500200).all()


def test_surface_context_does_not_extrapolate_distant_polygons(tmp_path):
    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.core.drilling.context import summarize

    path = tmp_path / "context.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        pd.DataFrame(
            {"class": ["alteration"], "geometry": [box(500000, 5400000, 500100, 5400100)]}
        ),
        geometry="geometry",
        crs=32649,
    ).to_file(path, layer="alteration")
    holes = pd.DataFrame(
        {
            "drill_hole_id": ["local", "remote"],
            "aim_easting": [500050, 501000],
            "aim_northing": [5400050, 5400050],
        }
    )
    results = summarize(
        holes,
        [{"name": "ASTER", "path": path, "layer": "alteration", "attributes": ["class"]}],
        resolve=Path,
        epsg=32649,
    )
    assert results.matched_features.tolist() == [1, 0]
    assert results.attributes.iloc[1] == "[]"
    assert results.nearest_distance_m.iloc[1] == 900


@pytest.mark.parametrize("with_magnetic_tail", [False, True])
@pytest.mark.parametrize("has_commitment", [False, True])
@pytest.mark.parametrize("hole_id_prefix", ["DDH", "KH-20261007"])
def test_trajectory_search_hits_supported_target_and_is_contained(
    with_magnetic_tail, has_commitment, hole_id_prefix
):
    from pyproj import Geod, Transformer
    from shapely.geometry import LineString, box

    mesh = _mesh()
    volume = Volume(
        "IP",
        "ip",
        mesh,
        "chargeability_mv_v",
        np.ones(mesh.n_cells, dtype=bool),
        10,
        True,
        Path("synthetic.vtu"),
        qualification={
            "fit_status": "SYNTHETIC_ASSUMPTION",
            "doi_state": "synthetic_mask",
            "decision_use": "eligible",
            "decision_basis": "Analytical test fixture; no field validation claimed.",
        },
    )
    chemistry = pd.DataFrame(
        {
            "sample_id": ["remote", "screen"],
            "easting": [510000, 500210],
            "northing": [5410000, 5400190],
            "method": ["laboratory", "pxrf"],
            "anomalous": [True, True],
        }
    )
    volumes = [volume]
    if with_magnetic_tail:
        magnetic = mesh.copy()
        magnetic["amplitude"] = np.full(mesh.n_cells, 10.0)
        volumes.append(
            Volume(
                "magnetic",
                "magnetic",
                magnetic,
                "amplitude",
                np.ones(mesh.n_cells, bool),
                1,
                False,
                Path("magnetic.vtu"),
                qualification={
                    "fit_status": "SYNTHETIC_ASSUMPTION",
                    "doi_state": "synthetic_mask",
                    "decision_use": "eligible",
                    "decision_basis": "Analytical test fixture; no field validation claimed.",
                },
            )
        )
    settings = replace(
        Settings(),
        initial_holes=1,
        reserve_holes=0,
        candidate_limit=2,
        maximum_length_m=350,
        **({"hole_id_prefix": hole_id_prefix} if hole_id_prefix != "DDH" else {}),
    )
    boundary = box(499500, 5399500, 500900, 5400900)
    holes, _, profiles, _ = plan_holes(
        volumes,
        chemistry,
        terrain=lambda e, n: np.full(len(e), 1000.0),
        boundary=boundary,
        epsg=32649,
        rigs=[Rig("rig", {"HQ": 800}, 1200)],
        settings=settings,
        committed_holes=[
            {
                "drill_hole_id": f"{hole_id_prefix}-01",
                "aim_easting": 501000,
                "aim_northing": 5401000,
            }
        ]
        if has_commitment
        else (),
    )
    row = holes.iloc[0]
    assert row.drill_hole_id == f"{hole_id_prefix}-{'02' if has_commitment else '01'}"
    if has_commitment:
        with pytest.raises(ValueError, match="No additional supported targets"):
            plan_holes(
                volumes,
                chemistry,
                terrain=lambda e, n: np.full(len(e), 1000.0),
                boundary=boundary,
                epsg=32649,
                rigs=[Rig("rig", {"HQ": 800}, 1200)],
                settings=replace(settings, hole_spacing_m=10000),
                committed_holes=[row.to_dict()],
            )
    assert row.local_lab_samples == 0 and row.anomalous_lab_samples == 0
    # The screening station beside the target is counted and shown, never scored.
    assert row.local_pxrf_samples == 1 and row.anomalous_pxrf_samples == 1
    assert row.nearest_sample_id == "screen" and row.nearest_sample_distance_m < 200
    assert row.confidence == "GEOPHYSICAL_TEST; NO_LOCAL_LAB"
    assert row.source_model == "IP"
    if with_magnetic_tail:
        assert row.seed_source_model == "magnetic"
    assert row.dip_deg == -60  # the lens is not thin enough to infer a tabular structure
    assert row.planned_depth_m < 350
    assert boundary.covers(
        LineString([(row.easting, row.northing), (row.end_easting, row.end_northing)])
    )
    profile = profiles[row.candidate_id]
    assert profile.IP_high.any() and profile.IP_supported.all()
    assert row.target_intercept_to_m + settings.tail_m <= row.planned_depth_m
    assert row.perturbation_hits >= 5
    convert = Transformer.from_crs(32649, 4326, always_xy=True)
    az, _, _ = Geod(ellps="WGS84").inv(
        *convert.transform(row.easting, row.northing),
        *convert.transform(
            row.easting + 100 * np.sin(np.radians(row.azimuth_deg)),
            row.northing + 100 * np.cos(np.radians(row.azimuth_deg)),
        ),
    )
    assert (az - row.azimuth_true_deg + 180) % 360 - 180 == pytest.approx(0, abs=0.01)


def test_incremental_inversion_signature_changes_for_data_and_error_bars():
    from mining_pipeline.engine.workflows.magnetic_refresh import (
        equivalent_prepared,
        prepared_digest,
    )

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
    original = prepared_digest(prepared, (25, 50, 20), 250, None)
    changed = {k: v.copy() for k, v in prepared.items()}
    changed["uncertainty"][0] = 2
    assert prepared_digest(changed, (25, 50, 20), 250, None) != original
    assert not equivalent_prepared(changed, prepared)
    changed = {k: v.copy() for k, v in prepared.items()}
    changed["locations"][0, 2] += 26
    assert prepared_digest(changed, (25, 50, 20), 250, None) != original
    assert not equivalent_prepared(changed, prepared)
    changed = {k: v.copy() for k, v in prepared.items()}
    changed["observed"] += 1e-11
    assert equivalent_prepared(changed, prepared)


def test_reused_inversion_survives_block_renumbering(tmp_path):
    import json

    from mining_pipeline.engine.workflows.magnetic_refresh import _copy_scope

    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    (old / "block_B01_Model.vtu").write_bytes(b"unchanged model")
    (old / "block_B01_Metadata.json").write_text(json.dumps({"scope": "block_B01"}))
    for _ in range(2):
        _copy_scope(old, new, "block_B01", "block_B02")
    assert (new / "block_B02_Model.vtu").read_bytes() == b"unchanged model"
    assert json.loads((new / "block_B02_Metadata.json").read_text())["scope"] == "block_B02"
    assert not (new / "block_B01_Model.vtu").exists()
    assert json.loads((old / "block_B01_Metadata.json").read_text())["scope"] == "block_B01"
