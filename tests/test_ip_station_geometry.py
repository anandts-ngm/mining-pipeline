"""Station-position ambiguity is retained in QC and withheld from spatial decisions."""

from __future__ import annotations

from dataclasses import replace

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point

from mining_pipeline.core.ip import inversion_3d, survey, workflow
from mining_pipeline.core.ip.contracts import (
    InversionSettings,
    IpInversionSupport,
    LineInversion,
    Settings3D,
)
from mining_pipeline.core.ip.model_support import electrical_cell_support, electrical_model_support
from tests.test_ip_inversion import REMOTE, _write_bin


def _stations(*, conflict=True):
    along = np.array([0.0, 50.0, 100.0, 150.0, 200.0, 250.0])
    east = 500_000.0 + along
    if conflict:
        east[2] = east[1]
    return gpd.GeoDataFrame(
        {
            "line_id": "T1",
            "station_m": along,
            "easting": east,
            "northing": 5_000_000.0,
            "elevation_m": 850.0,
        },
        geometry=gpd.points_from_xy(east, np.full(len(east), 5_000_000.0)),
        crs=32649,
    )  # ty: ignore[no-matching-overload]


def _metadata(stations=None):
    return {
        "dc": {"status": "FIT_TARGET_REACHED", "normalised_rms": 0.8},
        "ip": {"status": "FIT_TARGET_REACHED", "normalised_rms": 0.7},
        "settings": {"doi": True},
        "depth_of_investigation": {
            "ip": {"usable": True},
            "threshold": 0.4,
            "constrained_fraction_of_core": 1.0,
        },
        **(
            {"stations": stations.drop(columns="geometry").to_dict("records")}
            if stations is not None
            else {}
        ),
    }


def _support(tmp_path, *, conflict=True):
    raw = tmp_path / "T1.bin"
    pairs = [(200, 250), (50, 200), (75, 200), (0, 150), (50, 100), (-10, 200), (150, 200)]
    _write_bin(
        raw,
        [
            {
                "x_a": a,
                "x_b": REMOTE,
                "x_m": m,
                "x_n": REMOTE,
                "z_a": 850,
                "z_m": 850,
                "vp_mv": 1000,
                "iab_ma": 2000,
                "rho": 100,
                "m": 5,
            }
            for a, m in pairs
        ],
    )
    return survey.IpLineSupport(
        lines=pd.DataFrame(
            {
                "line_id": ["T1"],
                "source_folder": [str(tmp_path)],
                "raw_receiver_path": [str(raw)],
                "electrode_spacing_m": [50.0],
            }
        ),
        stations=_stations(conflict=conflict),
        readings=pd.DataFrame(),
    )


def _terrain(e, n):
    return np.full(np.asarray(e).shape, 830.0)


def test_station_conflicts_cover_interpolation_and_extrapolation_without_tainting_neighbours():
    stations = _stations()
    source = stations.copy(deep=True)
    record = survey.station_geometry(stations)
    assert record["status"] == "ambiguous"
    assert record["ambiguous_chainages_m"] == [50.0, 100.0]
    values = np.array([-10, 0, 25, 50, 75, 100, 125, 150, 200, 300], float)
    expected = [True, False, True, True, True, True, True, False, False, False]
    assert survey.ambiguous_station_positions(values, record).tolist() == expected
    pd.testing.assert_frame_equal(stations, source)


def test_normal_station_positions_are_not_promoted_to_survey_validation():
    record = survey.station_geometry(_stations(conflict=False))
    assert record["status"] == "consistent"
    assert record["ambiguous_chainages_m"] == []
    assert not survey.ambiguous_station_positions(np.array([-10.0, 25.0, 300.0]), record).any()


def test_literal_recorded_station_conflict_overrides_good_fit_and_doi_for_spatial_use():
    metadata = _metadata(_stations())
    state = electrical_model_support(metadata)
    assert not state.eligible
    assert state.fit_status == "DC FIT_TARGET_REACHED; IP FIT_TARGET_REACHED"
    assert state.doi_state == "computed"
    assert "station" in state.decision_basis.casefold()
    assert "50" in state.decision_basis and "100" in state.decision_basis
    cells = pd.DataFrame(
        {
            "easting": [500_200.0],
            "northing": [5_000_000.0],
            "elevation_m": [800.0],
            "cell_m": [10.0],
            "chargeability_mv_v": [10.0],
            "in_core": [True],
            "doi_ip_index": [0.1],
        }
    )
    assert not electrical_cell_support(cells, metadata).any()
    assert electrical_model_support(_metadata(_stations(conflict=False))).eligible


def test_mapping_marks_both_ambiguous_stations_brackets_and_endpoint_extrapolation(tmp_path):
    support = _support(tmp_path)
    frame, facts = inversion_3d._line_readings(support, _terrain)
    assert frame.station_geometry_ambiguous.tolist() == [
        False,
        True,
        True,
        False,
        True,
        True,
        False,
    ]
    assert len(frame) == 7
    assert facts[0]["station_geometry"]["ambiguous_chainages_m"] == [50.0, 100.0]
    assert frame.remote_b.all() and frame.remote_n.all()
    assert frame.loc[0, "r_ohm"] == pytest.approx(0.5)
    assert frame.loc[0, "m_mv_v"] == pytest.approx(5.0)


def test_3d_public_workflow_excludes_all_ambiguous_positions_before_meshing(tmp_path, monkeypatch):
    support = _support(tmp_path)
    qc_tables = []
    original_write = pd.DataFrame.to_parquet

    def capture(table, path, *args, **kwargs):
        if str(path).endswith("_QC_v01.parquet"):
            qc_tables.append(table.copy(deep=True))
        return original_write(table, path, *args, **kwargs)

    class CheckedGeometry(Exception):
        pass

    def check_mesh(frame, *args):
        assert frame.reading.tolist() == [1, 4, 7]
        qc = qc_tables[0]
        assert qc.reading.tolist() == list(range(1, 8))
        assert qc.use_dc.tolist() == [True, False, False, True, False, False, True]
        assert qc.use_ip.tolist() == qc.use_dc.tolist()
        assert qc.loc[[1, 2, 4, 5], "qc_reason"].str.contains("ambiguous_station_position").all()
        assert "coincident_electrodes" in qc.loc[4, "qc_reason"]
        assert qc.loc[0, "qc_reason"] == ""
        raise CheckedGeometry

    monkeypatch.setattr(pd.DataFrame, "to_parquet", capture)
    monkeypatch.setattr(inversion_3d, "_build_mesh", check_mesh)
    with pytest.raises(CheckedGeometry):
        inversion_3d.invert_lines_3d(
            support,
            tmp_path / "volume",
            data_prefix="Test",
            target_epsg=32649,
            terrain_of=_terrain,
            settings=Settings3D(),
        )


def test_qualified_2d_publication_preserves_all_local_numerical_values(tmp_path, monkeypatch):
    support = _support(tmp_path)
    cells = pd.DataFrame(
        {
            "line_id": ["T1", "T1"],
            "along_m": [25.0, 200.0],
            "elevation_m": [800.0, 790.0],
            "depth_m": [30.0, 40.0],
            "cell_m": [10.0, 10.0],
            "resistivity_ohm_m": [100.0, 200.0],
            "chargeability_mv_v": [4.0, 8.0],
            "doi_ip_index": [0.1, 0.1],
        }
    )
    zones = pd.DataFrame(
        {
            "line_id": ["T1"],
            "zone_id": ["T1-IP01"],
            "along_from_m": [150.0],
            "along_to_m": [250.0],
            "depth_from_m": [20.0],
            "depth_to_m": [60.0],
            "chargeability_max_mv_v": [8.0],
        }
    )
    captured = {}

    def fixed_local_solution(readings, topography, *, line_id, **kwargs):
        captured["readings"] = readings.copy(deep=True)
        output = readings.assign(pseudo_x_m=(readings.x_a + readings.x_m) / 2)
        metadata = _metadata()
        metadata.update(
            line_id=line_id,
            readings=len(readings),
            mesh={"depth_m": 150},
            chargeable_zones={"threshold_mv_v": 5.0, "count": 1},
            notes=[],
        )
        return LineInversion(
            line_id,
            "pole-pole",
            output,
            cells.copy(),
            zones.copy(),
            metadata,
            qc_readings=readings.copy(),
        )

    monkeypatch.setattr(workflow, "invert_line", fixed_local_solution)
    result = workflow.invert_delivered_lines(
        support,
        tmp_path / "sections",
        data_prefix="Test",
        target_epsg=32649,
        settings=InversionSettings(),
        terrain_of=_terrain,
    )
    assert result is not None
    line = result.lines[0]
    pd.testing.assert_frame_equal(line.cells[cells.columns], cells)
    assert len(line.readings) == len(captured["readings"]) == 7
    assert line.metadata["model_support"]["decision_use"] == "diagnostic_only"
    assert set(line.zones.decision_use) == {"diagnostic_only"}
    loaded = workflow.load_ip_inversion(tmp_path / "sections", "Test")
    assert loaded is not None
    assert not electrical_model_support(loaded.lines[0].metadata).eligible
    pd.testing.assert_frame_equal(loaded.lines[0].cells[cells.columns], cells)


def test_followup_keeps_diagnostic_target_but_does_not_cite_it_as_drill_support():
    from mining_pipeline.products import magnetic_followup

    metadata = _metadata(_stations())
    zones = pd.DataFrame(
        {
            "zone_id": ["T1-IP01"],
            "easting": [500_200.0],
            "northing": [5_000_000.0],
            "depth_from_m": [40.0],
            "chargeability_max_mv_v": [20.0],
        }
    )
    line = LineInversion("T1", "pole-pole", pd.DataFrame(), pd.DataFrame(), zones, metadata)
    collars = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"drill_hole_id": ["D1"], "priority": [1]},
        geometry=[Point(500_210.0, 5_000_000.0)],
        crs=32649,
    )
    result = magnetic_followup._with_nearest_ip_zone(collars, IpInversionSupport((line,)))
    assert result.loc[0, "nearest_ip_zone"] == ""
    assert zones.loc[0, "zone_id"] == "T1-IP01"
    assert "station" in magnetic_followup._ip_support_notes(IpInversionSupport((line,)))[0]


@pytest.mark.parametrize("used,eligible", [(0, True), (1, False)])
def test_3d_can_use_remaining_geometry_only_after_ambiguous_positions_are_explicitly_excluded(
    used, eligible
):
    facts = {
        "stations": _stations().drop(columns="geometry").to_dict("records"),
        "station_geometry": {
            "status": "ambiguous",
            "mapped_ambiguous_readings_used": used,
            "mapped_ambiguous_readings_excluded": [1, 2],
        },
    }
    metadata = {**_metadata(), "scope": "IP_3D", "lines": [facts]}
    assert electrical_model_support(metadata).eligible is eligible


def test_normal_3d_mapping_preserves_the_existing_numerical_frame_identity(tmp_path):
    support = _support(tmp_path, conflict=False)
    frame, _facts = inversion_3d._line_readings(support, _terrain)
    assert "station_geometry_ambiguous" not in frame
    assert frame.reading.tolist() == list(range(1, 8))


def test_remote_positions_are_not_tainted_by_an_ambiguous_end_bearing(tmp_path):
    support = _support(tmp_path, conflict=False)
    support.stations.loc[5, "easting"] = support.stations.loc[4, "easting"]
    frame, facts = inversion_3d._line_readings(support, _terrain)
    assert facts[0]["station_geometry"]["ambiguous_high_extrapolation"]
    assert frame.loc[3, "x_b"] > 90_000 and frame.loc[3, "x_n"] > 90_000
    assert frame.loc[3, "remote_b"] and frame.loc[3, "remote_n"]
    assert not frame.loc[3, "station_geometry_ambiguous"]


def test_diagnostic_3d_targets_remain_inspectable_but_withhold_decision_support(tmp_path):
    import json

    from mining_pipeline.core.interpretation.target_table import ip3d_targets
    from tests.test_ip_decision_support import _write_ip3d_scope

    metadata = {**_metadata(), "scope": "IP_3D"}
    _write_ip3d_scope(tmp_path, metadata, doi_value=0.1)
    path = tmp_path / "inversion" / "IP_3D" / "IP_3D_Inversion_Metadata_v01.json"
    document = json.loads(path.read_text())
    document["lines"] = [
        {"line_id": "T1", "stations": _stations().drop(columns="geometry").to_dict("records")}
    ]
    path.write_text(json.dumps(document))
    targets, _masks, _lattices, facts = ip3d_targets(tmp_path)
    assert targets
    assert {target.decision_use for target in targets} == {"diagnostic_only"}
    assert all("station" in target.decision_basis for target in targets)
    assert facts["IP_3D:IP3D"]["model_support"]["decision_use"] == "diagnostic_only"


def test_section_report_discloses_spatial_abstention_without_hiding_local_model():
    from mining_pipeline.products.magnetic_atlas_qc import ip_inversion_pages
    from tests.test_ip_report_topography import _section

    support, _station_frame = _section()
    line = replace(support.lines[0], metadata=_metadata(_stations()))
    pages = ip_inversion_pages(IpInversionSupport((line,)), "ambiguous survey", 1)
    assert {"Sec0", "Sec1"} <= set(pages[1].images)
    assert "diagnostic_only" in pages[1].content
    assert "station geometry" in pages[1].content


@pytest.mark.parametrize("optimistic_caller", [False, True])
def test_drilling_reader_cannot_promote_source_station_conflict(tmp_path, optimistic_caller):
    import json

    from mining_pipeline.core.drilling.contracts import Settings
    from mining_pipeline.core.drilling.evidence import UnsupportedVolumeError, read_volume
    from tests.test_drilling_qualified_evidence import _literal_ip_source

    mesh, spec = _literal_ip_source(tmp_path)
    mesh.save(spec["path"])
    metadata = {
        **_metadata(),
        "scope": "IP_3D",
        "lines": [
            {"line_id": "T1", "stations": _stations().drop(columns="geometry").to_dict("records")}
        ],
    }
    spec["metadata_path"].write_text(json.dumps(metadata))
    if optimistic_caller:
        spec["qualification"] = electrical_model_support(_metadata()).fields()
    with pytest.raises(UnsupportedVolumeError, match="station geometry"):
        read_volume(spec, terrain=lambda x, y: np.zeros_like(x), settings=Settings())


def test_drilling_reader_accepts_remaining_explicitly_qualified_3d_geometry(tmp_path):
    import json

    from mining_pipeline.core.drilling.contracts import Settings
    from mining_pipeline.core.drilling.evidence import read_volume
    from tests.test_drilling_qualified_evidence import _literal_ip_source

    mesh, spec = _literal_ip_source(tmp_path)
    mesh.save(spec["path"])
    metadata = {
        **_metadata(),
        "scope": "IP_3D",
        "lines": [
            {
                "line_id": "T1",
                "stations": _stations().drop(columns="geometry").to_dict("records"),
                "station_geometry": {
                    "status": "ambiguous",
                    "mapped_ambiguous_readings_used": 0,
                    "mapped_ambiguous_readings_excluded": [2, 3],
                },
            }
        ],
    }
    metadata["model_support"] = electrical_model_support(metadata).fields()
    spec["metadata_path"].write_text(json.dumps(metadata))
    result = read_volume(spec, terrain=lambda x, y: np.zeros_like(x), settings=Settings())
    assert result.decision_eligible
    assert "withheld" in result.qualification["decision_basis"]
    assert result.values.tolist() == [100.0, 1.0, 1.0]


def test_drilling_reader_preserves_legacy_fit_only_metadata(tmp_path):
    from mining_pipeline.core.drilling.contracts import Settings
    from mining_pipeline.core.drilling.evidence import read_volume
    from tests.test_drilling_qualified_evidence import _literal_ip_source

    mesh, spec = _literal_ip_source(tmp_path)
    mesh.save(spec["path"])
    result = read_volume(spec, terrain=lambda x, y: np.zeros_like(x), settings=Settings())
    assert result.decision_eligible


@pytest.mark.parametrize("recorded", [{"fit_status": "FIT_TARGET_REACHED"}, "eligible", None, {}])
def test_drilling_reader_rejects_declared_but_invalid_ip_source_support(tmp_path, recorded):
    import json

    from mining_pipeline.core.drilling.contracts import Settings
    from mining_pipeline.core.drilling.evidence import UnsupportedVolumeError, read_volume
    from tests.test_drilling_qualified_evidence import _literal_ip_source

    mesh, spec = _literal_ip_source(tmp_path)
    mesh.save(spec["path"])
    metadata = json.loads(spec["metadata_path"].read_text())
    metadata["model_support"] = recorded
    spec["metadata_path"].write_text(json.dumps(metadata))
    spec["qualification"] = electrical_model_support(_metadata()).fields()
    with pytest.raises(UnsupportedVolumeError, match="source diagnostic model"):
        read_volume(spec, terrain=lambda x, y: np.zeros_like(x), settings=Settings())


def test_drilling_reader_cannot_promote_explicit_diagnostic_magnetic_source(tmp_path):
    import json

    from mining_pipeline.core.drilling.contracts import Settings
    from mining_pipeline.core.drilling.evidence import UnsupportedVolumeError, read_volume
    from tests.test_drilling_qualified_evidence import _literal_ip_source

    mesh, spec = _literal_ip_source(tmp_path)
    mesh.cell_data["susceptibility_si"] = [0.1, 0.01, 0.01]
    mesh.save(spec["path"])
    spec.update(family="magnetic", quantity="susceptibility_si")
    metadata = {
        "fit": {"scalar_normalized_rmse": 0.8},
        "model_support": {
            "fit_status": "FIT_TARGET_REACHED",
            "doi_state": "failed",
            "decision_use": "diagnostic_only",
            "decision_basis": "Source magnetic DOI failed.",
        },
    }
    spec["metadata_path"].write_text(json.dumps(metadata))
    spec["qualification"] = electrical_model_support(_metadata()).fields()
    with pytest.raises(UnsupportedVolumeError, match="Source magnetic DOI failed"):
        read_volume(spec, terrain=lambda x, y: np.zeros_like(x), settings=Settings())
