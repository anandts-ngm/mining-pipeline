"""The geochemistry package: A4 sheets of finished surface geochemistry runs, one PNG per sheet and
one PDF of them all.

The sheets draw what a sealed ``pxrf.process`` run and a sealed ``assays.process`` run wrote, with
the shared colour standard as it is now: a summary of every population with its fences, a plan
of every sample, each population's elements as maps, and each population's controls and
duplicates. A population is one instrument calibration or one laboratory programme on one
medium, so each keeps its own colour stretch and fence and none is pooled with another. Nothing
here computes a scientific quantity: values, censoring, fences, verdicts and pairs are the
runs' own.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.products import color_ramps, map_sheets, sheet_package

__all__ = [
    "FOLDER",
    "AreaOutline",
    "PackageSpec",
    "Population",
    "read_assay_run",
    "read_pxrf_run",
    "write_package",
]

FOLDER = "package"
AREA_COLOUR = "#1d5c3a"
BELOW_DETECTION = "#8c8c8c"
VERDICT_COLOURS = {"PASS": "#4d4d4d", "WARNING": "#f28e2b", "FAIL": "#d62728"}
PANELS = (2, 3)
_MAP_RECT = (0.05, 0.1, 0.9, 0.76)


class AreaOutline(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    path: str = Field(min_length=1)
    layer: str | None = None


class PackageSpec(BaseModel):
    """What a geochemistry package draws beside its runs.

    ``elements`` are the elements mapped, in order, wherever a population reports them;
    ``terrain`` is the hillshade under every map, ``boundary`` the licence and ``areas`` the named
    outlines. ``plan_margin_m`` widens each map around its samples.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    project: str = Field(min_length=1)
    epsg: int
    terrain: str | None = None
    boundary: str | None = None
    areas: tuple[AreaOutline, ...] = ()
    elements: tuple[str, ...] = Field(min_length=1)
    plan_margin_m: float = Field(default=150.0, ge=0.0)


@dataclass
class Population:
    """One population as a run wrote it.

    ``values`` holds one row per sample and element reported: ``value_ppm`` (empty below
    detection), ``censored``, ``limit_ppm`` and ``anomalous``. ``fences`` gives each element's
    ``threshold_ppm`` (empty where the run drew none) with its ``reason``. ``controls`` holds the
    reference-material and blank results (``kind``, ``code``, ``element``, ``measured_ppm``,
    ``certified_ppm``, ``bias_pct``, ``verdict``) and ``duplicates`` the paired results
    (``element``, ``original_ppm``, ``duplicate_ppm``, ``rpd_pct``, ``verdict``).
    """

    key: str
    name: str
    method: str
    run_id: str
    values: pd.DataFrame
    fences: pd.DataFrame
    controls: pd.DataFrame
    duplicates: pd.DataFrame

    @property
    def samples(self) -> pd.DataFrame:
        return self.values.drop_duplicates("sample_id")[["sample_id", "easting", "northing"]]

    def fence(self, element: str) -> float | None:
        rows = self.fences[self.fences.element == element]
        if rows.empty or pd.isna(rows.threshold_ppm.iloc[0]):
            return None
        return float(rows.threshold_ppm.iloc[0])


def _run_folder(folder: Path, operation: str) -> tuple[Path, str]:
    folder = Path(folder)
    facts = folder / "Operation_Facts.json"
    if facts.is_file():
        found = json.loads(facts.read_text(encoding="utf-8")).get("operation")
        if found != operation:
            raise ValueError(f"{folder} is a {found} run, not a {operation} run")
    run_id = folder.parents[2].name if folder.parents[1].name == "phases" else folder.name
    return folder, run_id


def _csv(path: Path) -> pd.DataFrame:
    if not path.is_file():
        return pd.DataFrame()
    try:
        return pd.read_csv(path, low_memory=False)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _flag(series: pd.Series) -> pd.Series:
    return series.astype("string").str.strip().str.casefold().eq("true").fillna(False).astype(bool)


def read_pxrf_run(folder: Path) -> list[Population]:
    """The populations of a ``pxrf.process`` run's scientific folder."""

    folder, run_id = _run_folder(folder, "pxrf.process")
    samples = _csv(folder / "pXRF_samples.csv")
    if samples.empty:
        raise ValueError(f"{folder} is not a pxrf.process run: no pXRF_samples.csv")
    thresholds = _csv(folder / "pXRF_thresholds.csv")
    crm, blanks = _csv(folder / "pXRF_crm.csv"), _csv(folder / "pXRF_blanks.csv")
    duplicates = _csv(folder / "pXRF_duplicates.csv")
    elements = [column[:-4] for column in samples.columns if column.endswith("_ppm")]
    elements = [element for element in elements if f"{element}_raw" in samples]
    populations = []
    for population, group in samples.groupby("population", sort=False):
        rows = []
        for element in elements:
            censored = group[f"{element}_raw"].astype("string").eq("<LOD").fillna(False)
            value = pd.to_numeric(group[f"{element}_ppm"], errors="coerce")
            reported = value.notna() | censored
            limit = pd.to_numeric(
                group.get(f"{element}_detection_limit_ppm", pd.Series(np.nan, group.index)),
                errors="coerce",
            )
            anomalous = (
                _flag(group[f"{element}_anomalous"])
                if f"{element}_anomalous" in group
                else pd.Series(False, group.index)
            )
            rows.append(
                pd.DataFrame(
                    {
                        "sample_id": group.sample_id.astype(str),
                        "easting": group.easting.astype(float),
                        "northing": group.northing.astype(float),
                        "element": element,
                        "value_ppm": value.where(~censored),
                        "censored": censored.astype(bool),
                        "limit_ppm": limit,
                        "anomalous": anomalous.astype(bool) & ~censored,
                    }
                )[reported.to_numpy()]
            )
        instruments = sorted(
            {
                part.strip()
                for text in group.instrument.dropna().astype(str)
                for part in text.split(";")
            }
        )
        controls = pd.concat(
            [
                _pxrf_crm(crm[crm.population == population]) if len(crm) else pd.DataFrame(),
                _pxrf_blanks(blanks[blanks.population == population])
                if len(blanks)
                else pd.DataFrame(),
            ],
            ignore_index=True,
        )
        populations.append(
            Population(
                key=f"pxrf/{population}",
                name=str(group.area.iloc[0]),
                method=f"pXRF ({', '.join(instruments) or 'instrument unrecorded'})",
                run_id=run_id,
                values=pd.concat(rows, ignore_index=True),
                fences=_fences(thresholds[thresholds.population == population])
                if len(thresholds)
                else _fences(pd.DataFrame()),
                controls=_controls(controls),
                duplicates=_pairs(duplicates[duplicates.population == population])
                if len(duplicates)
                else _pairs(pd.DataFrame()),
            )
        )
    return populations


def read_assay_run(folder: Path) -> list[Population]:
    """The populations of an ``assays.process`` run's scientific folder."""

    folder, run_id = _run_folder(folder, "assays.process")
    summary_path = folder / "Assay_Summary.json"
    if not summary_path.is_file():
        raise ValueError(f"{folder} is not an assays.process run: no Assay_Summary.json")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    observations = _csv(folder / "Assay_Observations.csv")
    fences = _csv(folder / "Assay_Fences.csv")
    controls = _csv(folder / "Assay_QC_Controls.csv")
    duplicates = _csv(folder / "Assay_QC_Duplicates.csv")
    populations = []
    for population, facts in summary.get("populations", {}).items():
        rows = observations[observations.population == population]
        censored = _flag(rows.censored)
        methods = sorted({str(value) for value in rows.method.dropna()})
        mine = controls[controls.population == population] if len(controls) else controls
        populations.append(
            Population(
                key=f"assay/{population}",
                name=str(facts.get("name") or population),
                method=f"laboratory ({', '.join(methods)})",
                run_id=run_id,
                values=pd.DataFrame(
                    {
                        "sample_id": rows.sample_id.astype(str),
                        "easting": rows.easting.astype(float),
                        "northing": rows.northing.astype(float),
                        "element": rows.element.astype(str),
                        "value_ppm": pd.to_numeric(rows.value_ppm, errors="coerce").where(
                            ~censored
                        ),
                        "censored": censored.astype(bool),
                        "limit_ppm": pd.to_numeric(rows.detection_limit_ppm, errors="coerce"),
                        "anomalous": _flag(rows.anomalous) & ~censored,
                    }
                ).reset_index(drop=True),
                fences=_fences(fences[fences.population == population]),
                controls=_controls(
                    mine.rename(columns={"value_ppm": "measured_ppm"}) if len(mine) else mine
                ),
                duplicates=_pairs(
                    duplicates[duplicates.population == population]
                    if len(duplicates)
                    else duplicates
                ),
            )
        )
    return populations


def _pxrf_crm(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.assign(kind="crm").rename(columns={"value_ppm": "measured_ppm"})


def _pxrf_blanks(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.assign(kind="blank").rename(
        columns={"mean_detected_ppm": "measured_ppm", "certified_ceiling_ppm": "certified_ppm"}
    )


def _fences(frame: pd.DataFrame) -> pd.DataFrame:
    columns = ["element", "threshold_ppm", "reason"]
    if frame.empty:
        return pd.DataFrame(columns=columns)
    return frame.reindex(columns=columns).reset_index(drop=True)


def _controls(frame: pd.DataFrame) -> pd.DataFrame:
    columns = ["kind", "code", "element", "measured_ppm", "certified_ppm", "bias_pct", "verdict"]
    if frame.empty:
        return pd.DataFrame(columns=columns)
    return frame.reindex(columns=columns).reset_index(drop=True)


def _pairs(frame: pd.DataFrame) -> pd.DataFrame:
    columns = ["element", "original_ppm", "duplicate_ppm", "rpd_pct", "verdict"]
    if frame.empty:
        return pd.DataFrame(columns=columns)
    return frame.reindex(columns=columns).reset_index(drop=True)


@dataclass
class _Context:
    spec: PackageSpec
    populations: list[Population]
    boundary: list
    areas: list[tuple[str, Any]]
    shade: sheet_package.FrameShade
    colours: dict[str, str]
    created: str

    def elements(self, population: Population) -> list[str]:
        held = set(population.values.element)
        return [element for element in self.spec.elements if element in held]


def write_package(
    output: Path,
    spec: PackageSpec,
    populations: Sequence[Population],
    *,
    boundary=None,
    areas: Sequence[tuple[str, Any]] = (),
    terrain: Path | None = None,
) -> dict[str, Any]:
    """Draw ``populations`` into ``output/package``.

    ``boundary`` is the licence as a GeoDataFrame and ``areas`` the named outlines (name,
    geometry), both in ``spec.epsg``. Returns the package's facts, also written beside it.
    """

    if not populations:
        raise ValueError("a geochemistry package needs at least one population")
    keys = [population.key for population in populations]
    if len(set(keys)) != len(keys):
        raise ValueError(f"populations are listed more than once: {keys}")
    colours = color_ramps.categorical_colours(len(populations))
    context = _Context(
        spec=spec,
        populations=list(populations),
        boundary=[] if boundary is None else [g for g in boundary.geometry if g is not None],
        areas=list(areas),
        shade=sheet_package.FrameShade(terrain, spec.epsg),
        colours=dict(zip(keys, colours, strict=True)),
        created=datetime.now(UTC).strftime("%Y-%m-%d"),
    )
    makers: list[tuple[str, Callable[[], Any]]] = [
        ("Summary", lambda: _summary_sheet(context)),
        ("Plan", lambda: _plan_sheet(context)),
    ]
    for population in context.populations:
        stem = sheet_package.safe_name(population.key.replace("/", "_"), "Population")
        elements = context.elements(population)
        per_sheet = PANELS[0] * PANELS[1]
        for start in range(0, len(elements), per_sheet):
            chunk = elements[start : start + per_sheet]
            makers.append(
                (
                    f"{stem}_{'_'.join(chunk)}",
                    lambda population=population, chunk=chunk: _element_sheet(
                        context, population, chunk
                    ),
                )
            )
        if len(population.controls) or len(population.duplicates):
            makers.append(
                (f"{stem}_QAQC", lambda population=population: _quality_sheet(context, population))
            )

    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stem = sheet_package.safe_name(spec.project, "Package")
    pdf_path = folder / f"{stem}_Geochemistry_Package.pdf"
    runs = sorted({population.run_id for population in populations})
    pages = sheet_package.write_sheets(
        [sheet_package.Sheet(name, make) for name, make in makers],
        folder,
        pdf_path,
        file_name=sheet_package.numbered(stem),
        title=f"{spec.project}: surface geochemistry",
        footer=lambda file: (
            f"Runs {', '.join(runs)} | EPSG:{spec.epsg} | colour standard "
            f"{color_ramps.STYLE_VERSION} | generated {context.created} | {file}"
        ),
    )
    facts = {
        "runs": runs,
        "pdf": pdf_path.name,
        "pdf_pages": len(pages),
        "pages": pages,
        "populations": {
            population.key: {
                "name": population.name,
                "method": population.method,
                "run_id": population.run_id,
                "samples": len(population.samples),
                "elements_mapped": context.elements(population),
            }
            for population in populations
        },
        "elements": list(spec.elements),
        "colour_standard": color_ramps.STYLE_VERSION,
        "created": context.created,
    }
    atomic_bytes(
        folder / f"{stem}_Geochemistry_Package_Facts.json",
        (json.dumps(facts, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8"),
    )
    return facts


# ---- summary ---------------------------------------------------------------------------------
#: A control verdict that judged its result, by what it said. A reference material passes, warns
#: or fails; a blank passes where it read within what its material may hold or below detection.
#: Every other verdict (no certificate, not certified, unassessable) judged nothing.
CRM_JUDGED = ("PASS", "WARNING", "FAIL")
BLANK_PASS = ("PASS", "WITHIN", "NON_DETECT")
BLANK_FAIL = ("FAIL", "ABOVE_CERTIFIED")


def _judged(population: Population) -> tuple[str, str]:
    controls = population.controls
    crm = controls[controls.kind == "crm"].verdict.astype(str)
    blank = controls[controls.kind == "blank"].verdict.astype(str)
    reference = "-"
    if crm.isin(CRM_JUDGED).any():
        counts = crm.value_counts()
        reference = " / ".join(str(int(counts.get(verdict, 0))) for verdict in CRM_JUDGED)
    blanks = "-"
    if blank.isin(BLANK_PASS + BLANK_FAIL).any():
        blanks = f"{int(blank.isin(BLANK_PASS).sum())} / {int(blank.isin(BLANK_FAIL).sum())}"
    return reference, blanks


def _summary_sheet(c: _Context):
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.spec.project, "Surface geochemistry: populations and fences")
    rows: list[tuple[str, ...]] = [
        ("Population", "Method", "Samples", "Elements", "Fences", "Anomalous",
         "CRM pass/warn/fail", "Blank pass/fail", "Pairs")
    ]  # fmt: skip
    for population in c.populations:
        elements = c.elements(population)
        fenced = [element for element in elements if population.fence(element) is not None]
        anomalous = population.values[population.values.anomalous].sample_id.nunique()
        reference, blanks = _judged(population)
        rows.append(
            (
                population.name,
                population.method,
                str(len(population.samples)),
                str(len(elements)),
                str(len(fenced)),
                str(anomalous),
                reference,
                blanks,
                str(len(population.duplicates)) if len(population.duplicates) else "-",
            )
        )
    widths = (0.25, 0.2, 0.055, 0.06, 0.05, 0.065, 0.12, 0.09, 0.045)
    bottom = map_sheets.table(figure, rows, x=0.04, y=0.86, widths=widths, size=7.0)
    elements = [
        element
        for element in c.spec.elements
        if any(element in set(population.values.element) for population in c.populations)
    ]
    fence_rows: list[tuple[str, ...]] = [("Fence (ppm)", *elements)]
    for population in c.populations:
        held = set(population.values.element)
        fence_rows.append(
            (
                population.name,
                *(
                    map_sheets.format_value(population.fence(element)) if element in held else ""
                    for element in elements
                ),
            )
        )
    column = min(0.065, 0.66 / max(len(elements), 1))
    bottom = map_sheets.table(
        figure, fence_rows, x=0.04, y=bottom - 0.04, widths=(0.25, *([column] * len(elements))),
        size=7.0,
    )  # fmt: skip
    notes = [
        "A population is one instrument calibration or one laboratory programme on one medium; "
        "each has its own colour stretch and fence, and none is pooled with another.",
        "A fence is the Tukey upper fence of the population's logarithmic values (results below "
        "detection enter as their limits where the run kept them); a sample above it is "
        "anomalous. '-' marks an element the run drew no fence for, the reason being in its "
        "fence table.",
        "Reference and blank columns count the control results a rule judged: a reference "
        "material passes, warns or fails against its certified window, a blank passes within what "
        "its material may hold or below detection. Results with no certified value for the element "
        "judge nothing and are not counted.",
    ]
    map_sheets.wrapped(figure, notes, x=0.04, y=bottom - 0.03, width=210, bottom=0.06, size=7.2)
    return figure


# ---- maps ------------------------------------------------------------------------------------
def _frame(
    c: _Context, samples: pd.DataFrame, rect, *, share: float = 0.0
) -> tuple[float, float, float, float]:
    """The samples' extent widened by the plan margin and by ``share`` of its longer side (room
    for the scale bar), at the aspect of ``rect``."""

    margin = c.spec.plan_margin_m
    xs, ys = samples.easting.to_numpy(float), samples.northing.to_numpy(float)
    aspect = (rect[2] * map_sheets.SHEET_SIZE_IN[0]) / (rect[3] * map_sheets.SHEET_SIZE_IN[1])
    frame = (xs.min() - margin, xs.max() + margin, ys.min() - margin, ys.max() + margin)
    return sheet_package.to_aspect(sheet_package.padded(frame, share), aspect)


def _base(c: _Context, figure, rect, frame, *, labels: bool, furniture: bool):
    axes = figure.add_axes(rect)
    axes.set_facecolor(map_sheets.BACKGROUND)
    axes.set_xlim(frame[0], frame[1])
    axes.set_ylim(frame[2], frame[3])
    axes.set_aspect("equal", adjustable="box", anchor="C")
    relief = c.shade(frame)
    if relief is not None:
        axes.imshow(
            relief, cmap=color_ramps.colormap("hillshade"), vmin=0.0, vmax=1.0, extent=frame,
            origin="upper", interpolation="bilinear", alpha=0.55, zorder=0,
        )  # fmt: skip
    if furniture:
        map_sheets.graticule(axes, frame, c.spec.epsg, labelsize=6)
        map_sheets.scale_bar(axes, frame)
    else:
        axes.set_xticks([])
        axes.set_yticks([])
    for geometry in c.boundary:
        map_sheets.draw_outline(
            axes, map_sheets.exterior(geometry), colour=map_sheets.BOUNDARY_COLOUR, width=0.9,
            dashes=(5, 3),
        )  # fmt: skip
    for name, geometry in c.areas:
        map_sheets.draw_outline(axes, geometry, colour=AREA_COLOUR, width=0.9)
        point = geometry.representative_point()
        if labels and frame[0] < point.x < frame[1] and frame[2] < point.y < frame[3]:
            axes.text(point.x, point.y, name, fontsize=7.5, color=AREA_COLOUR, ha="center",
                      weight="bold", zorder=4)  # fmt: skip
    return axes


def _plan_sheet(c: _Context):
    from matplotlib.lines import Line2D

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, c.spec.project, "Surface geochemistry: every sample")
    rect = (0.06, 0.08, 0.66, 0.79)
    every = pd.concat([population.samples for population in c.populations], ignore_index=True)
    frame = _frame(c, every, rect, share=0.06)
    axes = _base(c, figure, rect, frame, labels=True, furniture=True)
    handles: list[Any] = []
    for population in c.populations:
        samples = population.samples
        colour = c.colours[population.key]
        axes.plot(samples.easting, samples.northing, "o", ms=2.6, mfc=colour, mec="white",
                  mew=0.3, zorder=5)  # fmt: skip
        handles.append(
            Line2D(
                [],
                [],
                marker="o",
                ls="",
                mfc=colour,
                mec="white",
                label=f"{population.name} ({len(samples)})\n{population.method}",
            )  # fmt: skip
        )
    if c.boundary:
        handles.append(Line2D([], [], color=map_sheets.BOUNDARY_COLOUR, ls="--", label="licence"))
    if c.areas:
        handles.append(Line2D([], [], color=AREA_COLOUR, label="area outline"))
    figure.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.74, 0.86), fontsize=6.6,
                  frameon=False, labelspacing=0.9)  # fmt: skip
    map_sheets.north_arrow(figure, x=0.83, y=0.2)
    return figure


def _panel_rects() -> list[tuple[float, float, float, float]]:
    rows, columns = PANELS
    left, bottom, width, height = _MAP_RECT
    cell_w, cell_h = width / columns, height / rows
    return [
        (
            left + col * cell_w + 0.01,
            bottom + (rows - 1 - row) * cell_h + 0.06,
            cell_w - 0.02,
            cell_h - 0.1,
        )  # fmt: skip
        for row in range(rows)
        for col in range(columns)
    ]


def _element_sheet(c: _Context, population: Population, elements: Sequence[str]):
    figure = map_sheets.new_sheet()
    map_sheets.titles(
        figure, c.spec.project, f"{population.name}: {', '.join(elements)} ({population.method})"
    )
    rects = _panel_rects()
    frame = _frame(c, population.samples, rects[0])
    style = color_ramps.quantity_style("concentration_ppm", unit="ppm")
    for element, rect in zip(elements, rects, strict=False):
        rows = population.values[population.values.element == element]
        detected = rows[~rows.censored & rows.value_ppm.notna()]
        axes = _base(c, figure, rect, frame, labels=False, furniture=False)
        below = rows[rows.censored]
        axes.plot(below.easting, below.northing, "o", ms=2.2, mfc="none", mec=BELOW_DETECTION,
                  mew=0.5, zorder=5)  # fmt: skip
        fence = population.fence(element)
        heading = f"{element} (ppm)  fence {map_sheets.format_value(fence)}"
        if len(detected):
            scale = color_ramps.resolve_scale(style, detected.value_ppm.to_numpy(float))
            order = detected.sort_values("value_ppm")
            rgba = color_ramps.colourize(order.value_ppm.to_numpy(float), scale) / 255.0
            high = order.anomalous.to_numpy(bool)
            axes.scatter(order.easting, order.northing, s=np.where(high, 16, 7), c=rgba,
                         edgecolors=np.where(high, "black", "none"), linewidths=0.6, zorder=6)  # fmt: skip
            if fence is not None:
                heading += f", {int(high.sum())} above"
            bar = (rect[0] + 0.02, rect[1] - 0.035, rect[2] - 0.04, 0.012)
            map_sheets.ramp_bar(figure, scale, bar, title="", size=5.5, horizontal=True)
        axes.set_title(heading, fontsize=8, loc="left", pad=3)
        axes.text(
            0.99, 0.02, f"{len(detected)} detected, {len(below)} below detection",
            transform=axes.transAxes, ha="right", va="bottom", fontsize=5.8, color="#333333",
        )  # fmt: skip
    _map_legend(figure)
    return figure


def _map_legend(figure) -> None:
    from matplotlib.lines import Line2D

    handles = [
        Line2D([], [], marker="o", ls="", mfc="#fd8d3c", mec="none", label="detected, coloured by value"),
        Line2D([], [], marker="o", ls="", mfc="#fd8d3c", mec="black", ms=7, label="above the fence"),
        Line2D([], [], marker="o", ls="", mfc="none", mec=BELOW_DETECTION, label="below detection"),
        Line2D([], [], color=map_sheets.BOUNDARY_COLOUR, ls="--", label="licence"),
        Line2D([], [], color=AREA_COLOUR, label="area outline"),
    ]  # fmt: skip
    figure.legend(handles=handles, loc="lower center", bbox_to_anchor=(0.5, 0.045), ncol=5,
                  fontsize=6.8, frameon=False)  # fmt: skip


# ---- quality control -------------------------------------------------------------------------
def _quality_sheet(c: _Context, population: Population):
    figure = map_sheets.new_sheet()
    map_sheets.titles(
        figure, c.spec.project, f"{population.name}: controls and duplicates ({population.method})"
    )
    mapped = set(c.elements(population))
    crm = population.controls[
        (population.controls.kind == "crm")
        & population.controls.bias_pct.notna()
        & population.controls.element.isin(mapped)
    ]
    left = figure.add_axes((0.07, 0.17, 0.4, 0.66))
    if len(crm):
        elements = list(dict.fromkeys(e for e in c.spec.elements if e in set(crm.element)))
        elements += sorted(set(crm.element) - set(elements))
        position = {element: index for index, element in enumerate(elements)}
        jitter = np.linspace(-0.25, 0.25, 5)
        readings = zip(
            crm.element.astype(str),
            crm.bias_pct.astype(float),
            crm.verdict.astype(str),
            strict=True,
        )
        for index, (element, bias, verdict) in enumerate(readings):
            left.plot(
                position[element] + jitter[index % len(jitter)], bias, "o", ms=4,
                mfc=VERDICT_COLOURS.get(verdict, "#bbbbbb"), mec="white", mew=0.4,
            )  # fmt: skip
        left.axhline(0.0, color="black", lw=0.8)
        left.set_xticks(range(len(elements)))
        left.set_xticklabels(elements, fontsize=7)
        limit = float(np.nanpercentile(np.abs(crm.bias_pct.astype(float)), 98)) * 1.15
        left.set_ylim(-max(limit, 10.0), max(limit, 10.0))
    left.set_ylabel("reference material: reading against certified value (%)", fontsize=7.5)
    left.tick_params(labelsize=7)
    left.set_title(
        "Reference materials of the mapped elements, by their verdict", fontsize=8.5, loc="left"
    )
    from matplotlib.lines import Line2D

    left.legend(
        handles=[
            Line2D([], [], marker="o", ls="", mfc=colour, mec="white", label=verdict.lower())
            for verdict, colour in VERDICT_COLOURS.items()
        ],
        fontsize=6.8, loc="upper right", frameon=False,
    )  # fmt: skip

    right = figure.add_axes((0.58, 0.17, 0.36, 0.66))
    pairs = population.duplicates.dropna(subset=["original_ppm", "duplicate_ppm"])
    pairs = pairs[(pairs.original_ppm > 0) & (pairs.duplicate_ppm > 0) & pairs.element.isin(mapped)]
    if len(pairs):
        names = list(dict.fromkeys(pairs.element.astype(str)))
        colours = dict(zip(names, color_ramps.categorical_colours(len(names)), strict=True))
        for element, group in pairs.groupby("element", sort=False):
            right.plot(group.original_ppm, group.duplicate_ppm, "o", ms=3.5,
                       mfc=colours[str(element)], mec="white", mew=0.3, label=str(element))  # fmt: skip
        low = float(min(pairs.original_ppm.min(), pairs.duplicate_ppm.min())) / 1.5
        high = float(max(pairs.original_ppm.max(), pairs.duplicate_ppm.max())) * 1.5
        span = np.geomspace(low, high, 50)
        right.plot(span, span, color="black", lw=0.8)
        for factor in (1.5, 1 / 1.5):
            right.plot(span, span * factor, color="#777777", lw=0.6, ls=":")
        right.set_xscale("log")
        right.set_yscale("log")
        right.set_xlim(low, high)
        right.set_ylim(low, high)
        right.legend(fontsize=6.5, ncol=2, loc="upper left", frameon=False)
    right.set_xlabel("original (ppm)", fontsize=7.5)
    right.set_ylabel("duplicate (ppm)", fontsize=7.5)
    right.tick_params(labelsize=7)
    right.set_title(
        f"Duplicate pairs ({len(pairs)}); line 1:1, dotted a factor 1.5", fontsize=8.5, loc="left"
    )
    blank = population.controls[population.controls.kind == "blank"]
    if len(blank):
        _, blanks = _judged(population)
        if blanks != "-":
            figure.text(0.07, 0.1, f"Blanks judged (pass / fail): {blanks}.", fontsize=7.5)
    return figure
