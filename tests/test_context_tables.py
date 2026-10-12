import json

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import pytest
import pyvista as pv
from shapely.geometry import Point

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.datasets.normalized_data import load_dataset, normalize
from mining_pipeline.products.context_tables import (
    context_table_dependencies,
    deliver_context_tables,
    deliver_native_models,
)


def _canonical(tmp_path, tables, *, original_bytes=b"original source,unchanged\nrecord,001\n"):
    source = tmp_path / "original.csv"
    source.write_bytes(original_bytes)
    return normalize(
        source,
        family="independent_context_test",
        reader=lambda: (tables, {"vertical_datum": "unknown"}),
        validator=lambda data: None,
        code_paths=[],
        cache_root=tmp_path / "canonical",
        allow_empty=True,
    )


def _table(output, delivered):
    return pyogrio.read_dataframe(output / "Context_Tables.gpkg", layer=delivered["layer"])


def test_verified_copy_replaces_only_changed_owned_readonly_outputs_and_restores_failed_permissions(
    tmp_path, monkeypatch
):
    import stat

    from mining_pipeline.products.context_tables import _Copies

    source = tmp_path / "immutable.bin"
    source.write_bytes(b"immutable scientific payload")
    source.chmod(stat.S_IREAD)
    original = (source.read_bytes(), source.stat().st_mode)
    output = tmp_path / "delivery"
    output.mkdir()
    target = output / "generated.bin"
    target.write_bytes(b"prior generated payload")
    target.chmod(stat.S_IREAD)
    try:
        _Copies(output).copy(source, target=target)
        assert target.read_bytes() == source.read_bytes()
        assert (source.read_bytes(), source.stat().st_mode) == original
        target.write_bytes(b"another prior generated payload")
        target.chmod(stat.S_IREAD)
        previous = (target.read_bytes(), target.stat().st_mode)

        def fail_replace(*args):
            raise PermissionError("destination held open")

        monkeypatch.setattr("mining_pipeline.products.context_tables.os.replace", fail_replace)
        with pytest.raises(PermissionError, match="held open"):
            _Copies(output).copy(source, target=target)
        assert (target.read_bytes(), target.stat().st_mode) == previous
        assert (source.read_bytes(), source.stat().st_mode) == original
        assert list(output.iterdir()) == [target]
    finally:
        for path in (source, target):
            path.chmod(path.stat().st_mode | stat.S_IWRITE)


def test_verified_copy_rejects_outside_targets_and_source_hardlink_aliases(tmp_path):
    import os
    import stat

    from mining_pipeline.products.context_tables import _Copies

    source = tmp_path / "source.bin"
    source.write_bytes(b"immutable source")
    source.chmod(stat.S_IREAD)
    original = (source.read_bytes(), source.stat().st_mode)
    output = tmp_path / "delivery"
    output.mkdir()
    alias = output / "source_alias.bin"
    os.link(source, alias)
    try:
        with pytest.raises(ValueError, match="owned output root"):
            _Copies(output).copy(source, target=tmp_path / "outside.bin")
        with pytest.raises(ValueError, match="separate from its immutable source"):
            _Copies(output).copy(source, target=alias)
        assert not (tmp_path / "outside.bin").exists()
        assert (source.read_bytes(), source.stat().st_mode) == original
    finally:
        source.chmod(source.stat().st_mode | stat.S_IWRITE)


def test_canonical_export_view_preserves_multisource_measurements_and_qualified_alias_fields(
    tmp_path,
):
    first = _canonical(
        tmp_path,
        {
            "results": pd.DataFrame(
                {
                    "reading_key": ["A"],
                    "value": [30299.999999999996],
                    "sample_id": ["001"],
                    "source_row": [17],
                }
            )
        },
    )
    other = tmp_path / "other"
    other.mkdir()
    second = _canonical(
        other,
        {
            "results": pd.DataFrame(
                {"reading_key": ["B"], "value": [np.nan], "sample_id": ["NA"], "source_row": [23]}
            )
        },
        original_bytes=b"second original source\nrecord,002\n",
    )
    view = pd.concat([first.tables["results"], second.tables["results"]], ignore_index=True)
    view["interpretation"] = "identity alias; no new observation"
    source = tmp_path / "prepared_export.csv"
    view.to_csv(source, index=False)
    descriptor = {
        "name": "Prepared canonical view",
        "path": source,
        "canonical_sources": [
            {"dataset_manifest": first.directory / "dataset.json", "table": "results"},
            {"dataset_manifest": second.directory / "dataset.json", "table": "results"},
        ],
        "qualification": "diagnostic only",
    }
    output = tmp_path / "delivery"
    _, evidence = deliver_context_tables(output, [descriptor])
    entry = evidence[0]
    native = _table(output, entry["delivered_tables"][0])
    assert native._source_id.tolist() == view._source_id.tolist()
    assert native._source_record.tolist() == view._source_record.tolist()
    assert native.sample_id.tolist() == ["001", "NA"]
    assert native.value.iloc[0] == 30299.999999999996 and pd.isna(native.value.iloc[1])
    assert native.interpretation.tolist() == view.interpretation.tolist()
    assert entry["counts_as_new_observation"] is False
    assert entry["canonical_view"]["additional_export_fields"] == ["interpretation"]


def test_canonical_alias_view_recovers_original_locators_and_binds_original_payloads(tmp_path):
    data = _canonical(
        tmp_path,
        {
            "readings": pd.DataFrame(
                {
                    "reading_key": ["reading-A"],
                    "sample_id": ["001"],
                    "source_record": [17],
                    "source_sheet": ["readings"],
                    "concentration_ppm": [np.nan],
                }
            )
        },
    )
    contract = data.directory / "scientific_contract.json"
    contract.write_text('{"unit":null,"decision_use":"diagnostic_only"}', encoding="utf8")
    source = tmp_path / "aliases.csv"
    data.tables["readings"][["_source_id", "reading_key"]].assign(
        interpretation="Producer-declared identity alias; no new reading"
    ).to_csv(source, index=False)
    descriptor = {
        "name": "Qualified aliases",
        "path": source,
        "canonical_sources": [
            {"dataset_manifest": data.directory / "dataset.json", "table": "readings"}
        ],
        "canonical_identity_columns": ["_source_id", "reading_key"],
        "qualification": {"decision_use": "diagnostic_only", "native_unit": None},
    }
    dependencies = context_table_dependencies([descriptor])
    assert set(dependencies) == {
        source.resolve(),
        (data.directory / "dataset.json").resolve(),
        (data.directory / data.manifest["tables"]["readings"]["file"]).resolve(),
        contract.resolve(),
    }
    before = {path: sha256_file(path) for path in dependencies}
    output = tmp_path / "delivery"
    _, evidence = deliver_context_tables(output, [descriptor])
    entry = evidence[0]
    native = _table(output, entry["delivered_tables"][0])
    assert native._source_id.tolist() == data.tables["readings"]._source_id.tolist()
    assert native._source_record.tolist() == data.tables["readings"]._source_record.tolist()
    assert native.source_record.tolist() == [17]
    assert native.source_sheet.tolist() == ["readings"]
    assert native.interpretation.tolist() == ["Producer-declared identity alias; no new reading"]
    assert not any(name in native for name in ("easting", "northing", "elevation"))
    assert entry["qualification"] == descriptor["qualification"]
    assert entry["source_count"] == 1 and not entry["counts_as_new_observation"]
    copied = load_dataset((output / entry["delivered_canonical_manifests"][0]).parent)
    pd.testing.assert_frame_equal(copied.tables["readings"], data.tables["readings"])
    assert sha256_file(source) == entry["canonical_view"]["source_sha256"]
    assert {path: sha256_file(path) for path in dependencies} == before


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("missing_identity", "missing source identities"),
        ("forged_identity", "unknown source record"),
        ("changed_measurement", "changed original field: value"),
        ("ambiguous_source", "ambiguous record identities"),
        ("missing_identity_column", "missing normalized columns"),
        ("repeated_column", "repeated column names"),
    ],
)
def test_canonical_export_view_rejects_unverifiable_or_changed_original_measurements(
    tmp_path, mutation, message
):
    data = _canonical(
        tmp_path,
        {"results": pd.DataFrame({"sample_id": ["001"], "value": [30299.999999999996]})},
    )
    frame = data.tables["results"].copy()
    descriptor = {
        "name": "Prepared results",
        "path": tmp_path / "prepared.csv",
        "canonical_sources": [
            {"dataset_manifest": data.directory / "dataset.json", "table": "results"}
        ],
    }
    if mutation == "missing_identity":
        frame["_source_record"] = None
    elif mutation == "forged_identity":
        frame["_source_id"] = "0" * 64
    elif mutation == "changed_measurement":
        frame["value"] = 30300.0
    elif mutation == "ambiguous_source":
        descriptor["canonical_sources"] *= 2
    elif mutation == "missing_identity_column":
        frame = frame.drop(columns="_source_record")
    source = descriptor["path"]
    frame.to_csv(source, index=False)
    if mutation == "repeated_column":
        content = source.read_text(encoding="utf8").splitlines()
        content[0] += ",value"
        content[1] += ",30299.999999999996"
        source.write_text("\n".join(content) + "\n", encoding="utf8")
    source_hash = sha256_file(source)
    output = tmp_path / "delivery"
    with pytest.raises(ValueError, match=message):
        deliver_context_tables(output, [descriptor])
    assert not (output / "Context_Tables.gpkg").exists()
    assert sha256_file(source) == source_hash


def test_raw_table_guard_requires_declared_canonical_handoff_for_reserved_fields(tmp_path):
    data = _canonical(tmp_path, {"results": pd.DataFrame({"value": [0.1]})})
    source = tmp_path / "prepared.csv"
    data.tables["results"].to_csv(source, index=False)
    with pytest.raises(ValueError, match="reserved or repeated column names"):
        deliver_context_tables(
            tmp_path / "delivery", [{"name": "Undeclared export", "path": source}]
        )


def test_canonical_multitable_payloads_and_source_qualifications_are_preserved(tmp_path):
    tables = {
        "readings": pd.DataFrame({"sample_id": ["001", "002"], "source_row": [17, 18]}),
        "results": pd.DataFrame(
            {"raw_value": ["<2", "9.7"], "unit": ["wt.%", "ppm"], "censored": [True, False]}
        ),
    }
    data = _canonical(tmp_path, tables)
    contract = data.directory / "scientific_contract.json"
    contract.write_bytes(b'{"decision_use":"diagnostic_only","vertical_datum":null}')
    manifest = data.directory / "dataset.json"
    output = tmp_path / "delivery"
    qualification = {"decision_use": "diagnostic_only", "assay_validation": "unavailable"}
    layers, evidence = deliver_context_tables(
        output,
        [
            {
                "name": "Screening and QA",
                "path": manifest,
                "canonical_dataset": manifest,
                "role": "observation",
                "qualification": qualification,
                "scientific_metadata": {"original_locator": "certificate row and analyte"},
            }
        ],
    )
    entry = evidence[0]
    assert entry["qualification"] == qualification
    assert entry["counts_as_new_observation"] is False
    assert entry["source_count"] == 4
    assert {item["name"] for item in entry["delivered_tables"]} == set(tables)
    delivered_manifest = output / entry["normalized_manifest"]
    assert delivered_manifest.read_bytes() == manifest.read_bytes()
    assert (delivered_manifest.parent / contract.name).read_bytes() == contract.read_bytes()
    copied = load_dataset(delivered_manifest.parent)
    for table in entry["delivered_tables"]:
        pd.testing.assert_frame_equal(copied.frame(table["name"]), tables[table["name"]])
        rendered = _table(output, table)
        assert rendered["_source_record"].tolist() == [1, 2]
        assert (
            pyogrio.read_info(output / "Context_Tables.gpkg", layer=table["layer"])["geometry_type"]
            is None
        )
    assert all(not layer.visible and layer.read_only for layer in layers)
    registry = pyogrio.read_dataframe(
        output / "Context_Tables.gpkg", layer="evidence_table_registry"
    )
    assert json.loads(registry.loc[0, "qualification"]) == qualification


def test_selected_canonical_parquet_uses_verified_named_table(tmp_path):
    data = _canonical(
        tmp_path,
        {"results": pd.DataFrame({"reported": ["<1"]}), "controls": pd.DataFrame({"id": ["CRM"]})},
    )
    item = data.manifest["tables"]["results"]
    source = data.directory / item["file"]
    _, evidence = deliver_context_tables(
        tmp_path / "delivery",
        [{"name": "Assays", "path": source, "canonical_dataset": data.directory / "dataset.json"}],
    )
    assert evidence[0]["source_count"] == 1
    assert evidence[0]["delivered_tables"][0]["name"] == "results"


def test_residual_parquet_retains_binary_geometry_and_timestamp_without_spatial_assignment(
    tmp_path,
):
    source = tmp_path / "residuals.parquet"
    when = pd.Timestamp("2026-10-08T01:02:03.123456Z")
    frame = pd.DataFrame(
        {
            "fid": [7],
            "ID": ["001"],
            "id": ["original second field"],
            "geometry": [Point(100, 200, 33).wkb],
            "time_utc": [when],
            "observed_nt": [50000.2],
            "residual_nt": [-1.7],
        }
    )
    frame.to_parquet(source, index=False)
    before = source.read_bytes()
    output = tmp_path / "delivery"
    _, evidence = deliver_context_tables(output, [{"name": "Residual QA", "path": source}])
    entry = evidence[0]
    table = entry["delivered_tables"][0]
    delivered = _table(output, table)
    assert (output / entry["delivered_native_source"]).read_bytes() == before
    assert table["field_names"] == {"fid": "source_fid_1", "id": "source_id_1"}
    assert delivered.loc[0, "source_fid_1"] == 7
    assert delivered.loc[0, "ID"] == "001"
    assert delivered.loc[0, "time_utc"] == when.isoformat()
    assert json.loads(delivered.loc[0, "geometry"])["value"] == Point(100, 200, 33).wkb.hex()
    assert (
        pyogrio.read_info(output / "Context_Tables.gpkg", layer=table["layer"])["geometry_type"]
        is None
    )
    assert "ISO 8601" in table["field_encodings"]["time_utc"]


def test_metadata_json_is_immutable_document_with_zero_observations(tmp_path):
    source = tmp_path / "qualification.json"
    source.write_bytes(b'{ "units": null, "sources": [{"records": 21}], "access": "local" }\n')
    output = tmp_path / "delivery"
    layers, evidence = deliver_context_tables(output, [{"name": "Qualification", "path": source}])
    assert len(layers) == 1
    entry = evidence[0]
    assert entry["source_count"] == 0
    assert entry["delivered_tables"] == []
    assert (output / entry["delivered_native_source"]).read_bytes() == source.read_bytes()
    assert "no observations inferred" in entry["representation"]


def test_workbook_delivery_exposes_every_sheet_and_retains_source_bytes(tmp_path):
    source = tmp_path / "screening.xlsx"
    with pd.ExcelWriter(source) as writer:
        pd.DataFrame({"sample_id": ["HU-01"], "reported": ["<2"]}).to_excel(
            writer, sheet_name="Samples", index=False
        )
        pd.DataFrame({"qa_type": ["blank"], "status": ["pending"]}).to_excel(
            writer, sheet_name="Controls", index=False
        )
    output = tmp_path / "delivery"
    _, evidence = deliver_context_tables(output, [{"name": "Workbook", "path": source}])
    entry = evidence[0]
    assert {table["name"] for table in entry["delivered_tables"]} == {"Samples", "Controls"}
    assert entry["source_count"] == 2
    assert (output / entry["delivered_native_source"]).read_bytes() == source.read_bytes()


def test_large_native_layer_delivery_preserves_crs_z_records_and_single_payload(tmp_path):
    source = tmp_path / "receivers.gpkg"
    native = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"source_record": [13, 19], "mag_nt": [51000.3, 51001.7]},
        geometry=[Point(300000, 5000000, 123), Point(300003, 5000005, 127)],
        crs=32649,
    )
    native.to_file(source, layer="receivers", driver="GPKG")
    digest = sha256_file(source)
    output = tmp_path / "delivery"
    item = {
        "name": "Native receivers",
        "kind": "native_spatial_layer",
        "path": source,
        "sha256": digest,
        "scientific_metadata": {"layer": "receivers", "vertical_datum": "unknown"},
        "qualification": {"decision_use": "context_only"},
    }
    layers, evidence = deliver_context_tables(output, [item, {**item, "name": "Native alias"}])
    assert len(list((output / "Context_Table_Assets").rglob("*.gpkg"))) == 1
    assert [entry["source_count"] for entry in evidence] == [2, 2]
    assert all(entry["webgl_marker_expansion"] is False for entry in evidence)
    assert layers[0].geometry == "Point"
    assert layers[0].epsg == 32649
    assert all(not layer.visible and layer.read_only for layer in layers)
    copied = output / evidence[0]["delivered_native_source"]
    assert copied.read_bytes() == source.read_bytes()
    delivered = gpd.read_file(copied, layer="receivers")
    assert delivered.geometry.to_wkb().tolist() == native.geometry.to_wkb().tolist()


def test_native_source_hash_mismatch_fails_before_publication(tmp_path):
    source = tmp_path / "metadata.json"
    source.write_text("{}", encoding="utf8")
    output = tmp_path / "delivery"
    with pytest.raises(ValueError, match="hash differs"):
        deliver_context_tables(output, [{"name": "Source", "path": source, "sha256": "0" * 64}])
    assert not (output / "Context_Tables.gpkg").exists()


def test_native_models_preserve_all_cells_fields_and_bytes_without_geometry_fabrication(tmp_path):
    source = tmp_path / "diagnostic.vtu"
    mesh = pv.ImageData(dimensions=(3, 3, 3), spacing=(10, 10, 5)).cast_to_unstructured_grid()
    mesh.cell_data["susceptibility"] = np.arange(mesh.n_cells) * 0.001
    mesh.cell_data["support"] = np.ones(mesh.n_cells, dtype="uint8")
    mesh.point_data["display_elevation"] = mesh.points[:, 2]
    mesh.field_data["vertical_datum"] = np.array(["unknown"])
    mesh.save(source)
    output = tmp_path / "delivery"
    producer = tmp_path / "producer.json"
    producer.write_text('{"fit":"conditional","vertical_datum":"unknown"}', encoding="utf8")
    item = {
        "name": "Diagnostic MVI",
        "path": source,
        "sha256": sha256_file(source),
        "qualification": {"planning_excluded": True},
        "scientific_metadata": {
            "producer_metadata": {"path": str(producer), "sha256": sha256_file(producer)}
        },
    }
    layers, evidence = deliver_native_models(output, [item, item])
    assert len(list(output.glob("Context_Model_*.vtu"))) == 1
    assert len(evidence) == 2
    assert evidence[0]["native_cells"] == mesh.n_cells
    assert set(evidence[0]["cell_fields"]) == {"susceptibility", "support"}
    assert evidence[0]["qualification"]["planning_excluded"] is True
    copied = output / evidence[0]["delivered_native_source"]
    assert copied.read_bytes() == source.read_bytes()
    assert layers[0].geometry == "None"
    assert not layers[0].visible and layers[0].read_only
    registry = pyogrio.read_dataframe(
        output / "Native_Model_Assets.gpkg", layer="native_model_assets"
    )
    assert len(registry) == 2
    assert "unaltered native model" in evidence[0]["representation"]
    assert (
        output / evidence[0]["delivered_support_metadata"][0]["delivered_path"]
    ).read_bytes() == producer.read_bytes()


def test_dependency_closure_includes_unchanged_manifest_payloads_and_contract(tmp_path):
    data = _canonical(tmp_path, {"results": pd.DataFrame({"reported": ["<1"]})})
    contract = data.directory / "scientific_contract.json"
    contract.write_text('{"unit":"ppm"}', encoding="utf8")
    manifest = data.directory / "dataset.json"
    dependencies = context_table_dependencies(
        [{"name": "Canonical", "path": manifest, "canonical_dataset": manifest}]
    )
    assert set(dependencies) == {
        manifest.resolve(),
        contract.resolve(),
        (data.directory / data.manifest["tables"]["results"]["file"]).resolve(),
    }


def test_external_scientific_contract_is_delivered_and_bound_to_dependencies(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text("sample,value\nHU-1,<2\n", encoding="utf8")
    contract = tmp_path / "scientific_contract.json"
    contract.write_text('{"unit":"ppm","censoring":"left","use":"diagnostic"}', encoding="utf8")
    item = {
        "name": "Source",
        "path": source,
        "scientific_metadata": {"scientific_contract": str(contract)},
    }
    assert set(context_table_dependencies([item])) == {source.resolve(), contract.resolve()}
    output = tmp_path / "delivery"
    _, evidence = deliver_context_tables(output, [item])
    delivered = evidence[0]["delivered_support_metadata"][0]
    assert (output / delivered["delivered_path"]).read_bytes() == contract.read_bytes()
    assert delivered["sha256"] == sha256_file(contract)


def test_shared_evidence_registry_retains_all_five_record_kinds_and_exact_metadata(tmp_path):
    from mining_pipeline.products.context_tables import evidence_registry

    records = {
        "rasters": [
            {
                "name": "ASTER SWIR",
                "role": "derived",
                "delivered_path": "ASTER.tif",
                "scientific_metadata": {
                    "bands": [
                        {"band_id": "B6", "wavelength_um": [2.185, 2.225], "unit": "W/m2/sr/um"}
                    ]
                },
                "qualification": {"decision_use": "diagnostic_only"},
            }
        ],
        "vectors": [
            {
                "name": "Field geology",
                "role": "observation",
                "native_sources": ["Context_Vectors.gpkg|layername=context_01_point"],
                "scientific_metadata": {
                    "source_path": "original.gpkg",
                    "source_identity": "original-hash",
                    "original_record_locators": ["FID:17", "FID:31"],
                    "vertical_datum": "unknown",
                },
                "qualification": "FIELD_CONTEXT_ONLY",
            }
        ],
        "model_scenes": [
            {
                "name": "MVI scene",
                "role": "model_prediction",
                "native_path": "mvi.scene.json",
                "scientific_metadata": {"unit": "SI", "support": "conditional"},
                "qualification": {"planning_excluded": True},
            }
        ],
        "context_tables": [
            {
                "name": "Laboratory context",
                "role": "observation",
                "delivered_native_source": "laboratory.csv",
                "source_path": "SGS.csv",
                "scientific_metadata": {"units": ["PPM", "PPB", "%"], "censoring": "left"},
                "qualification": "NONSPATIAL_NO_HU_MATCH",
            }
        ],
        "native_models": [
            {
                "name": "IP cells",
                "role": "model_prediction",
                "authoritative_vtu": "ip.vtu",
                "scientific_metadata": {"unit": "mV/V", "vertical_datum": None},
                "qualification": {"decision_use": "context_only"},
            }
        ],
    }
    inventory = tmp_path / "Context_Evidence.json"
    inventory.write_text(json.dumps(records, ensure_ascii=False), encoding="utf8")
    before = inventory.read_bytes()
    layer = evidence_registry(tmp_path)
    assert layer is not None
    assert layer.geometry == "None" and layer.read_only and not layer.visible
    package_name, table = layer.source.split("|layername=")
    package = tmp_path / package_name
    assert pyogrio.read_info(package, layer=table)["geometry_type"] is None
    delivered = pyogrio.read_dataframe(package, layer=table)
    assert len(delivered) == 5
    assert set(delivered["record_kind"]) == set(records)
    assert not delivered["counts_as_new_observation"].any()
    for row in delivered.itertuples():
        expected = records[row.record_kind][row.record_index - 1]
        assert json.loads(row.evidence_record_json) == expected
        assert json.loads(row.scientific_metadata) == expected["scientific_metadata"]
        assert json.loads(row.qualification) == expected["qualification"]
        assert row.authoritative_source_sha256 == sha256_file(inventory)
    vector = delivered[delivered.record_kind.eq("vectors")].iloc[0]
    assert (
        json.loads(vector.native_references)["native_sources"]
        == records["vectors"][0]["native_sources"]
    )
    assert (
        json.loads(vector.source_references)["scientific_metadata"]["source_identity"]
        == "original-hash"
    )
    assert inventory.read_bytes() == before


@pytest.mark.parametrize("present", [False, True])
def test_shared_evidence_registry_absence_does_not_manufacture_records(tmp_path, present):
    from mining_pipeline.products.context_tables import evidence_registry

    if present:
        (tmp_path / "Context_Evidence.json").write_text('{"rasters": []}', encoding="utf8")
    assert evidence_registry(tmp_path) is None
    assert not (tmp_path / "Evidence_Registry.gpkg").exists()
