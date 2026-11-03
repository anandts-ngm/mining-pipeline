"""The sheets of a ``drilling.model-check`` run: a summary of every hole and comparison, and one
strip sheet per hole with each model's values beside the log and the core pXRF that test them."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.values import finite_float
from mining_pipeline.products import color_ramps, map_sheets, sheet_package
from mining_pipeline.products.drill_database_package import (
    level_colours,
    lithology_column,
    lithology_names,
)

__all__ = ["FOLDER", "VERDICT_COLOURS", "write_sheets"]

FOLDER = "package"
SUMMARY_ROWS = 24
#: An intersection's shade on a hole's model panel, by what the log says of it.
VERDICT_COLOURS = {"explained": "#1b9e77", "not_explained": "#d95f02", "not_logged": "#bdbdbd"}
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


def write_sheets(
    output: Path,
    *,
    project: str,
    run_ids: Sequence[str],
    settings,
    collars: pd.DataFrame,
    geology: pd.DataFrame,
    features: pd.DataFrame,
    composites: pd.DataFrame,
    log_top: int,
    tables: dict[str, pd.DataFrame],
) -> dict[str, Any]:
    """Draw the summary and the hole sheets into ``output/package`` (PNGs and one PDF)."""

    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    created = datetime.now(UTC).strftime("%Y-%m-%d")
    stem = sheet_package.safe_name(project, "Holes")
    rows = _summary_rows(tables)
    sheets = [
        sheet_package.Sheet(
            "Summary" if start == 0 else f"Summary_{start // SUMMARY_ROWS + 1}",
            lambda part=rows[start : start + SUMMARY_ROWS], first=start == 0: _summary_sheet(
                project, settings, part, run_ids, tables.get("skill") if first else None
            ),
        )
        for start in range(0, max(len(rows), 1), SUMMARY_ROWS)
    ]
    samples = tables["samples"]
    for collar in collars.to_dict("records"):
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
    pdf = folder / f"{stem}_Model_Check.pdf"
    pages = sheet_package.write_sheets(
        sheets,
        folder,
        pdf,
        file_name=sheet_package.numbered(stem),
        title=f"{project}: the geophysical models against the drilled holes",
        footer=lambda file: (
            f"{len(run_ids)} runs, listed on the summary | colour standard "
            f"{color_ramps.STYLE_VERSION} | generated {created} | {file}"
        ),
    )
    return {"pdf": pdf.name, "pages": pages, "created": created}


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
    for row in comparisons.to_dict("records"):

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
        auc = finite_float(row.get("auc"))
        rows.append(
            (
                str(row["hole_id"]),
                str(row["comparison"]),
                f"{row['source']} ({row['parts']})" if row.get("parts") else str(row["source"]),
                str(int(row["inside_doi"])),
                map_sheets.MISSING if not np.isfinite(logged) else f"{logged:.2f}",
                map_sheets.MISSING
                if not np.isfinite(auc)
                else f"{auc:.2f} ({int(row['positives'])}/{int(row['negatives'])})",
                ", ".join(ranks) or map_sheets.MISSING,
                _metres(mine(crossings), INTERSECTION_VERDICTS),
                _count(mine(zones), ZONE_VERDICTS),
            )
        )
    return rows


def _summary_sheet(
    project: str, settings, rows: Sequence[tuple[str, ...]], run_ids, skill: pd.DataFrame | None
):
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, project, "The geophysical models against the drilled holes")
    y = 0.86
    if skill is not None and len(skill):
        pooled = [
            ("Every hole together", "Model", "Logged with / without", "AUC", "AUC within holes")
        ]
        for row in skill.to_dict("records"):
            pooled.append(
                (
                    str(row["comparison"]),
                    str(row["source"]),
                    f"{int(row['positives'])} / {int(row['negatives'])}",
                    *(
                        map_sheets.MISSING if not np.isfinite(auc) else f"{auc:.2f}"
                        for auc in (
                            finite_float(row.get("auc")),
                            finite_float(row.get("within_hole_auc")),
                        )
                    ),
                )
            )
        y = map_sheets.table(
            figure, pooled, x=0.04, y=y, widths=(0.16, 0.12, 0.12, 0.06, 0.09), size=6.4
        )
        y -= 0.025
    header = (
        "Hole", "Comparison", "Model", "In DOI", "Rank vs log", "AUC (with/without)",
        "Rank vs core pXRF", "Above threshold (m)", "Logged zones",
    )  # fmt: skip
    widths = (0.07, 0.085, 0.18, 0.045, 0.065, 0.085, 0.12, 0.14, 0.13)
    bottom = map_sheets.table(figure, [header, *rows], x=0.04, y=y, widths=widths, size=6.2)
    notes = [
        f"Each hole's straight trace is sampled every {settings.step_m:g} m. Where several magnetic "
        "models reach a sample the one with the smallest cell gives it; an IP section speaks for "
        f"ground within {settings.ip_lateral_support_m:g} m of its line. A value counts as inside the "
        f"depth of investigation (DOI) where its index is at most {settings.magnetic_doi_threshold:g} "
        f"(magnetics) or {settings.ip_doi_threshold:g} (IP). No hole entered the inversions.",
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
        "a perfect ordering; it needs no threshold. A sample is set only against samples of its own "
        "model (one magnetic block, one IP line), as each inversion has its own scale. Every hole "
        "together also rewards a model for being higher in the holes that are logged; within holes "
        "sets a sample only against samples of the same hole, so it asks whether the model finds "
        "the logged depths.",
        settings.basis,
        f"Runs read: {', '.join(run_ids)}.",
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=bottom - 0.02, width=215, bottom=0.06, size=6.6)
    return figure


def _hole_sheet(project, settings, hole, collar, geology, features, composites, log_top, tables):
    from matplotlib.patches import Patch

    figure = map_sheets.new_sheet()
    length = float(collar["length_m"])
    map_sheets.titles(
        figure,
        project,
        f"Drill hole {hole}: what the models give along it, beside its log and core pXRF",
    )
    figure.text(
        0.04, 0.875,
        f"Collar {float(collar['easting']):.0f} E, {float(collar['northing']):.0f} N, "
        f"{float(collar['elevation_m']):.0f} m; azimuth {float(collar['azimuth_deg']):g}, dip "
        f"{float(collar['dip_deg']):g}, {length:g} m",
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
    lithology.set_ylabel("down-hole depth (m)", fontsize=7)
    lithology.tick_params(labelsize=6)
    colours = level_colours(log_top)
    for k, comparison in enumerate(comparisons):
        strip = figure.add_subplot(grid[0, 1 + 2 * k], sharey=lithology)
        written = logged[logged.feature.isin(comparison.features)]
        if written.empty:
            strip.fill_between([0, 1], 0.0, length, facecolor="none", edgecolor="#bbbbbb",
                               hatch="////", lw=0)  # fmt: skip
        for start, end, level in zip(written.from_m, written.to_m, written.intensity, strict=True):
            strip.fill_between([0, 1], start, end, color=colours.get(int(level), "#eeeeee"), lw=0)
        strip.set_xticks([])
        strip.tick_params(labelleft=False)
        strip.set_title("\n".join(comparison.features) or "-", fontsize=6, rotation=90, va="bottom")
        panel = figure.add_subplot(grid[0, 2 + 2 * k], sharey=lithology)
        _model_panel(panel, comparison, samples, crossings, mine, settings)
    legend += [
        Patch(fc=colour, ec="none", alpha=0.35, label=f"intersection {verdict.replace('_', ' ')}")
        for verdict, colour in VERDICT_COLOURS.items()
    ]
    legend += [Patch(fc="none", ec="#bbbbbb", hatch="////", label="not logged in this hole")]
    figure.legend(handles=legend, loc="upper left", bbox_to_anchor=(0.07, 0.165), ncol=5,
                  fontsize=6, frameon=False)  # fmt: skip
    return figure


def _model_panel(axes, comparison, samples, crossings, composites, settings) -> None:
    label, unit = QUANTITY_LABELS[comparison.quantity]
    shown = samples[samples.quantity == comparison.quantity]
    colour = color_ramps.colormap(comparison.quantity)(0.7)
    for source, part in shown.groupby("source", sort=False):
        depth, value = part.depth_m.to_numpy(float), part.value.to_numpy(float)
        inside = part.inside_doi.to_numpy(bool)
        style = SOURCE_STYLES.get(source, "-")
        axes.plot(np.where(inside, value, np.nan), depth, style, color=colour, lw=1.0,
                  label=f"{source}, inside DOI")  # fmt: skip
        axes.plot(np.where(~inside, value, np.nan), depth, style, color="#999999", lw=0.8,
                  label=f"{source}, beyond DOI")  # fmt: skip
        limit = part.threshold.to_numpy(float)
        if comparison.threshold is not None:
            limit = np.full(len(part), comparison.threshold)
        if np.isfinite(limit).any():
            axes.plot(limit, depth, ":", color="black", lw=0.7)
    mine = crossings[crossings.comparison == comparison.name] if len(crossings) else crossings
    for row in mine.to_dict("records"):
        axes.axhspan(row["from_m"], row["to_m"], color=VERDICT_COLOURS[row["verdict"]], alpha=0.35,
                     lw=0)  # fmt: skip
    if comparison.quantity in (
        "susceptibility_si",
        "magnetization_amplitude_si",
        "resistivity_ohm_m",
    ):
        _log_axis(axes.xaxis, shown.value.to_numpy(float))
    axes.tick_params(axis="x", labelsize=5, labelrotation=90)
    axes.tick_params(labelleft=False, labelsize=6)
    axes.grid(alpha=0.3, lw=0.4)
    axes.set_title(f"{label} ({unit})", fontsize=6.5)
    for element in comparison.elements[:1]:
        rows = composites[(composites.element == element) & ~composites.censored.astype(bool)]
        if rows.empty:
            continue
        twin = axes.twiny()
        middle = (rows.from_m.to_numpy(float) + rows.to_m.to_numpy(float)) / 2
        values = rows.value_ppm.to_numpy(float)
        twin.plot(values, middle, color=ELEMENT_COLOUR, lw=0.6, alpha=0.9)
        _log_axis(twin.xaxis, values)
        twin.tick_params(axis="x", labelsize=5, labelrotation=90, colors=ELEMENT_COLOUR)
        twin.set_xlabel(f"core pXRF {element} (ppm)", fontsize=5.5, color=ELEMENT_COLOUR)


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
