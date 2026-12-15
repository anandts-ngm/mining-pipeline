"""A trench package from a finished drill calculation: the trenches it designed, apart from its
holes, as one PDF with a PNG of every page and the standard outputs of every package beside them.

The drill calculation designs trenches beside its holes (``engine/workflows/drill_trenches``).
Its drill package (``products.drill_package``) draws the holes and names this package in one
line; this package draws the trenches. Pages, in order: a summary of the trench programme (each
programme trench's rank, where it runs and how it is dug, then in plain words why it is there,
what it tests, what it would be worth and what it costs; then the programme's totals), the trench
table, the bodies the deposit-body trenches cross, the plan of the trenches over the evidence
(the drill package's plan, with its background, colours and key), the structure sheet where the
package was given the runs it reads, then for every programme trench its strip log
(``products.trench_strip_log``), its plan at a working scale and its sampling and logging sheet
(``products.trench_field_pages``), and the Methods and Sources sheets, where the calculation's
measures and conventions are stated. A run that designed no trench is drawn as a short package:
its summary, a page saying why no trench was designed
(``core.drilling.package_trenches.why_no_trench``) and the closing sheets.
"""

from __future__ import annotations

import math
import textwrap
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.values import finite_float
from mining_pipeline.core.drilling import trench_strip
from mining_pipeline.core.drilling.field_ids import FIELD_ID, with_field_ids
from mining_pipeline.core.drilling.information import INFORMATION_MEANING, information_words
from mining_pipeline.core.drilling.package_scene import PackageScene
from mining_pipeline.core.drilling.package_tiers import expected_target, unsited_note
from mining_pipeline.core.drilling.package_trenches import trench_view, why_no_trench
from mining_pipeline.core.drilling.trench_settings import PROTECTIVE_DEPTH_M
from mining_pipeline.core.drilling.trench_words import along_strike_words, purpose
from mining_pipeline.core.interpretation.body_dimensions import dimension_words
from mining_pipeline.products import (
    color_ramps,
    drill_package_bodies,
    drill_package_outputs,
    drill_package_trenches,
    package_outputs,
    proposed_trenches,
    sheet_package,
    trench_field_pages,
)
from mining_pipeline.products.drill_package import run_lines, volume_lines
from mining_pipeline.products.drill_package_plan import plan_figure
from mining_pipeline.products.drill_package_sections import PackageDrawing, prepare_drawing
from mining_pipeline.products.package_pages import table_pages, text_page, text_pages
from mining_pipeline.products.trench_strip_log import strip_log_figure
from mining_pipeline.strict_json import write_json

__all__ = [
    "FieldReading",
    "methods",
    "read_field",
    "settings_words",
    "summary_lines",
    "write_trench_package",
]


def _wrap(text: str, indent: str = "  ") -> list[str]:
    return textwrap.wrap(text, 150, initial_indent=indent, subsequent_indent=indent + "  ")


class FieldReading:
    """What the trench pages read beside the scene: the grounds' columns, the geological map,
    the mapped traces, each programme trench's strip log, the points along it and what its
    logging should look for, by trench name."""

    def __init__(self, context, logs, points, models):
        self.context: trench_field_pages.FieldContext = context
        self.logs: dict[str, trench_strip.StripLog] = logs
        self.points: dict[str, pd.DataFrame] = points
        self.models: dict[str, list[dict[str, Any]]] = models


def read_field(S: PackageScene) -> FieldReading:
    """Read every programme trench of the trench view ``S`` along its chainage
    (``core.drilling.trench_strip``)."""

    traces = trench_strip.declared_traces(S)
    grounds = trench_strip.read_grounds(S, traces)
    programme = [t for t in S.trench_designs if t["programme"]]
    geology = None
    if programme:
        xy = np.asarray([c for t in programme for c in t["line"].coords])
        margin = 1000.0
        geology = trench_strip.surface_geology(
            S,
            (xy[:, 0].min() - margin, xy[:, 1].min() - margin,
             xy[:, 0].max() + margin, xy[:, 1].max() + margin),
        )  # fmt: skip
    logs = trench_strip.read_strip_logs(S, grounds, geology=geology, traces=traces)
    points = {name: trench_strip.chainage_points(S, log) for name, log in logs.items()}
    models = {t["name"]: trench_strip.look_for(S, t) for t in programme}
    context = trench_field_pages.FieldContext(grounds, geology, traces)
    return FieldReading(context, logs, points, models)


def write_trench_package(
    S: PackageScene,
    out: Path,
    *,
    provenance: tuple[Any, Any] = ((), ()),
    background=None,
) -> dict[str, Any]:
    """Draw the trench package of a loaded scene into ``out/package``; returns its facts.

    ``S`` is the scene as loaded (``package_scene.load_scene``); the package draws its trench
    view (``package_trenches.trench_view``). ``provenance`` is the package's lineage, its run
    records and source files (``package_layers.package_lineage``), for its Sources sheets and
    sources list. ``background``, a ``satellite_background.Background``, lies faded under the
    plans.
    """

    folder = Path(out) / package_outputs.FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    holes = [d["name"] for d in S.designs if d["programme"]]
    # A near-miss or best exploration hole is named with its tier wherever it is named.
    tiers = {d["name"]: d["tier"] for d in S.designs if d["programme"]}
    S = trench_view(S)
    D = prepare_drawing(S)
    D.background = background
    field = read_field(S)
    stem = S.stem
    package_stem = drill_package_trenches.trench_package_name(S)
    why = why_no_trench(S)
    variant = f", {S.variant_label}" if S.variant else ""
    what = "trench package, no trench designed" if why else "trench design package"
    title = f"{S.title}: {what} (run {S.run_id}{variant})"
    pages = [
        (fig, f"{stem}_Trench_Summary_{i + 1}.png")
        for i, fig in enumerate(text_pages(title, summary_lines(S, why, holes, tiers, field.logs)))
    ]
    makers: list[tuple[Callable[[], Any], str]] = []
    if why is not None:
        lines = [*_wrap(why["statement"], ""), ""]
        for reason in why["reasons"]:
            lines += [*_wrap(f"- {reason}", ""), ""]
        pages.append(
            (
                text_page(f"{S.title}: why no trench was designed", lines, 9.0),
                f"{stem}_No_Trench.png",
            )
        )
    else:
        heading, columns, rows, subtitle = drill_package_trenches.trench_table(S, stem)
        figures = table_pages(heading, columns, rows, size=6.0, subtitle=subtitle)
        pages += [
            (fig, f"{stem}_Trench_Table" + (f"_{i + 1}" if len(figures) > 1 else "") + ".png")
            for i, fig in enumerate(figures)
        ]
        bodies = drill_package_bodies.trench_bodies_page(S, drill_package_bodies.trench_bodies(S))
        if bodies is not None:
            heading, columns, rows, subtitle = bodies
            figures = table_pages(heading, columns, rows, size=6.0, subtitle=subtitle)
            pages += [
                (
                    fig,
                    f"{stem}_Trench_Deposit_Bodies"
                    + (f"_{i + 1}" if len(figures) > 1 else "")
                    + ".png",
                )
                for i, fig in enumerate(figures)
            ]
        makers.append((lambda: plan_figure(D), f"{stem}_Trench_Plan.png"))
        if S.structure is not None:
            from mining_pipeline.products.drill_package_structure import structure_figure

            makers.append((lambda: structure_figure(D), f"{stem}_Trench_Structure.png"))
        for t in S.trench_designs:
            if t["programme"]:
                makers += _trench_pages(D, t, field, stem)
    statements = methods(D, why, field)
    sheets = [sheet_package.Sheet(name, lambda fig=fig: fig) for fig, name in pages]
    sheets += [sheet_package.Sheet(name, maker) for maker, name in makers]
    sheets += drill_package_outputs.closing_sheets(D, provenance, package_stem, statements)
    pdf_path = folder / f"{package_stem}.pdf"
    records = sheet_package.write_sheets(
        sheets,
        folder,
        pdf_path,
        file_name=lambda index, sheet: (
            sheet.name if sheet.name.endswith(".png") else f"{stem}_Trench_{sheet.name}.png"
        ),
        dpi=S.settings.dpi,
    )
    gpkg_layers = drill_package_outputs.write_outputs(
        D, folder, package_stem, table=pd.DataFrame(), survey=pd.DataFrame(),
        tables={**drill_package_trenches.trench_tables(S), **field_tables(S, field)},
        files=provenance[1], title="trench designs", extra_layers=field_layers(S, field),
    )  # fmt: skip
    facts = package_facts(
        D,
        pdf_path,
        [record["file"] for record in records],
        gpkg_layers,
        statements=statements,
        why=why,
        holes=holes,
        field=field,
    )
    if background is not None:
        facts["background"] = background.record()
    write_json(folder / f"{package_stem}_Facts.json", facts)
    package_outputs.write_index(folder, package_stem, project=S.title, package="trench design")
    return facts


def _trench_pages(
    D: PackageDrawing, t: dict, field: FieldReading, stem: str
) -> list[tuple[Callable[[], Any], str]]:
    """A programme trench's strip log, plan and sampling and logging sheet, as page makers."""

    S = D.scene
    log = field.logs[t["name"]]
    summary = trench_field_pages.plain_summary(S, t, log)
    makers: list[tuple[Callable[[], Any], str]] = [
        (lambda: strip_log_figure(D, t, log, summary), f"{stem}_Trench_{t['name']}.png"),
        (
            lambda: trench_field_pages.trench_plan_figure(D, t, log, field.context),
            f"{stem}_Trench_{t['name']}_Plan.png",
        ),
    ]
    lines = trench_field_pages.sheet_lines(
        S, t, log, field.models[t["name"]], field.points[t["name"]], stem
    )
    title = f"{S.title}: trench {t['shown']}{S.of_run}, sampling and logging sheet"
    figures = text_pages(title, lines, per_page=56, size=7.4)
    makers += [
        (
            lambda fig=fig: fig,
            f"{stem}_Trench_{t['name']}_Sheet" + (f"_{k + 1}" if k else "") + ".png",
        )
        for k, fig in enumerate(figures)
    ]
    return makers


# ---- the tables and layers of the field pages --------------------------------------------------
#: The columns of the channel sample table a field crew logs each sample in, left blank.
LOG_COLUMNS = ("rock", "alteration", "minerals", "structures", "notes")


def field_tables(S: PackageScene, field: FieldReading) -> dict[str, tuple[pd.DataFrame, str]]:
    """The tables behind the trench pages: every channel sample with columns to log it, the
    points along each trench, each strip log sample by sample and what each trench's logging
    should look for; none where no trench is drawn."""

    if not field.logs:
        return {}
    samples = pd.concat(
        [log.samples.assign(trench=name) for name, log in field.logs.items()], ignore_index=True
    )
    samples = samples[["trench", *[c for c in samples.columns if c != "trench"]]]
    samples = samples.assign(**dict.fromkeys(LOG_COLUMNS, ""))
    points = pd.concat(field.points.values(), ignore_index=True)
    strips = pd.concat([_strip_rows(log) for log in field.logs.values()], ignore_index=True)
    look = pd.DataFrame(
        [
            {
                "trench": name,
                "order": k,
                "model": model["model"],
                "label": model["label"],
                "support_ratio_vs_barren": model["support_ratio"],
                "minerals": "; ".join(model["minerals"]),
                "alteration": "; ".join(model["alteration"]),
                "elements": model["elements"],
                "setting": model["setting"],
            }
            for name, models in field.models.items()
            for k, model in enumerate(models, start=1)
        ],
        columns=["trench", "order", "model", "label", "support_ratio_vs_barren", "minerals",
                 "alteration", "elements", "setting"],
    )  # fmt: skip
    return {
        f"{S.stem}_Trench_{name}": (with_field_ids(frame, S.run_id, "trench"), encoding)
        for name, frame, encoding in (
            ("Samples", samples, "utf-8"),
            ("Chainage", points, "utf-8"),
            ("Strip_Log", strips, "utf-8-sig"),
            ("Look_For", look, "utf-8"),
        )
    }


def _strip_rows(log: trench_strip.StripLog) -> pd.DataFrame:
    """A strip log sample by sample: where each sample lies, its ground and digging, and every
    track's value there."""

    body = np.full(len(log.chainage), "", object)
    for b in log.bodies:
        inside = (log.chainage >= b["from_m"]) & (log.chainage <= b["to_m"])
        body[inside] = b["id"]
    unit = np.full(len(log.chainage), "", object)
    rock = np.full(len(log.chainage), "", object)
    for g in log.geology:
        inside = (log.chainage >= g["from_m"]) & (log.chainage <= g["to_m"])
        unit[inside], rock[inside] = g["code"], g["rock_class"]
    return pd.DataFrame(
        {
            "trench": log.name,
            "from_m": np.round(log.edges[:-1], 2),
            "to_m": np.round(log.edges[1:], 2),
            "easting": np.round(log.e, 2),
            "northing": np.round(log.n, 2),
            "ground_rl_m": np.round(log.ground, 2),
            "dug": log.dug,
            "in_ground_tested": log.in_ground,
            "grid_column": log.positions,
            "deposit_body": body,
            "chargeability_mv_v": np.round(log.ip, 3),
            "ip_model": log.ip_source,
            "ip_not_resolved": log.ip_unresolved,
            "susceptibility_si": log.chi,
            "map_unit": unit,
            "rock_class": rock,
            "persistence": np.round(log.persistence, 4),
            "belief": np.round(log.belief, 4),
        }
    )


def field_layers(S: PackageScene, field: FieldReading) -> list[package_outputs.Layer]:
    """The GeoPackage tables of the trench pages: each trench's chainage every 25 m, its
    channel samples and the grid cells of the ground each tests."""

    import geopandas as gpd
    from shapely.geometry import LineString, Point

    from mining_pipeline.products.drill_package_outputs import POINT_MM, _by, _line, _marker

    if not field.logs:
        return []
    crs = f"EPSG:{S.epsg}"
    points = pd.concat(field.points.values(), ignore_index=True)
    chainage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        points, geometry=[Point(e, n) for e, n in zip(points.easting, points.northing, strict=True)],
        crs=crs,
    )  # fmt: skip
    rows = []
    for name, log in field.logs.items():
        for sample in log.samples.to_dict("records"):
            a = log.at(sample["from_m"])
            b = log.at(sample["to_m"])
            rows.append(
                {**sample, "trench": name,
                 "geometry": LineString([(float(a[0]), float(a[1])), (float(b[0]), float(b[1]))])}
            )  # fmt: skip
    samples = gpd.GeoDataFrame(rows, geometry="geometry", crs=crs)  # ty: ignore[no-matching-overload]
    chainage, samples = (with_field_ids(frame, S.run_id, "trench") for frame in (chainage, samples))
    grounds = field.context.grounds
    squares = [
        {"trench": t["name"], FIELD_ID: t["field_id"], "ground_id": t["region_id"],
         "ground_kind": t["kind"],
         "geometry": square}
        for t in S.trench_designs
        if t["programme"]
        for square in grounds.squares(grounds.columns.get(t["region_id"], []))
    ]  # fmt: skip
    layers = [
        package_outputs.Layer(
            name="trench_chainage",
            frame=chainage,
            title=f"Trench chainage every {trench_strip.CHAINAGE_STEP_M:g} m",
            group="Trench designs",
            style=drill_package_outputs._single(_marker("black", 2.4, "cross"), 0),
            label="chainage_m",
            label_scale=10000,
        ),
        package_outputs.Layer(
            name="trench_channel_samples",
            frame=samples,
            title="Trench channel samples",
            group="Trench designs",
            style=_by(
                "ground",
                [
                    ("in the ground tested", "in the ground tested", _line("#525252", 2.2)),
                    ("background", "background", _line("#2171b5", 2.2)),
                ],
                1,
            ),  # fmt: skip
            visible=False,
        ),
    ]
    if squares:
        from mining_pipeline.products.qgis_project import polygon_outline, qgis_rgba

        kind, props = polygon_outline(qgis_rgba(color_ramps.PROPOSED_TRENCH_COLOUR), 0.6 * POINT_MM)
        layers.append(
            package_outputs.Layer(
                name="trench_ground_columns",
                frame=gpd.GeoDataFrame(squares, geometry="geometry", crs=crs),  # ty: ignore[no-matching-overload]
                title="Grid cells of the ground each trench tests",
                group="Trench designs",
                style=drill_package_outputs._single((kind, {**props, "outline_style": "dash"}), 2),
                visible=False,
            )
        )
    return layers


# ---- the summary ---------------------------------------------------------------------------------
def _regions(S: PackageScene) -> dict[str, dict[str, Any]]:
    """What the run's trench search recorded of each target volume, by its id."""

    return {str(r["region_id"]): r for r in S.trench_record.get("regions") or []}


def _statement(S: PackageScene, t: dict) -> str:
    """A programme trench's statement of what it tests and would settle, worded from the run's
    own trench row and ground record (``trench_words.purpose``) so that its information gain
    reads as every other gain in the package does; where the ground record lacks what those
    words read (a run written before the records held them), the statement the run wrote."""

    record = _regions(S).get(t["region_id"], {})
    if record.get("ground_kind") and record.get("ground_id"):
        return " Its statement, from the run's records: " + purpose(
            t["row"], record, S.interpretations
        )
    stored = t["row"].get("purpose")
    return f" The run's statement: {stored}" if isinstance(stored, str) else ""


def why_trenched(S: PackageScene, t: dict) -> str:
    """Why a programme trench is proposed, in the run's own measures, for the facts and the
    Methods sheet: a target volume or near miss reaches the ground within a trench's reach,
    whether a hole could test it, a shared anomaly's agreeing evidence, the other grounds whose
    best trench it is and why it was chosen among the lines across its ground."""

    region = t["region_id"]
    record = _regions(S).get(region, {})
    searched = {str(r["region_id"]): r for r in S.no_hole["regions"]}.get(region, {})
    parts = []
    reach = finite_float(t["row"].get("reach_m"))
    if t["kind"] == "near miss":
        ground = S.tier_grounds.get(region, {})
        what = (
            f"undecided volume {record.get('holds')}"
            if record.get("ground_status") == "undecided"
            else "a near miss"
        )
        parts.append(
            f"{region} is {what}, ground whose persistence came near the bar without clearing "
            f"it; {int(finite_float(record.get('cells_in_reach')))} of its cells lie within the "
            f"trench's reach, with persistence up to "
            f"{finite_float(record.get('persistence_max_in_reach')):.2f} there"
        )
        if ground.get("status") == "too shallow":
            parts.append(f"it is too shallow for a hole ({ground.get('reason')})")
        elif isinstance(ground.get("holes"), str) and ground.get("holes"):
            parts.append(f"it is drilled by the near-miss hole {ground['holes']} too")
    elif t["kind"] == "deposit body":
        parts.append(
            f"{region} is the {drill_package_trenches.body_words(S, t)}; "
            f"{int(finite_float(record.get('cells_in_reach')))} of its grid cells lie within the "
            "trench's reach, and the trench is proposed for what its channel samples would tell "
            "about the body, whatever they tell the calculation's own models"
        )
    elif t["kind"] == "shared anomaly":
        top = finite_float(record.get("persistence_max_in_reach"))
        columns = int(finite_float(record.get("cells_in_reach")))
        families = str(record.get("families") or "").replace("; ", " and ")
        parts.append(
            f"{region} is shallow ground where {families} argue for a target: "
            f"{columns} column{'s' if columns != 1 else ''}, mean belief up to "
            f"{finite_float(record.get('belief_max_in_reach')):.2f}"
            + (
                ", which no plausible model makes a target"
                if not top > 0
                else f", persistence up to {top:.2f}"
            )
        )
    elif record.get("cells_in_reach"):
        top = finite_float(record.get("persistence_max_in_reach"))
        parts.append(
            f"{region} reaches the ground: {int(record['cells_in_reach'])} of its cells lie within "
            "the trench's reach"
            + (f" of {reach:g} m" if np.isfinite(reach) else "")
            + (f", with persistence up to {top:.2f} there" if np.isfinite(top) else "")
        )
    status = searched.get("status", "")
    if status == "trench_target":
        parts.append(
            f"it lies too near the surface for a hole: {searched['deep_cells']} of its cells lie "
            f"deeper than the minimum target depth of {S.no_hole['minimum_target_depth_m']:g} m, "
            f"fewer than the {S.no_hole['minimum_cells']} a hole needs"
        )
    elif status == "searched" and finite_float(searched.get("feasible_designs")) > 0:
        parts.append("it was searched for holes too, which the drill package draws")
    elif status == "searched":
        parts.append("it was searched for holes, and no hole was feasible")
    elif status:
        parts.append(f"it was not searched for holes: {searched.get('reason') or status}")
    shared = sorted(
        name
        for name, other in _regions(S).items()
        if name != region and other.get("programme_trench") == t["name"]
    )
    if shared:
        parts.append(f"it is also the best trench of {', '.join(shared)}")
    strike = finite_float(t["row"].get("strike_deg"))
    if np.isfinite(strike):
        parts.append(
            f"it is laid {finite_float(t['row'].get('angle_to_strike_deg')):.0f} degrees from the "
            f"strike {strike:.0f} that the {t['row'].get('strike_source')} give"
        )
    nats = finite_float(t["row"].get("information_gain_nats"))
    along = along_strike_words(t["row"], record, S.interpretations)
    if finite_float(t["row"].get("ground_trench")) > 1:
        # A further trench along the ground's strike is chosen for what it adds to the trenches
        # before it there, which its own sentence says, not as the best line across the ground.
        return "Why: " + "; ".join(parts) + ". " + along
    if not np.isfinite(nats):
        parts.append("of the trenches across it, it is expected to cross the most target")
    elif round(nats, 4) > 0:
        parts.append(
            "of the trenches across it, its channel samples would tell the most about the "
            "competing interpretations, then it crosses the most target; they are "
            + information_words(nats, what="them", **S.interpretations)
        )
    else:
        parts.append(
            "no trench across it would tell anything about the competing interpretations, which "
            "do not differ there, so it is the one crossing the most target and then the most "
            "mean belief"
        )
    return "Why: " + "; ".join(parts) + "." + (f" {along}" if along else "")


def totals_lines(S: PackageScene) -> list[str]:
    """The programme's totals: trenches, metres dug, pits, volume, channel samples and cost, or
    that it is not costed."""

    rows = [t["row"] for t in S.trench_designs if t["programme"]]
    if not rows or not all(isinstance(row.get("slope_handling"), str) for row in rows):
        return []

    def total(key: str) -> float:
        return float(sum(finite_float(row.get(key)) for row in rows))

    costs = [finite_float(row.get("cost_usd")) for row in rows]
    cost = (
        f"cost USD {sum(costs):,.0f} at the declared prices"
        if all(np.isfinite(c) for c in costs)
        else "not costed until trench prices are declared"
    )
    return [
        "",
        "PROGRAMME TOTALS",
        *_wrap(
            f"{len(rows)} trenches; {total('trench_m'):,.0f} m dug as trench (of it "
            f"{total('stepped_m'):,.0f} m stepped), {int(total('pits'))} pits, "
            f"{total('undug_m'):,.0f} m too steep to dig; {total('volume_m3'):,.0f} m3 to dig; "
            f"{int(total('samples'))} channel samples; {cost}."
        ),
    ]


def programme_lines(S: PackageScene, logs: dict[str, Any] | None = None) -> list[str]:
    """The summary's account of the trench programme: each programme trench in its order, where
    it runs and how it is dug, and in plain words why it is there, what it tests, what it would
    be worth and its cost; the other options; and the grounds without a trench."""

    out = [
        "",
        *_wrap(
            "TRENCH PROGRAMME (the best trench across each ground that reaches the surface - a "
            "target volume, near-miss ground, a glowing deposit-hypothesis body or a shared "
            "surface anomaly - and those a ground with a strike adds along it, ranked by what "
            "their channel samples would settle about which geological picture holds)",
            "",
        ),
    ]
    for t in S.trench_designs:
        if not t["programme"]:
            continue
        kind = drill_package_trenches.GROUND_WORDS.get(t["kind"], t["kind"])
        body = f" ({t['row'].get('body_id')})" if t["kind"] == "deposit body" else ""
        out += _wrap(
            f"{t['rank']}. {t['shown']}, across {kind} {t['region_id']}{body}: "
            + trench_field_pages.facts_line(t)
        )
        log = (logs or {}).get(t["name"])
        for line in trench_field_pages.plain_summary(S, t, log):
            out += _wrap(line, "      ")
        size = drill_package_bodies.body_size(S, t["row"].get("body_target"))
        if t["kind"] == "deposit body" and size is not None:
            out += _wrap(f"The body {t['row'].get('body_id')}: {dimension_words(size)}", "      ")
    footnote = unsited_note(S.trench_designs)
    if footnote:
        out += _wrap(footnote)
    out += totals_lines(S)
    caveats = trench_caveats(S)
    if caveats:
        out += ["", "WHAT THE TRENCH DESIGNS DO NOT SHOW"]
        for caveat in caveats:
            out += _wrap(caveat)
    options = [t for t in S.trench_designs if not t["programme"]]
    if options:
        out += ["", "OTHER OPTIONS (drawn dashed in their ground's trench colour)"]
        out += _wrap(
            "; ".join(
                f"{t['shown']} across {t['region_id']} ({float(t['row']['length_m']):.0f} m at "
                f"azimuth {t['azimuth_grid']:.0f}, {expected_target(t['row']['expected_target_m'])})"
                for t in options
            )
            + "."
        )
    return out + unproposed_lines(S)


def trench_caveats(S: PackageScene) -> list[str]:
    """What the programme's designs do not show, in the run's own numbers, for the summary and
    the Methods sheet: that ground reaching the surface in a model of cells far taller than the
    trench is deep does not put anomalous material within the trench's depth, and which shape
    the volumes are costed with and which one the 3-D view draws, neither of them an excavation
    design."""

    programme = [t for t in S.trench_designs if t["programme"]]
    settings = S.trench_record.get("settings") or {}
    reach = finite_float(settings.get("reach_m"))
    if not programme or not np.isfinite(reach):
        return []
    cells = sorted({cell for t in programme if np.isfinite(cell := _model_cell(S, t))})
    out = []
    if cells:
        sizes = " and ".join(f"{cell:g} m" for cell in cells)
        out.append(
            f"The ground a trench tests reaches the surface in a model of {sizes} cells, and "
            f"each cell holds one value over its whole height, so it does not show that "
            f"anomalous material lies within the trench's {reach:g} m depth; the channel samples "
            "are what test that."
        )
    shape = [f"dug {reach:g} m deep"]
    wall = finite_float(settings.get("wall_slope_h_per_v"))
    if np.isfinite(wall) and reach > PROTECTIVE_DEPTH_M:
        shape.append(f"walls sloped {wall:g} horizontal to 1 vertical over the whole depth")
    steps = finite_float(settings.get("stepped_slope_deg"))
    flat = finite_float(settings.get("maximum_slope_deg"))
    if np.isfinite(steps) and np.isfinite(flat):
        shape.append(f"stepped on ground steeper than {flat:g} degrees")
    section = finite_float(settings.get("section_m2"))
    costed = f"a section of {section:g} m2 a metre, " if np.isfinite(section) else ""
    drawn = proposed_trenches.dimensions({}, *proposed_trenches.recorded_settings(S.trench_record))
    picture = (
        f"with upright walls for its lowest {PROTECTIVE_DEPTH_M:g} m "
        f"({proposed_trenches.drawn_section_m2(drawn):.2f} m2 a metre)"
        if drawn["wall_slope_h_per_v"] > 0
        else "with the same upright walls"
    )
    out.append(
        f"The trench volumes are costed on {costed}{', '.join(shape)}, and the 3-D view draws "
        f"each trench {picture}. Both are planning conventions for the volume estimates and the "
        "picture: neither is an excavation design or rests on an examination of the ground, "
        "and a trench dug needs its own assessment of the ground by a competent person under "
        "the rules that apply where it is dug."
    )
    return out


def _model_cell(S: PackageScene, t: dict) -> float:
    """The cell size of the model whose ground trench ``t`` tests: a deposit-hypothesis body's
    own model where its dimensions are given, else the calculation's grid."""

    if t["kind"] == "deposit body":
        size = drill_package_bodies.body_size(S, t["row"].get("body_target"))
        if size is not None and np.isfinite(cell := finite_float(size.get("cell_m"))):
            return cell
    return float(S.grid.cell)


def unproposed_lines(S: PackageScene) -> list[str]:
    """The grounds considered and not proposed, because their best trench would settle nothing
    in the models, and the grounds without a feasible trench, each with why."""

    from mining_pipeline.core.drilling.trench_design import CONSIDERED

    out: list[str] = []
    left = [r for r in _regions(S).values() if r.get("status") not in ("", None, "trenched")]
    considered = [r for r in left if r.get("status") == CONSIDERED]
    if considered:
        out += ["", "CONSIDERED, NOT PROPOSED (their channel samples would settle nothing)"]
        for record in considered:
            out += _wrap(f"{record['region_id']}: {record['reason']}.")
    others = [r for r in left if r.get("status") != CONSIDERED]
    if others:
        out += ["", "GROUNDS WITHOUT A TRENCH"]
        for record in others:
            out += _wrap(f"{record['region_id']}: {record['status']}, {record['reason']}.")
    return out


def summary_lines(
    S: PackageScene,
    why: dict[str, Any] | None,
    holes: list[str],
    tiers: dict[str, str] | None = None,
    logs: dict[str, Any] | None = None,
) -> list[str]:
    """The summary page's lines: the run, the trench programme (or why there is none), the
    target volumes, where the holes are and what the pages hold. ``holes`` are the holes the
    run's drill package draws, ``tiers`` each one's tier (a target hole where not given), and
    ``logs`` each programme trench's strip log, by name."""

    from mining_pipeline.core.drilling.hole_tiers import TARGET

    tiers = tiers or {}
    named = [
        hole if tiers.get(hole, TARGET) == TARGET else f"{hole}, a {tiers[hole]} hole"
        for hole in holes
    ]

    out = run_lines(S)
    if why is not None:
        out += ["", "WHY NO TRENCH WAS DESIGNED", *_wrap(why["statement"])]
        out += unproposed_lines(S)
    else:
        out += programme_lines(S, logs)
    out += volume_lines(S)
    drill = f"{S.stem}_Drill_Design_Package"
    out += ["", "HOLES"]
    out += _wrap(
        f"The run's holes ({('; ' if named != holes else ', ').join(named)}) are drawn in its "
        f"drill design package, {drill}."
        if holes
        else f"The run designed no hole; its drill package, {drill}, says why."
    )
    out += ["", "PAGES"]
    out += _wrap(
        "Why no trench was designed."
        if why is not None
        else "Trench table; the deposit bodies the trenches cross where any; plan of the "
        "trenches over the target volumes and the evidence"
        + ("; the structure around the trenches" if S.structure is not None else "")
        + "; then for every programme trench its strip log (the ground and what is dug at true "
        "scale, with the body, IP, soil, magnetics, geology, veins and faults and the "
        "calculation's belief along it), its plan at a working scale and its sampling and "
        "logging sheet."
    )
    return out


# ---- the methods ---------------------------------------------------------------------------------
#: The unit a setting's name ends in, said with its value: ``reach_m`` 3 is "reach 3 m" and
#: ``per_m_usd`` 5 "per m USD 5".
SETTING_UNITS = {"m": "{} m", "deg": "{} degrees", "nats": "{} nats", "m2": "{} m2", "m3": "{} m3",
                 "usd": "USD {}"}  # fmt: skip


def settings_words(settings: Mapping[str, Any]) -> str:
    """A run's recorded settings in words, for a Methods sheet: each setting's name and value,
    the value followed by the unit the name ends in, a list joined in words and a group of
    settings in brackets after its name. A setting the run left without a value (None, empty, or
    a group none of whose settings has one) is left out rather than printed as Python holds it."""

    return ", ".join(_setting_words(settings, "; "))


def _setting_words(settings: Mapping[str, Any], inner: str) -> list[str]:
    out = []
    for key, value in settings.items():
        name, _, unit = str(key).rpartition("_")
        if unit not in SETTING_UNITS or not name:
            name, unit = str(key), ""
        if isinstance(value, Mapping):
            group = inner.join(_setting_words(value, inner))
            if group:
                out.append(f"{name.replace('_', ' ')} ({group})")
            continue
        words = _value_words(value)
        if words and unit and isinstance(value, int | float) and not isinstance(value, bool):
            words = SETTING_UNITS[unit].format(words)
        if words:
            out.append(f"{name.replace('_', ' ')} {words}")
    return out


def _value_words(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int | float):
        return f"{value:g}" if math.isfinite(value) else ""
    if isinstance(value, list | tuple):
        items = [words for item in value if (words := _value_words(item))]
        return (
            " and ".join(items) if len(items) < 3 else ", ".join(items[:-1]) + f" and {items[-1]}"
        )
    return "" if value is None else str(value).strip()


def methods(
    D: PackageDrawing, why: dict[str, Any] | None, field: FieldReading | None = None
) -> list[str]:
    """What the package draws and how, in the words of its Methods sheet."""

    S = D.scene
    record = S.trench_record
    statements = [
        f"Drawn from drill calculation run {S.run_id}{S.at}: its trench designs "
        "(06_designs/Trench_Designs.csv), the programme first, and its target volumes; every "
        "length, azimuth, end and expected target metres is the run's. The run's holes are drawn "
        "in its drill design package.",
    ]
    if record.get("method"):
        statements.append(f"Trench design, as the run states it: {record['method']}")
    settings = settings_words(record.get("settings") or {})
    if settings:
        statements.append(f"Trench search settings, as the run recorded them: {settings}.")
    settings = record.get("settings") or {}
    if "stepped_slope_deg" in settings:
        statements.append(
            "Digging: a line is dug as a trench where the ground over the 25 m slope baseline is "
            f"no steeper than {settings['maximum_slope_deg']:g} degrees, as a stepped trench up "
            f"to {settings['stepped_slope_deg']:g}, by hand-dug pits every "
            f"{settings['pit_spacing_m']:g} m up to {settings['pit_slope_deg']:g}, and not at all "
            "where steeper; an end in background that cannot be dug is cut short. Volume: the "
            f"trench {settings['width_m']:g} m wide at its floor and dug to its reach of "
            f"{settings['reach_m']:g} m, its walls sloped {settings['wall_slope_h_per_v']:g} "
            "horizontal to 1 vertical over the whole depth where it is deeper than "
            f"{PROTECTIVE_DEPTH_M:g} m ({settings['section_m2']:g} m2 a metre, on its ground "
            f"length), each pit {settings['pit_width_m']:g} m square and "
            f"{settings['pit_depth_m']:g} m deep; a costing convention, not an excavation "
            "design. Channel samples "
            f"{settings['sample_in_ground_m']:g} m long across the ground tested and "
            f"{settings['sample_background_m']:g} m in background, one per pit. Costs: "
            + (
                "the declared prices (designs.trenches.costs)."
                if record.get("costs_declared")
                else "none, as the specification declares no price, so every trench is not costed."
            )
        )
    statements += drill_package_outputs.site_methods(record, trench=True)
    statements += [
        "Programme: the best trench of each ground that reaches the surface (target volumes, "
        "near misses and undecided volumes, glowing deposit-hypothesis bodies and shared surface "
        "anomalies), ranked by how much its channel samples are expected to tell about the "
        "competing interpretations (the expected information gain in nats, as the trench table "
        f"gives it: {INFORMATION_MEANING}), then by its expected target metres; a ground whose best "
        "trench is one already chosen shares it. A ground with a strike adds trenches along it, "
        "laid parallel to its best at the spacing of the stage of work (designs.trenches."
        "exploration_stage and stage_spacing_m, the processing standard's), each the one whose "
        "channel samples add most to those of the ground's trenches chosen before it: up to "
        "designs.trenches.continuity_trenches (the continuity floor, the least that test "
        "continuity along strike) while what it adds is at least designs.trenches."
        "minimum_information_nats, beyond it only while it adds at least designs.trenches."
        "minimum_share_of_first of what the ground's best tells alone, and as far as any "
        "declared maximum_per_ground or budget_usd allows; they are named after its best, -2, "
        "-3 and so on in their order along the strike, ranked among the others by what each "
        "adds, and Trench_Grounds.csv names for each ground the rule that ended its count (the "
        "continuity floor, the share of the first or the stations exhausted). Only target "
        "volumes are "
        "targets: a near-miss, deposit-body or "
        "shared-anomaly trench tests ground that is not a decided target volume. A trench's "
        "summary says how much it would settle by its rank in that order; a deposit-body "
        "trench's worth is the value of the information its channel samples give about its "
        "body, from the hole-value run's Trench_Values.csv at the low and the high published "
        "deposit density, and is the most it is worth paying to dig and sample it where no "
        "trench price is declared; a further trench along a body's strike is a continuity "
        "trench, as the hole-value run values one crossing of a body, its first trench's.",
        "Trenches drawn: every programme trench in the shared standard's one proposed-trench "
        f"colour ({color_ramps.PROPOSED_TRENCH_COLOUR}), labelled with its id, its volume's other "
        "options dashed in that colour.",
        *field_methods(S, field),
        drill_package_outputs.volume_method(S),
        "Azimuths: grid from the run; true = grid + convergence; magnetic = true - IGRF-14 "
        f"declination at the trench's start on {S.settings.declination_date.isoformat()}. The ends "
        f"of every trench are given in WGS 84 for the field (tables/{S.stem}_Trench_Ends.csv).",
        drill_package_outputs.soil_method(),
        *drill_package_outputs.logged_trench_methods(S),
    ]
    if why is not None:
        statements.append(
            f"No trench: {why['statement']} From the run's own records (Trench_Designs.csv, "
            "Designs_Summary.json, Target_Regions.csv, Target_Model.npz)."
        )
    statements += [f"Caveats: {caveat}" for caveat in trench_caveats(S)]
    statements += [
        f"{t['shown']}, as the run records why it is proposed. {why_trenched(S, t)}"
        + _statement(S, t)
        for t in S.trench_designs
        if t["programme"]
    ]
    held = [
        *(["proposed trenches and their ends with WGS 84 longitude and latitude"]
          if S.trench_designs else []),
        *(["each programme trench's chainage every 25 m, channel samples and the grid cells of "
           "its ground"] if field is not None and field.logs else []),
        *(["target volumes"] if S.volumes else []),
        *(["drilled holes"] if S.holes else []),
        *(["IP lines"] if S.ip_lines else []),
        *(["trenches dug and their logged zones"] if S.trenches else []),
        *(["soil stations"] if S.soil is not None and S.soil_fences else []),
        "outlines",
        *(["the structure sheet's lines and points"] if S.structure is not None else []),
    ]  # fmt: skip
    statements.append(
        f"GeoPackage: {', '.join(held[:-1])} and {held[-1]}, each table styled as the sheets draw "
        "it; the QGIS project groups them as the sheets do."
        if len(held) > 1
        else f"GeoPackage: {held[0]}, styled as the sheets draw it."
    )
    if S.trench_designs:
        statements.append(
            "Tables: the trench table and the trench ends, as the trench table page names them"
            + (
                ", and the deposit bodies the deposit-body trenches test"
                if len(drill_package_bodies.trench_bodies(S))
                else ""
            )
            + (
                f"; the channel samples with blank columns to log them "
                f"(tables/{S.stem}_Trench_Samples.csv), the points every 25 m "
                f"({S.stem}_Trench_Chainage.csv), every strip log sample by sample "
                f"({S.stem}_Trench_Strip_Log.csv) and what each trench's logging should look for "
                f"({S.stem}_Trench_Look_For.csv)."
                if field is not None and field.logs
                else "."
            )
        )
    statements += drill_package_bodies.dimensions_method(S, "trenches")
    return statements


def field_methods(S: PackageScene, field: FieldReading | None) -> list[str]:
    """How the strip logs, the trench plans and the sampling sheets are read and drawn."""

    if field is None or not field.logs:
        return []
    grounds = field.context.grounds
    settings = S.trench_record.get("settings") or {}
    out = [
        "Strip logs: each programme trench is read on the drill calculation's own sampling of it "
        f"(the searched line cut into equal samples of about {settings.get('step_m', 1.0):g} m, "
        "the trench from its first sample dug to its last), so every grid column, ground and "
        "channel sample falls where the run counted it, and each track is drawn on that "
        "chainage cell for cell: a stretch takes the value of the grid cell, model cell, map "
        "unit or sample beneath it, with a step at every cell edge and nothing smoothed. The "
        "ground profile is the package's terrain at true scale, chainage and elevation alike, "
        "the scale the first of 1:100 to 1:10,000 at which the trench fits across the page and "
        "its relief fits the height the tracks leave; the trench is drawn to its reach where it "
        "is dug (hatched where stepped) and its pits to their depth. A track with nothing along "
        "the trench says none.",
        "Ground tested and deposit bodies: the grid columns of every ground the trench search "
        "was aimed at, from the trench layer the run stored with its designs "
        "(06_designs/Trench_Layer.npz); the shared surface anomalies, which it does not store, "
        "are found again from that layer by the run's own rule and settings with the "
        "specification's mapped traces, and every ground's columns are checked against the "
        "number the run recorded (Trench_Grounds.csv footprint_columns). The ground tested is "
        "its columns grown by the run's region dilation, as the trench search counts a ground "
        "and lays its 1 m and 2 m channel samples. The deposit-body track shows the columns of "
        "every glowing body a trench crosses, in its leading deposit model's colour, the "
        "body's own outlined.",
        "IP chargeability: at each sample the largest of the model cells within the trench's "
        "reach (the middle of each metre down to it), read as the drill package quotes a hole's "
        f"IP: from the 2.5-D section of a line whose lateral support ({S.lateral:g} m) reaches "
        "the point inside its electrode spread, else from a joint 3-D model beside a line whose "
        "chargeability it fitted, else none. A column whose uppermost cell lies below the "
        "reach is read in that cell, as the sections draw each column's uppermost cell up to "
        "the ground; cells the run sets aside (outside the electrode span of the readings, or "
        "held at an inversion bound) are not resolved. The dashed line is each model's "
        "chargeable threshold.",
        "Magnetics: the susceptibility of the 3-D magnetic models' cell holding the middle of "
        "the reach at each sample, where the cell lies inside the model's depth of "
        f"investigation (index at or below {S.mag_doi_level:g}), the finest model's cell where "
        "several reach it.",
        f"Soil: the stations the run used within {trench_strip.SOIL_BUFFER_M:g} m of a trench, "
        "each at its chainage on the row of its element, in the plan's four classes of its "
        "value over the element's fence (the run's Tukey fence); pXRF readings converted to the "
        "laboratory scale are diamonds.",
        "Geology: the geological map as the calculation reads it (its geology.map sources, a "
        "later source filling only where no earlier one has a polygon, units smaller than it "
        "models left out), each unit in the rock class the calculation gives it "
        "(Geology_Summary.json unit_classes), else the class its code takes by the "
        "specification's class rules; each class in the colour the drill package draws it.",
        "Veins and faults: where a trench crosses a mapped trace of type "
        f"{', '.join(trench_strip.CROSSED_TYPES)} the specification's geology.structures "
        "declares, the traces the trench search reads for its strikes and shared anomalies.",
        "Belief: the calculation's persistence (the share of its weighted realisations in which "
        "a column is target) and largest mean belief among the cells a trench reads in each "
        "grid column, from the stored trench layer.",
        "Plans: each trench at the first of 1:500 to 1:10,000 at which it and "
        f"{trench_field_pages.PLAN_MARGIN_M:g} m around it fit the map panel of an A4 page, "
        "north up, with the terrain's hillshade, the package's satellite background where it "
        "draws one, the geological map, the bodies' footprints from the deposit-hypotheses "
        "run, IP lines, soil stations, mapped veins, faults and dykes, the trenches and holes "
        "already dug, and a tick every 25 m of chainage.",
        "Sampling and logging sheets: the trench's setting out, its points every 25 m with "
        "WGS 84 longitude and latitude (pyproj), its channel samples in runs (every sample in "
        f"tables/{S.stem}_Trench_Samples.csv), and what to look for. For a deposit-body trench "
        "that is its body's leading deposit model and the next ones its run ranks above the "
        "rest, up to three, barren ground left out, each with the minerals that carry its "
        "pathfinder elements (the drill package's own: galena for Pb, sphalerite for Zn, "
        "chalcopyrite for Cu and so on) and the alteration groups, elements and setting the "
        "deposit-model catalogue of the shared methodology (with the mineral-systems library it "
        "names) gives it; for another trench, the minerals carrying the elements "
        "the calculation reads.",
        "Bound with the package's run: the drill calculation's run and every file its "
        "specification names that the trench pages read (the terrain, the IP sections and joint "
        "3-D models, the magnetic models, the geological map of geology.map and the structure "
        "declaration of geology.structures with the trace files it names), the deposit "
        "catalogue and the hole-value run where given.",
    ]
    mismatched = [
        f"{name} ({len(log.samples) - len(log.pits)} laid out, {log.run_samples[0]} counted by "
        "the run)"
        for name, log in field.logs.items()
        if log.run_samples[0] >= 0 and len(log.samples) - len(log.pits) != log.run_samples[0]
    ]
    if mismatched:
        out.append(
            "Channel samples laid out along a trench differ from the run's count where a dug "
            "stretch holds background on both sides of its ground, the run counting each "
            "stretch's background metres together: " + "; ".join(mismatched) + "."
        )
    return out + grounds.notes


# ---- the facts -----------------------------------------------------------------------------------
def package_facts(
    D: PackageDrawing,
    pdf_path: Path,
    png: list[str],
    gpkg_layers: list[str],
    *,
    statements: list[str],
    why: dict[str, Any] | None,
    holes: list[str],
    field: FieldReading | None = None,
) -> dict[str, Any]:
    """The package's values, its Methods statements and every file it read."""

    from pypdf import PdfReader

    S = D.scene
    logs = field.logs if field is not None else {}
    return {
        "run": str(S.run),
        "run_id": S.run_id,
        "spec": str(S.spec_path),
        "settings": S.settings.model_dump(mode="json"),
        "trenches": [
            {
                "name": t["name"],
                FIELD_ID: t["field_id"],
                "programme": t["programme"],
                "rank": t["rank"],
                "region_id": t["region_id"],
                "ground_kind": t["kind"],
                "pieces": t["pieces"],
                "pits": t["pits"],
                "azimuth_grid": t["azimuth_grid"],
                "azimuth_true": t["azimuth_true"],
                "azimuth_magnetic": t["azimuth_magnetic"],
                "ends": t["ends"],
                "why": why_trenched(S, t) if t["programme"] else None,
                "summary": (
                    trench_field_pages.plain_summary(S, t, logs.get(t["name"]))
                    if t["programme"]
                    else None
                ),
                "strip_log": _log_facts(logs[t["name"]]) if t["name"] in logs else None,
                "look_for": field.models.get(t["name"]) if field is not None else None,
                "row": t["row"],
            }
            for t in S.trench_designs
        ],
        "regions": list(_regions(S).values()),
        "search": {key: S.trench_record.get(key) for key in ("settings", "method", "basis")},
        "no_trench": why,
        "volumes": [volume["region_id"] for volume in S.volumes],
        "drill_package": {"package": f"{S.stem}_Drill_Design_Package", "holes": holes},
        "pdf": pdf_path.name,
        "pdf_pages": len(PdfReader(str(pdf_path)).pages),
        "pages": png,
        "geopackage_layers": gpkg_layers,
        "notes": S.notes + (field.context.grounds.notes if field is not None else []),
        "methods": statements,
        "inputs": drill_package_outputs.inputs(S),
    }


def _log_facts(log: trench_strip.StripLog) -> dict[str, Any]:
    """What a trench's strip log shows, for the facts."""

    def spans(mask) -> list[list[float]]:
        return [[round(a, 1), round(b, 1)] for a, b in log.runs(mask)]

    finite = np.isfinite(log.ip)
    return {
        "sample_spacing_m": round(log.spacing, 4),
        "samples": len(log.chainage),
        "channel_samples_laid_out": int((log.samples.dug_as != "pit").sum()),
        "channel_samples_run": log.run_samples[0],
        "pits": len(log.pits),
        "in_ground_tested": spans(log.in_ground),
        "bodies": [
            {key: b[key] for key in ("ground_id", "id", "model", "from_m", "to_m", "own")}
            for b in log.bodies
        ],
        "ip_models": {
            name: {"weak_mv_v": weak, "chargeable_mv_v": high}
            for name, (weak, high) in log.ip_thresholds.items()
        },
        "ip_read": spans(finite),
        "ip_not_resolved": spans(log.ip_unresolved),
        "ip_max_mv_v": float(np.nanmax(log.ip)) if finite.any() else None,
        "susceptibility_read": spans(np.isfinite(log.chi)),
        "soil_stations": int(log.soil.sample_id.nunique()) if len(log.soil) else 0,
        "geology": log.geology,
        "crossings": log.crossings,
    }
