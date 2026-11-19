"""One QGIS project of a licence, drawn from the standard outputs of its packages.

Every package's index (``package_outputs``) records each layer its own QGIS project draws: its
title, group, source, whether it shows on opening, its label field, map tip and style. The licence
project copies each package's GeoPackage and grids into ``data/<package stem>/`` beside it,
after checking each against the SHA-256 its index records, and draws every recorded layer again
from those copies with the package's own style. The project and its data then move together,
every path relative to the project.

Layers are filed as the 3-D view (``interpretation.scene``) files its own: drilling, targeting
(the deposit-type hypotheses), context, geology (the structures), geochemistry, remote sensing
(the satellite imagery and the mineral systems), geophysics and base, listed from the top so
that the base (the licence, its areas and the
terrain hillshade) is drawn beneath everything else. Within each,
a group per package holds the package's own groups. A package's outlines (the licence and areas
every package draws its maps in) go to the context group, hidden, since the base draws the
licence and areas once; so do the copies a package draws of layers another package owns: the
mapped structures beside the Geology package, and the IP 3-D package's lines beside the IP
package. The declared geological maps are filled in the base, beneath every
package; where a package draws grids, their contacts are drawn again at the top of the context
group, above every grid, since the grids would hide the fill. Where the licence project names a
satellite run, its natural colour is drawn once in the base, faded over the hillshade as the
package sheets draw it (``satellite_background``); a package's own background is not drawn again.
The hillshade and the natural colour are pictures, resampled bilinearly
(``image_kinds.ImageKind.PICTURE``); every data layer is drawn cell by cell.

The project holds a spatial bookmark and a map theme for the licence and for each declared area
(``qgis_views``). No package records which area a layer is of, but the packages name what they
draw of one area after it: a drill design package by its area, a population, a magnetic detail
area or a joint 3-D model's run by theirs. A layer is therefore of the areas named by its title,
else by its group in its package, else by its package's title; one naming none is of the whole
licence. An area's theme is the project as it opens without the other areas' layers.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.products import color_ramps, geology_map, map_sheets, package_outputs
from mining_pipeline.products.geology_map import GeologyMap
from mining_pipeline.products.image_kinds import ImageKind
from mining_pipeline.products.qgis_views import QgzBookmark, QgzTheme
from mining_pipeline.products.sheet_package import AreaOutline, ProvenanceRegister, safe_name

__all__ = [
    "BASE",
    "CATEGORIES",
    "CONTEXT",
    "FOLDER",
    "LICENCE_VIEW",
    "PACKAGE_CATEGORIES",
    "PACKAGE_SUBJECTS",
    "SUBJECTS",
    "LicenceProjectSpec",
    "Package",
    "Subject",
    "read_package",
    "write_licence_project",
]

#: The licence project's own folder in the run: the project, its data and its records.
FOLDER = "project"
BASE, CONTEXT = "Base", "Context"
#: The name of the spatial bookmark and map theme of the whole licence; each area's are named by
#: the area.
LICENCE_VIEW = "Licence"
#: The project's top groups, from the top of the layer list: what is drawn last comes first.
CATEGORIES = (
    "Drilling",
    "Targeting",
    CONTEXT,
    "Geology",
    "Geochemistry",
    "Remote sensing",
    "Geophysics",
    BASE,
)


@dataclass(frozen=True)
class Subject:
    """What some kinds of package (the ``package`` each index names) are about.

    ``name`` is the tab the licence's documents on its web site list their PDFs under
    (``engine/publication/site_documents``), and ``category`` the group the licence project files
    their layers in.
    """

    name: str
    category: str
    kinds: tuple[str, ...]


#: Every kind of package the licence project files, by subject, in the order the site lists the
#: documents. The site keeps magnetics and IP apart, since a licence has many PDFs of each; the
#: project files both under Geophysics, as the 3-D view files the runs behind them.
SUBJECTS = (
    Subject("Magnetics", "Geophysics", ("magnetics",)),
    Subject("IP", "Geophysics", ("ip", "ip-3d")),
    Subject("Geology", "Geology", ("geology",)),
    Subject("Geochemistry", "Geochemistry", ("geochemistry",)),
    Subject("Remote sensing", "Remote sensing", ("satellite", "mineral systems")),
    Subject(
        "Targeting",
        "Targeting",
        ("deposit hypotheses", "deposit maps", "deposit value", "line sheets"),
    ),
    Subject("Drilling", "Drilling", ("drill design", "drillholes", "model check", "deposit check")),
    Subject("Trenching", "Drilling", ("trench design",)),
)
PACKAGE_SUBJECTS = {kind: subject.name for subject in SUBJECTS for kind in subject.kinds}
PACKAGE_CATEGORIES = {kind: subject.category for subject in SUBJECTS for kind in subject.kinds}


class LicenceProjectSpec(BaseModel):
    """What the licence project draws beside its packages; every setting is presentation.

    ``boundary`` is the licence the project opens on, ``areas`` the named outlines and
    ``terrain`` the elevation its hillshade is shaded from, the files the packages draw on;
    ``title`` names the project. ``archive_root`` and ``provenance`` are those of a package's
    Sources (``sheet_package.PresentationSpec``).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    title: str | None = None
    terrain: str | None = None
    boundary: str = Field(min_length=1)
    areas: tuple[AreaOutline, ...] = ()
    geology: tuple[GeologyMap, ...] = ()
    archive_root: str | None = None
    provenance: tuple[ProvenanceRegister, ...] = ()

    @model_validator(mode="after")
    def _maps_name_declared_areas(self) -> Self:
        geology_map.check_areas(self.geology, [area.name for area in self.areas])
        return self


@dataclass(frozen=True)
class Package:
    """A finished package read through its index: its ``package/`` folder, its stem, the kind its
    index names, the QGIS project record (``qgis_project``) and each output by file."""

    folder: Path
    stem: str
    kind: str
    project: dict[str, Any]
    outputs: dict[str, dict[str, Any]]

    @property
    def category(self) -> str:
        return PACKAGE_CATEGORIES[self.kind]

    def layers(self) -> list[dict[str, Any]]:
        """The project's layers the licence project draws: all but the package's satellite
        background, which the licence project draws once for every package."""

        return [r for r in self.project["layers"] if r["group"] != package_outputs.BACKGROUND]

    def files(self) -> list[str]:
        """The files those layers read, relative to ``package/``."""

        return list(dict.fromkeys(r["source"].partition("|")[0] for r in self.layers()))


def read_package(folder: Path) -> Package:
    """The package in ``folder``: a package's ``package/`` folder, or the folder holding it (the
    scientific folder of its run).

    Refused: a folder without exactly one index, a package of a kind the project does not file,
    one drawn on another colour standard (its colours would not match the other packages'), and
    one whose index records no project layers (written before the index recorded them).
    """

    folder = Path(folder)
    found = [
        index
        for place in (folder, folder / package_outputs.FOLDER)
        for index in sorted(place.glob("*_Index.json"))
    ]
    if len(found) != 1:
        raise ValueError(f"{folder} holds {len(found)} package indexes, not one")
    index = found[0]
    document = json.loads(index.read_text(encoding="utf-8"))
    stem = index.name.removesuffix("_Index.json")
    kind = str(document.get("package"))
    if kind not in PACKAGE_CATEGORIES:
        raise ValueError(
            f"{stem} is a {kind!r} package; a licence project files {sorted(PACKAGE_CATEGORIES)}"
        )
    if document.get("colour_standard") != color_ramps.STYLE_VERSION:
        raise ValueError(
            f"{stem} is drawn on colour standard {document.get('colour_standard')}, not the "
            f"current {color_ramps.STYLE_VERSION}; rebuild the package"
        )
    project = document.get("qgis_project")
    if not project or not project.get("layers"):
        raise ValueError(
            f"{stem}'s index records no QGIS project layers; rebuild the package with the "
            "current package standard"
        )
    outputs = {item["file"]: item for item in document.get("outputs") or []}
    return Package(index.parent, stem, kind, project, outputs)


def _verified(package: Package, file: str) -> Path:
    """``file`` of ``package``, refused unless its bytes are those its index records."""

    from mining_pipeline.core.datasets.fingerprints import sha256_file

    record = package.outputs.get(file)
    path = package.folder / file
    if record is None:
        raise ValueError(f"{package.stem}: {file} is drawn by its project but not in its index")
    if not path.is_file() or sha256_file(path) != record["sha256"]:
        raise ValueError(
            f"{package.stem}: {file} no longer matches the SHA-256 its index records; the "
            "package has changed since it was written"
        )
    return path


def _copy_data(package: Package, target: Path) -> dict[str, int]:
    """Every file the package's layers read, checked, placed under ``target``; returns how many
    were hard-linked and how many copied.

    A grid is hard-linked where the volume allows, as nothing opens a GeoTIFF to write to it. A
    GeoPackage is always copied: QGIS may open a GeoPackage to write (its journal, its layer
    statistics), and through a hard link that would change the package's own sealed file.
    """

    from mining_pipeline.core.datasets.files import adopt_file

    placed = {"hardlink": 0, "copy": 0}
    for file in package.files():
        source = _verified(package, file)
        destination = target / file
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.suffix.casefold() == ".gpkg":
            destination.unlink(missing_ok=True)
            shutil.copyfile(source, destination)
            placed["copy"] += 1
        else:
            placed[adopt_file(source, destination)] += 1
    return placed


def _labels(packages: Sequence[Package], run_ids: Sequence[str]) -> list[str]:
    """Each package's group: the title its own project bears, with its run where two share one."""

    titles = [str(package.project["title"]) for package in packages]
    return [
        title if titles.count(title) == 1 else f"{title} ({run_id})"
        for title, run_id in zip(titles, run_ids, strict=True)
    ]


def write_licence_project(
    output: Path,
    spec: LicenceProjectSpec,
    packages: Sequence[Package],
    *,
    run_ids: Sequence[str],
    boundary,
    areas: Sequence[tuple[str, Any]],
    terrain: Path | None,
    provenance: tuple[Sequence[Any], Sequence[Any]],
    geology: Sequence[Any] = (),
    background=None,
) -> dict[str, Any]:
    """Write the licence project into ``output/project``: ``<stem>.qgz`` with ``data/``, its
    Sources, Facts and Index (``<stem>`` is ``<project>_Licence``). ``run_ids`` name the
    packages' runs, ``boundary`` (a GeoDataFrame) and ``areas`` ((name, geometry) pairs) are in
    the specification's EPSG, and ``provenance`` is the lineage of the packages' runs (run
    records and files, ``package_layers.package_lineage``). ``geology``, the declared geological
    maps (``geology_map.GeologyLayer``), are filled in Base and, where a package draws a grid,
    drawn as contacts at the top of Context; a package's own geology layers go to Context,
    hidden, as its outlines do. ``background``, a ``satellite_background.Background``, is drawn
    in Base over the hillshade, in its own group ``Background``. The licence and each area get a
    spatial bookmark and a map theme named after them (``LICENCE_VIEW`` for the licence), so two
    areas named alike, or an area named as the licence's are, are refused. Returns the facts."""

    folder = Path(output) / FOLDER
    if folder.exists() and any(folder.iterdir()):
        raise ValueError(f"{folder} already holds files; a licence project is written afresh")
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{safe_name(spec.project, 'Licence')}_Licence"
    stems = [package.stem for package in packages]
    repeated = sorted({name for name in stems if stems.count(name) > 1})
    if repeated:
        raise ValueError(f"packages named more than once: {repeated}")
    for package in packages:
        if int(package.project["epsg"]) != spec.epsg:
            raise ValueError(
                f"{package.stem} is drawn in EPSG:{package.project['epsg']}, not the licence "
                f"project's EPSG:{spec.epsg}"
            )
    names = [name for name, _ in areas]
    words = [_phrase(name) for name in (LICENCE_VIEW, *names)]
    if len(set(words)) != len(words):
        raise ValueError(
            f"areas {names}: each needs a name of its own, case and punctuation aside, and none "
            f"may be {LICENCE_VIEW!r}: an area's spatial bookmark and map theme take its name, "
            "and its layers are known by it"
        )
    labels = _labels(packages, run_ids)
    placed = [_copy_data(package, folder / "data" / package.stem) for package in packages]
    base, contacts = _base_layers(
        folder, stem, spec, packages, boundary=boundary, areas=areas, terrain=terrain,
        geology=geology, background=background,
    )  # fmt: skip
    gridded = any(
        record["geometry"] == "Raster" for package in packages for record in package.layers()
    )
    structures = any(package.kind == "geology" for package in packages)
    # The IP 3-D package draws the same lines as the IP package; beside it, its copy is context.
    sections = any(package.kind == "ip" for package in packages)
    patterns = _area_patterns(names, spec.project)
    # Each layer with the number of its package and the areas it is of, or None for the base,
    # the contacts and the context copies, which every map theme draws as the project opens.
    drawn: list[tuple[Any, tuple[int, frozenset[str]] | None]] = []
    for category in CATEGORIES:
        if category == BASE:
            drawn += [(layer, None) for layer in base]
            continue
        if category == CONTEXT and gridded:
            drawn += [(layer, None) for layer in contacts]
        for number, (package, label) in enumerate(zip(packages, labels, strict=True)):
            for record in package.layers():
                outline = (
                    record["group"] == package_outputs.OUTLINES
                    or (bool(geology) and record["group"] == geology_map.GROUP)
                    or (structures and record["group"] == geology_map.STRUCTURES_GROUP)
                    or (sections and package.kind == "ip-3d" and record["group"] == "Lines")
                )
                if (CONTEXT if outline else package.category) != category:
                    continue
                layer = package_outputs.project_layer(
                    record,
                    folder=f"data/{package.stem}",
                    group=(category, label, record["group"]),
                    visible=record["visible"] and not outline,
                )
                texts = (record["title"], str(record["group"]), str(package.project["title"]))
                drawn.append((layer, None if outline else (number, _named(patterns, texts))))
    layers = [layer for layer, _ in drawn]
    opening = package_outputs.opening_extent([boundary])
    bookmarks = _bookmarks(opening, areas)
    themes = _themes(names, drawn)
    title = spec.title or f"{spec.project}: licence"
    package_outputs.write_project(
        folder, stem, title=title, epsg=spec.epsg, layers=layers, extent=opening,
        bookmarks=bookmarks, themes=themes,
    )  # fmt: skip
    records, files = provenance
    package_outputs.write_sources(folder / f"{stem}_Sources.csv", files)
    facts = _facts(spec, title, stem, packages, run_ids, labels, placed, records, layers)
    facts["background"] = None if background is None else background.record()
    facts["bookmarks"] = [{"name": item.name, "extent": list(item.extent)} for item in bookmarks]
    facts["themes"] = [{"name": item.name, "layers_shown": sum(item.visible)} for item in themes]
    atomic_bytes(
        folder / f"{stem}_Facts.json",
        (json.dumps(facts, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
    )
    package_outputs.write_index(folder, stem, project=spec.project, package="licence project")
    return facts


def _phrase(text: str) -> str:
    """``text``'s words in lower case, one space apart, whatever its punctuation."""

    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


def _area_patterns(names: Sequence[str], licence: str) -> list[tuple[str | None, re.Pattern]]:
    """What ``_named`` looks for: each area's name and the licence's own (``None``), each as
    whole words, the longest first."""

    keyed = [(None, _phrase(licence)), *((name, _phrase(name)) for name in names)]
    return [
        (key, re.compile(rf"(?<!\S){re.escape(phrase)}(?!\S)"))
        for key, phrase in sorted(keyed, key=lambda item: len(item[1]), reverse=True)
        if phrase
    ]


def _named(patterns: Sequence[tuple[str | None, re.Pattern]], texts: Sequence[str]) -> frozenset:
    """The areas the first of ``texts`` to name any area names: a layer's title, its group in its
    package and its package's title, from the most particular. A name is read as whole words in
    any case and punctuation, so a run id's ``altan-jim`` names Altan Jim.

    Each name found is struck out before the shorter ones are looked for, the licence's own name
    among them, so "Zuun North" does not also name Zuun, and an area called Khar is not named by
    every Nudengiin Khar title."""

    for text in texts:
        words, found = _phrase(text), set()
        for name, pattern in patterns:
            if pattern.search(words):
                words = pattern.sub("|", words)
                if name is not None:
                    found.add(name)
        if found:
            return frozenset(found)
    return frozenset()


def _bookmarks(opening, areas: Sequence[tuple[str, Any]]) -> list[QgzBookmark]:
    """The licence's spatial bookmark, at the extent the project opens on, then one per area at
    its outline widened as that extent is (``package_outputs.opening_extent``)."""

    import geopandas as gpd

    extents = [(LICENCE_VIEW, opening)] + [
        (name, package_outputs.opening_extent([gpd.GeoSeries([shape])])) for name, shape in areas
    ]
    return [
        QgzBookmark(name, (extent.xmin, extent.ymin, extent.xmax, extent.ymax))
        for name, extent in extents
    ]


def _themes(names: Sequence[str], drawn) -> list[QgzTheme]:
    """The licence's map theme, showing what the project shows as it opens, then one per area:
    the same without the layers of the other areas.

    A package may show none of an area's own layers as the project opens: one that opens on its
    first population, or on the licence's field rather than an area's, leaves the other
    populations and areas hidden. The area's theme then shows the first of them, which is the
    layer the package lists first for that area, as it lists first the one it opens on."""

    themes = [QgzTheme(LICENCE_VIEW, tuple(layer.visible for layer, _ in drawn))]
    for name in names:
        shown = [
            layer.visible and (owner is None or not owner[1] or name in owner[1])
            for layer, owner in drawn
        ]
        own: dict[int, list[int]] = {}
        for place, (_, owner) in enumerate(drawn):
            if owner is not None and name in owner[1]:
                own.setdefault(owner[0], []).append(place)
        for places in own.values():
            if not any(shown[place] for place in places):
                shown[places[0]] = True
        themes.append(QgzTheme(name, tuple(shown)))
    return themes


def _base_layers(
    folder: Path,
    stem: str,
    spec,
    packages,
    *,
    boundary,
    areas,
    terrain,
    geology=(),
    background=None,
) -> tuple[list, list]:
    """The licence, its areas, the declared geological maps, the satellite ``background`` and the
    terrain hillshade, written into ``data/base``: the outlines as the packages draw them, the
    maps in the colours the packages fill them with, the background and the hillshade as the
    package sheets draw them (``satellite_background``, ``map_sheets``) over the licence and every
    package's extent. Returns the Base layers and the maps' contacts, drawn from the same tables,
    for the group (Context, Geology)."""

    import geopandas as gpd

    from mining_pipeline.core.spatial.vector_io import write_layer
    from mining_pipeline.products.qgis_project import (
        QgzLayer,
        gray_style,
        polygon_outline,
        single_symbol_qml,
        write_geopackage_styles,
    )

    data = folder / "data" / "base"
    data.mkdir(parents=True, exist_ok=True)
    gpkg = data / f"{stem}_Base.gpkg"
    crs = f"EPSG:{spec.epsg}"

    def outline(colour: str, dash: bool) -> str:
        from matplotlib.colors import to_rgb

        red, green, blue = (round(value * 255) for value in to_rgb(colour))
        symbol = polygon_outline(f"{red},{green},{blue},255", 0.5, dash=dash)
        return single_symbol_qml(symbol, geometry_type=2)

    # (table, title, features, style, label field, label scale), from the top of the group.
    drawn = []
    if areas:
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"name": [name for name, _ in areas]}, geometry=[shape for _, shape in areas], crs=crs
        )
        drawn.append(
            ("areas", "Areas", frame, outline(map_sheets.AREA_COLOUR, False), "name", None)
        )
    licence = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": [spec.project] * len(boundary)}, geometry=list(boundary.geometry), crs=crs
    )
    drawn.append(
        ("licence", "Licence", licence, outline(map_sheets.BOUNDARY_COLOUR, True), "name", None)
    )
    for number, layer in enumerate(geology, start=1):
        drawn.append(
            (
                f"geology_{number}",
                f"Geology: {layer.title}",
                layer.units,
                geology_map.style(layer),
                geology_map.UNIT,
                package_outputs.AREA_LABEL_SCALE,
            )
        )
    for name, _, frame, _, _, _ in drawn:
        write_layer(frame, gpkg, name, mode="a" if gpkg.exists() else "w")
    write_geopackage_styles(gpkg, {name: style for name, _, _, style, _, _ in drawn})
    layers = [
        QgzLayer(
            name=title,
            source=f"data/base/{gpkg.name}|layername={name}",
            geometry="MultiPolygon",
            group=BASE,
            read_only=True,
            renderer_qml=style,
            label_field=label,
            label_hide_when_further_than=scale,
        )  # fmt: skip
        for name, title, _, style, label, scale in drawn
    ]
    contacts = [
        QgzLayer(
            name=f"Geological contacts: {layer.title}",
            source=f"data/base/{gpkg.name}|layername=geology_{number}",
            geometry="MultiPolygon",
            group=(CONTEXT, geology_map.GROUP),
            read_only=True,
            renderer_qml=geology_map.style(layer, fill=False),
        )  # fmt: skip
        for number, layer in enumerate(geology, start=1)
    ]
    extent = _extent(boundary, packages)
    if background is not None:
        # The hillshade beneath it is opaque, so the background lies above the hillshade at its
        # own opacity, as on the package sheets, and below the geological maps.
        name = f"{stem}_Background.tif"
        if background.write_raster(data / name, extent, spec.epsg) is not None:
            layers.append(
                QgzLayer(
                    name=background.title,
                    source=f"data/base/{name}",
                    geometry="Raster",
                    provider="gdal",
                    group=(BASE, package_outputs.BACKGROUND),
                    read_only=True,
                    raster_style=background.style(),
                )
            )
    if terrain is not None:
        relief = _hillshade(terrain, spec.epsg, extent, data / f"{stem}_Hillshade.tif")
        if relief is not None:
            layers.append(
                QgzLayer(
                    name=f"Terrain hillshade ({Path(terrain).name})",
                    source=f"data/base/{relief.name}",
                    geometry="Raster",
                    provider="gdal",
                    group=BASE,
                    read_only=True,
                    raster_style=gray_style(0.0, 1.0, resampling=ImageKind.PICTURE.qgis_resampling),
                )  # fmt: skip
            )
    return layers, contacts


def _extent(boundary, packages) -> tuple[float, float, float, float]:
    """The licence's opening extent and every package's, together (west, south, east, north)."""

    opening = package_outputs.opening_extent([boundary])
    boxes = [(opening.xmin, opening.ymin, opening.xmax, opening.ymax)]
    boxes += [tuple(package.project["extent"]) for package in packages]
    return (
        min(b[0] for b in boxes), min(b[1] for b in boxes),
        max(b[2] for b in boxes), max(b[3] for b in boxes),
    )  # fmt: skip


def _hillshade(terrain: Path, epsg: int, extent, path: Path) -> Path | None:
    """The terrain's hillshade over ``extent`` (west, south, east, north), shaded on the
    terrain's own cells and moved into ``epsg`` bilinearly as the package sheets draw it
    (``map_sheets.terrain_relief``), written to ``path``; ``None`` where the terrain holds no
    value."""

    from affine import Affine

    from mining_pipeline.core.spatial import raster_writers

    west, south, east, north = extent
    relief = map_sheets.terrain_relief(terrain, (west, east, south, north), epsg)
    if relief is None:
        return None
    height, width = relief.shade.shape
    west, east, south, north = relief.extent
    transform = Affine((east - west) / width, 0.0, west, 0.0, -(north - south) / height, north)
    return raster_writers.write_index_raster(
        relief.shade.astype("float32"), {"crs": f"EPSG:{epsg}", "transform": transform}, path,
        unit="illumination", description=f"Hillshade of {Path(terrain).name}, sun 315/45",
    )  # fmt: skip


def _facts(spec, title, stem, packages, run_ids, labels, placed, records, layers) -> dict:
    """Each package's run and code version, where its layers and data went, and the counts."""

    from mining_pipeline.core.datasets.package_lineage import run_root

    by_folder = {Path(record.folder).resolve(): record for record in records}
    drawn = []
    for package, run_id, label, counts in zip(packages, run_ids, labels, placed, strict=True):
        root = run_root(package.folder)
        record = by_folder.get(root.resolve()) if root is not None else None
        drawn.append(
            {
                "run_id": run_id,
                "workflow": record.workflow if record else "",
                "code_version": record.code_version if record else "",
                "finished_at": record.finished_at if record else "",
                "package": package.kind,
                "category": package.category,
                "group": label,
                "layers": len(package.layers()),
                "data": f"data/{package.stem}",
                "files_hard_linked": counts["hardlink"],
                "files_copied": counts["copy"],
            }
        )
    return {
        "project": spec.project,
        "title": title,
        "qgis_project": f"{stem}.qgz",
        "epsg": spec.epsg,
        "packages": drawn,
        "groups": list(CATEGORIES),
        "layers": len(layers),
        "layers_shown_on_opening": sum(layer.visible for layer in layers),
        "colour_standard": color_ramps.STYLE_VERSION,
        "created": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
