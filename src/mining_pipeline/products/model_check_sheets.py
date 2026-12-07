"""The package of a ``drilling.model-check`` run: a summary of every hole and comparison, one strip
sheet per hole with each model's values beside the log and the core pXRF that test them, and the
Methods and Sources sheets every package closes with.

Beside the sheets lie the package's standard outputs (``products.package_outputs``): a GeoPackage
of the hole traces cut into intersections and logged zones by verdict (3-D lines from and to their
depths), every sample as a 3-D point with each model's value, DOI index and threshold, and the
collars and traces; the run's tables; a QGIS project grouping them by comparison and model, each
model's samples coloured on its quantity's colour standard; the sources list, the facts and the
index.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.values import finite_float, natural_key
from mining_pipeline.products import (
    color_ramps,
    map_sheets,
    package_outputs,
    sheet_package,
    sheet_tables,
)
from mining_pipeline.products.drill_database_package import (
    level_colours,
    lithology_column,
    lithology_names,
)
from mining_pipeline.strict_json import dump_json, finite_or_none

__all__ = [
    "FOLDER",
    "VERDICT_COLOURS",
    "ZONE_COLOURS",
    "Curve",
    "curve_key",
    "methods",
    "model_trace",
    "write_package",
]

FOLDER = "package"
#: The summary's table of holes: its type, its columns' widths as shares of the sheet's width,
#: its heading, and the height a sheet gives it, as a share of the sheet's: what 24 rows of one
#: line take under a heading of one, which leaves the notes below it room on every sheet.
SUMMARY_SIZE = 6.2
SUMMARY_WIDTHS = (0.07, 0.085, 0.18, 0.045, 0.065, 0.085, 0.12, 0.14, 0.13)
SUMMARY_HEADER = (
    "Hole", "Comparison", "Model", "In DOI", "Rank vs log", "Units with / without",
    "Rank vs core pXRF", "Above threshold (m)", "Logged zones",
)  # fmt: skip
SUMMARY_ROOM = sheet_tables.table_line(SUMMARY_SIZE) * (1 + sheet_tables.HEADING_GAP + 24)
#: An intersection's shade on a hole's model panel, by what the log says of it.
VERDICT_COLOURS = {"explained": "#1b9e77", "not_explained": "#d95f02", "not_logged": "#bdbdbd"}
#: The holes checked are the drillhole database's, the current drilling.
HOLE_COLOUR = color_ramps.hole_colour(False)
#: A logged zone's colour in the QGIS project, by what the model says of it: the intersections'
#: green and orange for seen and missed, and the same qualitative family's violet for a zone the
#: model reaches only beyond its depth of investigation.
ZONE_COLOURS = {
    "seen": "#1b9e77",
    "beyond_doi": "#7570b3",
    "missed": "#d95f02",
    "outside_model": "#bdbdbd",
}
QUANTITY_LABELS = {
    "susceptibility_si": ("susceptibility", "SI"),
    "magnetization_amplitude_si": ("magnetisation amplitude", "SI"),
    "chargeability_mv_v": ("chargeability", "mV/V"),
    "resistivity_ohm_m": ("resistivity", "ohm m"),
}
#: Each model source keeps one line style, so a 2.5-D section and a 3-D model of the same
#: quantity read apart on one panel.
SOURCE_STYLES = {"magnetics 3-D": "-", "IP 2.5-D": "-", "IP 3-D": "--"}
#: The core pXRF curve beside a model: dark on the geochemistry ramp, so it never reads as a model
#: line or as one beyond its depth of investigation.
ELEMENT_COLOUR = "#7f2704"
#: A model's values beyond its depth of investigation, in the model's own line style.
BEYOND_COLOUR = "#999999"
#: The threshold a model is judged at, dotted down its panel.
THRESHOLD_COLOUR = "#000000"


def write_package(
    output: Path,
    *,
    project: str,
    epsg: int,
    terrain: Path,
    run_ids: Sequence[str],
    settings,
    collars: pd.DataFrame,
    geology: pd.DataFrame,
    features: pd.DataFrame,
    composites: pd.DataFrame,
    log_top: int,
    tables: dict[str, pd.DataFrame],
    facts: dict[str, Any],
    provenance: tuple[Sequence[Any], Sequence[Any]] = ((), ()),
) -> dict[str, Any]:
    """Draw the check into ``output/package`` with the package's standard outputs.

    ``terrain`` is the raster the holes were read below and the 2.5-D IP sections hung from;
    ``collars`` the holes standing on it (``model_check.collars_on_terrain``); ``facts`` the
    run's summary; ``provenance`` the package's lineage, its run records and source files
    (``package_layers.package_lineage``). Returns ``facts`` with the package's pages, also
    written beside it as the package's facts.
    """

    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    created = datetime.now(UTC).strftime("%Y-%m-%d")
    stem = sheet_package.safe_name(project, "Holes")
    package_stem = f"{stem}_Model_Check"
    title = f"{project}: the geophysical models against the drilled holes"
    parts = sheet_tables.table_pages(
        [SUMMARY_HEADER, *_summary_rows(tables)], widths=SUMMARY_WIDTHS, size=SUMMARY_SIZE,
        room=SUMMARY_ROOM,
    )  # fmt: skip
    sheets = [
        sheet_package.Sheet(
            "Summary" if number == 1 else f"Summary_{number}",
            lambda part=part, first=number == 1: _summary_sheet(
                project, settings, part, run_ids, tables.get("skill") if first else None, collars
            ),
        )
        for number, part in enumerate(parts, start=1)
    ]
    samples = tables["samples"]
    # The holes' pages in area and number order, not the register's.
    ordered = sorted(collars.to_dict("records"), key=lambda row: natural_key(str(row["hole_id"])))
    for collar in ordered:
        hole = str(collar["hole_id"])
        if samples.empty or not (samples.hole_id == hole).any():
            continue
        sheets.append(
            sheet_package.Sheet(
                f"Hole_{sheet_package.safe_name(hole, 'hole')}",
                lambda hole=hole, collar=collar: _hole_sheet(
                    project, settings, hole, collar, geology, features, composites, log_top, tables
                ),
            )
        )
    lineage_runs, lineage_files = provenance
    sections = bool((facts.get("models") or {}).get("ip_sections"))
    statements = methods(settings, terrain, sections=sections, left_out=facts.get("ip_left_out"))
    sheets += package_outputs.provenance_sheets(
        project, statements=statements, runs=lineage_runs,
        files=lineage_files, epsg=epsg, terrain=None, sources_name=f"{package_stem}_Sources.csv",
    )  # fmt: skip
    pdf = folder / f"{package_stem}.pdf"
    pages = sheet_package.write_sheets(
        sheets,
        folder,
        pdf,
        file_name=sheet_package.numbered(stem),
        title=title,
        footer=lambda file: (
            f"{len(run_ids)} runs, listed on the summary | colour standard "
            f"{color_ramps.STYLE_VERSION} | generated {created} | {file}"
        ),
    )
    facts = {
        **facts,
        "pdf": pdf.name,
        "pdf_pages": len(pages),
        "pages": pages,
        "colour_standard": color_ramps.STYLE_VERSION,
        "created": created,
    }
    atomic_bytes(
        folder / f"{package_stem}_Facts.json", dump_json(finite_or_none(facts)).encode("utf-8")
    )
    layers, views = _layers(settings, collars, tables, epsg)
    package_outputs.write_outputs(
        folder, package_stem, title=title, epsg=epsg, layers=layers, views=views,
        tables=[package_outputs.Table(name, tables[name]) for name in TABLES],
        files=lineage_files,
    )  # fmt: skip
    package_outputs.write_index(folder, package_stem, project=project, package="model check")
    return facts


#: The run's tables the package carries, as its ``tables/<name>.csv``.
TABLES = ("skill", "comparisons", "intersections", "logged_zones", "samples", "collars")


def methods(
    settings, terrain: Path, *, sections: bool = True, left_out: Sequence[Mapping] | None = None
) -> tuple[str, ...]:
    """What the check does, for its Methods sheet: what is sampled, how each model is read and
    judged, the verdicts, the rank agreements and the AUC. ``terrain`` is the raster the holes
    are read below; ``sections`` says whether 2.5-D IP sections, hung from it too, were read;
    ``left_out`` lists the IP models left out as the drill calculation leaves them out, each
    with why."""

    from mining_pipeline.core.drilling.model_check import AUC_BOOTSTRAP, MINIMUM_HOLES_WITH_BOTH

    hung = ", hung from the same terrain" if sections else ""
    named = "; ".join(
        f"{item.get('line_id') or item.get('volume_id')} ({item['reason']}: "
        f"{item['decision_basis']})"
        for item in left_out or ()
    )
    compared = []
    for comparison in settings.comparisons:
        label, unit = QUANTITY_LABELS[comparison.quantity]
        line = f"{comparison.name}, {label} ({unit})"
        if comparison.features:
            line += (
                f" against logged {', '.join(comparison.features)} at level {comparison.level} "
                "or above"
            )
        if comparison.elements:
            line += f", with core pXRF {', '.join(comparison.elements)}"
        if comparison.threshold is not None:
            line += f", judged at {comparison.threshold:g} {unit}"
        compared.append(line)
    return (
        f"Sampling: each hole is sampled at the centre of every {settings.step_m:g} m along the "
        "straight line at its azimuth and dip from the terrain at its collar "
        f"({Path(terrain).name}), at the collar position the drillhole database records. The "
        "models hang from the terrain, so a hole is read by depth below the terrain, as the "
        "drill calculation stands its collars, and not from the elevation its collar sheet "
        "writes. Model_Check_Collars.csv gives each hole's recorded elevation beside the "
        "terrain and marks the holes where they differ by more than the hole's recorded "
        "elevation uncertainty. No hole entered the inversions read, so the holes test the "
        "models.",
        "Models: each magnetic model is read cell by cell, and where several reach a sample the "
        "one with the smallest cell gives it. A 2.5-D IP section gives the samples within "
        f"{settings.ip_lateral_support_m:g} m of its line{hung}; a 3-D IP model is read cell by "
        "cell. As in the drill calculation, a section's cell outside the electrode span of the "
        "readings its chargeability fit used carries no value, nor does an IP cell its inversion "
        "held at a bound.",
        "Decision use: as in the drill calculation, an IP section or 3-D model its run records as "
        "diagnostic only is left out unless the specification admits it with a basis "
        "(ip_admit_diagnostic), and so is one whose sensitivity ensemble kept no member, or a 3-D "
        "model without an ensemble whose base fit missed. "
        + (f"Left out: {named}." if named else "No IP model given was left out.")
        + "".join(
            f" The specification admits {name}: {basis}."
            for name, basis in settings.ip_admit_diagnostic.items()
        ),
        "Depth of investigation (DOI): a value is inside it where its index is at most "
        f"{settings.magnetic_doi_threshold:g} for a magnetic model (its sensitivity index) and "
        f"{settings.ip_doi_threshold:g} for an IP model (its chargeability or DC index). The "
        "values inside the DOI are judged against the log.",
        "Thresholds: each model is judged at its own threshold, an IP model at the chargeable "
        "threshold its run records and a magnetic model at the 90th percentile of its cells "
        "inside its DOI, unless the comparison declares one. Comparisons: "
        + "; ".join(compared)
        + ".",
        "Intersections: a run of samples inside the DOI where the model reaches its threshold is "
        "explained where a comparison mineral the hole's log writes reaches the declared level, "
        "not explained where the log writes every comparison mineral and none reaches it, and "
        "not logged where the log does not write them.",
        "Logged zones: a run where a comparison mineral reaches its level is seen where the model "
        "reaches its threshold there inside its DOI, beyond DOI where it reaches it only outside "
        "its DOI or has no sample inside, missed where it stays below it, and outside the models "
        "where no model reaches the zone.",
        "Rank agreement: the Spearman correlation inside the DOI of the model with the logged "
        "level and with each element's reference-scale core pXRF composite, from at least "
        f"{settings.minimum_pairs} pairs.",
        "AUC: how often, inside the DOI, the model is higher where the log explains it than where "
        "the log rules it out, ties counting half; 0.5 is no ordering and 1 a perfect one, and it "
        "needs no threshold. It counts one unit per hole and model cell, because every sample "
        "inside a cell carries that cell's one value; a unit is logged with the mineral where "
        "any of its samples is. A unit is set only against units of its own model (one magnetic "
        "block, one IP line), as each inversion has its own scale. Every hole together sets the "
        "units of all holes against each other within one model; within holes sets a unit only "
        "against units of its own hole, which asks whether the model finds the logged depths. "
        f"The {100 * AUC_BOOTSTRAP['confidence']:g} % interval is from {AUC_BOOTSTRAP['draws']} "
        "resamples of the holes, since what one hole shows is correlated. Where fewer than "
        f"{MINIMUM_HOLES_WITH_BOTH} holes hold both a unit with the mineral and one without, "
        "the counts are given and no AUC: a figure from one or two holes has no interval.",
        "Hole sheets: each model's values down the hole, each sample's value drawn over the "
        f"{settings.step_m:g} m it stands for, in its quantity's colour inside its DOI and grey "
        f"beyond it, {_line_styles()}; the threshold it is judged "
        "at is dotted and its intersections are shaded by verdict. A model's line is broken "
        "where the model gives no value or another of its blocks or lines takes over, as the "
        "first element's core pXRF composites (brown, on the top axis) are broken where no core "
        "was measured. The key under each sheet names the model of every curve as the summary "
        "names it, by its source and the blocks or lines read.",
        f"Basis: {settings.basis}",
        "GeoPackage: the hole traces cut into intersections and logged zones by verdict, as 3-D "
        "lines from and to their depths; every sample as a 3-D point with each model's value, DOI "
        "index and threshold; the collars and traces. The QGIS project groups them by comparison "
        "and model, each model's samples on its quantity's colour standard.",
    )


def _line_styles() -> str:
    """Which model sources the hole sheets draw solid and which dashed, in words."""

    words = {"-": "solid", "--": "dashed", ":": "dotted"}
    by_style: dict[str, list[str]] = {}
    for source, style in SOURCE_STYLES.items():
        by_style.setdefault(style, []).append(source)
    return ", ".join(
        f"{words.get(style, style)} for {' and '.join(sources)}"
        for style, sources in by_style.items()
    )


def _slug(text: str) -> str:
    return re.sub(r"[^0-9a-z]+", "_", str(text).casefold()).strip("_")


def _model_key(quantity: str, source: str) -> str:
    """A model's column in the sample layer, named by its quantity and source."""

    return _slug(f"{quantity} {source}")


def _rgba(colour: str) -> str:
    red, green, blue = (round(value * 255) for value in color_ramps.hex_to_rgb(colour))
    return f"{red},{green},{blue},255"


def _trace(collar: Mapping[Any, Any], depths) -> np.ndarray:
    from mining_pipeline.core.drilling.hole_database import trace_points

    return trace_points(
        (float(collar["easting"]), float(collar["northing"]), float(collar["elevation_m"])),
        float(collar["azimuth_deg"]),
        float(collar["dip_deg"]),
        depths,
    )


def _frame(frame: pd.DataFrame, geometry, epsg: int):
    import geopandas as gpd

    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame.reset_index(drop=True), geometry=list(geometry), crs=f"EPSG:{epsg}"
    )


def _intervals(frame: pd.DataFrame, collars: pd.DataFrame, epsg: int):
    """``frame``'s intervals as 3-D lines along their holes' straight traces."""

    from shapely.geometry import LineString

    by_hole = {str(row["hole_id"]): row for row in collars.to_dict("records")}
    return _frame(
        frame,
        (
            LineString(_trace(by_hole[str(row["hole_id"])], [row["from_m"], row["to_m"]]))
            for row in frame.to_dict("records")
        ),
        epsg,
    )


def _sample_points(samples: pd.DataFrame, epsg: int):
    """One 3-D point per sample any model reaches, with each model's value, DOI index, whether
    it lies inside the DOI, threshold and part, in columns named by ``_model_key``."""

    from shapely.geometry import Point

    keys = ["hole_id", "depth_m"]
    wide = (
        samples[[*keys, "easting", "northing", "elevation_m"]].drop_duplicates(keys).set_index(keys)
    )
    for (quantity, source), rows in samples.groupby(["quantity", "source"], sort=False):
        key = _model_key(str(quantity), str(source))
        rows = rows.set_index(keys)
        wide[key] = rows.value.astype(float)
        wide[f"{key}_doi_index"] = rows.doi_index.astype(float)
        wide[f"{key}_inside_doi"] = rows.inside_doi.astype("boolean")
        wide[f"{key}_threshold"] = rows.threshold.astype(float)
        wide[f"{key}_part"] = rows.part.astype("string")
    wide = wide.reset_index()
    return _frame(
        wide,
        (Point(e, n, z) for e, n, z in wide[["easting", "northing", "elevation_m"]].to_numpy()),
        epsg,
    )


def _layers(settings, collars: pd.DataFrame, tables: dict[str, pd.DataFrame], epsg: int):
    """The GeoPackage tables and the project's views of them: per comparison and model source,
    the samples on the quantity's colour standard, the intersections and the logged zones by
    verdict; and the holes."""

    from shapely.geometry import LineString, Point

    from mining_pipeline.products.qgis_project import (
        categorized_qml,
        line_symbol,
        point_symbol,
        single_symbol_qml,
    )

    def by_verdict(colours: dict[str, str], width: float) -> str:
        return categorized_qml(
            "verdict",
            [
                (verdict, verdict.replace("_", " "), line_symbol(_rgba(colour), width))
                for verdict, colour in colours.items()
            ],
            geometry_type=1,
        )

    samples = tables["samples"]
    layers: list[package_outputs.Layer] = []
    views: list[package_outputs.View] = []
    first = True
    for comparison in settings.comparisons:
        label, unit = QUANTITY_LABELS[comparison.quantity]
        mine = samples[samples.quantity == comparison.quantity] if len(samples) else samples
        for source in dict.fromkeys(mine.source if len(mine) else ()):
            group = f"{comparison.name}: {source}"
            key = _model_key(comparison.quantity, str(source))
            values = mine[mine.source == source].value.to_numpy(float)
            scale = color_ramps.resolve_scale(
                color_ramps.quantity_style(comparison.quantity, unit=unit), values
            )
            views.append(
                package_outputs.View(
                    table="samples",
                    title=f"Samples: {label} ({unit})",
                    group=group,
                    style=package_outputs.scale_qml(key, scale, values),
                    visible=first,
                )
            )
            suffix = f"{_slug(comparison.name)}_{_slug(str(source))}"
            for name, colours, width, title in (
                ("intersections", VERDICT_COLOURS, 1.2, "Intersections by verdict"),
                ("logged_zones", ZONE_COLOURS, 2.0, "Logged zones by verdict"),
            ):
                frame = tables[name]
                if frame.empty:
                    continue
                frame = frame[(frame.comparison == comparison.name) & (frame.source == source)]
                kept = [
                    column
                    for column in frame.columns
                    if not column.endswith("_mean_ppm")
                    or column.removesuffix("_mean_ppm") in comparison.elements
                ]
                layers.append(
                    package_outputs.Layer(
                        name=f"{name}_{suffix}",
                        frame=_intervals(frame[kept], collars, epsg),
                        title=title,
                        group=group,
                        style=by_verdict(colours, width),
                        visible=first,
                    )
                )
            first = False
    if len(samples):
        layers.append(
            package_outputs.Layer(
                name="samples",
                frame=_sample_points(samples, epsg),
                title="Samples",
                group="Holes",
                style=views[0].style if views else None,
            )
        )
    from mining_pipeline.core.drilling.model_check import COLLAR_COLUMNS

    placed = ["hole_id", "easting", "northing", "elevation_m", "azimuth_deg", "dip_deg", "length_m"]
    holes = collars[[*placed, *COLLAR_COLUMNS]]
    records = holes.to_dict("records")
    layers.append(
        package_outputs.Layer(
            name="collars",
            frame=_frame(holes, (Point(*_trace(r, [0.0])[0]) for r in records), epsg),
            title="Collars",
            group="Holes",
            style=single_symbol_qml(point_symbol(_rgba(HOLE_COLOUR), 2.4), geometry_type=0),
        )
    )
    layers.append(
        package_outputs.Layer(
            name="traces",
            frame=_frame(
                holes, (LineString(_trace(r, [0.0, float(r["length_m"])])) for r in records), epsg
            ),
            title="Traces",
            group="Holes",
            style=single_symbol_qml(line_symbol(_rgba(HOLE_COLOUR), 0.4), geometry_type=1),
        )
    )
    return layers, views


def _count(frame: pd.DataFrame, verdicts: Sequence[str]) -> str:
    if frame.empty:
        return map_sheets.MISSING
    counts = frame.verdict.value_counts()
    return " / ".join(str(int(counts.get(verdict, 0))) for verdict in verdicts)


def _metres(frame: pd.DataFrame, verdicts: Sequence[str]) -> str:
    if frame.empty:
        return map_sheets.MISSING
    metres = (frame.to_m - frame.from_m).groupby(frame.verdict).sum()
    return " / ".join(f"{float(metres.get(verdict, 0.0)):.0f}" for verdict in verdicts)


def _summary_rows(tables: dict[str, pd.DataFrame]) -> list[tuple[str, ...]]:
    from mining_pipeline.core.drilling.model_check import INTERSECTION_VERDICTS, ZONE_VERDICTS

    comparisons = tables["comparisons"]
    crossings, zones = tables["intersections"], tables["logged_zones"]
    rows: list[tuple[str, ...]] = []
    # The holes in area and number order, as the hole sheets follow them; a hole's comparisons
    # and models keep the order the run wrote them in.
    ordered = sorted(
        comparisons.to_dict("records"), key=lambda row: natural_key(str(row["hole_id"]))
    )
    for row in ordered:

        def mine(frame: pd.DataFrame, row=row) -> pd.DataFrame:
            if frame.empty:
                return frame
            return frame[
                (frame.hole_id == row["hole_id"])
                & (frame.comparison == row["comparison"])
                & (frame.source == row["source"])
            ]

        ranks = [
            f"{str(key)[len('rank_vs_') :]} {finite_float(value):.2f}"
            for key, value in row.items()
            if str(key).startswith("rank_vs_")
            and key != "rank_vs_logged"
            and np.isfinite(finite_float(value))
        ]
        logged = finite_float(row.get("rank_vs_logged"))
        rows.append(
            (
                str(row["hole_id"]),
                str(row["comparison"]),
                f"{row['source']} ({row['parts']})" if row.get("parts") else str(row["source"]),
                str(int(row["inside_doi"])),
                map_sheets.MISSING if not np.isfinite(logged) else f"{logged:.2f}",
                f"{int(row['positive_units'])} / {int(row['negative_units'])}",
                ", ".join(ranks) or map_sheets.MISSING,
                _metres(mine(crossings), INTERSECTION_VERDICTS),
                _count(mine(zones), ZONE_VERDICTS),
            )
        )
    return rows


def _auc_text(row: Mapping[Any, Any], name: str) -> str:
    """An AUC with its interval, or the missing mark where too few holes hold both classes."""

    value, low, high = (finite_float(row.get(key)) for key in (name, f"{name}_low", f"{name}_high"))
    if not np.isfinite(value):
        return map_sheets.MISSING
    return f"{value:.2f} ({low:.2f}-{high:.2f})" if np.isfinite(low) else f"{value:.2f}"


def _off_terrain(collars: pd.DataFrame) -> str:
    """The holes whose recorded elevation lies off the terrain by more than its uncertainty."""

    flagged = collars[collars.off_terrain.astype(bool)] if "off_terrain" in collars else collars[:0]
    return "; ".join(
        f"{row['hole_id']} (recorded {float(row['recorded_elevation_m']):.1f} m, "
        f"{abs(float(row['recorded_minus_terrain_m'])):.1f} m "
        f"{'above' if row['recorded_minus_terrain_m'] > 0 else 'below'} the terrain)"
        for row in flagged.to_dict("records")
    )


def _summary_sheet(
    project: str,
    settings,
    rows: Sequence[tuple[str, ...]],
    run_ids,
    skill: pd.DataFrame | None,
    collars: pd.DataFrame,
):
    from mining_pipeline.core.drilling.model_check import AUC_BOOTSTRAP, MINIMUM_HOLES_WITH_BOTH

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, project, "The geophysical models against the drilled holes")
    y = 0.86
    interval = f"{100 * AUC_BOOTSTRAP['confidence']:g} % interval"
    if skill is not None and len(skill):
        pooled = [
            (
                "Every hole together",
                "Model",
                "Holes with both",
                "Units with / without",
                f"AUC ({interval})",
                f"AUC within holes ({interval})",
            )
        ]
        for row in skill.to_dict("records"):
            pooled.append(
                (
                    str(row["comparison"]),
                    str(row["source"]),
                    f"{int(row['holes_with_both_classes'])} of {int(row['holes'])}",
                    f"{int(row['positive_units'])} / {int(row['negative_units'])}",
                    _auc_text(row, "auc"),
                    _auc_text(row, "within_hole_auc"),
                )
            )
        y = sheet_tables.table(
            figure, pooled, x=0.04, y=y, widths=(0.16, 0.12, 0.09, 0.11, 0.14, 0.17), size=6.4
        )
        y -= 0.025
    flagged = _off_terrain(collars)
    bottom = sheet_tables.table(
        figure, [SUMMARY_HEADER, *rows], x=0.04, y=y, widths=SUMMARY_WIDTHS, size=SUMMARY_SIZE
    )
    notes = [
        f"Each hole's straight trace is sampled every {settings.step_m:g} m by depth below the "
        "terrain at its collar, which the models hang from. Where several magnetic "
        "models reach a sample the one with the smallest cell gives it; an IP section speaks for "
        f"ground within {settings.ip_lateral_support_m:g} m of its line. A value counts as inside the "
        f"depth of investigation (DOI) where its index is at most {settings.magnetic_doi_threshold:g} "
        f"(magnetics) or {settings.ip_doi_threshold:g} (IP). No hole entered the inversions.",
        *(
            [
                "Recorded collar elevation off the terrain by more than its recorded "
                f"uncertainty: {flagged}. These holes too are read by depth below the terrain."
            ]
            if flagged
            else []
        ),
        "An intersection is a run of samples inside the DOI where the model reaches its threshold: "
        "explained where "
        "a comparison mineral the hole's log writes reaches the declared level there, not explained "
        "where the log writes every comparison mineral and none does, not logged otherwise. A logged "
        "zone is a run where a comparison mineral reaches its level: seen where the model reaches "
        "its threshold there inside its DOI, beyond DOI where it reaches it only outside or has no "
        "sample inside, missed where it does not, outside where no model reaches it.",
        "Above threshold (m) gives the metres of intersection the log explains / does not explain / "
        "does not log; Logged zones gives how many the model saw / reached only beyond its DOI / "
        "missed / did not reach. Rank agreement is the Spearman correlation inside the DOI of the "
        "model with the logged level and with the reference-scale core pXRF composites. AUC is how "
        "often, inside the DOI, the model is higher where the logged mineral reaches its level "
        "(with) than where the log rules it out (without), ties counting half: 0.5 is no skill, 1 "
        "a perfect ordering; it needs no threshold. Its unit is one hole's stretch through one "
        "model cell, logged with the mineral where any of its samples is, since every sample in "
        "a cell carries the cell's one value. A unit is set only against units of its own "
        "model (one magnetic block, one IP line), as each inversion has its own scale. Every hole "
        "together also rewards a model for being higher in the holes that are logged; within holes "
        "sets a unit only against units of the same hole, so it asks whether the model finds "
        f"the logged depths. The {interval} resamples the holes. Holes with both gives the holes "
        "holding a unit with the mineral and one without; with fewer than "
        f"{MINIMUM_HOLES_WITH_BOTH} of them no AUC is given, only the counts.",
        settings.basis,
        f"Runs read: {', '.join(run_ids)}.",
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=bottom - 0.02, width=215, bottom=0.06, size=6.6)
    return figure


def _hole_sheet(project, settings, hole, collar, geology, features, composites, log_top, tables):
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    figure = map_sheets.new_sheet()
    length = float(collar["length_m"])
    map_sheets.titles(
        figure,
        project,
        f"Drill hole {hole}: what the models give along it, beside its log and core pXRF",
    )
    off = _off_terrain(pd.DataFrame([collar]))
    figure.text(
        0.04, 0.875,
        f"Collar {float(collar['easting']):.0f} E, {float(collar['northing']):.0f} N, on the "
        f"terrain at {float(collar['elevation_m']):.0f} m; azimuth "
        f"{float(collar['azimuth_deg']):g}, dip {float(collar['dip_deg']):g}, {length:g} m"
        + (f". Recorded elevation off the terrain: {off}" if off else ""),
        fontsize=7.5, va="top", color="#333333",
    )  # fmt: skip
    rows = (
        geology[geology.hole_id.astype(str) == hole] if "hole_id" in geology else geology.iloc[0:0]
    )
    # A database without log features or core pXRF writes those tables without any columns.
    logged = (
        features[features.hole_id.astype(str) == hole]
        if "hole_id" in features
        else pd.DataFrame(columns=["feature", "from_m", "to_m", "intensity"])
    )
    mine = (
        composites[composites.hole_id.astype(str) == hole]
        if "hole_id" in composites
        else pd.DataFrame(columns=["element", "censored", "from_m", "to_m", "value_ppm"])
    )
    samples = tables["samples"]
    samples = samples[samples.hole_id == hole]
    crossings = tables["intersections"]
    crossings = crossings[crossings.hole_id == hole] if len(crossings) else crossings
    comparisons = [c for c in settings.comparisons if (samples.quantity == c.quantity).any()]
    widths = [1.3, *([0.25, 1.4] * len(comparisons))]
    grid = figure.add_gridspec(
        1, len(widths), width_ratios=widths, left=0.07, right=0.97, top=0.76, bottom=0.2,
        wspace=0.12,
    )  # fmt: skip
    lithology = figure.add_subplot(grid[0, 0])
    lithology.set_ylim(length, 0.0)
    names = lithology_names(rows)
    legend = lithology_column(lithology, rows, names, length) if len(rows) else []
    if not len(rows):
        _not_logged(lithology, length)
        lithology.set_xticks([])
        lithology.set_title("Logged lithology", fontsize=7)
    lithology.set_ylabel("down-hole depth (m)", fontsize=7)
    lithology.tick_params(labelsize=6)
    colours = level_colours(log_top)
    curves: list[Curve] = []
    for k, comparison in enumerate(comparisons):
        strip = figure.add_subplot(grid[0, 1 + 2 * k], sharey=lithology)
        written = logged[logged.feature.isin(comparison.features)]
        if written.empty:
            _not_logged(strip, length)
        for start, end, level in zip(written.from_m, written.to_m, written.intensity, strict=True):
            strip.fill_between([0, 1], start, end, color=colours.get(int(level), "#eeeeee"), lw=0)
        strip.set_xticks([])
        strip.tick_params(labelleft=False)
        strip.set_title("\n".join(comparison.features) or "-", fontsize=6, rotation=90, va="bottom")
        panel = figure.add_subplot(grid[0, 2 + 2 * k], sharey=lithology)
        curves += _model_panel(panel, comparison, samples, crossings, mine, settings)
    # The curves first, each named by its model, then the shading and the logged lithology.
    key: list[Any] = [
        Line2D([], [], color=colour, ls=style, lw=1.0, label=label)
        for colour, style, label in curve_key(curves)
    ]
    key += [
        Patch(fc=colour, ec="none", alpha=0.35, label=f"intersection {verdict.replace('_', ' ')}")
        for verdict, colour in VERDICT_COLOURS.items()
    ]
    key += [Patch(fc="none", ec="#bbbbbb", hatch="////", label="not logged in this hole")]
    map_sheets.key_under(figure, [*key, *legend], grid, x=0.07)
    return figure


def _not_logged(axes, length: float) -> None:
    """A column of a hole the log does not write, hatched over its whole length."""

    axes.fill_between([0, 1], 0.0, length, facecolor="none", edgecolor="#bbbbbb", hatch="////",
                      lw=0)  # fmt: skip


def composite_steps(rows: pd.DataFrame, *, gap_m: float = 0.5) -> tuple[np.ndarray, np.ndarray]:
    """A hole's composites (``from_m``, ``to_m``, ``value_ppm``) as a stepped trace down the
    hole: each value over its own interval, broken where the next interval starts more than
    ``gap_m`` below the end of the last, so no line is drawn across depths nothing measured.
    Returns the values and depths, NaN at each break."""

    rows = rows.sort_values("from_m")
    values: list[float] = []
    depths: list[float] = []
    end = None
    for start, stop, value in zip(rows.from_m.astype(float), rows.to_m.astype(float),
                                  rows.value_ppm.astype(float), strict=True):  # fmt: skip
        if end is not None and start - end > gap_m:
            values.append(np.nan)
            depths.append(np.nan)
        values += [value, value]
        depths += [start, stop]
        end = stop
    return np.asarray(values, float), np.asarray(depths, float)


def model_trace(
    rows: pd.DataFrame, column: str = "value", *, step_m: float
) -> tuple[np.ndarray, np.ndarray]:
    """One model's samples down a hole (``depth_m``, ``part`` and ``column``) as the stepped line
    drawn through them, each sample's value over the ``step_m`` it stands for (the sample lies
    at its centre), as the core pXRF composites are drawn (:func:`composite_steps`). The line
    is broken where the model gives no value between two samples, which then lie more than
    ``step_m`` apart (a sample is written only where the model reaches it), and where another
    part of the model (another magnetic block or IP line, each with a scale of its own) takes
    over, so that no line is drawn across depths the model does not speak for, and a lone
    sample still shows as its own step. Returns the values and depths, NaN at each break."""

    rows = rows.sort_values("depth_m", kind="stable")
    depths = rows.depth_m.to_numpy(float)
    values = rows[column].to_numpy(float)
    parts = rows.part.astype(str).to_numpy()
    breaks = np.flatnonzero((np.diff(depths) > 1.5 * step_m) | (parts[1:] != parts[:-1])) + 1
    stepped = np.repeat(values, 2)
    spans = np.column_stack([depths - step_m / 2, depths + step_m / 2]).ravel()
    return np.insert(stepped, 2 * breaks, np.nan), np.insert(spans, 2 * breaks, np.nan)


@dataclass(frozen=True)
class Curve:
    """A curve a hole sheet draws: its colour and line style, the quantity of its panel, the
    model it is drawn from (its source and parts, as the summary names it, or the core pXRF
    element) and what it shows: the model's values ``inside`` or ``beyond`` its depth of
    investigation, its ``threshold``, or the ``core pxrf``."""

    colour: str
    style: str
    quantity: str
    model: str
    kind: str


def curve_key(curves: Sequence[Curve]) -> list[tuple[str, str, str]]:
    """The key of a hole sheet's curves (colour, line style, label), each curve named by the
    model it is drawn from. A model's values inside its depth of investigation are named with
    the quantities of the panels that draw them in one colour and style; the values beyond it
    (grey, in their model's style), the threshold and the core pXRF take one entry each."""

    def joined(names) -> str:
        names = list(dict.fromkeys(names))
        return ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0]

    inside: dict[tuple[str, str, str], list[str]] = {}
    beyond: dict[str, list[str]] = {}
    for curve in curves:
        if curve.kind == "inside":
            inside.setdefault((curve.colour, curve.style, curve.model), []).append(curve.quantity)
        elif curve.kind == "beyond":
            beyond.setdefault(curve.style, []).append(curve.model)
    key = [
        (colour, style, f"{model}: {joined(quantities)}, inside its DOI")
        for (colour, style, model), quantities in inside.items()
    ]
    key += [
        (BEYOND_COLOUR, style, f"{joined(models)}: beyond its DOI")
        for style, models in beyond.items()
    ]
    if any(curve.kind == "threshold" for curve in curves):
        key.append((THRESHOLD_COLOUR, ":", "the threshold the model is judged at"))
    elements = [curve.model for curve in curves if curve.kind == "core pxrf"]
    if elements:
        words = f"core pXRF {joined(elements)} (top axis), broken where not measured"
        key.append((ELEMENT_COLOUR, "-", words))
    return key


def _model_panel(axes, comparison, samples, crossings, composites, settings) -> list[Curve]:
    """One comparison's panel: each model's values down the hole, in the quantity's colour
    inside its DOI and grey beyond it, its threshold, the intersections shaded by verdict and
    the first element's core pXRF. Returns the curves drawn, for the sheet's key."""

    from matplotlib.colors import to_hex

    label, unit = QUANTITY_LABELS[comparison.quantity]
    shown = samples[samples.quantity == comparison.quantity]
    colour = to_hex(color_ramps.colormap(comparison.quantity)(0.7))
    curves: list[Curve] = []
    for source, rows in shown.groupby("source", sort=False):
        style = SOURCE_STYLES.get(str(source), "-")
        model = f"{source} ({', '.join(dict.fromkeys(rows.part.astype(str)))})"
        inside = rows.inside_doi.astype(bool).to_numpy()
        value = rows.value.to_numpy(float)
        limit = rows.threshold.to_numpy(float)
        if comparison.threshold is not None:
            limit = np.full(len(rows), comparison.threshold)
        traced = rows.assign(
            inside_value=np.where(inside, value, np.nan),
            beyond_value=np.where(~inside, value, np.nan),
            limit=limit,
        )
        for column, line, width, kind in (
            ("inside_value", colour, 1.0, "inside"),
            ("beyond_value", BEYOND_COLOUR, 0.8, "beyond"),
            ("limit", THRESHOLD_COLOUR, 0.7, "threshold"),
        ):
            values, depths = model_trace(traced, column, step_m=settings.step_m)
            if not np.isfinite(values).any():
                continue
            axes.plot(values, depths, ":" if kind == "threshold" else style, color=line, lw=width)
            curves.append(Curve(line, style, label, model, kind))
    mine = crossings[crossings.comparison == comparison.name] if len(crossings) else crossings
    for row in mine.to_dict("records"):
        axes.axhspan(row["from_m"], row["to_m"], color=VERDICT_COLOURS[row["verdict"]], alpha=0.35,
                     lw=0)  # fmt: skip
    axes.tick_params(axis="x", labelsize=5, labelrotation=90)
    axes.tick_params(labelleft=False, labelsize=6)
    if comparison.quantity in (
        "susceptibility_si",
        "magnetization_amplitude_si",
        "resistivity_ohm_m",
    ):
        _log_axis(axes.xaxis, shown.value.to_numpy(float))
    axes.grid(alpha=0.3, lw=0.4)
    axes.set_title(f"{label} ({unit})", fontsize=6.5)
    for element in comparison.elements[:1]:
        rows = composites[(composites.element == element) & ~composites.censored.astype(bool)]
        if rows.empty:
            continue
        twin = axes.twiny()
        values, depths = composite_steps(rows)
        twin.plot(values, depths, color=ELEMENT_COLOUR, lw=0.6, alpha=0.9)
        curves.append(Curve(ELEMENT_COLOUR, "-", label, element, "core pxrf"))
        twin.tick_params(axis="x", labelsize=5, labelrotation=90, colors=ELEMENT_COLOUR)
        _log_axis(twin.xaxis, values)
        twin.set_xlabel(f"core pXRF {element} (ppm)", fontsize=5.5, color=ELEMENT_COLOUR)
    return curves


def _log_axis(axis, values: np.ndarray) -> None:
    """A logarithmic axis over the positive ``values``, ticked as plain numbers."""

    positive = values[np.isfinite(values) & (values > 0)]
    if not positive.size:
        return
    axis.axes.set_xscale("log")
    low, high = float(positive.min()), float(positive.max())
    if high <= low:
        low, high = low / 2, high * 2
    map_sheets.plain_log_ticks(axis, low, high)
