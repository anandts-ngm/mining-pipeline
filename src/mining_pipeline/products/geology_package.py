"""The geology package: a licence's structural measurements, mapped structures and lineaments,
drawn with their analysis as A4 sheets and the standard package outputs.

The sheets (``products.geology_sheets``) draw the structure maps on the terrain's hillshade with
the declared geological maps, the stereonets and roses of the licence and each detail area, the
crossing density of faults and lineaments with the fault bends, and the tables, closing with the
Methods and Sources sheets. Beside them lie the GeoPackage (every measurement as a point and as
a strike-and-dip symbol, the traces, lineaments, crossings, bends, geological maps and outlines,
each with its style), the crossing-density raster, the tables, the QGIS project, the facts, the
sources and the index (``products.package_outputs``). Nothing here computes a quantity; the
analysis is ``core.geology.structural_analysis``'s.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.geology.structural_analysis import LICENCE, AnalysisSettings
from mining_pipeline.core.geology.structures import TYPES
from mining_pipeline.products import (
    color_ramps,
    geology_map,
    geology_sheets,
    map_sheets,
    package_outputs,
    sheet_package,
)
from mining_pipeline.products.geology_map import GeologyMap
from mining_pipeline.products.sheet_package import AreaOutline, ProvenanceRegister
from mining_pipeline.strict_json import write_json

__all__ = ["PackageSpec", "write_package"]

#: Half the length of a measurement's strike line in the GeoPackage, and its dip tick.
STRIKE_HALF_M = 30.0
DIP_TICK_M = 15.0
POINT_MM = 25.4 / 72
GROUPS = ("Structures", "Lineaments", "Crossings and bends", geology_map.GROUP)


class PackageSpec(BaseModel):
    """The geology package's native specification.

    ``structures`` names the licence's structure declaration (``core.geology.structures``);
    ``analysis`` declares the analysis parameters. The rest is presentation, as every package
    has it: the licence ``boundary`` the maps and the crossing density are framed on, the
    ``areas`` analysed and drawn closer, the ``terrain`` under the maps, the declared ``geology``
    and the ``archive_root`` and ``provenance`` of the Sources.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    structures: str = Field(min_length=1)
    analysis: AnalysisSettings = AnalysisSettings()
    terrain: str | None = None
    boundary: str = Field(min_length=1)
    areas: tuple[AreaOutline, ...] = ()
    geology: tuple[GeologyMap, ...] = ()
    archive_root: str | None = None
    provenance: tuple[ProvenanceRegister, ...] = ()
    #: The processing standard's analysis values this licence changes, each with its reason.
    standard_exceptions: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _maps_name_declared_areas(self) -> Self:
        geology_map.check_areas(self.geology, [area.name for area in self.areas])
        return self


def write_package(
    output: Path,
    spec: PackageSpec,
    analysis,
    measurements,
    traces,
    lines,
    *,
    boundary,
    areas: Sequence[tuple[str, Any]],
    terrain: Path | None,
    geology: Sequence[Any] = (),
    lineament_sources: Sequence[dict[str, Any]] = (),
    provenance: tuple[Sequence[Any], Sequence[Any]] = ((), ()),
    background=None,
) -> dict[str, Any]:
    """Draw the package into ``output/package``: ``measurements`` and ``traces`` as
    ``structures.read_measurements`` and ``read_traces`` give them, ``lines`` the line sets
    analysed (``structural_analysis.line_sets``) and ``analysis`` their analysis.
    ``lineament_sources`` say where each lineament set came from. ``background``, a
    ``satellite_background.Background``, lies faded under the maps and at the bottom of the QGIS
    project. Returns the facts."""

    folder = Path(output) / package_outputs.FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{sheet_package.safe_name(spec.project, 'Licence')}_Geology"
    sources = [*measurements.sources, *traces.sources, *lineament_sources]
    created = datetime.now(UTC).strftime("%Y-%m-%d")
    drawing = geology_sheets.Drawing(
        project=spec.project, epsg=spec.epsg, analysis=analysis, measurements=measurements.frame,
        lines=lines, boundary=boundary, areas=areas, geology=geology, terrain=terrain,
        sources=sources, set_aside=measurements.set_aside, created=created, background=background,
    )  # fmt: skip
    runs, files = provenance
    sources_name = f"{stem}_Sources.csv"
    pdf = folder / f"{stem}.pdf"
    pages = sheet_package.write_sheets(
        [
            *geology_sheets.sheets(drawing),
            *package_outputs.provenance_sheets(
                spec.project, statements=methods(analysis, sources, geology, lines), runs=runs,
                files=files, epsg=spec.epsg, terrain=terrain, sources_name=sources_name,
                background=background,
            ),
        ],
        folder,
        pdf,
        file_name=sheet_package.numbered(stem),
        title=f"{spec.project}: geology",
        footer=lambda file: (
            f"Geology | EPSG:{spec.epsg} | colour standard {color_ramps.STYLE_VERSION} | "
            f"generated {created} | {file}"
        ),
    )  # fmt: skip
    rasters = _rasters(folder, analysis, spec.epsg)
    west, south, east, north = (float(value) for value in boundary.total_bounds)
    package_outputs.write_outputs(
        folder, stem, title=f"{spec.project}: geology", epsg=spec.epsg,
        layers=layers(analysis, measurements.frame, lines, boundary=boundary, areas=areas,
                      geology=geology),
        tables=tables(analysis, measurements, sources),
        files=files, rasters=rasters, groups=[*GROUPS, package_outputs.OUTLINES],
        extent=(west, south, east, north), background=background,
    )  # fmt: skip
    facts = _facts(spec, analysis, measurements, lines, pages, runs, sources, created)
    if background is not None:
        facts["background"] = background.record()
    write_json(folder / f"{stem}_Facts.json", facts)
    package_outputs.write_index(folder, stem, project=spec.project, package="geology")
    return facts


# ---- layers -----------------------------------------------------------------------------------
def _rgba(colour: str, alpha: float = 1.0) -> str:
    red, green, blue = (round(255 * channel) for channel in color_ramps.hex_to_rgb(colour))
    return f"{red},{green},{blue},{round(255 * alpha)}"


def _categories(column: str, values: dict[str, tuple[str, float, bool]], geometry: str) -> str:
    """A categorised style of ``column``: each value's (colour, width or size in mm, dashed)."""

    from mining_pipeline.products.qgis_project import categorized_qml, line_symbol, point_symbol

    symbols = [
        (value, value, line_symbol(_rgba(colour), size, dash=dash) if geometry == "line"
         else point_symbol(_rgba(colour), size))
        for value, (colour, size, dash) in values.items()
    ]  # fmt: skip
    return categorized_qml(column, symbols, geometry_type=1 if geometry == "line" else 0)


def _symbols(frame):
    """Each measurement as a MultiLineString: its strike line and a tick towards its dip."""

    from shapely.geometry import MultiLineString

    geometries = []
    for x, y, direction in zip(frame.easting, frame.northing, frame.dip_direction_deg, strict=True):
        strike, toward = math.radians(direction - 90.0), math.radians(direction)
        dx, dy = math.sin(strike) * STRIKE_HALF_M, math.cos(strike) * STRIKE_HALF_M
        tick = (x + math.sin(toward) * DIP_TICK_M, y + math.cos(toward) * DIP_TICK_M)
        geometries.append(MultiLineString([[(x - dx, y - dy), (x + dx, y + dy)], [(x, y), tick]]))
    return frame.set_geometry(geometries, crs=frame.crs)


def _line_style(sources) -> str:
    present = {
        source: (colour, round(width * POINT_MM, 3), dashes is not None)
        for source, (colour, width, dashes) in geology_sheets.LINE_STYLES.items()
        if source in set(sources)
    }
    return _categories("source", present, "line")


def layers(analysis, measurements, lines, *, boundary, areas, geology) -> list:
    """Every vector the sheets draw, each with its style, title and group."""

    import geopandas as gpd

    from mining_pipeline.products.qgis_project import (
        point_symbol,
        polygon_outline,
        single_symbol_qml,
    )

    Layer = package_outputs.Layer
    kept = measurements.drop(columns=["source_file"])
    types = {kind: (geology_sheets.TYPE_COLOURS[kind], 0.35, False) for kind in TYPES}
    tip = (
        '<b>[% "type" %]</b> [% "dip_direction_deg" %]/[% "dip_deg" %] '
        '([% "identifier" %], [% "source_title" %] row [% "source_row" %])'
    )
    traces = lines[lines["source"].str.startswith("mapped ")]
    lineaments = lines[~lines["source"].str.startswith("mapped ")]
    bends = analysis.bends[analysis.bends["bend"]] if len(analysis.bends) else analysis.bends
    crs = boundary.crs

    def outline(colour: str, dash: bool) -> str:
        return single_symbol_qml(polygon_outline(_rgba(colour), 0.5, dash=dash), geometry_type=2)

    senses = {sense: (colour, 1.2, False) for sense, colour in geology_sheets.BEND_COLOURS.items()}
    crossing = single_symbol_qml(point_symbol("255,255,255,255", 1.2), geometry_type=0)
    outlines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": [name for name, _ in areas]}, geometry=[shape for _, shape in areas], crs=crs
    )
    found = [
        Layer("measurement_symbols", _symbols(kept), "Measured attitudes (strike, tick to dip)",
              "Structures", _categories("type", types, "line"), tip=tip),
        Layer("measurements", kept, "Measured attitudes (points)", "Structures",
              _categories("type", {k: (c, 1.4, d) for k, (c, _, d) in types.items()}, "point"),
              visible=False, tip=tip),
        Layer("traces", traces, "Mapped structures", "Structures", _line_style(traces["source"]),
              tip='[% "source" %] ([% "title" %])'),
        Layer("lineaments", lineaments, "Lineaments", "Lineaments",
              _line_style(lineaments["source"]), tip='[% "source" %]'),
        Layer("crossings", analysis.intersections, "Crossings of faults and lineaments",
              "Crossings and bends", crossing, visible=False,
              tip='[% "source_a" %] across [% "source_b" %]'),
        Layer("fault_bends", bends, "Fault bends, by the slip that would open them",
              "Crossings and bends", _categories("opens_under", senses, "line"),
              tip='[% "title" %]: [% round("turn_from_trend_deg", 0) %] deg from the trend, '
                  'opens under [% "opens_under" %] slip'),
        *package_outputs.geology_layers(geology),
        Layer("areas", outlines, "Detail areas", package_outputs.OUTLINES,
              outline(map_sheets.AREA_COLOUR, False), label="name"),
        Layer("licence", boundary[["geometry"]], "Licence", package_outputs.OUTLINES,
              outline(map_sheets.BOUNDARY_COLOUR, True)),
    ]  # fmt: skip
    return found


def _rasters(folder: Path, analysis, epsg: int) -> list:
    """The crossing density as ``rasters/crossing_density.tif``, cells without a crossing within
    the radius empty, styled on the sheet's scale."""

    from mining_pipeline.core.spatial import raster_writers
    from mining_pipeline.products.qgis_project import style_from_scale

    density = analysis.density
    if density is None:
        return []
    array = np.where(density["array"] > 0, density["array"], np.nan).astype("float32")
    raster_writers.write_index_raster(
        array, {"crs": f"EPSG:{epsg}", "transform": density["transform"]},
        folder / "rasters" / "crossing_density.tif", unit=density["unit"],
        description=f"Crossings of {', '.join(analysis.settings.density_sources)} within "
        f"{density['radius_m']:g} m, per km2",
    )  # fmt: skip
    scale = geology_sheets.density_scale(density["array"])
    return [
        package_outputs.Raster(
            "rasters/crossing_density.tif",
            "Crossing density (per km²)",
            "Crossings and bends",
            style_from_scale(scale, opacity=0.75),
        )
    ]


def tables(analysis, measurements, sources) -> list:
    Table = package_outputs.Table
    plain = measurements.frame.drop(columns="geometry")
    bends = pd.DataFrame(analysis.bends.drop(columns="geometry"))
    crossings = analysis.intersections
    crossing_table = pd.DataFrame(crossings.drop(columns="geometry")).assign(
        easting=crossings.geometry.x, northing=crossings.geometry.y
    )
    source_table = pd.DataFrame(
        [
            {
                key: json.dumps(value, ensure_ascii=False)
                if isinstance(value, (dict, list))
                else value
                for key, value in {
                    **s,
                    "undeclared_type_values": s.get("undeclared_type_values", {}),
                }.items()
            }
            for s in sources
        ]
    )
    return [
        Table("orientations", analysis.orientations),
        Table("sets", analysis.sets),
        Table("fold_axes", analysis.fold_axes),
        Table("rose_summary", analysis.rose_summary),
        Table("rose_bins", analysis.roses),
        Table("measurements", pd.DataFrame(plain)),
        Table("set_aside", measurements.set_aside),
        Table("sources", source_table),
        Table("fault_pieces", bends),
        Table("crossings", crossing_table),
        Table("crossing_pairs", analysis.crossing_pairs),
    ]


# ---- methods and facts ------------------------------------------------------------------------
def methods(analysis, sources: Sequence[dict[str, Any]], geology, lines) -> list[str]:
    """What the package does, for the Methods sheet."""

    s = analysis.settings
    read = [
        f"{item['title']}: {item['kept']:,} of {item['rows']:,} rows kept"
        + (f", {item['set_aside']:,} set aside" if item.get("set_aside") else "")
        + (f" ({item['convention']}, {item['azimuth_reference']} north)" if "convention" in item else "")
        for item in sources
    ]  # fmt: skip
    return [
        "Structures are read from the licence's structure declaration: each measurement layer "
        "declares whether it records the dip direction or the strike under the right-hand rule "
        "and the north its azimuths are read from; every attitude becomes the dip direction "
        "from grid north and dip of its plane. A row out of range, or whose strike and dip "
        "direction disagree, is set aside with its reason; a strike written as the dip "
        "direction turned 180 degrees is its own check. A row whose dip field holds a strike of "
        "its recorded dip direction and whose strike field holds a dip is read with the two "
        "swapped, never edited in the source, and its field_correction column says so. A row "
        "naming no structure is counted and not read: under 'No attitude' where it holds no "
        "attitude number (a station, a pattern symbol), under 'Type not declared' where it does. "
        "One reading is counted once: a record whose identifier was edited between syncs (the "
        "same creation time, place and values) is one record, and planes of one type in one "
        "trench that repeat one recorded attitude are one measurement at their mean position, "
        "its merged_rows column counting the planes drawn. " + "; ".join(read) + ".",
        "Each structure type's poles are first named by their form: uniform where Bingham's test "
        f"does not reject uniform axes at {s.uniformity_p:g} (Bingham 1974; Mardia and Jupp "
        f"2000, section 10.7), too few below {s.form_minimum} poles, and otherwise a cluster "
        "(Woodcock's K > 1) or a girdle (K < 1; Woodcock 1977). Only a cluster has a Fisher "
        "mean, with its concentration k and 95% cone of confidence (alpha95), each pole first "
        "turned into the hemisphere of the principal eigenvector of the orientation tensor; a "
        "mean of a girdle lies between its arms on no plane measured, so every form keeps the "
        "eigenvectors instead (e1 the principal pole, e3 the pole of the girdle). A type with "
        f"{s.set_minimum} poles or more is separated into two to {s.most_sets} sets by k-means "
        "for axes (Hammah and Curran 1998), each set of at least "
        f"{s.set_smallest} poles, kept where their mean silhouette reaches "
        f"{s.set_silhouette:g} (Rousseeuw 1987; Kaufman and Rousseeuw 1990 read 0.5 as "
        "reasonable structure); each set has its Fisher mean. Kamb contours count the poles "
        "within a cone sized so "
        f"that uniform poles read {s.kamb_sigma:g} standard deviations, on the "
        f"lower-hemisphere equal-area net: lines every 2 standard deviations, filled above "
        f"{s.kamb_sigma + 2:g}. The cone covers {s.kamb_sigma:g}² / (n + {s.kamb_sigma:g}²) of "
        "the net for n poles (Kamb 1959, Journal of Geophysical Research 64, 1891-1909), half "
        f"of it or more below {s.kamb_minimum}, so the licence and each detail area draw a "
        f"stereonet and a rose only for a structure type measured at least {s.kamb_minimum} "
        f"times there (a line set, at least {s.kamb_minimum} pieces); a type measured fewer "
        "times is shown on the structure map only, each measurement with its dip.",
        "The fold axis is the pole of the best-fit great circle (pi-girdle) through the poles of "
        "bedding, and apart through those of foliation, which need not be parallel to bedding: "
        "the eigenvector of the smallest eigenvalue. Its "
        f"cone holds {s.confidence:.0%} of the axes of {s.bootstrap_samples:,} resamplings of the "
        f"poles (seed {s.seed}); at least {s.fold_axis_minimum} poles are needed. An axis is "
        "undetermined where the poles cluster more than they girdle (K > 1) or its cone is wider "
        f"than {s.axis_cone_limit_deg:g} degrees, which holds axes at right angles to each "
        "other. The licence's axis joins its areas into one fold, which holds only where the "
        "fold is cylindrical across them (Ramsay and Huber 1987): it is undetermined unless the "
        "poles of every area holding enough of them girdle about a determined axis of their own "
        "and those axes agree within their cones.",
        f"Roses count strikes in {s.rose_bin_deg:g}-degree bins: measured planes one each, "
        f"traces and lineaments by length in {s.piece_m:g} m pieces.",
        *_crossing_words(analysis, lines),
        *geology_map.statement(geology),
    ]


def _crossing_words(analysis, lines) -> list[str]:
    """What the Methods say of the crossings and the fault bends: of the line sets the package
    has and draws alone, so a licence with no magnetic survey is not said to count its
    magnetic edges, and of bends only where a mapped fault is long enough to have them."""

    from mining_pipeline.core.geology.structural_analysis import (
        ACCEPTED_LINEAMENT,
        DRAFT_SETS,
        TERRAIN_LINEAMENT,
    )

    s = analysis.settings
    if analysis.density is None:
        return []
    present = set(lines["source"]) if len(lines) else set()
    counted = [f"{source}s" for source in s.density_sources if source in present]
    words = [
        f"Crossings of {geology_sheets.listed(counted) or 'no line set'} meeting at "
        f"{s.crossing_minimum_angle_deg:g} degrees or more are counted within "
        f"{s.density_radius_m:g} m of each {s.density_cell_m:g} m cell, per square kilometre, "
        "and per pair of line sets (tables/crossing_pairs.csv: each pair's count, its share and "
        "the highest density it reaches alone)."
    ]
    if present & {TERRAIN_LINEAMENT, ACCEPTED_LINEAMENT}:
        drafts = "; ".join(sorted(set(s.density_sources) & DRAFT_SETS))
        words.append(
            "Terrain lineaments are machine drafts until a geologist's review, declared with the "
            "terrain run, accepts or rejects each: accepted ones are 'accepted lineaments', "
            "rejected ones are left out and the rest stay drafts. "
            + (
                f"The declared sets include the unreviewed draft ({drafts}), whose segments are "
                "not counted crossing each other."
                if drafts
                else "Only accepted lineaments are counted; the drafts are drawn, not counted."
            )
        )
    bends = analysis.bends
    if len(bends) and bends["bend"].astype(bool).any():
        words.append(
            f"A piece of a mapped fault turned at least {s.bend_threshold_deg:g} degrees from its "
            "fault's trend is a bend that would open under dextral slip where turned clockwise "
            "and sinistral where turned anticlockwise."
        )
    return words


def _facts(spec, analysis, measurements, lines, pages, runs, sources, created) -> dict[str, Any]:
    frame = measurements.frame
    counts = frame["type"].value_counts().to_dict() if len(frame) else {}
    lengths = (
        lines.assign(length_m=lines.length).groupby("source")["length_m"].sum() / 1000.0
        if len(lines)
        else pd.Series(dtype=float)
    )

    def records(table, area: str = LICENCE) -> list[dict[str, Any]]:
        if not len(table):
            return []
        part = table[table["area"] == area]
        return json.loads(part.to_json(orient="records"))

    density = analysis.density
    return {
        "project": spec.project,
        "epsg": spec.epsg,
        "pdf": f"{sheet_package.safe_name(spec.project, 'Licence')}_Geology.pdf",
        "pdf_pages": len(pages),
        "pages": [page["file"] for page in pages],
        "runs": [run.run_id for run in runs],
        "sources": list(sources),
        "measurements": {"kept": len(frame), "set_aside": len(measurements.set_aside),
                         "by_type": {str(k): int(v) for k, v in counts.items()}},
        "lines_km": {str(k): round(float(v), 3) for k, v in lengths.items()},
        "areas": analysis.areas,
        "licence": {
            "orientations": records(analysis.orientations),
            "sets": records(analysis.sets),
            "fold_axes": records(analysis.fold_axes),
            "roses": records(analysis.rose_summary),
        },
        "crossings": len(analysis.intersections),
        "crossing_pairs": json.loads(analysis.crossing_pairs.to_json(orient="records")),
        "crossing_density_max_per_km2": None if density is None or not density["array"].size
        else round(float(density["array"].max()), 3),
        "fault_bends": {
            sense: int((analysis.bends["opens_under"] == sense).sum()) if len(analysis.bends) else 0
            for sense in geology_sheets.BEND_COLOURS
        },
        "settings": analysis.settings.model_dump(mode="json"),
        "notes": analysis.notes,
        "colour_standard": color_ramps.STYLE_VERSION,
        "created": created,
    }  # fmt: skip
