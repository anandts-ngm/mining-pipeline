"""A ``drilling.database`` run of two holes with the tables a reader of its holes needs, and a
register of record of historical holes beside it.

ZH1 dips 60 degrees east for 50 m from a collar inside the zonation test's soil grid. Its log is
one granodiorite a geologist has checked, and it was read every metre on the reference scale
(Vanta 801119) to 10 m, once more at 60 m, below the bottom of the hole, and once at 11 m by
the Bruker, converted to the reference scale. ZH2 is vertical, its log an unchecked
transcription that also reads granodiorite, read every 3 m to 12 m. One reading on the Bruker's
own scale stands beside them, to show that only the reference scale is read.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

#: The run's reference scale.
REFERENCE = "Vanta 801119"
#: Each hole's collar easting and northing.
COLLARS = {"ZH1": (600_450.0, 5_400_450.0), "ZH2": (600_650.0, 5_400_650.0)}
#: Each hole's declared widest reading spacing.
SPACING = {"ZH1": 1.0, "ZH2": 3.0}
#: Every reading's elements and values in ppm.
VALUES = {"Cu": 300.0, "Zn": 100.0, "Pb": 20.0, "K": 25_000.0, "Rb": 100.0, "Sr": 400.0, "Y": 8.0}


def _reading(hole: str, depth: float, **changes) -> list[dict]:
    rows = []
    for element, value in VALUES.items():
        rows.append(
            {
                "hole_id": hole,
                "instrument": REFERENCE,
                "mode": "GeoChem(3) 3-beam",
                "sample_id": f"{hole}-{depth:g}",
                "depth_m": depth,
                "element": element,
                "value_ppm": value,
                "censored": False,
                "detection_limit_ppm": float("nan"),
                "source_file": f"{hole}.csv",
                "scale": REFERENCE,
                "converted": False,
                "conversion_factor": 1.0,
                "conversion_log_sd": 0.0,
            }
            | changes
        )
    return rows


def database_run(folder: Path) -> Path:
    """The run's scientific folder at ``folder``, as ``drilling.database`` writes it."""

    csv = folder / "csv"
    csv.mkdir(parents=True)
    pd.DataFrame(
        [
            {
                "hole_id": hole,
                "easting": east,
                "northing": north,
                "elevation_m": 1000.0,
                "azimuth_deg": 90.0,
                "dip_deg": 60.0 if hole == "ZH1" else 90.0,
                "length_m": 50.0 if hole == "ZH1" else 40.0,
                "position_sd_m": 5.0,
                "elevation_sd_m": 3.0,
                "position_basis": "set-out collar, not surveyed",
                "collar_source": "collars.xlsx:DH collar",
            }
            for hole, (east, north) in COLLARS.items()
        ]
    ).to_csv(csv / "Collars.csv", index=False)
    pd.DataFrame(
        [
            {"hole_id": "ZH1", "from_m": 0.0, "to_m": 50.0, "Unit": "GD", "text": "Granodiorite"},
            {"hole_id": "ZH2", "from_m": 0.0, "to_m": 40.0, "Unit": "GD", "text": "Granodiorite"},
        ]
    ).to_csv(csv / "Geology_Intervals.csv", index=False)
    rows = [row for depth in range(1, 11) for row in _reading("ZH1", float(depth))]
    rows += _reading("ZH1", 60.0)
    rows += _reading(
        "ZH1",
        11.0,
        instrument="Bruker",
        mode="Mining",
        converted=True,
        conversion_factor=1.5,
        conversion_log_sd=0.1,
    )
    rows += [row for depth in (3, 6, 9, 12) for row in _reading("ZH2", float(depth))]
    rows += _reading("ZH2", 13.0, instrument="Bruker", scale="Bruker")
    pd.DataFrame(rows).to_csv(csv / "pXRF_Reference_Scale.csv", index=False)
    (folder / "Drillhole_Database.json").write_text(
        json.dumps({"project": "Test", "holes": [], "core_pxrf": {"reference": REFERENCE}}),
        encoding="utf-8",
    )
    (folder / "Operation_Facts.json").write_text(
        json.dumps({"operation": "drilling.database"}), encoding="utf-8"
    )
    (folder / "Operation_Native_Spec.json").write_text(
        json.dumps(
            {
                "composite_length_m": 2.0,
                "minimum_coverage": 0.5,
                "holes": [
                    {"hole_id": hole, "core_pxrf": [f"{hole}.csv"], "pxrf_maximum_spacing_m": gap}
                    for hole, gap in SPACING.items()
                ],
            }
        ),
        encoding="utf-8",
    )
    return folder


#: The register's spectral columns read one method per element, in ppm.
HISTORICAL_ANALYSES = {
    "composite_length_m": 4.0,
    "minimum_coverage": 0.5,
    "elements": {
        element: {
            "unit": "ppm",
            "columns": [
                {
                    "column": f"{element.lower()}_pct",
                    "method": "historical spectral",
                    "method_weight": 0.5,
                    "factor": 10_000.0,
                }
            ],
        }
        for element in ("Cu", "Zn", "Pb")
    },
    "verification_tiers": {
        "default": 0.85,
        "checked_tokens": ["checked"],
        "withheld_tokens": ["unreadable"],
        "notes": [],
    },
}


def register_of_record(root: Path, *, epsg: int, origin: tuple[float, float]) -> Path:
    """A specification at ``root`` whose ``historical`` block (the deposit check's) reads the
    register of ``historical.write_drill_specification``'s drill specification and lets that
    specification place DH-3694-1, DH-3694-7 and DH-3694-5. The specification's maps also locate
    DH-3694-2 to -4, which it does not list, and nothing places DH-3694-5."""

    from tests.helpers.historical import write_drill_specification

    write_drill_specification(root / "drill", epsg=epsg, origin=origin)
    path = root / "register_of_record.json"
    block = {
        "register_workbook": "drill/inputs/register.xlsx",
        "placements": [
            {
                "drill_spec": "drill/spec/drill_spec.json",
                "holes": ["DH-3694-1", "DH-3694-7", "DH-3694-5"],
                "basis": "test sheet",
            }
        ],
        "analyses": {
            "composite_length_m": 2.0,
            "minimum_coverage": 0.5,
            "elements": {
                "Cu": {
                    "unit": "%",
                    "columns": [
                        {"column": "cu_pct", "method": "historical spectral", "method_weight": 0.5}
                    ],
                }
            },
            "verification_tiers": HISTORICAL_ANALYSES["verification_tiers"],
        },
        "rock_units": {
            "units": [
                {"name": "granodiorite", "tokens": ["гранодиорит"], "host": "felsic_intrusive"}
            ],
            "basis": "test",
        },
        "basis": "test register",
    }
    path.write_text(json.dumps({"historical": block}, ensure_ascii=False), encoding="utf-8")
    return path
