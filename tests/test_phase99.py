from __future__ import annotations

import re
import zipfile
from pathlib import Path, PurePosixPath

import geopandas as gpd
import pytest
from shapely.geometry import Point

from mining_pipeline.core.datasets.run_artifacts import RunOutputArtifact
from mining_pipeline.core.spatial import vector_io
from mining_pipeline.engine.publication import deliverables
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase99_deliverables import Phase99Deliverables
from mining_pipeline.products import qgis_project


@pytest.mark.parametrize(
    "archive_available", [True, False], ids=["verified-archive", "unavailable-archive"]
)
def test_phase99_packages_refreshed_previews_with_original_terrain(
    project, monkeypatch, archive_available
):
    from mining_pipeline.core.datasets.fingerprints import sha256_file
    from mining_pipeline.engine.publication import results_imagery
    from tests.test_results_imagery import RUN, _fixture, _image

    config, register, work = project
    monkeypatch.setenv("MINING_PIPELINE_QGIS_BIN", "")
    original = work / "original_view"
    _fixture(original)
    sources = {"L": _image(work / "preview.tif", resolution=0.5)}
    refreshed = results_imagery.prepare_refresh(
        original, work / "refresh", sources, target_epsg=32647
    )
    if not archive_available:
        (work / "refresh/new_files").rename(work / "temporarily_unavailable_archive")
    phase_dirs = _predecessor_products(work / "predecessors", epsg=config.target_epsg)
    phase_dirs["05"] = original / "05_drone_lidar"
    artifacts = _artifact_map(phase_dirs)
    config.paths.phase99_drone_results_source = refreshed
    ids = {phase: f"source-{phase}" for phase in phase_dirs}
    ids["05"] = RUN
    ctx = RunContext(
        config=config,
        register=register,
        run_id="preserved-drone-package",
        run_isolated=True,
        active_phase_id="99",
        source_phase_dirs=phase_dirs,
        source_phase_run_ids=ids,
        source_phase_output_artifacts=artifacts,
    )
    phase = Phase99Deliverables()
    phase.prepare(ctx)
    result = phase.run(ctx)
    assert not phase._unrebased_projects
    assert not phase._externally_linked_projects
    source_ortho = next(refreshed.rglob("*Orthomosaic_EPSG*.tif"))
    packaged_ortho = next(path for path in result.outputs if path.name == source_ortho.name)
    assert sha256_file(packaged_ortho) == sha256_file(source_ortho)
    assert sha256_file(packaged_ortho) != sha256_file(
        next(original.rglob("*Orthomosaic_EPSG*.tif"))
    )
    assert any(path.name == "Preserved_Drone_View_v01.json" for path in result.outputs)
    import pandas as pd

    inventory = next(path for path in result.outputs if "Final_File_Inventory" in path.name)
    assert "Preserved_Drone_View_v01.json" in set(pd.read_excel(inventory).file_name)
    metadata = next(path for path in result.outputs if "Final_Metadata_Register" in path.name)
    sheets = pd.read_excel(metadata, sheet_name=None)
    rows = sheets["metadata_register"]
    refresh_row = rows.loc[rows.file_name.eq(source_ortho.name)].iloc[0]
    dtm_row = rows.loc[rows.source_location.str.endswith("DTM.tif")].iloc[0]
    assert refresh_row.source_origin == "imagery-refresh"
    assert pd.isna(refresh_row.source_run_id)
    assert refresh_row.processor == (
        "verified imagery refresh archive"
        if archive_available
        else "verified imagery refresh view; archive bytes unavailable"
    )
    assert refresh_row.source_lineage_status == (
        "verified_refresh_archive" if archive_available else "verified_refresh_view"
    )
    assert refresh_row.source_archive_verification == refresh_row.source_lineage_status
    assert "/new_files/" in refresh_row.source_artifact_path
    assert refresh_row.source_archive_identity == "refresh"
    assert refresh_row.source_sha256 == sha256_file(source_ortho)
    assert dtm_row.source_origin == "pipeline-output"
    assert dtm_row.source_run_id == RUN
    assert dtm_row.source_lineage_id != refresh_row.source_lineage_id
    assert not rows.source_input.str.startswith("raw inputs ").any()
    archive_path = next(path for path in result.outputs if path.suffix == ".zip")
    with zipfile.ZipFile(archive_path) as archive:
        assert archive.testzip() is None
        assert any("Portable_0p50m" in member for member in archive.namelist())
        assert not any("Portable_0p10m" in member for member in archive.namelist())


def test_phase99_routes_phase04_geochemistry_rasters_as_gis_evidence():
    assert deliverables._collection_route(  # noqa: SLF001 - package routing contract
        "04", PurePosixPath("02_Geochemistry/Artsat_Au_PPM_Grid.tif")
    ) == ("02_GIS_GPKG_QGIS_QField", "phase GIS evidence")


def _predecessor_products(root: Path, *, epsg: int) -> dict[str, Path]:
    directories: dict[str, Path] = {}
    for number, phase_id in enumerate(
        ("01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11"),
        start=1,
    ):
        directory = root / phase_id
        product_dir = directory / ("01_Integrated_Evidence" if phase_id == "10" else "Products")
        product = product_dir / f"P{phase_id}_Evidence_v01.gpkg"
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"feature_id": [f"F{phase_id}"]},
            geometry=[Point(500000 + number, 5000000 + number)],
            crs=f"EPSG:{epsg}",
        )
        vector_io.write_layer(frame, product, layer=f"evidence_{phase_id}")
        directories[phase_id] = directory
    return directories


def _artifact_map(directories: dict[str, Path]) -> dict[str, tuple[RunOutputArtifact, ...]]:
    return {
        phase_id: tuple(
            RunOutputArtifact(
                path=f"phases/{phase_id}/{path.relative_to(directory).as_posix()}",
                sha256=deliverables.sha256_of(path),
                size_bytes=path.stat().st_size,
            )
            for path in sorted(directory.rglob("*"))
            if path.is_file()
        )
        for phase_id, directory in directories.items()
    }


def test_phase99_builds_self_contained_master_and_archive(project, monkeypatch):
    config, register, work = project
    monkeypatch.setenv("MINING_PIPELINE_QGIS_BIN", "")
    phase_dirs = _predecessor_products(work / "predecessors", epsg=config.target_epsg)
    ctx = RunContext(
        config=config,
        register=register,
        run_id="phase99-functional",
        run_isolated=True,
        active_phase_id="99",
        source_phase_dirs=phase_dirs,
        source_phase_run_ids={phase_id: f"source-{phase_id}" for phase_id in phase_dirs},
        source_phase_output_artifacts=_artifact_map(phase_dirs),
    )
    phase = Phase99Deliverables()
    phase.prepare(ctx)
    result = phase.run(ctx)
    report = phase.qaqc(ctx)
    decision = phase.gate(report, ctx)

    assert decision.can_advance
    phase_root = ctx.phase_dir("99")
    assert {path.resolve() for path in result.outputs} == {
        path.resolve() for path in phase_root.rglob("*") if path.is_file()
    }
    assert not phase._missing_phases
    assert phase._master_layer_count == 11
    assert phase._master_gpkg is not None
    assert len(vector_io.list_gpkg_layers(phase._master_gpkg)) == 11

    master_project = next(path for path in result.outputs if path.suffix == ".qgz")
    layers = qgis_project.read_qgz_layers(master_project)
    assert len(layers) == 11
    assert len({layer["group"] for layer in layers}) == 11
    for layer in layers:
        datasource = Path(layer["datasource"].partition("|")[0])
        assert (master_project.parent / datasource).resolve().is_file()

    checksum = next(path for path in result.outputs if "Checksum_SHA256" in path.name)
    hashes = [line.split()[0] for line in checksum.read_text(encoding="utf-8").splitlines()[2:]]
    assert hashes and all(re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes)

    archive_path = next(path for path in result.outputs if path.suffix == ".zip")
    with zipfile.ZipFile(archive_path) as archive:
        assert archive.testzip() is None
        members = archive.namelist()
    assert len([name for name in members if name.endswith(".gpkg")]) >= 13
    assert any("Final_QAQC_Log" in name for name in members)
    assert any("Final_Exploration_Master" in name and name.endswith(".qgz") for name in members)

    phase_qaqc = report.write_xlsx(phase_root / f"{config.register_prefix}_Phase99_QAQC_Log.xlsx")
    phase.finalize_after_qaqc(ctx, report, phase_qaqc)

    import pandas as pd

    inventory_path = next(path for path in result.outputs if "File_Inventory" in path.name)
    inventory = pd.read_excel(inventory_path, sheet_name="file_inventory")
    listed = {
        (Path(str(row.folder_path)) / str(row.file_name)).as_posix()
        for row in inventory.itertuples()
    }
    actual = {
        path.relative_to(phase_root).as_posix() for path in phase_root.rglob("*") if path.is_file()
    }
    assert listed == actual
    checksum_entries = {
        line.split("  ", 2)[2]
        for line in checksum.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    }
    assert phase_qaqc.relative_to(phase_root).as_posix() in checksum_entries
    with zipfile.ZipFile(archive_path) as archive:
        assert phase_qaqc.relative_to(phase_root).as_posix() in archive.namelist()

    metadata_path = next(path for path in result.outputs if "Metadata_Register" in path.name)
    metadata = pd.read_excel(metadata_path, sheet_name="metadata_register")
    for phase_id in (10, 11):
        lineage = metadata.loc[metadata["processing_phase"] == phase_id, "source_input"]
        assert len(lineage) and lineage.str.contains("unavailable").all()
    controls = metadata.loc[metadata["processing_phase"] == 99, "source_input"]
    assert len(controls) and controls.eq("derived package control from sealed phase products").all()


def test_phase99_blocks_a_qgis_project_with_an_uncollected_datasource(project, monkeypatch):
    import os

    config, register, work = project
    monkeypatch.setenv("MINING_PIPELINE_QGIS_BIN", "")
    phase_dirs = _predecessor_products(work / "predecessors", epsg=config.target_epsg)
    external = work / "not-packaged" / "external.gpkg"
    vector_io.write_layer(
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"feature_id": ["external"]},
            geometry=[Point(500000, 5000000)],
            crs=f"EPSG:{config.target_epsg}",
        ),
        external,
        layer="external",
    )
    project_path = phase_dirs["10"] / "00_QGIS_Master" / "External_Link_v01.qgz"
    qgis_project.write_layered_qgz(
        project_path,
        epsg=config.target_epsg,
        title="External link",
        layers=[
            qgis_project.QgzLayer(
                "External",
                os.path.relpath(external, project_path.parent).replace("\\", "/")
                + "|layername=external",
                "Point",
            )
        ],
    )
    ctx = RunContext(
        config=config,
        register=register,
        run_id="phase99-external-link",
        run_isolated=True,
        active_phase_id="99",
        source_phase_dirs=phase_dirs,
        source_phase_run_ids={phase_id: f"source-{phase_id}" for phase_id in phase_dirs},
        source_phase_output_artifacts=_artifact_map(phase_dirs),
    )
    phase = Phase99Deliverables()
    phase.prepare(ctx)
    phase.run(ctx)

    report = phase.qaqc(ctx)
    decision = phase.gate(report, ctx)

    assert not decision.can_advance
    corrupt = next(item for item in report.items if item.item == "Corrupt file check")
    assert corrupt.decision.value == "Fail"
    assert "External_Link_v01.qgz" in corrupt.note


def test_phase99_accepts_named_absence_of_conditional_predecessors(project, monkeypatch):
    config, register, work = project
    monkeypatch.setenv("MINING_PIPELINE_QGIS_BIN", "")
    all_dirs = _predecessor_products(work / "predecessors", epsg=config.target_epsg)
    phase_dirs = {phase_id: all_dirs[phase_id] for phase_id in ("10", "11")}
    ctx = RunContext(
        config=config,
        register=register,
        run_id="phase99-conditional-absences",
        run_isolated=True,
        active_phase_id="99",
        source_phase_dirs=phase_dirs,
        source_phase_run_ids={phase_id: f"source-{phase_id}" for phase_id in phase_dirs},
        source_phase_output_artifacts=_artifact_map(phase_dirs),
    )
    phase = Phase99Deliverables()
    phase.prepare(ctx)
    phase.run(ctx)

    report = phase.qaqc(ctx)
    decision = phase.gate(report, ctx)
    completeness = next(item for item in report.items if item.item == "Final package completeness")

    assert decision.can_advance
    assert set(phase._missing_phases) == {
        "01",
        "02",
        "03",
        "04",
        "05",
        "06",
        "07",
        "08",
        "09",
    }
    assert completeness.decision.value == "Pass"
    assert "named conditional absence" in completeness.note
