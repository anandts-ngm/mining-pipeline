"""Scientific declarations and source identity survive the public dataset boundary."""

import hashlib
import json
import shutil

import pandas as pd
import pytest
from pydantic import ValidationError

from mining_pipeline.core.datasets.normalized_data import NormalizedData
from mining_pipeline.core.datasets.scientific_contract import (
    HashedAsset,
    OriginalRecordLocator,
    QualityDeclaration,
    QuantityDeclaration,
    ScientificDatasetContract,
    ScientificDeclaration,
    ScientificPrerequisiteError,
    ScientificProvenance,
    SoftwareVersion,
    SpatialDeclaration,
    UncertaintyDeclaration,
    canonical_parameters,
)
from mining_pipeline.core.datasets.tabular_normalization import normalize_table


@pytest.fixture
def portable_data(tmp_path):
    source = tmp_path / "observations.csv"
    source.write_text("id,value,source_record,source_sheet\nA,1.5,17,Samples\nB,2.5,42,Samples\n")
    return normalize_table(
        source,
        family="independent_observations",
        declaration={"sample_id": "id"},
        required_columns={"id", "value", "source_record", "source_sheet"},
        cache_root=tmp_path / "cache",
    )


def declaration(**updates):
    return ScientificDeclaration(
        family="independent_observations",
        representation="table",
        evidence_kind="observation",
        quantities=(QuantityDeclaration(name="measurement", table="records", field="value"),),
        original_record_locators=(
            OriginalRecordLocator(
                table="records", fields=("source_sheet", "source_record"), basis="source export"
            ),
        ),
    ).model_copy(update=updates)


def test_provenance_frame_preserves_original_locator_separately_from_transport_ordinal(tmp_path):
    original = pd.DataFrame(
        {
            "value": [1.5, 2.5],
            "source_record": [17, 42],
            "source_sheet": ["Samples", "Samples"],
            "_source_id": ["a" * 64, "a" * 64],
            "_source_record": [1, 2],
        }
    )
    data = NormalizedData("observations", {"readings": original}, {}, {}, tmp_path)

    frame = data.frame_with_provenance("readings")

    assert frame.source_record.tolist() == [17, 42]
    assert frame._source_record.tolist() == [1, 2]
    assert frame.source_sheet.tolist() == ["Samples", "Samples"]
    assert frame._source_id.tolist() == ["a" * 64, "a" * 64]
    assert "_source_id" not in data.frame("readings")
    assert data.frame("readings").source_record.tolist() == [17, 42]
    frame.loc[0, "value"] = 999
    assert original.value.tolist() == [1.5, 2.5]


def test_unknown_declarations_are_preserved_and_physical_operations_abstain(portable_data):
    contract = portable_data.scientific_contract(declaration())
    assert contract.quantities[0].unit is None
    assert contract.spatial.processing_crs is None
    assert contract.spatial.processing_vertical_datum is None
    assert contract.quality.scientific_validation == "unrecorded"
    with pytest.raises(ScientificPrerequisiteError, match="unit is unrecorded"):
        contract.require_quantity("measurement")
    with pytest.raises(ScientificPrerequisiteError, match="processing CRS"):
        contract.require_spatial(horizontal=True)
    with pytest.raises(ScientificPrerequisiteError, match="vertical datum"):
        contract.require_spatial(vertical=True)
    with pytest.raises(ScientificPrerequisiteError, match="support"):
        contract.require_spatial(support=True)
    with pytest.raises(ScientificPrerequisiteError, match="decision support"):
        contract.require_decision_support()


def test_explicit_physical_prerequisites_keep_validation_categories_separate(portable_data):
    quantity = QuantityDeclaration(
        name="measurement",
        table="records",
        field="value",
        unit="ppm",
        source_unit="%",
        calibration_scale=10000.0,
        calibration_offset=0.0,
        calibration_applied=True,
        uncertainty=UncertaintyDeclaration(kind="standard_deviation", unit="ppm", value=0.2),
    )
    declared = declaration(
        quantities=(quantity,),
        spatial=SpatialDeclaration(
            source_crs="EPSG:4326",
            processing_crs="EPSG:32649",
            coordinate_convention="x easting; y northing; z upward",
            horizontal_unit="m",
            vertical_unit="m",
            source_vertical_datum="survey datum",
            processing_vertical_datum="survey datum",
            native_resolution=(10.0, 10.0),
            support_kind="point",
        ),
        quality=QualityDeclaration(
            support_status="recorded", decision_qualification="eligible", software_validation="pass"
        ),
        acquisition_ids=("survey-2026",),
    )
    contract = portable_data.scientific_contract(declared)
    assert contract.require_quantity("measurement", unit="ppm", calibrated=True, uncertainty=True)
    assert contract.require_spatial(horizontal=True, vertical=True, support=True)
    contract.require_decision_support()
    assert contract.quality.scientific_validation == "unrecorded"
    assert contract.acquisition_ids == ("survey-2026",)
    with pytest.raises(ScientificPrerequisiteError, match="requires unit"):
        contract.require_quantity("measurement", unit="%")


@pytest.mark.parametrize("unknown", ["unknown", "unspecified", "UNDECLARED", "not_supplied"])
def test_explicit_unknown_labels_do_not_satisfy_physical_prerequisites(portable_data, unknown):
    contract = portable_data.scientific_contract(
        declaration(
            quantities=(QuantityDeclaration(name="measurement", unit=unknown),),
            spatial=SpatialDeclaration(
                processing_crs=unknown, processing_vertical_datum=unknown, horizontal_unit=unknown
            ),
        )
    )
    assert contract.quantities[0].unit is None
    assert contract.spatial.processing_crs is None
    assert contract.spatial.processing_vertical_datum is None
    with pytest.raises(ScientificPrerequisiteError):
        contract.require_quantity("measurement")
    with pytest.raises(ScientificPrerequisiteError):
        contract.require_spatial(horizontal=True, vertical=True)


def test_known_unit_does_not_invent_calibration_uncertainty_or_support(portable_data):
    contract = portable_data.scientific_contract(
        declaration(
            quantities=(QuantityDeclaration(name="measurement", unit="ppm"),),
            quality=QualityDeclaration(decision_qualification="eligible"),
        )
    )
    assert contract.require_quantity("measurement", unit="ppm")
    with pytest.raises(ScientificPrerequisiteError, match="calibration"):
        contract.require_quantity("measurement", calibrated=True)
    with pytest.raises(ScientificPrerequisiteError, match="uncertainty"):
        contract.require_quantity("measurement", uncertainty=True)
    with pytest.raises(ScientificPrerequisiteError, match="support"):
        contract.require_decision_support()


def test_provider_uncertainty_is_retained_without_inventing_standard_deviation(portable_data):
    quantity = QuantityDeclaration(
        name="temperature",
        unit="K",
        uncertainty=UncertaintyDeclaration(
            kind="reported", unit="K", field="ST_QA", basis="provider temperature uncertainty"
        ),
    )
    contract = portable_data.scientific_contract(declaration(quantities=(quantity,)))
    assert contract.require_quantity("temperature", uncertainty=True)
    assert contract.quantities[0].uncertainty.coverage_probability is None
    with pytest.raises(ScientificPrerequisiteError, match="standard_deviation"):
        contract.require_quantity("temperature", uncertainty_kind="standard_deviation")
    with pytest.raises(ValidationError, match="no invented coverage"):
        quantity.uncertainty.model_copy(update={"coverage_probability": 0.95})


@pytest.mark.parametrize("value", [-1.0, float("nan"), float("inf"), -float("inf")])
def test_negative_or_nonfinite_absolute_uncertainty_is_rejected(value):
    with pytest.raises(ValidationError):
        UncertaintyDeclaration(kind="standard_deviation", unit="ppm", value=value)


@pytest.mark.parametrize("field", ["calibration_scale", "calibration_offset"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_calibration_is_rejected(field, value):
    values = {"calibration_scale": 1.0, "calibration_offset": 0.0, field: value}
    with pytest.raises(ValidationError):
        QuantityDeclaration.model_validate({"name": "reflectance", "unit": "1", **values})


def test_finite_negative_calibration_and_offsets_are_preserved():
    quantity = QuantityDeclaration(
        name="reflectance", unit="1", calibration_scale=-0.02, calibration_offset=-0.2
    )
    assert quantity.calibration_scale == -0.02
    assert quantity.calibration_offset == -0.2


@pytest.mark.parametrize(
    "values",
    [
        {"calibration_scale": 1.0},
        {"calibration_applied": True},
        {"calibration_applied": True, "calibration_scale": 1.0, "calibration_offset": 0.0},
    ],
)
def test_partial_calibration_cannot_claim_physical_values(values):
    with pytest.raises(ValidationError):
        QuantityDeclaration(name="measurement", **values)


def test_uncertainty_unit_and_locator_semantics_are_explicit():
    with pytest.raises(ValidationError, match="quantity's declared unit"):
        QuantityDeclaration(
            name="copper",
            unit="ppm",
            uncertainty=UncertaintyDeclaration(kind="absolute_bound", unit="%", value=0.1),
        )
    with pytest.raises(ValidationError, match="transport ids"):
        OriginalRecordLocator(table="records", fields=("_source_record",), basis="original row")
    with pytest.raises(ValidationError):
        SpatialDeclaration(processing_crs="a made-up CRS")
    with pytest.raises(ValidationError):
        SpatialDeclaration(native_resolution=(-10.0, 10.0))


def test_contract_is_immutable_and_copy_updates_are_validated(portable_data):
    contract = portable_data.scientific_contract(declaration())
    quantity = contract.quantities[0]
    with pytest.raises(ValidationError, match="frozen"):
        contract.quantities = ()
    with pytest.raises(ValidationError, match="frozen"):
        quantity.unit = "ppm"
    with pytest.raises(ValidationError):
        quantity.model_copy(update={"calibration_scale": float("nan")})
    with pytest.raises(TypeError, match="validated construction"):
        ScientificDeclaration.model_construct(family="anything")
    parameters = contract.provenance.parameters
    parameters["sample_id"] = "changed"
    assert contract.provenance.parameters == {"sample_id": "id"}


def test_hash_and_serialization_are_deterministic_and_bind_every_identity(portable_data):
    contract = portable_data.scientific_contract(declaration())
    serialized = contract.model_dump_json()
    assert ScientificDatasetContract.model_validate_json(serialized) == contract
    independent_json = json.dumps(
        contract.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf8")
    assert contract.fingerprint() == hashlib.sha256(independent_json).hexdigest()
    variants = (
        {"source_id": "b" * 64},
        {"payloads": (HashedAsset(name="records", sha256="b" * 64, path="new.parquet"),)},
        {"reader_code": (HashedAsset(name="reader.py", sha256="b" * 64),)},
        {"software": (SoftwareVersion(name="numpy", version="different"),)},
        {"parameters_json": '{"different":true}'},
    )
    for update in variants:
        changed = contract.model_copy(
            update={"provenance": contract.provenance.model_copy(update=update)}
        )
        assert changed.fingerprint() != contract.fingerprint()
    permuted = contract.provenance.model_copy(
        update={"reader_code": tuple(reversed(contract.provenance.reader_code))}
    )
    assert (
        contract.model_copy(update={"provenance": permuted}).fingerprint() == contract.fingerprint()
    )
    assert canonical_parameters({"b": {"y": 2, "x": 1}, "a": 1}) == '{"a":1,"b":{"x":1,"y":2}}'


@pytest.mark.parametrize("parameters", ['{"x":NaN}', '{"x":Infinity}', '{"x":1,"x":2}', "[]"])
def test_parameter_json_rejects_nonfinite_duplicate_or_nonobject_values(parameters):
    with pytest.raises(ValidationError):
        ScientificProvenance(
            source_id="a" * 64,
            source_components=(HashedAsset(name="source", sha256="a" * 64),),
            payloads=(HashedAsset(name="records", sha256="b" * 64),),
            parameters_json=parameters,
        )


def test_existing_v1_portable_payload_is_unchanged_and_needs_no_raw_source(portable_data, tmp_path):
    before = {
        path.name: path.read_bytes() for path in portable_data.directory.iterdir() if path.is_file()
    }
    copied = tmp_path / "portable"
    shutil.copytree(portable_data.directory, copied)
    (tmp_path / "observations.csv").unlink()
    from mining_pipeline.core.datasets.normalized_data import load_dataset

    loaded = load_dataset(copied, family="independent_observations")
    contract = loaded.scientific_contract(declaration())
    assert loaded.manifest["version"] == 1
    assert contract.provenance.source_id == loaded.manifest["dependency"]["source_id"]
    payload = next(item for item in contract.provenance.payloads if item.name == "records")
    assert payload.path == loaded.manifest["tables"]["records"]["file"]
    assert payload.sha256 == hashlib.sha256((copied / payload.path).read_bytes()).hexdigest()
    assert before == {path.name: path.read_bytes() for path in copied.iterdir() if path.is_file()}
    frame = loaded.frame_with_provenance("records")
    assert frame.source_record.tolist() == [17, 42]
    assert frame._source_record.tolist() == [1, 2]


def test_wrong_family_and_missing_explicit_fields_fail_before_contract_publication(portable_data):
    with pytest.raises(ValueError, match="family differs"):
        portable_data.scientific_contract(declaration(family="different"))
    with pytest.raises(ValueError, match="field is absent"):
        portable_data.scientific_contract(
            declaration(
                quantities=(QuantityDeclaration(name="missing", table="records", field="x"),)
            )
        )
    with pytest.raises(ValueError, match="locator fields are absent"):
        portable_data.scientific_contract(
            declaration(
                original_record_locators=(
                    OriginalRecordLocator(table="records", fields=("absent",), basis="raw"),
                )
            )
        )


def test_corrupted_published_payload_cannot_receive_scientific_contract(portable_data):
    payload = portable_data.directory / portable_data.manifest["tables"]["records"]["file"]
    payload.write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="integrity verification"):
        portable_data.scientific_contract(declaration())
