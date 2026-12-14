"""A synthetic SGS laboratory: certificates, sample register, certified values and assay spec."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

STATIONS = 60
ANALYTES = [
    ("Cu", "IC40A", "0.5", "10000", "PPM"),
    ("Mo", "IC40M", "0.05", "10000", "PPM"),
    ("Zn", "IC40A", "1", "10000", "PPM"),
    ("Au", "FAE303", "1", "10000", "PPB"),
    ("Au(R)", "FAE303", "1", "10000", "PPB"),
]
ORE_GRADE = ("Cu", "ICP90A", "10", "100000", "PPM")


def position(number: int) -> tuple[float, float]:
    return 600000.0 + 50.0 * ((number - 1) % 10), 5400000.0 + 50.0 * ((number - 1) // 10)


def background(seed: int, centre: float) -> np.ndarray:
    return np.round(np.random.default_rng(seed).lognormal(np.log(centre), 0.3, STATIONS), 2)


def certificate(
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


def molybdenum() -> list[str]:
    mo = [f"{value:g}" for value in background(2, 1.0)]
    mo[:2] = ["8", "9"]
    for number in (5, 15, 25, 35, 45, 55, 6, 16, 26, 36):
        mo[number - 1] = "<0.05"
    return mo


def laboratory(
    tmp_path: Path,
    *,
    cu=None,
    mo=None,
    crm_copper="1000",
    second_crm_copper="1000",
    blank=None,
    accepted=None,
    ore_grade=None,
) -> Path:
    """Two SGS batches of 30 soil samples each, with their controls, register and certificates.

    ``crm_copper`` is the first batch's reference reading of copper and ``second_crm_copper``
    the second batch's. ``ore_grade`` adds a second copper method to both certificates, which
    reads only the laboratory ids it names, with the value given.
    """

    tmp_path.mkdir(parents=True, exist_ok=True)
    cu = background(1, 10.0) if cu is None else cu
    mo = molybdenum() if mo is None else mo
    blank = {"Cu": "5.2", "Mo": "0.2", "Zn": "2"} | (blank or {})
    zn = background(3, 40.0)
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
        ("C2-SS", [second_crm_copper, "51", "301", "-", "-"]),
        ("D31-SS", [soil[31][0], soil[31][1], soil[31][2], "-", "-"]),
        ("X1-SS", ["11", "1.1", "41", "-", "-"]),
    ]
    analytes = tuple(ANALYTES)
    if ore_grade is not None:
        analytes += (ORE_GRADE,)
        first = [(label, [*values, ore_grade.get(label, "-")]) for label, values in first]
        second = [(label, [*values, ore_grade.get(label, "-")]) for label, values in second]
    certificate(tmp_path / "UB000001.CSV", "UB000001", first, analytes)
    certificate(tmp_path / "UB000002.CSV", "UB000002", second, analytes)

    rows = []
    for number in range(1, STATIONS + 1):
        easting, northing = position(number)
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


def channels(tmp_path: Path, **corrections) -> Path:
    """The synthetic laboratory's 60 soils as intervals along six trenches, ten metres each:
    sample n lies along trench T((n - 1) // 10) from (n - 1) % 10 to one metre further, with
    ``corrections`` (sample number: (from, to)) written into the register instead."""

    path = laboratory(tmp_path)
    register = pd.read_excel(tmp_path / "register.xlsx")
    routine = register.Type.eq("Soil") & register.Parent.isna() & register.SGS_ID.notna()
    number = register.Field_ID.str.removeprefix("S").where(routine).astype(float)
    register["Trench"] = ("t" + ((number - 1) // 10).astype("Int64").astype(str)).where(routine)
    register["From"] = ((number - 1) % 10).where(routine)
    register["To"] = register.From + 1
    register["Length"] = register.To - register.From
    for sample, (start, end) in corrections.items():
        at = register.Field_ID.eq(f"S{sample}")
        register.loc[at, ["From", "To"]] = (start, end)
    register.to_excel(tmp_path / "register.xlsx", index=False)
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec["populations"][0]["sample_register"]["columns"] |= {
        "unit_id": "Trench",
        "from_m": "From",
        "to_m": "To",
        "length_m": "Length",
    }
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path
