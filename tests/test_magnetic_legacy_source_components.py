from __future__ import annotations

import hashlib
import json

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as parquet
import pytest

from mining_pipeline.core.magnetics import normalization
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError


@pytest.fixture
def legacy_source(tmp_path):
    temporary = tmp_path
    independent = temporary / "independent.csv"
    pd.DataFrame(
        {
            "Counter": [1, 2, 3],
            "Date": ["2025/11/02"] * 3,
            "Time": ["04:00:00.000", "04:00:01.000", "04:00:02.000"],
            "Latitude": [49.2] * 3,
            "Longitude": [113.5, 113.50001, 113.50002],
            "Mag": [58001.0, 58002.0, 58003.0],
            "MagValid": [1] * 3,
            "Track": [0.0] * 3,
            "Altitude": [1100.0] * 3,
            "SpeedOverGround": [9.7] * 3,
            "LocationSource": ["G"] * 3,
        }
    ).to_csv(independent, index=False)
    canonical = normalization.normalize_source(independent, cache_root=temporary / "seed-cache")
    campaign = temporary / "campaign"
    campaign.mkdir()
    source = campaign / "legacy.parquet"
    canonical.observations.to_parquet(source, index=False)
    contract = campaign / "dataset.json"
    document = {
        "metadata": canonical.metadata,
        "artifact": {
            "path": source.name,
            "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        },
    }
    contract.write_text(json.dumps(document), encoding="utf8")
    return source, contract, temporary


def _change_units(contract):
    document = json.loads(contract.read_text(encoding="utf8"))
    document["metadata"]["units"]["mag_nt"] = "T"
    contract.write_text(json.dumps(document), encoding="utf8")


def test_changed_legacy_unit_contract_rejects_warm_cache(legacy_source):
    source, contract, temporary = legacy_source
    cache = temporary / "legacy-cache"
    initial = normalization.normalize_source(source, cache_root=cache)
    assert initial.observations.mag_nt.tolist() == [58001.0, 58002.0, 58003.0]
    assert initial.metadata["units"]["mag_nt"] == "nT"
    assert normalization.normalize_source(source, cache_root=cache).cache_reused
    _change_units(contract)
    with pytest.raises(MagneticCampaignError, match="normalized magnetic schema"):
        normalization.normalize_source(source, cache_root=temporary / "fresh-cache")
    with pytest.raises(MagneticCampaignError, match="normalized magnetic schema"):
        normalization.normalize_source(source, cache_root=cache)


def test_legacy_contract_is_a_source_component_even_when_absent(legacy_source):
    source, contract, _temporary = legacy_source
    assert contract in normalization.source_components(source)
    contract.unlink()
    assert contract in normalization.source_components(source)


def test_missing_legacy_contract_cannot_reuse_a_previously_valid_cache(legacy_source):
    source, contract, temporary = legacy_source
    cache = temporary / "legacy-cache"
    normalization.normalize_source(source, cache_root=cache)
    contract.unlink()
    with pytest.raises(MagneticCampaignError, match="schema contract"):
        normalization.normalize_source(source, cache_root=cache)


def test_missing_legacy_contract_retains_public_domain_error_on_fresh_read(legacy_source):
    source, contract, temporary = legacy_source
    contract.unlink()
    with pytest.raises(MagneticCampaignError, match="schema contract"):
        normalization.normalize_source(source, cache_root=temporary / "fresh-cache")


@pytest.mark.parametrize("kind", ["shared", "magnetic"])
def test_embedded_contract_does_not_consume_irrelevant_adjacent_json(legacy_source, kind):
    source, contract, temporary = legacy_source
    document = json.loads(contract.read_text(encoding="utf8"))
    frame = pd.read_parquet(source)
    if kind == "shared":
        frame["_source_id"] = frame.source_id
        frame["_source_record"] = frame.source_record
        key = b"mining_pipeline.normalized_data"
        value = {"version": 1, "family": "magnetic_observations", "metadata": document["metadata"]}
    else:
        key = b"mining_pipeline.magnetic_observations"
        value = document["metadata"]
    table = pa.Table.from_pandas(frame, preserve_index=False)
    table = table.replace_schema_metadata(
        {**(table.schema.metadata or {}), key: json.dumps(value).encode()}
    )
    parquet.write_table(table, source)
    cache_root = temporary / "embedded-cache"
    initial = normalization.normalize_source(source, cache_root=cache_root)
    assert initial.observations.mag_nt.tolist() == [58001.0, 58002.0, 58003.0]
    assert contract not in normalization.source_components(source)
    contract.write_text("irrelevant adjacent JSON changed", encoding="utf8")
    reused = normalization.normalize_source(source, cache_root=cache_root)
    assert reused.cache_reused and reused.artifact == initial.artifact


def test_legacy_metadata_change_during_source_read_is_rejected(legacy_source, monkeypatch):
    source, contract, temporary = legacy_source
    read_source = normalization._read_source

    def read_and_change(path, export):
        frame = read_source(path, export)
        _change_units(contract)
        return frame

    monkeypatch.setattr(normalization, "_read_source", read_and_change)
    with pytest.raises(MagneticCampaignError, match="changed"):
        normalization.normalize_source(source, cache_root=temporary / "race-cache")


def test_legacy_metadata_change_during_warm_cache_validation_is_rejected(
    legacy_source, monkeypatch
):
    source, contract, temporary = legacy_source
    cache = temporary / "legacy-cache"
    normalization.normalize_source(source, cache_root=cache)
    validate_canonical = normalization._read_canonical

    def validate_and_change(frame, metadata):
        result = validate_canonical(frame, metadata)
        _change_units(contract)
        return result

    monkeypatch.setattr(normalization, "_read_canonical", validate_and_change)
    with pytest.raises(MagneticCampaignError, match="changed"):
        normalization.normalize_source(source, cache_root=cache)


def test_legacy_metadata_change_at_cache_return_is_rejected(legacy_source, monkeypatch):
    from mining_pipeline.core.datasets import normalized_data

    source, contract, temporary = legacy_source
    cache = temporary / "legacy-cache"
    normalization.normalize_source(source, cache_root=cache)
    normalize = normalized_data.normalize

    def return_and_change(*args, **kwargs):
        result = normalize(*args, **kwargs)
        assert result.cache_reused
        _change_units(contract)
        return result

    monkeypatch.setattr(normalized_data, "normalize", return_and_change)
    with pytest.raises(MagneticCampaignError, match="changed"):
        normalization.normalize_source(source, cache_root=cache)


def test_mutating_result_units_does_not_relabel_independent_raw_measurements(tmp_path, monkeypatch):
    monkeypatch.setattr(normalization, "_UNITS", normalization._UNITS.copy())
    paths = []
    for name, reading in (("first.csv", 58001.0), ("second.csv", 58002.0)):
        path = tmp_path / name
        pd.DataFrame(
            {
                "Date": ["2025/11/02"],
                "Time": ["04:00:00.000"],
                "Latitude": [49.2],
                "Longitude": [113.5],
                "Mag": [reading],
                "MagValid": [1],
            }
        ).to_csv(path, index=False)
        paths.append(path)
    first = normalization.normalize_source(paths[0], cache_root=tmp_path / "cache")
    assert first.observations.mag_nt.tolist() == [58001.0]
    first.metadata["units"]["mag_nt"] = "T"
    second = normalization.normalize_source(paths[1], cache_root=tmp_path / "cache")
    assert second.observations.mag_nt.tolist() == [58002.0]
    assert second.metadata["units"]["mag_nt"] == "nT"


def test_missing_primary_source_preserves_file_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        normalization.normalize_source(tmp_path / "missing.csv", cache_root=tmp_path / "cache")
