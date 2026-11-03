"""Resolve the exact candidate files configured for each phase."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from mining_pipeline.config import InputRecord, ProjectConfig
from mining_pipeline.core.datasets import raw_guard
from mining_pipeline.engine.input_snapshot import InputCandidate, InputStatus
from mining_pipeline.phases.base import Phase


def phase_input_candidates(
    config: ProjectConfig,
    register: list[InputRecord],
    phase: Phase,
    *,
    raw_index: Mapping[str, Path],
    dry_run: bool,
) -> tuple[InputCandidate, ...]:
    """Return all files selected or explicitly rejected by one phase's input rules."""

    candidates: list[InputCandidate] = []
    if phase.id == "00":
        candidates.extend(_exact_candidate("raw_manifest", config.manifest_path))

    if dry_run:
        return tuple(candidates)

    if phase.id == "00":
        candidates.extend(_archive_candidates(config, register, raw_index))
    elif phase.consumes_raw_archive:
        candidates.extend(_registered_raw_candidates(config, register, phase, raw_index))

    if phase.id == "05":
        candidates.extend(_dpp_terrain_candidates(config.phase05_source_root))
        if config.phase05_imagery is not None:
            candidates.extend(_exact_candidate("phase05_dpp_imagery", config.phase05_imagery))
    return tuple(candidates)


def _registered_raw_candidates(
    config: ProjectConfig,
    register: list[InputRecord],
    phase: Phase,
    raw_index: Mapping[str, Path],
) -> list[InputCandidate]:
    candidates: list[InputCandidate] = []
    records = _records_for_phase(config, register, phase)
    for record in records:
        path = raw_index.get(record.filename)
        configured = (
            config.raw_root.joinpath(*Path(record.relative_path).parts)
            if record.relative_path
            else config.raw_root / record.filename
        )
        candidates.append(
            InputCandidate(
                source_key=f"raw:{record.no:03d}",
                configured_path=str(configured),
                path=path,
                status=InputStatus.CONSUMED if path is not None else InputStatus.MISSING,
                reason="registered raw input is absent" if path is None else "",
            )
        )
    return candidates


def _archive_candidates(
    config: ProjectConfig, register: list[InputRecord], raw_index: Mapping[str, Path]
) -> list[InputCandidate]:
    candidates: list[InputCandidate] = []
    for record in register:
        source = raw_index.get(record.filename)
        if source is None:
            configured = config.raw_root / (record.relative_path or record.filename)
            candidates.append(
                InputCandidate(
                    source_key=f"raw:{record.no:03d}",
                    configured_path=str(configured),
                    status=InputStatus.MISSING,
                    reason="registered raw input is absent",
                )
            )
        else:
            for member in raw_guard.source_bundle_files(
                source, processing_role=record.processing_role
            ):
                candidates.extend(_exact_candidate(f"raw:{record.no:03d}", member))
    if not config.raw_root.is_dir():
        candidates.append(
            InputCandidate(
                source_key="raw-archive",
                configured_path=str(config.raw_root),
                status=InputStatus.MISSING,
                reason="configured raw archive does not exist",
            )
        )
    for path in raw_guard.archive_input_files(config.raw_root, register, index=raw_index):
        relative = path.relative_to(config.raw_root).as_posix()
        candidates.extend(_exact_candidate(f"raw-archive:{relative}", path))
    return candidates


def _records_for_phase(
    config: ProjectConfig, register: list[InputRecord], phase: Phase
) -> list[InputRecord]:
    return [record for record in register if record.primary_phase == phase.id]


def _exact_candidate(source_key: str, value: Path | None) -> list[InputCandidate]:
    if value is None:
        return [
            InputCandidate(
                source_key=source_key,
                configured_path="<not-configured>",
                status=InputStatus.MISSING,
                reason="source is not configured",
            )
        ]
    path = Path(value)
    return [
        InputCandidate(
            source_key=source_key,
            configured_path=str(path),
            path=path if path.is_file() else None,
            status=InputStatus.CONSUMED if path.is_file() else InputStatus.MISSING,
            reason="configured file does not exist" if not path.is_file() else "",
        )
    ]


def _dpp_terrain_candidates(root: Path | None) -> list[InputCandidate]:
    """A DPP terrain delivery's manifest and the products it lists, and nothing else."""

    from mining_pipeline.core.terrain import dpp_delivery

    if root is None:
        return []
    manifest = dpp_delivery.manifest_path(root)
    candidates = _exact_candidate("phase05_dpp_terrain", manifest)
    try:
        delivery = dpp_delivery.read_delivery(root)
    except dpp_delivery.DeliveryError:
        return candidates
    for path in dpp_delivery.product_files(delivery, root).values():
        candidates.extend(_exact_candidate("phase05_dpp_terrain", path))
    return candidates
