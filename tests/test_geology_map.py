"""A delivered geological map drawn under a package's maps, in its QGIS project and in the 3-D
view, and nothing changed where no map is declared."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import box

from mining_pipeline.products import color_ramps, geology_map, map_sheets, package_outputs
from mining_pipeline.products.sheet_labels import ClearLegend

EPSG = 32647


def _map(path: Path, *, crs=EPSG, layer="geology_lithology ", field="unit_code ", bounds=None):
    """Two units side by side and one polygon without a unit, under names ending in spaces as
    Nudengiin Khar's Nogoon Tolgoi map writes them."""

    west, south, east, north = bounds or (271_000.0, 5_010_000.0, 273_000.0, 5_012_000.0)
    middle = (west + east) / 2
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {field: [" U02", "U01", None]},
        geometry=[box(west, south, middle, north), box(middle, south, east, north),
                  box(west, south, west + 10, south + 10)],
        crs=crs,
    ).to_file(path, layer=layer)  # fmt: skip
    return path


def test_unit_colours_follow_the_sorted_codes_and_never_shuffle():
    first = color_ramps.geology_unit_colours(["U03", "U01", "U02", "U01"])
    again = color_ramps.geology_unit_colours(["U02", "U03", "U01"])
    assert list(first) == ["U01", "U02", "U03"] and first == again
    assert len(set(first.values())) == 3
    many = color_ramps.geology_unit_colours([f"U{number:02d}" for number in range(61)])
    assert len(set(many.values())) == 60 and many["U60"] == many["U00"]


def test_a_map_is_read_by_its_trimmed_names_and_its_file_is_left_untouched(tmp_path):
    path = _map(tmp_path / "geology.gpkg", crs=4326, bounds=(96.09, 45.21, 96.11, 45.23))
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    item = geology_map.GeologyMap(
        title="Licence", path=str(path), layer="geology_lithology", unit="unit_code"
    )

    layer = geology_map.read(item, path, EPSG)

    assert list(layer.units[geology_map.UNIT]) == ["U02", "U01"]
    assert layer.units.crs.to_epsg() == EPSG
    assert list(layer.colours) == ["U01", "U02"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert sorted(item.name for item in tmp_path.iterdir()) == ["geology.gpkg"]
    with pytest.raises(ValueError, match="no field"):
        geology_map.read(item.model_copy(update={"unit": "lithology"}), path, EPSG)
    with pytest.raises(ValueError, match="no single layer"):
        geology_map.read(item.model_copy(update={"layer": "faults"}), path, EPSG)


def test_a_legend_sets_an_index_below_the_line_and_names_each_unit_as_the_source_map_does(
    tmp_path,
):
    """Nergui Undur's master map writes the Holocene's index after an underscore ('Q_IV') beside
    codes set with subscript digits ('D₂'), describes most units and leaves a lamprophyre whose
    index is partly illegible ('δπJ [?]') undescribed. Its aeolian sands carry their genetic
    index in Cyrillic after the code ('Q_IV э'), which the sheets printed as recorded."""

    path = tmp_path / "geology.gpkg"
    west, south = 271_000.0, 5_010_000.0
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "code": ["Q_IV э", "D₂", "D₂", "D₂", "δπJ [?]"],
            "about ": ["Q_IV э — Eolian sand", "Middle Devonian", "Middle  Devonian ",
                       "Givetian", None],
        },
        geometry=[box(west + 100 * k, south, west + 100 * (k + 1), south + 100) for k in range(5)],
        crs=EPSG,
    ).to_file(path, layer="units")  # fmt: skip
    item = geology_map.GeologyMap(title="Licence", path=path.name, unit="code", description="about")

    layer = geology_map.read(item, path, EPSG)

    assert layer.descriptions == {"Q_IV э": "Eolian sand", "D₂": "Middle Devonian; Givetian"}
    # A sheet writes the codes as a geological map does: the aeolian index before the age in
    # its Latin letter, and the uncertain reading as a query mark; the data keep them as recorded.
    assert geology_map.unit_label("Q_IV э") == r"vQ$_{\mathregular{IV}}$"
    assert geology_map.readable_code("δπJ [?]") == "δπJ?"
    assert geology_map.readable_code("Q_IV  ю") == "Q_IV ю"
    assert geology_map.unit_label("D₂") == geology_map.unit_label("D₂") == "D₂"
    assert geology_map.legend_label(layer, "D₂") == "D₂: Middle Devonian; Givetian"
    assert geology_map.legend_label(layer, "δπJ [?]") == "δπJ? (not described on the source map)"
    # Wrapped by the width the code is drawn at, not its mathtext's, and never inside the code.
    assert geology_map.legend_label(layer, "Q_IV э", width=12).split("\n") == [
        r"vQ$_{\mathregular{IV}}$:",
        "Eolian sand",
    ]
    assert geology_map.legend_label(layer, "Q_IV э", width=24).split("\n") == [
        r"vQ$_{\mathregular{IV}}$: Eolian sand"
    ]
    plain = geology_map.read(item.model_copy(update={"description": None}), path, EPSG)
    assert plain.descriptions is None
    assert geology_map.legend_label(plain, "δπJ [?]") == "δπJ?"
    qml = geology_map.style(layer)
    assert "D₂: Middle Devonian; Givetian" in qml
    assert "δπJ [?]: not described on the source map" in qml

    figure = map_sheets.new_sheet()
    frame = (west, west + 500, south - 200, south + 300)
    axes = map_sheets.base_map(figure, (0.1, 0.1, 0.8, 0.8), frame, epsg=EPSG, geology=(layer,))
    figure.canvas.draw()
    (legend,) = [child for child in axes.get_children() if isinstance(child, ClearLegend)]
    assert [text.get_text().split(":")[0] for text in legend.get_texts()] == [
        "D₂", "vQ$_{\\mathregular{IV}}$", "δπJ? (not described on the source map)"
    ]  # fmt: skip
    with pytest.raises(ValueError, match="no field"):
        geology_map.read(item.model_copy(update={"description": "lithology"}), path, EPSG)


def test_an_overlay_is_hatched_over_the_units_it_lies_on(tmp_path):
    """Tsagaan Del's 2026 map cuts its alteration zones (A01-A04) out of the units they alter,
    keeping each zone's unit in ``geol_index``: drawn by ``negj_kod`` the map showed four
    alteration colours and no rock beneath them. Drawn by ``geol_index`` with the zones as an
    overlay, each zone is filled as its rock and hatched by its alteration class."""

    path = tmp_path / "tsagaan_del.gpkg"
    west, south = 271_000.0, 5_010_000.0
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "negj_kod": ["U07", "A01", "A03", "U04", "A02"],
            "geol_index": ["D₁ul", "D₁ul", "D₁ul", "γ₂C₂b", "γ₂C₂b"],
            "ner": ["basalt", "strong limonite", "moderate limonite", "granite", "silica"],
        },
        geometry=[box(west + 100 * k, south, west + 100 * (k + 1), south + 100) for k in range(5)],
        crs=EPSG,
    ).to_file(path, layer="TsagaanDel_polygon")  # fmt: skip
    overlay = {"title": "Alteration", "field": "negj_kod", "values": ["A01", "A02", "A03", "A04"],
               "description": "ner"}  # fmt: skip
    item = geology_map.GeologyMap.model_validate(
        {"title": "Tsagaan Del", "path": path.name, "unit": "geol_index", "overlay": overlay}
    )

    layer = geology_map.read(item, path, EPSG)

    assert list(layer.colours) == ["D₁ul", "γ₂C₂b"]
    assert layer.overlay is not None
    assert list(layer.overlay.zones[geology_map.CLASS]) == ["A01", "A03", "A02"]
    assert layer.overlay.descriptions == {
        "A01": "strong limonite", "A02": "silica", "A03": "moderate limonite"
    }  # fmt: skip
    qml = geology_map.overlay_style(layer.overlay)
    assert "A01: strong limonite" in qml
    assert "b_diagonal" in qml and "f_diagonal" in qml and "diagcross" in qml
    figure = map_sheets.new_sheet()
    axes = figure.add_axes((0.1, 0.1, 0.8, 0.8))
    handles = geology_map.draw(axes, (layer,), (west, west + 500, south, south + 100))
    labels = [handle.get_label() for handle in handles]
    assert labels[:2] == ["D₁ul", "γ₂C₂b"]
    assert labels[2:] == [
        "Alteration: A01: strong limonite", "Alteration: A02: silica",
        "Alteration: A03: moderate limonite",
    ]  # fmt: skip
    assert len({handle.get_hatch() for handle in handles[2:]}) == 3
    # Drawn as contacts over a grid, the overlay is left out: hatching would hide the grid.
    assert len(geology_map.draw(axes, (layer,), (west, west + 500, south, south + 100),
                                fill=False)) == 1  # fmt: skip
    written = package_outputs.geology_layers((layer,))
    assert [item.name for item in written] == ["geology_1_overlay", "geology_1"]
    assert "with alteration (3 classes) hatched" in geology_map.statement((layer,))[0]


def test_the_units_legend_is_as_small_as_its_entries_and_stands_where_it_covers_least(tmp_path):
    """Nergui Undur's Zuun map joined its two maps' long titles on one line, a box across most of
    the map's width over its lower fifth, and its licence map set the box over Khargant's lines
    in the lower right, with the upper left clear."""

    import numpy as np

    path = _map(tmp_path / "geology.gpkg")
    titles = (
        "Heseg Uul geology master v3 (F-3694 1:10,000 digitisation)",
        "Heseg Uul skarnification (the master's legend IV.3.A overlay)",
    )
    layers = tuple(
        geology_map.read(
            geology_map.GeologyMap(title=title, path=str(path), unit="unit_code"), path, EPSG
        )
        for title in titles
    )
    frame = (271_000.0, 273_000.0, 5_010_000.0, 5_012_000.0)
    figure = map_sheets.new_sheet()
    axes = map_sheets.base_map(figure, (0.1, 0.1, 0.6, 0.75), frame, epsg=EPSG, geology=layers)
    # Faults drawn after the legend, crowded into the right half of the map.
    for east in np.linspace(272_100.0, 272_950.0, 30):
        axes.plot([east, east], [frame[2], frame[3]], color="black", lw=0.6)
    figure.canvas.draw()
    renderer = figure.canvas.get_renderer()
    (legend,) = [child for child in axes.get_children() if isinstance(child, ClearLegend)]
    box = legend.get_window_extent(renderer)
    plot = axes.get_window_extent(renderer)
    # Each title on lines of its own, no wider than they need to be beside two short codes.
    assert legend.get_title().get_text().count("\n") >= 3
    assert box.width < 0.3 * plot.width
    # The box stands in the left half, clear of every fault, and of the scale bar in the lower
    # left, where a box in the lower right covered the faults.
    assert box.x1 < plot.x0 + plot.width / 2
    furniture = [
        child.get_window_extent(renderer)
        for child in axes.get_children()
        if child.get_gid() == "map-furniture"
    ]
    assert furniture and not [item for item in furniture if item.overlaps(box)]


def test_a_code_two_maps_share_takes_one_colour_on_both(tmp_path):
    """Nudengiin Khar's licence map and its Nogoon Tolgoi map both hold δ₁C₂b; the colours are
    assigned once over the union of the licence's codes, and a code one map alone holds takes a
    slot of its own from the same sequence."""

    def unit_map(name: str, units: list[str]) -> Path:
        path = tmp_path / f"{name}.gpkg"
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"unit_code": units},
            geometry=[box(271_000.0 + 100 * i, 5_010_000.0, 271_090.0 + 100 * i, 5_010_090.0)
                      for i in range(len(units))],
            crs=EPSG,
        ).to_file(path, layer="units")  # fmt: skip
        return path

    licence = unit_map("licence", ["D₁ul", "δ₁C₂b", "νδ₁C₂b", "apQ₂"])
    detail = unit_map("nogoon_tolgoi", ["δ₁C₂b", "D₁ul", "U01"])
    items = [
        geology_map.GeologyMap(title="Licence", path=licence.name, unit="unit_code"),
        geology_map.GeologyMap(
            title="Nogoon Tolgoi", path=detail.name, unit="unit_code", area="Nogoon Tolgoi"
        ),
    ]

    first, second = geology_map.read_all(items, tmp_path, EPSG)

    assert first.colours["δ₁C₂b"] == second.colours["δ₁C₂b"]
    assert first.colours["D₁ul"] == second.colours["D₁ul"]
    union = color_ramps.geology_unit_colours(["D₁ul", "δ₁C₂b", "νδ₁C₂b", "apQ₂", "U01"])
    assert first.colours | second.colours == union
    assert set(second.colours) == {"δ₁C₂b", "D₁ul", "U01"}
    assert geology_map.read_all(list(reversed(items)), tmp_path, EPSG)[1].colours == first.colours


def test_an_area_sheet_draws_its_own_map_and_every_other_sheet_the_licence_map(tmp_path):
    path = _map(tmp_path / "geology.gpkg")
    licence = geology_map.read(
        geology_map.GeologyMap(title="Licence", path=str(path), unit="unit_code"), path, EPSG
    )
    detail = geology_map.read(
        geology_map.GeologyMap(
            title="Altan Jim", path=str(path), unit="unit_code", area="Altan Jim"
        ),
        path,
        EPSG,
    )
    layers = (licence, detail)
    assert geology_map.for_sheet(layers) == (licence,)
    assert geology_map.for_sheet(layers, "Altan Jim") == (detail,)
    assert geology_map.for_sheet(layers, "Nogoon Tolgoi") == (licence,)
    assert geology_map.for_sheet(()) == ()


@pytest.mark.parametrize("area", ["Nogoon Tolgoi ", "Altan-Jim"])
def test_a_map_for_an_area_the_specification_does_not_declare_is_refused(area):
    """A misspelt or renamed area would leave its map drawn on no sheet: every specification that
    declares maps refuses one whose area is not among its own areas as it loads."""

    from pydantic import ValidationError

    from mining_pipeline.engine.workflows.interpretation_scene import SceneSpec
    from mining_pipeline.products import ip_package, licence_project, magnetics_package
    from mining_pipeline.products.sheet_package import PresentationSpec

    outline = {"path": "areas.kmz", "layer": "Area Features"}
    declared = [{"name": "Nogoon Tolgoi", **outline, "feature": 1},
                {"name": "Altan Jim", **outline, "feature": 6}]  # fmt: skip
    maps = [
        {"title": "Licence", "path": "licence.gpkg", "unit": "unit_code"},
        {"title": "NT", "path": "nt.gpkg", "unit": "legend_code", "area": "Nogoon Tolgoi"},
        {"title": "AJ", "path": "aj.gpkg", "unit": "legend_index", "area": "Altan Jim"},
    ]
    common = {"project": "NK", "epsg": EPSG, "boundary": "licence.gpkg"}
    specifications = [
        (PresentationSpec, "areas", {"elements": ["Cu"]}),
        (magnetics_package.PackageSpec, "detail_areas", {}),
        (ip_package.PackageSpec, "detail_areas", {}),
        (licence_project.LicenceProjectSpec, "areas", {}),
        (SceneSpec, "areas", {"terrain": "dem.tif"}),
    ]
    for model, key, extra in specifications:
        document = common | extra | {key: declared}
        assert len(model.model_validate(document | {"geology": maps}).geology) == 3
        # A map of no area needs no area declared.
        assert model.model_validate(common | extra | {"geology": maps[:1]}).geology
        wrong = [*maps[:2], maps[2] | {"area": area}]
        with pytest.raises(ValidationError, match=f"declared for the area '{area}'"):
            model.model_validate(document | {"geology": wrong})
        with pytest.raises(ValidationError, match="'NT' is declared for the area 'Nogoon Tolgoi'"):
            model.model_validate(common | extra | {"geology": maps[1:2]})


def test_the_underlay_is_drawn_only_where_declared(tmp_path):
    path = _map(tmp_path / "geology.gpkg")
    layer = geology_map.read(
        geology_map.GeologyMap(title="Licence", path=str(path), unit="unit_code"), path, EPSG
    )
    frame = (271_000.0, 273_000.0, 5_010_000.0, 5_012_000.0)

    def png(**geology) -> bytes:
        import io

        figure = map_sheets.new_sheet()
        map_sheets.base_map(figure, (0.1, 0.1, 0.8, 0.8), frame, epsg=EPSG, **geology)
        buffer = io.BytesIO()
        figure.savefig(buffer, format="png")
        return buffer.getvalue()

    assert png() == png(geology=())
    assert png(geology=(layer,)) != png()
    figure = map_sheets.new_sheet()
    axes = map_sheets.base_map(figure, (0.1, 0.1, 0.8, 0.8), frame, epsg=EPSG, geology=(layer,))
    from matplotlib.legend import Legend
    from matplotlib.patches import PathPatch

    assert len([patch for patch in axes.patches if isinstance(patch, PathPatch)]) == 2
    (legend,) = [artist for artist in axes.artists if isinstance(artist, Legend)]
    assert [text.get_text() for text in legend.get_texts()] == ["U01", "U02"]
    small = map_sheets.base_map(
        figure, (0.1, 0.1, 0.2, 0.2), frame, epsg=EPSG, geology=(layer,), furniture=False
    )
    assert len([patch for patch in small.patches if isinstance(patch, PathPatch)]) == 2
    assert not [artist for artist in small.artists if isinstance(artist, Legend)]
    assert axes.get_xlim() == frame[:2]


def test_each_map_is_a_styled_package_layer_and_a_drape_in_its_colours(tmp_path):
    from mining_pipeline.products import scene_imagery

    path = _map(tmp_path / "geology.gpkg")
    layer = geology_map.read(
        geology_map.GeologyMap(title="Licence", path=str(path), unit="unit_code"), path, EPSG
    )
    assert package_outputs.geology_layers(()) == []
    (written,) = package_outputs.geology_layers((layer,))
    assert written.name == "geology_1" and written.group == geology_map.GROUP
    assert written.style is not None and 'type="categorizedSymbol"' in written.style
    assert 'value="U01"' in written.style and 'value="U02"' in written.style
    # Over grids the map is drawn as the sheets draw it there: its units' contacts, unfilled.
    (contacts,) = package_outputs.geology_layers((layer,), fill=False)
    assert contacts.name == "geology_1" and contacts.group == geology_map.GROUP
    assert contacts.title == "Geological contacts: Licence"
    assert _is_contacts(contacts.style)

    item = geology_map.GeologyMap(title="Licence", path=path.name, unit="unit_code")
    extent = (270_000.0, 5_009_000.0, 272_500.0, 5_013_000.0)
    (drape,) = scene_imagery.geology_drapes((item,), tmp_path, EPSG, extent)
    assert drape["group"] == geology_map.GROUP and drape["image"].startswith("data:image/png")
    assert drape["extent"] == [271_000.0, 5_010_000.0, 272_500.0, 5_012_000.0]
    # A map of 1.5 by 2 km is drawn at 0.5 m, its units never blended into one another.
    assert drape["pixels"] == [3000, 4000] and drape["cell_m"] == [0.5, 0.5]
    assert drape["interpolation"] == "nearest" and drape["classes"]
    assert [item["label"] for item in drape["legend"]["classes"]] == ["U01", "U02"]
    # A licence map names no area; an area's map names its area, which the 3-D view lists it by.
    assert "area" not in drape
    north = item.model_copy(update={"area": "North"})
    (own,) = scene_imagery.geology_drapes((north,), tmp_path, EPSG, extent)
    assert own["area"] == "North"
    assert scene_imagery.geology_drapes((item,), tmp_path, EPSG, (0.0, 0.0, 10.0, 10.0)) == []
    assert scene_imagery.geology_drapes((), tmp_path, EPSG, extent) == []


def test_a_geological_drape_is_drawn_at_half_a_metre_up_to_the_texture_side_every_device_takes(
    tmp_path, monkeypatch
):
    from mining_pipeline.products import scene_imagery

    assert scene_imagery.GEOLOGY_DRAPE_CELL_M == 0.5 and scene_imagery.GEOLOGY_DRAPE_PIXELS == 4096
    # An area's map is drawn at 0.5 m; a licence-wide one (Nudengiin Khar's view is 13.2 km
    # across) at its extent over 4,096 pixels.
    assert scene_imagery.geology_cell(0.0, 0.0, 1_500.0, 900.0) == 0.5
    assert scene_imagery.geology_cell(0.0, 0.0, 13_200.0, 7_300.0) == pytest.approx(13_200 / 4096)
    path = _map(tmp_path / "geology.gpkg")
    item = geology_map.GeologyMap(title="Licence", path=path.name, unit="unit_code")
    monkeypatch.setattr(scene_imagery, "GEOLOGY_DRAPE_PIXELS", 500)
    extent = (270_000.0, 5_009_000.0, 272_500.0, 5_013_000.0)
    (drape,) = scene_imagery.geology_drapes((item,), tmp_path, EPSG, extent)
    assert drape["pixels"] == [375, 500] and drape["cell_m"] == [4.0, 4.0]


def _is_contacts(qml: str | None) -> bool:
    """Whether a style draws the units' contacts as the sheets draw them over a grid: one
    unfilled symbol outlined in the contact colour."""

    from xml.etree import ElementTree as ET

    assert qml is not None
    root = ET.fromstring(qml.partition("\n")[2])
    renderer = root.find("renderer-v2")
    assert renderer is not None
    props = {prop.get("k"): prop.get("v") for prop in root.iter("prop")}
    return renderer.get("type") == "singleSymbol" and (
        props["style"],
        props["outline_color"],
        props["outline_width"],
    ) == ("no", "43,43,43,153", "0.106")


def _index_layers(folder: Path) -> list[dict]:
    """Each layer of a package's QGIS project as its index records it, from the top."""

    index = json.loads(next(folder.glob("*_Index.json")).read_text(encoding="utf-8"))
    return index["qgis_project"]["layers"]


def _package(tmp_path: Path, name: str, geology=None) -> Path:
    from mining_pipeline.engine.workflows.geochemistry_package import execute
    from tests.test_geochemistry_package import _runs

    (tmp_path / name).mkdir()
    spec = _runs(tmp_path / name)
    if geology is not None:
        document = json.loads(spec.read_text(encoding="utf-8"))
        spec.write_text(json.dumps(document | {"geology": geology}), encoding="utf-8")
    out = tmp_path / name / "out"
    execute(
        spec, out, pxrf_run=tmp_path / name / "pxrf_run", assay_run=tmp_path / name / "assay_run"
    )
    return out / "package"


def test_a_package_without_a_map_is_unchanged_and_with_one_draws_it(tmp_path):
    from mining_pipeline.products.geochemistry_package import read_assay_run

    without = _package(tmp_path, "without")
    empty = _package(tmp_path, "empty", geology=[])

    def pngs(folder: Path) -> dict[str, str]:
        return {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(folder.glob("*.png"))
        }

    def layers(folder: Path) -> list:
        index = json.loads(next(folder.glob("*_Index.json")).read_text(encoding="utf-8"))
        return index["qgis_project"]["layers"]

    # The Sources sheet lists the specification's own SHA-256, which an empty list changes; every
    # drawn sheet and every project layer is the same.
    drawn_sheets = {name: digest for name, digest in pngs(without).items() if "Sources" not in name}
    assert drawn_sheets == {name: pngs(empty)[name] for name in drawn_sheets}
    assert layers(without) == layers(empty)

    samples = read_assay_run(tmp_path / "without" / "assay_run")[0].samples
    west, east = samples.easting.min() - 500, samples.easting.max() + 500
    south, north = samples.northing.min() - 500, samples.northing.max() + 500
    path = _map(tmp_path / "geology.gpkg", crs=32649, bounds=(west, south, east, north))
    drawn = _package(
        tmp_path, "drawn",
        geology=[{"title": "Licence", "path": str(path), "layer": "geology_lithology",
                  "unit": "unit_code"}],
    )  # fmt: skip
    assert pngs(drawn)["Test_02_Plan.png"] != pngs(without)["Test_02_Plan.png"]
    geology = [layer for layer in layers(drawn) if layer["group"] == geology_map.GROUP]
    assert [layer["title"] for layer in geology] == ["Geological contacts: Licence"]
    assert [layer for layer in layers(drawn) if layer["group"] != geology_map.GROUP] == layers(
        without
    )
    # The package draws points and lines only, under which the map lies as its units' contacts,
    # as on its sheets: filled, it hid the samples' colours.
    assert layers(drawn)[-len(geology) :] == geology
    assert 'type="singleSymbol"' in geology[0]["qml"]
    assert 'type="categorizedSymbol"' not in geology[0]["qml"]
    units = gpd.read_file(next(drawn.glob("*.gpkg")), layer="geology_1")
    assert sorted(units[geology_map.UNIT]) == ["U01", "U02"]


def _licence_map(path: Path, bounds, epsg: int = 32649):
    """The two-unit map over ``bounds``, read as a package reads a declared licence map."""

    _map(path, crs=epsg, bounds=bounds)
    item = geology_map.GeologyMap(title="Licence", path=str(path), unit="unit_code")
    return geology_map.read(item, path, epsg)


def test_the_magnetics_project_draws_the_contacts_above_its_grids(tmp_path):
    """The magnetics sheets draw the maps' contacts over the grids, and so does the project: an
    underlay beneath the grids it opens on would not show at all."""

    from mining_pipeline.products.magnetics_package import write_package
    from tests.test_magnetics_package import CELL, COLUMNS, ROWS, X0, Y1, _licence, _run, _spec

    layer = _licence_map(tmp_path / "geology.gpkg", (X0, Y1 - ROWS * CELL, X0 + COLUMNS * CELL, Y1))
    write_package(
        _run(tmp_path / "run"), tmp_path / "out", _spec(detail_quantities=("residual_tmi",)),
        boundary=_licence(), details=[("Flown", box(X0 + 500, Y1 - 450, X0 + 760, Y1 - 150))],
        geology=[layer],
    )  # fmt: skip

    drawn = _index_layers(tmp_path / "out" / "package")
    assert list(dict.fromkeys(item["group"] for item in drawn)) == [
        "Outlines", "Anomaly picks", geology_map.GROUP, "Coverage", "Flown", "Licence field",
    ]  # fmt: skip
    geology = [index for index, item in enumerate(drawn) if item["group"] == geology_map.GROUP]
    assert [drawn[index]["title"] for index in geology] == ["Geological contacts: Licence"]
    assert all(_is_contacts(drawn[index]["qml"]) and drawn[index]["visible"] for index in geology)
    grids = [index for index, item in enumerate(drawn) if item["kind"] == "raster"]
    assert grids and max(geology) < min(grids)


def test_the_ip_project_fills_the_maps_under_its_lines_and_draws_contacts_over_its_slices(
    tmp_path,
):
    """The DC/IP plans fill the maps under the lines, as the project does; a joint 3-D model's
    depth slice is shown when the project opens, so the maps are then drawn as contacts above
    the slices, which a fill would tint away from their colour bars."""

    from mining_pipeline.engine.workflows.ip_package import execute, execute_volumes
    from tests.test_ip_package import E0, N0, _ip_run, _spec, _volume_run

    def project(name: str, *, volume: bool) -> list[dict]:
        root = tmp_path / name
        root.mkdir()
        spec = _spec(root)
        _map(root / "geology.gpkg", crs=32649, bounds=(E0 - 200, N0 - 300, E0 + 700, N0 + 500))
        document = json.loads(spec.read_text(encoding="utf-8"))
        document["geology"] = [{"title": "Licence", "path": "geology.gpkg",
                                "layer": "geology_lithology", "unit": "unit_code"}]  # fmt: skip
        spec.write_text(json.dumps(document), encoding="utf-8")
        if volume:
            execute_volumes(
                spec, root / "out", ip_runs=[_ip_run(root, "L1")],
                ip_volume_runs=[_volume_run(root)],
            )  # fmt: skip
        else:
            execute(spec, root / "out", ip_runs=[_ip_run(root, "L1")])
        return _index_layers(root / "out" / "package")

    lines_only = project("lines", volume=False)
    assert lines_only[-1]["group"] == geology_map.GROUP
    assert lines_only[-1]["title"] == "Geology: Licence"
    assert 'type="categorizedSymbol"' in lines_only[-1]["qml"]

    with_slices = project("slices", volume=True)
    geology = [i for i, item in enumerate(with_slices) if item["group"] == geology_map.GROUP]
    assert [with_slices[index]["title"] for index in geology] == ["Geological contacts: Licence"]
    assert all(_is_contacts(with_slices[index]["qml"]) for index in geology)
    slices = [index for index, item in enumerate(with_slices) if item["kind"] == "raster"]
    assert any(with_slices[index]["visible"] for index in slices)
    lines = [index for index, item in enumerate(with_slices) if item["group"] == "Lines"]
    assert max(lines) < min(geology) and max(geology) < min(slices)


def test_the_licence_project_fills_the_maps_in_base_and_draws_their_contacts_over_the_grids(
    tmp_path,
):
    """A package grid shown on opening covers the fill in Base, so where a package draws grids
    the maps' contacts are drawn again above every package."""

    from mining_pipeline.products import licence_project
    from tests.test_licence_project import LICENCE, _frame, _geochemistry, _layers, _magnetics
    from tests.test_licence_project import _project as licence_qgs

    layer = _licence_map(tmp_path / "geology.gpkg", LICENCE.bounds)
    geochemistry = _geochemistry(tmp_path / "geochem-r1" / "package")
    magnetics = _magnetics(tmp_path / "mag-r1" / "package")

    def drawn(folders, output: str):
        spec = licence_project.LicenceProjectSpec(project="Lic", epsg=32649, boundary="lic.shp")
        licence_project.write_licence_project(
            tmp_path / output, spec, [licence_project.read_package(f) for f in folders],
            run_ids=[f.parent.name for f in folders], boundary=_frame([LICENCE]), areas=[],
            terrain=None, provenance=([], []), geology=[layer],
        )  # fmt: skip
        return _layers(licence_qgs(tmp_path / output / licence_project.FOLDER))

    layers = drawn([geochemistry, magnetics], "both")
    order = list(layers)
    contacts = ("Context", geology_map.GROUP, "Geological contacts: Licence")
    fill = ("Base", "Geology: Licence")
    grid = ("Geophysics", "Lic: magnetics", "Licence field", "Residual field (nT)")
    assert order.index(contacts) < order.index(grid) < order.index(fill)
    (shown, contact_layer), (_, filled) = layers[contacts], layers[fill]
    assert shown.get("checked") == "Qt::Checked"
    assert contact_layer.findtext("datasource") == filled.findtext("datasource")
    renderers = [layer.find("renderer-v2") for layer in (contact_layer, filled)]
    assert [renderer.get("type") for renderer in renderers if renderer is not None] == [
        "singleSymbol", "categorizedSymbol",
    ]  # fmt: skip
    assert {prop.get("k"): prop.get("v") for prop in contact_layer.iter("prop")}["style"] == "no"

    # Without a grid nothing hides the fill, and the contacts are not drawn again.
    alone = drawn([geochemistry], "alone")
    assert fill in alone and not any(path[-1].startswith("Geological contacts") for path in alone)
