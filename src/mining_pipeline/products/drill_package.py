"""A drill design package from a finished drill calculation: one PDF with a PNG of every page and
the standard outputs of every package beside them (``products.drill_package_outputs``).

Pages, in order: a summary (opening with the target model's test against the drilled holes
where they falsify it, ``drill_model_test``, and with the tier of the near-miss holes it proposes
beside its target holes or of the near-miss or best exploration holes it proposes in their place,
``package_tiers``, saying why no target hole was designed where none was, and naming each
programme hole in one line), one design page per programme hole, the design table,
the blind back-test
where the run made one (``drill_backtest_page``), the plan, the long
sections (``drill_package_long``: along the IP lines and through the target volumes no line
passes over), each on a page of chargeability, one of resistivity and one of magnetic
susceptibility, a joint 3-D model's panel below the line's 2.5-D panel on the first two, a vertical section along every drawn hole and Pareto-optimal option, the logs of
the drilled holes near the targets, and the Methods and Sources sheets. With ``hole_data`` each
drawn hole also gets a folder of the data it was read from; with a second run, a comparison page
and table say what changed.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

import matplotlib
import matplotlib.pyplot as plt
import matplotlib.ticker
import numpy as np
import pandas as pd
from shapely.geometry import Point

from mining_pipeline.core.drilling.collar_sites import SITE_FIELDS, marked, site_words
from mining_pipeline.core.drilling.contracts import TrajectorySearch
from mining_pipeline.core.drilling.hole_tiers import DEPOSIT_BODY, TARGET
from mining_pipeline.core.drilling.information import information_words
from mining_pipeline.core.drilling.package_models import num, text, vertical
from mining_pipeline.core.drilling.package_scene import (
    LOG_WORDS,
    PackageScene,
    composite_words,
    fmt_q,
    log_text,
    logged_near,
    quantiles,
)
from mining_pipeline.core.drilling.package_tiers import (
    NO_TARGET_ALONG,
    NOT_TARGET_NOTE,
    body_size_lines,
    chance,
    crossing_chance,
    expected_target,
    field_status,
    field_words,
    meets_no_target,
    programme_heading,
    targeted,
    tier_status,
    tier_target,
    unsited_note,
)
from mining_pipeline.core.drilling.package_trenches import drill_view
from mining_pipeline.products import (
    drill_model_test,
    drill_package_bodies,
    drill_package_contingent,
    drill_package_outputs,
    drill_package_trenches,
    package_outputs,
    sheet_package,
)
from mining_pipeline.products import package_frame as frame
from mining_pipeline.products.drill_backtest_page import backtest_figure, read_backtest
from mining_pipeline.products.drill_package_contingent import design_stage
from mining_pipeline.products.drill_package_hole_section import section_figure, toe_spread
from mining_pipeline.products.drill_package_ip import (
    ip_reading_facts,
    quote_joint_models,
    write_joint_cells,
)
from mining_pipeline.products.drill_package_joint import joint_facts, take_joint_models
from mining_pipeline.products.drill_package_long import (
    appendix_sheets,
    long_sections,
    notes_sheets,
)
from mining_pipeline.products.drill_package_plan import plan_figure
from mining_pipeline.products.drill_package_sections import (
    A4L,
    COMPOSITE_CMAP,
    PackageDrawing,
    build_norms,
    palette_name,
    prepare_drawing,
    section_for,
    take_section_magnetics,
)
from mining_pipeline.products.drill_package_tiers import programme_hole_line, tier_summary_lines
from mining_pipeline.products.package_pages import fitted_text_page, table_pages, text_pages
from mining_pipeline.strict_json import write_json

__all__ = ["write_package"]

# The columns of a hole's values along it, as the hole data folder names them.
ALONG_COLUMNS = {
    "along_hole_m": "Along hole (m)",
    "vertical_m": "Vertical depth below collar (m)",
    "easting": "Easting (m)",
    "northing": "Northing (m)",
    "rl_m": "Elevation RL (m)",
    "ip_line": "IP line read",
    "ip_offset_m": "Distance from IP line (m)",
    "chargeability_mv_v": "Chargeability (mV/V)",
    "resistivity_ohm_m": "Resistivity (ohm m)",
    "ip_cell_status": "IP cell status",
    "ip_doi_index": "IP DOI index",
    "susceptibility_si": "Magnetic susceptibility (SI)",
    "magnetic_doi_index": "Magnetic DOI index",
    "persistence": "Target persistence (share of realisations)",
    "belief": "Combined belief in target",
    "target_volume": "Target volume",
    "rock_class": "Predicted rock",
    "rock_share": "Share of geological models",
}
IP_READING_COLUMNS = (
    "reading",
    "x_a",
    "x_b",
    "x_m",
    "x_n",
    "remote_b",
    "remote_n",
    "separation_m",
    "pseudo_x_m",
    "pseudo_depth_m",
    "pseudo_easting",
    "pseudo_northing",
    "vp_mv",
    "iab_ma",
    "r_ohm",
    "rho_a_ohm_m",
    "r_predicted_ohm",
    "rho_a_predicted_ohm_m",
    "r_uncertainty_ohm",
    "m_mv_v",
    "m_predicted_mv_v",
    "m_uncertainty_mv_v",
    "use_dc",
    "use_ip",
    "qc_reason",
)
IP_RECORD_KEYS = (
    "line_id",
    "array",
    "readings",
    "electrodes",
    "electrode_spacing_m",
    "max_separation_m",
    "mesh",
    "dc",
    "ip",
    "depth_of_investigation",
    "settings",
    "source_file",
)
MAGNETIC_CELL_FIELDS = (
    "susceptibility_si",
    "susceptibility_si_ensemble_min",
    "susceptibility_si_ensemble_median",
    "susceptibility_si_ensemble_max",
    "sensitivity_doi_index",
    "doi_index",
    "sensitivity",
    "depth_below_surface_m",
)
MAGNETIC_READING_COLUMNS = (
    "easting_m",
    "northing_m",
    "gps_altitude_m",
    "terrain_m",
    "agl_m",
    "observed_nt",
    "predicted_nt",
    "residual_nt",
    "uncertainty_nt",
    "levelled_nt",
    "igrf_total_nt",
    "igrf_inclination_deg",
    "igrf_declination_deg",
)
MAGNETIC_CELL_REACH_M = 200.0


def write_package(
    S: PackageScene,
    out: Path,
    *,
    compare_run: Path | None = None,
    provenance: tuple[Any, Any] = ((), ()),
    background=None,
) -> dict[str, Any]:
    """Draw the package of a loaded scene into ``out/package``; returns its facts.

    The package draws the run's holes; its trenches are the trench package's
    (``products.trench_package``), which the summary names. ``provenance`` is the package's
    lineage, its run records and source files (``package_layers.package_lineage``), for its
    Sources sheets and sources list. ``background``, a ``satellite_background.Background``, lies
    faded under the plans.
    """

    # The pages are only saved, never shown; an interactive backend would also fail in a worker
    # thread or a process without a display.
    matplotlib.use("Agg")
    folder = Path(out) / package_outputs.FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    trench_line = drill_package_trenches.trench_package_line(S, _wrap)
    names = [t["name"] for t in S.trench_designs if t["programme"]]
    trenched = (
        {"package": drill_package_trenches.trench_package_name(S), "trenches": names}
        if names
        else None
    )
    S = drill_view(S)
    D = prepare_drawing(S)
    D.background = background
    sections = {d["name"]: section_for(D, d) for d in S.designs}
    longs = long_sections(D)
    take_section_magnetics(D, list(sections.values()), [ls.sec for ls in longs])
    take_joint_models(D, list(sections.values()), longs)
    quote_joint_models(D)
    build_norms(D, [*sections.values(), *(ls.sec for ls in longs)])

    stem = S.stem
    package_stem = f"{stem}_Drill_Design_Package"
    table, survey, along = design_rows(S)
    tested = drill_model_test.read_target_test(S.design_root / "07_holdout")
    if tested is not None and len(table):
        table = table.assign(
            target_model_verdict=tested["verdict"],
            targets_supported=drill_model_test.supported(tested),
        )
    # The tables keep the names the design pages give them.
    tables: dict[str, tuple[pd.DataFrame, str]] = {}
    if S.designs:
        tables = {
            f"{stem}_Design_Table": (table, "utf-8-sig"),
            f"{stem}_Design_Survey_10m": (survey, "utf-8"),
            f"{stem}_Design_Along_Hole": (along, "utf-8"),
            f"{stem}_Design_Expected_Intervals": (
                pd.DataFrame([i for d in S.designs for i in d["intervals"]]),
                "utf-8-sig",
            ),
        }
    tables.update(drill_package_contingent.plan_tables(S))
    bodies = drill_package_bodies.hole_bodies(S)
    if len(bodies):
        tables[f"{stem}_Deposit_Bodies_Tested"] = (bodies, "utf-8-sig")
    near = logged_near(S)
    comparison = compare_runs(S, compare_run) if compare_run is not None else None

    title = (
        f"{S.title}: {'drill design' if S.designs else 'drilling evidence'} package "
        f"(run {S.run_id}{', ' + S.variant_label if S.variant else ''})"
    )
    pages = [
        (fig, f"{stem}_Summary_{i + 1}.png")
        for i, fig in enumerate(text_pages(title, summary_lines(S, trench_line, tested)))
    ]
    for d in [d for d in S.designs if d["programme"]]:
        # The page title holds only the hole's name, so a long label cannot run off the page; the
        # full label opens the page body. Each hole's design stands on one page (the owner's
        # decision of 3 December 2026).
        design = fitted_text_page(
            f"{S.title}: {d['name']} - design{S.at}",
            [d["label"] + S.at, *drill_model_test.design_lines(tested), "", *design_lines(S, d)],
            size=6.8,
        )
        pages.append((design, f"{stem}_Design_{d['name']}.png"))
    table_figures = design_table_pages(S, table) if len(table) else []
    pages += [
        (fig, f"{stem}_Design_Table" + (f"_{i + 1}" if len(table_figures) > 1 else "") + ".png")
        for i, fig in enumerate(table_figures)
    ]
    if comparison is not None and compare_run is not None:
        tables[f"{stem}_Run_Comparison"] = (comparison, "utf-8-sig")
        figures = comparison_pages(S, comparison, compare_run)
        pages += [
            (fig, f"{stem}_Run_Comparison" + (f"_{i + 1}" if len(figures) > 1 else "") + ".png")
            for i, fig in enumerate(figures)
        ]
    bodies_page = drill_package_bodies.hole_bodies_page(S, bodies)
    if bodies_page is not None:
        heading, columns, rows, note = bodies_page
        figures = table_pages(heading, columns, rows, size=6.0, subtitle=note)
        pages += [
            (fig, f"{stem}_Deposit_Bodies" + (f"_{i + 1}" if len(figures) > 1 else "") + ".png")
            for i, fig in enumerate(figures)
        ]
    backtest = read_backtest(S.design_root / "07_holdout")
    if backtest is not None:
        tables.update(backtest.tables(stem))
        page = backtest_figure(backtest, f"{S.title}: blind back-test{S.at}")
        pages.append((page, f"{stem}_Backtest.png"))
    makers: list[tuple[Callable[[], Any], str]] = [(lambda: plan_figure(D), f"{stem}_Plan.png")]
    if S.structure is not None:
        from mining_pipeline.products.drill_package_structure import structure_figure

        makers.append((lambda: structure_figure(D), f"{stem}_Structure.png"))
    paged = [d for d in S.designs if _paged(S, d)]
    makers += notes_sheets(D, longs, stem, holes=bool(paged))
    makers += [
        (lambda d=d: section_figure(D, d, sections[d["name"]]), f"{stem}_Section_{d['name']}.png")
        for d in paged
    ]
    log_figures = log_pages(D, near)
    sheets = [sheet_package.Sheet(name, lambda fig=fig: fig) for fig, name in pages]
    sheets += [sheet_package.Sheet(name, maker) for maker, name in makers]
    sheets += [
        sheet_package.Sheet(
            f"{stem}_Log_{'_'.join(h['hole_id'] for h, _ in near[3 * i : 3 * i + 3])}.png",
            lambda fig=fig: fig,
        )
        for i, fig in enumerate(log_figures)
    ]
    sheets += [sheet_package.Sheet(name, maker) for maker, name in appendix_sheets(D, longs, stem)]
    sheets += drill_package_outputs.closing_sheets(D, provenance, package_stem)
    pdf_path = folder / f"{package_stem}.pdf"
    # The drill package's sheets carry their own names and the run's resolution; the closing
    # sheets take the area's name before theirs.
    records = sheet_package.write_sheets(
        sheets,
        folder,
        pdf_path,
        file_name=lambda index, sheet: (
            sheet.name if sheet.name.endswith(".png") else f"{stem}_{sheet.name}.png"
        ),
        dpi=S.settings.dpi,
    )
    png = [record["file"] for record in records]

    hole_data = (
        write_hole_data(S, folder / "Hole_Data", table, survey, along)
        if S.settings.hole_data
        else []
    )
    gpkg_layers = drill_package_outputs.write_outputs(
        D, folder, package_stem, table=table, survey=survey, tables=tables, files=provenance[1]
    )
    facts = package_facts(D, pdf_path, png, gpkg_layers, hole_data, trench_package=trenched)
    facts["target_model_test"] = drill_model_test.facts(tested)
    facts["joint_ip_models"] = joint_facts(D, longs, list(sections.values()))
    if background is not None:
        facts["background"] = background.record()
    write_json(folder / f"{package_stem}_Facts.json", facts)
    package_outputs.write_index(folder, package_stem, project=S.title, package="drill design")
    return facts


# ---- tables --------------------------------------------------------------------------------------
def design_rows(S: PackageScene):
    """The design table, the 10 m planned survey and the run's models along every design."""

    rows, survey, along = [], [], []
    for d in S.designs:
        row, dip = d["row"], d["dip"]
        e, n, z = d["collar"]
        rank = int(num(row.get("programme_rank", 0)))
        if d["tier"] != TARGET:
            status = tier_status(d)
        elif not d["programme"]:
            status = "Pareto-optimal option"
        elif S.settings.declared:
            status = f"compared hole {rank}"
        else:
            status = f"programme hole {rank} ({row.get('stage', '')})"
        record = {
            "drill_hole_id": d["name"] if d["programme"] else "",
            "run_hole_id": d["run_hole_id"],
            "design_id": d["design_id"],
            "stage": design_stage(d),
            "status": status,
            "field_status": field_status(d, S.settings.field_approved),
            "tier": d["tier"],
            "body_id": d["row"].get("body_id") if d["tier"] == DEPOSIT_BODY else None,
            "pareto_optimal": d["pareto"],
            "target_volume": d["volume"]["name"] if d["volume"] else "",
            "region_id": d["region_id"],
            "easting": round(e, 1),
            "northing": round(n, 1),
            "rl_m": round(z, 1),
            "latitude": round(d["lat"], 6),
            "longitude": round(d["lon"], 6),
            "azimuth_grid_deg": round(d["azimuth_grid"], 1),
            "grid_convergence_deg": round(d["convergence"], 2),
            "azimuth_true_deg": round(d["azimuth_true"], 2),
            "magnetic_declination_deg": round(d["declination"], 2),
            "azimuth_magnetic_deg": round(d["azimuth_magnetic"], 2),
            "dip_deg": dip,
            "planned_depth_m": d["length"],
            "extension_depth_m": num(row.get("extension_depth_m")),
            "end_vertical_depth_m": round(float(vertical(d["length"], dip)), 1),
            "end_easting": round(float(d["e"][-1]), 1),
            "end_northing": round(float(d["n"][-1]), 1),
            "end_rl_m": round(float(d["z"][-1]), 1),
            "hit_fraction": round(num(row.get("hit_fraction")), 3),
            "crossing_chance": round(crossing_chance(row), 3),
            "expected_target_m": round(num(row.get("expected_target_m")), 1),
            **drill_package_outputs.value_of(d),
        }
        # Where a near-miss or best exploration hole passes through the ground it is aimed at.
        for name in ("ground_from_m", "ground_to_m"):
            value = num(row.get(name))
            record[name] = round(value, 1) if np.isfinite(value) else None
            record[name.replace("_m", "_vertical_m")] = (
                round(float(vertical(value, dip)), 1) if np.isfinite(value) else None
            )
        for name, values in (("entry", d["entry"]), ("exit", d["exit"])):
            for q, value in zip((10, 50, 90), values, strict=True):
                record[f"{name}_along_m_p{q}"] = value
                record[f"{name}_vertical_m_p{q}"] = (
                    round(float(vertical(value, dip)), 1) if np.isfinite(value) else None
                )
                record[f"{name}_rl_m_p{q}"] = (
                    round(z - float(vertical(value, dip)), 1) if np.isfinite(value) else None
                )
        for q, value in zip((10, 50, 90), d["target_m"], strict=True):
            record[f"target_m_p{q}"] = value
        extra = [
            *(k for k in row if str(k).startswith("deviated_")),
            "toe_lateral_spread_p90_m",
            "aim_measure",
            "aim_m",
            "path_aim_peak",
            "expected_true_width_m",
            "information_gain_nats",
            "utility_median",
            "top_k_share",
            "terrain_slope_deg",
            *SITE_FIELDS,
        ]
        for key in extra:
            if key in row:
                record[key] = row[key]
        record.update(
            expected_minerals=d["minerals_short"],
            expected_values=d["values_short"],
            what_it_should_cut=" ".join(d["expect"]),
            purpose=d["purpose"],
        )
        rows.append(record)
        for x in np.arange(0.0, d["length"] + 0.1, 10.0):
            k = int(np.argmin(np.abs(d["md"] - x)))
            survey.append(
                {
                    "design": d["name"],
                    "run_hole_id": d["run_hole_id"],
                    "depth_m": x,
                    "easting": round(float(d["e"][k]), 2),
                    "northing": round(float(d["n"][k]), 2),
                    "rl_m": round(float(d["z"][k]), 2),
                    "vertical_depth_m": round(z - float(d["z"][k]), 2),
                    "azimuth_grid_deg": d["azimuth_grid"],
                    "azimuth_true_deg": round(d["azimuth_true"], 2),
                    "azimuth_magnetic_deg": round(d["azimuth_magnetic"], 2),
                    "dip_deg": dip,
                }
            )
        v = d["values"]
        names = [source.line_id for source in d.get("ip_sources") or S.ip_lines]
        status = np.where(
            v["ip_at_bound"],
            "held at an inversion bound (not resolved)",
            np.where(v["ip_unknown"], "outside the electrode spread (not resolved)", ""),
        )
        along.append(
            pd.DataFrame(
                {
                    "design": d["name"],
                    "run_hole_id": d["run_hole_id"],
                    "along_hole_m": d["md"],
                    "vertical_m": vertical(d["md"], dip),
                    "easting": d["e"],
                    "northing": d["n"],
                    "rl_m": d["z"],
                    "ip_line": [names[k] if k >= 0 else "" for k in v["ip_pick"]],
                    "ip_offset_m": np.where(np.isfinite(v["ip_offset"]), v["ip_offset"], np.nan),
                    "chargeability_mv_v": v["charge_q"],
                    "resistivity_ohm_m": v["rho_q"],
                    "ip_cell_status": status,
                    "ip_doi_index": v["doi_ip_index"],
                    "susceptibility_si": v.get("chi"),
                    "magnetic_doi_index": v.get("mag_doi"),
                    "persistence": v["persistence"],
                    "belief": v["belief"],
                    "target_volume": [
                        S.volume_by_rank[int(r)]["name"] if r > 0 else ""
                        for r in np.nan_to_num(v["region"])
                    ],
                    "rock_class": [S.class_names[int(c)] if c >= 0 else "" for c in v["geo_class"]],
                    "rock_share": v["geo_share"],
                }
            )
        )
    return (
        pd.DataFrame(rows),
        pd.DataFrame(survey),
        pd.concat(along, ignore_index=True) if along else pd.DataFrame(),
    )


def _paged(S: PackageScene, d: dict) -> bool:
    """Whether a drawn design has a section page of its own: a programme or declared hole, or one
    a contingent plan names. A Pareto-optimal option no plan names is a row of the tables and a
    trace on the plan and long sections, as the owner asked that a package draw no figure a
    proposed hole does not need (17 November 2026)."""

    return bool(d["programme"] or drill_package_contingent.contingent_role(S, d))


def design_table_pages(S: PackageScene, table: pd.DataFrame) -> list:
    def triple(r, name):
        return [
            r[f"{name}_p{q}"] if r[f"{name}_p{q}"] is not None else math.nan for q in (10, 50, 90)
        ]

    rows = []
    for r in table.to_dict("records"):
        rows.append(
            {
                "hole": (f"{marked(hole, r)}\n" if (hole := text(r["drill_hole_id"])) else "")
                + marked(r["design_id"], r),
                "status": f"{r['status']}\nfield: {r['field_status']}",
                "target": tier_target(r),
                "collar": f"E {r['easting']:.1f} N {r['northing']:.1f} RL {r['rl_m']:.1f}",
                "azimuth": f"{r['azimuth_grid_deg']:.0f} grid / {r['azimuth_true_deg']:.1f} true / {r['azimuth_magnetic_deg']:.1f} mag",
                "geometry": f"dip {r['dip_deg']:.0f}, {r['planned_depth_m']:.0f} m ({r['end_vertical_depth_m']:.0f} m vertical)"
                + (
                    f"; extension to {extension:.0f} m"
                    if (extension := num(r.get("extension_depth_m"))) > r["planned_depth_m"]
                    else ""
                ),
                "hit": f"{r['crossing_chance']:.2f}",
                "entry": f"{fmt_q(triple(r, 'entry_along_m'), '.1f')} along; {fmt_q(triple(r, 'entry_vertical_m'), '.1f')} vertical",
                "exit": f"{fmt_q(triple(r, 'exit_along_m'), '.1f')} along; {fmt_q(triple(r, 'exit_vertical_m'), '.1f')} vertical",
                "minerals": r["expected_minerals"],
                "values": r["expected_values"],
                "class": drill_package_outputs.class_cell(S, r),
            }
        )
    valued = "value_of_information_usd" in table
    columns = [
        ("Hole / design", 0.07, "hole"),
        ("Status", 0.07, "status"),
        ("Target volume", 0.07, "target"),
        (f"Collar (EPSG:{S.epsg})", 0.085, "collar"),
        ("Azimuth", 0.08, "azimuth"),
        ("Dip, depth", 0.07, "geometry"),
        ("Chance of crossing", 0.04, "hit"),
        ("Entry p10/p50/p90 (m)", 0.09, "entry"),
        ("Exit p10/p50/p90 (m)", 0.09, "exit"),
        ("Expected minerals", 0.085 if valued else 0.13, "minerals"),
        ("Expected values (target zone; soil over it)", 0.12 if valued else 0.175, "values"),
        *(
            [
                (
                    "Class; target, mean (P10-P90); information; cost, USD M"
                    + ("; days on each rig" if "rig_time_by_rig" in table else ""),
                    0.09,
                    "class",
                )
            ]
            if valued
            else []
        ),
    ]
    subtitle = (
        (
            f"Targets and designs at {S.variant_label} (sensitivity variant {S.variant}). "
            if S.variant
            else ""
        )
        + (
            "The compared holes, in the order given. "
            if S.settings.declared
            else "Programme holes first, then the Pareto-optimal design options by the run's median utility. "
        )
        + "Entry and exit along the hole and in vertical depth below the collar. Chance of crossing: the share of "
        "plausible realisations in which the hole meets the target, over its deviated paths where the run forecast "
        "them; for a deposit-body hole, the share of its deviated paths that run the minimum target metres through "
        "the body's own cells. Field: approved by the field team, a candidate, or blocked where its site "
        "breaks a limit. Full columns in the CSV."
        + (NOT_TARGET_NOTE if (table["tier"] != TARGET).any() else "")
        + (f"\n{drill_package_outputs.CLASS_NOTE}" if valued else "")
        + (f" {drill_package_outputs.RIG_DAYS_NOTE}" if "rig_time_by_rig" in table else "")
        + (f"\n{footnote}" if (footnote := unsited_note(S.designs)) else "")
    )
    return table_pages(
        f"{S.title}: design table (run {S.run_id}{', ' + S.variant_label if S.variant else ''})",
        columns,
        rows,
        size=6.0,
        subtitle=subtitle,
    )


def _wrap(text: str, indent: str = "  ") -> list[str]:
    return textwrap.wrap(text, 150, initial_indent=indent, subsequent_indent=indent + "  ")


def _cells(values) -> str:
    """Quantiles in fixed columns, '-' where the hole never meets the target."""

    return "  ".join(f"{v:7.1f}" if np.isfinite(v) else f"{'-':>7}" for v in values)


def design_lines(S: PackageScene, d: dict) -> list[str]:
    """A hole's design page below its label: what it tests (and a deposit-body hole's body), the
    deposit-hypothesis bodies its planned path crosses, its class and value, its collar and survey, its predicted target interval, what it should cut, its
    expected intervals and the drilled holes nearest it. How the values along the hole are read
    is the Methods' (``drill_package_outputs.methods``), said once for every hole."""

    e, n, z = d["collar"]
    row, dip = d["row"], d["dip"]
    value = drill_package_outputs.value_of(d)
    role = drill_package_contingent.contingent_role(S, d)
    body = body_size_lines(S, d, _wrap)
    crossed = drill_package_bodies.crossing_lines(S, d, _wrap)
    out = [
        "PURPOSE",
        *_wrap(d["purpose"]),
        *(["", *body] if body else []),
        *(["", *crossed] if crossed else []),
        "",
        *(
            [
                "CLASS AND VALUE",
                *_wrap(drill_package_outputs.value_words(value)),
                *(_wrap(rated) if (rated := _rated(S, d)) else []),
                "",
            ]
            if value
            else []
        ),
        *(["CONTINGENT PLAN", *_wrap(role), ""] if role else []),
        "COLLAR AND SURVEY",
        f"  collar E {e:.1f}  N {n:.1f}  RL {z:.1f} m ({S.vertical_datum})   {d['lat']:.6f} N {d['lon']:.6f} E   EPSG:{S.epsg}",
        f"  azimuth {d['azimuth_grid']:.1f} grid / {d['azimuth_true']:.1f} true / {d['azimuth_magnetic']:.1f} magnetic   "
        f"(grid convergence {d['convergence']:.2f}, magnetic declination {d['declination']:.2f}, IGRF-14 "
        f"{S.settings.declination_date.isoformat()})",
        f"  dip {dip:.0f}   length {d['length']:.0f} m   end of hole E {d['e'][-1]:.0f} N {d['n'][-1]:.0f} RL {d['z'][-1]:.0f} "
        f"({vertical(d['length'], dip):.0f} m vertical)   core {S.spec['designs']['search'].get('core_size', '')}   "
        f"rig {text(row.get('rig')) or 'none of the declared rigs'}   "
        f"terrain slope {num(row.get('terrain_slope_deg')):.1f} deg",
        *(_wrap(extended) if (extended := _extension(S, d)) else []),
        *(_wrap(sited) if (sited := site_words(row)) else []),
        *_wrap(field_words(d, S.settings.field_approved)),
        *(_wrap(footnote) if (footnote := unsited_note([d])) else []),
        "",
        *interval_lines(d, getattr(S, "interpretations", None)),
        "",
        "WHAT IT SHOULD CUT",
    ]
    for line in d["expect"]:
        out += textwrap.wrap(line, 150, initial_indent="  - ", subsequent_indent="    ")
    out += ["", "EXPECTED INTERVALS                 along the hole   vertical"]
    for item in d["intervals"]:
        out += textwrap.wrap(
            f"{item['kind']:15s} {item['from_m']:7.1f}-{item['to_m']:6.1f} m   {item['vertical_from_m']:5.1f}-"
            f"{item['vertical_to_m']:5.1f} m   {item['statement']}: {item['values']}",
            150,
            initial_indent="  ",
            subsequent_indent="      ",
        )
    if d["nearest"]:
        out += ["", "NEAREST DRILLED HOLES (log pages at the end)"]
        quoted = (
            "pyrite (Fe)",
            "chalcopyrite (Cu)",
            "sphalerite (Zn)",
            "galena (Pb)",
            "molybdenite (Mo)",
            "magnetite (Fe oxide)",
            "hematite (Fe oxide)",
            "limonite (Fe oxide)",
        )
        for item in d["nearest"]:
            h = item["hole"]
            facts = S.hole_facts[h["hole_id"]]
            logged = ", ".join(
                f"{k} {a:.0f}-{b:.0f} m" for k, (a, b) in facts["spans"].items() if k in quoted
            )
            out += _wrap(
                f"{h['hole_id']}: {item['distance']:.0f} m {item['direction']} of the target zone's middle, {h['length']:.1f} m; "
                f"{item['best']}" + (f"; logged {logged}" if logged else "") + "."
            )
    return out


def _extension(S: PackageScene, d: dict) -> str:
    """A design page's contingent extension: how much farther a hole stopped short of its
    ground's bounding sphere (``planning.search_region``'s ``extension_depth_m``) may be drilled,
    at the hole-value run's cost per metre where the package was given one; nothing where it
    runs to the sphere."""

    extension = num(d["row"].get("extension_depth_m"))
    if not extension > d["length"]:
        return ""
    more = extension - d["length"]
    facts = getattr(S, "hole_value_facts", None) or {}
    rate = num(((facts.get("drilling") or {}).get("cost_per_m") or {}).get("value"))
    cost = f", USD {more * rate / 1e3:,.1f} k" if np.isfinite(rate) else ""
    tail = float(S.spec["designs"]["search"].get("tail_m", TrajectorySearch.tail_m))
    return (
        f"Contingent extension: on to {extension:.0f} m (+{more:.0f} m{cost}), past the whole "
        "ground around the body, where the core at the planned end is still mineralised or "
        f"altered; the planned length stops {tail:.0f} m past the body's exit or where the "
        "geophysical models stop seeing, whichever is deeper."
        if d["tier"] == DEPOSIT_BODY
        else f"Contingent extension: on to {extension:.0f} m (+{more:.0f} m{cost}) where the "
        "core at the planned end asks for it."
    )


def _rated(S: PackageScene, d: dict) -> str:
    """A design page's value of the hole at each base rate (``drill_package_outputs.rate_words``)
    from its row of the hole-value run."""

    row = d["row"].get("value")
    if not isinstance(row, dict):
        return ""
    facts = getattr(S, "hole_value_facts", None) or {}
    return drill_package_outputs.rate_words(row, facts.get("base_rate"))


def interval_lines(d: dict, interpretations: dict | None = None) -> list[str]:
    """A design page's predicted target interval: the table of entry, exit and metres in the
    target with the hit fractions, or, where no plausible model makes a target along the hole,
    one line saying so in place of a table of dashes and noughts. Its information gain is worded
    against the run's ``interpretations`` (``PackageScene.interpretations``) where it records
    their entropy, and a hole no realisation's target meets says its gain is all in the rock
    classes its log would read, because no bin of it is ever predicted on target."""

    row, dip = d["row"], d["dip"]
    entry, exit_, metres = d["entry"], d["exit"], d["target_m"]
    gain = information_words(row.get("information_gain_nats"), ".2f", **(interpretations or {}))
    spread = toe_spread(row)
    if meets_no_target(row):
        return _wrap(
            f"PREDICTED TARGET INTERVAL: none - {NO_TARGET_ALONG} (chance of meeting target "
            f"{chance(row):.2f}); {gain}; with no realisation's target on its path, what its log "
            "tells apart is the rock classes it would cross" + (f"; {spread}" if spread else ""),
            "",
        )
    out = [
        "PREDICTED TARGET INTERVAL           p10      p50      p90",
        f"  entry, along the hole (m)     {_cells(entry)}",
        f"  entry, vertical (m)           {_cells([vertical(v, dip) for v in entry])}",
        f"  exit, along the hole (m)      {_cells(exit_)}",
        f"  exit, vertical (m)            {_cells([vertical(v, dip) for v in exit_])}",
        f"  metres in the target          {_cells(metres)}",
        f"  hit fraction {num(row.get('hit_fraction')):.3f}; "
        f"{expected_target(row.get('expected_target_m'), '.1f', 'in the target')}; {gain}",
    ]
    if np.isfinite(num(row.get("deviated_hit_fraction"))):
        out.append(
            f"  with drilling deviation: hit fraction {num(row['deviated_hit_fraction']):.3f}; entry p10/p50/p90 "
            f"{fmt_q(quantiles(row, 'deviated_entry_m'), '.1f')} m, exit {fmt_q(quantiles(row, 'deviated_exit_m'), '.1f')} m"
            + (
                f"; true width {fmt_q(quantiles(row, 'deviated_true_width_m'), '.1f')} m"
                if np.isfinite(num(row.get("deviated_true_width_m_p50")))
                else ""
            )
            + (f"; {spread}" if spread else "")
        )
    return out


def run_lines(S: PackageScene) -> list[str]:
    """The summary's opening: the run by its id (its folder is in the package's facts) and the
    frame of every page; its specification's file, named after the run, is with the sources."""

    variant = (
        f" Targets and designs at {S.variant_label}: sensitivity variant {S.variant} of the run."
    )
    return _wrap(
        f"Drill calculation run {S.run_id}.{variant if S.variant else ''} Every figure is drawn "
        "from this run's outputs and the models its specification names; the specification is "
        f"listed with the sources. Coordinates EPSG:{S.epsg}; elevations {S.vertical_datum}.",
        "",
    )


def summary_lines(
    S: PackageScene, trenches: list[str] | tuple[str, ...] = (), tested: dict | None = None
) -> list[str]:
    """The summary page's lines; ``trenches`` its lines on the run's trenches
    (``drill_package_trenches.trench_package_line``), and ``tested`` the run's target model
    against the null (``drill_model_test``), which opens the page where the holes falsify it."""

    verdict = drill_model_test.summary_lines(tested, _wrap)
    if drill_model_test.falsified(tested):
        out = [*verdict[1:], "", *run_lines(S)]
    else:
        out = run_lines(S) + verdict
    out += attainability_lines(S)
    if not S.designs:
        return (
            out
            + drill_package_trenches.why_lines(S, "WHY NO HOLE WAS DESIGNED", _wrap)
            + volume_lines(S)
            + [*trenches]
            + drill_package_trenches.evidence_lines(S, _wrap)
        )
    out += tier_summary_lines(S)
    out += volume_lines(S) + [*trenches]
    return out + programme_lines(S)


def attainability_lines(S: PackageScene) -> list[str]:
    """Whether the declared sources could reach the belief cutoff at all, as the run recorded
    it (``no_hole.attainability``); nothing for a run made before it was recorded."""

    attained = (S.no_hole or {}).get("attainability")
    if not attained:
        return []
    return ["", "CAN A TARGET BE REACHED", *_wrap(str(attained["statement"]))]


def volume_lines(S: PackageScene) -> list[str]:
    """The summary's account of the run's target volumes."""

    if not S.volumes:
        return []
    out = ["", "TARGET VOLUMES"]
    for v in S.volumes:
        r = v["row"]
        carried = ", ".join(f"{k} {'/'.join(ids)}" for k, ids in v["carried"].items())
        out += _wrap(
            f"{v['name']} ({v['region_id']}): centred E {r['centroid_easting']:.0f} N {r['centroid_northing']:.0f} RL "
            f"{r['centroid_elevation_m']:.0f}, {v['depth']:.0f} m below ground (RL p10-p90 {r['elevation_p10_m']:.0f}-"
            f"{r['elevation_p90_m']:.0f}); {len(v['cells'])} cells of {S.grid.cell:.0f} m ({r['volume_m3']:,.0f} m3); mean "
            f"persistence {r['persistence_mean']:.2f}, up to {r['persistence_max']:.2f}; mean belief {r['belief_mean']:.2f}; "
            f"sources supporting it: {', '.join(v['sources']) or '-'}"
            + (
                f"; {v['line'].line_id} station {v['station']:.0f}, {abs(v['offset']):.0f} m off the line"
                if v["line"]
                else ""
            )
            + "."
        )
        if v["geometry"]:
            g = v["geometry"]
            out += _wrap(
                f"Shape: {g.get('shape_class', g.get('shape', ''))}; spans {num(g.get('span_long_m')):.0f} x "
                f"{num(g.get('span_intermediate_m')):.0f} x {num(g.get('span_short_m')):.0f} m.",
                "    ",
            )
        if carried:
            out += _wrap(
                f"Outlined in {len(v['carried'])} of the run's {len(S.variants)} other {S.sets}: {carried}.",
                "    ",
            )
    return out


def programme_lines(S: PackageScene) -> list[str]:
    """The summary's account of the drawn holes, one line each, and the pages."""

    out: list[str] = []
    declared = bool(S.settings.declared)
    heading = programme_heading(S)
    out += [
        "",
        "COMPARED HOLES (declared in the specification; each scored on the ground it names, a target volume, near "
        "miss, deposit-hypothesis body or best exploration ground, exactly as the run's own designs there are)"
        if declared
        else heading,
    ]
    for d in [d for d in S.designs if d["programme"]]:
        out += _wrap(programme_hole_line(S, d))
    footnote = unsited_note(S.designs)
    if footnote:
        out += _wrap(footnote)
    logs = "; logs of the drilled holes near the targets with their composites" if S.holes else ""
    if declared:
        out += ["", "PAGES"]
        out += _wrap(
            "Design page for each compared hole; design table; plan; long sections along the IP lines the holes lie by, "
            "each on a page of chargeability, one of resistivity and one of magnetic susceptibility (a joint 3-D "
            "model drawn below the line's 2.5-D model where one holds the line); a "
            "vertical section along every compared "
            "hole (a. chargeability, b. resistivity, c. magnetic susceptibility, with the target volumes and the predicted "
            f"intervals){logs}."
        )
        return out
    options = [d for d in S.designs if not d["programme"]]
    in_programme = sum(d["pareto"] for d in S.designs if d["programme"])
    out += (
        []
        if not options and not in_programme
        else [
            "",
            f"PARETO-OPTIMAL DESIGN OPTIONS ({sum(d['pareto'] for d in S.designs)} in the run, {in_programme} of them in "
            "the programme)"
            + (
                ", WITH THE OTHER DESIGNS OF THE CONTINGENT PLANS"
                if not all(d["pareto"] for d in options)
                else ""
            ),
        ]
    )
    for d in options:
        value = drill_package_outputs.value_of(d)
        out.append(
            f"  {marked(d['design_id'], d['row'])}{'' if d['pareto'] else ' (contingent plan)'}: "
            f"E {d['collar'][0]:.0f} N "
            f"{d['collar'][1]:.0f}, az {d['azimuth_grid']:.0f}, dip "
            f"{d['dip']:.0f}, {d['length']:.0f} m; hit {num(d['row'].get('hit_fraction')):.2f}; entry p50 "
            f"{fmt_q(d['entry'][1:2], '.1f')} m, exit p50 {fmt_q(d['exit'][1:2], '.1f')} m"
            + (f"; {drill_package_outputs.value_brief(value)}" if value else "")
        )
    out += drill_package_contingent.contingent_plan_lines(S)
    out += ["", "PAGES"]
    out += _wrap(
        "Design page for each programme hole; design table; plan; long sections along the IP lines the holes lie by, "
        "each on a page of chargeability, one of resistivity and one of magnetic susceptibility (a joint 3-D "
        "model drawn below the line's 2.5-D model where one holds the line); a "
        "vertical section along every programme hole and every hole a contingent plan names (a. chargeability, b. "
        "resistivity, c. magnetic susceptibility, with the target volumes and the predicted intervals); the "
        f"Pareto-optimal options are listed above and drawn on the plan and long sections{logs}."
    )
    return out


# ---- logs ----------------------------------------------------------------------------------------
def log_pages(D: PackageDrawing, holes: list[tuple[dict, str]]) -> list:
    S = D.scene
    pages = []
    words = [
        (label, pattern, short, colour) for label, (pattern, short, colour) in LOG_WORDS.items()
    ]
    for start in range(0, len(holes), 3):
        chunk = holes[start : start + 3]
        rows = S.logged[S.logged.hole_id.isin([h["hole_id"] for h, _ in chunk])]
        texts = rows.text.map(log_text)
        present = [w for w in words if texts.str.contains(w[1], regex=True).any()]
        elements = [el for el in S.elements if el in D.composite_norms]
        fig = plt.figure(figsize=A4L)
        # An empty column parts one hole's logs from the next, none after the last, so the logs
        # fill the figure area less the depth axis, titles of three lines and upright tick labels.
        ratios = (([1.6] + [0.62] * len(elements) + [0.25]) * len(chunk))[:-1]
        grid = fig.add_gridspec(
            1, len(ratios), width_ratios=ratios, wspace=0.06,
            left=frame.LEFT + frame.x_room(frame.Y_AXIS_IN), right=frame.FIGURE_RIGHT,
            top=frame.CONTENT_TOP - frame.title_room(3, 6.5),
            bottom=frame.BOTTOM + frame.y_room(0.5),
        )  # fmt: skip
        deepest = max(h["length"] for h, _ in chunk) + 4
        classes_seen: set[str] = set()
        per = len(elements) + 2
        for i, (h, where) in enumerate(chunk):
            ax_rock = fig.add_subplot(grid[0, per * i])
            mine = S.logged[S.logged.hole_id == h["hole_id"]]
            width = 0.62 / max(1, len(present))
            for r in mine.to_dict("records"):
                cls = str(r["class_name"])
                classes_seen.add(cls)
                ax_rock.fill_between(
                    [0, 0.34],
                    num(r["from_m"]),
                    num(r["to_m"]),
                    color=D.class_colours.get(cls, "white"),
                    ec="black",
                    lw=0.3,
                    hatch="///" if cls not in D.class_colours else None,
                )
                text = log_text(r["text"])
                for j, (_, pattern, _, c) in enumerate(present):
                    if re.search(pattern, text):
                        ax_rock.fill_between(
                            [0.37 + width * j, 0.37 + width * (j + 0.85)],
                            num(r["from_m"]),
                            num(r["to_m"]),
                            color=c,
                            lw=0,
                        )
            ax_rock.set_xlim(0, 1)
            ax_rock.set_xticks([0.17, *(0.37 + width * (j + 0.42) for j in range(len(present)))])
            ax_rock.set_xticklabels(
                ["rock", *[s for _, _, s, _ in present]], fontsize=5, rotation=90
            )
            ax_rock.set_ylim(deepest, 0)
            ax_rock.tick_params(axis="y", labelsize=6)
            ax_rock.set_title(
                f"{h['hole_id']}\n{h['length']:.1f} m, vertical\n{where}", fontsize=6.5
            )
            if i == 0:
                ax_rock.set_ylabel("depth down the hole = vertical depth (m)", fontsize=7)
            for k, el in enumerate(elements):
                ax = fig.add_subplot(grid[0, per * i + 1 + k], sharey=ax_rock)
                norm = D.composite_norms[el]
                low, high = float(norm.vmin or 0.0), float(norm.vmax or 1.0)
                comps = S.composites[
                    (S.composites.hole_id == h["hole_id"]) & (S.composites.element == el)
                ]
                for r in comps.to_dict("records"):
                    value = num(r["value"])
                    if value > 0:
                        ax.fill_betweenx(
                            [num(r["from_m"]), num(r["to_m"])],
                            low,
                            min(value, high),
                            color=COMPOSITE_CMAP(norm(min(value, high))),
                            lw=0,
                        )
                raw = S.analyses[(S.analyses.hole_id == h["hole_id"]) & (S.analyses.element == el)]
                ax.plot(
                    raw.value.clip(lower=low),
                    (raw.from_m + raw.to_m) / 2,
                    "|",
                    color="black",
                    ms=3,
                    mew=0.6,
                )
                top = high
                if el in S.follow_up:
                    ax.axvline(S.follow_up[el], color="0.2", lw=0.7, ls="--")
                    top = max(top, 1.5 * S.follow_up[el])
                ax.set_xscale("log")
                ax.set_xlim(low, top)
                ax.xaxis.set_major_locator(matplotlib.ticker.LogLocator(numticks=3))
                ax.xaxis.set_minor_formatter(matplotlib.ticker.NullFormatter())
                best = comps.value.max() if len(comps) else math.nan
                unit = S.element_units.get(el, "")
                ax.set_title(
                    f"{el} {unit}\nmax {best:.3g}" if np.isfinite(best) else f"{el} {unit}",
                    fontsize=6,
                )
                ax.tick_params(labelsize=5, labelleft=False)
                ax.tick_params(axis="x", labelrotation=90)
                ax.grid(alpha=0.3)
        handles: list[Any] = [
            plt.Rectangle(
                (0, 0),
                1,
                1,
                fc=D.class_colours.get(c, "white"),
                ec="black",
                lw=0.3,
                hatch="///" if c not in D.class_colours else None,
                label=(
                    c.replace("_", " ")
                    if c in D.class_colours
                    else "other (the log names no rock class)"
                )
                + (f" ({S.unit_of_class[c]})" if c in S.unit_of_class else ""),
            )
            for c in sorted(classes_seen)
        ]
        handles += [
            plt.Rectangle((0, 0), 1, 1, color=c, label=f"{s} = {label}")
            for label, _, s, c in present
        ]
        handles += [
            plt.Line2D([], [], color="0.2", lw=0.7, ls="--", label="follow-up level of the run"),
            plt.Line2D([], [], marker="|", ls="", color="black", label="single analysis"),
        ]
        frame.stack(fig, frame.COLUMN, [frame.legend_block(handles, 5.8, frameon=False)])
        where = "near the target" if S.volumes else "in the analysis extent"
        heading = (
            f"rock and logged minerals from the register log; {', '.join(elements)} in "
            f"{composite_words(S)} (bars, {palette_name('concentration')}, log) with the "
            "single analyses (ticks)"
        )
        frame.heading(fig, [f"{S.title}: drilled holes {where};", heading])
        pages.append(fig)
    return pages


# ---- hole data -----------------------------------------------------------------------------------
def write_hole_data(
    S: PackageScene, folder: Path, table: pd.DataFrame, survey: pd.DataFrame, along: pd.DataFrame
) -> list[str]:
    """Per drawn hole, the values along it and the data they were read from: the IP sections and
    readings, the magnetic model cells near it and the readings inverted, the drilled holes, the
    run's predicted log and grades, its target volume and the soil stations."""

    import pyvista as pv
    from scipy.spatial import KDTree

    from mining_pipeline.core.drilling.package_models import magnetic_doi_field
    from mining_pipeline.core.magnetics.body_response import block_files

    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    names = {
        **ALONG_COLUMNS,
        "ip_doi_index": f"IP DOI index (<= {S.ip_doi_level:g} constrained)",
        "magnetic_doi_index": f"Magnetic DOI index (<= {S.mag_doi_level:g} constrained)",
    }
    summary, sheets = [], {}
    prefix = "Declared_" if S.settings.declared else ""
    for d in [d for d in S.designs if d["programme"]]:
        name, target = d["name"], folder / d["name"]
        target.mkdir()
        mine = along[along.design == name]
        readable = mine[list(names)].rename(columns=names)
        readable.to_csv(
            target / f"{name}_Values_Along_Hole_2.5m.csv", index=False, encoding="utf-8-sig"
        )
        intervals = pd.DataFrame(d["intervals"]).drop(columns=["run_hole_id"], errors="ignore")
        intervals.to_csv(
            target / f"{name}_Expected_Intervals.csv", index=False, encoding="utf-8-sig"
        )
        survey[survey.design == name].drop(columns=["run_hole_id"]).to_csv(
            target / f"{name}_Planned_Survey_10m.csv", index=False, encoding="utf-8-sig"
        )
        row = table[table.design_id == d["design_id"]].drop(columns=["run_hole_id"])
        row.T.reset_index().set_axis(["field", "value"], axis=1).to_csv(
            target / f"{name}_Design.csv", index=False, encoding="utf-8-sig"
        )
        lines = sorted(set(mine.ip_line.dropna()) - {""})
        for L in [L for L in S.ip_lines if L.line_id in lines]:
            cells = pd.read_parquet(L.path)
            members = tuple(f"_member_{n:02d}" for n in range(1, 100))
            cells[[c for c in cells.columns if not c.endswith(members)]].to_csv(
                target / f"IP_{L.line_id}_Section_Model_Cells.csv",
                index=False,
                encoding="utf-8-sig",
            )
            data = L.path.with_name(L.path.name.replace("_Model_", "_Data_"))
            if data.is_file():
                readings = pd.read_parquet(data)
                readings[[c for c in IP_READING_COLUMNS if c in readings]].to_csv(
                    target / f"IP_{L.line_id}_Readings.csv", index=False, encoding="utf-8-sig"
                )
            meta = L.path.with_name(L.path.name.replace("_Model_v01.parquet", "_Metadata_v01.json"))
            if meta.is_file():
                record = json.loads(meta.read_text(encoding="utf-8"))
                write_json(
                    target / f"IP_{L.line_id}_Inversion_Record.json",
                    {k: record[k] for k in IP_RECORD_KEYS if k in record},
                )
        write_joint_cells(S, d, target, MAGNETIC_CELL_REACH_M)
        path_points = mine[["easting", "northing", "rl_m"]].to_numpy(float)
        models = []
        for model_path in S.mag_paths:
            mesh = pv.read(model_path)
            centres = np.asarray(mesh.cell_centers().points, float)
            near = KDTree(path_points).query(centres)[0] <= MAGNETIC_CELL_REACH_M
            if not near.any():
                continue
            scope = model_path.parent
            sizes = np.asarray(
                mesh.compute_cell_sizes(length=False, area=False)["Volume"], float
            ) ** (1 / 3)
            fields = [f for f in MAGNETIC_CELL_FIELDS if f in mesh.cell_data]
            if magnetic_doi_field(mesh) not in fields:
                fields.append(magnetic_doi_field(mesh))
            cells = pd.DataFrame(
                {
                    "easting": centres[near, 0],
                    "northing": centres[near, 1],
                    "elevation_m": centres[near, 2],
                    "cell_size_m": sizes[near],
                    **{f: np.asarray(mesh.cell_data[f])[near] for f in fields},
                }
            )
            cells.dropna(subset=["susceptibility_si"]).to_csv(
                target
                / f"Magnetics_{scope.name}_Model_Cells_within_{MAGNETIC_CELL_REACH_M:.0f}m.csv",
                index=False,
                encoding="utf-8-sig",
            )
            residuals, record = block_files(model_path, "scalar")
            if residuals.is_file():
                readings = pd.read_parquet(residuals)
                readings[[c for c in MAGNETIC_READING_COLUMNS if c in readings]].to_csv(
                    target / f"Magnetics_{scope.name}_Readings_Inverted.csv",
                    index=False,
                    encoding="utf-8-sig",
                )
            if record.is_file():
                shutil.copy(record, target / f"Magnetics_{scope.name}_Inversion_Record.json")
            models.append(model_path.name)
        history = target / "Historical_Holes"
        history.mkdir()
        for table_name in ("Holes.csv", "Composites.csv", "Analyses.csv", "Logged_Classes.csv"):
            source = S.run / "01_holes" / table_name
            if source.is_file():
                pd.read_csv(source).to_csv(history / table_name, index=False, encoding="utf-8-sig")
        # The run's tables name a drawn hole by the run's own id; a declared hole's is its design id.
        key, wanted = "drill_hole_id", d["run_hole_id"]
        for kind in ("Predicted_Grades.csv", "Predicted_Logs.csv", "Predicted_Grade_Intervals.csv"):
            source = S.design_root / "06_designs" / f"{prefix}{kind}"
            if source.is_file():
                rows = pd.read_csv(source)
                if key in rows:
                    rows[rows[key].astype(str) == wanted].to_csv(
                        target / f"{name}_{kind}", index=False, encoding="utf-8-sig"
                    )
        region = d["region_id"]
        regions = S.regions[S.regions.region_id == region]
        regions.to_csv(target / f"Target_Zone_{region}.csv", index=False, encoding="utf-8-sig")
        if len(S.geometry):
            S.geometry[S.geometry.region_id == region].to_csv(
                target / f"Target_Zone_{region}_Geometry.csv", index=False, encoding="utf-8-sig"
            )
        if S.soil is not None:
            surface = target / "Surface_Geochemistry"
            surface.mkdir()
            S.soil.to_csv(surface / "Soil_Stations_Used.csv", index=False, encoding="utf-8-sig")
            pd.DataFrame(
                [{"element": el, "fence_ppm": v} for el, v in S.soil_fences.items()]
            ).to_csv(surface / "Anomaly_Fences.csv", index=False, encoding="utf-8-sig")
        summary.append(
            {
                "Hole": name,
                "Run": S.run_id,
                "Hole id in run": d["run_hole_id"] or d["design_id"],
                "Collar E": round(d["collar"][0], 1),
                "Collar N": round(d["collar"][1], 1),
                "Collar RL": round(d["collar"][2], 1),
                "Azimuth (grid)": round(d["azimuth_grid"], 1),
                "Dip": d["dip"],
                "Length (m)": d["length"],
                "Target along hole (m, p50)": f"{d['entry'][1]:.0f}-{d['exit'][1]:.0f}",
                "Chance of crossing": round(crossing_chance(d["row"]), 2),
                "IP line(s)": ", ".join(lines),
                "Magnetic model(s)": ", ".join(models),
            }
        )
        sheets[f"{name} along hole"[:31]] = readable
        sheets[f"{name} intervals"[:31]] = intervals
    summary_table = pd.DataFrame(summary)
    summary_table.to_csv(folder / "Summary.csv", index=False, encoding="utf-8-sig")
    with pd.ExcelWriter(folder / f"{S.stem}_Hole_Data.xlsx", engine="openpyxl") as workbook:
        summary_table.to_excel(workbook, sheet_name="Summary", index=False)
        for sheet, rows in sheets.items():
            rows.to_excel(workbook, sheet_name=sheet, index=False)
    return [str(p.relative_to(folder.parent)) for p in sorted(folder.rglob("*")) if p.is_file()]


# ---- run comparison ------------------------------------------------------------------------------
def compare_runs(S: PackageScene, other: Path) -> pd.DataFrame:
    """What changed from another run of the same area: its surface source, its target volumes and
    the drawn holes, as rows of (part, item, quantity, this run, other run)."""

    rows = []

    def add(part, item, quantity, this, that):
        rows.append(
            {"part": part, "item": item, "quantity": quantity, "this_run": this, "other_run": that}
        )

    def load(path):
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    mine = load(S.run / "04_surface/Surface_Summary.json").get("elements", {})
    theirs = load(other / "04_surface/Surface_Summary.json").get("elements", {})
    for el in sorted(set(mine) | set(theirs)):
        a, b = mine.get(el, {}), theirs.get(el, {})
        for quantity, pick in (
            ("fence (ppm)", lambda r: r.get("fence_ppm")),
            ("stations", lambda r: r.get("samples")),
            ("stations above the fence", lambda r: r.get("above_fence")),
            ("indicator range (m)", lambda r: r.get("variogram", {}).get("range_m")),
            ("leave-one-out Brier score", lambda r: r.get("loo_brier")),
            ("Brier score of the constant share", lambda r: r.get("loo_brier_climatology")),
            ("share of columns supported", lambda r: r.get("supported_columns_fraction")),
            ("pXRF infill readings", lambda r: (r.get("infill") or {}).get("readings")),
        ):
            add("surface", el, quantity, pick(a), pick(b))

    def regions(root):
        path = root / "05_targets/Target_Regions.csv"
        return pd.read_csv(path).set_index("region_id") if path.is_file() else pd.DataFrame()

    other_root = other / "08_sensitivity" / S.variant if S.variant else other
    a, b = regions(S.design_root), regions(other_root)
    for mine, theirs, shared in paired_regions(S, other, other_root):
        item = mine or f"{theirs} (other run only)"
        add("target volumes", item, "volume in the other run", mine, theirs)
        add("target volumes", item, "cells shared", shared, shared)
        for quantity in (
            "cells",
            "volume_m3",
            "centroid_easting",
            "centroid_northing",
            "centroid_elevation_m",
            "persistence_mean",
            "evidence_surface",
        ):
            add(
                "target volumes",
                item,
                quantity,
                a.at[mine, quantity] if mine in a.index and quantity in a else None,
                b.at[theirs, quantity] if theirs in b.index and quantity in b else None,
            )
    name = "Declared_Designs.csv" if S.settings.declared else "Drill_Programme.csv"
    key = "design_id" if S.settings.declared else "drill_hole_id"
    path = other_root / "06_designs" / name
    previous = pd.read_csv(path).set_index(key) if path.is_file() else pd.DataFrame()
    for d in [d for d in S.designs if d["programme"]]:
        wanted = d["design_id"] if S.settings.declared else d["run_hole_id"]
        before = previous.loc[wanted].to_dict() if wanted in previous.index else {}
        for quantity in (
            "hit_fraction",
            "deviated_hit_fraction",
            "expected_target_m",
            "entry_m_p50",
            "exit_m_p50",
            "easting",
            "northing",
            "azimuth_deg",
            "dip_deg",
            "planned_depth_m",
        ):
            add("holes", d["name"], quantity, d["row"].get(quantity), before.get(quantity))
    return pd.DataFrame(rows)


def paired_regions(S: PackageScene, other: Path, other_root: Path) -> list[tuple]:
    """This run's target volumes paired with another run's by the cells they share, as
    (this run's id, the other run's id, shared cells).

    Volume ids are ranks by size, so one id can name different bodies in two runs. Each volume is
    paired with the other run's volume it shares most cells with; a volume sharing no cell with
    any, or every volume when the two runs' grids differ, stands alone with None beside it.
    """

    from mining_pipeline.core.drilling.package_scene import region_ranks

    mine = S.region.reshape(S.grid.shape) if S.region.ndim == 1 else S.region
    path = other_root / "05_targets/Target_Model.npz"
    theirs = None
    if path.is_file():
        model = np.load(path)
        if tuple(int(v) for v in model["shape"]) == S.grid.shape and np.allclose(
            model["origin"], S.grid.origin
        ):
            spec = json.loads((other / "Operation_Native_Spec.json").read_text(encoding="utf-8"))
            overrides = {
                v["name"]: v.get("overrides", {})
                for v in spec.get("sensitivity", {}).get("variants", [])
            }.get(S.variant or "", {})
            table = other_root / "05_targets/Target_Regions.csv"
            theirs = region_ranks(
                spec,
                model,
                pd.read_csv(table) if table.is_file() else pd.DataFrame(),
                overrides,
            ).reshape(S.grid.shape)
    mine_ids = [int(v) for v in np.unique(mine) if v > 0]
    if theirs is None:
        their_ids = []
        if (other_root / "05_targets/Target_Regions.csv").is_file():
            their_ids = [
                int(str(r)[2:])
                for r in pd.read_csv(other_root / "05_targets/Target_Regions.csv").region_id
            ]
        return [(f"TV{r:02d}", None, None) for r in mine_ids] + [
            (None, f"TV{r:02d}", None) for r in their_ids
        ]
    pairs, matched = [], set()
    for r in mine_ids:
        counts = np.bincount(theirs[mine == r].astype(int), minlength=1)
        counts[0] = 0
        best = int(counts.argmax())
        if counts[best] > 0:
            pairs.append((f"TV{r:02d}", f"TV{best:02d}", int(counts[best])))
            matched.add(best)
        else:
            pairs.append((f"TV{r:02d}", None, 0))
    pairs += [
        (None, f"TV{r:02d}", 0)
        for r in (int(v) for v in np.unique(theirs) if v > 0)
        if r not in matched
    ]
    return pairs


def comparison_pages(S: PackageScene, comparison: pd.DataFrame, other: Path) -> list:
    def show(value):
        number = num(value)
        if np.isfinite(number):
            return (
                f"{number:,.3f}".rstrip("0").rstrip(".") if abs(number) < 1000 else f"{number:,.0f}"
            )
        return (
            "" if value is None or (isinstance(value, float) and math.isnan(value)) else str(value)
        )

    changed = comparison[
        [show(a) != show(b) for a, b in zip(comparison.this_run, comparison.other_run, strict=True)]
    ]
    rows = [
        {
            "part": r.part,
            "item": r.item,
            "quantity": r.quantity,
            "this": show(r.this_run),
            "other": show(r.other_run),
        }
        for r in changed.itertuples()
    ]
    parts = other.parts
    other_id = parts[parts.index("runs") + 1] if "runs" in parts else other.name
    columns = [
        ("Part", 0.12, "part"),
        ("Item", 0.14, "item"),
        ("Quantity", 0.28, "quantity"),
        (f"This run ({S.run_id})", 0.2, "this"),
        (f"Run {other_id}", 0.2, "other"),
    ]
    return table_pages(
        f"{S.title}: what changed from run {other_id}",
        columns,
        rows,
        size=7.0,
        subtitle="Only the values that differ. Surface: each element's fence, stations and indicator from the runs' "
        "Surface_Summary.json; target volumes from their Target_Regions.csv, each paired with the other run's volume "
        "it shares most cells with (ids are ranks by size in each run); holes "
        "from the drawn holes' rows in each run's design tables.",
    )


# ---- facts ----------------------------------------------------------------------------------
def package_facts(
    D: PackageDrawing,
    pdf_path: Path,
    png: list[str],
    gpkg_layers: list[str],
    hole_data: list[str],
    *,
    trench_package: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The package's facts; ``trench_package`` names the area's trench package and the
    programme trenches it draws, None where the run designed no trench."""

    from pypdf import PdfReader

    S = D.scene
    facts = {
        "run": str(S.run),
        "run_id": S.run_id,
        "spec": str(S.spec_path),
        "settings": S.settings.model_dump(mode="json"),
        "volumes": [
            {
                k: (v[k] if k not in ("cells", "union", "line", "row", "geometry") else None)
                for k in v
            }
            | {
                "cells": len(v["cells"]),
                "union_cells": len(v["union"]),
                "line": v["line"].line_id if v["line"] else None,
                "row": v["row"],
            }
            for v in S.volumes
        ],
        "designs": [],
        "holes": {
            h: {"spans": f["spans"], "oxidised_to_m": f["oxidised_to_m"], "best": f["best"]}
            for h, f in S.hole_facts.items()
        },
        "ip_lines": [
            {
                "line": L.line_id,
                "run": L.run,
                "chargeable_mv_v": L.chargeable,
                "weak_mv_v": L.weak,
                "electrodes": [L.electrode_from, L.electrode_to],
                "cells_at_resistivity_bound": L.display["pinned_cells"],
                "charge_stretch_mv_v": [
                    L.display["charge_scale"].minimum,
                    L.display["charge_scale"].maximum,
                ],
                "resistivity_stretch_ohm_m": [
                    L.display["rho_scale"].minimum,
                    L.display["rho_scale"].maximum,
                ],
                **L.decision,
            }
            for L in S.ip_lines
        ],
        **ip_reading_facts(S),
        "norms": {k: [float(v.minimum), float(v.maximum)] for k, v in D.norms.items()},
        "chi_display_top_si": D.chi_top,
        "chi_p98_si": D.chi_p98,
        "chi_share_above_display_top": D.chi_display_share,
        "pdf": pdf_path.name,
        "pdf_pages": len(PdfReader(str(pdf_path)).pages),
        "pages": png,
        "geopackage_layers": gpkg_layers,
        "hole_data_files": hole_data,
        "notes": S.notes,
        "methods": drill_package_outputs.methods(D),
        "economics": drill_package_outputs.economics_record(S),
        "trench_package": trench_package,
        "hole_tiers": {k: v for k, v in S.tier_record.items() if k not in ("basis", "method")},
        "no_hole": None if targeted(S) else S.no_hole,
        "target_attainability": (S.no_hole or {}).get("attainability"),
        "inputs": drill_package_outputs.inputs(S),
    }
    for d in S.designs:
        collar = Point(*d["collar"][:2])
        facts["designs"].append(
            {
                "name": d["name"],
                "run_hole_id": d["run_hole_id"],
                "design_id": d["design_id"],
                "programme": d["programme"],
                "tier": d["tier"],
                "pareto": d["pareto"],
                "best": d["best"],
                "collar": d["collar"],
                "azimuth_grid": d["azimuth_grid"],
                "azimuth_true": d["azimuth_true"],
                "azimuth_magnetic": d["azimuth_magnetic"],
                "dip": d["dip"],
                "length": d["length"],
                "entry": d["entry"],
                "exit": d["exit"],
                "entry_vertical": list(vertical(d["entry"], d["dip"])),
                "exit_vertical": list(vertical(d["exit"], d["dip"])),
                "target_m": d["target_m"],
                "hit_fraction": num(d["row"].get("hit_fraction")),
                "value": drill_package_outputs.value_of(d) or None,
                "toe_lateral_spread_p90_m": num(d["row"].get("toe_lateral_spread_p90_m")),
                "zone_values": d["zone_values"],
                "soil": d["soil"],
                "expect": d["expect"],
                "in_licence": bool(S.licence.contains(collar).any())
                if S.licence is not None
                else None,
                "licence_edge_m": float(S.licence.boundary.distance(collar).min())
                if S.licence is not None
                else None,
                "in_area": bool(any(f.contains(collar).any() for _, f in S.areas))
                if S.areas
                else None,
            }
        )
    return facts
