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
    Population,
    Source,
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


def _certificate(path: Path, job: str, rows: list[tuple[str, list[str]]]) -> None:
    def line(label, values):
        return ",".join([f'"{label}"', *(f'"{value}"' for value in values)])

    lines = [
        f'"{job}      3              42"',
        "Received 01-Aug-26,",
        "Reported 05-Aug-26,",
        line("999", [a[0] for a in ANALYTES]),
        line("METHOD", [a[1] for a in ANALYTES]),
        line("LDETECTION", [a[2] for a in ANALYTES]),
        line("UDETECTION", [a[3] for a in ANALYTES]),
        line("UNITS", [a[4] for a in ANALYTES]),
        *(",".join([f'"{sample}"', *values]) for sample, values in rows),
    ]
    path.write_text("\n".join(lines) + "\n", encoding="cp1252")


def _laboratory(tmp_path: Path, *, cu=None, crm_copper="1000", accepted=None) -> Path:
    """Two SGS batches of 30 soil samples each, with their controls, register and certificates."""

    cu = _background(1, 10.0) if cu is None else cu
    mo = [f"{value:g}" for value in _background(2, 1.0)]
    mo[:2] = ["8", "9"]
    for number in (5, 15, 25, 35, 45, 55, 6, 16, 26, 36):
        mo[number - 1] = "<0.05"
    zn = _background(3, 40.0)
    soil = {
        number: [f"{cu[number - 1]:g}", mo[number - 1], f"{zn[number - 1]:g}", "-", "-"]
        for number in range(1, STATIONS + 1)
    }
    soil[2][3:] = ["3", "4"]
    first = [(f"S{n}-SS", soil[n]) for n in range(1, 31)]
    first += [
        ("C1-SS", [crm_copper, "50", "300", "-", "-"]),
        ("B1-SS", ["5.2", "0.6", "3", "-", "-"]),
        ("Z9-SS", ["9", "1", "40", "-", "-"]),
    ]
    second = [(f"S{n}-SS", soil[n]) for n in range(31, STATIONS + 1)]
    second += [
        ("C2-SS", ["1000", "51", "301", "-", "-"]),
        ("D31-SS", [soil[31][0], soil[31][1], soil[31][2], "-", "-"]),
        ("X1-SS", ["11", "1.1", "41", "-", "-"]),
    ]
    _certificate(tmp_path / "UB000001.CSV", "UB000001", first)
    _certificate(tmp_path / "UB000002.CSV", "UB000002", second)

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
    # The blank's Mo is certified at four times the detection limit, so its failure judges
    # nothing; the reference material's Mo passes.
    assert batches[("UB000001", "Mo")] == "passed"
    controls = data.tables["QC_Controls"].set_index(["sample_id", "element"])
    assert controls.loc[("B1", "Mo")].verdict == "FAIL"
    assert not controls.loc[("B1", "Mo")].judges
    copper = data.observations[data.observations.element == "Cu"]
    assert set(copper.sample_id) == {f"S{n}" for n in range(31, STATIONS + 1)}
    assert len(data.observations[data.observations.element == "Mo"]) == STATIONS
    aside = data.tables["Set_Aside"]
    reasons = aside[aside.element == "Cu"].reason
    assert len(reasons) == 30
    assert reasons.str.contains("batch UB000001 fails QC for Cu: C1 \\(999x\\) read 1200").all()


def test_an_accepted_control_failure_is_reported_and_keeps_its_batch(tmp_path):
    data = _read(_laboratory(tmp_path, crm_copper="1200", accepted={"Cu": "Reviewed"}))
    failure = data.facts["batches"]["failures"][0]
    assert (failure["job"], failure["element"], failure["status"]) == (
        "UB000001",
        "Cu",
        "failure accepted",
    )
    assert failure["accepted_basis"] == "Reviewed"
    assert len(data.observations[data.observations.element == "Cu"]) == STATIONS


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
