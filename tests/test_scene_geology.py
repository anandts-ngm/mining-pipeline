"""The 3-D view's Geology group: each declared map's units filled in their colours, the sealed
geology package's structures a layer per type, its lineament draft named as one, the structural
controls only by their stated rules from mapped data, and declared alteration and mineralization
drawn by their declared kinds."""

from __future__ import annotations

import ast
import json
import math
from pathlib import Path
from typing import get_args

import geopandas as gpd
import pytest
from pydantic import ValidationError
from shapely.geometry import LineString, MultiLineString, Point, Polygon, box

from mining_pipeline.products import color_ramps, geology_map, scene_geology
from mining_pipeline.products.geology_sheets import BEND_COLOURS, LINE_STYLES, LINE_WORDS
from mining_pipeline.products.scene_geology import (
    GeologyLayerSpec,
    IntrusiveContacts,
    check_declarations,
    geology_overlays,
)

EPSG = 32647
X, Y = 300_000.0, 5_000_000.0


def _frame(rows: list[dict], geometry: list) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(rows, geometry=geometry, crs=EPSG)  # ty: ignore[no-matching-overload]


def _package(tmp_path: Path, *, bends: bool = True) -> Path:
    """A sealed geology package run's scientific folder: two mapped faults crossing, a joint, a
    vein set, terrain lineaments and a magnetic edge, two attitudes, crossings of every pair of
    sets and, where ``bends``, a bend of each sense."""

    scientific = tmp_path / "runs" / "geo-run" / "phases" / "06" / "scientific"
    package = scientific / "package"
    package.mkdir(parents=True)
    path = package / "Test_Geology.gpkg"
    traces = [
        ("mapped fault", "Sheet faults", LineString([(X, Y), (X + 1000, Y + 1000)])),
        ("mapped fault", "Sheet faults", LineString([(X, Y + 1000), (X + 1000, Y)])),
        ("mapped joint", "Field joints", LineString([(X, Y + 200), (X + 300, Y + 200)])),
        ("mapped vein", "Sheet veins", LineString([(X, Y + 400), (X + 300, Y + 400)])),
        ("mapped contact", "Rock contacts", LineString([(X, Y + 600), (X + 300, Y + 600)])),
    ]
    _frame(
        [{"source": source, "title": title, "line": n} for n, (source, title, _) in enumerate(traces)],
        [geometry for *_, geometry in traces],
    ).to_file(path, layer="traces")  # fmt: skip
    _frame(
        [{"source": "terrain lineament"}, {"source": "terrain lineament"}, {"source": "magnetic edge"}],
        [LineString([(X, Y - 100), (X + 500, Y - 100)]), LineString([(X, Y - 200), (X + 500, Y - 150)]),
         LineString([(X, Y - 300), (X + 500, Y - 300)])],
    ).to_file(path, layer="lineaments")  # fmt: skip
    _frame(
        [{"type": "bedding", "dip_direction_deg": 90.0, "dip_deg": 30.0, "identifier": "S1",
          "source_title": "Field attitudes"},
         {"type": "joint", "dip_direction_deg": 180.0, "dip_deg": 80.0, "identifier": None,
          "source_title": "Field attitudes"}],
        [MultiLineString([[(X + 470, Y + 500), (X + 530, Y + 500)], [(X + 500, Y + 500), (X + 515, Y + 500)]]),
         MultiLineString([[(X + 600, Y + 470), (X + 600, Y + 530)], [(X + 600, Y + 500), (X + 600, Y + 485)]])],
    ).to_file(path, layer="measurement_symbols")  # fmt: skip
    _frame(
        [{"source_a": "mapped fault", "source_b": "mapped fault", "line_a": 0, "line_b": 1, "angle_deg": 90.0},
         {"source_a": "mapped fault", "source_b": "terrain lineament", "line_a": 0, "line_b": 5, "angle_deg": 45.0},
         {"source_a": "terrain lineament", "source_b": "magnetic edge", "line_a": 5, "line_b": 7, "angle_deg": 60.0}],
        [Point(X + 500, Y + 500), Point(X + 100, Y + 100), Point(X + 200, Y - 100)],
    ).to_file(path, layer="crossings")  # fmt: skip
    if bends:
        _frame(
            [{"line": 0, "title": "Sheet faults", "bend": True, "opens_under": "dextral",
              "turn_from_trend_deg": 20.0, "fault_trend_deg": 45.0},
             {"line": 1, "title": "Sheet faults", "bend": True, "opens_under": "sinistral",
              "turn_from_trend_deg": -18.0, "fault_trend_deg": 135.0}],
            [LineString([(X, Y), (X + 70, Y + 70)]), LineString([(X, Y + 1000), (X + 70, Y + 930)])],
        ).to_file(path, layer="fault_bends")  # fmt: skip
    settings = {"crossing_minimum_angle_deg": 25.0, "bend_threshold_deg": 12.0, "piece_m": 50.0}
    (package / "Test_Geology_Facts.json").write_text(json.dumps({"settings": settings}))
    return scientific


def _map(tmp_path: Path) -> geology_map.GeologyMap:
    """A granite west of a schist, a strip of Quaternary cover along their north and a description
    field."""

    path = tmp_path / "geology.gpkg"
    _frame(
        [{"code": "G1", "words": "Granite"}, {"code": "S1", "words": "Schist"},
         {"code": "Q", "words": "Gravel"}],
        [box(X, Y, X + 500, Y + 900), box(X + 500, Y, X + 1000, Y + 900),
         box(X, Y + 900, X + 1000, Y + 1000)],
    ).to_file(path, layer="units")  # fmt: skip
    return geology_map.GeologyMap(
        title="Licence map", path=str(path), layer="units", unit="code", description="words"
    )


def _zones(tmp_path: Path) -> Path:
    path = tmp_path / "zones.gpkg"
    _frame(
        [{"kind": "SIL", "name": "Strong silicification", "rgb": "10,20,30"},
         {"kind": "LIM ", "name": "Limonite", "rgb": "#AABBCC"},
         {"kind": "CU", "name": "Copper-bearing zone", "rgb": "not a colour"},
         {"kind": "NONE", "name": "Unaltered", "rgb": ""}],
        [box(X, Y, X + 100, Y + 100), Polygon([(X + 200, Y), (X + 300, Y), (X + 300, Y + 100)]),
         box(X + 400, Y, X + 500, Y + 100), box(X + 600, Y, X + 700, Y + 100)],
    ).to_file(path, layer="zones")  # fmt: skip
    _frame(
        [{"kind": "SIL", "note": "red dots"}], [Point(X + 50, Y + 50)]
    ).to_file(path, layer="marks")  # fmt: skip
    return path


def _named(overlays: list[dict], name: str) -> list[dict]:
    return [record for record in overlays if record["name"] == name]


def test_each_map_is_a_filled_lithology_layer_in_its_unit_colours_with_its_descriptions(tmp_path):
    item = _map(tmp_path).model_copy(update={"area": "North"})

    overlays, facts, notes = geology_overlays(
        [item], [], None, base=tmp_path, epsg=EPSG, extent=(X, Y, X + 700, Y + 2000)
    )

    (record,) = overlays
    assert record["name"] == record["title"] == "Rock units · Licence map"
    assert record["area"] == "North" and record["role"] == "interpretation"
    assert "interpretation of field mapping" in record["scientific_metadata"]["what"]
    assert record["category"] == "geology" and record["geology_group"] == "Lithology"
    assert record["fill"] is True and record["label_role"] == "feature"
    # Geology opens hidden, one tick away (the owner's decision of 10 December 2026).
    assert record["visible_default"] is False
    colours = geology_map.read_all([item], tmp_path, EPSG)[0].colours
    assert {entry["key"]: entry["label"] for entry in record["classes"]} == {
        "G1": "G1 · Granite", "Q": "Q · Gravel", "S1": "S1 · Schist"
    }  # fmt: skip
    for entry in record["classes"]:
        assert entry["colour"] == pytest.approx(list(color_ramps.hex_to_rgb(colours[entry["key"]])))
    schist = next(ring for ring in record["rings"] if ring["cls"] == "S1")
    assert schist["attributes"] == {"unit": "S1", "description": "Schist", "map": "Licence map"}
    assert max(x for x, _ in schist["pts"]) == X + 700
    assert schist["pts"][0] == schist["pts"][-1]
    assert facts["layers"]["Lithology"] == {"Licence map": 3}
    assert facts["geology_run"] is None and facts["lacking"]["Structural controls"]
    assert notes == list(scene_geology.GEOLOGY_NOTES)
    assert geology_overlays([], [], None, base=tmp_path, epsg=EPSG)[0] == []


def test_a_units_class_reads_its_code_name_age_and_rocks_and_its_colour_is_the_packages(tmp_path):
    """Each class of a map's layer is its code, name, age and rocks as the packages' legends give
    them, a unit whose polygons describe it differently says so and each polygon's details give
    its own words, map and scale, the English the source writes beside its words is recorded for
    the page, and with the geology package's run the units take the colours the package drew
    them in, which the view's maps alone would not give."""

    from mining_pipeline.core.spatial.vector_io import write_layer
    from mining_pipeline.products import package_outputs

    path = tmp_path / "area.gpkg"
    _frame(
        [{"code": "G1", "name": "Bayanbulag", "age": "C₂", "rocks": "гранит", "en": "granite"},
         {"code": "G1", "name": "Bayanbulag", "age": "C₂", "rocks": "диорит", "en": "diorite"},
         {"code": "S1", "name": "Ulgii", "age": "D₁", "rocks": None, "en": None}],
        [box(X, Y, X + 100, Y + 100), box(X + 100, Y, X + 200, Y + 100),
         box(X + 200, Y, X + 300, Y + 100)],
    ).to_file(path, layer="units")  # fmt: skip
    item = geology_map.GeologyMap(
        title="Area map", path=path.name, layer="units", unit="code", name="name", age="age",
        description="rocks", description_en="en", scale="1:5,000",
    )  # fmt: skip
    run = _package(tmp_path)
    # The package drew the licence map beside the area's, so its colours are over both maps'
    # codes; the view drawing the area's map alone would colour G1 and S1 over theirs.
    package = geology_map.read_all([_map(tmp_path), item], tmp_path, EPSG)
    gpkg = run / "package" / "Test_Geology.gpkg"
    for written in package_outputs.geology_layers(package):
        write_layer(written.frame, gpkg, written.name, mode="a")

    overlays, facts, _ = geology_overlays([item], [], run, base=tmp_path, epsg=EPSG)

    (record,) = [ov for ov in overlays if ov["name"] == "Rock units · Area map"]
    labels = {entry["key"]: entry["label"] for entry in record["classes"]}
    assert labels == {
        "G1": "G1 · Bayanbulag · C₂ · description differs between its polygons: гранит (1); "
        "диорит (1)",
        "S1": "S1 · Ulgii · D₁ · not described on the source map",
    }  # fmt: skip
    colours = {entry["key"]: entry["colour"] for entry in record["classes"]}
    assert colours == {
        code: pytest.approx(list(color_ramps.hex_to_rgb(package[1].colours[code])))
        for code in ("G1", "S1")
    }  # fmt: skip
    alone = geology_map.read_all([item], tmp_path, EPSG)[0].colours
    assert alone["S1"] != package[1].colours["S1"]
    assert facts["unit_colours"] == "the geology package geo-run"
    first, second, third = record["rings"]
    assert first["attributes"] == {
        "unit": "G1", "name": "Bayanbulag", "age": "C₂", "description": "гранит",
        "description_in_English": "granite", "map": "Area map", "map_scale": "1:5,000",
    }  # fmt: skip
    assert second["attributes"]["description"] == "диорит"
    assert third["attributes"]["description"] == geology_map.UNDESCRIBED
    assert facts["differing_words"] == {
        "Area map": {
            "description": {"G1": [["гранит", 1], ["диорит", 1]]},
            "description_en": {"G1": [["granite", 1], ["diorite", 1]]},
        }
    }
    assert facts["source_english"] == {"гранит": "granite", "диорит": "diorite"}
    with pytest.raises(ValueError, match="no colour for"):
        geology_overlays(
            [item.model_copy(update={"unit": "rocks"})], [], run, base=tmp_path, epsg=EPSG
        )


def test_the_view_and_its_trench_walls_draw_each_map_in_the_source_colours_the_package_drew(
    tmp_path,
):
    """The source maps' own colours are the standard (the owner's decision of 14 December 2026):
    the geology package draws each map's units in them and records them on every polygon, and
    the view reads them back by map, so a code two maps colour differently keeps each map's
    colour in both. A trench wall, coloured by code alone, takes the first declared map's."""

    from mining_pipeline.core.spatial.vector_io import write_layer
    from mining_pipeline.products import package_outputs

    licence = tmp_path / "licence.gpkg"
    _frame(
        [{"code": "G1", "fill": "#F8CBCB"}, {"code": "S1", "fill": "248,203,203"},
         {"code": "Q", "fill": "#FBF2A9"}],
        [box(X, Y, X + 500, Y + 900), box(X + 500, Y, X + 1000, Y + 900),
         box(X, Y + 900, X + 1000, Y + 1000)],
    ).to_file(licence, layer="units")  # fmt: skip
    area = tmp_path / "area.gpkg"
    _frame(
        [{"code": "G1", "fill": "#A17257"}, {"code": "Q", "fill": None}],
        [box(X, Y, X + 100, Y + 100), box(X + 100, Y, X + 200, Y + 100)],
    ).to_file(area, layer="units")  # fmt: skip
    maps = [
        geology_map.GeologyMap(
            title="Licence map", path=licence.name, layer="units", unit="code", colour="fill"
        ),
        geology_map.GeologyMap(
            title="Area map", path=area.name, layer="units", unit="code", colour="fill",
            area="North",
        ),
    ]  # fmt: skip
    run = _package(tmp_path)
    drawn = geology_map.read_all(maps, tmp_path, EPSG)
    gpkg = run / "package" / "Test_Geology.gpkg"
    for written in package_outputs.geology_layers(drawn):
        write_layer(written.frame, gpkg, written.name, mode="a")

    read, colours_of = scene_geology.lithology_maps(maps, run, base=tmp_path, epsg=EPSG)
    overlays, _, _ = geology_overlays(maps, [], run, base=tmp_path, epsg=EPSG)

    assert colours_of == "the geology package geo-run"
    assert [layer.colours for layer in read] == [
        {"G1": "#f8cbcb", "Q": "#fbf2a9", "S1": drawn[0].colours["S1"]},
        {"G1": "#a17257", "Q": "#fbf2a9"},
    ]  # fmt: skip
    assert drawn[0].colours["S1"] != "#f8cbcb"
    for layer in read:
        (record,) = [ov for ov in overlays if ov["name"] == f"Rock units · {layer.title}"]
        assert {entry["key"]: entry["colour"] for entry in record["classes"]} == {
            code: pytest.approx(list(color_ramps.hex_to_rgb(colour)))
            for code, colour in layer.colours.items()
        }
    assert geology_map.code_colours(read) == {
        "G1": "#f8cbcb", "Q": "#fbf2a9", "S1": drawn[0].colours["S1"]
    }  # fmt: skip
    own, named = scene_geology.lithology_maps(maps, None, base=tmp_path, epsg=EPSG)
    assert [layer.colours for layer in own] == [layer.colours for layer in read]
    assert named == "the view's own maps, as the packages colour maps"


def test_the_packages_mapped_structures_are_a_layer_per_type_in_its_line_styles(tmp_path):
    overlays, facts, _ = geology_overlays([], [], _package(tmp_path), base=tmp_path, epsg=EPSG)

    assert facts["geology_run"] == "geo-run"
    (faults,) = _named(overlays, "Fault")
    assert faults["geology_group"] == "Structural geology" and "fill" not in faults
    assert faults["classes"] == [
        {"key": "Sheet faults", "label": "Mapped fault · Sheet faults", "count": 2,
         "colour": pytest.approx(list(color_ramps.hex_to_rgb(LINE_STYLES["mapped fault"][0])))}
    ]  # fmt: skip
    assert faults["rings"][0]["attributes"] == {"kind": "Fault", "source": "Sheet faults"}
    assert faults["scientific_metadata"]["geology_run"] == "geo-run"
    (fractures,) = _named(overlays, "Fracture")
    assert (
        fractures["line_style"] == "dashed"
        and fractures["classes"][0]["label"] == "Mapped fracture · Field joints"
    )
    assert [len(_named(overlays, name)) for name in ("Vein", "Geological contact")] == [1, 1]
    assert facts["layers"]["Structural geology"]["Fault"] == 2
    assert "Fault intersection" not in facts["layers"]["Structural geology"]
    (measured,) = _named(overlays, "Measured structures")
    assert measured["role"] == "observation"
    assert {entry["label"]: entry["count"] for entry in measured["classes"]} == {
        "Bedding": 1, "Joint": 1
    }  # fmt: skip
    bedding = next(ring for ring in measured["rings"] if ring["cls"] == "bedding")
    assert bedding["attributes"] | {"source": "x"} == {
        "type": "Bedding", "dip_direction_deg": 90.0, "dip_deg": 30.0, "identifier": "S1",
        "source": "x",
    }  # fmt: skip
    assert (
        len(measured["rings"]) == 4
        and facts["layers"]["Structural geology"]["Measured structures"] == 2
    )


def test_only_terrain_lineaments_are_drawn_and_named_as_the_unreviewed_draft(tmp_path):
    overlays, facts, notes = geology_overlays([], [], _package(tmp_path), base=tmp_path, epsg=EPSG)

    (draft,) = _named(overlays, scene_geology.LINEAMENT)
    assert draft["name"] == "Lineament (unreviewed draft)" and draft["line_style"] == "dashed"
    assert len(draft["rings"]) == 2
    assert all(ring["pts"][0][1] > Y - 250 for ring in draft["rings"])
    assert draft["classes"][0]["label"] == "Terrain lineament (unreviewed machine draft)"
    assert draft["rings"][0]["attributes"]["status"] == LINE_WORDS["terrain lineament"]
    assert not any("magnetic" in json.dumps(record) for record in overlays)
    assert facts["layers"]["Structural geology"][scene_geology.LINEAMENT] == 2
    assert any("never a structural control" in note for note in notes)


def test_fault_intersections_are_the_packages_crossings_of_two_mapped_faults_only(tmp_path):
    overlays, facts, _ = geology_overlays([], [], _package(tmp_path), base=tmp_path, epsg=EPSG)

    (crossings,) = _named(overlays, "Fault intersection")
    assert crossings["geology_group"] == "Structural controls" and crossings["fill"] is True
    (ring,) = crossings["rings"]
    assert ring["attributes"] == {"angle_deg": 90.0, "faults": "0 × 1"}
    distances = [math.dist(point, (X + 500, Y + 500)) for point in ring["pts"]]
    assert distances == pytest.approx([scene_geology.POINT_RADIUS_M] * len(distances), abs=0.01)
    assert ring["pts"][0] == ring["pts"][-1]
    assert "25 degrees" in facts["rules"]["Fault intersection"]
    assert crossings["scientific_metadata"]["rule"] == facts["rules"]["Fault intersection"]


def test_dilation_zones_are_the_packages_bends_by_the_slip_that_opens_them(tmp_path):
    overlays, facts, _ = geology_overlays([], [], _package(tmp_path), base=tmp_path, epsg=EPSG)

    (bends,) = _named(overlays, "Dilation zone")
    assert [(entry["label"], entry["count"]) for entry in bends["classes"]] == [
        ("Opens under dextral slip", 1), ("Opens under sinistral slip", 1)
    ]  # fmt: skip
    assert bends["classes"][0]["colour"] == pytest.approx(
        list(color_ramps.hex_to_rgb(BEND_COLOURS["dextral"]))
    )
    assert "turned 12 degrees" in facts["rules"]["Dilation zone"]
    assert "about 50 m" in facts["rules"]["Dilation zone"]

    overlays, facts, _ = geology_overlays(
        [], [], _package(tmp_path / "unbent", bends=False), base=tmp_path, epsg=EPSG
    )
    assert not _named(overlays, "Dilation zone")
    assert "Dilation zone" in facts["lacking"]["Structural controls"]


def test_declared_zones_are_drawn_by_their_kinds_and_points_as_small_filled_circles(tmp_path):
    path = _zones(tmp_path)
    zones = GeologyLayerSpec.model_validate(
        {"title": "Area zones", "path": path.name, "layer": "zones", "area": "North",
         "type": {"field": "kind", "values": {
             "Silicification": ["SIL"], "Iron-oxide alteration": ["LIM"],
             "Mineralization zone": ["CU"]}},
         "label": "name", "colour": "rgb", "basis": "the area map's legend"}
    )  # fmt: skip
    marks = GeologyLayerSpec(
        title="Area marks", path=path.name, layer="marks", type="Silicification",
        description="note", area="North",
    )  # fmt: skip

    overlays, facts, notes = geology_overlays([], [zones, marks], None, base=tmp_path, epsg=EPSG)

    (silica,) = _named(overlays, "Silicification")
    assert silica["geology_group"] == "Hydrothermal alteration" and silica["area"] == "North"
    assert silica["fill"] is True and silica["role"] == "observation"
    by_label = {entry["label"]: entry for entry in silica["classes"]}
    assert by_label["Strong silicification"]["colour"] == pytest.approx(
        [10 / 255, 20 / 255, 30 / 255]
    )
    assert by_label["Silicification"]["colour"] == pytest.approx(
        list(color_ramps.hex_to_rgb(scene_geology.LAYERS["Silicification"][1]))
    )
    circle = next(ring for ring in silica["rings"] if ring["attributes"]["source"] == "Area marks")
    assert circle["attributes"]["description"] == "red dots"
    assert all(
        math.dist(point, (X + 50, Y + 50)) == pytest.approx(scene_geology.POINT_RADIUS_M, abs=0.01)
        for point in circle["pts"]
    )
    (iron,) = _named(overlays, "Iron-oxide alteration")
    assert iron["classes"][0]["colour"] == pytest.approx(list(color_ramps.hex_to_rgb("#aabbcc")))
    (copper,) = _named(overlays, "Mineralization zone")
    assert copper["geology_group"] == "Mineralization"
    assert copper["classes"][0]["colour"] == pytest.approx(
        list(color_ramps.hex_to_rgb(scene_geology.LAYERS["Mineralization zone"][1]))
    )
    assert "JORC" in copper["scientific_metadata"]["reporting"]
    assert copper["rings"][0]["attributes"] == {
        "kind": "Mineralization zone", "recorded_as": "CU", "legend": "Copper-bearing zone",
        "source": "Area zones",
    }  # fmt: skip
    assert facts["sources"][0]["undeclared_values"] == {"NONE": 1}
    assert facts["sources"][0]["drawn"] == {
        "Silicification": 1, "Iron-oxide alteration": 1, "Mineralization zone": 1
    }  # fmt: skip
    assert facts["layers"]["Hydrothermal alteration"]["Silicification"] == 2
    assert any("JORC" in note for note in notes)


def test_a_declared_source_is_drawn_in_place_of_the_package_traces_it_names(tmp_path):
    path = tmp_path / "veins.gpkg"
    _frame([{"class": "ORE_VEIN"}], [LineString([(X, Y + 400), (X + 300, Y + 400)])]).to_file(
        path, layer="veins"
    )
    veins = GeologyLayerSpec(
        title="Sheet ore veins", path=path.name, type="Mineralized vein",
        instead_of=("Sheet veins",),
    )  # fmt: skip
    run = _package(tmp_path)

    overlays, facts, _ = geology_overlays([], [veins], run, base=tmp_path, epsg=EPSG)

    assert not _named(overlays, "Vein")
    (ore,) = _named(overlays, "Mineralized vein")
    assert ore["geology_group"] == "Mineralization" and "fill" not in ore
    assert facts["replaced_traces"] == ["Sheet veins"]
    with pytest.raises(ValueError, match="did not read"):
        geology_overlays(
            [], [veins.model_copy(update={"instead_of": ("Sheet vains",)})], run, base=tmp_path,
            epsg=EPSG,
        )  # fmt: skip


def test_favourable_contacts_are_where_a_declared_intrusive_unit_meets_bedrock(tmp_path):
    item = _map(tmp_path)
    contacts = IntrusiveContacts(map=item.title, intrusive=("G1",), cover=("Q",), basis="test")

    overlays, facts, _ = geology_overlays(
        [item], [], None, base=tmp_path, epsg=EPSG, intrusive_contacts=[contacts]
    )

    (favourable,) = _named(overlays, "Favourable contact")
    assert favourable["geology_group"] == "Structural controls"
    (ring,) = favourable["rings"]
    # The shared edge, with at most the tolerance of the edges meeting it at its two corners.
    tolerance = scene_geology.CONTACT_TOLERANCE_M
    assert all(X + 500 - tolerance <= x <= X + 500 for x, _ in ring["pts"])
    assert min(y for _, y in ring["pts"]) == Y and max(y for _, y in ring["pts"]) == Y + 900
    assert LineString(ring["pts"]).length <= 900 + 2 * tolerance
    (rule,) = facts["rules"]["Favourable contact"]
    assert rule["units_not_on_the_map"] == [] and "G1" in rule["rule"]
    assert facts["layers"]["Structural controls"]["Favourable contact"] == 1

    with pytest.raises(ValueError, match="not one of"):
        check_declarations([item], [], [contacts.model_copy(update={"map": "Other"})], [])
    with pytest.raises(ValueError, match="geology layer"):
        check_declarations(
            [item], [GeologyLayerSpec(title="Z", path="z.gpkg", type="Skarn", area="Wset")], [],
            ["West"],
        )  # fmt: skip
    check_declarations([item], [], [contacts], [])


def test_every_kind_has_a_layer_a_heading_and_a_colour_and_the_notes_hold_no_numbers():
    kinds = set(get_args(scene_geology.GeologyKind))
    assert kinds <= set(scene_geology.LAYERS)
    assert {group for group, _ in scene_geology.LAYERS.values()} <= set(
        scene_geology.GEOLOGY_GROUPS
    )
    styled = {*scene_geology.TRACE_LAYERS.values(), scene_geology.LINEAMENT,
              scene_geology.MEASURED, scene_geology.DILATION}  # fmt: skip
    for name, (_, colour) in scene_geology.LAYERS.items():
        assert bool(colour) != (name in styled), name
    assert not any(
        character.isdigit() for note in scene_geology.GEOLOGY_NOTES for character in note
    )
    with pytest.raises(ValidationError, match="more than one geology layer"):
        GeologyLayerSpec.model_validate(
            {"title": "Z", "path": "z.gpkg",
             "type": {"field": "k", "values": {"Skarn": ["S"], "Greisen": [" S"]}}}
        )  # fmt: skip
    with pytest.raises(ValidationError):
        GeologyLayerSpec.model_validate({"title": "Z", "path": "z.gpkg", "type": "Ore body"})
    with pytest.raises(ValidationError):
        GeologyLayerSpec.model_validate(
            {"title": "Z", "path": "z.gpkg", "type": "Skarn", "satellite": "aster"}
        )


def test_the_group_reads_no_satellite_or_magnetic_product():
    source = Path(scene_geology.__file__).read_text(encoding="utf-8")
    imported = {
        node.module or ""
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom)
    }
    assert not {
        module
        for module in imported
        if any(
            word in module for word in ("satellite", "remote_sensing", "mineral_system", "magnetic")
        )
    }
