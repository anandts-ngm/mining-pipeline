"""Independent receiver observations survive the scientific ingestion boundary."""

import hashlib
import json
import shutil
import struct

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.datasets.normalized_data import normalize
from mining_pipeline.core.datasets.scientific_contract import (
    ScientificPrerequisiteError,
    contract_from_normalized,
)
from mining_pipeline.core.ip import iris_binary
from mining_pipeline.core.ip.contracts import FULL_SCALE_FIELD
from mining_pipeline.core.ip.normalization import (
    _UNITS,
    _validate,
    ip_scientific_contract,
    ip_scientific_declaration,
    normalize_ip,
)
from mining_pipeline.core.ip.readers import read_elrec_bin


def _quantities(contract):
    return {quantity.name: quantity for quantity in contract.quantities}


def _receiver(path, *, instrument="Elrec Pro", extensions=(0, 1, 2, 3), current=3000.0):
    header = struct.pack(
        "<Ic1024s", 0x80000002, b"\x08", (instrument + "\0at 2026-09-17\0").encode("latin1")
    )
    payload = bytearray(header)
    ranges = []
    for more in extensions:
        start = len(payload)
        payload.extend(
            struct.pack(
                "<h h f f h h 4f 4f 4f f f f f f f 20f 20f",
                1,
                more,
                2000.0,
                240.0,
                1,
                0,
                -50.0,
                99999.0,
                0.0,
                99999.0,
                *([0.0] * 4),
                850.0,
                0.0,
                851.0,
                0.0,
                5.0,
                1200.0,
                current,
                125.5,
                4.5,
                0.125,
                *[float(20 * (index + 1)) for index in range(20)],
                *[float(20 - index) / 4.0 for index in range(20)],
            )
        )
        if more:
            payload.extend(
                struct.pack("<BBH12sffff", 2, 0x08, 7, b"literal", 48.0, 111.0, 4.0, 12.0)
            )
        if more >= 2:
            payload.extend(struct.pack("<ffff", 400.0, 12.5, 12.0, 20.0))
        if more == 3:
            payload.extend(struct.pack("<ff", 0.0, 0.0))
        ranges.append((start, len(payload)))
    path.write_bytes(payload)
    return ranges


def test_declared_units_preserve_literal_observations_and_derived_ratio(tmp_path):
    source = tmp_path / "receiver.bin"
    _receiver(source)
    data = normalize_ip(source, cache_root=tmp_path / "cache")
    contract = ip_scientific_contract(data)
    row = data.frame("readings").iloc[0]
    assert row.vp_mv == 1200.0 and row.iab_ma == 3000.0
    assert row.r_ohm == pytest.approx(0.4)
    assert row.rho_a_instrument_ohm_m == 125.5
    assert row.m_mv_v == 4.5
    expected = {
        "vp_mv": "mV",
        "iab_ma": "mA",
        "r_ohm": "ohm",
        "rho_a_instrument_ohm_m": "ohm m",
        "m_mv_v": "mV/V",
    }
    quantities = _quantities(contract)
    for name, unit in expected.items():
        quantity = quantities[name]
        assert quantity.unit == unit
        assert quantity.field == name and quantity.table == "readings"
        assert not quantity.calibration_applied
    assert not any("true_resistivity" in quantity.name for quantity in contract.quantities)
    assert any(
        "derived" in note.lower() and "r_ohm" in note for note in contract.quality.limitations
    )
    assert any("apparent" in note.lower() for note in contract.quality.limitations)


def test_timing_and_all_twenty_decay_windows_are_preserved(tmp_path):
    source = tmp_path / "receiver.bin"
    _receiver(source, extensions=(0,))
    data = normalize_ip(source, cache_root=tmp_path / "cache")
    contract = ip_scientific_contract(data)
    row = data.frame("readings").iloc[0]
    np.testing.assert_array_equal(row.windows_ms, [20.0 * (index + 1) for index in range(20)])
    np.testing.assert_array_equal(row.window_m_mv_v, [(20.0 - index) / 4.0 for index in range(20)])
    assert row.mtime_ms == 2000.0 and row.mdelay_ms == 240.0
    quantities = _quantities(contract)
    for name in ("windows_ms", "mtime_ms", "mdelay_ms"):
        assert quantities[name].unit == "ms"
    assert quantities["window_m_mv_v"].unit == "mV/V"


@pytest.mark.parametrize(
    ("instrument", "unit"), [("Elrec Pro", "mV/V"), ("Unrecognized receiver", None)]
)
def test_receiver_q_is_not_invented_as_a_standard_deviation(tmp_path, instrument, unit):
    source = tmp_path / "receiver.bin"
    _receiver(source, instrument=instrument)
    data = normalize_ip(source, cache_root=tmp_path / "cache")
    contract = ip_scientific_contract(data)
    quantities = _quantities(contract)
    assert quantities["q"].unit == unit
    assert data.frame("readings").q.tolist() == [0.125] * 4
    assert quantities["m_mv_v"].uncertainty.kind == "unrecorded"
    assert any(
        "q" in note and "standard deviation" in note for note in contract.quality.limitations
    )


def test_instrument_local_coordinates_and_optional_gps_do_not_invent_survey_crs(tmp_path):
    source = tmp_path / "receiver.bin"
    _receiver(source)
    data = normalize_ip(source, cache_root=tmp_path / "cache")
    contract = ip_scientific_contract(data)
    spatial = contract.spatial
    assert spatial.source_crs is None and spatial.processing_crs is None
    assert spatial.source_vertical_datum is None and spatial.processing_vertical_datum is None
    assert spatial.horizontal_unit == "m" and spatial.vertical_unit == "m"
    assert spatial.support_kind == "electrode"
    assert spatial.coordinate_convention is not None
    assert "instrument-local" in spatial.coordinate_convention
    quantities = _quantities(contract)
    assert quantities["x_a"].unit == "m"
    assert quantities["z_a"].unit == "m"
    assert quantities["latitude"].unit == "degree"
    assert quantities["longitude"].unit == "degree"
    assert contract.quality.decision_qualification != "eligible"
    with pytest.raises(ScientificPrerequisiteError, match="CRS"):
        contract.require_spatial(horizontal=True)
    with pytest.raises(ScientificPrerequisiteError, match="datum"):
        contract.require_spatial(vertical=True)


def test_original_binary_byte_ranges_are_distinct_from_transport_ordinals(tmp_path):
    source = tmp_path / "receiver.bin"
    expected = _receiver(source)
    data = normalize_ip(source, cache_root=tmp_path / "cache")
    frame = data.frame_with_provenance("readings")
    assert list(zip(frame.source_byte_start, frame.source_byte_end, strict=True)) == expected
    assert frame.reading.tolist() == [1, 2, 3, 4]
    assert frame._source_record.tolist() == [1, 2, 3, 4]
    assert expected[0][0] == 1029 and expected[-1][1] == source.stat().st_size
    locator = ip_scientific_contract(data).original_record_locators[0]
    assert locator.fields == ("reading", "source_byte_start", "source_byte_end")
    assert "byte" in locator.basis and "zero-based" in locator.basis
    assert "_source_record" not in locator.fields


def test_public_default_frame_columns_values_and_metadata_stay_compatible(tmp_path):
    source = tmp_path / "receiver.bin"
    _receiver(source, extensions=(3, 3, 3, 3))
    expected_metadata, expected = iris_binary._read_elrec_bin(source)
    metadata, frame = read_elrec_bin(source, cache_root=tmp_path / "cache")
    assert metadata == expected_metadata
    # The reader adds what it derives from the native values: their validity, each stored
    # total set against the mean of its windows, and the readings at a limit of the receiver's
    # range, which QC sets aside.
    derived = ["normalization_valid", *iris_binary.WINDOW_CLOSURE_FIELDS, FULL_SCALE_FIELD]
    assert list(frame.columns) == list(expected.columns) + derived
    assert frame[FULL_SCALE_FIELD].tolist() == iris_binary.at_full_scale(expected.m_mv_v).tolist()
    closure = iris_binary.window_closure(
        expected.m_mv_v,
        [json.loads(item) for item in expected.windows_ms],
        [json.loads(item) for item in expected.window_m_mv_v],
    )
    for name, values in zip(iris_binary.WINDOW_CLOSURE_FIELDS, closure, strict=True):
        assert frame[name].tolist() == list(values)
    pd.testing.assert_frame_equal(frame.drop(columns=derived), expected, check_flags=False)
    assert (
        frame.attrs["scientific_contract"]["provenance"]["source_id"]
        == hashlib.sha256(source.read_bytes()).hexdigest()
    )
    assert "native normalized" in frame.attrs["scientific_contract_scope"]
    assert "_source_id" not in frame and "source_byte_start" not in frame


def test_public_opt_in_preserves_original_locators_and_transport_identity(tmp_path):
    source = tmp_path / "receiver.bin"
    expected = _receiver(source)
    _, frame = read_elrec_bin(source, cache_root=tmp_path / "cache", preserve_provenance=True)
    assert list(zip(frame.source_byte_start, frame.source_byte_end, strict=True)) == expected
    assert frame._source_id.eq(hashlib.sha256(source.read_bytes()).hexdigest()).all()
    assert json.loads(frame.windows_ms.iloc[0]) == [20.0 * (index + 1) for index in range(20)]


def test_overload_invalid_current_and_remote_flags_remain_observations(tmp_path):
    source = tmp_path / "receiver.bin"
    _receiver(source, extensions=(1,), current=0.0)
    data = normalize_ip(source, cache_root=tmp_path / "cache")
    row = data.frame("readings").iloc[0]
    assert bool(row.overload) and row.iab_ma == 0.0 and not row.normalization_valid
    assert row.remote_b and row.remote_n and row.x_b == 99999.0
    contract = ip_scientific_contract(data)
    assert contract.quality.validity_fields == ("normalization_valid",)
    assert contract.quality.scientific_validation == "unrecorded"
    assert contract.quality.decision_qualification == "unrecorded"


def test_legacy_portable_v1_has_truthful_ordinal_only_source_locator(tmp_path):
    source = tmp_path / "receiver.bin"
    _receiver(source, extensions=(0,))

    def legacy_reader():
        instrument, frame = iris_binary._read_elrec_bin(source)
        for name in ("windows_ms", "window_m_mv_v"):
            frame[name] = frame[name].map(json.loads)
        frame["normalization_valid"] = True
        return {"readings": frame}, {
            "instrument": instrument,
            "units": _UNITS,
            "coordinate_reference": "instrument_local",
            "vertical_reference": "unspecified",
        }

    old = normalize(
        source,
        family="ip_observations",
        reader=legacy_reader,
        validator=_validate,
        cache_root=tmp_path / "old",
    )
    portable = tmp_path / "portable"
    shutil.copytree(old.directory, portable)
    source.unlink()
    data = normalize_ip(portable)
    contract = ip_scientific_contract(data)
    assert contract.original_record_locators[0].fields == ("reading",)
    assert "ordinal" in contract.original_record_locators[0].basis
    _, frame = read_elrec_bin(portable, preserve_provenance=True)
    assert frame.reading.tolist() == [1]
    assert "source_byte_start" not in frame


def test_contract_binds_payload_method_and_software_and_is_portable(tmp_path):
    source = tmp_path / "receiver.bin"
    _receiver(source)
    data = normalize_ip(source, cache_root=tmp_path / "cache")
    contract = ip_scientific_contract(data)
    assert contract_from_normalized(data, ip_scientific_declaration(data)) == contract
    assert contract.provenance.payloads[0].sha256 == data.manifest["tables"]["readings"]["sha256"]
    reader = data.manifest["dependency"]["reader"]
    assert [(asset.name, asset.sha256) for asset in contract.provenance.reader_code] == [
        (
            "import closure of mining_pipeline.core.datasets.normalized_data, "
            "mining_pipeline.core.ip.normalization",
            reader["code_sha256"],
        )
    ]
    assert {version.name for version in contract.provenance.software} >= {
        "package:numpy",
        "package:openpyxl",
        "package:pandas",
        "package:pyarrow",
        "python_version",
    }
    portable = tmp_path / "portable"
    shutil.copytree(data.directory, portable)
    source.unlink()
    assert ip_scientific_contract(normalize_ip(portable)).fingerprint() == contract.fingerprint()


def test_a_dataset_keyed_by_its_reader_files_still_yields_its_contract(tmp_path, monkeypatch):
    # Datasets published before readers were keyed by their import closure named each reader
    # file and library version; sealed runs hold such datasets and are verified from them.
    from mining_pipeline.core.datasets import normalized_data

    monkeypatch.setattr(
        normalized_data,
        "reader_identity",
        lambda modules: {
            "reader": {"iris_binary.py": "a" * 64, "normalization.py": "b" * 64},
            "versions": {"pandas": "2.3.3", "numpy": "2.3.5"},
        },
    )
    source = tmp_path / "receiver.bin"
    _receiver(source)

    contract = ip_scientific_contract(normalize_ip(source, cache_root=tmp_path / "cache"))

    assert [(asset.name, asset.sha256) for asset in contract.provenance.reader_code] == [
        ("iris_binary.py", "a" * 64),
        ("normalization.py", "b" * 64),
    ]
    assert [(item.name, item.version) for item in contract.provenance.software] == [
        ("numpy", "2.3.5"),
        ("pandas", "2.3.3"),
    ]


def test_mutable_caller_frame_cannot_redeclare_published_receiver_q_units(tmp_path):
    source = tmp_path / "receiver.bin"
    _receiver(source, instrument="Unrecognized receiver")
    data = normalize_ip(source, cache_root=tmp_path / "cache")
    expected = ip_scientific_contract(data)
    data.tables["readings"]["q_unit"] = "mV/V"
    assert ip_scientific_contract(data) == expected
