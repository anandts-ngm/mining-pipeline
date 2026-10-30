"""A drill design package from a finished drill calculation: one PDF with a PNG of every page, the
design tables, a GeoPackage for the field, the package's facts and a README of every input.

Pages, in order: a summary, a design page per drawn hole, the design table, the plan, a long
section along every IP line (and through every target volume no line passes over), a vertical
section along every drawn hole and Pareto-optimal option, and the logs of the drilled holes near
the targets. With ``hole_data`` each drawn hole also gets a folder of the data it was read from;
with a second run, a comparison page and table say what changed.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import textwrap
from pathlib import Path
from typing import Any

import matplotlib
import matplotlib.pyplot as plt
import matplotlib.ticker
import numpy as np
import pandas as pd
from shapely.geometry import LineString, Point

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.fingerprints import sha256_file
from mining_pipeline.core.drilling.package_models import num, vertical
from mining_pipeline.core.drilling.package_scene import (
    LOG_WORDS,
    PackageScene,
    fmt_q,
    log_text,
    logged_near,
    quantiles,
    region_footprint,
)
from mining_pipeline.products import color_ramps, sheet_package
from mining_pipeline.products.drill_package_plan import A3L, plan_figure
from mining_pipeline.products.drill_package_sections import (
    A4L,
    CHI_DISPLAY_FLOOR_SI,
    COMPOSITE_CMAP,
    DISPLAY_STEP_M,
    DOI_MEDIAN_MAG_CELLS,
    DOI_MEDIAN_STATIONS,
    PackageDrawing,
    build_norms,
    long_section_figure,
    long_sections,
    palette_name,
    prepare_drawing,
    section_figure,
    section_for,
    smooth_magnetics,
)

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


def write_package(S: PackageScene, out: Path, *, compare_run: Path | None = None) -> dict[str, Any]:
    """Draw the package of a loaded scene into ``out``; returns its facts."""

    # The pages are only saved, never shown; an interactive backend would also fail in a worker
    # thread or a process without a display.
    matplotlib.use("Agg")
    out.mkdir(parents=True, exist_ok=True)
    D = prepare_drawing(S)
    sections = {d["name"]: section_for(D, d) for d in S.designs}
    longs = long_sections(D)
    requests: dict[str, np.ndarray] = {}
    for key, sec in [
        *((f"section:{k}", v) for k, v in sections.items()),
        *((f"long:{ls.name}", ls.sec) for ls in longs),
    ]:
        if sec.mag_points is not None:
            requests[key] = sec.mag_points
    magnetics = smooth_magnetics(D, requests)
    for k, sec in sections.items():
        sec.take_magnetics(magnetics[f"section:{k}"])
    for ls in longs:
        ls.sec.take_magnetics(magnetics[f"long:{ls.name}"])
    del magnetics, requests
    build_norms(D, [*sections.values(), *(ls.sec for ls in longs)])

    stem = S.stem
    table, survey, along = design_rows(S)
    written: list[str] = []
    if S.designs:
        tables = {
            f"{stem}_Design_Table.csv": (table, "utf-8-sig"),
            f"{stem}_Design_Survey_10m.csv": (survey, "utf-8"),
            f"{stem}_Design_Along_Hole.csv": (along, "utf-8"),
            f"{stem}_Design_Expected_Intervals.csv": (
                pd.DataFrame([i for d in S.designs for i in d["intervals"]]),
                "utf-8-sig",
            ),
        }
        for name, (frame, encoding) in tables.items():
            frame.to_csv(out / name, index=False, encoding=encoding)
            written.append(name)
    gpkg_path = out / f"{stem}_Drill_Designs.gpkg"
    gpkg_layers = write_designs_gpkg(S, gpkg_path, table, survey)
    near = logged_near(S)
    comparison = compare_runs(S, compare_run) if compare_run is not None else None

    title = (
        f"{S.title}: {'drill design' if S.designs else 'drilling evidence'} package "
        f"(run {S.run_id}{', ' + S.variant_label if S.variant else ''})"
    )
    pages = [
        (fig, f"{stem}_Summary_{i + 1}.png")
        for i, fig in enumerate(text_pages(title, summary_lines(S)))
    ]
    for d in [d for d in S.designs if d["programme"]]:
        # The page title holds only the hole's name, so a long label cannot run off the page; the
        # full label opens the page body.
        design = text_pages(
            f"{S.title}: {d['name']} - design{S.at}",
            [d["label"] + S.at, "", *design_lines(S, d)],
            size=6.8,
        )
        pages += [
            (fig, f"{stem}_Design_{d['name']}" + (f"_{i + 1}" if len(design) > 1 else "") + ".png")
            for i, fig in enumerate(design)
        ]
    table_figures = design_table_pages(S, table) if len(table) else []
    pages += [
        (fig, f"{stem}_Design_Table" + (f"_{i + 1}" if len(table_figures) > 1 else "") + ".png")
        for i, fig in enumerate(table_figures)
    ]
    if comparison is not None and compare_run is not None:
        comparison.to_csv(out / f"{stem}_Run_Comparison.csv", index=False, encoding="utf-8-sig")
        written.append(f"{stem}_Run_Comparison.csv")
        figures = comparison_pages(S, comparison, compare_run)
        pages += [
            (fig, f"{stem}_Run_Comparison" + (f"_{i + 1}" if len(figures) > 1 else "") + ".png")
            for i, fig in enumerate(figures)
        ]
    makers = [(lambda: plan_figure(D), f"{stem}_Plan.png")]
    if S.structure is not None:
        from mining_pipeline.products.drill_package_structure import structure_figure

        makers.append((lambda: structure_figure(D), f"{stem}_Structure.png"))
    makers += [
        (lambda ls=ls: long_section_figure(D, ls), f"{stem}_Long_Section_{ls.name}.png")
        for ls in longs
    ]
    makers += [
        (lambda d=d: section_figure(D, d, sections[d["name"]]), f"{stem}_Section_{d['name']}.png")
        for d in S.designs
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
    pdf_path = out / f"{stem}_Drill_Design_Package.pdf"
    # The drill package's sheets carry their own names and the run's resolution.
    records = sheet_package.write_sheets(
        sheets, out, pdf_path, file_name=lambda index, sheet: sheet.name, dpi=S.settings.dpi
    )
    png = [record["file"] for record in records]

    hole_data = (
        write_hole_data(S, out / "Hole_Data", table, survey, along) if S.settings.hole_data else []
    )
    facts = package_facts(D, pdf_path, png, gpkg_layers, hole_data)
    atomic_bytes(
        (out / f"{stem}_Package_Facts.json"),
        (json.dumps(facts, indent=1, ensure_ascii=False, default=_plain)).encode("utf-8"),
    )
    atomic_bytes(
        (out / "README.txt"),
        (
            "\n".join(
                readme_lines(
                    D, pdf_path, png, written, gpkg_path, gpkg_layers, hole_data, compare_run
                )
            )
            + "\n"
        ).encode("utf-8"),
    )
    return facts


def _plain(value):
    return value.item() if isinstance(value, np.generic) else str(value)


# ---- tables --------------------------------------------------------------------------------------
def design_stage(d: dict) -> str:
    """INITIAL or RESERVE for a programme hole (the run's stage), 'option' for a Pareto-optimal
    design option."""

    return str(d["row"].get("stage", "INITIAL")) if d["programme"] else "option"


def design_rows(S: PackageScene):
    """The design table, the 10 m planned survey and the run's models along every design."""

    rows, survey, along = [], [], []
    for d in S.designs:
        row, dip = d["row"], d["dip"]
        e, n, z = d["collar"]
        rank = int(num(row.get("programme_rank", 0)))
        if not d["programme"]:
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
            "end_vertical_depth_m": round(float(vertical(d["length"], dip)), 1),
            "end_easting": round(float(d["e"][-1]), 1),
            "end_northing": round(float(d["n"][-1]), 1),
            "end_rl_m": round(float(d["z"][-1]), 1),
            "hit_fraction": round(num(row.get("hit_fraction")), 3),
            "expected_target_m": round(num(row.get("expected_target_m")), 1),
        }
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
            "expected_true_width_m",
            "information_gain_nats",
            "utility_median",
            "top_k_share",
            "terrain_slope_deg",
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
                    "ip_line": [S.ip_lines[k].line_id if k >= 0 else "" for k in v["ip_pick"]],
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


def write_designs_gpkg(
    S: PackageScene, path: Path, table: pd.DataFrame, survey: pd.DataFrame
) -> list[str]:
    """The drill designs as a GeoPackage for the field and GIS: collars, traces, 10 m survey
    stations, target intervals, target footprints, the drilled holes, the IP lines and trenches,
    all in the run's EPSG."""

    from mining_pipeline.core.spatial.vector_io import write_layer

    crs = f"EPSG:{S.epsg}"
    if path.exists():
        path.unlink()
    by_id = {r["design_id"]: r for r in table.to_dict("records")}

    def ids(d):
        return {
            "drill_hole_id": d["name"] if d["programme"] else "",
            "run_hole_id": d["run_hole_id"],
            "design_id": d["design_id"],
            "stage": design_stage(d),
            "target_id": d["region_id"],
            "target_volume": d["volume"]["name"] if d["volume"] else "",
        }

    collar_fields = [
        "easting",
        "northing",
        "rl_m",
        "longitude",
        "latitude",
        "azimuth_grid_deg",
        "azimuth_true_deg",
        "azimuth_magnetic_deg",
        "dip_deg",
        "planned_depth_m",
        "end_vertical_depth_m",
        "terrain_slope_deg",
        "hit_fraction",
        "expected_target_m",
        *[
            f"{k}_{w}_m_p{q}"
            for k in ("entry", "exit")
            for w in ("along", "vertical")
            for q in (10, 50, 90)
        ],
    ]
    collars, traces, intervals = [], [], []
    for d in S.designs:
        r = by_id[d["design_id"]]
        record = {
            **ids(d),
            **{k: r.get(k) for k in collar_fields},
            "expected_minerals": d["minerals_short"],
            "rig": str(d["row"].get("rig", "")),
            "pareto_optimal": bool(d["pareto"]),
        }
        record["longitude"], record["latitude"] = (
            round(float(d["lon"]), 7),
            round(float(d["lat"]), 7),
        )
        collars.append({**record, "geometry": Point(d["collar"][0], d["collar"][1])})
        traces.append(
            {
                **ids(d),
                "planned_depth_m": d["length"],
                "dip_deg": d["dip"],
                "azimuth_grid_deg": round(d["azimuth_grid"], 1),
                "geometry": LineString(np.c_[d["e"], d["n"], d["z"]]),
            }
        )
        entry, exit_ = d["entry"][1], d["exit"][1]
        if d["zone"].sum() >= 2:
            sel = (d["md"] >= entry) & (d["md"] <= exit_)
            v = d["values"]
            values: dict[str, Any] = {
                "from_m": entry,
                "to_m": exit_,
                "vertical_from_m": round(float(vertical(entry, d["dip"])), 1),
                "vertical_to_m": round(float(vertical(exit_, d["dip"])), 1),
                "rl_from_m": round(d["collar"][2] - float(vertical(entry, d["dip"])), 1),
                "rl_to_m": round(d["collar"][2] - float(vertical(exit_, d["dip"])), 1),
            }
            for key, name in (
                ("chargeability_mv_v", "charge_q"),
                ("resistivity_ohm_m", "rho_q"),
                ("susceptibility_si", None),
                ("persistence", "persistence"),
            ):
                data = d["chi_in_doi"][sel] if name is None else v[name][sel]
                values[f"{key}_min"] = float(np.nanmin(data)) if np.isfinite(data).any() else None
                values[f"{key}_max"] = float(np.nanmax(data)) if np.isfinite(data).any() else None
            for el, s in d["soil"].items():
                values.update(
                    {
                        f"soil_{el}_ppm_min": s["min"],
                        f"soil_{el}_ppm_median": s["median"],
                        f"soil_{el}_ppm_max": s["max"],
                        f"soil_{el}_stations": s["stations"],
                    }
                )
            values["values"] = "; ".join(d["zone_values"])
            intervals.append(
                {
                    **ids(d),
                    **values,
                    "geometry": LineString(np.c_[d["e"][sel], d["n"][sel], d["z"][sel]]),
                }
            )
    stations = (
        survey.merge(
            pd.DataFrame([{**ids(d), "design": d["name"]} for d in S.designs]),
            on=["design", "run_hole_id"],
        )
        if S.designs
        else pd.DataFrame(columns=["easting", "northing", "rl_m"])
    )
    # A run with no programme and no options writes an evidence-only GeoPackage: no collar, trace
    # or survey layer.
    layers: dict[str, Any] = {
        "collars": _layer(collars, crs) if collars else None,
        "traces": _layer(traces, crs) if traces else None,
        "survey_10m": _layer(
            stations.assign(
                geometry=[
                    Point(e, n, z)
                    for e, n, z in zip(
                        stations.easting, stations.northing, stations.rl_m, strict=True
                    )
                ]
            ).to_dict("records"),
            crs,
        )
        if len(stations)
        else None,
        "target_intervals": _layer(intervals, crs) if intervals else None,
    }
    footprints = []
    e_c, n_c, _ = S.grid.centres()
    for volume in S.volumes:
        r = volume["row"]
        i, j, k = np.unravel_index(volume["cells"], S.grid.shape)
        z = S.grid.origin[2] + (k + 0.5) * S.grid.cell
        ground = S.ground(e_c[i], n_c[j])
        footprint = region_footprint(S, volume["cells"])
        for part, polygon in enumerate(getattr(footprint, "geoms", [footprint]), start=1):
            footprints.append(
                {
                    "target_id": volume["region_id"],
                    "target_volume": volume["name"],
                    "part": part,
                    "cells": len(volume["cells"]),
                    "volume_m3": float(r["volume_m3"]),
                    "centroid_easting": round(float(r["centroid_easting"]), 1),
                    "centroid_northing": round(float(r["centroid_northing"]), 1),
                    "centroid_rl_m": round(float(r["centroid_elevation_m"]), 1),
                    "rl_top_m": round(float(z.max() + S.grid.cell / 2), 1),
                    "rl_base_m": round(float(z.min() - S.grid.cell / 2), 1),
                    "depth_from_m": round(
                        float(max(0.0, np.nanmin(ground - z - S.grid.cell / 2))), 1
                    ),
                    "depth_to_m": round(float(np.nanmax(ground - z + S.grid.cell / 2)), 1),
                    "persistence_mean": float(r["persistence_mean"]),
                    "persistence_max": float(r["persistence_max"]),
                    "belief_mean": float(r["belief_mean"]),
                    "sources_supporting": ", ".join(volume["sources"]),
                    "ip_line": volume["line"].line_id if volume["line"] else "",
                    "ip_station": round(volume["station"], 0) if volume["line"] else None,
                    "targets_at": S.variant_label or "base run",
                    "geometry": polygon,
                }
            )
    layers["target_footprints"] = _layer(footprints, crs) if footprints else None
    holes = S.holes_table.set_index("hole_id")
    drilled = []
    for h in S.holes:
        row = holes.loc[h["hole_id"]]
        best = S.hole_facts[h["hole_id"]]["best"]
        drilled.append(
            {
                "hole_id": h["hole_id"],
                "role": h["role"],
                "depth_m": h["length"],
                "easting": round(h["e"], 1),
                "northing": round(h["n"], 1),
                "ground_rl_m": round(h["z"], 1),
                "position_source": str(row.get("position_source", "")),
                "sd_easting_m": num(row.get("sd_easting_m")),
                "sd_northing_m": num(row.get("sd_northing_m")),
                "field_controlled": bool(row.get("field_controlled", False)),
                "position_basis": str(row.get("position_basis", "")),
                "best_composites": "; ".join(
                    f"{el} {b['value']:.3g} {S.element_units.get(el, '')} at "
                    f"{b['from_m']:.0f}-{b['to_m']:.0f} m"
                    for el, b in best.items()
                ),
                "geometry": Point(h["e"], h["n"]),
            }
        )
    layers["historical_holes"] = _layer(drilled, crs) if drilled else None
    lines = []
    for L in S.ip_lines:
        s = np.r_[np.arange(L.electrode_from, L.electrode_to, 5.0), L.electrode_to]
        e, n = L.line.xy(s)
        lines.append(
            {
                "line_id": L.line_id,
                "first_station_m": L.electrode_from,
                "last_station_m": L.electrode_to,
                "ip_run": L.run,
                "chargeable_threshold_mv_v": round(L.chargeable, 2),
                "lateral_support_m": S.lateral,
                "geometry": LineString(np.c_[e, n]),
            }
        )
    layers["ip_lines"] = _layer(lines, crs) if lines else None
    trenches = [
        {
            "trench_id": T["id"],
            "name": T["name"],
            "length_m": round(float(T["length"]), 1),
            "azimuth_grid_deg": round(float(T["azimuth"]), 1),
            "start_easting": round(T["geometry"].coords[0][0], 1),
            "start_northing": round(T["geometry"].coords[0][1], 1),
            "end_easting": round(T["geometry"].coords[-1][0], 1),
            "end_northing": round(T["geometry"].coords[-1][1], 1),
            "logged_zones": T["zone_text"],
            "geometry": T["geometry"],
        }
        for T in S.trenches
    ]
    layers["trenches"] = _layer(trenches, crs) if trenches else None
    written = []
    for name, frame in layers.items():
        if frame is not None and len(frame):
            write_layer(frame, path, name)
            written.append(f"{name} ({len(frame)})")
    return written


def _layer(records: list[dict], crs: str):
    import geopandas as gpd

    return gpd.GeoDataFrame(records, geometry="geometry", crs=crs)  # ty: ignore[no-matching-overload]


# ---- text pages ----------------------------------------------------------------------------------
def text_page(title: str, lines: list[str], size: float = 7.4):
    fig = plt.figure(figsize=A4L)
    fig.text(0.04, 0.96, title, fontsize=12, fontweight="bold", va="top")
    fig.text(0.04, 0.91, "\n".join(lines), fontsize=size, va="top", family="DejaVu Sans Mono")
    return fig


def text_pages(title: str, lines: list[str], per_page: int = 58, size: float = 7.0) -> list:
    pages = []
    for start in range(0, max(1, len(lines)), per_page):
        heading = title if start == 0 else f"{title} (continued)"
        pages.append(text_page(heading, lines[start : start + per_page], size=size))
    return pages


def table_pages(title, columns, rows, size=5.8, figsize=A3L, subtitle="") -> list:
    """A table drawn as text in columns, each cell wrapped to its column; rows run on to further
    pages."""

    pages = []
    line_h = size * 1.32 / 72 / figsize[1]
    # DejaVu Sans Mono advances 0.602 em per character; two characters are kept free between columns.
    chars = [max(4, int(width * figsize[0] * 72 / (size * 0.602)) - 2) for _, width, _ in columns]

    def wrapped(row):
        return [
            textwrap.wrap(str(row.get(key, "")), c) or [""]
            for (_, _, key), c in zip(columns, chars, strict=True)
        ]

    header = [textwrap.wrap(h, c) for (h, _, _), c in zip(columns, chars, strict=True)]
    queue = [wrapped(r) for r in rows]
    page = 0
    while queue or page == 0:
        page += 1
        fig = plt.figure(figsize=figsize)
        fig.text(
            0.02,
            0.975,
            title + (f" (page {page})" if page > 1 else ""),
            fontsize=11,
            fontweight="bold",
            va="top",
        )
        if subtitle:
            fig.text(0.02, 0.952, subtitle, fontsize=7, va="top")
        y, x = 0.925, 0.02
        for h_lines, (_, width, _) in zip(header, columns, strict=True):
            fig.text(
                x,
                y,
                "\n".join(h_lines),
                fontsize=size,
                fontweight="bold",
                va="top",
                family="DejaVu Sans Mono",
            )
            x += width
        y -= max(len(h) for h in header) * line_h + 0.006
        fig.add_artist(
            plt.Line2D(
                [0.02, 0.98],
                [y + 0.003, y + 0.003],
                color="black",
                lw=0.6,
                transform=fig.transFigure,
            )
        )
        while queue:
            cells = queue[0]
            height = max(len(c) for c in cells) * line_h + 0.006
            if y - height < 0.03:
                break
            x = 0.02
            for cell, (_, width, _) in zip(cells, columns, strict=True):
                fig.text(x, y, "\n".join(cell), fontsize=size, va="top", family="DejaVu Sans Mono")
                x += width
            y -= height
            fig.add_artist(
                plt.Line2D(
                    [0.02, 0.98],
                    [y + 0.003, y + 0.003],
                    color="0.75",
                    lw=0.4,
                    transform=fig.transFigure,
                )
            )
            queue.pop(0)
        pages.append(fig)
        if not queue:
            break
    return pages


def design_table_pages(S: PackageScene, table: pd.DataFrame) -> list:
    def triple(r, name):
        return [
            r[f"{name}_p{q}"] if r[f"{name}_p{q}"] is not None else math.nan for q in (10, 50, 90)
        ]

    rows = []
    for r in table.to_dict("records"):
        rows.append(
            {
                "hole": (r["drill_hole_id"] + "\n" if r["drill_hole_id"] else "") + r["design_id"],
                "status": r["status"],
                "target": f"{r['target_volume']} ({r['region_id']})",
                "collar": f"E {r['easting']:.1f} N {r['northing']:.1f} RL {r['rl_m']:.1f}",
                "azimuth": f"{r['azimuth_grid_deg']:.0f} grid / {r['azimuth_true_deg']:.1f} true / {r['azimuth_magnetic_deg']:.1f} mag",
                "geometry": f"dip {r['dip_deg']:.0f}, {r['planned_depth_m']:.0f} m ({r['end_vertical_depth_m']:.0f} m vertical)",
                "hit": f"{r['hit_fraction']:.2f}",
                "entry": f"{fmt_q(triple(r, 'entry_along_m'), '.1f')} along; {fmt_q(triple(r, 'entry_vertical_m'), '.1f')} vertical",
                "exit": f"{fmt_q(triple(r, 'exit_along_m'), '.1f')} along; {fmt_q(triple(r, 'exit_vertical_m'), '.1f')} vertical",
                "minerals": r["expected_minerals"],
                "values": r["expected_values"],
            }
        )
    columns = [
        ("Hole / design", 0.07, "hole"),
        ("Status", 0.07, "status"),
        ("Target volume", 0.07, "target"),
        (f"Collar (EPSG:{S.epsg})", 0.085, "collar"),
        ("Azimuth", 0.08, "azimuth"),
        ("Dip, depth", 0.07, "geometry"),
        ("Hit frac.", 0.04, "hit"),
        ("Entry p10/p50/p90 (m)", 0.09, "entry"),
        ("Exit p10/p50/p90 (m)", 0.09, "exit"),
        ("Expected minerals", 0.13, "minerals"),
        ("Expected values (target zone; soil over it)", 0.175, "values"),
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
        + "Entry and exit along the hole and in vertical depth below the collar; hit fraction = share of plausible "
        "realisations in which the hole meets the target. Full columns in the CSV."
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
    e, n, z = d["collar"]
    row, dip = d["row"], d["dip"]
    entry, exit_, metres = d["entry"], d["exit"], d["target_m"]
    out = [
        "PURPOSE",
        *_wrap(d["purpose"]),
        "",
        "COLLAR AND SURVEY",
        f"  collar E {e:.1f}  N {n:.1f}  RL {z:.1f} m ({S.vertical_datum})   {d['lat']:.6f} N {d['lon']:.6f} E   EPSG:{S.epsg}",
        f"  azimuth {d['azimuth_grid']:.1f} grid / {d['azimuth_true']:.1f} true / {d['azimuth_magnetic']:.1f} magnetic   "
        f"(grid convergence {d['convergence']:.2f}, magnetic declination {d['declination']:.2f}, IGRF-14 "
        f"{S.settings.declination_date.isoformat()})",
        f"  dip {dip:.0f}   length {d['length']:.0f} m   end of hole E {d['e'][-1]:.0f} N {d['n'][-1]:.0f} RL {d['z'][-1]:.0f} "
        f"({vertical(d['length'], dip):.0f} m vertical)   core {S.spec['designs']['search'].get('core_size', '')}   "
        f"rig {row.get('rig', '')}   terrain slope {num(row.get('terrain_slope_deg')):.1f} deg",
        "",
        "PREDICTED TARGET INTERVAL           p10      p50      p90",
        f"  entry, along the hole (m)     {_cells(entry)}",
        f"  entry, vertical (m)           {_cells([vertical(v, dip) for v in entry])}",
        f"  exit, along the hole (m)      {_cells(exit_)}",
        f"  exit, vertical (m)            {_cells([vertical(v, dip) for v in exit_])}",
        f"  metres in the target          {_cells(metres)}",
        f"  hit fraction {num(row.get('hit_fraction')):.3f}; expected {num(row.get('expected_target_m')):.1f} m in the target; "
        f"information gain {num(row.get('information_gain_nats')):.2f} nats",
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
            + (
                f"; toe spread p90 {num(row['toe_lateral_spread_p90_m']):.1f} m"
                if np.isfinite(num(row.get("toe_lateral_spread_p90_m")))
                else ""
            )
        )
    out += ["", "WHAT IT SHOULD CUT"]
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
    out += [""] + _wrap(
        f"Values along the hole: the run's models sampled every 2.5 m on the planned path (the "
        f"{S.stem}_Design_Along_Hole.csv table): chargeability and resistivity from the nearest IP section within "
        f"{S.lateral:.0f} m, susceptibility from the 3-D magnetic model within its depth of investigation, persistence "
        "and rock from the run.",
        "",
    )
    return out


def summary_lines(S: PackageScene) -> list[str]:
    out = _wrap(
        f"Drill calculation run {S.run_id} ({S.run}); hole specification {S.spec_path.name}."
        + (
            f" Targets and designs at {S.variant_label}: sensitivity variant {S.variant} of the run ({S.design_root})."
            if S.variant
            else ""
        )
        + f" Every figure is drawn from this run's outputs and the models its specification names. Coordinates "
        f"EPSG:{S.epsg}; elevations {S.vertical_datum}.",
        "",
    )
    if not S.designs and not S.volumes:
        return out + no_programme_lines(S)
    out += ["", "TARGET VOLUMES"]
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
    declared = bool(S.settings.declared)
    out += [
        "",
        "COMPARED HOLES (declared in the specification; each scored on its target volume exactly as the run's own "
        "designs are)"
        if declared
        else "PROGRAMME HOLES",
    ]
    for d in [d for d in S.designs if d["programme"]]:
        dip = d["dip"]
        out += _wrap(
            f"{d['label']}: collar E {d['collar'][0]:.1f} N {d['collar'][1]:.1f} RL {d['collar'][2]:.1f}; azimuth "
            f"{d['azimuth_grid']:.0f} grid ({d['azimuth_true']:.1f} true, {d['azimuth_magnetic']:.1f} magnetic), dip {dip:.0f}, "
            f"{d['length']:.0f} m; target entry p10/p50/p90 {fmt_q(d['entry'], '.1f')} m along the hole "
            f"({fmt_q(vertical(d['entry'], dip), '.1f')} m vertical), exit {fmt_q(d['exit'], '.1f')} m "
            f"({fmt_q(vertical(d['exit'], dip), '.1f')} m vertical); hit fraction {num(d['row'].get('hit_fraction')):.2f}."
        )
        out += _wrap(d["expect"][0], "    ") if d["expect"] else []
    if declared:
        out += ["", "PAGES"]
        out += _wrap(
            "Design page for each compared hole; design table; plan; long section; a vertical section along every compared "
            "hole (a. chargeability, b. resistivity, c. magnetic susceptibility, with the target volumes and the predicted "
            "intervals); logs of the drilled holes near the targets with their composites."
        )
        return out
    options = [d for d in S.designs if not d["programme"]]
    in_programme = sum(d["pareto"] for d in S.designs if d["programme"])
    out += [
        "",
        f"PARETO-OPTIMAL DESIGN OPTIONS ({len(options) + in_programme} in the run, {in_programme} of them in the "
        "programme)",
    ]
    for d in options:
        out.append(
            f"  {d['design_id']}: E {d['collar'][0]:.0f} N {d['collar'][1]:.0f}, az {d['azimuth_grid']:.0f}, dip "
            f"{d['dip']:.0f}, {d['length']:.0f} m; hit {num(d['row'].get('hit_fraction')):.2f}; entry p50 "
            f"{d['entry'][1]:.1f} m, exit p50 {d['exit'][1]:.1f} m"
        )
    out += ["", "PAGES"]
    out += _wrap(
        "Design page for each programme hole; design table; plan; long section; a vertical section along every programme "
        "hole and every Pareto-optimal option (a. chargeability, b. resistivity, c. magnetic susceptibility, with the "
        "target volumes and the predicted intervals); logs of the drilled holes near the targets with their composites."
    )
    return out


def no_programme_lines(S: PackageScene) -> list[str]:
    """The summary of an evidence package: what each page shows, for a run that outlines no target
    volume."""

    out = ["", "IP LINES"]
    verb = "are" if "indices" in S.ip_doi_label else "is"
    for L in S.ip_lines:
        out += _wrap(
            f"{L.line_id}: 2.5-D model {L.path.name}; electrodes from station {L.electrode_from:.0f} to "
            f"{L.electrode_to:.0f} m; weakly chargeable at {L.weak:.1f} mV/V, chargeable at {L.chargeable:.1f} mV/V; depth "
            f"of investigation where {S.ip_doi_label} {verb} at or below {S.ip_doi_level:g}."
        )
    out += ["", "MAGNETICS"]
    out += _wrap(
        f"3-D susceptibility model {', '.join(S.mag_names)}; depth of investigation where the sensitivity index is at or "
        f"below {S.mag_doi_level:g}."
    )
    out += ["", f"DRILLED HOLES IN THE ANALYSIS EXTENT ({len(S.holes)})"]
    for h in sorted(S.holes, key=lambda h: h["e"]):
        out += _wrap(f"{h['hole_id']}: E {h['e']:.0f} N {h['n']:.0f}, {h['length']:.1f} m.")
    if S.trenches:
        out += ["", f"TRENCHES ({len(S.trenches)})"]
        for T in S.trenches:
            zones = f"; logged zones: {T['zone_text']}." if T["zone_text"] else "."
            out += _wrap(
                f"{T['id']}: {T['length']:.0f} m at azimuth {T['azimuth']:.0f} grid{zones}"
            )
    out += ["", "PAGES"]
    out += _wrap(
        "Plan on terrain hillshade; a long section along every IP line (a. chargeability, b. resistivity, c. magnetic "
        "susceptibility, with the drilled holes and their composites); logs of the drilled holes in the analysis "
        "extent with their composites."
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
        ratios = ([1.6] + [0.62] * len(elements) + [0.25]) * len(chunk)
        grid = fig.add_gridspec(1, len(ratios), width_ratios=ratios, wspace=0.06)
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
        fig.legend(handles=handles, loc="lower center", ncol=7, fontsize=5.8, frameon=False)
        where = "near the target" if S.volumes else "in the analysis extent"
        fig.suptitle(
            f"{S.title}: drilled holes {where}\nrock and logged minerals from the register log; {', '.join(elements)} "
            f"in 4 m composites (bars, {palette_name('concentration')}, log) with the single analyses (ticks)",
            fontsize=9,
        )
        fig.subplots_adjust(left=0.05, right=0.99, top=0.83, bottom=0.19)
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
                (target / f"IP_{L.line_id}_Inversion_Record.json").write_text(
                    json.dumps(
                        {k: record[k] for k in IP_RECORD_KEYS if k in record},
                        indent=2,
                        ensure_ascii=False,
                        default=str,
                    ),
                    encoding="utf-8",
                )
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
            residuals = scope / f"{scope.name}_Scalar_Data_Residuals_v01.parquet"
            if residuals.is_file():
                readings = pd.read_parquet(residuals)
                readings[[c for c in MAGNETIC_READING_COLUMNS if c in readings]].to_csv(
                    target / f"Magnetics_{scope.name}_Readings_Inverted.csv",
                    index=False,
                    encoding="utf-8-sig",
                )
            record = scope / f"{scope.name}_Inversion_Metadata_v01.json"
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
                "Hit fraction": round(num(d["row"].get("hit_fraction")), 2),
                "IP line(s)": ", ".join(lines),
                "Magnetic model(s)": ", ".join(models),
            }
        )
        sheets[f"{name} along hole"[:31]] = readable
        sheets[f"{name} intervals"[:31]] = intervals
    frame = pd.DataFrame(summary)
    frame.to_csv(folder / "Summary.csv", index=False, encoding="utf-8-sig")
    with pd.ExcelWriter(folder / f"{S.stem}_Hole_Data.xlsx", engine="openpyxl") as workbook:
        frame.to_excel(workbook, sheet_name="Summary", index=False)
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


# ---- facts and README ----------------------------------------------------------------------------
def package_facts(
    D: PackageDrawing, pdf_path: Path, png: list[str], gpkg_layers: list[str], hole_data: list[str]
) -> dict[str, Any]:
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
                    L.display["charge_norm"].vmin,
                    L.display["charge_norm"].vmax,
                ],
                "resistivity_stretch_ohm_m": [
                    L.display["rho_norm"].vmin,
                    L.display["rho_norm"].vmax,
                ],
            }
            for L in S.ip_lines
        ],
        "norms": {k: [float(v.vmin), float(v.vmax)] for k, v in D.norms.items()},
        "chi_display_top_si": D.chi_top,
        "chi_p98_si": D.chi_p98,
        "chi_share_above_display_top": D.chi_display_share,
        "pdf_pages": len(PdfReader(str(pdf_path)).pages),
        "pages": png,
        "geopackage_layers": gpkg_layers,
        "hole_data_files": hole_data,
        "notes": S.notes,
    }
    for d in S.designs:
        collar = Point(*d["collar"][:2])
        facts["designs"].append(
            {
                "name": d["name"],
                "run_hole_id": d["run_hole_id"],
                "design_id": d["design_id"],
                "programme": d["programme"],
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
                "toe_spread_p90": d["toe_spread_p90"],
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


def readme_lines(
    D: PackageDrawing,
    pdf_path: Path,
    png: list[str],
    written: list[str],
    gpkg_path: Path,
    gpkg_layers: list[str],
    hole_data: list[str],
    compare_run: Path | None,
) -> list[str]:
    S = D.scene
    settings = S.settings
    lines = [
        f"{S.title}: drill design figure package, EPSG:{S.epsg}",
        "",
        f"Built by drilling.package from run {S.run_id}.",
        "",
        "INPUTS",
    ]
    seen = set()
    for label, path, digest in list(dict.fromkeys(S.inputs)):
        if (label, str(path)) in seen:
            continue
        seen.add((label, str(path)))
        lines.append(f"  {label}: {path}")
        if digest and Path(path).is_file():
            lines.append(f"    sha256 {sha256_file(Path(path))}")
    if compare_run is not None:
        lines.append(f"  run compared with: {compare_run}")
    renamed = [d for d in S.designs if d["programme"] and d["run_hole_id"] != d["name"]]
    if renamed:
        lines += [
            "",
            "PROGRAMME HOLES RENUMBERED (renumber_by hit; the run's ids in run_hole_id)",
            "  "
            + "; ".join(
                f"{d['name']} = the run's {d['run_hole_id']} (deviated hit "
                f"{num(d['row'].get('deviated_hit_fraction', d['row'].get('hit_fraction'))):.2f})"
                for d in renamed
            ),
        ]
    if not S.designs:
        lines += [
            "",
            "NO PROGRAMME: the run proposes no hole, so this is an evidence package (plan, IP long sections, "
            "logs, GeoPackage without collars).",
        ]
    if S.notes:
        lines += ["", "NOTES", *(f"  {note}" for note in S.notes)]
    from pypdf import PdfReader

    lines += [
        "",
        "OUTPUTS",
        f"  {pdf_path.name} ({len(PdfReader(str(pdf_path)).pages)} pages)",
        *[f"  {name}" for name in png],
        *[f"  {name}" for name in written],
        f"  {S.stem}_Package_Facts.json",
        f"  {gpkg_path.name} (EPSG:{S.epsg}; layers and features: {', '.join(gpkg_layers)})",
        f"    sha256 {sha256_file(gpkg_path)}",
    ]
    if hole_data:
        lines.append(
            f"  Hole_Data/ ({len(hole_data)} files: per drawn hole, the values along it and the data they were read from)"
        )
    mag_core = D.mag_core_m if np.isfinite(D.mag_core_m) else 25.0
    rule = (
        "the base of the deepest admitted cell"
        if settings.doi_surface == "deepest"
        else "the top of the shallowest cell not admitted"
    )
    magnetic_rule = (
        "deepest depth at which the interpolated sensitivity index is still at or below"
        if settings.doi_surface == "deepest"
        else "depth at which the interpolated sensitivity index first exceeds"
    )
    fade = (
        "The models are drawn in full colour throughout and the surface is drawn as a thin line."
        if settings.doi_fade_floor >= 1.0
        else f"Full colour above it; below, the opacity falls linearly to {settings.doi_fade_floor:g} at the same surface "
        f"taken at the threshold + {settings.doi_fade_band:g} (IP {S.ip_doi_level + settings.doi_fade_band:g}, magnetics "
        f"{S.mag_doi_level + settings.doi_fade_band:g})."
    )
    conventions = [
        "Sections are vertical planes along each hole's grid azimuth, true scale; the long section follows each IP line, and "
        "one runs through each target volume no line passes over, along its long axis. Holes within the section window are "
        f"projected with their distance. Hole sections: window {settings.section_window_m:.0f} m; long sections: "
        f"{settings.long_window_m:.0f} m. Drilled holes carry their 4 m composites.",
        "Target volumes are the run's regions rebuilt from Target_Model.npz (26-connected cells with persistence at or above "
        "the run's threshold, at least its minimum cells, ranked largest first, checked cell for cell against "
        "Target_Regions.csv). Each is named by the nearest IP line and station (line@station) when a line passes within "
        f"twice its lateral support, else by its centre. Its extent across the run's other {S.sets} (dashed) is the union of "
        "every region of theirs sharing a cell with it.",
        *(
            [
                f"Targets and designs at {S.variant_label}: 05_targets and 06_designs of {S.design_root}; holes, geology, soil "
                "and geophysics from the base run and its specification."
            ]
            if S.variant
            else []
        ),
        "IP: the nearest declared 2.5-D section within its lateral support of the plane, read at its own elevations shifted "
        "per station to the package's terrain, and only between the line's first and last electrode. Magnetics: the "
        "declared scalar susceptibility models; where several reach a point the finest cell keeps it.",
        f"Drawing: IP and magnetics are interpolated linearly between the models' cell centres onto a {DISPLAY_STEP_M:g} m "
        "section grid (IP in the line's station-depth frame; resistivity and susceptibility in log10)."
        + (
            f" The drawn susceptibility is then smoothed in linear SI by a Gaussian of sigma {settings.mag_smooth_m:g} m along "
            "and down the section, normalised by the smoothed mask of the model's cells so it neither fades nor spreads at "
            "the ground or the model's edge; the scale, the DOI line and every quoted value use the unsmoothed field."
            if settings.mag_smooth_m > 0
            else ""
        ),
        "Depth of investigation in the drawing: one continuous surface per IP line by the drill calculation's own rule "
        f"(geophysics.ip.member_doi = {S.ip_member_doi}: a section cell is admitted where its {S.ip_doi_words} at or below "
        f"{S.ip_doi_level:g}, inside the core), at every electrode station {rule}, smoothed by a running median over "
        f"{DOI_MEDIAN_STATIONS} stations; for magnetics the {magnetic_rule} {S.mag_doi_level:g} in every section column, "
        f"smoothed over {DOI_MEDIAN_MAG_CELLS} core-cell widths ({DOI_MEDIAN_MAG_CELLS * mag_core:.0f} m). {fade}",
        "Colours follow the shared scientific colour standard (products/color_ramps.py, version "
        f"{color_ramps.STYLE_VERSION}). Panels: chargeability, resistivity and magnetic susceptibility, each on its own "
        f"colour map. Chargeability {palette_name('chargeability')}, linear per IP line from the 2nd to the 98th "
        "percentile of its admitted cells inside the electrode spread (lower and higher values saturate), with a dashed, "
        f"labelled contour at the line's chargeable threshold; resistivity {palette_name('resistivity')}, per line in "
        f"log10 over the same percentiles; susceptibility {palette_name('susceptibility')}, linear from 0 to "
        f"{D.chi_top:g} SI, the larger of {CHI_DISPLAY_FLOOR_SI:g} SI and the 98th percentile ({D.chi_p98:.4g} SI) of "
        "the drawn section cells inside the magnetic DOI rounded up to a clean value (higher values saturate; "
        f"{D.chi_display_share:.1%} of those cells lie above it). Composite strips and bars are geochemistry: "
        f"{palette_name('concentration')}, log10 from the 5th percentile to the maximum of each element's "
        "composites.",
        "Every value quoted in the text, tables and GeoPackage is the model's own cell value along the hole, not the "
        "interpolated picture. IP values are quoted only from cells the drill calculation counts: a cell outside the "
        "line's electrode span, or whose resistivity or chargeability lies within the tolerance of an inversion bound the "
        "base model records (model_support.at_bound), is left out; where every cell of an interval is left out the value "
        "reads 'not resolved'. The sections draw every cell with its model value; a cell held at a resistivity bound "
        "takes no part in either colour stretch, so its limit value saturates at the end of the scale.",
        "Geology (text and tables): the most likely class of the run's weighted geological models (Geology_Classes.npz). "
        "Deviation envelope: p5-p95 across the hole of the run's deviation model (deviation_draws and desurvey with the "
        "run's draws, azimuth and dip spreads and set-out error), seeded from the specification's seed and the design id.",
        "Entry, exit and hit fraction are the run's (its design tables); vertical depth = along-hole depth x sin(dip) on the "
        "planned path; RL = collar RL minus vertical depth. Azimuths: grid from the run; true = grid + convergence; "
        f"magnetic = true - IGRF-14 declination at the collar on {settings.declination_date.isoformat()}.",
        *(
            [
                "Trenches: logged zones from the trench interval tables (zones a description names 'Зона ...', or a "
                "house-layout ZONE table), spread along the trench by the logged length; "
                + "; ".join(f"{T['id']}: {T['zone_text'] or 'no named zone'}" for T in S.trenches)
                + "."
            ]
            if S.trenches
            else []
        ),
        "Soil values: the stations the run's surface stage used (04_surface/Surface_<element>_Stations.csv), laboratory "
        "assays as reported and pXRF converted to the laboratory scale where the laboratory took no sample; stations within "
        "75 m of the target zone's plan trace or the volume's footprint.",
    ]
    lines += ["", "CONVENTIONS"]
    for text in conventions:
        lines += textwrap.wrap(text, 126, initial_indent="  ", subsequent_indent="  ")
    return lines
