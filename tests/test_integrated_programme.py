from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point, box

from mining_pipeline.core.drilling.evidence import Volume
from mining_pipeline.core.drilling.integrated_evidence import IntegratedEvidence, load_history
from mining_pipeline.core.drilling.surfaces import supported_surface
from mining_pipeline.core.trenching.planning import TrenchSettings, plan_trenches


def test_multidirectory_scene_views_keep_core_photo_and_document_links(tmp_path):
    from urllib.parse import unquote, urlsplit

    from mining_pipeline.products.scene_update import rebase_scene_links

    photo = tmp_path / "Core Logging" / "photo.jpg"
    photo.parent.mkdir()
    photo.write_bytes(b"photo")
    url = "Core%20Logging/photo.jpg?view=1#core"
    scene = {
        "core_collections": [{"url": url}],
        "drill_documents": [{"url": "https://example.com/core.pdf"}],
        "drillholes": [{"core_photos": url, "logs": [{"intervals": [{"photo": url}]}]}],
    }
    parent = tmp_path / "04_Magnetics"
    moved = rebase_scene_links(scene, tmp_path, parent)
    links = [
        moved["core_collections"][0]["url"],
        moved["drillholes"][0]["core_photos"],
        moved["drillholes"][0]["logs"][0]["intervals"][0]["photo"],
    ]
    for link in links:
        parsed = urlsplit(link)
        assert (parent / unquote(parsed.path)).resolve() == photo
        assert parsed.query == "view=1" and parsed.fragment == "core"
    assert scene["core_collections"][0]["url"] == url
    assert moved["drill_documents"] == scene["drill_documents"]


def chemistry():
    return pd.DataFrame(
        [
            {
                "sample_id": f"S{i}",
                "easting": 500000 + 20 * i,
                "northing": 5400000,
                "element": "Cu",
                "method": "pxrf",
                "anomalous": True,
                "value_ppm": 100,
            }
            for i in range(5)
        ]
    )


def test_evidence_does_not_count_repeats_elements_or_methods_twice():
    frame = chemistry()
    repeated = pd.concat([frame, frame.assign(element="Zn"), frame.assign(method="laboratory")])
    evidence = IntegratedEvidence(repeated)
    assert evidence.contributions([[500040, 5400000]])["surface"][0] == 20
    assert (
        IntegratedEvidence(pd.concat([frame] * 10)).contributions([[500040, 5400000]])["surface"][0]
        == 10
    )
    assert evidence.contributions([[600000, 5400000]])["surface"][0] == 0


def test_hole_description_distinguishes_historical_enrichment_from_measurement():
    history = pd.DataFrame(
        {
            "hole_id": ["H1", "H1"],
            "easting": [500000, 500000],
            "northing": [5400000, 5400000],
            "element": ["Cu", "Mo"],
            "value_ppm": [200, 3],
            "anomaly_fence_ppm": [100, 20],
            "evidence_strength": [0.5, 0.05],
        }
    )
    details = IntegratedEvidence(chemistry(), historical=history).describe_hole(
        {
            "aim_easting": 500000,
            "aim_northing": 5400000,
            "source_model": "IP",
            "surface_contribution": 10,
            "historical_contribution": 7.5,
            "geology_contribution": 0,
        }
    )
    assert details["historical_elements"] == "Cu"
    assert "Mo" not in details["expected_test"]
    assert details["target_rationale"].startswith(details["expected_test"])


def test_history_drops_invalid_intervals_and_retains_method_quality(tmp_path):
    collars = gpd.GeoDataFrame({"hole_id": ["H1"]}, geometry=[Point(500000, 5400000)], crs=32649)  # ty: ignore[no-matching-overload]
    collars.to_file(tmp_path / "history.gpkg", layer="collars")
    pd.DataFrame(
        {
            "hole_id": ["H1"] * 12,
            "sample_id": [f"A{i}" for i in range(12)],
            "from_m": list(range(11)) + [30],
            "to_m": list(range(1, 12)) + [20],
            "cu": [0.01] * 11 + [100],
            "checked": [""] * 12,
        }
    ).to_csv(tmp_path / "samples.csv", index=False)
    _, records = load_history(
        {
            "collars": "history.gpkg",
            "collar_layer": "collars",
            "samples": "samples.csv",
            "elements": {
                "Cu": [
                    {
                        "column": "cu",
                        "factor_to_ppm": 10000,
                        "method": "spectral",
                        "quality_weight": 0.5,
                    }
                ]
            },
        },
        resolve=lambda x: tmp_path / x,
        epsg=32649,
    )
    assert len(records) == 11
    assert records.value_ppm.max() == 100
    assert records.quality_weight.max() == 0.25
    assert records.evidence_strength.max() <= 0.25


def test_trenches_cross_the_surface_trend_and_leave_unknown_depth_empty():
    evidence = IntegratedEvidence(chemistry())
    trenches, stations, rejected = plan_trenches(
        evidence,
        boundary=box(499900, 5399900, 500200, 5400100),
        terrain=lambda e, n: np.full_like(e, 900),
        epsg=32649,
    )
    assert len(trenches) == 1 and rejected.empty
    row = trenches.iloc[0]
    assert row.azimuth_deg % 180 == pytest.approx(0)
    assert pd.isna(row.excavation_depth_m) and pd.isna(row.rectangular_volume_m3)
    assert row.geometry.has_z
    assert row.samples_within_25m > 0
    assert stations.chainage_m.max() == pytest.approx(row.length_m)


def test_isolated_pxrf_does_not_become_an_excavation():
    evidence = IntegratedEvidence(chemistry().iloc[:1])
    trenches, stations, rejected = plan_trenches(
        evidence,
        boundary=box(499900, 5399900, 500200, 5400100),
        terrain=lambda e, n: np.full_like(e, 900),
        epsg=32649,
    )
    assert trenches.empty and stations.empty
    assert "confirmatory" in rejected.iloc[0].reason


def test_native_contour_keeps_coordinates_and_scalar_threshold(tmp_path):
    import pyvista as pv

    mesh = pv.ImageData(
        dimensions=(8, 8, 8), spacing=(25, 25, 25), origin=(500000, 5400000, 500)
    ).cast_to_unstructured_grid()
    centres = mesh.cell_centers().points
    mesh["value"] = centres[:, 0] - 500000
    volume = Volume(
        "test", "ip", mesh, "value", np.ones(mesh.n_cells, bool), 75, True, tmp_path / "model.vtu"
    )
    surface = supported_surface(volume)
    assert surface.n_cells > 0
    np.testing.assert_allclose(surface.points[:, 0], 500075, atol=1e-6)
    assert surface.points[:, 2].min() >= 500


def test_invalid_trench_dimensions_fail():
    with pytest.raises(ValueError):
        TrenchSettings(excavation_depth_m=-2)


def test_committed_drill_scene_preserves_geometry_and_core_links():
    from mining_pipeline.products.programme_delivery import merge_drillholes

    fixed = {
        "id": "DDH-01",
        "kind": "proposed",
        "e": 500000,
        "n": 5400000,
        "depth_m": 200,
        "dip_deg": -60,
        "logs": [{"photo": "Core/photos/01.jpg"}],
    }
    previous = [fixed, {"id": "DDH-02", "kind": "proposed", "e": 500100}]
    replacement = {"id": "DDH-02", "kind": "proposed", "e": 500300}
    result = merge_drillholes(previous, [replacement], ["DDH-01"])
    assert result == [fixed, replacement]
    result[0]["logs"][0]["photo"] = "changed"
    assert fixed["logs"][0]["photo"] == "Core/photos/01.jpg"
    with pytest.raises(ValueError, match="reuses"):
        merge_drillholes(previous, [fixed], ["DDH-01"])
    with pytest.raises(ValueError, match="absent"):
        merge_drillholes([], [replacement], ["DDH-01"])


@pytest.mark.parametrize("excluded", [False, True])
def test_canonical_body_alignment_preserves_faces_and_updates_part_elevations(excluded):
    import base64

    from mining_pipeline.products.programme_delivery import canonical_bodies

    vertices = np.array([[10, 20, 100], [11, 20, 100], [10, 21, 100]], dtype="<f4")
    faces = base64.b64encode(np.array([[0, 1, 2]], dtype="<u4").tobytes()).decode("ascii")
    body = {
        "scope": "block_B01",
        "qualification": {
            "fit_status": "FIT_TARGET_REACHED",
            "doi_state": "estimated",
            "decision_use": "eligible",
            "decision_basis": "Synthetic qualified geometry test",
        },
        "quantity": "mvi_amplitude",
        "name": "test",
        "level": 1,
        "percentile": 90,
        "vertices": base64.b64encode(vertices.tobytes()).decode("ascii"),
        "faces": faces,
        "parts": [
            {
                "ground_elevation_m": 120,
                "depth_to_top_m": 20,
                "elevation_top_m": 105,
                "elevation_base_m": 95,
            }
        ],
    }
    result = canonical_bodies(
        {"bodies": [body]},
        {"bodies": []},
        {
            "input_spec": {
                "volumes": [{"name": "block_B01_MVI", "scope": "B01", "elevation_shift_m": -26}]
            },
            "excluded_models": [{"model": "block_B01_MVI", "reason": "Fit criterion not met"}]
            if excluded
            else [],
        },
    )
    aligned = np.frombuffer(base64.b64decode(result[0]["vertices"]), dtype="<f4").reshape(-1, 3)
    np.testing.assert_array_equal(aligned[:, :2], vertices[:, :2])
    np.testing.assert_array_equal(aligned[:, 2], 74)
    assert result[0]["faces"] == faces
    assert result[0]["parts"][0]["ground_elevation_m"] == 94
    assert result[0]["parts"][0]["elevation_top_m"] == 79
    assert result[0]["parts"][0]["elevation_base_m"] == 69
    assert result[0]["parts"][0]["depth_to_top_m"] == 20
    assert body["parts"][0]["ground_elevation_m"] == 120
    assert result[0]["planning_excluded"] is excluded
    assert result[0]["visible_default"] is not excluded
    assert result[0]["exclusion_reason"] == ("Fit criterion not met" if excluded else None)


def test_support_sheets_remain_available_without_appearing_as_default_bodies():
    from mining_pipeline.products.programme_delivery import canonical_bodies

    sheet = {"name": "IP threshold", "quantity": "chargeability", "vertices": "unchanged"}
    result = canonical_bodies(
        {"bodies": [{"scope": "IP_3D"}, {"scope": "ip"}]},
        {"bodies": [sheet]},
        {"input_spec": {"volumes": []}, "excluded_models": []},
    )
    assert len(result) == 1
    assert result[0]["scene_role"] == "planning_support"
    assert result[0]["visible_default"] is False
    assert result[0]["vertices"] == "unchanged"
    assert "diagnostic" in result[0]["name"]
    assert "visible_default" not in sheet
    refreshed = canonical_bodies(
        {"bodies": []},
        {"bodies": result},
        {"input_spec": {"volumes": []}, "excluded_models": []},
    )
    assert refreshed == result


def test_block_scope_intersects_licence_and_preserves_coverage_gaps():
    from mining_pipeline.core.drilling.scope import planning_area

    licence = gpd.GeoDataFrame(geometry=[box(0, 0, 100, 100)], crs=32649)  # ty: ignore[no-matching-overload]
    footprints = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["B01", "B01", "B02"]},
        geometry=[box(-10, 10, 30, 90), box(40, 10, 70, 90), box(75, 10, 90, 90)],
        crs=32649,
    )
    scoped = planning_area(licence, footprints=footprints, blocks=["B01"])
    area = scoped.geometry.union_all()
    assert area.area == 60 * 80
    assert not area.covers(Point(35, 50))
    assert not area.covers(Point(80, 50))
    assert not area.covers(Point(-5, 50))
    for blocks in ([], ["TYPO"], "B01"):
        with pytest.raises(ValueError):
            planning_area(licence, footprints=footprints, blocks=blocks)


def test_block_scope_can_be_further_narrowed_by_an_explicit_boundary():
    from mining_pipeline.core.drilling.scope import planning_area

    licence = gpd.GeoDataFrame(geometry=[box(0, 0, 100, 100)], crs=32649)  # ty: ignore[no-matching-overload]
    boundary = gpd.GeoDataFrame(geometry=[box(25, 25, 75, 75)], crs=32649)  # ty: ignore[no-matching-overload]
    footprints = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["B01"]}, geometry=[box(50, 0, 100, 100)], crs=32649
    )
    area = planning_area(licence, boundary=boundary, footprints=footprints, blocks=["B01"])
    assert area.geometry.iloc[0].equals(box(50, 25, 75, 75))


def test_trench_slope_includes_cross_slope():
    trenches, stations, rejected = plan_trenches(
        IntegratedEvidence(chemistry()),
        boundary=box(499900, 5399900, 500200, 5400100),
        terrain=lambda e, n: 900 + 0.6 * (e - 500000),
        epsg=32649,
    )
    assert trenches.empty and stations.empty
    assert rejected.reason.str.contains("slope").all()


def test_station_method_aggregation_is_order_independent():
    source = pd.concat([chemistry().iloc[:1], chemistry().iloc[:1].assign(method="laboratory")])

    def run(frame):
        return plan_trenches(
            IntegratedEvidence(frame),
            boundary=box(499900, 5399900, 500200, 5400100),
            terrain=lambda e, n: np.full_like(e, 900),
            epsg=32649,
        )[0]

    first, last = run(source), run(source.iloc[::-1])
    assert len(first) == len(last) == 2
    pd.testing.assert_frame_equal(first, last)


def shallow_volume(family="ip", depth=50):
    import pyvista as pv

    mesh = pv.ImageData(
        dimensions=(21, 21, 2), spacing=(10, 10, 10), origin=(499950, 5399900, 900 - depth - 5)
    ).cast_to_unstructured_grid()
    xy = mesh.cell_centers().points
    mesh["value"] = np.where(abs(xy[:, 0] - 500040) < 11, 20.0, 1.0)
    return Volume(
        "model",
        family,
        mesh,
        "value",
        np.ones(mesh.n_cells, bool),
        10,
        True,
        Path("model.vtu"),
        qualification={
            "fit_status": "SYNTHETIC_ASSUMPTION",
            "doi_state": "synthetic_mask",
            "decision_use": "eligible",
            "decision_basis": "Analytical test fixture; no field validation claimed.",
        },
    )


@pytest.mark.parametrize("family", ["ip", "magnetic"])
def test_shallow_models_change_trench_direction_but_deep_models_do_not(family):
    args = {
        "evidence": IntegratedEvidence(chemistry()),
        "boundary": box(499900, 5399900, 500200, 5400100),
        "terrain": lambda e, n: np.full_like(e, 900),
        "epsg": 32649,
    }
    base, _, _ = plan_trenches(**args)
    new, _, _ = plan_trenches(**args, volumes=[shallow_volume(family)])
    deep, _, _ = plan_trenches(**args, volumes=[shallow_volume(family, depth=200)])
    assert base.iloc[0].azimuth_deg == 0
    assert new.iloc[0].azimuth_deg == 90
    assert new.iloc[0][family + "_contribution"] > 0
    assert deep.iloc[0].azimuth_deg == base.iloc[0].azimuth_deg
    assert deep.iloc[0][family + "_contribution"] == 0


def test_geophysical_response_does_not_extend_beyond_supported_cells():
    from mining_pipeline.core.trenching.evidence import ShallowModelEvidence

    volume = shallow_volume()
    volume.valid[:] = False
    volume.valid[200] = True
    model = ShallowModelEvidence([volume], lambda e, n: np.full_like(e, 900), 100)
    result = model.evaluate(np.array([[500040, 5400000], [800000, 5400000]]))
    assert result["ip_support_fraction"] == 0


def test_uniform_supported_volume_uses_exact_cell_boundary():
    volume = shallow_volume()
    volume.mesh["value"][:] = 20
    surface = supported_surface(volume)
    assert surface.n_cells > 0 and surface.n_open_edges == 0
    np.testing.assert_allclose(surface.bounds, volume.mesh.bounds)
    assert "Boundary of supported target cells" in str(surface.field_data["render_method"][0])


@pytest.mark.parametrize("committed_ids", [[], ["ACTIVE-01"]])
def test_drill_products_complete_when_no_trench_is_supported(tmp_path, committed_ids):
    import json

    from mining_pipeline.products.exploration_programme import write_programme
    from mining_pipeline.products.qgis_project import write_layered_qgz

    evidence = IntegratedEvidence(chemistry().iloc[:1])
    boundary = box(499900, 5399900, 500200, 5400100)

    def terrain(e, n):
        return np.full_like(e, 900)

    trenches, stations, rejected = plan_trenches(
        evidence, boundary=boundary, terrain=terrain, epsg=32649
    )
    holes = pd.DataFrame(
        [
            {
                "drill_hole_id": "DDH-01",
                "stage": "INITIAL",
                "easting": 500050.0,
                "northing": 5400000.0,
                "end_easting": 500100.0,
                "end_northing": 5400000.0,
                "rl_m": 900.0,
                "end_elevation_m": 813.4,
                "planned_depth_m": 100.0,
                "vertical_drop_m": 86.6,
                "azimuth_deg": 90.0,
                "azimuth_true_deg": 90.0,
                "dip_deg": -60.0,
                "rig": "test",
                "core_size": "HQ",
                "source_model": "model",
                "target_intercept_from_m": 40.0,
                "target_intercept_to_m": 60.0,
                "expected_test": "Geophysical target",
                "inclination_basis": "scout design",
                "surface_anomaly_elements": "Cu",
                "nearby_historical_holes": "",
                "perturbation_hits": 1,
                "perturbation_cases": 1,
            }
        ]
    )
    metadata = {
        "project": "Test programme",
        "epsg": 32649,
        "initial_metres": 100,
        "reserve_metres": 0,
        "score": "fixture",
        "input_spec": {"trenching": {}},
        "trench_status": "NO_ELIGIBLE_TRENCHES",
        "trench_screening": rejected.to_dict("records"),
        "committed_hole_ids": committed_ids,
    }
    write_layered_qgz(tmp_path / "Drill_Programme.qgz", epsg=32649, title="Drilling", layers=[])
    write_programme(
        tmp_path,
        holes=holes,
        trenches=trenches,
        stations=stations,
        evidence=evidence,
        volumes=[shallow_volume()],
        terrain=terrain,
        metadata=metadata,
        boundary=boundary,
    )
    assert gpd.read_file(tmp_path / "Exploration_Programme.gpkg", layer="planned_trench").empty
    assert (tmp_path / "Drill_Programme.qgz").exists()
    assert "DDH-01" in (tmp_path / "Drill_Programme.html").read_text()
    assert not (tmp_path / "Drill_Programme.pdf").exists()
    text = (tmp_path / "Drill_Programme.html").read_text(encoding="utf8")
    assert "No trench proposed" in text and "DDH-01" in text
    if committed_ids:
        assert "ACTIVE-01" in text and "remaining proposals" in text
        assert "Committed_Drill_Collars.csv" in (tmp_path / "Drill_Programme.html").read_text()
    info = json.loads((tmp_path / "Exploration_Programme.json").read_text())
    assert info["trenches"] == 0 and info["initial_metres"] == 100
