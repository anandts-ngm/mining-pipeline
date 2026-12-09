"""The satellite package: a sealed ``remote-sensing.process`` run drawn as A4 sheets, with the
standard outputs every package writes.

The sheets are ``products.satellite_sheets``': map pages of the layout every map package shares,
one scene, area or product date to a page. Beside them lie the GeoPackage (the licence and its
areas as every package draws them, ``package_outputs.outline_layers``, each scene's footprint
and, where the run kept a usable-pixel mask, its usable and unusable ground as polygons, each
table with its style), the rasters the sheets draw, each product's dates in one project group,
copied from the run by hard link where the volume allows and styled as the sheets draw them, the
natural colour written as the 8-bit image the sheets show, the run's uncertainty, fit and quality
layers styled as the run's own project styles them, the tables behind the sheets, the QGIS
project, the facts, the sources and the index (``products.package_outputs``). It has no Table 1:
the mineral-system package, which reports what is read from these scenes, carries the scenes in
its own. Nothing here computes a scientific quantity.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.products import (
    color_ramps,
    package_outputs,
    qgis_project,
    sheet_package,
)
from mining_pipeline.products.satellite_background import NATURAL_COLOUR_MAXIMUM
from mining_pipeline.products.satellite_sheets import (
    MASK_CLASSES,
    MASK_PRODUCTS,
    PRODUCT_OPACITY,
    USABLE_MASK,
    Drawing,
    Page,
    composite_limits,
    drawn,
    natural_rgba,
    prepare,
    provider_classes,
    scene_label,
    usable_text,
)
from mining_pipeline.products.sheet_package import AreaOutline, ProvenanceRegister
from mining_pipeline.strict_json import write_json

__all__ = ["PACKAGE", "PackageSpec", "write_package"]

#: The kind of package the index names, which the licence project files under Remote sensing.
PACKAGE = "satellite"
COVERAGE = "Coverage"
DIAGNOSTIC = "Uncertainty, fit and quality"


class PackageSpec(BaseModel):
    """The satellite package's native specification; every setting is presentation.

    ``boundary`` is the licence the sheets are framed on, ``areas`` the detail areas drawn
    closer, ``terrain`` the elevation the hillshade under the maps is shaded from, and
    ``library`` the mineral-system library whose words say what each product measures. The
    ``archive_root`` and ``provenance`` are those of every package's Sources.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    boundary: str = Field(min_length=1)
    library: str = Field(min_length=1)
    terrain: str | None = None
    areas: tuple[AreaOutline, ...] = ()
    archive_root: str | None = None
    provenance: tuple[ProvenanceRegister, ...] = ()


def write_package(
    run,
    output: Path,
    spec: PackageSpec,
    *,
    boundary,
    areas: Sequence[tuple[str, Any]],
    terrain: Path | None,
    library,
    provenance: tuple[Sequence[Any], Sequence[Any]] = ((), ()),
    background=None,
) -> dict[str, Any]:
    """Draw ``run`` (``satellite_run.read_run``) into ``output/package``: ``boundary`` (a
    GeoDataFrame) and ``areas`` ((name, geometry) pairs) in the specification's EPSG,
    ``library`` the loaded mineral-system library, ``provenance`` the package's lineage (run
    records and files, ``package_layers.package_lineage``) and ``background`` the faded natural
    colour under the maps (``satellite_background.Background``). Returns the facts."""

    from mining_pipeline.products import satellite_sheets

    folder = Path(output) / package_outputs.FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{sheet_package.safe_name(spec.project, 'Licence')}_Satellite"
    created = datetime.now(UTC).strftime("%Y-%m-%d")
    drawing = Drawing(
        project=spec.project, epsg=spec.epsg, run=run, boundary=boundary, areas=list(areas),
        terrain=terrain, library=library, created=created, background=background,
    )  # fmt: skip
    pages = satellite_sheets.plan(drawing)
    prepare(drawing, pages)
    runs, files = provenance
    sources_name = f"{stem}_Sources.csv"
    title = f"{spec.project}: satellite imagery"
    numbered = satellite_sheets.sheets(drawing, pages)
    records = sheet_package.write_sheets(
        [
            *numbered,
            *package_outputs.provenance_sheets(
                spec.project, statements=methods(drawing, pages), runs=runs, files=files,
                epsg=spec.epsg, terrain=terrain, sources_name=sources_name, background=background,
            ),
        ],
        folder,
        folder / f"{stem}.pdf",
        file_name=sheet_package.numbered(stem),
        title=title,
        footer=lambda file: (
            f"Satellite imagery | run {run.run_id} | EPSG:{spec.epsg} | colour standard "
            f"{color_ramps.STYLE_VERSION} | generated {created} | {file}"
        ),
    )  # fmt: skip
    rasters, groups = _rasters(folder, drawing, pages)
    frames = ground_frames(drawing)
    west, south, east, north = (float(value) for value in boundary.total_bounds)
    package_outputs.write_outputs(
        folder, stem, title=title, epsg=spec.epsg, layers=layers(drawing, frames),
        tables=tables(drawing, pages, frames), files=files, rasters=rasters,
        groups=[package_outputs.OUTLINES, COVERAGE, *groups, DIAGNOSTIC],
        extent=(west, south, east, north), background=background,
    )  # fmt: skip
    facts = _facts(spec, drawing, pages, records, runs, rasters, created)
    if background is not None:
        facts["background"] = background.record()
    write_json(folder / f"{stem}_Facts.json", facts)
    package_outputs.write_index(folder, stem, project=spec.project, package=PACKAGE)
    return facts


# ---- rasters ---------------------------------------------------------------------------------
def _place(folder: Path, product) -> str:
    from mining_pipeline.core.datasets.files import adopt_file

    relative = f"rasters/{sheet_package.safe_name(product.scene, 'scene')}/{product.path.name}"
    adopt_file(product.path, folder / relative)
    return relative


def _natural_raster(folder: Path, d: Drawing, product) -> str:
    """The natural colour as the sheets draw it, an 8-bit sRGB image at the product's own grid
    (0 as no data), so QGIS shows the colours the sheets print."""

    import rasterio

    from mining_pipeline.core.spatial.raster_writers import write_cog

    relative = f"rasters/{sheet_package.safe_name(product.scene, 'scene')}/natural_colour.tif"
    with rasterio.open(product.path) as source:
        values = source.read([1, 2, 3], masked=True).astype(float).filled(np.nan)
        profile = {
            "driver": "GTiff", "height": source.height, "width": source.width, "count": 3,
            "dtype": "uint8", "crs": source.crs, "transform": source.transform, "nodata": 0,
            "photometric": "RGB",
        }  # fmt: skip
    image = natural_rgba(values)
    valid = image[..., 3] > 0
    rgb = np.where(valid, np.clip(image[..., :3].transpose(2, 0, 1), 1, 255), 0).astype("uint8")
    path = folder / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_suffix(".tmp.tif")
    try:
        with rasterio.open(staging, "w", **profile) as target:
            target.write(rgb)
            for band, name in enumerate(("Red B04", "Green B03", "Blue B02"), start=1):
                target.set_band_description(band, name)
            target.update_tags(
                description=f"Sentinel-2 natural colour of {product.scene} as the package draws it",
                reflectance_maximum=f"{NATURAL_COLOUR_MAXIMUM:g}", run=d.run.run_id,
            )  # fmt: skip
        write_cog(staging, path, compress="DEFLATE", overview_resampling="AVERAGE")
    finally:
        staging.unlink(missing_ok=True)
    return relative


def _mask_style(product) -> qgis_project.RasterStyle:
    from mining_pipeline.products.satellite_sheets import CLOUD, NOT_USABLE, USABLE

    if product.name == USABLE_MASK:
        categories = (
            (0, MASK_CLASSES[NOT_USABLE][1], MASK_CLASSES[NOT_USABLE][0]),
            (1, MASK_CLASSES[USABLE][1], MASK_CLASSES[USABLE][0]),
        )
    else:
        code = MASK_PRODUCTS.get(product.name, CLOUD)
        categories = ((1, MASK_CLASSES[code][1], MASK_CLASSES[code][0]),)
    return qgis_project.RasterStyle(kind="paletted", categories=categories)


def _rasters(folder: Path, d: Drawing, pages: Sequence[Page]):
    """Every raster the sheets draw, styled as they draw it, each product's dates in one group
    named for it (``Page.group``); the scenes' masks under Coverage; and the run's other layers,
    hidden, styled as the run styles them."""

    Raster = package_outputs.Raster
    found: list[package_outputs.Raster] = []
    groups: list[str] = []
    placed: set[tuple[str, str]] = set()
    for page in pages:
        group = page.group or page.title
        if page.kind == "coverage":
            for scene in page.scenes:
                for product in scene.products:
                    if product.name == USABLE_MASK or product.name in MASK_PRODUCTS:
                        title = f"{scene_label(scene)}: {product.name}"
                        found.append(
                            Raster(_place(folder, product), title, COVERAGE, _mask_style(product))
                        )
                        placed.add(product.key)
            continue
        for product in page.products:
            scene = d.run.scene(product.scene)
            title = f"{scene_label(scene)}: {product.name}"
            if page.kind == "natural":
                style = qgis_project.RasterStyle(kind="rgb", minimum=0.0, maximum=255.0)
                found.append(Raster(_natural_raster(folder, d, product), title, group, style))
            elif page.kind == "composite":
                style = qgis_project.RasterStyle(
                    kind="rgb", band_limits=tuple(composite_limits(d, product))
                )
                found.append(Raster(_place(folder, product), title, group, style))
            elif product.quantity == "mineral_identification":
                # A class drawn clear on the sheets (one naming no mineral) is left out of the
                # palette, which QGIS draws clear.
                categories = tuple(
                    (code, label, colour)
                    for code, (colour, opacity, label) in provider_classes(d, product).items()
                    if opacity
                )
                style = qgis_project.RasterStyle(kind="paletted", categories=categories)
                found.append(Raster(_place(folder, product), title, group, style))
            else:
                style = qgis_project.style_from_scale(
                    d.scales[product.key], opacity=PRODUCT_OPACITY
                )
                found.append(Raster(_place(folder, product), title, group, style))
            placed.add(product.key)
            if group not in groups:
                groups.append(group)
    from mining_pipeline.products.satellite import layer_style

    for product in d.run.products:
        if product.key in placed or product.bands != 1:
            continue
        style = layer_style(product.style) if product.style else None
        if style is None:
            # The run draws its quality layers in grey on a stretch it does not record.
            low, high = color_ramps.stretch_limits(d.values_inside(product))
            style = qgis_project.gray_style(low, high)
        scene = d.run.scene(product.scene)
        title = f"{scene_label(scene)}: {product.name}"
        found.append(Raster(_place(folder, product), title, DIAGNOSTIC, style))
    return found, groups


# ---- layers ----------------------------------------------------------------------------------
#: How opaque the usable-ground classes are filled in the QGIS project.
GROUND_OPACITY = 0.6


def _polygons(mask: np.ndarray, extent: Sequence[float]):
    """The cells of ``mask`` as one (multi)polygon in the package's CRS."""

    import shapely
    from rasterio.features import shapes
    from rasterio.transform import from_bounds
    from shapely.geometry import shape

    west, south, east, north = extent
    transform = from_bounds(west, south, east, north, mask.shape[1], mask.shape[0])
    parts = [
        shape(geometry)
        for geometry, _value in shapes(mask.astype("uint8"), mask=mask, transform=transform)
    ]
    return shapely.union_all(parts) if parts else None


def ground_frames(d: Drawing):
    """Each scene's footprint, and its ground by class where a mask judges it, as frames in the
    package's CRS."""

    import geopandas as gpd

    from mining_pipeline.products.satellite_sheets import OBSERVED

    crs = f"EPSG:{d.epsg}"
    licence_ha = float(d.boundary.area.sum()) / 1e4
    footprints, grounds = [], []
    for scene in d.run.scenes:
        if not scene.products:
            continue
        ground = d.ground(scene)
        outline = _polygons(ground.classes > 0, ground.extent)
        if outline is None:
            continue
        footprints.append(
            {
                "scene_id": scene.id, "sensor": scene.sensor_label, "source": scene.source,
                "acquired": scene.acquired or "", "products": len(scene.products),
                "licence_covered": round(ground.covered, 4),
                "usable": usable_text(d, scene), "geometry": outline,
            }
        )  # fmt: skip
        for code in sorted(int(c) for c in np.unique(ground.classes) if c and c != OBSERVED):
            polygon = _polygons(ground.classes == code, ground.extent)
            if polygon is None:
                continue
            inside = polygon.intersection(d.boundary.geometry.union_all())
            grounds.append(
                {
                    "scene_id": scene.id, "class": MASK_CLASSES[code][1],
                    "masks": ", ".join(ground.masks), "area_ha": round(polygon.area / 1e4, 2),
                    "licence_share": round(inside.area / 1e4 / licence_ha, 4) if licence_ha else None,
                    "geometry": polygon,
                }
            )  # fmt: skip

    def frame(rows, columns):
        if not rows:
            return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                {column: [] for column in columns}, geometry=[], crs=crs
            )
        return gpd.GeoDataFrame(pd.DataFrame(rows), crs=crs)  # ty: ignore[no-matching-overload]

    return (
        frame(footprints, ("scene_id", "sensor", "source", "acquired", "products",
                           "licence_covered", "usable")),
        frame(grounds, ("scene_id", "class", "masks", "area_ha", "licence_share")),
    )  # fmt: skip


def layers(d: Drawing, frames) -> list[package_outputs.Layer]:
    """Every vector the sheets draw, each with its style, title and group; ``frames`` are the
    scenes' footprints and ground (:func:`ground_frames`)."""

    Layer = package_outputs.Layer
    footprints, grounds = frames
    colours = dict(
        zip(footprints["scene_id"], color_ramps.categorical_colours(max(len(footprints), 1)),
            strict=False)
    )  # fmt: skip
    outlines = [
        (scene, scene, qgis_project.polygon_outline(qgis_project.qgis_rgba(colour), 0.6))
        for scene, colour in colours.items()
    ]
    fills = [
        (
            label,
            label,
            qgis_project.polygon_fill(
                qgis_project.qgis_rgba(colour, GROUND_OPACITY), qgis_project.qgis_rgba(colour), 0.1
            ),
        )
        for colour, label in MASK_CLASSES.values()
        if label in set(grounds["class"])
    ]
    found = [
        *package_outputs.outline_layers(d.shapes, d.areas, epsg=d.epsg),
        Layer("scene_footprints", footprints, "Scene footprints (where each scene holds a value)",
              COVERAGE, qgis_project.categorized_qml("scene_id", outlines, geometry_type=2)
              if outlines else None,
              tip='<b>[% "scene_id" %]</b> [% "source" %] [% "acquired" %]: covers '
                  '[% round("licence_covered" * 100, 0) %] % of the licence, usable [% "usable" %]'),
        Layer("usable_ground", grounds, "Usable ground by the scenes' masks", COVERAGE,
              qgis_project.categorized_qml("class", fills, geometry_type=2) if fills else None,
              visible=False,
              tip='<b>[% "scene_id" %]</b>: [% "class" %], [% round("area_ha", 1) %] ha'),
    ]  # fmt: skip
    return found


# ---- tables ----------------------------------------------------------------------------------
def tables(d: Drawing, pages: Sequence[Page], frames) -> list[package_outputs.Table]:
    """The numbers behind the sheets: the scenes, every product with the sheet it is drawn on
    and its stretch, the run's own coverage records, the provider classes drawn, the usable
    ground by class and the run's limitations."""

    from mining_pipeline.products.satellite_readings import indicator_of

    Table = package_outputs.Table
    on = drawn(pages)
    scenes = []
    for scene in d.run.scenes:
        ground = d.ground(scene) if scene.products else None
        scenes.append(
            {
                "scene_id": scene.id, "sensor": scene.sensor_label, "product": scene.product,
                "version": scene.version, "acquired": scene.acquired or "", "status": scene.status,
                "reason": scene.reason, "products": len(scene.products),
                "licence_covered": None if ground is None else round(ground.covered, 4),
                "usable": usable_text(d, scene) if ground else "",
                "masks": ", ".join(ground.masks) if ground else "",
            }
        )  # fmt: skip
    products = []
    classes = []
    for product in d.run.products:
        scale = d.scales.get(product.key)
        found = indicator_of(product.name, d.library)
        share = d.share_with_value(product)
        products.append(
            {
                "scene_id": product.scene, "product": product.name, "quantity": product.quantity,
                "unit": product.unit, "purpose": product.purpose, "file": product.file,
                "sheet": on.get(product.key, ""),
                "native_resolution_m": product.native_m,
                "licence_share_with_value": None if share is None else round(share, 4),
                "palette": "" if scale is None else color_ramps.PALETTE_NAMES[scale.palette],
                "display_minimum": None if scale is None else scale.minimum,
                "display_maximum": None if scale is None else scale.maximum,
                "library_group": found[0] if found else "",
                "library_feature": found[2].feature if found else "",
                "limitations": " ".join(product.spectral.limitations),
            }
        )  # fmt: skip
        if product.quantity == "mineral_identification" and product.key in on:
            classes += [
                {"scene_id": product.scene, "product": product.name, "code": code,
                 "label": label, "colour": colour if opacity else "none"}
                for code, (colour, opacity, label) in provider_classes(d, product).items()
            ]  # fmt: skip
    _, grounds = frames
    return [
        Table("scenes", pd.DataFrame(scenes)),
        Table("products", pd.DataFrame(products)),
        Table("area_coverage", pd.DataFrame(list(d.run.coverage))),
        Table("provider_classes", pd.DataFrame(classes)),
        Table("usable_ground", pd.DataFrame(grounds.drop(columns="geometry"))),
        Table("run_limitations", pd.DataFrame({"limitation": list(d.run.limitations)})),
    ]


# ---- methods and facts -----------------------------------------------------------------------
def _cited(references: Sequence[str], text: str) -> list[str]:
    """The library's references whose first author and year the drawn words cite."""

    found = []
    for reference in references:
        author = reference.split(",", 1)[0].strip()
        year = re.search(r"\((\d{4})\)", reference)
        if year and author and author in text and year.group(1) in text:
            found.append(reference)
    return found


def methods(d: Drawing, pages: Sequence[Page]) -> list[str]:
    """What the package does, for the Methods sheet."""

    from mining_pipeline.products.satellite_readings import reading, sentences

    words = " ".join(
        note for page in pages for product in page.products[:1] for note in reading(product, d.library)
    )  # fmt: skip
    library = d.library
    cited = _cited(library.references, words)
    return [
        f"The sealed remote-sensing.process run {d.run.run_id} is drawn as it was sealed: its "
        "inventory and every product are checked against the bytes, contracts and grids the run "
        "recorded before they are read, and nothing is recalculated.",
        "Every map is a page of its own, in the layout every map package shares (the map large "
        "on the left, its colour bar or key, north arrow and notes in the column beside it): one "
        "scene's coverage, one detail area, or one date of one product. A product the run holds "
        "on several dates has a page per date, the most complete first: the largest share of "
        "the licence holding a value, then the largest share of its scene usable, then the "
        "later date.",
        "Each product is drawn at its own grid, a pixel per cell; one stored in another "
        f"coordinate system (EMIT's latitude-longitude grid) is placed on EPSG:{d.epsg} by "
        "nearest neighbour, so a value or a provider class is moved, never blended.",
        "Colours: the Sentinel-2 natural colour shows bands B4, B3 and B2 from 0 to "
        f"{NATURAL_COLOUR_MAXIMUM:g} reflectance with one sRGB gamma; any other composite stretches "
        "each band between the run's own limits; each analytical product takes the colour "
        "standard's palette for its quantity, stretched over the 2nd-98th percentiles of its "
        "values inside the licence, one stretch for every date of one product so the dates "
        "compare; emissivity is drawn band by band, each on its own stretch; provider mineral "
        "classes are drawn cell by cell, the group's band depth on the page after them, each "
        "class named by the provider library record its contract's legend gives and coloured "
        "from the colour standard's qualitative palettes in order of the share of the licence "
        "it covers, so the largest classes take the most distinct colours. Products are drawn at "
        f"{PRODUCT_OPACITY:.0%} opacity over the hillshade and the faded natural colour, which "
        "show through where a product holds no value.",
        "Coverage: a scene covers the licence's cells where it holds a value; its usable-pixel "
        "mask, where the run kept one, says which of those it reads, and the separate cloud and "
        "shadow, water and vegetation masks, where kept, say why a cell is not read. A scene "
        "without masks was screened by its provider's quality flags before it was published.",
        f"What each product measures and does not is quoted from the mineral-system library "
        f"{library.version} (its indicators' bases, the features they are built to measure, its "
        "dry-vegetation screen and its ASTER crosstalk rule) and from the limitations the run "
        "recorded with the product; a product the library does not read says so. A page's title "
        "says what its product measures (an absorption depth at its centre wavelength, or a "
        "ratio of two bands) and the mineral group the library reads it for.",
        "The package is descriptive: neither the deposit maps nor the deposit hypotheses score "
        "the satellite products or the mineral-system mapping read from them.",
        *(["References: " + " ".join(cited)] if cited else []),
        "The run records: " + sentences(d.run.limitations) if d.run.limitations else "",
    ]


def _facts(spec, d: Drawing, pages, records, runs, rasters, created) -> dict[str, Any]:
    by_name = {page.name: page for page in pages}
    sheets = []
    for record in records:
        page = by_name.get(record["sheet"])
        item = {"page": record["page"], "sheet": record["sheet"], "file": record["file"]}
        if page is not None:
            item["products"] = [f"{p.scene}/{p.name}" for p in page.products]
            item["scales"] = {
                f"{p.scene}/{p.name}": d.scales[p.key].as_dict()
                for p in page.products
                if p.key in d.scales
            }
        sheets.append(item)
    return {
        "project": spec.project,
        "epsg": spec.epsg,
        "run_id": d.run.run_id,
        "pdf": f"{sheet_package.safe_name(spec.project, 'Licence')}_Satellite.pdf",
        "pdf_pages": len(records),
        "pages": sheets,
        "runs": [run.run_id for run in runs],
        "scenes": [
            {
                "scene_id": scene.id,
                "sensor": scene.sensor,
                "source": scene.source,
                "acquired": scene.acquired,
                "status": scene.status,
                "products": [product.name for product in scene.products],
                **(
                    {
                        "licence_covered": round(d.ground(scene).covered, 4),
                        "usable": usable_text(d, scene),
                        "masks": list(d.ground(scene).masks),
                    }
                    if scene.products
                    else {"reason": scene.reason}
                ),
            }
            for scene in d.run.scenes
        ],
        "rasters": list(dict.fromkeys(raster.file for raster in rasters)),
        "library_version": d.library.version,
        "colour_standard": color_ramps.STYLE_VERSION,
        "created": created,
    }
