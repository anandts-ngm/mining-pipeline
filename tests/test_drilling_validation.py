import pandas as pd
import pytest

from mining_pipeline.core.drilling.inputs import search_artifacts, validate_cached_search
from mining_pipeline.core.drilling.integrated_evidence import ranking_sensitivity


def test_cached_search_rejects_edited_collars(tmp_path):
    (tmp_path / "Drill_Collars.csv").write_text("drill_hole_id,x,y\nDDH-01,1,2\n")
    for name in ("Drill_Candidates.csv", "DDH-01_Model_Profile.csv"):
        (tmp_path / name).write_text("x,y\n1,2\n")
    metadata = {"search_artifacts": search_artifacts(tmp_path)}
    validate_cached_search(metadata, tmp_path)
    (tmp_path / "Drill_Collars.csv").write_text("drill_hole_id,x,y\nDDH-01,1,3\n")
    with pytest.raises(ValueError, match="search files changed"):
        validate_cached_search(metadata, tmp_path)


@pytest.mark.parametrize("hole_id", ["DDH-01", "KH-20261007-01"])
def test_cached_search_binds_every_named_hole_profile_and_ignores_unrelated_csv(tmp_path, hole_id):
    (tmp_path / "Drill_Collars.csv").write_text(f"drill_hole_id\n{hole_id}\n")
    (tmp_path / "Drill_Candidates.csv").write_text("candidate_id\nC1\n")
    profile = tmp_path / f"{hole_id}_Model_Profile.csv"
    profile.write_text("downhole_m,value\n5,10\n")
    unrelated = tmp_path / "unrelated_Model_Profile.csv"
    unrelated.write_text("field notes\nretain unchanged\n")
    artifacts = search_artifacts(tmp_path)
    assert {item["path"] for item in artifacts} == {
        "Drill_Collars.csv",
        "Drill_Candidates.csv",
        profile.name,
    }
    metadata = {"search_artifacts": artifacts}
    validate_cached_search(metadata, tmp_path)
    profile.write_text("downhole_m,value\n5,999\n")
    with pytest.raises(ValueError, match="search files changed"):
        validate_cached_search(metadata, tmp_path)
    assert unrelated.read_text() == "field notes\nretain unchanged\n"


@pytest.mark.parametrize(
    "prefix",
    [
        "",
        " ",
        "../KH",
        "KH/2026",
        r"KH\2026",
        "KH:2026",
        "KH*",
        "KH?",
        "KH.",
        "KH-",
        "KH 2026",
        "KH\x00",
        None,
        "K" * 65,
    ],
)
def test_drill_hole_namespace_rejects_unsafe_prefix(prefix):
    from mining_pipeline.core.drilling.contracts import Settings

    with pytest.raises(ValueError, match="hole_id_prefix"):
        Settings(hole_id_prefix=prefix)


def test_known_previous_profile_ownership_preserves_unrecorded_files(tmp_path):
    import json

    from mining_pipeline.core.drilling.inputs import owned_profile_artifacts

    (tmp_path / "Drill_Collars.csv").write_text("drill_hole_id\nKH-20261007-01\n")
    (tmp_path / "Drill_Candidates.csv").write_text("candidate_id\nC1\n")
    (tmp_path / "KH-20261007-01_Model_Profile.csv").write_text("downhole_m\n5\n")
    (tmp_path / "KH-20261007-01_Profile.png").write_bytes(b"owned rendered image")
    unrelated = tmp_path / "DDH-99_Model_Profile.csv"
    unrelated.write_text("unrelated\n")
    (tmp_path / "Drill_Programme.json").write_text(
        json.dumps({"search_artifacts": search_artifacts(tmp_path)})
    )
    artifacts = owned_profile_artifacts(tmp_path)
    assert {item["path"] for item in artifacts} == {
        "KH-20261007-01_Model_Profile.csv",
        "KH-20261007-01_Profile.png",
    }
    (tmp_path / "KH-20261007-01_Model_Profile.csv").write_text("modified by user\n")
    assert owned_profile_artifacts(tmp_path) == ()
    assert unrelated.read_text() == "unrelated\n"


def test_relocated_sources_use_the_most_specific_mapping(tmp_path):
    from mining_pipeline.core.drilling.inputs import resolve_input

    old, new = tmp_path / "old", tmp_path / "new"
    actual = resolve_input(
        old / "A" / "survey.bin",
        base=tmp_path,
        replacements={str(old): str(new), str(old / "A"): str(new / "renamed")},
    )
    assert actual == new / "renamed" / "survey.bin"


def test_ranking_stability_includes_geophysics_ablation():
    candidates = pd.DataFrame(
        {
            "candidate_id": ["a", "b"],
            "search_utility": [60, 50],
            "ip_contribution": [40, 0],
            "magnetic_contribution": [0, 25],
            "surface_contribution": [0, 0],
            "historical_contribution": [0, 0],
            "geology_contribution": [0, 0],
        }
    )
    result = ranking_sensitivity(candidates).set_index("candidate_id")
    assert result.loc["a", "base_rank"] == 1
    assert result.loc["a", "rank_without_ip"] == 2
    assert result.loc["b", "rank_without_magnetic"] == 2
    assert result.loc["a", "rank_range"] == 1


def test_independent_validation_rejects_leakage_and_counts_only_supported_cells(tmp_path):
    from types import SimpleNamespace

    import numpy as np

    from mining_pipeline.core.drilling.validation import validate_observations

    source = tmp_path / "surveyed.csv"
    pd.DataFrame(
        {
            "sample_id": ["a", "b", "c", "d"],
            "hole_id": ["A", "B", "C", "D"],
            "easting": [500000] * 4,
            "northing": [5100000] * 4,
            "elevation_m": [1000, 990, 980, 970],
            "observed_value": [1, 2, 3, 999],
        }
    ).to_csv(source, index=False)
    model = SimpleNamespace(
        name="M",
        quantity="susceptibility_si",
        sample=lambda xyz: (
            np.array([10.0, 20.0, 30.0, 0.0]),
            np.array([True, True, True, False]),
            np.arange(4),
        ),
    )
    spec = [{"name": "held-out", "path": source, "model": "M", "units": "ppm Cu", "epsg": 32649}]
    with pytest.raises(ValueError, match="overlap"):
        validate_observations(
            spec, [model], resolve=lambda p: p, epsg=32649, training_sample_ids={"a"}
        )
    table, metadata = validate_observations(
        spec, [model], resolve=lambda p: p, epsg=32649, training_sample_ids=set()
    )
    assert len(table) == 4
    assert metadata["datasets"][0]["supported_pairs"] == 3
    assert metadata["datasets"][0]["spearman_rho"] == 1
