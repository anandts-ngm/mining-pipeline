"""A file the licence declares is not acquisition is read as nothing, and only while it holds the
bytes the declaration was made on."""

from __future__ import annotations

import hashlib
import json

import pytest

from mining_pipeline.core.magnetics import acquisition, cache
from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError
from mining_pipeline.core.magnetics.not_acquisition import checked_not_acquisition, names_file

EPSG = 32648
COMPILATION = "KH-MAG-2025/02. Raw MagArrow Data/1. Raw_Data/0923-1101_raw_all.csv"
BASIS = (
    "the contractor's 1 Hz compilation of the campaign; its last day was copied from a file with "
    "two more columns than its header"
)
#: A table read as a survey when nothing declares it: its columns name a magnetic field.
TABLE = (
    "Time,Latitude,Longitude,Altitude,HeightOverEllipsoid,Mag\n0,46.1,104.2,2113.8,-50.8,58321\n"
)


def _write(path, payload: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def _sha256(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def campaign(tmp_path):
    root = tmp_path / "Khetsuu_Khutul"
    flight = _write(root / "KH-MAG-2025" / "1101" / "SRVY0-ACQU0 (1).magdata", b"MAGARROW" * 64)
    compilation = _write(root / COMPILATION, TABLE.encode())
    # Another table of the same kind in another folder, which no entry names.
    other = _write(
        root / "KH-MAG-2025" / "03. Exports" / "0923_raw.csv", (TABLE + "1,,,,,\n").encode()
    )
    return root, flight, compilation, other


def _declared(compilation, **changes):
    return [{"file": COMPILATION, "sha256": _sha256(compilation), "basis": BASIS, **changes}]


def test_a_declared_compilation_is_read_as_nothing_with_its_basis(campaign):
    root, flight, compilation, other = campaign

    undeclared = acquisition.discover_campaign(root)
    assert set(undeclared.survey) == {flight, compilation, other}

    inputs = acquisition.discover_campaign(root, not_acquisition=_declared(compilation))
    reason = f"{acquisition.NOT_READ_DECLARED}: {BASIS}"
    # Only the declared file moves: the flight and the undeclared table are read as before.
    assert set(inputs.survey) == {flight, other}
    assert dict(inputs.not_read) == {**dict(undeclared.not_read), compilation: reason}
    assert compilation not in inputs.consumed

    rows = acquisition.not_read_records(inputs)
    [row] = [row for row in rows if row["source_file"] == compilation.name]
    assert row["role"] == "not read"
    assert row["processing_disposition"] == "NOT_READ"
    assert row["not_read_reason"] == reason
    statement = acquisition.not_read_statement(rows)
    assert statement is not None
    assert f"{compilation.name} ({reason})" in statement


def test_a_declaration_hashes_only_the_files_it_names(campaign, monkeypatch):
    root, _flight, compilation, _other = campaign
    hashed = []
    real = acquisition.sha256_file

    def counting(path):
        hashed.append(path)
        return real(path)

    monkeypatch.setattr(acquisition, "sha256_file", counting)
    acquisition.discover_campaign(root)
    assert hashed == []
    acquisition.discover_campaign(root, not_acquisition=_declared(compilation))
    assert hashed == [compilation]


def test_a_declaration_with_other_bytes_is_refused(campaign):
    root, _flight, compilation, _other = campaign
    declared = _declared(compilation)
    # The file changed after the declaration was made: one more reading.
    compilation.write_bytes((TABLE + "1,46.1,104.2,2113.9,-50.8,58322\n").encode())
    with pytest.raises(MagneticCampaignError, match="holds bytes with SHA-256"):
        acquisition.discover_campaign(root, not_acquisition=declared)


def test_a_declared_file_that_is_absent_is_refused(campaign):
    root, _flight, compilation, _other = campaign
    declared = _declared(compilation)
    compilation.unlink()
    with pytest.raises(MagneticCampaignError, match="0923-1101_raw_all.csv, which is not under"):
        acquisition.discover_campaign(root, not_acquisition=declared)
    # A path names the file at that path, not one of the same name elsewhere.
    _write(root / "elsewhere" / compilation.name, TABLE.encode())
    with pytest.raises(MagneticCampaignError, match="which is not under"):
        acquisition.discover_campaign(root, not_acquisition=declared)


@pytest.mark.parametrize("basis", ["", "   \n"])
def test_a_declaration_without_its_basis_is_refused(campaign, basis):
    root, _flight, compilation, _other = campaign
    declared = _declared(compilation, basis=basis)
    with pytest.raises(MagneticCampaignError, match="without its basis"):
        acquisition.discover_campaign(root, not_acquisition=declared)
    with pytest.raises(MagneticCampaignError, match="without its basis"):
        CampaignSettings(target_epsg=EPSG, not_acquisition=declared)


def test_a_bare_name_names_every_file_of_that_name_and_each_must_hold_the_declared_bytes(
    campaign,
):
    root, flight, compilation, other = campaign
    declared = _declared(compilation, file=compilation.name.upper())
    copy = _write(root / "contractor copy" / compilation.name, compilation.read_bytes())
    inputs = acquisition.discover_campaign(root, not_acquisition=declared)
    assert set(inputs.survey) == {flight, other}
    assert {compilation, copy} <= set(inputs.ignored)

    copy.write_bytes((TABLE + "2,,,,,\n").encode())
    with pytest.raises(MagneticCampaignError, match="holds bytes with SHA-256"):
        acquisition.discover_campaign(root, not_acquisition=declared)


def test_a_declaration_overrides_a_derived_folder_s_reason(campaign):
    root, _flight, _compilation, _other = campaign
    levelled = _write(root / "Corrected" / "levelled.csv", TABLE.encode())
    declared = [{"file": "Corrected/levelled.csv", "sha256": _sha256(levelled), "basis": BASIS}]
    reasons = dict(acquisition.discover_campaign(root, not_acquisition=declared).not_read)
    assert reasons[levelled] == f"{acquisition.NOT_READ_DECLARED}: {BASIS}"


def test_a_file_named_by_two_entries_is_refused(campaign):
    root, _flight, compilation, _other = campaign
    declared = [*_declared(compilation), *_declared(compilation, file=compilation.name)]
    with pytest.raises(MagneticCampaignError, match="in more than one entry"):
        acquisition.discover_campaign(root, not_acquisition=declared)


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"sha256": "f50b6896"}, "not 64 hexadecimal digits"),
        ({"file": "../other licence/raw_all.csv"}, "neither a file name nor a path"),
        ({"file": "C:/MINING_PIPELINE_INPUTS/raw_all.csv"}, "neither a file name nor a path"),
        ({"file": "/raw_all.csv"}, "neither a file name nor a path"),
        ({"file": ""}, "neither a file name nor a path"),
        ({"rows": "1-3763"}, "unknown fields: rows"),
        ({"basis": None}, "needs basis as text"),
    ],
    ids=["short-sha", "leaves-root", "absolute", "rooted", "empty", "unknown-field", "no-basis"],
)
def test_a_malformed_declaration_is_refused(campaign, change, reason):
    _root, _flight, compilation, _other = campaign
    with pytest.raises(ValueError, match=reason):
        checked_not_acquisition(_declared(compilation, **change))


def test_a_declaration_is_held_as_its_checker_returns_it(campaign):
    _root, _flight, compilation, _other = campaign
    declared = _declared(
        compilation,
        file="KH-MAG-2025\\02. Raw MagArrow Data\\1. Raw_Data\\0923-1101_raw_all.csv",
        sha256=_sha256(compilation).upper(),
        basis=f"  {BASIS}\n",
    )
    [entry] = checked_not_acquisition(declared)
    assert entry == {"file": COMPILATION, "sha256": _sha256(compilation), "basis": BASIS}
    assert names_file(entry, COMPILATION.upper())
    assert not names_file(entry, f"copy/{COMPILATION}")
    with pytest.raises(ValueError, match="more than once"):
        checked_not_acquisition([*declared, *declared])


def test_no_declaration_leaves_discovery_settings_cache_keys_and_records_unchanged(campaign):
    root, _flight, compilation, _other = campaign
    assert acquisition.discover_campaign(root) == acquisition.discover_campaign(
        root, not_acquisition=()
    )

    plain = CampaignSettings(target_epsg=EPSG)
    assert CampaignSettings(target_epsg=EPSG, not_acquisition=[]) == plain
    assert "not_acquisition" not in plain.to_dict()

    declared = CampaignSettings(target_epsg=EPSG, not_acquisition=_declared(compilation))
    assert declared.not_acquisition == tuple(_declared(compilation))
    assert declared.to_dict()["not_acquisition"] == _declared(compilation)
    # It decides which files are read, never an inversion's numbers.
    assert cache.solver_settings(declared) == cache.solver_settings(plain)
    restored = CampaignSettings(**json.loads(json.dumps(declared.to_dict())))
    assert restored.to_dict() == declared.to_dict()
    assert restored.not_acquisition == declared.not_acquisition
    assert declared.for_kind("airborne").not_acquisition == declared.not_acquisition


def test_a_campaign_reads_the_declaration_from_its_settings(campaign, tmp_path):
    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.engine.workflows import magnetics

    root, _flight, compilation, _other = campaign
    settings = CampaignSettings(target_epsg=EPSG, not_acquisition=_declared(compilation))
    compilation.write_bytes(TABLE.encode() * 2)
    boundary = gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)], crs=EPSG)  # ty: ignore[no-matching-overload]
    with pytest.raises(MagneticCampaignError, match="holds bytes with SHA-256"):
        magnetics.process_campaign(
            source_root=root,
            output_dir=tmp_path / "output",
            cache_root=tmp_path / "cache",
            project_name="Khetsuu Khutul",
            data_prefix="KHKH",
            target_epsg=EPSG,
            boundary=boundary,
            dem_path=None,
            run_id="declared",
            settings=settings,
        )


def test_a_survey_kind_cannot_declare_a_file_for_itself(campaign):
    _root, _flight, compilation, _other = campaign
    with pytest.raises(MagneticCampaignError, match="ground_settings cannot set not_acquisition"):
        CampaignSettings(
            target_epsg=EPSG, ground_settings={"not_acquisition": _declared(compilation)}
        )


def _licence(project, **declarations):
    """The project's licence configuration with ``declarations`` added to its magnetic survey."""

    from mining_pipeline.config import load_config

    _cfg, _register, work = project
    path = work / "config" / "areas" / "buduunkhad.json"
    original = path.read_text(encoding="utf-8")
    document = json.loads(original)
    document["magnetic_survey"] = {**document.get("magnetic_survey", {}), **declarations}
    path.write_text(json.dumps(document), encoding="utf-8")
    try:
        return load_config(path)
    finally:
        path.write_text(original, encoding="utf-8")


def test_the_licence_declares_its_files_and_an_empty_declaration_keeps_its_identity(
    project, campaign
):
    from pydantic import ValidationError

    from mining_pipeline.pipeline import _project_configuration_identity

    _root, _flight, compilation, _other = campaign
    plain = _licence(project)
    empty = _licence(project, not_acquisition=[])
    assert _project_configuration_identity(empty) == _project_configuration_identity(plain)
    assert "not_acquisition" not in plain.model_dump(mode="json")["magnetic_survey"]
    assert "not_acquisition" not in empty.magnetic_survey.campaign_settings()

    declared = _licence(project, not_acquisition=_declared(compilation))
    assert declared.magnetic_survey.campaign_settings()["not_acquisition"] == _declared(compilation)
    assert _project_configuration_identity(declared) != _project_configuration_identity(plain)

    for declarations, reason in (
        ({"not_acquisition": _declared(compilation, basis=" ")}, "without its basis"),
        ({"not_acquisition": _declared(compilation) * 2}, "more than once"),
        ({"inversion_settings": {"not_acquisition": []}}, "cannot hold licence facts"),
    ):
        with pytest.raises(ValidationError, match=reason):
            _licence(project, **declarations)
