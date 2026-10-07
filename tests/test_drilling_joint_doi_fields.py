"""Joint targeting must retain separate conductivity and chargeability depth support."""

import json

import numpy as np
import pytest

from mining_pipeline.core.drilling.contracts import Settings
from mining_pipeline.core.drilling.evidence import UnsupportedVolumeError, read_volume


def _source(tmp_path, *, family="ip", dc_supported=False):
    import pyvista as pv

    mesh = pv.RectilinearGrid(
        [0.0, 10.0, 20.0, 30.0], [0.0, 10.0], [-60.0, -50.0]
    ).cast_to_unstructured_grid()
    quantity = "chargeability_mv_v" if family == "ip" else "susceptibility_si"
    mesh.cell_data[quantity] = [100.0, 1.0, 1.0]
    mesh.cell_data["in_core"] = [1, 1, 1]
    mesh.cell_data["doi_dc_index"] = [0.1 if dc_supported else 0.9] * 3
    mesh.cell_data["doi_ip_index"] = [0.1] * 3
    mesh.cell_data["doi_index"] = [0.1] * 3
    mesh.cell_data["sensitivity"] = [0.1] * 3
    source = tmp_path / "model.vtu"
    mesh.save(source)
    metadata_path = tmp_path / "fit.json"
    metadata_path.write_text(
        json.dumps(
            {
                "dc": {"objective_normalised_rms": 0.8},
                "ip": {"objective_normalised_rms": 0.9},
            }
            if family == "ip"
            else {"fit": {"scalar_normalized_rmse": 0.9}}
        ),
        encoding="utf-8",
    )
    return {
        "path": source,
        "name": "literal-native-model",
        "family": family,
        "quantity": quantity,
        "metadata_path": metadata_path,
        "require_measured_fit": True,
    }


def _terrain(easting, northing):
    return np.zeros_like(easting, dtype=float)


@pytest.mark.parametrize(
    "doi_columns",
    [
        ["doi_ip_index", "doi_ip_index"],
        ["doi_index", "doi_ip_index"],
        ["doi_index", "sensitivity"],
    ],
)
def test_wrong_pair_cannot_replace_failed_dc_depth_support(tmp_path, doi_columns):
    spec = _source(tmp_path)
    with pytest.raises(UnsupportedVolumeError, match="both DC and conditional IP DOI"):
        read_volume(dict(spec, doi_columns=doi_columns), terrain=_terrain, settings=Settings())


@pytest.mark.parametrize(
    "doi_columns",
    [
        ["doi_dc_index", "doi_ip_index"],
        ["doi_ip_index", "doi_dc_index"],
    ],
)
def test_exact_pair_retains_both_domains_in_either_order(tmp_path, doi_columns):
    spec = _source(tmp_path, dc_supported=True)
    volume = read_volume(dict(spec, doi_columns=doi_columns), terrain=_terrain, settings=Settings())
    assert volume.valid.tolist() == [True, True, True]
    assert volume.threshold == 100.0
    assert volume.decision_eligible
    assert volume.support_masks is not None
    assert {"doi_dc_index_passes", "doi_ip_index_passes"} <= volume.support_masks.keys()


@pytest.mark.parametrize("doi_columns", [[], ["doi_index"]])
def test_scalar_magnetic_support_does_not_require_joint_electrical_pair(tmp_path, doi_columns):
    spec = _source(tmp_path, family="magnetic")
    volume = read_volume(dict(spec, doi_columns=doi_columns), terrain=_terrain, settings=Settings())
    assert volume.valid.tolist() == [True, True, True]
    assert volume.threshold == 100.0
    assert volume.decision_eligible
    assert volume.doi_available is bool(doi_columns)
