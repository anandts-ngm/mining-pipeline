import pandas as pd
import pytest

from mining_pipeline.core.drilling.inputs import search_artifacts, validate_cached_search
from mining_pipeline.core.drilling.integrated_evidence import ranking_sensitivity


def test_cached_search_rejects_edited_collars(tmp_path):
    for name in ("Drill_Collars.csv", "Drill_Candidates.csv", "DDH-01_Model_Profile.csv"):
        (tmp_path / name).write_text("x,y\n1,2\n")
    metadata = {"search_artifacts": search_artifacts(tmp_path)}
    validate_cached_search(metadata, tmp_path)
    (tmp_path / "Drill_Collars.csv").write_text("x,y\n1,3\n")
    with pytest.raises(ValueError, match="search files changed"):
        validate_cached_search(metadata, tmp_path)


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
