"""Tests for config + register loading and validation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from mining_pipeline.config import (
    CURRENT_CONFIG_SCHEMA_VERSION,
    LOCAL_CONFIG_ENV,
    OUTPUT_ROOT_ENV,
    PIPELINE_DRIVE_ROOT_ENV,
    PIPELINE_OUTPUTS_ROOT_ENV,
    PIPELINE_WORK_ROOT_ENV,
    PROJECT_ROOT_ENV,
    RAW_ROOT_ENV,
    RESULTS_MIRROR_ROOT_ENV,
    RESULTS_ROOT_ENV,
    RESULTS_UPLOAD_ROOT_ENV,
    WORK_ROOT_ENV,
    Phase05SurveyConfig,
    ProjectMeta,
    load_config,
    migrate_config_file,
)
from mining_pipeline.core.datasets.paths import PHASE_DIRS


def test_config_loads(project):
    config, register, _tmp = project
    assert config.schema_version == CURRENT_CONFIG_SCHEMA_VERSION
    assert config.project.project_code == "XV-023222"
    assert config.project.license_code == "L23222"
    assert config.project.storage_slug == "buduunkhad"
    assert config.target_epsg == 32647
    assert config.data_prefix == "XV023222_Buduunkhad"
    assert config.register_prefix == "XV-023222_Buduunkhad"
    assert config.boundary.input_no == 8
    assert config.boundary.buffers_m == [500, 1000, 5000, 10000, 20000, 25000]
    assert config.phase05_survey.write_terrain_to_campaign is False
    current_dump = config.model_dump(context={"config_serialization_version": "v2"})
    assert current_dump["schema_version"] == CURRENT_CONFIG_SCHEMA_VERSION


@pytest.mark.parametrize("field", ["evidence_group", "filename", "parent_file"])
@pytest.mark.parametrize(
    "unsafe",
    [
        "../outside",
        r"..\outside",
        "/outside",
        "C:outside",
        "..",
        "NUL",
        "trailing.",
        "CON .txt",
        "CONIN$",
        "CONOUT$",
    ],
)
def test_input_archive_names_are_portable_components(project, field, unsafe):
    from mining_pipeline.config import InputRecord

    _config, register, _work = project
    values = register[0].model_dump()
    values[field] = unsafe
    with pytest.raises(ValueError, match="component"):
        InputRecord.model_validate(values)


def test_evidence_group_cannot_create_directories_outside_archive():
    from mining_pipeline.config import EvidenceGroup

    with pytest.raises(ValueError, match="component"):
        EvidenceGroup(group_no=1, name="../outside", count=1)


@pytest.mark.parametrize(
    "contents", ["", "wrong,columns\n", "no,evidence_group,filename,file_type\n"]
)
def test_register_requires_valid_header_even_without_rows(tmp_path, contents):
    from mining_pipeline.config import load_register

    path = tmp_path / "register.csv"
    path.write_text(contents, encoding="utf8")
    with pytest.raises(ValueError, match="header"):
        load_register(path)


def test_valid_header_only_register_remains_a_declared_empty_inventory(tmp_path):
    from mining_pipeline.config import load_register

    path = tmp_path / "register.csv"
    path.write_text("no,evidence_group,filename,file_type,primary_phase\n", encoding="utf8")
    assert load_register(path) == []


def test_deep_project_copy_does_not_share_nested_configuration(project):
    config, _register, _work = project
    copied = config.model_copy(deep=True)
    copied.project.name = "Independent project"
    copied.boundary.buffers_m.append(123456)
    assert config.project.name != copied.project.name
    assert 123456 not in config.boundary.buffers_m


@pytest.mark.parametrize("area", ["kheseg_uul", "urtiin_gol"])
def test_nergui_sampling_areas_use_the_full_licence_boundary(area):
    from mining_pipeline.config import load_register

    licence = load_config(Path("config/areas/nergui_undur.json"))
    scoped = load_config(Path(f"config/areas/nergui_undur-{area}.json"))
    assert scoped.boundary == licence.boundary
    record = next(
        r for r in load_register(scoped.register_path) if r.no == scoped.boundary.input_no
    )
    assert record.no == 1


def test_buduunkhad_georeferenced_maps_are_project_inputs() -> None:
    config = load_config(Path("config/areas/buduunkhad.json"))

    assert tuple(item.source_id for item in config.georeferenced_maps) == (
        "regional-geology-1987-200k",
        "detailed-geology-2013-50k",
        "regional-metallogeny-2020-500k",
        "mineral-distribution-2013-100k",
        "prospectivity-2013-50k",
        "source-materials-2013-50k",
    )
    assert all(item.source_scale for item in config.georeferenced_maps)


def test_legacy_json_without_a_schema_version_still_loads(project):
    _config, _register, work = project
    source = work / "config" / "areas" / "buduunkhad.json"
    legacy = work / "config" / "areas" / "legacy.json"
    document = json.loads(source.read_text(encoding="utf-8"))
    document.pop("schema_version")
    legacy.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    assert load_config(legacy).schema_version == CURRENT_CONFIG_SCHEMA_VERSION


def test_adjacent_local_overlay_changes_only_machine_paths(project):
    _config, _register, work = project
    source = work / "config" / "areas" / "buduunkhad.json"
    machine_archive = work / "machine" / "raw"
    overlay = source.with_name("buduunkhad.local.json")
    overlay.write_text(
        json.dumps({"paths": {"raw_archive": str(machine_archive)}}),
        encoding="utf-8",
    )

    configured = load_config(source)
    assert configured.raw_root == machine_archive
    assert configured.project.project_code == "XV-023222"

    overlay.write_text(json.dumps({"project": {"name": "Wrong"}}), encoding="utf-8")
    with pytest.raises(ValueError, match="only 'paths'"):
        load_config(source)


def test_explicit_local_overlay_env_remains_supported(project, monkeypatch):
    _config, _register, work = project
    source = work / "config" / "areas" / "buduunkhad.json"
    overlay = source.parent / "operator.json"
    machine_archive = work / "operator" / "raw"
    overlay.write_text(
        json.dumps({"paths": {"raw_archive": str(machine_archive)}}),
        encoding="utf-8",
    )
    monkeypatch.setenv(LOCAL_CONFIG_ENV, overlay.name)

    assert load_config(source).raw_root == machine_archive


def test_config_migration_is_deterministic_and_never_overwrites_implicitly(project):
    _config, _register, work = project
    source = work / "config" / "areas" / "buduunkhad.json"
    document = json.loads(source.read_text(encoding="utf-8"))
    document.pop("schema_version")
    first_source = source.with_name("legacy-first.json")
    second_source = source.with_name("legacy-second.json")
    legacy_text = json.dumps(document, indent=2) + "\n"
    first_source.write_text(legacy_text, encoding="utf-8")
    second_source.write_text(legacy_text, encoding="utf-8")

    first = migrate_config_file(first_source)
    second = migrate_config_file(second_source)
    assert first.source_schema_version == second.source_schema_version == "legacy"
    assert first.target_schema_version == CURRENT_CONFIG_SCHEMA_VERSION
    assert first.destination.read_bytes() == second.destination.read_bytes()
    migrated = json.loads(first.destination.read_text(encoding="utf-8"))
    assert next(iter(migrated)) == "schema_version"
    assert migrated["schema_version"] == CURRENT_CONFIG_SCHEMA_VERSION

    before = first.destination.read_bytes()
    with pytest.raises(FileExistsError, match="Refusing to overwrite"):
        migrate_config_file(first_source)
    assert first.destination.read_bytes() == before


def test_config_rejects_unknown_top_level_and_nested_keys(project):
    config, _register, _tmp = project
    value = config.model_dump(mode="python")
    value["unexpected_section"] = {}
    with pytest.raises(ValidationError, match="unexpected_section"):
        type(config).model_validate(value)

    value = config.model_dump(mode="python")
    value["boundary"]["buffers_metres"] = [500]
    with pytest.raises(ValidationError, match="buffers_metres"):
        type(config).model_validate(value)


def test_phase05_campaign_mirror_remains_explicitly_configurable():
    configured = Phase05SurveyConfig.model_validate({"write_terrain_to_campaign": True})
    assert configured.write_terrain_to_campaign is True


def test_register_is_complete(project):
    _config, register, _tmp = project
    # 78 methodology inputs + the SAS hand-interpreted 1:25k scan reconciled from
    # the real archive = 79, numbered contiguously from 1.
    assert len(register) == 79
    assert sorted(r.no for r in register) == list(range(1, 80))


def test_register_groups_match(project):
    config, register, _tmp = project
    from collections import Counter

    counts = Counter(r.evidence_group for r in register)
    for group in config.evidence_groups:
        assert counts[group.name] == group.count


def test_register_groups_cross_validation(project):
    from mining_pipeline.config import _validate_register_groups

    config, register, _tmp = project
    _validate_register_groups(register, config.evidence_groups)  # real data agrees -> no raise
    with pytest.raises(ValueError):
        # one row short -> a per-group count no longer matches project.json
        _validate_register_groups(register[:-1], config.evidence_groups)


def _write_register(path: Path, rows: list[str]) -> None:
    header = "no,evidence_group,filename,file_type,primary_phase,methodology_action,is_sidecar,parent_file"
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")


def test_register_rejects_duplicate_filename(tmp_path):
    from mining_pipeline.config import load_register

    reg = tmp_path / "r.csv"
    _write_register(reg, ["1,G,dup.tif,raster,02,,,", "2,G,dup.tif,raster,02,,,"])
    with pytest.raises(ValueError):
        load_register(reg)


def test_register_accepts_portable_exact_relative_path(tmp_path):
    from mining_pipeline.config import load_register

    reg = tmp_path / "r.csv"
    reg.write_text(
        "no,evidence_group,filename,relative_path,file_type,primary_phase\n"
        "1,G,license.gpkg,daily/20260621/license.gpkg,geopackage,01\n",
        encoding="utf-8",
    )
    record = load_register(reg)[0]
    assert record.relative_path == "daily/20260621/license.gpkg"


def test_manifest_rejects_duplicate_filename(tmp_path):
    from mining_pipeline.core.datasets.ingest import load_manifest

    m = tmp_path / "m.csv"
    m.write_text(
        "no,evidence_group,filename,file_type,is_sidecar,parent_file,"
        "drive_file_id,drive_size_bytes,drive_theme_folder,match_status\n"
        "1,G,dup.jpg,image_scan,false,,ID1,10,T,matched\n"
        "2,G,dup.jpg,image_scan,false,,ID2,20,T,matched\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_manifest(m)


def test_register_sidecar_parents_exist(project):
    _config, register, _tmp = project
    names = {r.filename for r in register}
    for r in register:
        if r.is_sidecar and r.parent_file:
            assert r.parent_file in names


def test_master_gpkg_layers(project):
    config, _register, _tmp = project
    names = {layer.name for layer in config.master_gpkg_layers}
    assert "license_boundary" in names
    assert "pXRF_reading_table" in names
    assert len(config.master_gpkg_layers) == 13
    # exactly one aspatial layer
    aspatial = [layer for layer in config.master_gpkg_layers if not layer.is_spatial]
    assert [layer.name for layer in aspatial] == ["pXRF_reading_table"]


def test_raw_root_env_override(project, monkeypatch):
    config, _register, _tmp = project
    # default: resolves under the project base dir
    assert config.raw_root.name == "00_Raw_Files_Archive"
    # override: a per-machine path (e.g. a Drive-for-Desktop folder) wins
    target = Path.home() / "drive_stub" / "0. Raw Data"
    monkeypatch.setenv(RAW_ROOT_ENV, str(target))
    assert config.raw_root == target


def test_work_root_env_override_places_runs_below_work_root(project, monkeypatch):
    config, _register, tmp_path = project
    target = tmp_path / "protected-work"
    monkeypatch.setenv(WORK_ROOT_ENV, str(target))

    assert config.runs_root == target / "runs"
    assert config.evidence_root == target / "evidence-authority"
    assert config.results_root == target.parent / "results"


def test_project_root_defines_standard_local_layout(project, monkeypatch):
    config, _register, tmp_path = project
    root = tmp_path / "mining_pipeline-project"
    monkeypatch.setenv(PROJECT_ROOT_ENV, str(root))
    for name in (RAW_ROOT_ENV, OUTPUT_ROOT_ENV, WORK_ROOT_ENV, RESULTS_ROOT_ENV):
        monkeypatch.delenv(name, raising=False)

    assert config.raw_root == root / "raw"
    assert config.output_root == root / "current"
    assert config.runs_root == root / "work" / "runs"
    assert config.evidence_root == root / "work" / "evidence-authority"
    assert config.results_root == root / "results"


def test_specific_roots_override_standard_project_layout(project, monkeypatch):
    config, _register, tmp_path = project
    monkeypatch.setenv(PROJECT_ROOT_ENV, str(tmp_path / "project"))
    monkeypatch.setenv(RAW_ROOT_ENV, str(tmp_path / "specific-raw"))
    monkeypatch.setenv(OUTPUT_ROOT_ENV, str(tmp_path / "specific-current"))
    monkeypatch.setenv(WORK_ROOT_ENV, str(tmp_path / "specific-work"))
    monkeypatch.setenv(RESULTS_ROOT_ENV, str(tmp_path / "specific-results"))
    monkeypatch.setenv(RESULTS_MIRROR_ROOT_ENV, str(tmp_path / "local-results"))
    monkeypatch.setenv(RESULTS_UPLOAD_ROOT_ENV, str(tmp_path / "drive-results"))

    assert config.raw_root == tmp_path / "specific-raw"
    assert config.output_root == tmp_path / "specific-current"
    assert config.runs_root == tmp_path / "specific-work" / "runs"
    assert config.evidence_root == tmp_path / "specific-work" / "evidence-authority"
    assert config.results_root == tmp_path / "specific-results"
    assert config.results_mirror_root == tmp_path / "local-results"
    assert config.results_upload_root == tmp_path / "drive-results"


def test_generic_bases_namespace_storage_by_project(project, monkeypatch):
    config, _register, tmp_path = project
    work_base = tmp_path / "pipeline-work"
    outputs_base = tmp_path / "pipeline-outputs"
    drive_base = tmp_path / "drive"
    monkeypatch.setenv(PIPELINE_WORK_ROOT_ENV, str(work_base))
    monkeypatch.setenv(PIPELINE_OUTPUTS_ROOT_ENV, str(outputs_base))
    monkeypatch.setenv(PIPELINE_DRIVE_ROOT_ENV, str(drive_base))

    assert config.project_root == work_base / "buduunkhad"
    assert config.raw_root == work_base / "buduunkhad" / "raw"
    assert config.runs_root == work_base / "buduunkhad" / "work" / "runs"
    assert config.results_mirror_root == outputs_base
    assert config.results_upload_root == drive_base


def test_generic_work_base_isolates_multiple_exploration_areas(project, monkeypatch):
    config, _register, tmp_path = project
    work_base = tmp_path / "pipeline-work"
    monkeypatch.setenv(PIPELINE_WORK_ROOT_ENV, str(work_base))
    second = config.model_copy(
        update={
            "project": ProjectMeta(
                name="Nergui Undur",
                slug="nergui_undur",
                project_code="EXAMPLE-002",
                license_code="EXAMPLE-LICENCE",
                data_prefix_code="EXAMPLE002",
            )
        }
    )

    assert config.project_root == work_base / "buduunkhad"
    assert second.project_root == work_base / "nergui_undur"
    assert config.runs_root != second.runs_root
    assert config.raw_root != second.raw_root


def test_buduunkhad_specific_settings_win_over_generic_bases(project, monkeypatch):
    config, _register, tmp_path = project
    legacy_project = tmp_path / "legacy-project"
    legacy_mirror = tmp_path / "legacy-mirror"
    legacy_drive = tmp_path / "legacy-drive"
    monkeypatch.setenv(PIPELINE_WORK_ROOT_ENV, str(tmp_path / "generic-work"))
    monkeypatch.setenv(PIPELINE_OUTPUTS_ROOT_ENV, str(tmp_path / "generic-outputs"))
    monkeypatch.setenv(PIPELINE_DRIVE_ROOT_ENV, str(tmp_path / "generic-drive"))
    monkeypatch.setenv(PROJECT_ROOT_ENV, str(legacy_project))
    monkeypatch.setenv(RESULTS_MIRROR_ROOT_ENV, str(legacy_mirror))
    monkeypatch.setenv(RESULTS_UPLOAD_ROOT_ENV, str(legacy_drive))

    assert config.project_root == legacy_project
    assert config.results_mirror_root == legacy_mirror
    assert config.results_upload_root == legacy_drive


def test_phase_dirs_cover_workflow():
    assert PHASE_DIRS["00"] == "00_Raw_Files_Archive"
    assert PHASE_DIRS["01"] == "01_Phase_1_Data_Audit_and_Master_GIS_Setup"
    assert PHASE_DIRS["99"] == "99_Final_Deliverables"
    assert len(PHASE_DIRS) == 13


def test_a_survey_area_nests_inside_the_licence_it_extends(monkeypatch, tmp_path):
    """Sant is a campaign inside Nergui Undur, not a licence of its own.

    It inherits every identity fact from the licence — restating them is how two files describing
    one licence drift apart — and contributes only what is true of the survey area: the campaign
    flown and its layout. Its storage nests beneath the licence rather than sitting beside it.
    """

    from mining_pipeline.config import PIPELINE_WORK_ROOT_ENV, load_config

    areas = Path(__file__).resolve().parents[1] / "config" / "areas"
    licence = load_config(areas / "nergui_undur.json")
    sant = load_config(areas / "nergui_undur-sant.json")

    # Identity is inherited, not restated.
    assert sant.project.name == licence.project.name
    assert sant.project.project_code == licence.project.project_code
    assert sant.target_epsg == licence.target_epsg
    assert sant.master_gpkg_layers == licence.master_gpkg_layers

    # The survey area contributes what is true only of itself.
    assert sant.survey_area is not None
    assert sant.survey_area.slug == "sant"
    assert licence.survey_area is None
    assert sant.phase05_survey.expected_block_count == 9
    assert licence.phase05_survey.expected_block_count == 23
    assert licence.phase05_survey.block_range == (1, 23)

    assert sant.storage_path.as_posix() == "nergui_undur/sant"
    assert licence.storage_path.as_posix() == "nergui_undur"

    monkeypatch.setenv(PIPELINE_WORK_ROOT_ENV, str(tmp_path))
    assert (
        load_config(areas / "nergui_undur-sant.json").project_root
        == tmp_path / "nergui_undur" / "sant"
    )
    assert load_config(areas / "nergui_undur.json").project_root == tmp_path / "nergui_undur"


def test_area_config_extends_must_resolve_to_a_sibling(tmp_path):
    from mining_pipeline.config import load_config

    areas = tmp_path / "config" / "areas"
    areas.mkdir(parents=True)
    orphan = areas / "orphan.json"
    orphan.write_text(json.dumps({"extends": "no-such-licence"}), encoding="utf8")
    with pytest.raises(FileNotFoundError, match="not beside it"):
        load_config(orphan)


#: Registered inputs whose owning phase deliberately does not claim them, with the reason. An
#: entry here is a recorded gap, not a dismissal: it keeps the input visible while making any
#: *other* input that falls through fail loudly.
KNOWN_UNCLAIMED_INPUTS = {
    79: (
        "Hand-interpreted 1:25,000 geology scan. Its methodology action is scan QA/QC, "
        "georeferencing and digitising - work that must happen before any phase can read it, "
        "via the AI georeferencing workflow it is not yet registered with. Phase 03's input set "
        "is additionally pinned as the sealed source-traceability contract, so claiming an input "
        "nothing processes would invalidate every record already sealed under it."
    ),
}


def test_every_registered_input_is_claimed_by_the_phase_that_owns_it():
    """The register names an owning phase per input; that phase must be about it.

    ``primary_phase`` is the register's statement of who owns an input and ``input_numbers`` is
    the phase's statement of what it is about. When they disagree an input falls through the
    pipeline: archived, audited, then accounted for by nobody, with nothing saying so.

    Input 79 is the one such case and is recorded above with its reason rather than silently
    tolerated. Closing it properly means registering the scan with the georeferencing workflow so
    a phase can genuinely consume it - not widening a set to cover a file nothing reads.
    """

    from mining_pipeline.config import load_config, load_register
    from mining_pipeline.pipeline import PHASE_CLASSES

    repository_root = Path(__file__).resolve().parents[1]
    config = load_config(repository_root / "config" / "areas" / "buduunkhad.json")
    register = load_register(config.register_path)

    declared: dict[str, set[int]] = {}
    for phase_class in PHASE_CLASSES:
        phase = phase_class()
        declared[phase.id] = set(phase.input_numbers)

    unclaimed = {
        record.no: record.primary_phase
        for record in register
        if record.primary_phase in declared
        and declared[record.primary_phase]
        and record.no not in declared[record.primary_phase]
    }
    assert set(unclaimed) == set(KNOWN_UNCLAIMED_INPUTS), (
        "a registered input is owned by a phase that does not claim it; either the phase should "
        "be about it or the gap must be recorded in KNOWN_UNCLAIMED_INPUTS with its reason: "
        f"{unclaimed}"
    )


def test_synthetic_fixtures_never_read_a_real_archive(project):
    """The test project must not inherit a machine's real data locations.

    An area config may declare absolute source paths — the raw archive it reads, the acquired
    campaign it processes — because a machine-wide environment variable is the wrong place for a
    fact about one licence. Those paths must not follow the config into a synthetic fixture: a
    test that silently reads the operator's real archive is testing the laptop, not the pipeline.
    """

    config, _register, work = project
    assert config.paths.raw_archive is None
    assert config.paths.phase05_source is None
    assert config.paths.phase10_magnetic_source is None
    assert config.paths.phase11_magnetic_source is None
    # Every resolved root stays inside the fixture's temporary directory.
    assert work in config.raw_root.parents or config.raw_root == work
    assert work in config.output_root.parents or config.output_root == work


def test_block_range_must_be_ascending():
    """A reversed range would silently reject every block in the zone it describes."""

    from pydantic import ValidationError

    from mining_pipeline.config import Phase05SurveyConfig

    assert Phase05SurveyConfig(block_range=(10, 24)).block_range == (10, 24)
    assert Phase05SurveyConfig().block_range is None
    with pytest.raises(ValidationError, match="ascending"):
        Phase05SurveyConfig(block_range=(24, 10))


def test_ortho_paths_resolve_from_project_base_and_legacy_settings_migrate(project):
    from mining_pipeline.config import ProjectConfig

    config, _register, work = project
    config.paths.phase05_ortho_preview_sources = {"L": Path("imagery/overview.tif")}
    assert config.phase05_ortho_preview_sources == {"L": config.base_dir / "imagery/overview.tif"}
    data = config.model_dump(context={"config_serialization_version": "v2"})
    data["phase05_survey"]["ortho_preview_sources"] = data["paths"].pop(
        "phase05_ortho_preview_sources"
    )
    migrated = ProjectConfig.model_validate(data)
    assert migrated.phase05_ortho_preview_sources == config.phase05_ortho_preview_sources
    serialized = migrated.model_dump(context={"config_serialization_version": "v2"})
    assert "ortho_preview_sources" not in serialized["phase05_survey"]
    assert serialized["paths"]["phase05_ortho_preview_sources"]
