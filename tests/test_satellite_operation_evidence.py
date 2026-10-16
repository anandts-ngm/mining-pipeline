"""Native screening survives sealing and portable export."""

from __future__ import annotations

import json
import shutil

import numpy as np
import pytest
from rasterio.transform import from_origin

from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.remote_sensing.evidence_products import load_support
from mining_pipeline.engine.publication.deliverables import export_run, verify_delivery
from mining_pipeline.engine.storage.run_manifest import load_run_manifest
from mining_pipeline.engine.storage.run_storage import RunLayout
from mining_pipeline.pipeline import run_pipeline
from tests.helpers.rasters import write_raster
from tests.helpers.satellite import screening_rule


def _native_operation(config, work):
    source = work / "provider"
    transform = from_origin(314000, 5096000, 90, 90)
    for number in range(10, 15):
        write_raster(
            source / f"AST_05_00408032025022445_SRE_TIR_B{number}.tif",
            np.array([[950, 850], [980, 800]], dtype="uint16"),
            crs=config.target_epsg,
            transform=transform,
        )
    for suffix in ("QA_DataPlane", "QA_DataPlane2"):
        write_raster(
            source / f"AST_05_00408032025022445_SRE_TIR_{suffix}.tif",
            np.zeros((2, 2), dtype="uint32"),
            crs=config.target_epsg,
            transform=transform,
        )
    native = work / "native_satellite.json"
    native.write_text(
        json.dumps(
            {
                "epsg": config.target_epsg,
                "scenes": [
                    {
                        "id": "archived_aster",
                        "sensor": "ASTER",
                        "product": "AST05",
                        "version": "004",
                        "acquisition_time": "2025-08-03T02:24:45Z",
                        "source": str(source),
                    }
                ],
                "screening": [
                    screening_rule(
                        product_name="emissivity_10",
                        threshold=0.9,
                        basis="Synthetic native AST05 threshold exercises registration only; no mineral assignment",
                    )
                ],
            }
        ),
        encoding="utf8",
    )
    invocation = work / "satellite_operation.json"
    invocation.write_text(json.dumps({"source_spec": str(native)}), encoding="utf8")
    return source, invocation


def test_native_satellite_screening_seals_support_and_exports(
    project,
):
    config, register, work = project
    source, invocation = _native_operation(config, work)
    source_hashes = {path: sha256_file(path) for path in source.glob("*.tif")}
    result = run_pipeline(
        config,
        register,
        workflow="remote-sensing.process",
        spec=invocation,
        run_id="screened-satellite",
    )
    assert not result.error, result.error
    layout = RunLayout(config.runs_root, result.run_id)
    manifest = load_run_manifest(layout)
    phase = next(item for item in manifest.phases if item.phase_id == "02")
    assert phase.status == "ok" and phase.qaqc_passed
    assert "evidence_products" not in phase.facts
    support_path = layout.sealed_phase("02") / "scientific/Satellite_Support.json"
    support, policies = load_support(support_path, target_epsg=config.target_epsg)
    assert len(support) == 1 and support.geometry.area.sum() == pytest.approx(2 * 90**2)
    assert len(policies) == 1
    sealed = {path: sha256_file(path) for path in layout.run_dir.rglob("*") if path.is_file()}
    destination = export_run(config, result.run_id, work / "delivery")
    moved = work / "relocated_delivery"
    shutil.move(destination, moved)
    source.rename(work / "provider_unavailable")
    verify_delivery(moved)
    portable_manifest = next(moved.rglob("Satellite_Support.json"))
    portable, portable_policies = load_support(portable_manifest, target_epsg=config.target_epsg)
    assert portable.geometry.iloc[0].equals(support.geometry.iloc[0])
    assert portable_policies == policies
    assert sealed == {path: sha256_file(path) for path in sealed}
    assert all(
        sha256_file(work / "provider_unavailable" / path.name) == digest
        for path, digest in source_hashes.items()
    )
    contract = next(moved.rglob("emissivity_10.contract.json"))
    product = contract.with_name("emissivity_10.tif")
    with product.open("ab") as stream:
        stream.write(b"changed after delivery")
    with pytest.raises(ValueError, match="identity changed"):
        load_support(portable_manifest, target_epsg=config.target_epsg)
