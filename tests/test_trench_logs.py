"""Trench logs of every declared layout read into one form (``core.geology.trench_logs``)."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from tests.helpers import trench_logs as logs

EPSG = 32647
START = (274_000.0, 5_013_800.0)


def _source(path: Path, **declared):
    from mining_pipeline.core.geology.trench_logs import TrenchLogSource

    return TrenchLogSource.model_validate(
        {"title": "logs", "path": str(path), "azimuth_reference": "grid", **declared}
    )


def _read(folder: Path, **declared):
    from mining_pipeline.core.geology.trench_logs import read_trench_logs

    return read_trench_logs([_source(folder, glob="*.gpkg", **declared)], folder, EPSG)


def _counts(trench) -> dict[str, int]:
    return trench.intervals["kind"].value_counts().to_dict()


@pytest.mark.parametrize(
    ("writer", "layout", "length", "counts", "width", "sd"),
    [
        (
            logs.cyrillic_log,
            "channel_log_cyrillic_fields",
            4.0,
            {"lithology": 2, "alteration": 1, "mineralisation": 1, "vein": 2, "structure": 3},
            0.5,
            0.5,
        ),
        (
            logs.english_log,
            "channel_log_english_fields",
            2.25,
            {"lithology": 3, "alteration": 1, "mineralisation": 1, "structure": 1},
            None,
            0.53,
        ),
        (
            logs.floor_plan_log,
            "channel_log_floor_plan",
            4.0,
            {"lithology": 2, "alteration": 2, "mineralisation": 1},
            0.5,
            1.0,
        ),
        (
            logs.local_frame_log,
            "channel_log_local_frame",
            6.0,
            {"lithology": 1, "alteration": 2, "vein": 1, "structure": 1},
            None,
            6.0,
        ),
    ],
)
def test_each_digitised_layout_is_read_into_one_form(
    tmp_path, writer, layout, length, counts, width, sd
):
    """Each layout's own layers and field names give the same trench log: the line fitted to
    the interval polygons by chainage, the intervals by kind with their provenance, the width
    where the drawing records one, and the position uncertainty from the file's check point (its
    recorded difference where it has one)."""

    writer(tmp_path / "log.gpkg", logs.Frame(START, 40.0, 0.5), EPSG)
    read = _read(tmp_path)
    assert read.refused == []
    (trench,) = read.trenches
    assert trench.layout == layout and trench.georeference["status"] == "unverified"
    assert trench.length_m == pytest.approx(length)
    assert trench.azimuth_deg == pytest.approx(40.0, abs=1e-6)
    assert trench.line.coords[0] == pytest.approx(START, abs=1e-6)
    assert _counts(trench) == counts
    assert trench.georeference["position_sd_m"] == pytest.approx(sd, abs=0.01)
    widths = trench.stretches["width_m"].dropna().unique().tolist()
    assert widths == ([width] if width is not None else [])
    assert set(trench.intervals["source_file"]) == {"log.gpkg"}
    assert trench.intervals["source_row"].ge(1).all()


def test_a_cyrillic_log_keeps_its_codes_names_intensities_and_attitudes(tmp_path):
    logs.cyrillic_log(tmp_path / "log.gpkg", logs.Frame(START, 90.0, 0.5), EPSG)
    (trench,) = _read(tmp_path).trenches
    rows = trench.intervals.set_index(["kind", "code"], drop=False).sort_index()
    assert rows.loc[("lithology", "GRN"), "name"].item() == "Гранит"
    assert rows.loc[("alteration", "SIL-M"), "intensity"].item() == "дунд"
    # The intensity is the first of the declared fields the file holds.
    assert rows.loc[("mineralisation", "SUL-L"), "intensity"].item() == "сул (<1 %)"
    veins = trench.intervals[trench.intervals["kind"].eq("vein")].sort_values("from_m")
    assert veins["dip_direction_deg"].tolist()[0] == 60.0 and math.isnan(
        veins["dip_deg"].tolist()[1]
    )
    assert veins["thickness"].tolist() == ["5–8 см", "2 см"]
    structures = trench.intervals[trench.intervals["kind"].eq("structure")].set_index("code")
    assert (
        structures.loc["FR", "structure_type"] == "fault"
        and structures.loc["XX", "structure_type"] == ""
    )
    assert structures.loc["FR", "from_m"] == structures.loc["FR", "to_m"] == 2.0


def test_a_file_no_layout_holds_is_refused_with_the_reason_and_the_rest_are_read(tmp_path):
    import geopandas as gpd
    from shapely.geometry import Point

    logs.english_log(tmp_path / "a.gpkg", logs.Frame(START, 40.0, 0.5), EPSG)
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["sample"]}, geometry=[Point(START)], crs=f"EPSG:{EPSG}"
    ).to_file(tmp_path / "b.gpkg", layer="soil_points", driver="GPKG")
    read = _read(tmp_path)
    assert [trench.trench_id for trench in read.trenches] == ["NK26-CH902"]
    (refused,) = read.refused
    assert refused["file"] == "b.gpkg"
    assert refused["reason"].startswith("matches no trench log layout")
    # The reason names, for each layout, what the file lacks.
    assert "qfield_wall_panels: no layer matching 'wall_panel'" in refused["reason"]
    assert "channel_log_local_frame" in refused["reason"]
    assert read.sources[0]["refused"] == 1


def test_a_georeferenced_wall_log_is_placed_on_its_trace_and_named_by_its_file(tmp_path):
    """A wall log names its trench only in its file's name. Its line is its own trace, through
    the sample intervals by chainage; its units, vein and fault are read from the first scale
    case the layout lists that the file holds (1:25 here, 1:100 where there is no 1:25); and
    its position uncertainty is the root mean square of its check points' differences, each
    compared at the chainage it records, the start anchor not being a check."""

    frame = logs.Frame(START, 220.0, 0.4)
    logs.wall_georef_log(
        tmp_path / "NK26-CH905_WALL_GEOREF_UTM47N_PROVISIONAL_R3.gpkg", frame, EPSG
    )
    logs.wall_georef_log(
        tmp_path / "NK26-CH906_WALL_GEOREF_UTM47N_PROVISIONAL_R1.gpkg",
        logs.Frame((274_100.0, 5_013_900.0), 250.0, 0.4),
        EPSG,
        scales=("50", "100"),
    )
    read = _read(tmp_path)
    assert read.refused == []
    trenches = {trench.trench_id: trench for trench in read.trenches}
    assert set(trenches) == {"NK26-CH905", "NK26-CH906"}
    trench = trenches["NK26-CH905"]
    assert trench.layout == "wall_log_georeferenced"
    assert trench.length_m == pytest.approx(4.0)
    assert trench.azimuth_deg == pytest.approx(220.0, abs=1e-6)
    assert trench.line.coords[0] == pytest.approx(START, abs=1e-6)
    assert len(trench.stretches) == 4
    assert _counts(trench) == {"lithology": 2, "vein": 1, "structure": 1}
    rows = trench.intervals.set_index("code")
    assert rows.loc["GRN", "name"] == "Granite"
    assert rows.loc["GRN", "description"] == "Granite 0.0-2.5"
    assert rows.loc["FLT", "structure_type"] == "fault" and rows.loc["FLT", "dip_deg"] == 40.0
    assert rows.loc["Qz", "dip_direction_deg"] == 60.0
    checks = trench.georeference["checks"]
    assert [(item["code"], item["chainage_m"], item["stands_for"]) for item in checks] == [
        ("END_WRITTEN", 4.0, "end"),
        ("NK26-CH905-02", 1.0, None),
    ]
    assert [item["difference_m"] for item in checks] == pytest.approx([0.6, 0.8])
    assert trench.georeference["position_sd_m"] == pytest.approx(math.sqrt(0.5), abs=0.01)
    other = trenches["NK26-CH906"]
    assert set(other.intervals.loc[other.intervals["kind"].eq("lithology"), "name"]) == {
        "Granite",
        "Tuff",
    }


def test_a_wall_log_whose_name_holds_no_trench_id_is_refused(tmp_path):
    logs.wall_georef_log(tmp_path / "NK26-CH905.gpkg", logs.Frame(START, 40.0, 0.4), EPSG)
    read = _read(tmp_path)
    assert read.trenches == []
    (refused,) = read.refused
    assert refused["reason"] == (
        "its name holds no trench id by the layout's pattern '^(.+?)_WALL_GEOREF'"
    )


def test_wall_panel_returns_are_merged_and_a_lettered_chainage_is_a_leg_of_its_own(tmp_path):
    """Two QField returns of one trench: a panel saved again unchanged is one panel, one edited
    later keeps its later version, a spot's rock code paints its panel, and the panels chained
    ``<c>W`` form the trench's W leg, fitted on their own."""

    frame = logs.Frame((686_000.0, 5_452_000.0), 90.0, 1.3)
    logs.wall_panel_return(tmp_path / "r1.gpkg", frame, 32649, panels=range(0, 6), spots={2: "GRN"})
    logs.wall_panel_return(
        tmp_path / "r2.gpkg", frame, 32649, panels=range(4, 10), edited={4: '{"CHL"}'}
    )
    logs.wall_panel_return(tmp_path / "r3.gpkg", frame, 32649, panels=range(0, 4), leg="W")
    from mining_pipeline.core.geology.trench_logs import read_trench_logs

    source = _source(tmp_path, glob="r*.gpkg", georeference="measured")
    read = read_trench_logs([source], tmp_path, 32649)
    trenches = {trench.trench_id: trench for trench in read.trenches}
    assert set(trenches) == {"TR26-T1", "TR26-T1 (W)"}
    main, leg = trenches["TR26-T1"], trenches["TR26-T1 (W)"]
    assert len(main.stretches) == 10 and len(leg.stretches) == 4
    assert main.length_m == 10.0 and main.azimuth_deg == pytest.approx(90.0, abs=1e-6)
    assert leg.azimuth_deg == pytest.approx(270.0, abs=1e-6)
    assert main.stretches["depth_m"].unique().tolist() == [2.0]
    assert main.stretches["width_m"].unique().tolist() == [1.3]
    assert main.stretches["wall"].unique().tolist() == ["left"]
    altered = main.intervals[main.intervals["kind"].eq("alteration")]
    assert altered.loc[altered["from_m"].eq(4.0), "code"].tolist() == ["CHL"]
    assert sorted(altered.loc[altered["from_m"].eq(5.0), "code"]) == ["SER", "SIL"]
    assert set(altered["name"]) == {"Silicification", "Sericitization", "Chloritization"}
    rock = main.intervals[main.intervals["kind"].eq("lithology")]
    assert rock[["from_m", "to_m", "code", "name", "wall"]].values.tolist() == [
        [2.0, 3.0, "GRN", "Granite", "left"]
    ]
    assert main.georeference["status"] == "measured"
    assert main.georeference["position_sd_m"] == pytest.approx(5.0, abs=0.01)
    assert read.sources[0]["versions_replaced"] >= 1


def test_a_trench_logged_at_one_chainage_is_marked_where_its_panels_lie(tmp_path):
    """Panels at one chainage give no line, so the trench is not placed on one but marked at
    their mean position with its log; one with panels at two chainages is placed as before."""

    from mining_pipeline.core.geology.trench_logs import read_trench_logs

    frame = logs.Frame((686_000.0, 5_452_000.0), 90.0, 1.3)
    logs.wall_panel_return(tmp_path / "a.gpkg", frame, 32649, trench="TR26-T1", panels=range(0, 4))
    logs.wall_panel_return(
        tmp_path / "b.gpkg", frame, 32649, trench="TR26-T2", panels=range(7, 8), spots={7: "GRN"}
    )
    # Two panels 1 m apart in chainage but 2 km apart on the ground: neither can be told the
    # one saved elsewhere, so the trench is neither placed nor marked.
    far = logs.Frame((688_000.0, 5_452_000.0), 90.0, 1.3)
    logs.wall_panel_return(tmp_path / "c.gpkg", frame, 32649, trench="TR26-T3", panels=range(1, 2))
    logs.wall_panel_return(tmp_path / "d.gpkg", far, 32649, trench="TR26-T3", panels=range(2, 3))
    source = _source(tmp_path, glob="*.gpkg", georeference="measured")
    read = read_trench_logs([source], tmp_path, 32649)
    assert [trench.trench_id for trench in read.trenches] == ["TR26-T1"]
    (refused,) = read.sources[0]["not_placed"]
    assert refused["trench_id"] == "TR26-T3"
    assert (
        "2 positioned panels over about 2 m of chainage lie up to 2,001 m apart"
        in (refused["reason"])
    )
    (marked,) = read.marked
    assert marked.trench_id == "TR26-T2" and marked.chainage_m == (7.0, 8.0)
    assert marked.point == pytest.approx(frame.at(7.5))
    assert marked.intervals.loc[marked.intervals["kind"].eq("lithology"), "code"].tolist() == [
        "GRN"
    ]
    assert marked.stretches["depth_m"].tolist() == [2.0]
    assert marked.georeference["position_sd_m"] == 5.0 and marked.georeference["checks"] == []
    (record,) = read.sources
    assert record["trenches"] == 1
    assert record["one_chainage"] == [
        {
            "trench_id": "TR26-T2",
            "chainage_m": [7.0, 8.0],
            "point": [round(value, 2) for value in frame.at(7.5)],
        }
    ]


def test_measured_planes_name_each_reading_once_in_grid_north(tmp_path):
    """A structural point that repeats a vein's own reading is that vein; a reading with no
    attitude is no plane; magnetic azimuths are turned by the declination less the grid's
    convergence."""

    from mining_pipeline.core.geology.attitudes import grid_convergence
    from mining_pipeline.core.geology.trench_logs import measured_planes

    logs.cyrillic_log(tmp_path / "log.gpkg", logs.Frame(START, 90.0, 0.5), EPSG)
    (grid,) = _read(tmp_path).trenches
    planes = measured_planes(grid)
    assert sorted(zip(planes["code"], planes["dip_direction_deg"], strict=True)) == [
        ("FR", 310.0),
        ("Qz", 60.0),
        ("XX", 100.0),
    ]
    assert planes.loc[planes["code"].eq("Qz"), "kind"].item() == "vein"
    assert planes["chainage_m"].tolist() == pytest.approx([1.25, 2.0, 3.5])
    assert planes["easting"].tolist() == pytest.approx(
        [START[0] + 1.25, START[0] + 2.0, START[0] + 3.5]
    )
    assert set(planes["georeference"]) == {"unverified"}
    (magnetic,) = _read(tmp_path, azimuth_reference="magnetic", declination_deg=-0.5).trenches
    turned = measured_planes(magnetic).set_index("code")["dip_direction_deg"]
    convergence = float(grid_convergence([START[0]], [START[1]], EPSG)[0])
    assert turned["FR"] == pytest.approx((310.0 - 0.5 - convergence) % 360.0, abs=0.01)


def test_a_trench_reads_as_the_interval_tables_the_structural_source_reads(tmp_path):
    from mining_pipeline.core.drilling.trench_tables import measured_attitudes
    from mining_pipeline.core.geology.trench_logs import as_trench_log

    logs.cyrillic_log(tmp_path / "log.gpkg", logs.Frame(START, 90.0, 0.5), EPSG)
    (trench,) = _read(tmp_path).trenches
    log = as_trench_log(trench)
    assert log.trench_id == "NK26-CH901" and log.length_m == 4.0
    assert set(log.zones["ZONE"]) == {"GRN", "TUF", "SIL-M", "SUL-L", "Qz"}
    assert sorted(log.structures["TYPE"]) == ["fault", "undifferentiated", "vein"]
    assert set(log.structures["GEOREFERENCE"]) == {"unverified"}
    assert measured_attitudes([log], types=["fault"]).tolist() == [[310.0, 45.0]]


def test_the_structure_declaration_reads_the_trench_planes_flagged_by_georeference(tmp_path):
    """A structure declaration's trench logs join its measurements as planes at their chainage,
    with the trench's georeference and position uncertainty; a code the layout gives no type is
    counted and not read; the files and the layouts are bound."""

    from mining_pipeline.core.geology import structures
    from mining_pipeline.core.geology.trench_logs import LAYOUTS

    logs.cyrillic_log(tmp_path / "log.gpkg", logs.Frame(START, 90.0, 0.5), EPSG)
    spec = structures.StructureSpec.model_validate(
        {
            "project": "Test",
            "trench_logs": [
                {
                    "title": "channels",
                    "path": ".",
                    "glob": "*.gpkg",
                    "azimuth_reference": "grid",
                }
            ],
        }
    )
    measured = structures.read_measurements(spec, tmp_path, EPSG)
    frame = measured.frame.set_index("source_type")
    assert sorted(frame.index) == ["FR", "Qz"]
    assert frame.loc["FR", "type"] == "fault" and frame.loc["FR", "georeference"] == "unverified"
    assert frame.loc["FR", "position_sd_m"] == pytest.approx(0.5, abs=0.01)
    assert frame.loc["FR", "identifier"] == "NK26-CH901 at 2 m"
    (source,) = measured.sources
    assert source["kind"] == "trench_logs" and source["undeclared_type_values"] == {"XX": 1}
    # The geology package's Methods and summary sheet count every source's rows read and kept.
    assert (source["rows"], source["kept"]) == (3, 2)
    paths = structures.source_paths(spec, tmp_path)
    assert (tmp_path / "log.gpkg") in paths and any(path.name == LAYOUTS for path in paths)


def test_a_reading_written_on_several_drawn_planes_of_a_trench_is_one_measurement(tmp_path):
    """Altan Jim's CH003 writes one joint reading, 100/35, on five fractures 2.16-2.63 m along
    its wall: the statistics count it once, at the fractures' mean position, its identifier
    naming each chainage; another trench's equal reading and another reading stay their own.
    The trench log itself keeps every drawn plane at its chainage."""

    from mining_pipeline.core.geology import structures
    from mining_pipeline.core.geology.trench_logs import measured_planes

    repeats = tuple(("FR", "Хагарал", at, 310, 45) for at in (2.4, 2.8)) + (
        ("FR", "Хагарал", 3.2, 312, 45),
    )
    logs.cyrillic_log(tmp_path / "a.gpkg", logs.Frame(START, 90.0, 0.5), EPSG, more_points=repeats)
    logs.cyrillic_log(
        tmp_path / "b.gpkg", logs.Frame((START[0], START[1] + 50), 90.0, 0.5), EPSG, "NK26-CH902"
    )
    spec = structures.StructureSpec.model_validate(
        {"project": "Test", "trench_logs": [
            {"title": "channels", "path": ".", "glob": "*.gpkg", "azimuth_reference": "grid"}
        ]}
    )  # fmt: skip

    measured = structures.read_measurements(spec, tmp_path, EPSG)

    faults = measured.frame[measured.frame["type"] == "fault"].set_index("identifier")
    assert sorted(faults.index) == [
        "NK26-CH901 at 2, 2.4, 2.8 m", "NK26-CH901 at 3.2 m", "NK26-CH902 at 2 m"
    ]  # fmt: skip
    one = faults.loc["NK26-CH901 at 2, 2.4, 2.8 m"]
    assert one["merged_rows"] == 3 and one["easting"] == pytest.approx(START[0] + 2.4)
    assert faults.loc["NK26-CH901 at 3.2 m", "merged_rows"] == 1
    first = next(s for s in measured.sources if s["title"] == "channels")
    assert (first["rows"], first["kept"], first["repeats_merged"]) == (9, 5, 2)
    (repeat,) = first["repeated_readings"]
    assert repeat["trench"] == "NK26-CH901" and repeat["chainages_m"] == [2.0, 2.4, 2.8]
    (trench,) = [t for t in _read(tmp_path).trenches if t.trench_id == "NK26-CH901"]
    assert (measured_planes(trench)["structure_type"] == "fault").sum() == 4


def test_every_declared_layout_is_a_valid_mapping_and_a_broken_one_is_refused():
    from pydantic import ValidationError

    from mining_pipeline.core.geology.trench_logs import Layout, TableMapping, load_layouts

    names = [layout.name for layout in load_layouts().layouts]
    assert names == [
        "qfield_wall_panels",
        "channel_log_cyrillic_fields",
        "channel_log_english_fields",
        "channel_log_floor_plan",
        "channel_log_local_frame",
        "wall_log_georeferenced",
    ]
    with pytest.raises(ValidationError, match="needs its code"):
        TableMapping.model_validate(
            {"kind": "lithology", "layer": "x", "columns": {"from_m": "a", "to_m": "b"}}
        )
    with pytest.raises(ValidationError, match="stands_for"):
        TableMapping.model_validate(
            {
                "kind": "check",
                "layer": "x",
                "columns": {"code": "c", "easting": "e", "northing": "n"},
            }
        )
    with pytest.raises(ValidationError, match="belongs to a check table"):
        TableMapping.model_validate(
            {
                "kind": "structure",
                "layer": "x",
                "stands_for": {"END": "end"},
                "columns": {"at_m": "a", "code": "c"},
            }
        )
    with pytest.raises(ValidationError, match="empty layer pattern"):
        TableMapping.model_validate(
            {"kind": "lithology", "layer": [], "columns": {"at_m": "a", "code": "c"}}
        )
    layout = load_layouts().layouts[-1].model_dump()
    with pytest.raises(ValidationError, match="needs a group"):
        Layout.model_validate({**layout, "file_trench_id": "_WALL_GEOREF"})
    with pytest.raises(ValidationError, match="unknown columns"):
        TableMapping.model_validate(
            {"kind": "vein", "layer": "x", "columns": {"at_m": "a", "code": "c", "colour": "x"}}
        )
