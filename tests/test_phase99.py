from __future__ import annotations

import re
import zipfile
from pathlib import Path

import geopandas as gpd
from shapely.geometry import Point

from mining_pipeline.core import qgis_project, vector_io
from mining_pipeline.phases.base import RunContext
from mining_pipeline.phases.phase99_deliverables import Phase99Deliverables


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
