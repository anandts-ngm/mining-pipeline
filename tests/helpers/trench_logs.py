"""Small trench logs in each declared layout, written as GeoPackages for the tests.

Every trench runs from ``start`` along ``azimuth`` (degrees from grid north); a feature at
chainage ``c`` lies ``c`` metres along it, and the floor strip is ``width`` metres across."""

from __future__ import annotations

import math
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
from shapely.geometry import LineString, Point, Polygon


class Frame:
    """Positions along a trench: ``at(c, across)`` is ``across`` metres left of chainage ``c``."""

    def __init__(self, start: tuple[float, float], azimuth: float, width: float):
        self.start, self.width = start, width
        radians = math.radians(azimuth)
        self.along = (math.sin(radians), math.cos(radians))
        self.left = (-self.along[1], self.along[0])

    def at(self, chainage: float, across: float = 0.0) -> tuple[float, float]:
        return (
            self.start[0] + chainage * self.along[0] + across * self.left[0],
            self.start[1] + chainage * self.along[1] + across * self.left[1],
        )

    def strip(self, start: float, end: float) -> Polygon:
        half = self.width / 2
        return Polygon(
            [self.at(start, half), self.at(end, half), self.at(end, -half), self.at(start, -half)]
        )

    def point(self, chainage: float) -> Point:
        return Point(self.at(chainage))


def _write(path: Path, layer: str, rows: list[dict], epsg: int, geometry=None) -> None:
    frame = pd.DataFrame(rows)
    if geometry is None:
        pyogrio.write_dataframe(frame, path, layer=layer, driver="GPKG", append=path.exists())
        return
    gpd.GeoDataFrame(frame, geometry=geometry, crs=f"EPSG:{epsg}").to_file(  # ty: ignore[no-matching-overload]
        path, layer=layer, driver="GPKG", mode="a" if path.exists() else "w"
    )


def cyrillic_log(
    path: Path,
    frame: Frame,
    epsg: int,
    trench: str = "NK26-CH901",
    *,
    more_points: tuple[tuple[str, str, float, float, float], ...] = (),
) -> Path:
    """A channel log with Cyrillic field names (the layout of NK26-CH001 and CH007): granite
    then tuff, silicification and pyrite, two quartz veins (one without an attitude), a fault, a
    structural point repeating a vein's reading and one of a code no type names, and a check
    point 0.5 m from where the drawing puts the end. ``more_points`` adds structural points
    (code, name, chainage, dip direction, dip)."""

    prefix = f"{trench}_suvag_20261029 — {trench[-5:]}"
    units = [("GRN", "Гранит", 0.0, 2.5), ("TUF", "Туф", 2.5, 4.0)]
    _write(path, f"{prefix}_chuluulag_poligon", [
        {"дугаар": n, "kod": kod, "нэр": name, "эхлэл_m": a, "төгсгөл_m": b, "зузаан_m": b - a,
         "panel_undur_m": frame.width, "тайлбар": f"{name} {a}-{b}", "suvag_id": trench, "urt_m": 4.0}
        for n, (kod, name, a, b) in enumerate(units, start=1)
    ], epsg, [frame.strip(a, b) for *_, a, b in units])  # fmt: skip
    _write(path, f"{prefix}_huvirliin_bus_poligon", [
        {"kod": "SIL-M", "нэр": "Цахиуржилт", "эхлэл_m": 1.0, "төгсгөл_m": 2.0, "эрч": "дунд", "suvag_id": trench}
    ], epsg, [frame.strip(1.0, 2.0)])  # fmt: skip
    _write(path, f"{prefix}_sulfid_poligon", [
        {"kod": "SUL-L", "нэр": "Пирит", "эхлэл_m": 0.0, "төгсгөл_m": 1.0, "ангилал": "сул (<1 %)", "suvag_id": trench}
    ], epsg, [frame.strip(0.0, 1.0)])  # fmt: skip
    veins = [(1.2, 1.3, 60, 35, "5–8 см"), (3.0, 3.1, -9999, -9999, "2 см")]
    _write(path, f"{prefix}_kvartsyn_sudal_poligon", [
        {"эхлэл_m": a, "төгсгөл_m": b, "уналын_азимут": az, "уналын_өнцөг": dip, "зузаан": thick,
         "kod": "Qz", "нэр": "Кварцын судал", "suvag_id": trench}
        for a, b, az, dip, thick in veins
    ], epsg, [frame.strip(a, b) for a, b, *_ in veins])  # fmt: skip
    points = [
        ("Qz", "Кварцын судал", 1.25, 60, 35),
        ("FR", "Хагарал", 2.0, 310, 45),
        ("XX", "Тодорхойгүй", 3.5, 100, 50),
        *more_points,
    ]
    _write(path, f"{prefix}_byrlaliin_element_tseg", [
        {"kod": kod, "нэр": name, "зай_m": at, "уналын_азимут": az, "уналын_өнцөг": dip, "suvag_id": trench}
        for kod, name, at, az, dip in points
    ], epsg, [frame.point(at) for _, _, at, _, _ in points])  # fmt: skip
    end = frame.at(4.0)
    checks = [("START", 0.0, frame.start), ("END-DRAWN", 4.0, (end[0] + 0.3, end[1] + 0.4))]
    _write(path, f"{prefix}_georef_QC_tseg", [
        {"kod": kod, "нэр": kod, "зай_m": at, "E": xy[0], "N": xy[1]} for kod, at, xy in checks
    ], epsg, [Point(xy) for *_, xy in checks])  # fmt: skip
    return path


def english_log(path: Path, frame: Frame, epsg: int, trench: str = "NK26-CH902") -> Path:
    """A channel log with English field names (the layout of NK26-CH002): granite, a quartz vein
    logged as a unit, granite; chlorite; a sulphide interval; one jointing attitude; and the
    drawn end's recorded difference of 0.53 m."""

    layer = trench.replace("-", "_")
    units = [
        ("GRN", "Амфиболт гранит", 0.0, 0.75),
        ("Qz", "Кварцын судал", 0.75, 1.15),
        ("GRN", "Амфиболт гранит", 1.15, 2.25),
    ]
    _write(path, layer, [
        {"trench_id": trench, "from_m": a, "to_m": b, "thickness_m": b - a, "lith_code": "γ", "lith_name": name, "kod": kod, "note": ""}
        for kod, name, a, b in units
    ], epsg, [frame.strip(a, b) for *_, a, b in units])  # fmt: skip
    _write(path, f"{layer}_alteration", [
        {"trench_id": trench, "from_m": 0.0, "to_m": 2.25, "alt_type": "Хлоритжилт", "alt_intensity": "сул", "alt_desc": "", "kod": "CHL"}
    ], epsg, [frame.strip(0.0, 2.25)])  # fmt: skip
    _write(path, f"{layer}_sulphide", [
        {"trench_id": trench, "from_m": 0.75, "to_m": 1.15, "sul_class": "сул", "sul_form": "Үүрүүд", "sul_desc": "", "kod": "SUL-L"}
    ], epsg, [frame.strip(0.75, 1.15)])  # fmt: skip
    _write(path, f"{layer}_struct", [
        {"trench_id": trench, "struct_code": "S1", "struct_type": "Ан цавшилт", "dip_az_deg": 320, "dip_deg": 40, "position_m": 0.38, "kod": "JT", "description": ""}
    ], epsg, [frame.point(0.38)])  # fmt: skip
    end = frame.at(2.25)
    _write(path, f"{layer}_qc_pt", [
        {"trench_id": trench, "pt_code": "END_REC", "pt_name": "end", "easting": end[0], "northing": end[1] + 0.53, "diff_m": 0.53, "description": ""}
    ], epsg, [Point(end[0], end[1] + 0.53)])  # fmt: skip
    return path


def floor_plan_log(path: Path, frame: Frame, epsg: int, trench: str = "NK26-CH903") -> Path:
    """A floor-plan log with transliterated field names (the layout of NK26-CH003): granite with
    a quartz vein inside it, two alteration intervals, sulphides, and a recorded end 1.0 m east
    of where the drawing puts it."""

    layer = trench.replace("-", "_")
    units = [("GRN", "Гранит", 0.0, 4.0), ("Qz", "Кварцын судал", 1.8, 2.1)]
    _write(path, f"{layer}_ul_poly", [
        {"suvag_id": trench, "ehlel_m": a, "tugsgul_m": b, "negj_ner": name, "kod": kod, "zuzaan_m": b - a,
         "interval_bichvar": name, "zurvas_urgun_m": frame.width}
        for kod, name, a, b in units
    ], epsg, [frame.strip(a, b) for *_, a, b in units])  # fmt: skip
    _write(path, f"{layer}_khuvirl", [
        {"suvag_id": trench, "ehlel_m": a, "tugsgul_m": b, "khuvirl_turul": name, "erchim": "сул", "kod": kod, "tailbar": ""}
        for kod, name, a, b in (("CHL", "хлоритжилт", 0.0, 1.0), ("ALT-O", "бусад", 1.0, 4.0))
    ], epsg, [frame.strip(0.0, 1.0), frame.strip(1.0, 4.0)])  # fmt: skip
    _write(path, f"{layer}_sulfid", [
        {"suvag_id": trench, "ehlel_m": 0.5, "tugsgul_m": 2.5, "tuvshin_ner": "≤0,005 %", "kod": "SUL-L", "tailbar": ""}
    ], epsg, [frame.strip(0.5, 2.5)])  # fmt: skip
    end = frame.at(4.0)
    points = [("START", frame.start), ("END-CALC", (end[0] + 1.0, end[1])), ("LIM", (-1.0, -1.0))]
    _write(path, f"{layer}_ul_point", [
        {"suvag_id": trench, "kod": kod, "easting": xy[0], "northing": xy[1]} for kod, xy in points
    ], epsg, [Point(frame.start), Point(end[0] + 1.0, end[1]), Point(frame.at(1.9))])  # fmt: skip
    return path


def local_frame_log(path: Path, frame: Frame, epsg: int, trench: str = "NK26-CH904") -> Path:
    """A log in a local frame (the layout of NK26-CH004): granite with silicified zones written
    as units of their own, a quartz vein and a shear zone with their attitudes, and a recorded
    end 6 m from where the drawing puts it."""

    units = [
        ("GRN", "Гранит", 0.0, 6.0),
        ("SIL", "Si-3 цахиурлалт", 0.7, 1.8),
        ("SIL", "Si-3 цахиурлалт", 3.2, 4.0),
    ]
    _write(path, "litologi_poly", [
        {"suvag_id": trench, "ekh_m": a, "tgsg_m": b, "negj": name, "kod": kod, "bichiglel": ""}
        for kod, name, a, b in units
    ], epsg, [frame.strip(a, b) for *_, a, b in units])  # fmt: skip
    _write(path, "kvarts_sudal_poly", [
        {"suvag_id": trench, "zai_m": 3.9, "negj": "Кварцын судал", "kod": "Qz", "zuzaan_sm": "3-6",
         "zuzaan_dundaj_m": 0.045, "unal_azimut": 20, "unal_untsug": 25, "bichiglel": ""}
    ], epsg, [frame.strip(3.85, 3.95)])  # fmt: skip
    _write(path, "baiguullalt_tseg_point", [
        {"suvag_id": trench, "zai_m": 0.4, "torol": "Шиэр зон", "kod": "SHR", "unal_azimut": 275, "unal_untsug": 80, "bichiglel": ""}
    ], epsg, [frame.point(0.4)])  # fmt: skip
    end = frame.at(6.0)
    _write(path, "ekh_tsegs_point", [
        {"suvag_id": trench, "kod": kod, "x": xy[0], "y": xy[1]}
        for kod, xy in (("START", frame.start), ("END-CALC", (end[0], end[1] + 6.0)))
    ], epsg, [Point(frame.start), Point(end[0], end[1] + 6.0)])  # fmt: skip
    return path


def wall_panel_return(
    path: Path,
    frame: Frame,
    epsg: int,
    *,
    trench: str = "TR26-T1",
    panels: range = range(0, 6),
    leg: str = "",
    updated: str = "2026-10-01 10:00:00",
    edited: dict[int, str] | None = None,
    spots: dict[int, str] | None = None,
) -> Path:
    """One QField wall-panel return: a 1 m panel of the left wall per chainage in ``panels``
    (written ``<c>W`` on leg ``leg``), 2.0 m high over a 1.3 m floor, with its alteration and
    minerals as code sets; ``edited`` panels carry another alteration, saved later; ``spots``
    gives a panel's rock code."""

    edited, spots = edited or {}, spots or {}
    rows = []
    for c in panels:
        alteration = edited.get(c, '{"SIL","SER"}')
        rows.append(
            {
                "uuid": f"{trench}-{leg}-{c}", "panel_id": f"{trench}-LW-{leg}P{c:03d}", "trench_id": trench,
                "wall": "LW", "ch_from": float(c), "ch_to": f"{c + 1}{leg}" if leg else float(c + 1),
                "wall_height_m": 2.0, "trench_width_m": 1.3, "alteration": alteration, "alt_intensity": "MD",
                "skarn_min": '{"PY"}', "min_intensity": "WK", "wall_description": f"panel {c}", "notes": None,
                "created_at": "2026-10-01 09:00:00", "updated_at": "2026-10-02 09:00:00" if c in edited else updated,
            }
        )  # fmt: skip
    along = -1.0 if leg else 1.0
    _write(path, "wall_panel", rows, epsg, [Point(frame.at(along * (c + 0.5))) for c in panels])
    _write(path, "wall_spot", [
        {"uuid": f"spot-{trench}-{leg}-{c}", "panel_uuid": f"{trench}-{leg}-{c}", "litho_code": code, "ch_m": 0.5,
         "struct_type": None, "struct_dip": None, "struct_dipdir": None, "macro_note": ""}
        for c, code in spots.items()
    ] or [{"uuid": "none", "panel_uuid": "none", "litho_code": None, "ch_m": None, "struct_type": None,
           "struct_dip": None, "struct_dipdir": None, "macro_note": ""}], epsg)  # fmt: skip
    _write(
        path,
        "lu_rock_type",
        [{"code": "GRN", "label_en": "Granite"}, {"code": "AND", "label_en": "Andesite"}],
        epsg,
    )
    _write(path, "lu_alteration", [{"code": "SIL", "label_en": "Silicification"}, {"code": "SER", "label_en": "Sericitization"}, {"code": "CHL", "label_en": "Chloritization"}], epsg)  # fmt: skip
    _write(path, "lu_mineral", [{"code": "PY", "label_en": "Pyrite"}], epsg)
    _write(path, "lu_struct_type", [{"code": "FAULT", "label_mn": "Fault — хагарал"}], epsg)
    return path


def wall_georef_log(
    path: Path, frame: Frame, epsg: int, *, scales: tuple[str, ...] = ("5", "25")
) -> Path:
    """A georeferenced wall log (the layout of NK26-CH001_WALL_GEOREF_UTM47N_PROVISIONAL_R3):
    the trench named only in the file's name, four 1 m sample intervals on the plan trace, the
    wall's granite and tuff, a quartz vein with its attitude and a fault drawn once per vertical
    scale in ``scales`` (only the last case names its units as logged), and check points: the
    start anchor, the recorded end 0.6 m off and a sample's GPS fix 0.8 m off at chainage 1.0."""

    tag = path.name.split("_")[0][5:]
    roles = [("SMP", "sample_interval_plan", float(c), float(c + 1)) for c in range(4)]
    roles += [("GRN", "unit_interval_surface", 0.0, 2.7)]
    _write(path, f"{tag}_trace_intervals_PLAN", [
        {"feature_id": f"{tag}-{n}", "legend_code": code, "feature_role": role, "from_m": a, "to_m": b}
        for n, (code, role, a, b) in enumerate(roles)
    ], epsg, [LineString([frame.at(a), frame.at(b)]) for *_, a, b in roles])  # fmt: skip
    units = [
        ("GRN", "LITHOLOGY", "Granite", 0.0, 2.5, None, None),
        ("TUF", "LITHOLOGY", "Tuff", 2.5, 4.0, None, None),
        ("Qz", "VEIN", "Quartz vein", 1.0, 1.0, 60.0, 35.0),
    ]
    lines = [
        ("FLT", "STRUCTURE", "Fault", 2.0, 2.2, 55.0, 40.0),
        ("SURF", "SECTION_FRAME", "SURF", 0.0, 4.0, None, None),
    ]
    for scale in scales:
        named = scale == scales[-1]
        _write(path, f"{tag}_wall_poly_3D_V1-{scale}", [
            {"feature_id": f"{tag}-U{n}", "legend_code": code, "legend_group": group,
             "unit_name_en": name if named else f"{name} (other scale)", "from_m": a, "to_m": b,
             "dip_direction": dd, "dip_angle": dip, "Утга": f"{name} {a}-{b}"}
            for n, (code, group, name, a, b, dd, dip) in enumerate(units)
        ], epsg, [frame.strip(a, max(b, a + 0.05)) for *_, a, b, _, _ in units])  # fmt: skip
        _write(path, f"{tag}_wall_line_3D_V1-{scale}", [
            {"feature_id": f"{tag}-L{n}", "legend_code": code, "legend_group": group,
             "unit_name_en": name, "from_m": a, "to_m": b, "dip_direction": dd, "dip_angle": dip}
            for n, (code, group, name, a, b, dd, dip) in enumerate(lines)
        ], epsg, [LineString([frame.at(a), frame.at(b)]) for *_, a, b, _, _ in lines])  # fmt: skip
    end, sample = frame.at(4.0), frame.at(1.0)
    checks = [
        ("START", "ANCHOR", 0.0, frame.start),
        ("END_WRITTEN", "CHECK", 4.0, (end[0] + 0.6, end[1])),
        (f"NK26-{tag}-02", "CHECK (GPS)", 1.0, (sample[0], sample[1] + 0.8)),
    ]
    _write(path, f"{tag}_check_points", [
        {"point_id": code, "role": role, "chainage_m": at, "easting": xy[0], "northing": xy[1]}
        for code, role, at, xy in checks
    ], epsg, [Point(xy) for *_, xy in checks])  # fmt: skip
    return path
