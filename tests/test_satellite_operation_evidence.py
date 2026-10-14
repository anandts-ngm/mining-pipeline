"""Native screening survives sealing, automatic registration, resolution and portable export."""

from __future__ import annotations

import json
import shutil
from typing import Any, cast

import numpy as np
import pytest
from rasterio.transform import from_origin

from mining_pipeline.core.datasets.evidence import EvidenceRole, EvidenceSourceKind
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.remote_sensing.evidence_products import load_support
from mining_pipeline.engine.publication.deliverables import export_run, verify_delivery
from mining_pipeline.engine.storage.evidence_manifest import EvidenceAuthorityResolver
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


def test_native_satellite_screening_registers_sealed_support_for_downstream_phases_and_exports(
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
    registered = cast(list[dict[str, Any]], phase.facts["evidence_products"])
    assert len(registered) == 1
    assert registered[0]["relative_path"] == "scientific/Satellite_Support.gpkg"
    support_path = layout.sealed_phase("02") / "scientific/Satellite_Support.json"
    support, policies = load_support(support_path, target_epsg=config.target_epsg)
    assert len(support) == 1 and support.geometry.area.sum() == pytest.approx(2 * 90**2)
    assert len(policies) == 1
    resolver = EvidenceAuthorityResolver(
        runs_root=config.runs_root,
        evidence_root=config.evidence_root,
        target_epsg=config.target_epsg,
    )
    discovered = resolver.discover(["03"])
    assert len(discovered.selected) == 1, "\n".join(
        path.read_text(encoding="utf8") for path in layout.run_dir.rglob("*.log")
    )
    assert resolver.discover(["04"]).selected == discovered.selected
    selected = resolver.resolve_selected(list(discovered.selected))
    assert len(selected) == 1
    record = selected[0].record
    assert record.source_kind is EvidenceSourceKind.PIPELINE_RUN
    assert record.source_run_id == result.run_id
    assert record.evidence_role is EvidenceRole.ALTERATION_SUPPORT
    assert record.artifact_path == "phases/02/scientific/Satellite_Support.gpkg"
    assert record.artifact_sha256 == sha256_file(selected[0].artifact)
    assert set(record.eligible_phases) == {"03", "04"}
    assert {mode.value for mode in record.eligible_modes} == {
        "support-evidence",
        "legacy-comparator",
    }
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
