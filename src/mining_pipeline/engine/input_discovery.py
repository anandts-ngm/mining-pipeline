"""Resolve the exact candidate files configured for each phase."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from mining_pipeline.config import InputRecord, ProjectConfig
from mining_pipeline.core.datasets import paths, raw_guard
from mining_pipeline.core.geochemistry import assay_lab, orientation_geochem, pxrf, rock_sampling
from mining_pipeline.core.geology import field_mapping
from mining_pipeline.core.interpretation import processed_geophysics
from mining_pipeline.core.terrain import drone_survey
from mining_pipeline.engine.input_snapshot import InputCandidate, InputStatus
from mining_pipeline.phases.base import Phase

_IGNORED_CAMPAIGN_NAMES = frozenset({"desktop.ini", "thumbs.db", ".ds_store"})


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
    if phase.id == "00" or phase.id == "01" and not dry_run:
        candidates.extend(_exact_candidate("raw_manifest", config.manifest_path))

    if dry_run:
        return tuple(candidates)

    if phase.id == "00":
        candidates.extend(_registered_raw_candidates(config, register, phase, raw_index))
        candidates.extend(_raw_tree_candidates(config.raw_root))
    elif phase.consumes_raw_archive:
        candidates.extend(_registered_raw_candidates(config, register, phase, raw_index))

    if phase.id == "02" and config.phase02_geological_deliverables_root is not None:
        from mining_pipeline.core.geology.geological_campaign import source_files

        for path in source_files(config.phase02_geological_deliverables_root):
            candidates.extend(_exact_candidate("phase02_geological_campaign", path))
    if phase.id == "03":
        candidates.extend(
            _directory_candidates(
                "phase03_field",
                config.phase03_field_root,
                selected=lambda path: path.suffix.casefold() in {".gpx", ".gpkg", ".shp"},
                considered=lambda path: path.suffix.casefold() in {".gpx", ".gpkg", ".shp"},
                selection_reason="not a Phase 03 field-source GIS dataset",
            )
        )
    elif phase.id == "05":
        previews = config.phase05_ortho_preview_sources
        candidates.extend(
            _campaign_candidates(config.phase05_source_root, include_orthos=not previews)
        )
        for name, path in previews.items():
            candidates.extend(_exact_candidate(f"phase05_ortho_preview:{name}", path))
        if config.phase05_processed_ortho_root is not None:
            processed_root = config.phase05_processed_ortho_root
            found = drone_survey.processed_ortho_files(processed_root)
            if found:
                for path in found:
                    candidates.extend(_exact_candidate("phase05_processed_orthos", path))
            else:
                candidates.append(
                    InputCandidate(
                        source_key="phase05_processed_orthos",
                        configured_path=str(processed_root),
                        status=InputStatus.MISSING,
                        reason="configured directory contains no processed orthomosaic inputs",
                    )
                )
    elif phase.id == "06":
        candidates.extend(
            _directory_candidates(
                "phase06_capture",
                config.phase06_capture_root,
                selected=field_mapping.is_capture_archive,
                considered=lambda path: path.suffix.casefold() == ".zip",
                selection_reason="attachment-only sidecar; Phase 06 reads QField database archives",
            )
        )
        if config.paths.phase06_pxrf_campaign:
            from mining_pipeline.core.geochemistry.pxrf_campaign import load_spec
            from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import resolve

            campaign_path = config._resolve(config.paths.phase06_pxrf_campaign)
            input_root = config.paths.phase06_pxrf_input_root
            spec = load_spec(
                campaign_path, input_root=config._resolve(input_root) if input_root else None
            )
            selected = {campaign_path}
            for population in spec.populations:
                selected.update(resolve(spec, source.path) for source in population.sources)
                for source in (population.control_register, population.reference_samples):
                    if source:
                        selected.add(resolve(spec, source.path))
            if spec.certificates:
                selected.add(resolve(spec, spec.certificates.path))
            for path in sorted(selected):
                candidates.extend(_exact_candidate("phase06_pxrf_campaign", path))
        else:
            for index, root in enumerate(config.phase06_pxrf_roots, start=1):
                candidates.extend(_pxrf_candidates(f"phase06_pxrf:{index}", root))
    elif phase.id == "07":
        candidates.extend(_exact_candidate("phase07_journal", config.phase07_journal_root))
        candidates.extend(
            _directory_candidates(
                "phase07_geochemistry",
                config.phase07_geochem_root,
                selected=lambda path: (
                    (rock_sampling.is_lab_submission_workbook(path))
                    or assay_lab.is_sgs_certificate_path(path)
                ),
                considered=lambda path: path.suffix.casefold() in {".xlsx", ".csv"},
                selection_reason="not a Phase 07 submission workbook or SGS certificate",
            )
        )
        candidates.extend(
            _directory_candidates(
                "phase07_photos",
                config.phase07_photo_root,
                selected=lambda path: path.suffix.casefold() in {".jpg", ".jpeg", ".heic", ".zip"},
                considered=lambda path: (
                    path.suffix.casefold() in {".jpg", ".jpeg", ".heic", ".zip"}
                ),
                selection_reason="not a sampling photograph or QField attachment archive",
            )
        )
        for index, root in enumerate(config.phase07_lab_roots, start=1):
            candidates.extend(
                _directory_candidates(
                    f"phase07_lab:{index}",
                    root,
                    selected=lambda path: assay_lab.is_sgs_certificate_path(path),
                    considered=lambda path: path.suffix.casefold() in {".csv", ".xlsx"},
                    selection_reason="not an SGS certificate considered by Phase 07",
                )
            )
    elif phase.id == "08":
        candidates.extend(_exact_candidate("phase08_journal", config.phase08_journal_root))
        candidates.extend(_exact_candidate("phase08_pxrf", config.phase08_pxrf_root))
        candidates.extend(
            _directory_candidates(
                "phase08_geochemistry",
                config.phase08_geochem_root,
                selected=lambda path: (
                    assay_lab.is_sgs_certificate_path(path)
                    or orientation_geochem.is_stream_support_workbook(path)
                ),
                considered=lambda path: path.suffix.casefold() in {".csv", ".xlsx"},
                selection_reason="not a Phase 08 SGS certificate or stream-support workbook",
            )
        )
    elif phase.id == "09":
        candidates.extend(_exact_candidate("phase09_journal", config.phase09_journal_root))
        candidates.extend(
            _directory_candidates(
                "phase09_lab",
                config.phase09_lab_root,
                selected=lambda path: (
                    assay_lab.is_sgs_certificate_path(path)
                    or "soil_lab_qaqc_workbook" in path.name.casefold()
                ),
                considered=lambda path: path.suffix.casefold() in {".csv", ".xlsx"},
                selection_reason="not an SGS certificate or soil QA/QC workbook",
            )
        )
        candidates.extend(
            _directory_candidates(
                "phase09_geochemistry",
                config.phase09_geochem_root,
                selected=lambda path: any(
                    fragment in path.name.casefold().replace(" ", "_")
                    for fragment in (
                        "vanta_xrf_vs_sgs_comparison_workbook",
                        "au_pathfinder_dispatch",
                        "soil_sample_lab_submit",
                    )
                ),
                considered=lambda path: path.suffix.casefold() == ".xlsx",
                selection_reason="not a Phase 09 soil submission, dispatch or comparison workbook",
            )
        )
    elif phase.id == "10":
        candidates.extend(
            _directory_candidates(
                "phase10_magnetics",
                config.phase10_magnetic_root,
                selected=lambda path: (
                    path.suffix.casefold() == ".magdata"
                    or processed_geophysics.is_tmi_export(path)
                    or processed_geophysics.is_ddip_inversion(path)
                    or processed_geophysics.is_ip_database(path)
                ),
                considered=lambda path: (
                    path.suffix.casefold() in {".magdata", ".csv", ".txt", ".gdb"}
                ),
                selection_reason="not a native magnetic or delivered TMI/DDIP support input",
            )
        )
    elif phase.id == "11":
        phase11_root = config.phase11_magnetic_root
        has_native = bool(
            phase11_root
            and phase11_root.is_dir()
            and next(iter(phase11_root.rglob("*.magdata")), None)
        )
        candidates.extend(
            _directory_candidates(
                "phase11_magnetics",
                config.phase11_magnetic_root,
                selected=lambda path: _phase11_magnetic_input(path, has_native, phase11_root),
                considered=lambda path: (
                    path.suffix.casefold()
                    in {".magdata", ".bas", ".csv", ".txt", ".parquet", ".gdb"}
                ),
                selection_reason="Phase 10 TMI support or regenerable converter export",
            )
        )
    if phase.id == "99" and config.phase99_drone_results_root is not None:
        from mining_pipeline.engine.publication.results_view import verify_results_view

        root = config.phase99_drone_results_root
        manifest = verify_results_view(root)
        candidates.extend(_exact_candidate("phase99_drone_view", root / "run-summary.json"))
        for record in manifest.files:
            if record.phase_id == "05":
                candidates.extend(_exact_candidate("phase99_drone_view", root / record.path))
    return tuple(candidates)


def _phase11_magnetic_input(path: Path, has_native: bool, root: Path | None) -> bool:
    if processed_geophysics.is_ddip_inversion(path) or processed_geophysics.is_ip_database(path):
        return True
    suffix = path.suffix.casefold()
    if suffix == ".magdata":
        return True
    relative = (
        path.relative_to(root).as_posix().casefold()
        if root is not None and path.is_relative_to(root)
        else path.name.casefold()
    )
    if suffix == ".bas" or any(
        token in relative
        for token in (
            "base",
            "diurnal",
            "compensation",
            "calibration",
            "vendor_comp",
            "heading_comp",
            "navigation",
            "trajectory",
            "rtk",
            "ppk",
        )
    ):
        return suffix in {".bas", ".csv", ".txt", ".parquet"}
    return (
        not has_native
        and suffix in {".csv", ".txt", ".parquet"}
        and not processed_geophysics.is_tmi_export(path)
        and not any(token in path.stem.casefold() for token in ("_10hz", "_100hz", "_1000hz"))
    )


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


def _raw_tree_candidates(root: Path) -> list[InputCandidate]:
    raw_root = Path(root)
    if not raw_root.is_dir():
        return [
            InputCandidate(
                source_key="raw-tree",
                configured_path=str(raw_root),
                status=InputStatus.MISSING,
                reason="configured raw archive does not exist",
            )
        ]
    return [
        InputCandidate(
            source_key=f"raw-tree:{path.relative_to(raw_root).as_posix()}",
            configured_path=str(path),
            path=path,
        )
        for path in raw_guard.iter_files(raw_root)
    ]


def _records_for_phase(
    config: ProjectConfig, register: list[InputRecord], phase: Phase
) -> list[InputRecord]:
    if phase.input_numbers and config.input_register.phase_binding == "pinned":
        wanted = set(phase.input_numbers)
        return [record for record in register if record.no in wanted]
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


def _campaign_candidates(root: Path | None, *, include_orthos: bool = True) -> list[InputCandidate]:
    return _directory_candidates(
        "phase05_campaign",
        root,
        selected=lambda path: path.name.casefold() not in _IGNORED_CAMPAIGN_NAMES,
        selection_reason="operating-system metadata is not a survey input",
        considered=lambda path: include_orthos or not drone_survey.is_campaign_ortho(path),
    )


def _pxrf_candidates(source_key: str, root: Path) -> list[InputCandidate]:
    path = Path(root)
    if path.is_file():
        return _exact_candidate(source_key, path)
    return _directory_candidates(
        source_key,
        path,
        selected=pxrf.is_pxrf_workbook_candidate,
        considered=lambda item: item.suffix.casefold() in {".xlsx", ".csv"},
        selection_reason=(
            "temporary, summary, template, or explicitly superseded workbook is not current pXRF"
        ),
    )


def _directory_candidates(
    source_key: str,
    root: Path | None,
    *,
    selected,
    selection_reason: str,
    considered=lambda _path: True,
) -> list[InputCandidate]:
    if root is None:
        return [
            InputCandidate(
                source_key=source_key,
                configured_path="<not-configured>",
                status=InputStatus.MISSING,
                reason="source is not configured",
            )
        ]
    path = Path(root)
    if not path.is_dir():
        return [
            InputCandidate(
                source_key=source_key,
                configured_path=str(path),
                status=InputStatus.MISSING,
                reason="configured directory does not exist",
            )
        ]
    files = [item for item in paths.iter_file_paths(path) if considered(item)]
    if not files:
        return [
            InputCandidate(
                source_key=source_key,
                configured_path=str(path),
                status=InputStatus.MISSING,
                reason="configured directory contains no matching input files",
            )
        ]
    return [
        InputCandidate(
            source_key=source_key,
            configured_path=str(path),
            path=item,
            status=InputStatus.CONSUMED if selected(item) else InputStatus.EXCLUDED,
            reason="" if selected(item) else selection_reason,
        )
        for item in files
    ]
