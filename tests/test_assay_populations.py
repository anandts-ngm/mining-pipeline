"""Laboratory soil assays as a surface population, and the one population each element is read from."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from mining_pipeline.core.geochemistry.assay_populations import (
    load_assay_spec,
    read_assay_population,
)
from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import (
    CampaignSpec,
    Contract,
    Population,
    Source,
    load_spec,
)
from mining_pipeline.core.geochemistry.surface_indicators import (
    SurfaceSpec,
    surface_indicators,
    surface_source_paths,
)
from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
from tests.helpers.assays import (
    STATIONS,
    background,
    certificate,
    channels,
    laboratory,
    molybdenum,
    position,
)

KRIGING = {
    "minimum_detections": 10,
    "pairs_per_bin": 11,
    "lag_m": 50.0,
    "max_distance_m": 400.0,
    "variogram": "spherical",
    "support_relative_variance": 0.9,
}


def _read(path: Path):
    spec = load_assay_spec(path, input_root=path.parent)
    return read_assay_population(spec, spec.population("soil"))


def test_a_result_below_detection_stays_censored_and_controls_never_become_stations(tmp_path):
    data = _read(laboratory(tmp_path))
    observations = data.observations.set_index(["sample_id", "element"])
    censored = observations.loc[("S5", "Mo")]
    assert bool(censored.censored) and np.isnan(censored.value_ppm)
    assert censored.detection_limit_ppm == pytest.approx(0.05)
    assert observations.loc[("S1", "Mo")].value_ppm > 0
    assert observations.loc[("S1", "Cu")].easting == pytest.approx(600000.0)
    assert set(data.observations.sample_id) == {f"S{n}" for n in range(1, STATIONS + 1)}
    assert len(data.observations[data.observations.element == "Au"]) == 1
    aside = data.tables["Set_Aside"].set_index("laboratory_id").reason
    assert "no parent" in aside["X1-SS"]
    assert "names no sample" in aside["Z9-SS"]
    assert data.facts["kinds"] == {"field": 60, "crm": 2, "blank": 1, "field_duplicate": 2}
    pairs = data.pairs.set_index(["comparison_kind", "element"])
    duplicate = pairs.loc[("field_duplicate", "Cu")]
    assert duplicate.original_id == "S31" and duplicate.rpd_pct == pytest.approx(0.0)
    replicate = pairs.loc[("laboratory_replicate", "Au")]
    assert (replicate.original_ppm, replicate.duplicate_ppm) == pytest.approx((0.003, 0.004))


def test_one_register_column_can_name_both_the_laboratory_and_the_sample_id(tmp_path):
    # A register whose field id is the id the laboratory reported names that column twice.
    path = laboratory(tmp_path)
    spec = json.loads(path.read_text(encoding="utf-8"))
    columns = spec["populations"][0]["sample_register"]["columns"]
    columns["sample_id"] = columns["laboratory_id"]
    path.write_text(json.dumps(spec), encoding="utf-8")

    data = _read(path)

    assert set(data.observations.sample_id) == {f"S{n}-SS" for n in range(1, STATIONS + 1)}
    assert set(data.observations.laboratory_id) == set(data.observations.sample_id)
    assert data.facts["kinds"]["field"] == 60


def _rewrite(path: Path, register=None, **declared) -> Path:
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec["populations"][0]["sample_register"].update(declared)
    path.write_text(json.dumps(spec), encoding="utf-8")
    if register is not None:
        frame = pd.read_excel(path.parent / "register.xlsx")
        register(frame).to_excel(path.parent / "register.xlsx", index=False)
    return path


def test_a_register_that_types_only_its_controls_declares_its_blank_kind(tmp_path):
    expected = _read(laboratory(tmp_path / "typed"))

    def controls_only(frame):
        # The kind column names each control's material and is blank on every soil row.
        named = frame.Material.where(frame.Type.isin(["CRM", "Blank"]), frame.Type)
        return frame.assign(Type=named.where(frame.Type.ne("Soil")))

    declared = {
        "kind_values": {
            "Standard 999x": "crm",
            "Blank 9z": "blank",
            "Duplicate": "field_duplicate",
        },
        "material_columns": ["Type"],
    }
    path = _rewrite(laboratory(tmp_path / "blank"), controls_only, **declared)
    # Without the declaration no kind names the routine samples.
    with pytest.raises(ValueError, match="routine sample"):
        _read(path)

    data = _read(_rewrite(path, blank_kind="field"))

    assert data.facts["kinds"] == expected.facts["kinds"]
    assert data.facts["register"]["blank_kind"] == "field"
    assert data.facts["controls"] == expected.facts["controls"]
    assert data.facts["batches"] == expected.facts["batches"]
    pd.testing.assert_frame_equal(data.observations, expected.observations)


def test_a_declared_respelling_joins_the_laboratory_ids_to_the_register(tmp_path):
    def unhyphenated(frame):
        return frame.assign(SGS_ID=frame.SGS_ID.str.replace(r"^S(\d+)-SS$", r"S\1SS", regex=True))

    path = _rewrite(laboratory(tmp_path), unhyphenated)
    assert _read(path).observations.empty

    rewrite = {"pattern": r"S(\d+)-SS", "replacement": r"S\1SS", "basis": "Synthetic"}
    data = _read(_rewrite(path, laboratory_id_rewrite=rewrite))

    assert set(data.observations.sample_id) == {f"S{n}" for n in range(1, STATIONS + 1)}
    assert set(data.observations.laboratory_id) == {f"S{n}SS" for n in range(1, STATIONS + 1)}
    record = data.facts["register"]["laboratory_id_rewrite"]
    assert record["respelled"]["S1-SS"] == "S1SS" and len(record["respelled"]) == STATIONS
    # A respelling onto an id the same certificate reports would merge two samples.
    merge = {"pattern": "Z9-SS", "replacement": "S1-SS", "basis": "Synthetic"}
    with pytest.raises(ValueError, match="merge"):
        _read(_rewrite(path, laboratory_id_rewrite=merge))


def test_a_declared_parent_rule_names_the_parent_a_register_leaves_out(tmp_path):
    expected = _read(laboratory(tmp_path / "parented"))

    def unparented(frame):
        return frame.assign(Type=frame.Type.where(frame.Parent.isna(), "Duplicate"), Parent=None)

    columns = {
        "laboratory_id": "SGS_ID",
        "sample_id": "Field_ID",
        "kind": "Type",
        "easting": "E",
        "northing": "N",
        "crs": "CRS",
    }
    path = _rewrite(laboratory(tmp_path / "ruled"), unparented, columns=columns)
    aside = _read(path).tables["Set_Aside"].set_index("laboratory_id").reason
    assert "no parent" in aside["D31-SS"]

    rule = {"pattern": r"D(\d+)", "replacement": r"S\1", "basis": "Synthetic"}
    data = _read(_rewrite(path, duplicate_parent_rule=rule))

    assert data.facts["duplicates"] == expected.facts["duplicates"]
    pd.testing.assert_frame_equal(data.pairs, expected.pairs)
    assert data.facts["register"]["duplicate_parent_rule"]["pattern"] == r"D(\d+)"
    # A duplicate the rule does not match stays without a parent.
    assert "no parent" in data.tables["Set_Aside"].set_index("laboratory_id").reason["X1-SS"]


def test_a_failing_control_sets_its_batch_aside_for_that_element_only(tmp_path):
    data = _read(laboratory(tmp_path, crm_copper="1200"))
    batches = data.tables["QC_Batches"].set_index(["job", "element"]).status
    assert batches[("UB000001", "Cu")] == "failed"
    assert batches[("UB000002", "Cu")] == "passed"
    assert batches[("UB000001", "Mo")] == "passed"
    copper = data.observations[data.observations.element == "Cu"]
    assert set(copper.sample_id) == {f"S{n}" for n in range(31, STATIONS + 1)}
    assert len(data.observations[data.observations.element == "Mo"]) == STATIONS
    aside = data.tables["Set_Aside"]
    reasons = aside[aside.element == "Cu"].reason
    assert len(reasons) == 30
    assert reasons.str.contains(
        "batch UB000001 fails QC for Cu by IC40A: C1 \\(999x\\) read 1200"
    ).all()


def test_a_second_successive_reading_beyond_2sd_on_one_side_fails_its_batch(tmp_path):
    """The material is certified at 1,000 ppm with a 2SD window of 950-1,050 and a 3SD window
    of 925-1,075. One reading between them only warns; the next batch's reading of the same
    material on the same side fails that batch by the Westgard 2-2s rule, and says so."""

    data = _read(laboratory(tmp_path / "run", crm_copper="1060", second_crm_copper="1065"))
    batches = data.tables["QC_Batches"].set_index(["job", "element"])
    assert batches.status[("UB000001", "Cu")] == "passed"
    assert batches.status[("UB000002", "Cu")] == "failed"
    assert batches.reason[("UB000002", "Cu")] == (
        "C2 (999x) read 1065 ppm against 1000 ppm certified, the second successive reading of "
        "the material beyond its 2SD window on one side (Westgard 2-2s rule)"
    )
    copper = data.tables["QC_Controls"].query("element == 'Cu' and kind == 'crm'")
    assert copper.verdict.tolist() == ["WARNING", "FAIL"]
    assert "(C1) both lie above" in copper.criterion.iloc[1]
    assert set(data.observations.sample_id[data.observations.element == "Cu"]) == {
        f"S{n}" for n in range(1, 31)
    }
    # Readings on opposite sides are scatter, and one reading alone is a warning.
    for name, second in (("alternating", "940"), ("single", "1000")):
        data = _read(laboratory(tmp_path / name, crm_copper="1060", second_crm_copper=second))
        batches = data.tables["QC_Batches"]
        assert set(batches.status[batches.element == "Cu"]) == {"passed"}
        assert len(data.observations[data.observations.element == "Cu"]) == STATIONS


def test_a_reference_material_read_below_detection_fails_its_batch(tmp_path):
    data = _read(laboratory(tmp_path, crm_copper="<0.5"))
    batch = data.tables["QC_Batches"].set_index(["job", "element"]).loc[("UB000001", "Cu")]
    assert batch.status == "failed"
    assert "C1 (999x) read <0.5 ppm against 1000 ppm certified" in batch.reason


def test_a_blank_fails_its_batch_on_contamination_and_not_on_noise(tmp_path):
    data = _read(laboratory(tmp_path / "high", blank={"Mo": "30", "Zn": "2"}))
    batches = data.tables["QC_Batches"].set_index(["job", "element"])
    # Mo is certified at four times its limit in this blank, which would leave it judging
    # nothing as a reference material; a blank is judged on what it carries.
    assert batches.loc[("UB000001", "Mo")].status == "failed"
    assert "B1 (9z) read 30 ppm above its contamination ceiling of 0.275 ppm" in (
        batches.loc[("UB000001", "Mo")].reason
    )
    assert len(data.observations[data.observations.element == "Mo"]) == 30
    # Zn is certified below 0.5 ppm with a 1 ppm limit: 2 ppm lies within three limits.
    assert batches.loc[("UB000001", "Zn")].status == "passed"
    assert batches.loc[("UB000001", "Zn")].reason == (
        "1 reference reading(s) within their 3SD windows; "
        "1 blank reading(s) within their contamination ceilings"
    )
    zinc = _read(laboratory(tmp_path / "zinc", blank={"Zn": "5"}))
    statuses = zinc.tables["QC_Batches"].set_index(["job", "element"]).status
    assert statuses[("UB000001", "Zn")] == "failed"


def _reviewed(basis="Reviewed", jobs=("UB000001",), methods=("IC40A",), readings=(1150, 1250)):
    return {"basis": basis, "jobs": list(jobs), "methods": list(methods), "readings_ppm": readings}


def test_an_accepted_failure_excuses_only_the_material_it_names(tmp_path):
    named = {"Cu": {"999x": _reviewed()}}
    data = _read(laboratory(tmp_path / "named", crm_copper="1200", accepted=named))
    failure = data.facts["batches"]["failures"][0]
    assert (failure["job"], failure["element"], failure["status"]) == (
        "UB000001",
        "Cu",
        "failure accepted",
    )
    assert failure["accepted_basis"] == "Reviewed"
    assert len(data.observations[data.observations.element == "Cu"]) == STATIONS
    other = {"Cu": {"9z": _reviewed("The blank's copper offset")}}
    data = _read(laboratory(tmp_path / "other", crm_copper="1200", accepted=other))
    statuses = data.tables["QC_Batches"].set_index(["job", "element"]).status
    assert statuses[("UB000001", "Cu")] == "failed"


def test_an_accepted_failure_is_read_as_the_element_and_material_it_spells(tmp_path):
    spelled = {" CU ": {" 999X ": _reviewed(jobs=(" ub000001 ",), methods=("ic40a",))}}
    data = _read(laboratory(tmp_path / "spelled", crm_copper="1200", accepted=spelled))
    statuses = data.tables["QC_Batches"].set_index(["job", "element"]).status
    assert statuses[("UB000001", "Cu")] == "failure accepted"
    assert data.facts["accepted_failures"] == {
        "Cu": {
            "999x": {
                "basis": "Reviewed",
                "jobs": ["UB000001"],
                "methods": ["IC40A"],
                "readings_ppm": [1150.0, 1250.0],
            }
        }
    }
    with pytest.raises(ValueError, match=r"element\(s\) \['Ni'\]"):
        _read(laboratory(tmp_path / "element", accepted={"Ni": {"999x": _reviewed()}}))
    with pytest.raises(ValueError, match=r"material\(s\) \['77a'\]"):
        _read(laboratory(tmp_path / "material", accepted={"Cu": {"77a": _reviewed()}}))
    twice = {"Cu": {"999x": _reviewed()}, "CU": {"9z": _reviewed("Reviewed again")}}
    with pytest.raises(ValidationError, match="names Cu twice"):
        _read(laboratory(tmp_path / "twice", accepted=twice))


def test_an_acceptance_excuses_only_the_jobs_methods_and_readings_it_reviewed(tmp_path):
    """CHEM-08: a reason written for one excursion must not excuse a larger one, another job's
    or another method's."""

    accepted = {"Cu": {"999x": _reviewed()}}

    def statuses(folder, **readings):
        data = _read(laboratory(tmp_path / folder, accepted=accepted, **readings))
        return data, data.tables["QC_Batches"].set_index(["job", "element"])

    data, batches = statuses("reviewed", crm_copper="1200")
    assert batches.status[("UB000001", "Cu")] == "failure accepted"
    assert batches.accepted_basis[("UB000001", "Cu")] == "Reviewed"
    assert len(data.observations[data.observations.element == "Cu"]) == STATIONS

    # The same material ten times further out, in the reviewed job: not what was reviewed.
    _, batches = statuses("larger", crm_copper="12000")
    assert batches.status[("UB000001", "Cu")] == "failed"
    assert "outside the readings its acceptance reviewed" in batches.reason[("UB000001", "Cu")]

    # The same excursion in a job the acceptance did not review.
    _, batches = statuses("later", crm_copper="1200", second_crm_copper="1200")
    assert batches.status[("UB000001", "Cu")] == "failure accepted"
    assert batches.status[("UB000002", "Cu")] == "failed"
    assert "job UB000002" in batches.reason[("UB000002", "Cu")]

    # Another method of the same element.
    accepted["Cu"]["999x"] = _reviewed(methods=("ICP90A",))
    _, batches = statuses("method", crm_copper="1200")
    assert batches.status[("UB000001", "Cu")] == "failed"
    assert "method IC40A" in batches.reason[("UB000001", "Cu")]


@pytest.mark.parametrize(
    ("declared", "message"),
    [
        ("Reviewed", "the jobs, methods and readings"),
        (_reviewed(jobs=()), "the jobs, methods and readings"),
        (_reviewed(methods=()), "the jobs, methods and readings"),
        (_reviewed(basis=" "), "basis"),
        (_reviewed(readings=(1250, 1150)), "readings_ppm"),
        (_reviewed(readings=(-1, 1250)), "readings_ppm"),
    ],
)
def test_an_acceptance_that_does_not_bind_what_it_reviewed_is_refused(tmp_path, declared, message):
    with pytest.raises(ValidationError, match=message):
        _read(laboratory(tmp_path, accepted={"Cu": {"999x": declared}}))


def test_an_acceptance_that_matches_no_failure_is_reported_unused(tmp_path):
    accepted = {
        "Cu": {"999x": _reviewed(), "9z": _reviewed("The blank's copper offset")},
        "Zn": {"9z": _reviewed("x")},
    }
    data = _read(laboratory(tmp_path, crm_copper="1200", accepted=accepted))
    statuses = data.tables["QC_Batches"].set_index(["job", "element"]).status
    assert statuses[("UB000001", "Cu")] == "failure accepted"
    assert data.facts["unused_accepted_failures"] == {"Cu": ["9z"], "Zn": ["9z"]}


def test_a_control_judges_only_the_routine_results_of_its_own_method(tmp_path):
    # C1 is also read for copper by an ore-grade method that read no routine sample, and fails
    # there. The routine copper is all IC40A, so only C1's IC40A reading judges it.
    data = _read(laboratory(tmp_path, ore_grade={"C1-SS": "1200"}))
    controls = data.tables["QC_Controls"]
    ore = controls[(controls.sample_id == "C1") & (controls.method == "ICP90A")]
    assert ore.verdict.tolist() == ["FAIL"]
    batches = data.tables["QC_Batches"].set_index(["job", "element", "method"]).status
    assert batches[("UB000001", "Cu", "IC40A")] == "passed"
    assert ("UB000001", "Cu", "ICP90A") not in batches.index
    assert len(data.observations[data.observations.element == "Cu"]) == STATIONS
    assert data.facts["batches"]["failures"] == []


def test_certified_values_may_come_from_several_tables_but_never_twice(tmp_path):
    # A certificate transcribed later is a table of its own beside the first, never an edit.
    path = laboratory(tmp_path)
    certified = pd.read_excel(tmp_path / "certified.xlsx")
    certified[certified.CRM.eq("OREAS 999x")].to_excel(tmp_path / "first.xlsx", index=False)
    certified[certified.CRM.eq("OREAS 9z")].to_excel(tmp_path / "later.xlsx", index=False)
    spec = json.loads(path.read_text(encoding="utf-8"))
    single = spec["certified_values"]
    spec["certified_values"] = [single | {"path": "first.xlsx"}, single | {"path": "later.xlsx"}]
    path.write_text(json.dumps(spec), encoding="utf-8")

    data = _read(path)

    assert set(data.facts["certified_values"]["materials"]) == {"999x", "9z"}
    assert [Path(t["path"]).name for t in data.facts["certified_values"]["tables"]] == [
        "first.xlsx",
        "later.xlsx",
    ]
    single_table = _read(laboratory(tmp_path / "one")).tables["QC_Controls"]
    assert data.tables["QC_Controls"].verdict.tolist() == single_table.verdict.tolist()

    spec["certified_values"].append(single)
    path.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(ValueError, match="more than once"):
        _read(path)


def _declare(path: Path, **group) -> None:
    spec = json.loads(path.read_text(encoding="utf-8"))
    register = spec["populations"][0]["sample_register"]
    register["declared_controls"] = [
        {"kind": "blank", "material": "9z", "basis": "Reads as the blank 9z."} | group
    ]
    path.write_text(json.dumps(spec), encoding="utf-8")


def test_a_control_the_register_does_not_list_can_be_declared_with_its_basis(tmp_path):
    path = laboratory(tmp_path)
    _declare(path, laboratory_ids=["Z9-SS"])

    data = _read(path)

    aside = data.tables["Set_Aside"].laboratory_id.tolist()
    assert "Z9-SS" not in aside
    z9 = data.tables["QC_Controls"].query("sample_id == 'Z9-SS'")
    assert set(z9.code) == {"9z"} and set(z9.kind) == {"blank"}
    assert data.facts["register"]["declared_controls"][0]["laboratory_ids"] == ["Z9-SS"]
    assert "Z9-SS" not in set(data.observations.laboratory_id)


@pytest.mark.parametrize(
    ("group", "message"),
    [
        ({"laboratory_ids": ["C1-SS"]}, "listed by the register"),
        ({"laboratory_ids": ["Q7-SS"]}, "have no result"),
        ({"laboratory_ids": ["Z9-SS"], "material": "123q"}, "no certified values"),
    ],
)
def test_a_declared_control_must_be_unlisted_reported_and_certified(tmp_path, group, message):
    path = laboratory(tmp_path)
    _declare(path, **group)

    with pytest.raises(ValueError, match=message):
        _read(path)


def test_an_ore_grade_reassay_stands_for_a_routine_result_over_range(tmp_path):
    path = laboratory(tmp_path, ore_grade={"S3-SS": "46100", "S4-SS": "52"})
    certificate = tmp_path / "UB000001.CSV"
    lines = certificate.read_text(encoding="cp1252").splitlines()
    for number, line in enumerate(lines):
        if line.startswith('"S3-SS",'):
            fields = line.split(",")
            fields[1] = '">10000"'
            lines[number] = ",".join(fields)
    certificate.write_text("\n".join(lines) + "\n", encoding="cp1252")

    data = _read(path)

    copper = data.observations[data.observations.element == "Cu"].set_index("sample_id")
    assert (copper.method["S3"], copper.value_ppm["S3"]) == ("ICP90A", pytest.approx(46100.0))
    assert "IC40A >10,000 ppm" in copper.selection_basis["S3"]
    assert copper.selection_basis["S5"] == "the only result of its element"
    # S4's in-range IC40A result and its ore-grade result disagree with no bound to settle them.
    assert "S4" not in copper.index
    aside = data.tables["Set_Aside"]
    assert (
        aside[(aside.sample_id == "S4") & (aside.element == "Cu")]
        .reason.str.contains("ambiguous_method")
        .all()
    )
    assert not ((aside.sample_id == "S3") & (aside.element == "Cu")).any()
    (reassay,) = data.facts["ore_grade_reassays"]
    assert reassay["sample_id"] == "S3" and reassay["method"] == "ICP90A"
    assert reassay["replaces"] == [{"method": "IC40A", "job": "UB000001", "raw_value": ">10000"}]
    # Its fence and screen are the routine method's: S3 enters IC40A's fence over range at the
    # 10,000 ppm ceiling, and that reading places it above the fence.
    from mining_pipeline.core.geochemistry.assay_populations import element_fences, screen_results

    fences = element_fences(data.observations)
    cu = fences[fences.element == "Cu"]
    assert cu.method.tolist() == ["IC40A"] and cu.over_range.tolist() == [1]
    assert cu.results.tolist() == [STATIONS - 1]
    screened = screen_results(data.observations, fences)
    s3 = (data.observations.sample_id == "S3") & (data.observations.element == "Cu")
    assert screened[s3].tolist() == [True]
    assert data.observations[s3].value_ppm.tolist() == pytest.approx([46100.0])


def test_a_field_duplicate_is_paired_with_its_parent_by_the_same_method(tmp_path):
    # D31 is also read for copper by the ore-grade method, which never read its parent S31.
    data = _read(laboratory(tmp_path, ore_grade={"D31-SS": "500"}))
    pairs = data.pairs[
        (data.pairs.comparison_kind == "field_duplicate") & (data.pairs.element == "Cu")
    ]
    assert pairs.method.tolist() == ["IC40A"]
    assert pairs.rpd_pct.tolist() == pytest.approx([0.0])


def test_a_screen_fire_assay_gives_its_total_and_no_laboratory_replicates(tmp_path):
    """A screen fire assay's calculated total is the sample's gold; its fraction assays are
    parts of the sample, not repeats of that result."""

    path = laboratory(tmp_path)
    screen = [
        ("Wt", "SCR32", "0.01", "0", "G"),
        ("+75µm", "SCR32", "0.01", "0", "G"),
        ("+75µm", "SCR32", "0.01", "0", "%"),
        ("Au(+75)", "FAS30K", "0.01", "1000", "PPM"),
        ("Au(-75)", "FAS30K", "0.01", "1000", "PPM"),
        ("Au-75 (1)", "FAS30K", "0.01", "1000", "PPM"),
        ("Au-75 (2)", "FAS30K", "0.01", "1000", "PPM"),
        ("Au(Calc)", "FAS30K", "0.01", "1000", "PPM"),
    ]
    values = ["500", "20.00", "4.00", "12.4", "0.85", "0.80", "0.90", "1.31"]
    certificate(tmp_path / "UB000003.CSV", "UB000003", [("S7-SS", values)], screen)
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec["populations"][0]["certificates"].append("UB000003.CSV")
    path.write_text(json.dumps(spec), encoding="utf-8")

    data = _read(path)

    gold = data.observations.set_index(["sample_id", "element"]).loc[("S7", "Au")]
    assert (gold.value_ppm, gold.method) == (pytest.approx(1.31), "FAS30K")
    assert not data.pairs.job.eq("UB000003").any()
    assert data.pairs.comparison_kind.eq("laboratory_replicate").sum() == 1


def test_bounded_results_enter_the_fence_and_the_indicator_as_bounds(tmp_path):
    from mining_pipeline.core.geochemistry import geochem

    mo = molybdenum()
    mo[9], mo[19] = "<50", "<50"
    mo[29], mo[39] = ">20", ">0.5"
    laboratory(tmp_path, mo=mo)
    grid = VoxelGrid(origin=(599900.0, 5399900.0, 0.0), cell=50.0, shape=(12, 8, 2))
    surface = surface_indicators(
        _surface({"Mo": "lab"}, ("lab",)), grid, resolve=lambda value: tmp_path / value
    )
    report = surface["summary"]["elements"]["Mo"]
    detected = np.array([float(v) for v in mo if not v.startswith(("<", ">"))])
    limits = np.array([float(v[1:]) for v in mo if v.startswith("<")])
    ceilings = np.array([float(v[1:]) for v in mo if v.startswith(">")])
    censored_fence, _ = geochem.background_fence(np.r_[detected, ceilings], detection_limits=limits)
    detected_only, _ = geochem.background_fence(detected)
    assert censored_fence is not None and detected_only is not None
    assert report["fence_ppm"] == pytest.approx(censored_fence)
    assert abs(censored_fence - detected_only) > 0.01
    assert 0.5 < report["fence_ppm"] < 8
    assert (report["detected"], report["below_detection"], report["over_range"]) == (46, 12, 2)
    # The two results below a 50 ppm limit and the one over a 0.5 ppm ceiling could lie on
    # either side of the fence, so they leave the indicator; the one over 20 ppm is above it.
    assert report["samples"] == STATIONS - 3
    assert report["above_fence"] == 3


def _team_workbook(tmp_path: Path, copper: np.ndarray, zinc: np.ndarray) -> Path:
    files = np.arange(1, STATIONS + 1)
    positions = [position(int(n)) for n in files]
    located = pd.DataFrame(
        {
            "File #": files,
            "Дээжийн ID": [f"S{n}" for n in files],
            "Easting": [p[0] for p in positions],
            "Northing": [p[1] for p in positions],
            "Эх файл": "a.csv",
            "Sampling QA/QC": "Routine sample",
            "Cu": np.round(copper / 10_000, 5),
            "Zn": np.round(zinc / 10_000, 5),
        }
    )
    measured = located[["File #", "Эх файл", "Cu", "Zn"]].assign(Application="GeoExploration")
    with pd.ExcelWriter(tmp_path / "team.xlsx") as writer:
        located.to_excel(writer, sheet_name="located", index=False)
        measured.to_excel(writer, sheet_name="readings", index=False)
    source = Source(
        id="located",
        path=Path("team.xlsx"),
        sheet="located",
        measurement_sheet="readings",
        native_unit="%",
        unit_basis="Synthetic wt.% table",
    )
    campaign = CampaignSpec(
        name="Synthetic pXRF",
        epsg=32649,
        populations=(Population(id="soil", name="Soil", sources=(source,)),),
        elements=("Cu", "Zn"),
    )
    path = tmp_path / "pxrf.json"
    path.write_text(campaign.model_dump_json(exclude_defaults=True), encoding="utf-8")
    return path


def _surface(elements: dict[str, str], populations=("pxrf", "lab")) -> dict:
    declared = {
        "pxrf": {"pxrf_spec": "pxrf.json", "input_root": ".", "population": "soil"},
        "lab": {"assay_spec": "assays.json", "input_root": ".", "population": "soil"},
    }
    return {
        "populations": {key: declared[key] for key in populations},
        "elements": {
            element: {"population": population, "basis": "Synthetic"}
            for element, population in elements.items()
        },
        **KRIGING,
    }


def test_each_element_is_read_from_the_one_population_its_specification_names(tmp_path):
    assayed = background(1, 10.0)
    assayed[:3] = [200.0, 300.0, 250.0]
    screening = background(4, 10.0)
    screening[-3:] = [200.0, 300.0, 250.0]
    laboratory(tmp_path, cu=assayed)
    _team_workbook(tmp_path, screening, background(5, 40.0))
    grid = VoxelGrid(origin=(599900.0, 5399900.0, 0.0), cell=50.0, shape=(12, 8, 2))

    def resolve(value):
        return tmp_path / value

    surface = surface_indicators(
        _surface({"Cu": "lab", "Mo": "lab", "Zn": "pxrf"}), grid, resolve=resolve
    )
    reports = surface["summary"]["elements"]
    assert (reports["Cu"]["population"], reports["Cu"]["method"]) == ("lab", "laboratory assay")
    assert (reports["Zn"]["population"], reports["Zn"]["method"]) == ("pxrf", "pXRF")
    assert reports["Cu"]["above_fence"] == 3
    copper = surface["results"]["Cu"]["probability"]
    # The laboratory's anomaly lies at the grid's south-west corner, the pXRF one at its
    # north-east corner; only the laboratory speaks for copper.
    assert copper[2, 1] > copper[10, 6]
    molybdenum = reports["Mo"]
    assert molybdenum["below_detection"] == 10
    assert molybdenum["samples"] == STATIONS
    assert "10 results below detection left-censored" in molybdenum["fence_basis"]
    assert set(surface["summary"]["populations"]) == {"pxrf", "lab"}
    assert "Surface_lab_QC_Batches" in surface["tables"]
    assert "Surface_pxrf_QC_CRM" in surface["tables"]
    stations = surface["tables"]["Surface_pxrf_Samples"]
    assert "Zn_ppm" in stations and "Cu_ppm" not in stations

    pxrf_only = surface_indicators(_surface({"Cu": "pxrf"}, ("pxrf",)), grid, resolve=resolve)
    screened = pxrf_only["results"]["Cu"]["probability"]
    assert screened[10, 6] > screened[2, 1]

    bound = surface_source_paths(_surface({"Cu": "lab", "Zn": "pxrf"}), resolve)
    names = {path.name for path in bound}
    assert {"assays.json", "UB000001.CSV", "UB000002.CSV", "register.xlsx"} <= names
    assert {"certified.xlsx", "pxrf.json", "team.xlsx"} <= names


def test_a_surface_block_names_one_population_per_element_with_its_basis():
    block = _surface({"Cu": "lab", "Zn": "pxrf"})
    SurfaceSpec.model_validate(block)
    with pytest.raises(ValidationError, match="under 'elements'"):
        SurfaceSpec.model_validate(
            {"pxrf_spec": "a.json", "input_root": ".", "population": "soil", **KRIGING}
        )
    with pytest.raises(ValidationError, match="undeclared population"):
        SurfaceSpec.model_validate(_surface({"Cu": "lab", "Zn": "rock"}))
    with pytest.raises(ValidationError, match=r"\['pxrf'\] speak for no element"):
        SurfaceSpec.model_validate(_surface({"Cu": "lab"}))
    without_basis = _surface({"Cu": "lab", "Zn": "pxrf"})
    without_basis["elements"]["Cu"] = {"population": "lab"}
    with pytest.raises(ValidationError, match="basis"):
        SurfaceSpec.model_validate(without_basis)
    both = _surface({"Cu": "lab", "Zn": "pxrf"})
    both["populations"]["lab"]["pxrf_spec"] = "pxrf.json"
    with pytest.raises(ValidationError, match="one of pxrf_spec and assay_spec"):
        SurfaceSpec.model_validate(both)


def test_campaign_and_assay_specifications_share_one_frame_and_one_way_to_find_inputs(tmp_path):
    from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import PopulationSpec

    assays = load_assay_spec(laboratory(tmp_path))
    campaign = load_spec(_team_workbook(tmp_path, background(4, 10.0), background(5, 40.0)))
    for spec in (assays, campaign):
        assert isinstance(spec, PopulationSpec)
        assert spec.input_root == tmp_path.resolve()
        assert spec.resolve(Path("team.xlsx")) == tmp_path.resolve() / "team.xlsx"
        assert spec.population("soil").id == "soil"
        with pytest.raises(ValueError, match="has no population 'rock'"):
            spec.population("rock")
        geographic = spec.model_dump(mode="json", exclude_defaults=True) | {"epsg": 4326}
        with pytest.raises(ValidationError, match="projected CRS in metres"):
            type(spec).model_validate(geographic)
    assert issubclass(SurfaceSpec, Contract)


def test_a_register_must_declare_every_role_and_material_it_uses(tmp_path):
    path = laboratory(tmp_path)
    document = json.loads(path.read_text(encoding="utf-8"))
    register = document["populations"][0]["sample_register"]
    register["kind_values"].pop("Duplicate")
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match=r"kind\(s\) \['Duplicate'\] are not declared"):
        _read(path)
    register["kind_values"]["Duplicate"] = "field_duplicate"
    register["materials"]["Blank 9z"] = "9y"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match=r"materials \['9y'\] have no certified values"):
        _read(path)


def test_an_ore_grade_result_replacing_several_routine_results_joins_one_fence():
    """Two over-range routine results of one sample, in two jobs or by two methods, leave its
    ore-grade result one routine method and ceiling to be fenced as."""

    from mining_pipeline.core.geochemistry.assay_populations import replaced_routine

    replaced = pd.DataFrame(
        {
            "laboratory_id": ["S3-SS", "S3-SS", "S7-SS", "S7-SS"],
            "element": ["Cu", "Cu", "Cu", "Cu"],
            "method": ["IC40A", "IC40A", "IC40A", "ICP41"],
            "value_ppm": [10_000.0, 10_000.0, 10_000.0, 20_000.0],
        }
    )
    kept = pd.DataFrame(
        {"element": ["Cu"] * 5, "method": ["IC40A", "IC40A", "IC40A", "ICP41", "ICP90A"]}
    )

    choice = replaced_routine(replaced, kept)

    assert choice[("S3-SS", "Cu")] == ("IC40A", 10_000.0)
    # Cu is read by IC40A for most kept results, so S7's re-assay joins IC40A's fence.
    assert choice[("S7-SS", "Cu")] == ("IC40A", 10_000.0)


def test_a_trench_s_intervals_are_one_length_weighted_composite_and_its_fence_is_the_units(
    tmp_path,
):
    from mining_pipeline.core.geochemistry.runs import read_assay_run
    from mining_pipeline.engine.workflows.assay_process import execute

    execute(channels(tmp_path / "lab"), tmp_path / "out")
    out = tmp_path / "out"
    units = pd.read_csv(out / "Assay_Unit_Composites.csv")
    observations = pd.read_csv(out / "Assay_Observations.csv")
    copper = units[units.element == "Cu"].set_index("unit_id")
    assert sorted(copper.index) == [f"T{n}" for n in range(6)]
    # Each trench's copper is the length-weighted mean of its ten one-metre intervals.
    intervals = observations[observations.element == "Cu"]
    first = intervals[intervals.unit_id == "T0"]
    assert copper.loc["T0", "value_ppm"] == pytest.approx(first.value_ppm.mean())
    assert copper.loc["T0", "intervals"] == 10 and copper.loc["T0", "length_m"] == 10
    assert copper.loc["T0", "easting"] == pytest.approx(first.easting.mean())
    # A trench with molybdenum below detection is known only to lie below its upper bound.
    molybdenum = units[units.element == "Mo"].set_index("unit_id")
    partly = molybdenum[molybdenum.censored_share > 0]
    assert len(partly) and partly.censored.all() and partly.value_ppm.isna().all()
    assert (partly.detection_limit_ppm == partly.high_ppm).all()
    # Six units are too few for a fence, and an interval is screened against none.
    fences = pd.read_csv(out / "Assay_Fences.csv").set_index("element")
    assert fences.loc["Cu", "results"] == 6 and pd.isna(fences.loc["Cu", "threshold_ppm"])
    assert observations.anomalous.isna().all()
    summary = json.loads((out / "Assay_Summary.json").read_text(encoding="utf-8"))
    assert summary["populations"]["soil"]["support"] == "unit composites"
    (population,) = read_assay_run(out)
    assert sorted(population.samples.sample_id) == [f"T{n}" for n in range(6)]
    assert population.units["S1"] == "T0" and len(population.units) == 60


def test_an_interval_the_register_writes_wrongly_is_refused_until_corrected(tmp_path):
    # Sample 14 is written from 3.0 to 34.0 m, a slip for 3.0 to 4.0 m beside its 1 m length.
    path = channels(tmp_path, **{"14": (3.0, 34.0)})
    with pytest.raises(ValueError, match="S14 runs from 3 m to 34 m but is recorded 1 m long"):
        read_assay_population(load_assay_spec(path), load_assay_spec(path).populations[0])
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec["populations"][0]["sample_register"]["interval_corrections"] = {
        "S14": {"from_m": 3.0, "to_m": 4.0, "basis": "its length and its neighbours"}
    }
    path.write_text(json.dumps(spec), encoding="utf-8")
    loaded = load_assay_spec(path)
    data = read_assay_population(loaded, loaded.populations[0])
    corrected = data.observations[data.observations.sample_id == "S14"]
    assert set(corrected.from_m) == {3.0} and set(corrected.to_m) == {4.0}
    # An interval reaching into the next is refused too.
    overlapping = channels(tmp_path / "overlap", **{"15": (3.5, 4.5)})
    overlapping_spec = json.loads(overlapping.read_text(encoding="utf-8"))
    del overlapping_spec["populations"][0]["sample_register"]["columns"]["length_m"]
    overlapping.write_text(json.dumps(overlapping_spec), encoding="utf-8")
    loaded = load_assay_spec(overlapping)
    with pytest.raises(ValueError, match="overlaps the interval before it along T1"):
        read_assay_population(loaded, loaded.populations[0])


def test_an_interval_register_names_its_unit_from_and_to_together(tmp_path):
    path = channels(tmp_path)
    spec = json.loads(path.read_text(encoding="utf-8"))
    del spec["populations"][0]["sample_register"]["columns"]["to_m"]
    path.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(ValidationError, match="names all of"):
        load_assay_spec(path)


def _intervals(*rows):
    """Interval results of one unit: (from, to, value, censored, limit, over)."""

    return pd.DataFrame(
        [
            {
                "unit_id": "TR1",
                "sample_id": f"S{n}",
                "element": "Cu",
                "method": "IC40A",
                "from_m": start,
                "to_m": end,
                "value_ppm": value,
                "censored": censored,
                "detection_limit_ppm": limit,
                "over_limit": over,
                "easting": 0.0,
                "northing": 0.0,
            }
            for n, (start, end, value, censored, limit, over) in enumerate(rows)
        ]
    )


@pytest.mark.parametrize(
    ("rows", "low", "high", "censored", "over"),
    [
        # Fully measured: one value, both bounds on it.
        ([(0, 2, 4.0, False, 0.5, False), (2, 4, 8.0, False, 0.5, False)], 6.0, 6.0, False, False),
        # Below detection in part: between 1 and 1 + 2/2.
        ([(0, 2, 2.0, False, 0.5, False), (2, 4, 0.0, True, 2.0, False)], 1.0, 2.0, True, False),
        # Over range in part: at least (2 + 10) / 2, with no finite upper bound.
        ([(0, 2, 2.0, False, 0.5, False), (2, 4, 10.0, False, 0.5, True)], 6.0, None, False, True),
        # Both: at least (0 + 10) / 2, still open above.
        ([(0, 2, 0.0, True, 2.0, False), (2, 4, 10.0, False, 0.5, True)], 5.0, None, False, True),
        # Unequal lengths: (1 x 2 + 3 x 10) / 4.
        ([(0, 1, 2.0, False, 0.5, False), (1, 4, 10.0, False, 0.5, True)], 8.0, None, False, True),
    ],
)
def test_a_unit_composite_carries_the_bounds_its_intervals_leave_open(
    rows, low, high, censored, over
):
    """CHEM-11: a result over range is known only to lie above its ceiling, so a composite
    holding one has a lower bound and no finite upper bound."""

    from mining_pipeline.core.geochemistry.assay_populations import unit_composites

    composite = unit_composites(_intervals(*rows), minimum_coverage=0.5).iloc[0]
    assert composite.low_ppm == pytest.approx(low)
    if high is None:
        assert np.isnan(composite.high_ppm)
    else:
        assert composite.high_ppm == pytest.approx(high)
    assert bool(composite.censored) is censored and bool(composite.over_limit) is over
    if over:
        assert composite.value_ppm == pytest.approx(low)


def test_the_evidence_counts_the_results_that_rest_on_an_accepted_failure(tmp_path):
    """CHEM-08: an accepted failure lets its batch's results through, and the evidence they
    reach says how many they are, by population and element and target by target. Setting
    them aside is the alternative (``EvidenceSettings.accepted_failures_set_aside``), off by
    default."""

    from mining_pipeline.core.geochemistry.runs import read_assay_run
    from mining_pipeline.core.interpretation import deposit_evidence as evidence
    from mining_pipeline.engine.workflows.assay_process import execute
    from mining_pipeline.engine.workflows.deposit_hypotheses import EvidenceSettings, read_samples
    from tests.test_deposit_evidence import CUTS

    accepted = {"Cu": {"999x": _reviewed()}}
    execute(laboratory(tmp_path / "lab", crm_copper="1200", accepted=accepted), tmp_path / "out")
    (population,) = read_assay_run(tmp_path / "out")
    batches = population.batches.set_index(["job", "element"]).status
    assert batches[("UB000001", "Cu")] == "failure accepted"
    copper = population.values[population.values.element == "Cu"]
    observations = pd.read_csv(tmp_path / "out" / "Assay_Observations.csv")
    first = set(observations[observations.job == "UB000001"].sample_id)
    assert copper.accepted_failure.sum() == len(first & set(copper.sample_id)) == 30
    assert not population.values[population.values.element != "Cu"].accepted_failure.any()

    cuts = CUTS.kind_cuts("geochemistry")
    surface = read_samples([tmp_path / "out"], [], None, cuts, [])
    levels = surface.levels.set_index("element")
    assert levels.loc["Cu", "on_accepted_failure"] == 30
    assert levels.loc["Zn", "on_accepted_failure"] == 0
    assert levels.loc["Cu", "set_aside_on_accepted_failure"] == 0
    found = evidence.suite_levels(
        surface.soils[surface.soils.anomalous.notna()], {"copper": ["Cu"]}, cuts
    )
    copper_read = found["copper"].measure["elements"]["Cu"]
    assert copper_read["on_accepted_failure"] == 30
    assert copper_read["populations"]["assay/soil"]["on_accepted_failure"] == 30

    notes: list[str] = []
    aside = read_samples(
        [tmp_path / "out"],
        [],
        None,
        cuts,
        notes,
        settings=EvidenceSettings(accepted_failures_set_aside=True),
    )
    levels = aside.levels.set_index("element")
    assert levels.loc["Cu", "set_aside_on_accepted_failure"] == 30
    assert levels.loc["Cu", "results"] == len(copper) - 30
    assert not aside.soils.accepted_failure.any()
    assert any("accepted" in note for note in notes)
