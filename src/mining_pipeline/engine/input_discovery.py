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
        candidates.extend(_phase11_candidates(config, register))
    if phase.id in {"10", "11"} and config.decision_boundary is not None:
        decision_path = config.decision_boundary_path
        assert decision_path is not None
        candidates.extend(
            _dependency_candidates(
                f"decision_boundary:{config.decision_boundary.layer or '<single-layer>'}",
                decision_path,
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


def _dependency_candidates(
    source_key: str, path: Path, *, components: tuple[Path, ...] | None = None
) -> list[InputCandidate]:
    from mining_pipeline.core.datasets.files import dataset_files
    from mining_pipeline.core.spatial.sidecars import find_sidecars

    return [
        candidate
        for member in dict.fromkeys(
            (*(components if components is not None else dataset_files(path)), *find_sidecars(path))
        )
        for candidate in _exact_candidate(source_key, member)
    ]


def _phase11_candidates(config: ProjectConfig, register: list[InputRecord]) -> list[InputCandidate]:
    from mining_pipeline.core.interpretation import delivered_vectors
    from mining_pipeline.core.magnetics import acquisition, constraints, normalization
    from mining_pipeline.phases.phase11_followup import _has_native_magnetic_campaign

    roots = config.phase11_magnetic_roots
    available = tuple(root for root in roots if root.is_dir())
    native = (
        bool(available)
        and all(root.is_dir() for root in roots)
        and any(_has_native_magnetic_campaign(root) for root in available)
    )
    selected: set[Path] = set()
    candidates: list[InputCandidate] = []
    if native:
        campaign = acquisition.discover_campaign(roots)
        for path in (
            *campaign.consumed,
            *constraints.discover_constraints(roots),
            *delivered_vectors.discover_delivered_vectors(roots),
        ):
            components = normalization.source_components(path) if path in campaign.survey else None
            dependencies = _dependency_candidates("phase11_magnetics", path, components=components)
            selected.update(item.path.resolve() for item in dependencies if item.path is not None)
            candidates.extend(item for item in dependencies if item.status is InputStatus.MISSING)
        candidates.extend(_phase11_registered_candidates(config, register))
        candidates.extend(_phase11_historical_candidates(config, roots))
        candidates.extend(_phase11_ip_candidates(roots, "phase11_magnetics_ip"))
    if available and roots[0].is_dir():
        selected.update(
            path.resolve()
            for path in paths.iter_file_paths(roots[0])
            if processed_geophysics.is_ddip_inversion(path)
            or processed_geophysics.is_ip_database(path)
        )
    considered = {
        ".magdata",
        ".bas",
        ".csv",
        ".txt",
        ".parquet",
        ".gdb",
        ".shp",
        ".gpkg",
        ".geojson",
        ".pdf",
        ".docx",
        ".xls",
        ".xlsx",
    }
    for index, root in enumerate(roots or (None,), start=1):
        candidates.extend(
            _directory_candidates(
                "phase11_magnetics" if index == 1 else f"phase11_magnetics:{index}",
                root,
                selected=lambda path: path.resolve() in selected,
                considered=lambda path: (
                    path.suffix.casefold() in considered or path.resolve() in selected
                ),
                selection_reason="not selected by Phase 11 campaign or processed-support consumers",
            )
        )
    candidates.extend(_phase11_ip_candidates(config.phase11_ip_roots, "phase11_ip"))
    return candidates


def _phase11_ip_candidates(roots: tuple[Path, ...], source_key: str) -> list[InputCandidate]:
    from mining_pipeline.core import ip_survey

    available = tuple(root for root in roots if root.is_dir())
    selected = {
        path.resolve()
        for delivery in ip_survey.discover_ip_lines(available)
        for path in delivery.source_files
    }
    candidates = []
    for index, root in enumerate(roots, start=1):
        candidates.extend(
            _directory_candidates(
                f"{source_key}:{index}",
                root,
                selected=lambda path: path.resolve() in selected,
                considered=lambda path: (
                    path.suffix.casefold()
                    in {".xls", ".xlsx", ".shp", ".txt", ".bin", ".jpg", ".jpeg", ".png"}
                    or path.resolve() in selected
                ),
                selection_reason="not selected by the station-located IP delivery consumer",
            )
        )
    return candidates


def _phase11_registered_candidates(
    config: ProjectConfig, register: list[InputRecord]
) -> list[InputCandidate]:
    from mining_pipeline.products import magnetic_atlas

    support = [record for record in register if record.no == config.boundary.input_no]
    dem = next(
        (
            record
            for record in register
            if "alos" in record.filename.casefold()
            and "dem" in record.filename.casefold()
            and record.filename.casefold().endswith((".tif", ".tiff"))
        ),
        None,
    )
    if dem is not None:
        support.append(dem)
    candidates: list[InputCandidate] = []
    if not any(record.no == config.boundary.input_no for record in support):
        candidates.append(
            InputCandidate(
                source_key="phase11_registered_boundary",
                configured_path=f"register input #{config.boundary.input_no}",
                status=InputStatus.MISSING,
                reason="configured magnetic boundary is absent from the input register",
            )
        )
    for record in support:
        path = raw_guard.resolve_registered_input(config.raw_root, record)
        source_key = f"phase11_registered_support:{record.no:03d}"
        if path is None:
            configured = config.raw_root / (record.relative_path or record.filename)
            candidates.extend(_exact_candidate(source_key, configured))
        else:
            candidates.extend(_dependency_candidates(source_key, path))
    context = magnetic_atlas.resolve_atlas_context_for_config(config, register)
    for path in dict.fromkeys(
        (
            *([context.dem] if context.dem is not None else []),
            *([context.basemap] if context.basemap is not None else []),
            *(path for _, path in (*context.composites, *context.rasters)),
            *(vector.path for vector in context.vectors if vector.path is not None),
        )
    ):
        candidates.extend(_dependency_candidates("phase11_atlas_context", path))
    return candidates


def _phase11_historical_candidates(
    config: ProjectConfig, roots: tuple[Path, ...]
) -> list[InputCandidate]:
    from mining_pipeline.core.drilling import historical_workings

    selection = historical_workings.configured_historical_sources(config)
    found = historical_workings.discover_sources(
        (*roots, *selection.roots), registered_sources=selection.records
    )
    candidates = _exact_candidate("phase11_historical_register", config.register_path)
    for items in found.values():
        for item in items:
            path = item[0] if isinstance(item, tuple) else item
            candidates.extend(_dependency_candidates("phase11_historical", Path(path)))
    for record in selection.records:
        if record["resolution_status"] != "resolved":
            candidates.append(
                InputCandidate(
                    source_key=f"phase11_historical:{record['input_record']['no']:03d}",
                    configured_path=record.get("expected_path", record["file"]),
                    status=InputStatus.MISSING,
                    reason=record["diagnostic"],
                )
            )
    return candidates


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
