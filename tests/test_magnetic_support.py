import json
from types import SimpleNamespace
from typing import Any

import geopandas
import pytest
from shapely.geometry import Point, box

from mining_pipeline.core.interpretation import processed_geophysics
from mining_pipeline.core.magnetics import acquisition
from mining_pipeline.core.magnetics.contracts import MagneticCampaignError
from mining_pipeline.core.magnetics.processing import add_phase10_qaqc
from mining_pipeline.core.magnetics.support import CampaignSupport, load_campaign_support
from mining_pipeline.core.qaqc import Decision, QAQCReport
from mining_pipeline.engine.workflows import magnetics as magnetic_processing

gpd: Any = geopandas


def campaign(tmp_path):
    source = tmp_path / "campaign"
    source.mkdir()
    frame = gpd.GeoDataFrame(
        {"levelled_nt": [20.0, 30.0]}, geometry=[Point(1, 1), Point(2, 2)], crs=32646
    )
    frame.to_file(source / "Test_Campaign_Data.gpkg", layer="magnetic_observations_10hz")
    document = {
        "metrics": {"observations_10hz": 2, "production_lines": 1},
        "stage": "INVERSION_READY",
        "status": "PROVISIONAL_NON_SCORING",
        "data_gaps": ["No validated platform compensation"],
    }
    (source / "Test_Campaign_Manifest.json").write_text(json.dumps(document))
    (source / "Test_Merged_residual_tmi.tif").write_bytes(b"copied without raster transformation")
    boundary = gpd.GeoDataFrame(geometry=[box(0, 0, 3, 3)], crs=32646)
    return source, boundary


def _attach(tmp_path, config, boundary):
    outputs, sources, notes, gaps = [], [], [], []
    result = magnetic_processing.attach_configured_phase10_magnetics(
        SimpleNamespace(config=config),
        tmp_path / "phase10",
        boundary,
        SimpleNamespace(outputs=outputs),
        sources,
        notes,
        gaps,
    )
    return result, outputs, sources, notes, gaps


def _never_converted(monkeypatch):
    def fail(*_args, **_kwargs):
        pytest.fail("Phase 10 must not convert or process native acquisitions")

    monkeypatch.setattr(acquisition, "build_export_cache", fail)
    monkeypatch.setattr(magnetic_processing, "process_campaign", fail)


def test_completed_campaign_reused_without_reprocessing_raw_flights(tmp_path, monkeypatch):
    source, boundary = campaign(tmp_path)
    config = SimpleNamespace(
        phase11_magnetic_deliverables_root=source,
        phase10_magnetic_root=None,
        target_epsg=32646,
    )
    _never_converted(monkeypatch)
    monkeypatch.setattr(
        processed_geophysics,
        "build_tmi_support",
        lambda *_a, **_kw: pytest.fail("a completed campaign takes precedence"),
    )
    result, outputs, sources, notes, gaps = _attach(tmp_path, config, boundary)
    assert isinstance(result, CampaignSupport)
    assert result.observation_count == 2
    assert all(path.is_file() for path in outputs)
    assert len(sources) == 3
    assert "INVERSION_READY" in notes[0]
    assert gaps == ["No validated platform compensation"]


def test_native_only_source_is_a_stated_gap_and_never_processed(tmp_path, monkeypatch):
    native = tmp_path / "native"
    native.mkdir()
    (native / "SRVY0-ACQU1.magdata").write_bytes(b"native sensor file")
    _never_converted(monkeypatch)
    config = SimpleNamespace(
        phase11_magnetic_deliverables_root=None,
        phase10_magnetic_root=native,
        phase11_magnetic_roots=(native,),
        target_epsg=32646,
        data_prefix="Test",
        register_prefix="Test",
    )
    boundary = gpd.GeoDataFrame(geometry=[box(0, 0, 3, 3)], crs=32646)
    result, outputs, sources, notes, gaps = _attach(tmp_path, config, boundary)
    assert result is None
    assert outputs == sources == notes == []
    assert len(gaps) == 1
    assert "no delivered TMI export" in gaps[0]
    assert "paths.phase11_magnetic_deliverables" in gaps[0]


@pytest.mark.parametrize("acquired", [True, False])
def test_unconfigured_phase10_states_a_gap_only_when_magnetics_were_acquired(tmp_path, acquired):
    config = SimpleNamespace(
        phase11_magnetic_deliverables_root=None,
        phase10_magnetic_root=None,
        phase11_magnetic_roots=(tmp_path / "native",) if acquired else (),
    )
    result, outputs, _sources, _notes, gaps = _attach(tmp_path, config, None)
    assert result is None
    assert outputs == []
    if acquired:
        assert len(gaps) == 1
        assert "paths.phase11_magnetic_source" in gaps[0]
        assert "paths.phase11_magnetic_deliverables" in gaps[0]
    else:
        assert gaps == []


def test_configured_source_without_support_is_pending_in_qaqc(tmp_path):
    report = QAQCReport("10", "Integrated interpretation")
    add_phase10_qaqc(report, tmp_path, None)
    (item,) = report.items
    assert item.item == "Magnetic support unavailable"
    assert item.decision is Decision.PENDING
    assert item.note.startswith("DATA GAP")
    unconfigured = QAQCReport("10", "Integrated interpretation")
    add_phase10_qaqc(unconfigured, None, None)
    assert unconfigured.items == []


def test_campaign_count_mismatch_fails_before_copy(tmp_path):
    source, boundary = campaign(tmp_path)
    manifest = source / "Test_Campaign_Manifest.json"
    document = json.loads(manifest.read_text())
    document["metrics"]["observations_10hz"] = 3
    manifest.write_text(json.dumps(document))
    with pytest.raises(MagneticCampaignError, match="disagree"):
        load_campaign_support(source, tmp_path / "out", target_epsg=32646, boundary=boundary)
    assert not (tmp_path / "out").exists()


def test_campaign_from_another_licence_is_rejected(tmp_path):
    source, _ = campaign(tmp_path)
    boundary = gpd.GeoDataFrame(geometry=[box(10, 10, 20, 20)], crs=32646)
    with pytest.raises(MagneticCampaignError, match="no observations"):
        load_campaign_support(source, tmp_path / "out", target_epsg=32646, boundary=boundary)
