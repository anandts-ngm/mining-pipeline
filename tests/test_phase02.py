"""Phase 02 (Remote Sensing Preprocessing) tests against synthetic fixtures.

Phase 02 clips to Phase 01's AOIs (5 km / 1 km buffers), so the
real-run test runs Phase 00 (working copies) and Phase 01 (buffers + boundary) first.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import rasterio

from mining_pipeline.core.datasets import paths
from mining_pipeline.core.gates import GateStatus
from mining_pipeline.core.remote_sensing.aster_readiness import (
    AsterReadinessStatus,
    load_aster_readiness_record,
)
from mining_pipeline.core.spatial import raster_writers
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase00_archive import Phase00Archive
from mining_pipeline.phases.phase01_data_audit import Phase01DataAudit
from mining_pipeline.phases.phase02_remote_sensing import Phase02RemoteSensing
from tests.helpers.rasters import write_raster as _write_test_raster


def _ctx(config, register, *, dry_run=False):
    return RunContext(config=config, register=register, run_id="test02", dry_run=dry_run)


def test_phase02_real_run(raw_archive, monkeypatch):
    monkeypatch.setenv("MINING_PIPELINE_GDAL_BIN", "")
    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)  # materialise working copies
    p1 = Phase01DataAudit()
    p1.prepare(ctx)
    p1.run(ctx)  # produce the buffer + licence-boundary AOIs Phase 02 clips to

    phase = Phase02RemoteSensing()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "ok"

    pdir = paths.phase_dir(config.output_root, "02")

    # DEM terrain derivatives (multi-azimuth hillshade, slope, aspect, TRI, curvature, flow)
    deriv_dir = pdir / "04_Terrain" / "04_Terrain_Derivatives"
    names = " ".join(p.name for p in deriv_dir.glob("*.tif"))
    for kind in (
        "Hillshade_Az315",
        "Hillshade_Az045",
        "SlopeDeg",
        "Aspect",
        "TerrainRuggedness",
        "ProfileCurvature",
        "PlanCurvature",
        "FlowAccumulation",
    ):
        assert kind in names, f"missing {kind} derivative"

    # every produced raster is a valid COG
    assert phase._outputs, "no COG outputs produced"
    for p in phase._outputs:
        assert raster_writers.is_cog(p), f"{p.name} is not a valid COG"

    # NumObservations (#10) clip margins must be tagged nodata, not left as a valid 0 count
    num_obs = list(deriv_dir.glob("*NumObservations*.tif"))
    if num_obs:
        with rasterio.open(num_obs[0]) as ds:
            assert ds.nodata == 255, f"{num_obs[0].name} missing nodata=255"

    # Scientific processing log and terrain index carry the common qualifications.
    assert (
        pdir / "06_RemoteSensing_QAQC" / f"{config.register_prefix}_RemoteSensing_QAQC_Log.xlsx"
    ).exists()
    assert not list(pdir.rglob("*.docx"))
    assert list(
        (pdir / "04_Terrain" / "04_Terrain_Derivatives").glob("*Terrain_Derivatives_Index*.xlsx")
    )
    limitations = cast(list[str], result.facts["limitations"])
    assert limitations[:2] == [
        "Support evidence only",
        "Not ore proof; requires field/lab validation",
    ]
    assert not list(pdir.rglob("*.md"))

    # Registered KOMPSAT imagery has no adapter any more; it is reported, never silently dropped.
    assert not (pdir / "03_KOMPSAT2_ILWIS368_QGIS").exists()
    retired = cast(list[dict[str, object]], result.facts["unsupported_inputs"])
    assert sorted(cast(int, item["no"]) for item in retired) == [*range(11, 23), 24, 28, 32, 36, 40]
    assert all(
        item["reason"] == "KOMPSAT adapter retired; registered imagery not processed"
        for item in retired
        if cast(int, item["no"]) >= 24
    )
    assert all(
        "PALSAR excluded" in str(item["reason"]) for item in retired if cast(int, item["no"]) < 24
    )
    assert any("KOMPSAT adapter retired" in item for item in limitations[2:])

    # Unavailable sensor workflows retain source-specific qualifications.
    decisions = {r["no"]: r["decision"] for r in phase._rows}
    assert decisions[73] == "Unavailable"
    assert decisions[24] == "Unsupported"
    # support-evidence flag stamped on every row
    assert all(r["validation_status"] == "Support evidence only" for r in phase._rows)

    report = phase.qaqc(ctx)
    unsupported = next(item for item in report.items if "without a supported adapter" in item.item)
    assert unsupported.decision.value == "N/A"
    assert "KOMPSAT adapter retired" in unsupported.note
    assert "MSC_111127030410_28454_08621344PN00_1G.tif" in unsupported.note
    decision = phase.gate(report, ctx)
    anomaly = next(item for item in report.items if "Spectral anomaly acquisition" in item.item)
    assert anomaly.decision.value == "Pending"
    assert "no qualified candidate acquisition" in anomaly.note
    assert decision.status is GateStatus.GO
    assert decision.provisional
    support = cast(dict[str, object], result.facts["spectral_anomaly_support"])
    assert support["candidate_count"] is None


def test_phase02_unavailable_aster_keeps_supported_terrain_qualified(raw_archive, monkeypatch):
    """Missing optional HDF4 support cannot turn valid terrain into a scientific failure."""
    monkeypatch.setenv("MINING_PIPELINE_GDAL_BIN", "")
    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    p1 = Phase01DataAudit()
    p1.prepare(ctx)
    p1.run(ctx)

    phase = Phase02RemoteSensing()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "ok"
    row = next(r for r in phase._rows if r["no"] == 73)
    assert row["decision"] == "Unavailable"
    assert "No HDF4-capable GDAL" in str(row["note"])
    assert not phase._aster_processed
    readiness_path = (
        paths.phase_dir(config.output_root, "02")
        / "02_ASTER_Workflow_v5"
        / "06_QAQC"
        / f"{config.register_prefix}_ASTER_HDF_Readiness_Record.json"
    )
    readiness = load_aster_readiness_record(readiness_path)
    assert readiness.status is AsterReadinessStatus.UNAVAILABLE
    assert readiness.source_input_no == 73
    assert readiness.source.sha256
    assert phase._aster_readiness_path == readiness_path

    report = phase.qaqc(ctx)
    aster_item = next(i for i in report.items if "ASTER calibrated spectral" in i.item)
    assert aster_item.decision.value == "N/A"
    readiness_item = next(i for i in report.items if "ASTER exact-source" in i.item)
    assert readiness_item.decision.value == "Pass"
    assert "unavailable" in readiness_item.note
    decision = phase.gate(report, ctx)
    assert decision.status is GateStatus.GO
    assert decision.provisional
    assert phase._outputs and all(path.is_file() for path in phase._outputs)


def test_phase02_corrupt_selected_raster_still_blocks_supported_independent_outputs(raw_archive):
    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    Phase01DataAudit().run(ctx)
    selected = ctx.record_by_no(9)
    ctx.phase00_input_path(selected).write_bytes(b"corrupt registered elevation raster")
    phase = Phase02RemoteSensing()
    phase.prepare(ctx)
    phase.run(ctx)

    report = phase.qaqc(ctx)
    assert phase._outputs, "Supported independent rasters should still be computed."
    assert phase._failed > 0
    assert phase.gate(report, ctx).status is GateStatus.BLOCKED
    assert any(row["no"] == 9 and row["decision"] == "Fail" for row in phase._rows)


def test_phase02_sentinel_clip_margins_flagged_nodata(raw_archive):
    """#74/#77 Sentinel composites have no source nodata; the 1 km clip must flag margins
    with a nodata value (not leave them as valid 0.0). Regression for the v0.3.1 fix."""
    import numpy as np
    from rasterio.transform import from_origin

    config, register, _raw = raw_archive
    ctx = _ctx(config, register)
    Phase00Archive().run(ctx)
    p1 = Phase01DataAudit()
    p1.prepare(ctx)
    p1.run(ctx)

    # overwrite the #74/#77 working copies with float32 rasters that declare NO nodata
    for no in (74, 77):
        rec = ctx.record_by_no(no)
        wc = paths.phase_dir(config.output_root, "00") / rec.evidence_group / rec.filename
        wc.parent.mkdir(parents=True, exist_ok=True)
        profile = {
            "driver": "GTiff",
            "height": 24,
            "width": 24,
            "count": 1,
            "dtype": "float32",
            "crs": "EPSG:4326",
            "transform": from_origin(96.35, 45.65, 0.01, 0.01),
        }
        with rasterio.open(wc, "w", **profile) as ds:
            ds.write(np.zeros((24, 24), dtype="float32"), 1)

    phase = Phase02RemoteSensing()
    phase.prepare(ctx)
    phase.run(ctx)

    out_by_no = {r["no"]: r.get("output", "") for r in phase._rows}
    for no in (74, 77):
        row = next(item for item in phase._rows if item["no"] == no)
        assert row["clip_buffer"] == "1km"
        matches = [p for p in phase._outputs if p.name == out_by_no.get(no)]
        assert matches, f"no export produced for Sentinel #{no}"
        with rasterio.open(matches[0]) as ds:
            assert ds.nodata == -9999.0, f"Sentinel #{no} clip margin not flagged nodata"


def test_phase02_qaqc_rows_use_configured_target_crs(project):
    config, register, _tmp = project
    configured = config.model_copy(deep=True)
    configured.crs.target_epsg = 32648
    ctx = _ctx(configured, register)
    phase = Phase02RemoteSensing()

    row = phase._base_row(
        ctx,
        register[0],
        action="test",
        clip_label="test",
        compress="test",
    )

    assert row["output_crs"] == "EPSG:32648"


def test_phase02_dry_run_has_no_derived_or_blank_products(project):
    config, register, _tmp = project
    ctx = _ctx(config, register, dry_run=True)
    phase = Phase02RemoteSensing()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert result.status == "dry-run"
    assert result.outputs == []
    assert not any(path.is_file() for path in ctx.phase_dir("02").rglob("*"))


def test_raster_routing_follows_the_declared_role_not_another_area_numbering():
    """``file_type`` says "raster" for a DEM, a hillshade, a composite and a basemap alike.

    Phase 02 told them apart with sets of input numbers describing Buduunkhad's register, so a
    second area whose numbering overlapped inherited another licence's routing and its per-band
    tuning by coincidence - two Sentinel rasters were filed under the Google basemap folder. The
    register now states the role; the legacy sets remain only where those numbers are that
    register's.
    """

    from mining_pipeline.config import load_register
    from mining_pipeline.phases.phase02_remote_sensing import (
        _ASTER_HDF,
        _BASEMAP_CLIP,
        _BASEMAP_NOCLIP,
        _DEM_ELEV,
        _DEM_SUPPORT,
        _KOMPSAT_BANDS,
        _RETIRED_KOMPSAT_ROLE,
        _RETIRED_PALSAR_ROLE,
        _SENTINEL,
        _processing_role,
    )

    legacy = {
        "dem-elevation": _DEM_ELEV,
        "dem-support": _DEM_SUPPORT,
        "sentinel-composite": _SENTINEL,
        "basemap-full": _BASEMAP_NOCLIP,
        "basemap-clip": _BASEMAP_CLIP,
        "aster-granule": _ASTER_HDF,
        # Still recognised so the retired imagery is reported as unsupported, not ignored.
        _RETIRED_KOMPSAT_ROLE: _KOMPSAT_BANDS,
    }

    for record in load_register(Path("config/input_register.csv")):
        expected = next((name for name, nums in legacy.items() if record.no in nums), "")
        if "palsar" in record.filename.casefold():
            expected = _RETIRED_PALSAR_ROLE
        assert _processing_role(record, legacy_numbering=True) == expected, record.filename

    # An area binding by its own register gets no role from a colliding number.
    class _Rec:
        no = 74  # Buduunkhad's Sentinel composite
        processing_role = ""

    assert _processing_role(_Rec(), legacy_numbering=True) == "sentinel-composite"
    assert _processing_role(_Rec(), legacy_numbering=False) == ""

    # A declared role always wins, whatever the number happens to be.
    class _Declared:
        no = 74
        processing_role = "received-alteration"

    assert _processing_role(_Declared(), legacy_numbering=True) == "received-alteration"


def test_register_loader_carries_the_declared_processing_role(tmp_path):
    """A role the register states must survive being loaded, or it routes nothing.

    The column was added to both registers and Phase 02 reads ``rec.processing_role``, but the CSV
    loader never populated it - so every record arrived blank. Buduunkhad hid this because it binds
    by pinned numbering and falls back to the legacy number sets; Sant, binding by primary_phase,
    has no fallback and reprojected zero rasters while its gate still reported go.
    """

    from mining_pipeline.config import load_register

    path = tmp_path / "register.csv"
    path.write_text(
        "no,evidence_group,filename,file_type,primary_phase,methodology_action,"
        "is_sidecar,parent_file,processing_role\n"
        "1,02_Topography,dem.tif,raster,02,Clip,false,,dem-elevation\n"
        "2,06_Remote_Sensing,composite.tif,raster,02,Clip,false,,\n",
        encoding="utf-8",
    )

    records = load_register(path)

    assert records[0].processing_role == "dem-elevation"
    # A blank column stays blank rather than becoming a guess; that is what hands routing back to
    # the legacy numbering for an area that still relies on it.
    assert records[1].processing_role == ""


def test_artsat_routes_every_registered_phase02_raster():
    from mining_pipeline.config import load_register

    records = [
        record
        for record in load_register(Path("config/artsat_register.csv"))
        if record.primary_phase == "02" and record.file_type == "raster"
    ]

    assert len(records) == 10
    assert all(record.processing_role for record in records)
    assert {record.processing_role for record in records} == {
        "retired-palsar",
        "remote-sensing-composite",
        "sentinel-composite",
        "sentinel-lithology",
    }


def test_producing_no_raster_fails_the_gate_when_the_register_offered_some():
    """Nothing failing is not the same as everything succeeding.

    The item read the failure count alone, so a phase that routed no raster at all passed it. Sant
    reprojected zero rasters across several runs - its processing_role column was never parsed -
    and every run gated go while the note printed three honest zeros. What tells a real zero from
    a broken one is whether the register offered any raster to begin with.
    """

    from mining_pipeline.core.gates import GateStatus, evaluate_gate
    from mining_pipeline.core.qaqc import Decision, new_report

    def item(candidates: int, reprojected: int):
        produced_nothing = candidates > 0 and reprojected == 0
        report = new_report("02", "Remote Sensing Preprocessing")
        report.add(
            "Rasters reprojected/clipped",
            "recorded",
            decision=(
                Decision.FAIL
                if produced_nothing
                else (Decision.NA if candidates == 0 else Decision.PASS)
            ),
            note="",
        )
        return evaluate_gate(report, condition="x")

    # The case that hid two real defects.
    assert item(candidates=21, reprojected=0).status is GateStatus.BLOCKED
    # A register that routes no raster here is a legitimate zero, not a failure.
    assert item(candidates=0, reprojected=0).status is GateStatus.GO
    assert item(candidates=21, reprojected=21).status is GateStatus.GO


def test_plain_remote_sensing_project_preserves_crs_terrain_and_portable_sources(tmp_path):
    import zipfile
    from xml.etree import ElementTree

    import geopandas as gpd
    import numpy as np
    from rasterio.transform import from_origin
    from shapely.geometry import box

    from mining_pipeline.products.remote_sensing_project import write_geology_project

    inputs = tmp_path / "derived"
    inputs.mkdir()
    terrain = inputs / "Artsat_DEM_Clip5km.tif"
    _write_test_raster(
        terrain,
        width=4,
        height=4,
        count=1,
        dtype="float32",
        crs="EPSG:32646",
        transform=from_origin(500000, 5100040, 10, 10),
        values=np.arange(16, dtype="float32").reshape(4, 4) + 1200,
        indexes=1,
        units="m",
    )
    boundary = inputs / "LicenseBoundary.gpkg"
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"licence": ["Artsat"]}, geometry=[box(500000, 5100000, 500040, 5100040)], crs=32646
    ).to_file(boundary, layer="license_boundary")
    project = tmp_path / "view" / "Artsat.qgz"

    write_geology_project(
        project,
        raster_paths=[terrain],
        vector_paths=[],
        boundary=boundary,
        terrain_path=terrain,
        epsg=32646,
        data_prefix="Artsat",
        project_name="Artsat",
    )

    with zipfile.ZipFile(project) as archive:
        document = ElementTree.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )
    assert document.findtext("projectCrs/spatialrefsys/authid") == "EPSG:32646"
    layers = document.findall("projectlayers/maplayer")
    assert {layer.findtext("layername") for layer in layers} == {"License Boundary", "DEM_Clip5km"}
    for layer in layers:
        datasource = layer.findtext("datasource")
        assert datasource is not None
        source = datasource.split("|", 1)[0]
        assert not Path(source).is_absolute()
        assert (project.parent / source).resolve() in {terrain.resolve(), boundary.resolve()}
    terrain_layer = next(layer for layer in layers if layer.findtext("layername") == "DEM_Clip5km")
    terrain_reference = document.find("mapViewDocks3D/view/qgis3d/terrain")
    assert terrain_reference is not None
    assert terrain_reference.get("layer") == terrain_layer.findtext("id")
