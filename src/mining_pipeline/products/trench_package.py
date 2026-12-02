"""A trench package from a finished drill calculation: the trenches it designed, apart from its
holes, as one PDF with a PNG of every page and the standard outputs of every package beside them.

The drill calculation designs trenches beside its holes (``engine/workflows/drill_trenches``).
Its drill package (``products.drill_package``) draws the holes and names this package in one
line; this package draws the trenches. Pages, in order: a summary of the trench programme (each
programme trench's rank, length and azimuths, how it is dug on the terrain, its volume, channel
samples and cost where prices are declared, the ground it tests and why, and what it would
settle; then the programme's totals), the trench table, the plan of the trenches over the evidence (the drill package's plan, with its background,
colours and key), the structure sheet where the package was given the runs it reads, a profile at
true scale along every programme trench, and the Methods and Sources sheets. A run that designed
no trench is drawn as a short package: its summary, a page saying why no trench was designed
(``core.drilling.package_trenches.why_no_trench``) and the closing sheets.
"""

from __future__ import annotations

import json
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np
import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.drilling.package_scene import PackageScene
from mining_pipeline.core.drilling.package_trenches import trench_view, why_no_trench
from mining_pipeline.core.interpretation.body_dimensions import dimension_words
from mining_pipeline.products import (
    color_ramps,
    drill_package_bodies,
    drill_package_outputs,
    drill_package_trenches,
    package_outputs,
    sheet_package,
)
from mining_pipeline.products.drill_package import run_lines, volume_lines
from mining_pipeline.products.drill_package_plan import plan_figure
from mining_pipeline.products.drill_package_sections import PackageDrawing, prepare_drawing
from mining_pipeline.products.package_pages import table_pages, text_page, text_pages

__all__ = ["methods", "summary_lines", "write_trench_package"]


def _wrap(text: str, indent: str = "  ") -> list[str]:
    return textwrap.wrap(text, 150, initial_indent=indent, subsequent_indent=indent + "  ")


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
    plan.
    """

    # The pages are only saved, never shown; an interactive backend would also fail in a worker
    # thread or a process without a display.
    matplotlib.use("Agg")
    folder = Path(out) / package_outputs.FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    holes = [d["name"] for d in S.designs if d["programme"]]
    # A near-miss or best exploration hole is named with its tier wherever it is named.
    tiers = {d["name"]: d["tier"] for d in S.designs if d["programme"]}
    S = trench_view(S)
    D = prepare_drawing(S)
    D.background = background
    stem = S.stem
    package_stem = drill_package_trenches.trench_package_name(S)
    why = why_no_trench(S)
    variant = f", {S.variant_label}" if S.variant else ""
    what = "trench package, no trench designed" if why else "trench design package"
    title = f"{S.title}: {what} (run {S.run_id}{variant})"
    pages = [
        (fig, f"{stem}_Trench_Summary_{i + 1}.png")
        for i, fig in enumerate(text_pages(title, summary_lines(S, why, holes, tiers)))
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
        profile = drill_package_trenches.profile_figure
        makers += [
            (lambda t=t: profile(D, t), f"{stem}_Trench_{t['name']}.png")
            for t in S.trench_designs
            if t["programme"]
        ]
    statements = methods(D, why)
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
        tables=drill_package_trenches.trench_tables(S), files=provenance[1],
        title="trench designs",
    )  # fmt: skip
    facts = package_facts(
        D,
        pdf_path,
        [record["file"] for record in records],
        gpkg_layers,
        statements=statements,
        why=why,
        holes=holes,
    )
    if background is not None:
        facts["background"] = background.record()
    atomic_bytes(
        folder / f"{package_stem}_Facts.json",
        json.dumps(facts, indent=1, ensure_ascii=False, default=_plain).encode("utf-8"),
    )
    package_outputs.write_index(folder, package_stem, project=S.title, package="trench design")
    return facts


def _plain(value):
    return value.item() if isinstance(value, np.generic) else str(value)


# ---- the summary ---------------------------------------------------------------------------------
def _number(value) -> float:
    try:
        number = float(value)
    except TypeError, ValueError:
        return float("nan")
    return number if np.isfinite(number) else float("nan")


def _regions(S: PackageScene) -> dict[str, dict[str, Any]]:
    """What the run's trench search recorded of each target volume, by its id."""

    return {str(r["region_id"]): r for r in S.trench_record.get("regions") or []}


def why_trenched(S: PackageScene, t: dict) -> str:
    """Why a programme trench is proposed, from what the run recorded of the ground it tests: a
    target volume or near miss reaches the ground within a trench's reach, whether a hole could
    test it, a shared anomaly's agreeing evidence, the other grounds whose best trench it is and
    why it was chosen among the lines across its ground."""

    region = t["region_id"]
    record = _regions(S).get(region, {})
    searched = {str(r["region_id"]): r for r in S.no_hole["regions"]}.get(region, {})
    parts = []
    reach = _number(t["row"].get("reach_m"))
    if t["kind"] == "near miss":
        ground = S.tier_grounds.get(region, {})
        what = (
            f"undecided volume {record.get('holds')}"
            if record.get("ground_status") == "undecided"
            else "a near miss"
        )
        parts.append(
            f"{region} is {what}, ground whose persistence came near the bar without clearing "
            f"it: NOT A TARGET; {int(_number(record.get('cells_in_reach')))} of its cells lie "
            f"within the trench's reach, with persistence up to "
            f"{_number(record.get('persistence_max_in_reach')):.2f} there"
        )
        if ground.get("status") == "too shallow":
            parts.append(f"it is too shallow for a hole ({ground.get('reason')})")
        elif isinstance(ground.get("holes"), str) and ground.get("holes"):
            parts.append(f"it is drilled by the near-miss hole {ground['holes']} too")
    elif t["kind"] == "deposit body":
        parts.append(
            f"{region} is the {drill_package_trenches.body_words(S, t)}; "
            f"{int(_number(record.get('cells_in_reach')))} of its grid cells lie within the "
            "trench's reach, and the trench is proposed for what its channel samples would tell "
            "about the body, whatever they tell the calculation's own models"
        )
    elif t["kind"] == "shared anomaly":
        top = _number(record.get("persistence_max_in_reach"))
        columns = int(_number(record.get("cells_in_reach")))
        families = str(record.get("families") or "").replace("; ", " and ")
        parts.append(
            f"{region} is shallow ground where {families} argue for a target, NOT A TARGET: "
            f"{columns} column{'s' if columns != 1 else ''}, mean belief up to "
            f"{_number(record.get('belief_max_in_reach')):.2f}"
            + (
                ", which no plausible model makes a target"
                if not top > 0
                else f", persistence up to {top:.2f}"
            )
        )
    elif record.get("cells_in_reach"):
        top = _number(record.get("persistence_max_in_reach"))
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
    elif status == "searched" and _number(searched.get("feasible_designs")) > 0:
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
    strike = _number(t["row"].get("strike_deg"))
    if np.isfinite(strike):
        parts.append(
            f"it is laid {_number(t['row'].get('angle_to_strike_deg')):.0f} degrees from the "
            f"strike {strike:.0f} that the {t['row'].get('strike_source')} give"
        )
    nats = _number(t["row"].get("information_gain_nats"))
    if not np.isfinite(nats):
        parts.append("of the trenches across it, it is expected to cross the most target")
    elif round(nats, 4) > 0:
        parts.append(
            "of the trenches across it, its channel samples would tell the most about the "
            f"competing interpretations ({nats:.3f} nats), then cross the most target"
        )
    else:
        parts.append(
            "no trench across it would tell anything about the competing interpretations, which "
            "do not differ there, so it is the one crossing the most target and then the most "
            "mean belief"
        )
    return "Why: " + "; ".join(parts) + "."


#: How the summary names the kind of ground a trench tests.
KINDS = {
    "target": "",
    "near miss": "near miss, NOT A TARGET: ",
    "deposit body": "deposit-hypothesis body, NOT A TARGET: ",
    "shared anomaly": "shared surface anomaly, NOT A TARGET: ",
}


def totals_lines(S: PackageScene) -> list[str]:
    """The programme's totals: trenches, metres dug, pits, volume, channel samples and cost, or
    that no cost is declared."""

    rows = [t["row"] for t in S.trench_designs if t["programme"]]
    if not rows or not all(isinstance(row.get("slope_handling"), str) for row in rows):
        return []

    def total(key: str) -> float:
        return float(sum(_number(row.get(key)) for row in rows))

    costs = [_number(row.get("cost_usd")) for row in rows]
    cost = (
        f"cost USD {sum(costs):,.0f} at the declared prices"
        if all(np.isfinite(c) for c in costs)
        else "no cost: the specification declares no price per metre or per cubic metre "
        "(designs.trenches.costs), so the programme is not costed"
    )
    return [
        "",
        "PROGRAMME TOTALS",
        *_wrap(
            f"{len(rows)} trenches; {total('trench_m'):,.0f} m dug as trench (of it "
            f"{total('stepped_m'):,.0f} m stepped), {int(total('pits'))} pits, "
            f"{total('undug_m'):,.0f} m too steep to dig; {total('volume_m3'):,.0f} m3 to dig "
            f"(an upper bound: dug to the reach with sloped walls); {int(total('samples'))} "
            f"channel samples; {cost}."
        ),
    ]


def programme_lines(S: PackageScene) -> list[str]:
    """The summary's account of the trench programme: each programme trench in its order with
    the target volume it tests and why, the other options, and each target volume without a
    trench with why."""

    out = [
        "",
        *_wrap(
            "TRENCH PROGRAMME (the drill calculation's trench designs: the best trench across each "
            "ground that reaches the surface - a target volume, a near miss, a glowing "
            "deposit-hypothesis body or a shared surface anomaly - ranked by what each would "
            "settle, the information its channel samples would give about the competing "
            "interpretations)",
            "",
        ),
    ]
    for t in S.trench_designs:
        if not t["programme"]:
            continue
        volume = S.volume_by_id.get(t["region_id"])
        target = f"{volume['name']} ({t['region_id']})" if volume else t["region_id"]
        target = KINDS.get(t["kind"], "") + target
        out += _wrap(
            f"{t['rank']}. {t['name']}, testing {target}: {drill_package_trenches.trench_words(t)}."
        )
        out += _wrap(why_trenched(S, t), "      ")
        size = drill_package_bodies.body_size(S, t["row"].get("body_target"))
        if t["kind"] == "deposit body" and size is not None:
            out += _wrap(f"The body {t['row'].get('body_id')}: {dimension_words(size)}", "      ")
        if isinstance(t["row"].get("purpose"), str):
            out += _wrap(f"The run's statement: {t['row']['purpose']}", "      ")
    out += totals_lines(S)
    options = [t for t in S.trench_designs if not t["programme"]]
    if options:
        out += ["", "OTHER OPTIONS (drawn dashed in their ground's trench colour)"]
        out += _wrap(
            "; ".join(
                f"{t['name']} across {t['region_id']} ({float(t['row']['length_m']):.0f} m at "
                f"azimuth {t['azimuth_grid']:.0f}, expected "
                f"{float(t['row']['expected_target_m']):.1f} m of target)"
                for t in options
            )
            + "."
        )
    return out + unproposed_lines(S)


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
) -> list[str]:
    """The summary page's lines: the run, the trench programme (or why there is none), the
    target volumes, where the holes are and what the pages hold. ``holes`` are the holes the
    run's drill package draws, ``tiers`` each one's tier (a target hole where not given)."""

    from mining_pipeline.core.drilling.hole_tiers import TARGET

    tiers = tiers or {}
    named = [
        hole if tiers.get(hole, TARGET) == TARGET else f"{hole}, a {tiers[hole]} hole, NOT A TARGET"
        for hole in holes
    ]

    out = run_lines(S, "drill calculation specification")
    if why is not None:
        out += ["", "WHY NO TRENCH WAS DESIGNED", *_wrap(why["statement"])]
        out += unproposed_lines(S)
    else:
        out += programme_lines(S)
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
        else "Trench table; plan of the trenches over the target volumes and the evidence"
        + ("; the structure around the trenches" if S.structure is not None else "")
        + "; a profile at true scale along every programme trench, with the run's persistence "
        "cell for cell and the target volumes outlined."
    )
    return out


# ---- the methods ---------------------------------------------------------------------------------
def methods(D: PackageDrawing, why: dict[str, Any] | None) -> list[str]:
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
    if record.get("settings"):
        settings = ", ".join(
            f"{key.replace('_', ' ')} {value:g}"
            if isinstance(value, int | float) and not isinstance(value, bool)
            else f"{key.replace('_', ' ')} {value}"
            for key, value in record["settings"].items()
        )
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
            f"horizontal to 1 vertical below 1.52 m ({settings['section_m2']:g} m2 a metre, on "
            f"its ground length), each pit {settings['pit_width_m']:g} m square and "
            f"{settings['pit_depth_m']:g} m deep. Channel samples "
            f"{settings['sample_in_ground_m']:g} m long across the ground tested and "
            f"{settings['sample_background_m']:g} m in background, one per pit. Costs: "
            + (
                "the declared prices (designs.trenches.costs)."
                if record.get("costs_declared")
                else "none, as the specification declares no price."
            )
        )
    access = record.get("access")
    if access:
        rules = []
        if access.get("no_go"):
            names = ", ".join(layer["name"] for layer in access["no_go"])
            rules.append(f"touches no no-go area of {names}")
        if access.get("tracks"):
            tracks = access["tracks"]
            rules.append(f"comes within {tracks['max_distance_m']:g} m of a track of "
                         f"{tracks['name']}")  # fmt: skip
        statements.append(
            f"Access (designs.search.access): every trench's dug stretch {' and '.join(rules)}: "
            f"{access['basis']}"
        )
    terrain = record.get("site_terrain")
    if terrain:
        statements.append(
            f"Site terrain (designs.search.site_terrain): {Path(terrain['path']).name}, heights on "
            f"{terrain['vertical_datum']}, is the ground the trenches are laid and dug on wherever "
            f"it covers, the extent's terrain elsewhere: {terrain['basis']}"
        )
    statements += [
        "Programme: the best trench of each ground that reaches the surface (target volumes, "
        "near misses and undecided volumes, and shared surface anomalies), ranked by the "
        "information its channel samples would give about the competing interpretations, then "
        "by its expected target metres; a ground whose best trench is one already chosen shares "
        "it. Only target volumes are targets.",
        "Trenches drawn: every programme trench in the shared standard's one proposed-trench "
        f"colour ({color_ramps.PROPOSED_TRENCH_COLOUR}), labelled with its id, its volume's other "
        "options dashed in that colour. A trench's profile draws the run's persistence cell for "
        "cell along it, each column's uppermost ground cell drawn up to the ground as the "
        "calculation reads it, at true scale.",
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
    held = [
        *(["proposed trenches and their ends with WGS 84 longitude and latitude"]
          if S.trench_designs else []),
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
                ", and the deposit bodies the deposit-body trenches test."
                if len(drill_package_bodies.trench_bodies(S))
                else "."
            )
        )
    statements += drill_package_bodies.dimensions_method(S, "trenches")
    return statements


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
) -> dict[str, Any]:
    """The package's values, its Methods statements and every file it read."""

    from pypdf import PdfReader

    S = D.scene
    return {
        "run": str(S.run),
        "run_id": S.run_id,
        "spec": str(S.spec_path),
        "settings": S.settings.model_dump(mode="json"),
        "trenches": [
            {
                "name": t["name"],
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
        "notes": S.notes,
        "methods": statements,
        "inputs": drill_package_outputs.inputs(S),
    }
