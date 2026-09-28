"""Carry verified drone imagery refreshes into later deliveries."""

from __future__ import annotations

import shutil
from pathlib import Path, PurePosixPath

from mining_pipeline.core.datasets.run_artifacts import RunOutputArtifact
from mining_pipeline.engine.publication.results_view import (
    ResultsFile,
    ResultsViewError,
    ResultsViewManifest,
    verify_results_view,
)


def drone_view(
    root: Path, source_run_id: str
) -> tuple[ResultsViewManifest, tuple[ResultsFile, ...]]:
    manifest = verify_results_view(root)
    phases = [phase for phase in manifest.phases if phase.phase_id == "05"]
    if len(phases) != 1 or phases[0].source_run_id != source_run_id:
        raise ResultsViewError("preserved drone view must use the bound Phase 05 terrain run")
    records = tuple(record for record in manifest.files if record.phase_id == "05")
    if not records or not any(record.origin == "imagery-refresh" for record in records):
        raise ResultsViewError("preserved drone view contains no verified imagery refresh")
    return manifest, records


def drone_source_aliases(
    previous_sources: tuple[Path, ...], root: Path, records: tuple[ResultsFile, ...]
) -> dict[Path, Path]:
    by_name = {Path(record.path).name: root / record.path for record in records}
    if len(by_name) != len(records):
        raise ResultsViewError("preserved drone filenames are not unique")
    portable = [path for name, path in by_name.items() if "_Orthomosaic_Portable_" in name]
    aliases = {}
    for source in previous_sources:
        target = by_name.get(source.name)
        if target is None and "_Orthomosaic_Portable_" in source.name and len(portable) == 1:
            target = portable[0]
        if target is None:
            raise ResultsViewError(f"preserved drone view omits a bound product: {source.name}")
        aliases[source.resolve()] = target.resolve()
    return aliases


def drone_package_source(
    root: Path, source_run_id: str, previous_dir: Path, artifacts: tuple[RunOutputArtifact, ...]
) -> tuple[Path, tuple[RunOutputArtifact, ...], dict[Path, Path], ResultsViewManifest]:
    manifest, records = drone_view(root, source_run_id)
    previous_sources = tuple(
        previous_dir / Path(PurePosixPath(item.path).relative_to("phases", "05"))
        for item in artifacts
    )
    aliases = drone_source_aliases(previous_sources, root, records)
    inventory = tuple(
        RunOutputArtifact(
            path="phases/05/" + PurePosixPath(record.path).relative_to("05_drone_lidar").as_posix(),
            sha256=record.sha256,
            size_bytes=record.size_bytes,
        )
        for record in records
    )
    return root / "05_drone_lidar", inventory, aliases, manifest


def copy_drone_view(
    source_root: Path, destination_root: Path, records: tuple[ResultsFile, ...]
) -> None:
    for record in records:
        source = source_root / record.path
        destination = destination_root / record.path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
