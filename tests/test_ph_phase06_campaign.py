"""Phase 06 screens pXRF only through a configured campaign, and says so when there is none."""

from __future__ import annotations

import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import geopandas as gpd
import pytest
from shapely.geometry import LineString, Point

from mining_pipeline.core.qaqc import Decision
from mining_pipeline.phases.phase06_recon_pxrf import (
    PXRF_CAMPAIGN_GAP,
    Phase06DataError,
    Phase06ReconPXRF,
    pxrf_campaign_inputs,
)

EPSG = 32647


def _capture_set(root: Path) -> Path:
    """One QField-shaped archive holding an observation and a walked track."""

    root.mkdir()
    work = root.parent / "_build"
    work.mkdir()
    package = work / "BH_field.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"observation_id": ["A1"], "rock_type": ["granite"]},
        geometry=[Point(500000, 5100000)],
        crs=f"EPSG:{EPSG}",
    ).to_file(package, layer="observation", driver="GPKG")
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["walk"]},
        geometry=[LineString([(500000, 5100000), (500100, 5100050)])],
        crs=f"EPSG:{EPSG}",
    ).to_file(package, layer="track", driver="GPKG")
    with zipfile.ZipFile(root / "20260610_11AZ.zip", "w") as bundle:
        bundle.write(package, arcname="20260610_11AZ/BH_field.gpkg")
    return root


def _context(tmp_path: Path, *, capture_root: Path | None, campaign: Path | None = None):
    config = SimpleNamespace(
        paths=SimpleNamespace(phase06_pxrf_campaign=campaign, phase06_pxrf_input_root=tmp_path),
        _resolve=lambda value: value,
        target_epsg=EPSG,
        phase06_capture_root=capture_root,
        data_prefix="TEST",
        register_prefix="TEST",
        project=SimpleNamespace(name="Test"),
    )
    root = tmp_path / "phase06"
    return cast(
        Any,
        SimpleNamespace(
            config=config,
            dry_run=False,
            phase_dir=lambda _phase_id: root,
            run_id="test",
            data_name=lambda description, *, ext, crs_or_param=None: (
                f"TEST_{description}_{crs_or_param}.{ext}"
            ),
        ),
    )


def _item(report, name):
    return next(item for item in report.items if item.item == name)


def test_an_area_without_a_campaign_specification_reports_pxrf_as_a_data_gap(tmp_path):
    ctx = _context(tmp_path, capture_root=_capture_set(tmp_path / "captures"))
    phase = Phase06ReconPXRF()

    result = phase.run(ctx)
    report = phase.qaqc(ctx)
    phase.apply_product_contract(report, ctx)

    root = ctx.phase_dir("06")
    assert not (root / "03_pXRF_VantaM_Primary").exists()
    assert result.facts["data_gaps"] == [PXRF_CAMPAIGN_GAP]
    assert PXRF_CAMPAIGN_GAP in cast(list, result.facts["limitations"])
    item = _item(report, "pXRF readings ingested")
    assert item.decision is Decision.PENDING
    assert item.note.startswith(f"DATA GAP: {PXRF_CAMPAIGN_GAP}")
    # The field half of the phase is still delivered, and the absent pXRF products are a stated
    # gap rather than missing required files.
    assert _item(report, "Field observations ingested").decision is Decision.PASS
    labels = {requirement.label for requirement in phase.required_products}
    assert not labels & {"pXRF screening register", "pXRF screening points"}
    assert not report.has_failures
    assert any(path.suffix == ".qgz" for path in result.outputs)


def test_no_capture_set_and_no_campaign_is_a_phase_error(tmp_path):
    with pytest.raises(Phase06DataError, match="pXRF campaign specification"):
        Phase06ReconPXRF().run(_context(tmp_path, capture_root=None))


def test_a_configured_campaign_that_cannot_be_processed_is_recorded_and_stops(tmp_path):
    campaign = tmp_path / "campaign.json"
    campaign.write_text(
        '{"schema_version": 1, "name": "Broken", "epsg": 32647, "populations": [{"id": "a", '
        '"name": "A", "sources": [{"id": "main", "path": "missing.xlsx"}]}]}',
        encoding="utf-8",
    )
    ctx = _context(tmp_path, capture_root=_capture_set(tmp_path / "captures"), campaign=campaign)
    phase = Phase06ReconPXRF()

    with pytest.raises(Phase06DataError, match="configured pXRF campaign failed"):
        phase.run(ctx)

    failures = phase.ingest_failures()
    assert [failure.input_kind for failure in failures] == ["pxrf_campaign"]
    assert failures[0].source == campaign


def test_campaign_inputs_name_the_specification_and_every_declared_table(tmp_path):
    campaign = tmp_path / "campaign.json"
    campaign.write_text(
        '{"schema_version": 1, "name": "Two", "epsg": 32647, "populations": [{"id": "a", '
        '"name": "A", "sources": [{"id": "main", "path": "main.xlsx"}, {"id": "qa", "path": '
        '"qa.xlsx", "role": "qa"}], "control_register": {"path": "controls.csv"}}], '
        '"certificates": {"path": "certificates.csv"}}',
        encoding="utf-8",
    )
    config = _context(tmp_path, capture_root=None, campaign=campaign).config

    names = [path.name for path in pxrf_campaign_inputs(config)]

    assert sorted(names) == [
        "campaign.json",
        "certificates.csv",
        "controls.csv",
        "main.xlsx",
        "qa.xlsx",
    ]
    assert pxrf_campaign_inputs(_context(tmp_path, capture_root=None).config) == []
