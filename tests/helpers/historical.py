"""Historical drilling deliveries in the converter's workbook layout."""

from __future__ import annotations

import pandas as pd


def write_register_workbook(path):
    """A converted register workbook with the converter's layout: title row, blank row, headers."""

    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        holes = pd.DataFrame(
            [
                ["F-3694 REGISTER - test", *[None] * 13],
                [None] * 14,
                [
                    "№",
                    "Цооногийн ID",
                    "Участок",
                    "Илрэл",
                    "Профиль (ПР)",
                    "Пикет (ПК)",
                    "Гүн (м)",
                    "Гүний тэмдэглэл",
                    "Шинжилгээний төрөл",
                    "OCR төлөв",
                    "Солбицлын төлөв",
                    "Эх файл",
                    "Drive холбоос",
                    "Тэмдэглэл",
                ],
                [
                    1,
                    "DH-3694-1",
                    "Хэсэг Уул",
                    "Уртын Гол",
                    "ПР 51",
                    "ПК 260",
                    305.9,
                    "",
                    "спектральный",
                    "OCR_OK",
                    "СОЛБИЦОЛГҮЙ",
                    "Цооног-1.jpg",
                    "",
                    "note one",
                ],
                [
                    2,
                    "DH-3694-7",
                    "Сант уул",
                    None,
                    "ПР 2-3",
                    "ПК 34",
                    57.6,
                    "",
                    "",
                    "OCR_OK",
                    "СОЛБИЦОЛГҮЙ",
                    "",
                    "",
                    "",
                ],
                [
                    3,
                    "DH-3694-9",
                    "Хэсэг уул",
                    None,
                    "ПР 53",
                    "ПК 261",
                    100.6,
                    "",
                    "",
                    "OCR_OK",
                    "СОЛБИЦОЛГҮЙ",
                    "",
                    "",
                    "",
                ],
            ]
        )
        holes.to_excel(writer, sheet_name="Цооног", header=False, index=False)
        lithology = pd.DataFrame(
            [
                ["ЛИТОЛОГИЙН ИНТЕРВАЛ", *[None] * 7],
                [None] * 8,
                [
                    "Цооногийн ID",
                    "Дэс",
                    "Аас (м)",
                    "Хүртэл (м)",
                    "Зузаан (м)",
                    "Чулуулгийн тодорхойлолт (орос эх)",
                    "QA тэмдэглэл",
                    "Гараар тулгасан",
                ],
                ["DH-3694-1", 1, 0, 2, 2, "Песчано-дресвянистые отложения", None, None],
                ["DH-3694-1", 2, 2, 12, 10, "Выветрелые гранодиориты", None, None],
                ["DH-3694-7", 1, 0, 57.6, 57.6, "Риодацит", None, None],
            ]
        )
        lithology.to_excel(writer, sheet_name="Литологи", header=False, index=False)
        samples = pd.DataFrame(
            [
                ["СОРЬЦЫН ИНТЕРВАЛ", *[None] * 18],
                [None] * 19,
                [
                    "Цооногийн ID",
                    "Сорьцын дугаар",
                    "Сорьцлолтын интервал, м",
                    None,
                    "Урт, м",
                    "Ашигт бүрдвэрийн агуулга",
                    *[None] * 8,
                    "Шинжилгээний төрөл",
                    "OCR түүхий утга",
                    "Паспортын баганын дараалал",
                    "QA тэмдэглэл",
                    "Гараар шалгасан",
                ],
                [
                    None,
                    None,
                    "аас",
                    "хүртэл",
                    None,
                    "Cu, %",
                    "Mo, %",
                    "Pb, %",
                    "Zn, %",
                    "W, %",
                    "Au, г/т",
                    "Ag, г/т",
                    "Mo(хими), %",
                    "Cu(хими), %",
                    None,
                    None,
                    None,
                    None,
                    None,
                ],
                [
                    "DH-3694-1",
                    "C-1935",
                    12,
                    13.5,
                    1.5,
                    0.007,
                    None,
                    0.0005,
                    None,
                    None,
                    None,
                    2e-05,
                    None,
                    None,
                    "спектральный",
                    "raw",
                    "order",
                    None,
                    "checked",
                ],
                [
                    "DH-3694-1",
                    "C-1936",
                    13.5,
                    15,
                    1.5,
                    0.12,
                    0.05,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    "спектральный",
                    "raw",
                    "order",
                    None,
                    "checked",
                ],
                [
                    "DH-3694-7",
                    "C-2000",
                    0,
                    1.5,
                    1.5,
                    0.08,
                    None,
                    0.07,
                    0.08,
                    0.2,
                    None,
                    None,
                    None,
                    None,
                    "спектральный",
                    "raw",
                    "order",
                    None,
                    None,
                ],
            ]
        )
        samples.to_excel(writer, sheet_name="Сорьц", header=False, index=False)


#: The converter's sample columns after the hole and sample ids and the interval, in order.
SAMPLE_VALUES = (
    "length_m",
    "cu_pct",
    "mo_pct",
    "pb_pct",
    "zn_pct",
    "w_pct",
    "au_gpt",
    "ag_gpt",
    "mo_chem_pct",
    "cu_chem_pct",
    "method",
    "ocr_raw",
    "column_order",
    "qa_note",
    "checked",
)


def write_register(path, holes, lithology, samples):
    """A register workbook in the converter's layout of ``holes`` (``(hole_id, depth_m)``),
    ``lithology`` (``(hole_id, from_m, to_m, description)``) and ``samples`` (dicts keyed by
    ``hole_id``, ``sample_id``, ``from_m``, ``to_m`` and any of :data:`SAMPLE_VALUES`)."""

    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        rows = [["REGISTER", *[None] * 13], [None] * 14, ["№", "Цооногийн ID", *[None] * 12]]
        rows += [
            [number, hole, None, None, None, None, depth, *[None] * 7]
            for number, (hole, depth) in enumerate(holes, start=1)
        ]
        pd.DataFrame(rows).to_excel(writer, sheet_name="Цооног", header=False, index=False)
        rows = [["ЛИТОЛОГИ", *[None] * 7], [None] * 8, ["Цооногийн ID", *[None] * 7]]
        rows += [
            [hole, number, start, end, end - start, text, None, None]
            for number, (hole, start, end, text) in enumerate(lithology, start=1)
        ]
        pd.DataFrame(rows).to_excel(writer, sheet_name="Литологи", header=False, index=False)
        rows = [["СОРЬЦ", *[None] * 18], [None] * 19, ["Цооногийн ID", *[None] * 18], [None] * 19]
        rows += [
            [
                sample["hole_id"],
                sample.get("sample_id"),
                sample["from_m"],
                sample["to_m"],
                *(sample.get(name) for name in SAMPLE_VALUES),
            ]
            for sample in samples
        ]
        pd.DataFrame(rows).to_excel(writer, sheet_name="Сорьц", header=False, index=False)


#: Hole offsets (metres east and north of the specification's origin) in the map-position table,
#: with the depth the table records for holes the register does not hold. DH-3694-9 lies far
#: outside any test extent.
MAP_POSITIONS = {
    1: (20.0, 20.0, None),
    2: (120.0, 20.0, 80.0),
    3: (20.0, 70.0, 90.0),
    4: (120.0, 70.0, 70.0),
    7: (70.0, 45.0, None),
    9: (9000.0, 9000.0, None),
}
#: The field GPS fixes of holes 1-4: the map positions moved 5 m east and 3 m south, with a
#: little scatter so the leave-one-out spread is not zero.
FIELD_SHIFT = (5.0, -3.0)
FIELD_SCATTER = {1: (0.0, 0.0), 2: (0.5, -0.3), 3: (-0.4, 0.2), 4: (0.2, 0.4)}
RECENT_OFFSET = (90.0, 30.0)


def write_drill_specification(root, *, epsg: int, origin: tuple[float, float]):
    """A ``drilling.calculate`` specification in ``root/spec`` reading inputs from ``root/inputs``.

    Every path in it is relative to the specification's folder. It declares five historical
    holes inside a 150 m block (the register's DH-3694-1 and -7, and three holes the map table
    alone records), one recent inclined hole with a geology log, and two trench centre-lines of
    which only K-1 is placed.
    """

    import json
    from pathlib import Path

    import geopandas as gpd
    from shapely.geometry import LineString, Point

    root = Path(root)
    inputs, folder = root / "inputs", root / "spec"
    inputs.mkdir(parents=True, exist_ok=True)
    folder.mkdir(parents=True, exist_ok=True)
    x0, y0 = origin
    write_register_workbook(inputs / "register.xlsx")
    pd.DataFrame(
        [
            {
                "hole_id": f"DH-3694-{number}",
                "easting": x0 + dx,
                "northing": y0 + dy,
                "depth": depth,
            }
            for number, (dx, dy, depth) in MAP_POSITIONS.items()
        ]
    ).to_csv(inputs / "map_positions.csv", index=False)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": [f"C{number}" for number in FIELD_SCATTER], "accuracy_m": 2.0},
        geometry=[
            Point(
                x0 + MAP_POSITIONS[number][0] + FIELD_SHIFT[0] + sx,
                y0 + MAP_POSITIONS[number][1] + FIELD_SHIFT[1] + sy,
            )
            for number, (sx, sy) in FIELD_SCATTER.items()
        ],
        crs=epsg,
    ).to_file(inputs / "controls.gpkg", layer="placemarks", driver="GPKG")
    pd.DataFrame(
        [
            ["Collar register", None, None, None, None, None, None],
            ["No", "Hole Id", "N", "E", "Z", "Azimuth °", "Dip °"],
            [1, "RC01", y0 + RECENT_OFFSET[1], x0 + RECENT_OFFSET[0], 1000.0, 90, 60],
        ]
    ).to_excel(inputs / "collars.xlsx", sheet_name="DH collar", header=False, index=False)
    pd.DataFrame(
        [
            ["Geology log", None, None],
            ["From (m)", "To (m)", "Unit"],
            [0, 3, "soil"],
            [3, 120, "granodiorite"],
        ]
    ).to_excel(inputs / "log.xlsx", sheet_name="Geology Log", header=False, index=False)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"hole_id": ["K-1", "K-2"], "status": ["PLACED", "UNRESOLVED"], "sd_m": [5.0, 80.0]},
        geometry=[
            LineString([(x0 + 40, y0 + 60), (x0 + 100, y0 + 60)]),
            LineString([(x0 + 40, y0 + 10), (x0 + 100, y0 + 10)]),
        ],
        crs=epsg,
    ).to_file(inputs / "trenches.gpkg", layer="trench_centrelines", driver="GPKG")
    (inputs / "tables").mkdir(exist_ok=True)
    spec = {
        "epsg": epsg,
        "holes": {
            "historical": {
                "register_workbook": "../inputs/register.xlsx",
                "hole_prefix": "DH-3694-",
                "map_positions": [
                    {
                        "path": "../inputs/map_positions.csv",
                        "id_column": "hole_id",
                        "depth_column": "depth",
                    }
                ],
                "field_controls": {
                    "path": "../inputs/controls.gpkg",
                    "layer": "placemarks",
                    "name_pattern": r"C(\d+)",
                    "accuracy_column": "accuracy_m",
                },
                "correction_model": "translation",
                "identification_sd_m": 5.0,
                "elevation_sd_m": 3.0,
                "deviation": {"sd_azimuth_deg_per_100m": 3.0, "sd_dip_deg_per_100m": 2.0},
                "analyses": {
                    "composite_length_m": 2.0,
                    "minimum_coverage": 0.5,
                    "elements": {
                        "Cu": {
                            "unit": "%",
                            "columns": [
                                {
                                    "column": "cu_pct",
                                    "method": "historical spectral",
                                    "method_weight": 0.5,
                                }
                            ],
                        }
                    },
                    "verification_tiers": {
                        "default": 0.85,
                        "checked_tokens": ["checked"],
                        "withheld_tokens": ["unreadable"],
                        "notes": [],
                    },
                },
            },
            "recent": [
                {
                    "hole_id": "RC01",
                    "role": "recent",
                    "collar_workbook": "../inputs/collars.xlsx",
                    "collar_sheet": "DH collar",
                    "length_m": 120.0,
                    "position_sd_m": 5.0,
                    "elevation_sd_m": 3.0,
                    "position_basis": "set-out collar, not surveyed",
                    "deviation": {"sd_azimuth_deg_per_100m": 2.0, "sd_dip_deg_per_100m": 1.0},
                    "geology_log": {
                        "path": "../inputs/log.xlsx",
                        "sheet": "Geology Log",
                        "text_columns": ["Unit"],
                    },
                    "log_source": "2026 log",
                }
            ],
        },
        "geology": {
            "classes": [
                {"name": "cover", "tokens": ["отложен", "soil"]},
                {"name": "granodiorite", "tokens": ["гранодиорит", "granodiorite"]},
                {"name": "volcanic", "tokens": ["риодацит"]},
            ]
        },
        # A drilled area declares the downhole source its drilled intervals are judged by.
        "targets": {"sources": {"downhole": {}}},
        "structure": {
            "trench_tables": "../inputs/tables",
            "trench_centrelines": {
                "path": "../inputs/trenches.gpkg",
                "layer": "trench_centrelines",
                "statuses": ["PLACED", "PROVISIONAL"],
            },
        },
    }
    path = folder / "drill_spec.json"
    path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
