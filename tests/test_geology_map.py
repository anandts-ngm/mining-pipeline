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

    item = geology_map.GeologyMap(title="Licence", path=path.name, unit="unit_code")
    extent = (270_000.0, 5_009_000.0, 272_500.0, 5_013_000.0)
    (drape,) = scene_imagery.geology_drapes((item,), tmp_path, EPSG, extent)
    assert drape["group"] == geology_map.GROUP and drape["image"].startswith("data:image/png")
    assert drape["extent"] == [271_000.0, 5_010_000.0, 272_500.0, 5_012_000.0]
    assert [item["label"] for item in drape["legend"]["classes"]] == ["U01", "U02"]
    assert scene_imagery.geology_drapes((item,), tmp_path, EPSG, (0.0, 0.0, 10.0, 10.0)) == []
    assert scene_imagery.geology_drapes((), tmp_path, EPSG, extent) == []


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
    assert [layer["title"] for layer in geology] == ["Geology: Licence"]
    assert [layer for layer in layers(drawn) if layer["group"] != geology_map.GROUP] == layers(
        without
    )
    units = gpd.read_file(next(drawn.glob("*.gpkg")), layer="geology_1")
    assert sorted(units[geology_map.UNIT]) == ["U01", "U02"]
