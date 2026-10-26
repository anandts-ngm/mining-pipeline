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

STATIONS = 60
ANALYTES = [
    ("Cu", "IC40A", "0.5", "10000", "PPM"),
    ("Mo", "IC40M", "0.05", "10000", "PPM"),
    ("Zn", "IC40A", "1", "10000", "PPM"),
    ("Au", "FAE303", "1", "10000", "PPB"),
    ("Au(R)", "FAE303", "1", "10000", "PPB"),
]
ORE_GRADE = ("Cu", "ICP90A", "10", "100000", "PPM")
KRIGING = {
    "minimum_detections": 10,
    "pairs_per_bin": 11,
    "lag_m": 50.0,
    "max_distance_m": 400.0,
    "variogram": "spherical",
    "support_relative_variance": 0.9,
}


def _position(number: int) -> tuple[float, float]:
    return 600000.0 + 50.0 * ((number - 1) % 10), 5400000.0 + 50.0 * ((number - 1) // 10)


def _background(seed: int, centre: float) -> np.ndarray:
    return np.round(np.random.default_rng(seed).lognormal(np.log(centre), 0.3, STATIONS), 2)


def _certificate(
    path: Path, job: str, rows: list[tuple[str, list[str]]], analytes=tuple(ANALYTES)
) -> None:
    def line(label, values):
        return ",".join([f'"{label}"', *(f'"{value}"' for value in values)])

    lines = [
        f'"{job}      3              42"',
        "Received 01-Aug-26,",
        "Reported 05-Aug-26,",
        line("999", [a[0] for a in analytes]),
        line("METHOD", [a[1] for a in analytes]),
        line("LDETECTION", [a[2] for a in analytes]),
        line("UDETECTION", [a[3] for a in analytes]),
        line("UNITS", [a[4] for a in analytes]),
        *(",".join([f'"{sample}"', *values]) for sample, values in rows),
    ]
    path.write_text("\n".join(lines) + "\n", encoding="cp1252")


def _molybdenum() -> list[str]:
    mo = [f"{value:g}" for value in _background(2, 1.0)]
    mo[:2] = ["8", "9"]
    for number in (5, 15, 25, 35, 45, 55, 6, 16, 26, 36):
        mo[number - 1] = "<0.05"
    return mo


def _laboratory(
    tmp_path: Path,
    *,
    cu=None,
    mo=None,
    crm_copper="1000",
    blank=None,
    accepted=None,
    ore_grade=None,
) -> Path:
    """Two SGS batches of 30 soil samples each, with their controls, register and certificates.

    ``ore_grade`` adds a second copper method to both certificates, which reads only the
    laboratory ids it names, with the value given.
    """

    tmp_path.mkdir(parents=True, exist_ok=True)
    cu = _background(1, 10.0) if cu is None else cu
    mo = _molybdenum() if mo is None else mo
    blank = {"Cu": "5.2", "Mo": "0.2", "Zn": "2"} | (blank or {})
    zn = _background(3, 40.0)
    soil = {
        number: [f"{cu[number - 1]:g}", mo[number - 1], f"{zn[number - 1]:g}", "-", "-"]
        for number in range(1, STATIONS + 1)
    }
    soil[2][3:] = ["3", "4"]
    first = [(f"S{n}-SS", soil[n]) for n in range(1, 31)]
    first += [
        ("C1-SS", [crm_copper, "50", "300", "-", "-"]),
        ("B1-SS", [blank["Cu"], blank["Mo"], blank["Zn"], "-", "-"]),
        ("Z9-SS", ["9", "1", "40", "-", "-"]),
    ]
    second = [(f"S{n}-SS", soil[n]) for n in range(31, STATIONS + 1)]
    second += [
        ("C2-SS", ["1000", "51", "301", "-", "-"]),
        ("D31-SS", [soil[31][0], soil[31][1], soil[31][2], "-", "-"]),
        ("X1-SS", ["11", "1.1", "41", "-", "-"]),
    ]
    analytes = tuple(ANALYTES)
    if ore_grade is not None:
        analytes += (ORE_GRADE,)
        first = [(label, [*values, ore_grade.get(label, "-")]) for label, values in first]
        second = [(label, [*values, ore_grade.get(label, "-")]) for label, values in second]
    _certificate(tmp_path / "UB000001.CSV", "UB000001", first, analytes)
    _certificate(tmp_path / "UB000002.CSV", "UB000002", second, analytes)

    rows = []
    for number in range(1, STATIONS + 1):
        easting, northing = _position(number)
        rows.append(
            {
                "SGS_ID": f"S{number}-SS",
                "Field_ID": f"S{number}",
                "Type": "Soil",
                "E": easting,
                "N": northing,
                "CRS": "EPSG:32649",
            }
        )
    rows += [
        {"SGS_ID": "C1-SS", "Field_ID": "C1", "Type": "CRM", "Material": "Standard 999x"},
        {"SGS_ID": "C2-SS", "Field_ID": "C2", "Type": "CRM", "Material": "Standard 999x"},
        {"SGS_ID": "B1-SS", "Field_ID": "B1", "Type": "Blank", "Material": "Blank 9z"},
        {"SGS_ID": "D31-SS", "Field_ID": "D31", "Type": "Soil", "Parent": "S31"},
        {"SGS_ID": "X1-SS", "Field_ID": "X1", "Type": "Duplicate"},
        {"Field_ID": "S99", "Type": "Soil", "E": 600000.0, "N": 5400500.0},
    ]
    pd.DataFrame(rows).to_excel(tmp_path / "register.xlsx", index=False)
    pd.DataFrame(
        [
            ("OREAS 999x", "Cu", "ppm", 1000, False, 950, 1050),
            ("OREAS 999x", "Mo", "ppm", 50, False, 45, 55),
            ("OREAS 999x", "Zn", "ppm", 300, False, 280, 320),
            ("OREAS 9z", "Cu", "ppm", 5, False, 4, 6),
            ("OREAS 9z", "Mo", "ppm", 0.2, False, 0.15, 0.25),
            ("OREAS 9z", "Zn", "ppm", 0.5, True, None, None),
        ],
        columns=["CRM", "Element", "Unit", "Value", "Bounded", "Low", "High"],
    ).to_excel(tmp_path / "certified.xlsx", index=False)
    spec = {
        "schema_version": 1,
        "name": "Synthetic soil assays",
        "epsg": 32649,
        "certified_values": {
            "path": "certified.xlsx",
            "columns": {
                "code": "CRM",
                "element": "Element",
                "unit": "Unit",
                "value": "Value",
                "bounded": "Bounded",
                "low": "Low",
                "high": "High",
            },
        },
        "certified_code_prefix": "OREAS",
        "judging_detection_multiple": 5.0,
        "judging_basis": "Synthetic",
        "blank_detection_multiple": 3.0,
        "blank_basis": "Synthetic",
        "populations": [
            {
                "id": "soil",
                "name": "Soil",
                "certificates": ["UB000001.CSV", "UB000002.CSV"],
                "sample_register": {
                    "path": "register.xlsx",
                    "columns": {
                        "laboratory_id": "SGS_ID",
                        "sample_id": "Field_ID",
                        "kind": "Type",
                        "parent_id": "Parent",
                        "easting": "E",
                        "northing": "N",
                        "crs": "CRS",
                    },
                    "kind_values": {
                        "Soil": "field",
                        "CRM": "crm",
                        "Blank": "blank",
                        "Duplicate": "field_duplicate",
                    },
                    "material_columns": ["Material"],
                    "materials": {"Standard 999x": "999x", "Blank 9z": "9z"},
                    "basis": "Synthetic register",
                },
                "accepted_failures": accepted or {},
            }
        ],
    }
    path = tmp_path / "assays.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def _read(path: Path):
    spec = load_assay_spec(path, input_root=path.parent)
    return read_assay_population(spec, spec.population("soil"))


def test_a_result_below_detection_stays_censored_and_controls_never_become_stations(tmp_path):
    data = _read(_laboratory(tmp_path))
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


def test_a_failing_control_sets_its_batch_aside_for_that_element_only(tmp_path):
    data = _read(_laboratory(tmp_path, crm_copper="1200"))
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


def test_a_reference_material_read_below_detection_fails_its_batch(tmp_path):
    data = _read(_laboratory(tmp_path, crm_copper="<0.5"))
    batch = data.tables["QC_Batches"].set_index(["job", "element"]).loc[("UB000001", "Cu")]
    assert batch.status == "failed"
    assert "C1 (999x) read <0.5 ppm against 1000 ppm certified" in batch.reason


def test_a_blank_fails_its_batch_on_contamination_and_not_on_noise(tmp_path):
    data = _read(_laboratory(tmp_path / "high", blank={"Mo": "30", "Zn": "2"}))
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
    zinc = _read(_laboratory(tmp_path / "zinc", blank={"Zn": "5"}))
    statuses = zinc.tables["QC_Batches"].set_index(["job", "element"]).status
    assert statuses[("UB000001", "Zn")] == "failed"


def test_an_accepted_failure_excuses_only_the_material_it_names(tmp_path):
    named = {"Cu": {"999x": "Reviewed"}}
    data = _read(_laboratory(tmp_path / "named", crm_copper="1200", accepted=named))
    failure = data.facts["batches"]["failures"][0]
    assert (failure["job"], failure["element"], failure["status"]) == (
        "UB000001",
        "Cu",
        "failure accepted",
    )
    assert failure["accepted_basis"] == "Reviewed"
    assert len(data.observations[data.observations.element == "Cu"]) == STATIONS
    other = {"Cu": {"9z": "The blank's copper offset"}}
    data = _read(_laboratory(tmp_path / "other", crm_copper="1200", accepted=other))
    statuses = data.tables["QC_Batches"].set_index(["job", "element"]).status
    assert statuses[("UB000001", "Cu")] == "failed"


def test_an_accepted_failure_is_read_as_the_element_and_material_it_spells(tmp_path):
    spelled = {" CU ": {" 999X ": "Reviewed"}}
    data = _read(_laboratory(tmp_path / "spelled", crm_copper="1200", accepted=spelled))
    statuses = data.tables["QC_Batches"].set_index(["job", "element"]).status
    assert statuses[("UB000001", "Cu")] == "failure accepted"
    assert data.facts["accepted_failures"] == {"Cu": {"999x": "Reviewed"}}
    with pytest.raises(ValueError, match=r"element\(s\) \['Ni'\]"):
        _read(_laboratory(tmp_path / "element", accepted={"Ni": {"999x": "Not assayed"}}))
    with pytest.raises(ValueError, match=r"material\(s\) \['77a'\]"):
        _read(_laboratory(tmp_path / "material", accepted={"Cu": {"77a": "Never inserted"}}))
    twice = {"Cu": {"999x": "Reviewed"}, "CU": {"9z": "Reviewed again"}}
    with pytest.raises(ValidationError, match="names Cu twice"):
        _read(_laboratory(tmp_path / "twice", accepted=twice))


def test_an_acceptance_that_matches_no_failure_is_reported_unused(tmp_path):
    accepted = {"Cu": {"999x": "Reviewed", "9z": "The blank's copper offset"}, "Zn": {"9z": "x"}}
    data = _read(_laboratory(tmp_path, crm_copper="1200", accepted=accepted))
    statuses = data.tables["QC_Batches"].set_index(["job", "element"]).status
    assert statuses[("UB000001", "Cu")] == "failure accepted"
    assert data.facts["unused_accepted_failures"] == {"Cu": ["9z"], "Zn": ["9z"]}


def test_a_control_judges_only_the_routine_results_of_its_own_method(tmp_path):
    # C1 is also read for copper by an ore-grade method that read no routine sample, and fails
    # there. The routine copper is all IC40A, so only C1's IC40A reading judges it.
    data = _read(_laboratory(tmp_path, ore_grade={"C1-SS": "1200"}))
    controls = data.tables["QC_Controls"]
    ore = controls[(controls.sample_id == "C1") & (controls.method == "ICP90A")]
    assert ore.verdict.tolist() == ["FAIL"]
    batches = data.tables["QC_Batches"].set_index(["job", "element", "method"]).status
    assert batches[("UB000001", "Cu", "IC40A")] == "passed"
    assert ("UB000001", "Cu", "ICP90A") not in batches.index
    assert len(data.observations[data.observations.element == "Cu"]) == STATIONS
    assert data.facts["batches"]["failures"] == []


def test_a_field_duplicate_is_paired_with_its_parent_by_the_same_method(tmp_path):
    # D31 is also read for copper by the ore-grade method, which never read its parent S31.
    data = _read(_laboratory(tmp_path, ore_grade={"D31-SS": "500"}))
    pairs = data.pairs[
        (data.pairs.comparison_kind == "field_duplicate") & (data.pairs.element == "Cu")
    ]
    assert pairs.method.tolist() == ["IC40A"]
    assert pairs.rpd_pct.tolist() == pytest.approx([0.0])


def test_bounded_results_enter_the_fence_and_the_indicator_as_bounds(tmp_path):
    from mining_pipeline.core.geochemistry import geochem

    mo = _molybdenum()
    mo[9], mo[19] = "<50", "<50"
    mo[29], mo[39] = ">20", ">0.5"
    _laboratory(tmp_path, mo=mo)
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
    positions = [_position(int(n)) for n in files]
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
    path.write_text(campaign.model_dump_json(), encoding="utf-8")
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
    laboratory = _background(1, 10.0)
    laboratory[:3] = [200.0, 300.0, 250.0]
    screening = _background(4, 10.0)
    screening[-3:] = [200.0, 300.0, 250.0]
    _laboratory(tmp_path, cu=laboratory)
    _team_workbook(tmp_path, screening, _background(5, 40.0))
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

    assays = load_assay_spec(_laboratory(tmp_path))
    campaign = load_spec(_team_workbook(tmp_path, _background(4, 10.0), _background(5, 40.0)))
    for spec in (assays, campaign):
        assert isinstance(spec, PopulationSpec)
        assert spec.input_root == tmp_path.resolve()
        assert spec.resolve(Path("team.xlsx")) == tmp_path.resolve() / "team.xlsx"
        assert spec.population("soil").id == "soil"
        with pytest.raises(ValueError, match="has no population 'rock'"):
            spec.population("rock")
        geographic = spec.model_dump(mode="json") | {"epsg": 4326}
        with pytest.raises(ValidationError, match="projected CRS in metres"):
            type(spec).model_validate(geographic)
    assert issubclass(SurfaceSpec, Contract)


def test_a_register_must_declare_every_role_and_material_it_uses(tmp_path):
    path = _laboratory(tmp_path)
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
