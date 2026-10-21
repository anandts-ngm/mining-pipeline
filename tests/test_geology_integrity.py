"""Source-oracle and physical-support regressions for isolated geological products."""

from __future__ import annotations

import dataclasses
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point, box

from mining_pipeline.core.geology import chronostratigraphy as chrono
from mining_pipeline.core.geology import geological_model as gm
from mining_pipeline.core.geology.evidence_ledger import EvidenceLedger
from mining_pipeline.engine.workflows import geological_mapping


def _cover(logs):
    unit = gm.UnitSpec("Q", "Q", "Q", "cover", 1.0, (1.0, 1.0, 0.0))
    polygons = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"code": ["Q"]}, geometry=[box(-2000, -2000, 2000, 2000)], crs=32649
    )
    summary = pd.DataFrame(
        [
            {
                "hole_id": f"H{i}",
                "easting": x,
                "northing": y,
                "ground_m": 900.0,
                "cover_thickness_m": depth,
                "bedrock_class": "sediment",
            }
            for i, (x, y, depth) in enumerate(logs)
        ]
    )
    return gm.cover_model([unit], polygons, summary)


def test_conflicting_colocated_cover_logs_remain_explicit_without_a_false_exact_fit():
    cover = _cover([(0.0, 0.0, 2.0), (0.0, 0.0, 20.0)])
    assert len(cover.pins) == 0
    assert {row["hole_id"] for row in cover.observations} == {"H0", "H1"}
    assert cover.issues[0]["kind"] == "conflicting_colocated_logs"
    assert not cover.qualified_at([0.0], [0.0])[0]
    assert cover.thickness_at([0.0], [0.0])[0] == 15.0  # declared mapped assumption


def test_agreeing_colocated_repeats_keep_their_sources_without_leaking_into_holdout():
    cover = _cover([(0.0, 0.0, 2.0), (0.0, 0.0, 2.0)])
    assert len(cover.pins) == 1
    assert {row["hole_id"] for row in cover.observations} == {"H0", "H1"}
    np.testing.assert_allclose(cover.thickness_at([0.0], [0.0]), [2.0], atol=1e-8)
    # Holding out the location removes both repeat descriptions of its one constraint.
    np.testing.assert_allclose(cover.held_out_at_pins(), [15.0], atol=1e-8)


def test_sharp_independent_adjacent_logs_are_honoured_but_amplified_extrapolation_is_unqualified():
    cover = _cover([(0.0, 0.0, 2.0), (1.0, 0.0, 20.0)])
    np.testing.assert_allclose(cover.thickness_at([0.0, 1.0], [0.0, 0.0]), [2.0, 20.0], atol=1e-7)
    assert cover.qualified_at([0.0, 1.0], [0.0, 0.0]).all()
    assert not cover.qualified_at([100.0], [0.0])[0]
    assert len(cover.observations) == 2


def test_ill_conditioned_cover_keeps_observations_and_abstains_from_its_influence():
    cover = _cover([(0.0, 0.0, 2.0), (0.001, 0.0, 20.0)])
    assert len(cover.observations) == 2
    assert not cover.qualified_at([100.0], [0.0])[0]
    assert any(issue["kind"] == "ill_conditioned_covariance" for issue in cover.issues)
    assert cover.qualified_at([1000.0], [0.0])[0]  # unaffected mapped baseline


def test_single_log_covariance_has_an_independent_analytical_oracle():
    cover = gm.CoverModel((), np.array([[0.0, 0.0, 20.0]]), gm.ModelSettings())
    # Wendland C2 at half the radius is (1/2)^4 * (4/2 + 1) = 3/16.
    np.testing.assert_allclose(cover.thickness_at([0.0, 150.0, 300.0], [0.0] * 3), [20, 3.75, 0])


@pytest.mark.parametrize("value", ["A.", "A ", "NUL.txt", "COM¹", "bad:name", "bad?name"])
def test_scene_names_obey_the_existing_windows_component_contract(tmp_path, value):
    import json

    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps({"epsg": 32649, "scenes": [{"id": value, "path": "unused.hdf"}]}),
        encoding="utf-8",
    )
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="portable|directory|identifier"):
        geological_mapping.execute(spec, output, render=False)
    assert not output.exists()


def test_geometry_reconciliation_retains_identical_and_empty_attributes_from_every_source(tmp_path):
    ledger = EvidenceLedger("AREA", {"geology": "GEO"})
    for name, values in [
        ("A", {"lithology": "granite"}),
        ("B", {"lithology": "granite"}),
        ("C", {}),
    ]:
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"source_raw_filename": [name], "source_group": [name]},
            geometry=[box(0, 0, 10, 10)],
            crs=32649,
        )
        ledger.admit(tmp_path / "evidence.gpkg", "geology", frame, [values])
        ledger.admit(tmp_path / "evidence.gpkg", "geology", frame, [values])
    assert {row["source_raw_filename"] for row in ledger.attributes} == {"A", "B", "C"}
    assert {row["feature_id"] for row in ledger.attributes} == {"AREA-GEO-0001"}
    assert len(ledger.attributes) == 3


def test_source_attribute_joins_are_scoped_to_their_actual_geopackage(tmp_path):
    from mining_pipeline.core.spatial import vector_io

    ledger = EvidenceLedger("AREA", {"geology": "GEO", "alteration": "ALT"})
    packages = []
    for layer in ("geology", "alteration"):
        path = tmp_path / f"{layer}.gpkg"
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"source_raw_filename": [f"{layer}.csv"]}, geometry=[box(0, 0, 10, 10)], crs=32649
        )
        fresh, _ = ledger.admit(path, layer, frame, [{}])
        vector_io.write_layer(fresh, path, layer)
        packages.append((path, layer))
    for path, layer in packages:
        ledger.write_attributes(path, "source_attributes")
        recorded = vector_io.read_layer(path, "source_attributes")
        assert recorded["evidence_layer"].tolist() == [layer]
        assert recorded["source_raw_filename"].tolist() == [f"{layer}.csv"]


@pytest.mark.parametrize("text", ["150 +/- 5 Ma", "150 ± 5 Ma", "150 ± 5 Ma (2σ)"])
def test_numeric_age_keeps_central_age_and_stated_uncertainty_without_inventing_bounds(text):
    reading = chrono.read_numeric_age(text)
    assert reading is not None
    assert reading.central_ma == 150.0
    assert reading.uncertainty_ma == 5.0
    assert reading.interval_ma is None
    assert reading.source == text
    units, _ = gm.prepare_units(
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"code": ["A"], "age": [text]}, geometry=[box(0, 0, 10, 10)], crs=32649
        ),
        (0, 0, 10, 10),
    )
    assert units[0].age_ma == 150.0
    assert units[0].age_interval_ma is None
    assert units[0].age_uncertainty_ma == 5.0


@pytest.mark.parametrize("text", ["150-200 Ma", "200 – 150 Ma", "150 Ma to 200 Ma"])
def test_numeric_age_range_preserves_both_explicit_endpoints(text):
    assert gm.read_unit_age(text)[0] == (150.0, 200.0)


@pytest.mark.parametrize("text", ["150-200 Ma", "150 Ma"])
def test_explicit_numeric_age_is_not_falsely_attributed_to_the_ics_chart(text):
    units, _ = gm.prepare_units(
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"code": ["A"], "age": [text]}, geometry=[box(0, 0, 10, 10)], crs=32649
        ),
        (0, 0, 10, 10),
    )
    assert "stated" in units[0].stack_basis
    assert chrono.CHART not in units[0].stack_basis


@pytest.mark.parametrize(
    "text", ["-150 Ma", "150 +/- -5 Ma", "150 +/- 5 Ma ± 2 Ma", "150 bananas 5 Ma"]
)
def test_malformed_numeric_age_is_unassessed_instead_of_an_invented_point(text):
    assert gm.read_unit_age(text) == (None, "")


def test_miaolingian_matches_the_versioned_primary_chart():
    # ICS v2026/06, https://stratigraphy.org/ICSchart/ChronostratChart2026-06.pdf: the base of the
    # Wuliuan moved from ~509 to ~506.5 Ma in v2024/12.
    middle, early = chrono.read_age("Middle Cambrian"), chrono.read_age("Early Cambrian")
    assert middle is not None and early is not None
    assert middle.interval_ma == (497.0, 506.5)
    assert early.interval_ma == (506.5, 538.8)


def _geology():
    frame = box(599800, 4999800, 601400, 5001400)
    intrusion = Point(600600, 5000600).buffer(240)
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "code": ["gJ", "D2"],
            "age": ["Jurassic", "Middle Devonian"],
            "lithology": ["granite", "sandstone"],
        },
        geometry=[intrusion, frame.difference(intrusion)],
        crs=32649,
    )


def _terrain(x, y):
    x, y = np.asarray(x), np.asarray(y)
    missing = (x > 600450) & (x < 600750) & (y > 5000450) & (y < 5000750)
    return np.where(missing, np.nan, 900.0)


@pytest.fixture(scope="module")
def gap_model(tmp_path_factory):
    pytest.importorskip("gempy")
    return gm.build_geological_model(
        _geology(),
        tmp_path_factory.mktemp("ground-support"),
        data_prefix="Gap",
        target_epsg=32649,
        extent_xy=(600000, 5000000, 601200, 5001200),
        terrain_of=_terrain,
        settings=gm.ModelSettings(cell_m=100, margin_m=0, depth_m=200, scenarios=False),
    )


def test_solver_estimated_ground_never_restores_supplied_terrain_support(gap_model):
    import pyvista as pv
    import rasterio

    mesh = pv.read(gap_model.voxels)
    centres = mesh.cell_centers().points
    expected = np.isfinite(_terrain(centres[:, 0], centres[:, 1]))
    np.testing.assert_array_equal(mesh.cell_data["terrain_support"], expected)
    assert not np.any(mesh.cell_data["geological_support"].astype(bool) & ~expected)
    with rasterio.open(gap_model.bedrock) as ds:
        x, y = rasterio.transform.xy(ds.transform, *np.indices((ds.height, ds.width)))
        expected_ground = np.isfinite(_terrain(np.asarray(x), np.asarray(y))).reshape(
            ds.height, ds.width
        )
        np.testing.assert_array_equal(ds.read(5).astype(bool), expected_ground)
        assert "terrain support" in ds.descriptions[4]
    support = gap_model.manifest["ground_support"]
    assert support["estimated_cells"] == 4
    assert support["vertical_datum"] == "unknown"
    assert support["filled_ground_is_decision_support"] is False


def test_base_model_caveat_reports_only_executed_validation(gap_model):
    caveat = gap_model.manifest["caveat"]
    assert "No alternative-assumption models were computed" in caveat
    assert "No logged holes were available for validation" in caveat
    assert "1:50 000" not in caveat and "the DEM" not in caveat
    assert "Rebuilt under alternative" not in caveat


@pytest.fixture(scope="module")
def gap_pages(gap_model):
    from mining_pipeline.products import inversion_figures as qc

    empty = gpd.GeoDataFrame(geometry=[], crs=32649)  # ty: ignore[no-matching-overload]
    return qc.geomodel_pages(
        gap_model,
        "Literal missing-ground regression",
        1,
        extent=(600000, 5000000, 601200, 5001200),
        boundary=empty,
        lines=empty,
        anomalies=empty,
        context=None,
        epsg=32649,
        terrain_of=_terrain,
    )


def test_geological_map_keeps_missing_supplied_ground_transparent(gap_pages):
    image = gap_pages[0].images["Im1"]
    alpha = np.frombuffer(image.alpha, dtype=np.uint8).reshape(image.height, image.width)
    # This literal source gap occupies the central two by two 100 m raster cells.
    assert (alpha[5:7, 5:7] == 0).all()
    assert (alpha[:4, :4] > 0).any()


def test_geological_sections_do_not_restore_solver_filled_ground(gap_pages):
    image = gap_pages[1].images["Geo0"]
    alpha = np.frombuffer(image.alpha, dtype=np.uint8).reshape(image.height, image.width)
    # East-west at N 5000600, with 50 m samples: E 600550 and 600650 lack ground.
    eastings = np.linspace(600000, 601200, image.width)
    missing_columns = (eastings >= 600550) & (eastings <= 600650)
    assert missing_columns.any()
    assert (alpha[:, missing_columns] == 0).all()
    assert (alpha[:, eastings < 600400] > 0).any()


def test_geological_pages_use_the_delivered_model_caveat_and_vertical_datum(gap_model):
    from mining_pipeline.products import inversion_figures as qc

    model = dataclasses.replace(
        gap_model,
        manifest=gap_model.manifest | {"caveat": "Source-specific execution qualification."},
    )
    empty = gpd.GeoDataFrame(geometry=[], crs=32649)  # ty: ignore[no-matching-overload]
    pages = qc.geomodel_pages(
        model,
        "Public caption contract",
        1,
        extent=(600000, 5000000, 601200, 5001200),
        boundary=empty,
        lines=empty,
        anomalies=empty,
        context=None,
        epsg=32649,
        terrain_of=_terrain,
    )
    assert all("Source-specific execution qualification." in page.content for page in pages)
    assert "vertical datum: unknown" in pages[1].content
    assert "m RL" not in pages[1].content


def test_isolated_model_manifest_binds_inputs_code_software_parameters_and_coordinate_contract(
    gap_model,
):
    identity = gap_model.manifest["provenance"]
    assert identity["fingerprint"]
    assert identity["inputs"]["geology"]["sha256"]
    assert identity["inputs"]["terrain_samples"]["sha256"]
    assert identity["settings"]["cell_m"] == 100
    assert identity["code"] and identity["software"]["gempy"]
    assert identity["code"]["core/spatial/model_surfaces.py"]
    assert identity["code"]["core/spatial/vector_io.py"]
    assert {"vtk", "pyproj", "pyogrio"} <= set(identity["software"])
    assert identity["crs"] == "EPSG:32649"
    assert identity["vertical_datum"] == "unknown"


def test_model_identity_invalidates_each_supplied_dependency():
    from mining_pipeline.core.geology.model_provenance import model_identity

    geology = _geology()
    samples = np.array([[600000, 5000000, 900.0], [600100, 5000100, np.nan]])
    settings = gm.ModelSettings(scenarios=False)
    kwargs: dict[str, Any] = {
        "geology": geology,
        "terrain_samples": samples,
        "target_epsg": 32649,
        "settings": settings,
    }
    base = model_identity(**kwargs)["fingerprint"]
    changed = geology.copy()
    changed["source_note"] = "a different source record"
    alternatives: list[dict[str, Any]] = [
        {"geology": changed},
        {"terrain_samples": samples + np.array([1, 0, 0])},
        {"terrain_samples": np.nan_to_num(samples, nan=901)},
        {"target_epsg": 32647},
        {"vertical_datum": "source-declared datum"},
        {"settings": dataclasses.replace(settings, depth_m=400)},
        {"source_hashes": {"declared_source": "a" * 64}},
    ]
    assert model_identity(**kwargs)["fingerprint"] == base
    for difference in alternatives:
        assert model_identity(**(kwargs | difference))["fingerprint"] != base


def test_model_loader_checks_the_requested_source_identity(gap_model):
    from mining_pipeline.core.geology.model_provenance import verify_model_manifest

    identity = gap_model.manifest["provenance"]["fingerprint"]
    model = gm.load_geological_model(
        gap_model.manifest_path.parent, "Gap", expected_fingerprint=identity
    )
    assert model is not None
    assert model.manifest_path is not None and model.geopackage is not None
    assert (
        model.manifest["reuse_verification"]
        == "verified requested inputs and producing dependencies"
    )
    assert (
        verify_model_manifest(
            model.manifest_path.parent,
            model.manifest,
            package_filename=model.geopackage.name,
            expected_fingerprint=identity,
        )
        == model.manifest["reuse_verification"]
    )
    with pytest.raises(ValueError, match="requested inputs"):
        gm.load_geological_model(
            gap_model.manifest_path.parent, "Gap", expected_fingerprint="0" * 64
        )


def test_model_loader_rejects_an_output_changed_after_build(gap_model, tmp_path):
    import shutil

    for path in gap_model.outputs:
        shutil.copy2(path, tmp_path / path.name)
    with (tmp_path / gap_model.voxels.name).open("ab") as stream:
        stream.write(b"changed after the producing build")
    with pytest.raises(ValueError, match="output.*integrity"):
        gm.load_geological_model(tmp_path, "Gap")


@pytest.mark.parametrize("kind", ["voxels", "bedrock_raster", "surface", "unit_description"])
def test_manifest_selected_artifacts_and_interpretation_metadata_are_bound(
    gap_model, tmp_path, kind
):
    import json
    import shutil

    for path in gap_model.outputs:
        shutil.copy2(path, tmp_path / path.name)
    manifest_path = tmp_path / gap_model.manifest_path.name
    metadata = json.loads(manifest_path.read_text(encoding="utf-8"))
    if kind == "unit_description":
        metadata["units"][0]["kind"] = "unrelated reinterpretation"
    elif kind == "surface":
        assert metadata["surfaces"]
        sibling = "unverified_surface.ply"
        shutil.copy2(gap_model.surfaces[0][1], tmp_path / sibling)
        metadata["surfaces"][0]["file"] = sibling
    else:
        sibling = f"unverified_{kind}{'.vtu' if kind == 'voxels' else '.tif'}"
        original = gap_model.voxels if kind == "voxels" else gap_model.bedrock
        shutil.copy2(original, tmp_path / sibling)
        metadata[kind] = sibling
    manifest_path.write_text(json.dumps(metadata), encoding="utf-8")
    with pytest.raises(ValueError, match="manifest|selected|integrity"):
        gm.load_geological_model(
            tmp_path, "Gap", expected_fingerprint=gap_model.manifest["provenance"]["fingerprint"]
        )
