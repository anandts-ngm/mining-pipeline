"""The zonation section of the geochemistry package: a sealed ``interpretation.geochemical-zonation``
run drawn under the package standard.

The run is read back from its own files (:func:`read_zonation_run`): its summary, its GeoPackage
of mapped cells, arrows, hole traces and trench lines, and its tables of samples, drilled
intervals, hole medians and intrusion affinity. The section draws them with the zonation's own
figures (:mod:`products.zonation_sheets`) on the package's map pages (``sheet_package.map_page``:
titles, hillshade and satellite background, the geology's contacts, licence and areas,
graticule, scale bar and footer), and writes beside the package's other outputs the grids it
draws (each mapped quantity's P50 and relative kriging variance, and the proximity index), its
arrows, highs, samples, hole medians, hole traces and affinity points as GeoPackage layers, and
its tables, all in the QGIS group ``Zonation``. The sheets draw no contours. Nothing is
recalculated: every value, state, verdict and high is the run's own.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.run_folders import run_folder
from mining_pipeline.core.geochemistry.runs import read_table
from mining_pipeline.core.geochemistry.zonation import (
    PopulationZonation,
    Quantity,
    Surface,
    SurfaceSettings,
)
from mining_pipeline.products import (
    between_centres,
    color_ramps,
    map_sheets,
    package_outputs,
    sheet_package,
    sheet_tables,
)
from mining_pipeline.products import zonation_sheets as drawing
from mining_pipeline.products.drill_style import campaign_qml

__all__ = [
    "GROUP",
    "OPERATION",
    "ZonationRun",
    "index_rule_notes",
    "support_words",
    "zonation_layout",
    "methods",
    "read_zonation_run",
    "zonation_facts",
    "zonation_layers",
    "zonation_rasters",
    "zonation_sheets",
    "zonation_tables",
]

OPERATION = "interpretation.geochemical-zonation"
#: The QGIS group every zonation layer and grid stands in.
GROUP = "Zonation"
#: The layers a normal-score surface carries in the run's grid table.
NORMAL_SCORE_LAYERS = ("p10", "p50", "p90", "score", "relative_variance")
INDICATOR_LAYERS = ("probability", "relative_variance")


@dataclass
class ZonationRun:
    """A zonation run as its files hold it: its ``populations`` with their grids rebuilt, the
    declared ``quantities``, the drilled intervals, hole medians, hole traces (each ``path`` a
    list of plan points, collar first), placed trench lines and affinity table, the run's
    ``summary`` and each drilled source's ``label`` and ``kind`` (``hole_sources``)."""

    run_id: str
    folder: Path
    summary: dict[str, Any]
    quantities: list[Quantity]
    populations: list[PopulationZonation]
    drilled: pd.DataFrame
    hole_summary: pd.DataFrame
    traces: pd.DataFrame
    trench_lines: pd.DataFrame
    affinity: pd.DataFrame
    hole_sources: dict[str, dict[str, Any]]

    @property
    def mapped(self) -> list[tuple[PopulationZonation, Surface]]:
        """Every surface the run mapped, population by population."""

        return [
            (population, surface)
            for population in self.populations
            for surface in population.surfaces
            if surface.mapped
        ]

    def indexed(self) -> list[PopulationZonation]:
        """The populations with a proximity index."""

        return [p for p in self.populations if p.index.size and np.isfinite(p.index).any()]


#: The identifier columns of a zonation run's tables, read as text.
ZONATION_IDS = ("sample_id", "hole_id")


def _layer(path: Path, name: str):
    import geopandas as gpd
    import pyogrio

    if not path.is_file() or name not in {str(item) for item, _ in pyogrio.list_layers(path)}:
        return None
    return gpd.read_file(path, layer=name)


def _quantity(record: dict[str, Any]) -> Quantity:
    """A declared quantity as the run's summary records it."""

    return Quantity(
        name=str(record["name"]),
        numerator=record.get("numerator"),
        denominator=record.get("denominator"),
        element=record.get("element"),
        proximal=record.get("proximal"),
        level_ppm=record.get("level_ppm"),
        basis=str(record.get("basis") or ""),
    )


def read_zonation_run(folder: Path) -> ZonationRun:
    """The zonation run whose scientific folder is ``folder``.

    Each population's grid is rebuilt from its mapped cells: the cell size from the cells
    themselves, the axes reaching every sample by the run's reach. A surface is mapped where its
    P50 (or its probability) is.
    """

    folder = Path(folder)
    found = sorted(folder.glob("*_Geochemical_Zonation_Summary.json"))
    if len(found) != 1:
        raise ValueError(f"{folder} is not a {OPERATION} run: it holds {len(found)} summaries")
    folder, run_id = run_folder(folder, OPERATION, found[0].name)
    summary = json.loads(found[0].read_text(encoding="utf-8"))
    if "laboratory_gate" not in summary:
        # A run from before the gate mapped every pXRF element, supported or not, so drawing it
        # would bring back surfaces the laboratory does not support.
        raise ValueError(
            f"zonation run {run_id} records no laboratory gate: it predates the gate and may map "
            "pXRF elements the laboratory does not support; run the zonation again"
        )
    stem = found[0].name.removesuffix("_Summary.json")
    package = folder / f"{stem}.gpkg"
    quantities = [_quantity(record) for record in summary["quantities"]]
    populations = [
        _population(record, quantities, package, read_table(folder / f"{stem}_Samples_{record['population']}.csv", ZONATION_IDS))
        for record in summary["surface"]
    ]  # fmt: skip
    drilled = read_table(folder / f"{stem}_Drill_Intervals.csv", ZONATION_IDS)
    hole_sources = {}
    if len(drilled):
        for source, block in drilled.groupby("source", sort=False):
            instrument = block.instrument.dropna() if "instrument" in block else pd.Series()
            hole_sources[str(source)] = {
                "label": str(block.label.iloc[0]),
                "kind": "pxrf" if len(instrument) else "laboratory",
            }
    return ZonationRun(
        run_id=run_id,
        folder=folder,
        summary=summary,
        quantities=quantities,
        populations=populations,
        drilled=drilled,
        hole_summary=read_table(folder / f"{stem}_Hole_Summary.csv", ZONATION_IDS),
        traces=_traces(_layer(package, "drill_holes")),
        trench_lines=_trench_lines(_layer(package, "trench_lines")),
        affinity=read_table(folder / f"{stem}_Intrusion_Affinity.csv", ZONATION_IDS),
        hole_sources=hole_sources,
    )


def _population(record, quantities, package: Path, points: pd.DataFrame) -> PopulationZonation:
    pid = str(record["population"])
    grid = _layer(package, f"{pid}_grid")
    vectors = _layer(package, f"{pid}_vectors")
    reach = float(record["reach_m"])
    if grid is None or not len(grid):
        cell, east, north = 25.0, np.array([]), np.array([])
    else:
        x0, _, x1, _ = grid.geometry.iloc[0].bounds
        cell = float(x1 - x0)
        east, north = grid.easting.to_numpy(float), grid.northing.to_numpy(float)
    xs = _axis(east, points.easting.to_numpy(float), reach, cell)
    ys = _axis(north, points.northing.to_numpy(float), reach, cell)
    rows = np.rint((north - ys[0]) / cell).astype(int) if len(north) else np.array([], int)
    columns = np.rint((east - xs[0]) / cell).astype(int) if len(east) else np.array([], int)

    def layer(column: str) -> np.ndarray:
        values = np.full((len(ys), len(xs)), np.nan)
        if grid is not None and column in grid:
            values[rows, columns] = pd.to_numeric(grid[column], errors="coerce").to_numpy(float)
        return values

    surfaces, irv = [], None
    for quantity in quantities:
        facts = record["quantities"].get(quantity.name, {})
        status = str(facts.get("status", "unmapped"))
        names = (
            NORMAL_SCORE_LAYERS
            if grid is not None and f"{quantity.name}_p50" in grid
            else INDICATOR_LAYERS
            if grid is not None and f"{quantity.name}_probability" in grid
            else ()
        )
        if status != "mapped" or not names:
            surfaces.append(Surface(quantity, "none", status, facts))
            continue
        layers = {name: layer(f"{quantity.name}_{name}") for name in names}
        informed = np.isfinite(layers["p50" if "p50" in layers else "probability"])
        method = "normal_score" if "p50" in layers else "indicator"
        surfaces.append(Surface(quantity, method, status, facts, layers, informed))
        irv = facts.get("informed_relative_variance", irv)
    index_quantities = tuple(record.get("proximity_index", {}).get("quantities", []))
    lattice = (
        pd.DataFrame(vectors.drop(columns="geometry"))
        if vectors is not None
        else pd.DataFrame(columns=["easting", "northing", "dx", "dy", "strength", "azimuth_deg"])
    )
    lag = float(record.get("lag_m") or cell)
    # The run records the reach, lag and kriging cut-off of each population; its variogram
    # search is not drawn, so the longest lag only has to exceed one lag.
    settings = SurfaceSettings(
        cell_m=cell,
        reach_m=reach,
        informed_relative_variance=float(irv or SurfaceSettings.informed_relative_variance),
        lag_m=lag,
        max_lag_m=lag * 2,
        vector_step_cells=_step(lattice, cell),
    )
    return PopulationZonation(
        id=pid,
        label=str(record["label"]),
        medium=str(record["medium"]),
        instrument=str(record["instrument"]),
        points=points,
        xs=xs,
        ys=ys,
        surfaces=surfaces,
        index=layer("proximity_index") if index_quantities else np.full((len(ys), len(xs)), np.nan),
        index_count=layer("index_quantities"),
        index_quantities=index_quantities,
        vectors=lattice,
        settings=settings,
        summary=record,
    )


def _axis(cells: np.ndarray, samples: np.ndarray, reach: float, cell: float) -> np.ndarray:
    """Cell centres on the grid's own lattice, covering its cells and every sample's reach."""

    samples = samples[np.isfinite(samples)]
    anchor = float(cells[0]) if len(cells) else float(np.floor(samples.min() / cell) * cell)
    low = min([*cells, *(samples - reach)]) if len(samples) else float(cells.min())
    high = max([*cells, *(samples + reach)]) if len(samples) else float(cells.max())
    first = anchor - np.ceil((anchor - low) / cell) * cell
    last = anchor + np.ceil((high - anchor) / cell) * cell
    return np.arange(first, last + cell / 2, cell)


def _step(lattice: pd.DataFrame, cell: float) -> int:
    """The arrows' spacing in cells, read from the lattice they stand on."""

    gaps = np.diff(np.unique(lattice.easting.to_numpy(float))) if len(lattice) else []
    gaps = [gap for gap in gaps if gap > 0]
    return max(1, round(min(gaps) / cell)) if gaps else 4


def _traces(frame) -> pd.DataFrame:
    """Each hole's plan path with its ``role`` (``historical`` or the current drilling's), which
    sets its colour; a run that recorded no role draws every hole as the current drilling's."""

    columns = ["hole_id", "role", "collar_easting", "collar_northing", "path"]
    if frame is None or not len(frame):
        return pd.DataFrame(columns=columns)
    frame = frame[frame.geometry.notna()].drop_duplicates("hole_id")
    return pd.DataFrame(
        {
            "hole_id": frame.hole_id.astype(str).to_numpy(),
            "role": (frame.role if "role" in frame else pd.Series("", index=frame.index))
            .fillna("")
            .astype(str)
            .to_numpy(),
            "collar_easting": frame.collar_easting.to_numpy(float),
            "collar_northing": frame.collar_northing.to_numpy(float),
            "path": [[list(point[:2]) for point in g.coords] for g in frame.geometry],
        }
    )


def _trench_lines(frame) -> pd.DataFrame:
    columns = ["trench_id", "start_easting", "start_northing", "end_easting", "end_northing"]
    if frame is None or not len(frame):
        return pd.DataFrame(columns=columns)
    return pd.DataFrame(frame[columns])


# ---- sheets ----------------------------------------------------------------------------------
def _figure(drawn):
    """The figure of a drawing the section only asks for where it has something to draw."""

    if drawn is None:
        raise ValueError("a zonation sheet was listed with nothing to draw")
    return drawn[0]


def zonation_layout(
    project: str,
    *,
    epsg: int,
    run: ZonationRun,
    boundary: Sequence[Any],
    areas: Sequence[tuple[str, Any]],
    shade: Callable[[Any], Any],
    geology: Sequence[Any] = (),
    credit: str | None = None,
) -> drawing.Layout:
    """The package's furniture around a zonation figure: its titles, and the package's map
    pages (``sheet_package.map_page``) on the hillshade with the declared geology's contacts,
    the licence and areas, or, for the small panels of a sheet, with small coordinates and a
    scale bar and the background's ``credit`` once on the sheet."""

    def page(part: str, title: str, frame) -> sheet_package.MapPage:
        frame = sheet_package.to_panel(frame, sheet_package.MAP_RECT)
        return sheet_package.map_page(
            project, title, frame, epsg=epsg, place=f"Zonation, {part}", relief=shade(frame),
            boundary=boundary, areas=areas, geology=geology, geology_fill=False,
        )  # fmt: skip

    return drawing.Layout(
        heading=lambda figure, part, title: map_sheets.titles(
            figure, project, title, place=f"Zonation, {part}"
        ),
        map_page=page,
        map_axes=lambda figure, rect, frame, labels: map_sheets.base_map(
            figure,
            rect,
            frame,
            epsg=epsg,
            relief=shade(frame),
            boundary=boundary,
            areas=areas,
            labels=False,
            furniture=True if labels else "panel",
            geology=geology,
            geology_fill=False,
        ),  # fmt: skip
        overlays={"traces": run.traces, "trench_lines": run.trench_lines},
        hole_sources=run.hole_sources,
        credit=credit,
    )


def _ratio_label(name: str) -> str:
    return name.replace("_", "/")


def support_words(counts: dict) -> list[str]:
    """What a surface leaves out, from the states of its samples (``zonation_sheets.
    state_counts``): a sample whose quantity has no value is not on the map, so the surface rests
    on detections and bounds alone, and may lean either way where those left out cluster."""

    left = int(counts.get("indeterminate", 0)) + int(counts.get("absent", 0))
    if not left:
        return []
    parts = []
    below = int(counts.get("below_detection", 0))
    if below:
        parts.append(f"{below} below detection with no recorded limit")
    if counts.get("indeterminate"):
        parts.append(f"{counts['indeterminate']} with both elements below detection")
    other = int(counts.get("absent", 0)) - below
    if other:
        parts.append(f"{other} not analysed for it")
    return [
        f"{left} {'sample gives' if left == 1 else 'samples give'} it no value "
        f"({', '.join(parts)}) and {'is' if left == 1 else 'are'} left out: the surface "
        "is drawn from the measured and bounded samples only, and may lean either way where "
        "those left out cluster."
    ]


def _surface_notes(population: PopulationZonation, surface: Surface, counts: dict) -> list[str]:
    quantity, facts = surface.quantity, surface.summary
    variogram = facts.get("variogram", {})
    check = facts.get("cross_validation", {})
    settings = population.settings
    measured = f"{quantity.label} of {population.label}: {counts['measured']} samples measured"
    if counts["lower"] or counts["upper"]:
        measured += (
            f", {counts['lower']} bounded below and {counts['upper']} bounded above (hollow "
            "triangles pointing the way the true value lies)"
        )
    notes = [measured + ".", *support_words(counts)]
    if surface.method == "normal_score":
        notes.append(
            f"Normal-score simple kriging on a {variogram.get('model', 'spherical')} variogram "
            f"with a nugget share of {variogram.get('nugget_share', float('nan')):.2f} and a range "
            f"of {drawing.range_text(variogram)}. Leave-one-out skill "
            f"{check.get('skill', float('nan')):.2f}: the share of a withheld sample's score "
            "variance the kriging explains, given a transform and variogram fitted on every "
            "sample; a diagnostic, not a validation of the map."
        )
        notes.append(
            "Map: the P50 of a sample at each cell. The kriging variance relative to the sill, "
            "0 where the samples fix the value and 1 at the sill, is on the next sheet."
        )
    else:
        notes.append(
            f"Indicator kriging of the probability above {quantity.level_ppm:g} ppm; leave-one-out "
            f"Brier score {check.get('brier', float('nan')):.3f} against "
            f"{check.get('brier_climatology', float('nan')):.3f} for the population's own share."
        )
    notes.append(
        f"Drawn within {settings.reach_m:,.0f} m of a sample, where the kriging explains at least "
        f"{100 * (1 - settings.informed_relative_variance):.0f}% of the spatial variance; the "
        "outline marks that reach."
    )
    if quantity.basis:
        notes.append(f"Reading: {quantity.basis}")
    return notes


def index_rule_notes(population) -> list[str]:
    """What the index map must say where the run that made it let two ratios sharing an
    element steer it together, as runs before 9 December 2026 did: the current rule
    (``zonation.proximity_index``) takes only the better mapped of them, so the sealed index is
    drawn with the rule it was made by, not presented as meeting the current one."""

    quantities = {
        surface.quantity.name: surface.quantity
        for surface in population.surfaces
        if surface.quantity.name in population.index_quantities
    }
    names = [name for name in population.index_quantities if name in quantities]
    notes = []
    for position, first in enumerate(names):
        for second in names[position + 1 :]:
            common = [e for e in quantities[first].elements if e in quantities[second].elements]
            if common:
                shared = ", ".join(common)
                notes.append(
                    f"{_ratio_label(first)} and {_ratio_label(second)} share {shared}: two ratios "
                    f"with an element in common are correlated through it, so this index counts "
                    f"{shared} twice. The run that made it took both; the current rule takes only "
                    "the better mapped of them, and a new run would draw a different index."
                )
    return notes


def _index_notes(population: PopulationZonation, highs: list[dict], cells: int) -> list[str]:
    """The index map's notes; ``cells``, on every how many cells its arrows stand
    (``zonation_sheets.drawn_vectors``)."""

    names = " and ".join(_ratio_label(name) for name in population.index_quantities)
    notes = [
        f"The index is the mean kriged normal score of {names}, each signed so that positive "
        "reads proximal by its declared direction.",
        *index_rule_notes(population),
        f"Arrows point up the index, {drawing.arrow_spacing_words(population, cells)}; "
        "numbered stars mark the peaks of the separate areas in its highest tenth, highest "
        "first.",
        *(
            f"High {high['rank']}: index {high['peak_value']:.2f} at {high['peak'][0]:,.0f} E "
            f"{high['peak'][1]:,.0f} N, {map_sheets.hectares(high['area_ha'])}."
            for high in highs
        ),
    ]
    for name, record in population.summary.get("vectors", {}).items():
        if record.get("azimuth_deg") is None:
            continue
        label = "The index" if name == "proximity_index" else _ratio_label(name)
        notes.append(
            f"{label} rises on average towards {record['azimuth_deg']:.0f} degrees, with a "
            f"consistency of {record['consistency']:.2f} (1 where every cell agrees)."
        )
    return notes


def _source_words(run: ZonationRun) -> str:
    labels = [item["label"] for item in run.hole_sources.values()]
    return " and ".join(labels) if labels else "the drilled sources"


def zonation_sheets(
    run: ZonationRun,
    furniture: drawing.Layout,
    *,
    project: str,
) -> list[sheet_package.Sheet]:
    """The section's sheets: a summary of its surfaces, highs and screened holes; each
    population's proximity index; each mapped quantity's P50 with its uncertainty; the hole
    medians in plan; each ratio down the holes; and the intrusion-affinity diagrams."""

    sheets = [sheet_package.Sheet("Zonation_Summary", lambda: _summary_sheet(run, project))]
    for population in run.indexed():
        sheets.append(
            sheet_package.Sheet(
                f"Zonation_{sheet_package.safe_name(population.id, 'population')}_Index",
                lambda p=population: _figure(
                    drawing.index_figure(
                        furniture,
                        population=p,
                        notes=lambda facts, p=p: _index_notes(
                            p, facts["highs"], facts["arrow_cells"]
                        ),
                    )
                ),
            )  # fmt: skip
        )
    for population, surface in run.mapped:
        name = (
            f"Zonation_{sheet_package.safe_name(population.id, 'population')}_"
            f"{surface.quantity.name}"
        )
        sheets.append(
            sheet_package.Sheet(
                name,
                lambda p=population, s=surface: _figure(
                    drawing.quantity_figure(
                        furniture,
                        population=p,
                        surface=s,
                        notes=lambda facts, p=p, s=s: _surface_notes(p, s, facts["counts"]),
                    )
                ),
            )  # fmt: skip
        )
        if surface.method == "normal_score":
            sheets.append(
                sheet_package.Sheet(
                    f"{name}_Variance",
                    lambda p=population, s=surface: _figure(
                        drawing.uncertainty_figure(
                            furniture,
                            population=p,
                            surface=s,
                            notes=lambda facts, s=s: drawing.variance_notes(s),
                        )
                    ),
                )  # fmt: skip
            )
    medians = drawing.hole_medians(run.quantities, run.hole_summary, run.traces, run.populations)
    if medians is not None:
        sheets.append(
            sheet_package.Sheet(
                "Zonation_Hole_Medians",
                lambda: _figure(
                    drawing.hole_median_figure(
                        furniture,
                        medians=medians,
                        populations=run.populations,
                        notes=lambda facts: _median_notes(run, facts["outside"]),
                    )
                ),
            )  # fmt: skip
        )
    for quantity in run.quantities:
        state = f"{quantity.name}_state"
        if quantity.kind != "ratio" or state not in run.drilled:
            continue
        if not run.drilled[state].eq("measured").any():
            continue
        sheets.append(
            sheet_package.Sheet(
                f"Zonation_Downhole_{quantity.name}",
                lambda q=quantity: _figure(
                    drawing.downhole_figure(
                        furniture,
                        quantity=q,
                        drilled=run.drilled,
                        notes=lambda facts, q=q: _downhole_notes(q, facts["counts"]),
                    )
                ),
            )  # fmt: skip
        )
    affinity = run.summary.get("affinity")
    if affinity and len(run.affinity):
        sheets.append(
            sheet_package.Sheet(
                "Zonation_Intrusion_Affinity",
                lambda: _figure(
                    drawing.affinity_figure(
                        furniture,
                        table=run.affinity,
                        summary=affinity,
                        notes=lambda facts: _affinity_notes(affinity),
                    )
                ),
            )  # fmt: skip
        )
    return sheets


def _median_notes(run: ZonationRun, outside: list[str]) -> list[str]:
    notes = [
        "Each hole's median of its measured intervals, at its collar: circles for laboratory "
        "analyses (historical holes labelled by their register number), squares for core pXRF. "
        "Each panel has its own logarithmic colour scale.",
        f"Sources: {_source_words(run)}.",
        "Outlines: the mapped soil surfaces. Lines: hole traces and trenches.",
    ]
    if outside:
        notes.append(
            "Holes beyond the mapped soil areas, on the downhole sheets: "
            + ", ".join(outside)
            + "."
        )
    return notes


def _downhole_notes(quantity: Quantity, counts: list[str]) -> list[str]:
    return [
        "Holes ordered west to east; each interval at the elevation of its midpoint on the hole's "
        "nominal path. Laboratory analyses stand left of a hole, core pXRF right of it, on one "
        "logarithmic colour scale.",
        *counts,
        *([f"Reading: {quantity.basis}"] if quantity.basis else []),
    ]


def _affinity_notes(affinity: dict) -> list[str]:
    levels = ", ".join(
        f"{_ratio_label(name)} {record['side']} {record['level']:g} for {record['points_to']}"
        for name, record in affinity["as_read"]["ratios"].items()
    )

    def counts(classes: dict) -> str:
        return ", ".join(f"{str(k).replace('_', ' ')} {v:,}" for k, v in classes.items())

    screened = counts(affinity["intervals_by_class"])
    others = counts(affinity.get("core_pxrf_not_screened", {}))
    return [
        f"As read: {affinity['as_read']['verdict']}.",
        f"After the one-point reference-material correction: {affinity['corrected']['verdict']}.",
        "Per hole, as read (after the correction): "
        + "; ".join(drawing.affinity_by_hole(affinity))
        + ".",
        f"A measured ratio on its declared side votes for its affinity: {levels} (dashed lines).",
        f"Screened intervals by log class: {screened}."
        + (f" Other core pXRF intervals by log class: {others}." if others else ""),
    ]


def _summary_sheet(run: ZonationRun, project: str):
    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, project, f"run {run.run_id}", place="Zonation")
    surfaces = _surface_rows(run)
    rows = [("Population", "Quantity", "Mapped as", "Measured", "Bounds", "Nugget share",
             "Range (m)", "Skill", "Blocked skill", "In the index")]  # fmt: skip
    rows += [
        (
            row["population"],
            _ratio_label(row["quantity"]),
            row["method"],
            f"{int(row['measured']):,}",
            f"{int(row['bounds']):,}",
            _number(row["nugget_share"], 2),
            ("≥ " if row["range_open"] else "") + _number(row["range_m"], 0),
            _number(row["skill"], 2),
            _number(row["blocked_skill"], 2),
            "yes" if row["in_index"] else map_sheets.MISSING,
        )  # fmt: skip
        for row in surfaces.to_dict("records")
    ]
    widths = (0.19, 0.08, 0.16, 0.065, 0.055, 0.075, 0.07, 0.05, 0.07, 0.065)
    bottom = sheet_tables.table(figure, rows, x=0.04, y=0.86, widths=widths, size=7.0)
    highs = _high_rows(run)
    if len(highs):
        high_rows = [("Proximity index", "High", "Peak E", "Peak N", "Index", "Area (ha)")]
        high_rows += [
            (row["population"], str(row["rank"]), f"{row['easting']:,.0f}",
             f"{row['northing']:,.0f}", f"{row['peak_value']:.2f}",
             map_sheets.hectares(row["area_ha"]).removesuffix(" ha"))
            for row in highs.to_dict("records")
        ]  # fmt: skip
        bottom = sheet_tables.table(
            figure, high_rows, x=0.04, y=bottom - 0.03, widths=(0.2, 0.05, 0.09, 0.1, 0.06, 0.07),
            size=7.0,
        )  # fmt: skip
    holes = _affinity_rows(run)
    if len(holes):
        names = [c.removeprefix("median_") for c in holes.columns if c.startswith("median_")]
        hole_rows = [("Intrusion affinity", "Intervals", "Cu-Mo", "Sn-W", "Mixed", "Neither",
                      "Cu-Mo corrected", *(f"{_ratio_label(n)} median" for n in names))]  # fmt: skip
        hole_rows += [
            (row["hole_id"], str(row["intervals"]), str(row["as_read_Cu-Mo"]),
             str(row["as_read_Sn-W"]), str(row["as_read_mixed"]), str(row["as_read_neither"]),
             str(row["corrected_Cu-Mo"]), *(_number(row[f"median_{n}"], 2) for n in names))
            for row in holes.to_dict("records")
        ]  # fmt: skip
        bottom = sheet_tables.table(
            figure, hole_rows, x=0.04, y=bottom - 0.03,
            widths=(0.2, 0.07, 0.06, 0.06, 0.06, 0.06, 0.1, *([0.09] * len(names))), size=7.0,
        )  # fmt: skip
    notes = [
        drill_words(run.summary.get("drill") or {}),
        "Skill is the share of a withheld sample's score variance the kriging explains with "
        "every other sample kept; blocked skill the same with every sample of its block, as wide "
        "as the range, left out (Roberts et al. 2017). Both are diagnostics given the surface's "
        "own fit, its transform and variogram fitted on every sample, the withheld ones "
        "included, so neither validates the map on new ground. A range marked ≥ reaches the longest lag read, so it is a lower limit. "
        "A population's proximity index averages its signed quantities whose "
        + (
            "held-out skill (the surfaces table's held_out_skill: each block as wide as the "
            "range held out, the transform and variogram fitted on the other blocks alone, "
            "scored where that map would draw) "
            if _held_out_gate(run)
            else "skill "
        )
        + "reaches the run's declared minimum, the best mapped first and no two sharing an "
        "element, where it has enough of them.",
    ]
    if len(holes):
        notes.append(
            "Intrusion affinity counts each screened hole's intervals by class as read, and its "
            "Cu-Mo intervals after the one-point reference-material correction."
        )
    map_sheets.wrapped(figure, notes, x=0.04, y=bottom - 0.03, width=210, bottom=0.06, size=7.0)
    return figure


def _held_out_gate(run: ZonationRun) -> bool:
    """Whether the run admitted surfaces to its proximity indices by their held-out skill
    (``zonation.SKILL_GATES``); a run that names no gate used the leave-one-out skill."""

    return any(
        (population.summary.get("proximity_index") or {}).get("gate") == "spatial_folds"
        for population in run.populations
    )


def _number(value, digits: int) -> str:
    try:
        number = float(value)
    except TypeError, ValueError:
        return map_sheets.MISSING
    return map_sheets.MISSING if not np.isfinite(number) else f"{number:,.{digits}f}"


# ---- tables, layers and grids ----------------------------------------------------------------
def _surface_rows(run: ZonationRun) -> pd.DataFrame:
    """Every mapped surface with its variogram and skill. ``in_index`` is true for a quantity
    that steers a mapped index: a population with too few qualifying quantities lists its
    one contributor but has no index."""

    indexed = {population.id for population in run.indexed()}
    rows = []
    for population, surface in run.mapped:
        facts = surface.summary
        states = facts.get("samples_by_state") or {}
        rows.append(
            {
                "population": population.label,
                "quantity": surface.quantity.name,
                "method": str(facts.get("method", surface.method)).replace(
                    "normal-score simple kriging", "normal-score kriging"
                ),
                "measured": int(states.get("measured", 0)),
                "bounds": int(states.get("lower", 0)) + int(states.get("upper", 0)),
                "nugget_share": facts.get("variogram", {}).get("nugget_share"),
                "range_m": facts.get("variogram", {}).get("range_m"),
                "range_open": bool(facts.get("variogram", {}).get("range_reaches_longest_lag")),
                "skill": facts.get("cross_validation", {}).get("skill"),
                "blocked_skill": (facts.get("blocked_cross_validation") or {}).get("skill"),
                **(
                    {"held_out_skill": facts["spatial_fold_validation"].get("skill")}
                    if "spatial_fold_validation" in facts
                    else {}
                ),
                "in_index": population.id in indexed
                and surface.quantity.name in population.index_quantities,
                "informed_cells": facts.get("informed_cells"),
                "reach_m": population.settings.reach_m,
            }
        )
    return pd.DataFrame(rows)


def _high_rows(run: ZonationRun) -> pd.DataFrame:
    rows = []
    for population in run.indexed():
        index = population.summary.get("vectors", {}).get("proximity_index", {})
        for high in index.get("highs", []):
            rows.append(
                {
                    "population": population.label,
                    "population_id": population.id,
                    "rank": int(high["rank"]),
                    "easting": float(high["peak"][0]),
                    "northing": float(high["peak"][1]),
                    "peak_value": float(high["peak_value"]),
                    "area_ha": float(high["area_ha"]),
                }
            )
    return pd.DataFrame(rows)


def _direction_rows(run: ZonationRun) -> pd.DataFrame:
    rows = [
        {
            "population": population.label,
            "quantity": name,
            "azimuth_deg": record.get("azimuth_deg"),
            "consistency": record.get("consistency"),
        }
        for population in run.populations
        for name, record in population.summary.get("vectors", {}).items()
        if record.get("azimuth_deg") is not None
    ]
    return pd.DataFrame(rows)


def _affinity_rows(run: ZonationRun) -> pd.DataFrame:
    affinity = run.summary.get("affinity") or {}
    rows = []
    for hole, record in (affinity.get("by_hole") or {}).items():
        row: dict[str, Any] = {
            "hole_id": hole,
            "intervals": record["intervals"],
            "from_m": record["from_m"],
            "to_m": record["to_m"],
        }
        row |= {f"as_read_{k}": v for k, v in record["as_read"].items()}
        row |= {f"corrected_{k}": v for k, v in record["corrected"].items()}
        row |= {f"median_{k}": v for k, v in record["median_ratios"].items()}
        rows.append(row)
    return pd.DataFrame(rows)


def zonation_tables(run: ZonationRun) -> list[package_outputs.Table]:
    """The numbers behind the section's sheets."""

    return [
        package_outputs.Table("zonation_surfaces", _surface_rows(run)),
        package_outputs.Table("zonation_index_highs", _high_rows(run)),
        package_outputs.Table("zonation_directions", _direction_rows(run)),
        package_outputs.Table("zonation_hole_medians", run.hole_summary),
        package_outputs.Table("zonation_affinity_by_hole", _affinity_rows(run)),
        package_outputs.Table("zonation_affinity", run.affinity),
    ]


def _write_grid(
    folder: Path, name: str, values: np.ndarray, population, epsg: int, *, title: str, unit: str
) -> str:
    """``values`` of ``population``'s grid (south row first) as ``rasters/<name>.tif``, an
    unmapped cell as no data; returns its path relative to ``folder``."""

    from rasterio.transform import from_origin

    from mining_pipeline.core.spatial import raster_writers

    cell = population.settings.cell_m
    path = Path(folder) / "rasters" / f"{sheet_package.safe_name(name, 'grid')}.tif"
    west = float(population.xs[0]) - cell / 2
    north = float(population.ys[-1]) + cell / 2
    raster_writers.write_index_raster(
        np.flipud(np.asarray(values, dtype=float)),
        {"crs": f"EPSG:{epsg}", "transform": from_origin(west, north, cell, cell)},
        path,
        unit=unit,
        description=title,
    )
    return f"rasters/{path.name}"


def zonation_rasters(run: ZonationRun, folder: Path) -> list[package_outputs.Raster]:
    """Each mapped quantity's P50 (or probability) and relative kriging variance, and each
    proximity index, written as ``rasters/zonation_*.tif`` on the colours of its sheet."""

    from mining_pipeline.products.qgis_project import style_from_scale

    epsg = int(run.summary["epsg"])
    rasters = []
    for population in run.indexed():
        file = _write_grid(
            folder, f"zonation_{population.id}_proximity_index", population.index, population,
            epsg, title=f"{population.label}: proximity index", unit="score",
        )  # fmt: skip
        rasters.append(
            package_outputs.Raster(
                file,
                f"{population.label}: proximity index",
                GROUP,
                style_from_scale(drawing.index_scale(population)),
            )  # fmt: skip
        )
    for population, surface in run.mapped:
        quantity = surface.quantity
        if surface.method == "normal_score":
            main, scale, words = (
                "p50",
                drawing.value_scale(quantity, surface, population.points),
                "P50",
            )
        else:
            main = "probability"
            scale = color_ramps.resolve_scale(
                drawing.layer_style(quantity, "probability"), surface.layers["probability"]
            )
            words = f"P(> {quantity.level_ppm:g} ppm)"
        for layer, layer_scale, label, unit in (
            (main, scale, words, quantity.unit if main == "p50" else "probability"),
            ("relative_variance", drawing.uncertainty_scale(quantity, surface),
             "relative kriging variance", "fraction of sill"),
        ):  # fmt: skip
            title = f"{population.label}: {quantity.label} {label}"
            file = _write_grid(
                folder, f"zonation_{population.id}_{quantity.name}_{layer}",
                surface.layers[layer], population, epsg, title=title, unit=unit,
            )  # fmt: skip
            rasters.append(
                package_outputs.Raster(file, title, GROUP, style_from_scale(layer_scale))
            )
    return rasters


def zonation_layers(
    run: ZonationRun, epsg: int
) -> tuple[list[package_outputs.Layer], list[package_outputs.View]]:
    """The vectors the section's sheets draw, each with the style of its sheet: each mapped
    quantity's samples, each index's arrows and highs, the hole medians, the hole traces, the
    trench lines and the affinity points."""

    import geopandas as gpd
    from shapely.geometry import LineString

    from mining_pipeline.products import qgis_project

    crs = f"EPSG:{epsg}"
    layers: list[package_outputs.Layer] = []
    views: list[package_outputs.View] = []
    for population in run.populations:
        shown = [s for p, s in run.mapped if p is population]
        if not shown:
            continue
        table = f"zonation_samples_{sheet_package.safe_name(population.id, 'population')}"
        points = population.points
        columns = {
            "sample_id": points.sample_id.astype(str),
            "easting": points.easting,
            "northing": points.northing,
        }
        for surface in shown:
            name = surface.quantity.name
            state = points[f"{name}_state"]
            columns[f"{name}_value"] = points[f"{name}_value"]
            columns[f"{name}_state"] = state
            # Only measured values are coloured; a bound is drawn as a triangle on the sheet.
            columns[f"{name}_measured"] = points[f"{name}_value"].where(state.eq("measured"))
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            pd.DataFrame(columns),
            geometry=gpd.points_from_xy(points.easting, points.northing),
            crs=crs,
        )
        for surface in shown:
            name = surface.quantity.name
            style = package_outputs.scale_qml(
                f"{name}_measured", drawing.value_scale(surface.quantity, surface, points),
                frame[f"{name}_measured"],
            )  # fmt: skip
            views.append(
                package_outputs.View(
                    table=table,
                    title=f"{population.label}: {surface.quantity.label} samples",
                    group=GROUP,
                    style=style,
                )  # fmt: skip
            )
        layers.append(
            package_outputs.Layer(
                name=table,
                frame=frame,
                title=f"{population.label}: zonation samples",
                group=GROUP,
                visible=False,
            )  # fmt: skip
        )
    for population in run.indexed():
        key = sheet_package.safe_name(population.id, "population")
        vectors = population.vectors
        if len(vectors):
            length = population.settings.cell_m * population.settings.vector_step_cells * 0.8
            frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                vectors.reset_index(drop=True),
                geometry=[
                    LineString([(x, y), (x + dx * length, y + dy * length)])
                    for x, y, dx, dy in vectors[["easting", "northing", "dx", "dy"]].to_numpy(float)
                ],
                crs=crs,
            )
            layers.append(
                package_outputs.Layer(
                    name=f"zonation_vectors_{key}",
                    frame=frame,
                    title=f"{population.label}: proximity index arrows",
                    group=GROUP,
                    style=qgis_project.single_symbol_qml(
                        qgis_project.line_symbol("0,0,0,255", 0.3), geometry_type=1
                    ),
                    visible=False,
                )  # fmt: skip
            )
        highs = _high_rows(run)
        highs = highs[highs.population_id == population.id] if len(highs) else highs
        if len(highs):
            frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
                highs.drop(columns="population_id").reset_index(drop=True),
                geometry=gpd.points_from_xy(highs.easting, highs.northing), crs=crs,
            )  # fmt: skip
            symbol = qgis_project.point_symbol("255,255,255,255", 3.2)
            symbol[1]["name"] = "star"
            layers.append(
                package_outputs.Layer(
                    name=f"zonation_highs_{key}",
                    frame=frame,
                    title=f"{population.label}: proximity index highs",
                    group=GROUP,
                    style=qgis_project.single_symbol_qml(symbol, geometry_type=0),
                    visible=False,
                    label="rank",
                    tip="High [% rank %]: index [% round(peak_value, 2) %], "
                    "[% if(area_ha >= 0.5, round(area_ha), round(area_ha, 2)) %] ha",
                )  # fmt: skip
            )
    layers += _drill_layers(run, crs)
    return layers, views


def _drill_layers(run: ZonationRun, crs: str) -> list[package_outputs.Layer]:
    import geopandas as gpd
    from shapely.geometry import LineString

    from mining_pipeline.products import qgis_project

    layers = []
    medians = drawing.hole_medians(run.quantities, run.hole_summary, run.traces, run.populations)
    if medians is not None:
        table = medians.table.drop(columns=["collar_easting", "collar_northing"], errors="ignore")
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            table.rename(columns={"collar_easting_trace": "collar_easting",
                                  "collar_northing_trace": "collar_northing"}),
            geometry=gpd.points_from_xy(table.collar_easting_trace, table.collar_northing_trace),
            crs=crs,
        )  # fmt: skip
        first = medians.quantities[0]
        layers.append(
            package_outputs.Layer(
                name="zonation_hole_medians",
                frame=frame,
                title="Hole medians",
                group=GROUP,
                style=package_outputs.scale_qml(
                    f"{first.name}_median",
                    medians.scales[first.name],
                    frame[f"{first.name}_median"],
                    size_mm=2.4,
                ),
                visible=False,
                label="hole_id",
                tip="[% hole_id %], [% source %]: [% intervals %] intervals",
            )  # fmt: skip
        )
    if len(run.traces):
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            run.traces.drop(columns="path"),
            geometry=[LineString(path) if len(path) > 1 else None for path in run.traces.path],
            crs=crs,
        )
        layers.append(
            package_outputs.Layer(
                name="zonation_hole_traces",
                frame=frame[frame.geometry.notna()],
                title="Hole traces",
                group=GROUP,
                style=campaign_qml(
                    "role", lambda colour: qgis_project.line_symbol(colour, 0.35), geometry_type=1
                ),
                visible=False,
                label="hole_id",
            )  # fmt: skip
        )
    if len(run.trench_lines):
        lines = run.trench_lines
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            lines,
            geometry=[
                LineString([(a, b), (c, d)])
                for a, b, c, d in lines[
                    ["start_easting", "start_northing", "end_easting", "end_northing"]
                ].to_numpy(float)
            ],
            crs=crs,
        )
        layers.append(
            package_outputs.Layer(
                name="zonation_trench_lines",
                frame=frame,
                title="Trenches",
                group=GROUP,
                style=qgis_project.single_symbol_qml(
                    qgis_project.line_symbol(
                        qgis_project.qgis_rgba(color_ramps.TRENCH_COLOUR), 0.9
                    ),
                    geometry_type=1,
                ),
                visible=False,
                label="trench_id",
            )  # fmt: skip
        )
    affinity = run.affinity
    if len(affinity):
        located = affinity[np.isfinite(affinity.easting) & np.isfinite(affinity.northing)]
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            located.reset_index(drop=True),
            geometry=gpd.points_from_xy(located.easting, located.northing), crs=crs,
        )  # fmt: skip
        categories = [
            (name, name, qgis_project.point_symbol(qgis_project.qgis_rgba(colour), 2.0))
            for name, colour in drawing.AFFINITY_COLOURS.items()
        ]
        layers.append(
            package_outputs.Layer(
                name="zonation_affinity",
                frame=frame,
                title="Intrusion affinity (as read)",
                group=GROUP,
                style=qgis_project.categorized_qml("as_read_affinity", categories, geometry_type=0),
                visible=False,
                tip="[% hole_id %] [% from_m %]-[% to_m %] m: [% as_read_affinity %]",
            )  # fmt: skip
        )
    return layers


def methods(run: ZonationRun) -> tuple[str, ...]:
    """What the section draws, for the package's Methods sheet."""

    return (
        f"Zonation (run {run.run_id}): the declared metal ratios and elements of each soil pXRF "
        "population as the run mapped them, each drawn as the P50 of a sample at each cell from "
        "normal-score simple kriging within the samples' reach, with the kriging variance "
        "relative to the sill beside it.",
        "Proximity index: the mean of the kriged normal scores of the ratios with a declared "
        "proximal side, each signed so that positive reads proximal; arrows point up the index "
        "and numbered stars mark the peaks of its highest tenth.",
        *(
            (
                f"Drill holes: every analysed interval down the holes at its elevation, and each "
                f"hole's median at its collar, from {_source_words(run)}.",
            )
            if len(run.drilled)
            else ()
        ),
        *(
            (
                "Intrusion affinity: logged intrusive core pXRF classed Cu-Mo or Sn-W by K/Rb, "
                "Rb/Sr and Sr/Y against their declared levels, as read and after the one-point "
                "reference-material correction.",
            )
            if len(run.affinity)
            else ()
        ),
        "Drawn between cell centres: a surface is kriged on cells a quarter of the station "
        "spacing, finer than the samples resolve, so each map is drawn as an image interpolated "
        "bilinearly between its cell centres (a P50 in log10), never into an unmapped cell, "
        "without contours. A display only: the rasters keep the cells, the values every number "
        "is read from.",
        "The zonation's grids lie in rasters/ and its "
        + (
            "samples, arrows, highs, hole medians, hole traces and affinity points"
            if len(run.drilled)
            else "samples, arrows and highs"
        )
        + " in the GeoPackage, all in the QGIS group Zonation on the colours of the sheets.",
    )


def drill_words(drill: dict[str, Any]) -> str:
    """What a zonation run read down the holes (its summary's ``drill``), as the zonation
    summary sheet says it: the holes and the intervals of each source, or that it read none,
    where "Drill holes: 0, with ." stood (documents audit of 5 December 2026)."""

    holes = int(drill.get("holes") or 0)
    if not holes:
        return "No drill hole was read."
    intervals = ", ".join(
        f"{count:,} intervals of {label}"
        for label, count in (drill.get("intervals_by_source") or {}).items()
    )
    return f"Drill holes: {holes:,}" + (f", with {intervals}." if intervals else ".")


def zonation_sheets_note() -> str:
    """What the facts say of the maps drawn between their cell centres."""

    return (
        "Drawn between cell centres: every zonation map an image interpolated bilinearly between "
        "its cell centres, without contours; a display only, the cells are the values."
    )


def zonation_facts(run: ZonationRun) -> dict[str, Any]:
    """The section's own values for the package's facts."""

    return {
        "run": run.run_id,
        "surfaces": {
            population.id: [s.quantity.name for p, s in run.mapped if p is population]
            for population in run.populations
        },
        "indexed": [population.id for population in run.indexed()],
        "between_centres": {
            "rule": between_centres.display_standard().interpolation,
            "note": zonation_sheets_note(),
        },
        "holes": int(run.drilled.hole_id.nunique()) if len(run.drilled) else 0,
        "affinity_holes": sorted((run.summary.get("affinity") or {}).get("by_hole") or {}),
    }
