"""What a planned hole should cut, as a drill design package's design page words it.

``package_scene.design_expectations`` reads a design's values along it and lays out its predicted
intervals. This module words two parts of them: the chargeability and susceptibility each stretch
falls in, read from the model each point is read from and said inside or beyond that model's depth
of investigation (:func:`model_intervals`), and the minerals the hole should cut, from those
stretches and the drilled holes nearest it (:func:`mineral_lines`).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import numpy as np

from mining_pipeline.core.drilling.package_models import (
    CHI_EDGES,
    CHI_WORDS,
    class_runs,
    rng,
    rngv,
    runs_of,
    source_class_runs,
    threshold_words,
)
from mining_pipeline.core.drilling.trajectories import vertical

if TYPE_CHECKING:
    from mining_pipeline.core.drilling.package_scene import PackageScene

__all__ = ["along", "mineral_lines", "model_intervals"]


def along(a: float, b: float, dip: float) -> str:
    return (
        f"{a:.0f}-{b:.0f} m along the hole ({vertical(a, dip):.0f}-{vertical(b, dip):.0f} m "
        "vertical)"
    )


def model_intervals(
    S: PackageScene, d: dict, add: Callable[..., None], chi: np.ndarray
) -> tuple[list[tuple], list[tuple]]:
    """Add the chargeability and susceptibility intervals along design ``d`` (``add(from, to,
    kind, values, statement)``) and return its chargeability class runs, each with the model it
    is read from, and the class runs of ``chi``, the susceptibility inside the magnetic depth of
    investigation.

    Chargeability is given in the classes of the model each stretch is read from, with a joint
    3-D model's beside a 2.5-D line's where both reach (``drill_package_ip``); susceptibility in
    its classes, the MVI model's beside the scalar model's. Every stretch says whether it lies
    inside its model's depth of investigation, and a stretch no model reaches says so (the review
    of 9 December 2026: an omitted label read as support)."""

    v, md, length = d["values"], d["md"], d["length"]
    half = (md[1] - md[0]) / 2
    rho = v["rho_q"]
    reached = np.isfinite(v["chargeability_mv_v"])
    sources, pick = d.get("ip_sources") or S.ip_lines, v["ip_pick"]

    def doi_words(index, sel, level, kind):
        seen = np.nan_to_num(index[sel], nan=9.0) <= level
        where = "inside" if seen.all() else "beyond" if not seen.any() else "partly beyond"
        return f"; {where} the {kind} depth of investigation"

    def charge_intervals(values, at, doi, beside=""):
        found = source_class_runs(md, values, at, sources, half, length)
        for a, b, lo, hi, cls, source in found:
            sel = (md >= a) & (md <= b)
            words = ["low", "weakly chargeable", "chargeable"][cls]
            # Resistivity is quoted from the model each point is read from, never the one beside.
            rho_words = (
                ""
                if beside
                else rngv(np.nanmin(rho[sel]), np.nanmax(rho[sel]), "rho", "ohm m")
                if np.isfinite(rho[sel]).any()
                else "resistivity not resolved"
            )
            add(
                a,
                b,
                "chargeability",
                ", ".join(p for p in (rng(lo, hi, ".1f", "mV/V"), rho_words) if p)
                + doi_words(doi, sel, S.ip_doi_level, "IP"),
                f"{source.model_name}, {words}{beside}",
            )
        return found

    charge_runs = charge_intervals(v["charge_q"], pick, v["doi_ip_index"])
    for k, source in enumerate(sources):
        for a, b in runs_of(reached & (pick == k) & ~np.isfinite(v["charge_q"]), md):
            add(
                max(0.0, a - half),
                min(length, b + half),
                "chargeability",
                "not resolved",
                f"{source.model_name}, {source.unresolved}",
            )
    if "beside_charge_q" in v:
        charge_intervals(
            v["beside_charge_q"], v["beside_pick"], v["beside_doi_ip"], ", beside the 2.5-D line"
        )
    if sources:
        for a, b in runs_of(~reached, md):
            add(
                max(0.0, a - half),
                min(length, b + half),
                "chargeability",
                "no IP model reaches it",
                "no 2.5-D line's lateral reach or joint 3-D model holds this stretch",
            )
    for name, values, doi, paths in (
        ("3-D magnetic model", v.get("chi"), v.get("mag_doi"), S.mag_paths),
        (
            "MVI magnetic model, magnetisation amplitude",
            v.get("mvi"),
            v.get("mvi_doi"),
            getattr(S, "mvi_paths", []),
        ),
    ):
        if values is None or not paths:
            continue
        values = np.asarray(values, float)
        doi = np.nan_to_num(np.asarray(doi, float), nan=9.0)
        seen = np.isfinite(values) & (doi <= S.mag_doi_level)
        for a, b, lo, hi, cls in class_runs(
            md, np.where(seen, values, np.nan), CHI_EDGES, half, length
        ):
            add(
                a,
                b,
                "susceptibility",
                f"{rngv(lo, hi, 'chi', 'SI')}; inside the magnetic depth of investigation",
                f"{name}, {CHI_WORDS[cls]}",
            )
        for mask, words in (
            (np.isfinite(values) & ~seen, "beyond the magnetic depth of investigation"),
            (~np.isfinite(values), "no magnetic model reaches it"),
        ):
            for a, b in runs_of(mask, md):
                add(max(0.0, a - half), min(length, b + half), "susceptibility", words, name)
    return charge_runs, class_runs(md, chi, CHI_EDGES, half, length)


def mineral_lines(
    S: PackageScene,
    d: dict,
    charge_runs: list[tuple],
    chi_runs: list[tuple],
    chi: np.ndarray,
    nearby: list[dict[str, Any]],
) -> tuple[list[str], list[str]]:
    """The design page's lines of what minerals design ``d`` should cut and their short names,
    from its chargeable and strongly magnetic stretches (:func:`model_intervals`), its
    susceptibility inside the magnetic depth of investigation (``chi``) and the pyrite and oxidised
    zone logged in the drilled holes ``nearby``."""

    md, length, dip = d["md"], d["length"], d["dip"]
    lines, minerals = [], []
    # Only a stretch at or above its model's own chargeable threshold names a chargeable mineral:
    # the weakly chargeable class reaches down to near background on some lines (the review of 9
    # December 2026), and chargeability alone cannot tell sulphides from graphite or clay.
    chargeable = [run for run in charge_runs if run[4] >= 2]
    named = list({id(run[5]): run[5] for run in chargeable}.values())
    pyrite_holes = []
    for h in nearby:
        spans = S.hole_facts[h["hole_id"]]["spans"]
        if "pyrite (Fe)" in spans:
            a, b = spans["pyrite (Fe)"]
            pyrite_holes.append(f"{h['hole_id']} ({a:.0f}-{b:.0f} m)")
    if chargeable:
        text = (
            "Chargeable minerals where the hole is chargeable: "
            + "; ".join(
                f"{rng(lo, hi, '.1f', 'mV/V')} at {along(a, b, dip)}"
                + (f" ({source.model_name})" if len(named) > 1 else "")
                for a, b, lo, hi, _cls, source in chargeable
            )
            + f" ({threshold_words(named)}). Disseminated sulphides such as pyrite are the usual "
            "cause, but barren pyrite, graphite and clay respond alike, so chargeability alone "
            "does not show sulphide mineralisation."
        )
        if pyrite_holes:
            text += f" Pyrite is logged in {', '.join(pyrite_holes)}."
        lines.append(text)
        minerals.append("pyrite, graphite or clay (chargeable)")
    elif pyrite_holes:
        lines.append(f"Pyrite (Fe), as logged in {', '.join(pyrite_holes)}.")
        minerals.append("pyrite (Fe)")
    oxidised = [
        (h["hole_id"], S.hole_facts[h["hole_id"]]["oxidised_to_m"])
        for h in nearby
        if np.isfinite(S.hole_facts[h["hole_id"]]["oxidised_to_m"])
    ]
    if oxidised:
        deepest = max(oxidised, key=lambda item: item[1])
        md_oxide = min(length, deepest[1] / math.sin(math.radians(abs(dip))))
        text = (
            "Iron oxides (limonite and hematite after pyrite) in the oxidised upper part, to about "
            f"{deepest[1]:.0f} m vertical ({md_oxide:.0f} m along this hole), the depth {deepest[0]} "
            "logs them to"
        )
        others = [f"{h} (to {m:.0f} m)" for h, m in oxidised if h != deepest[0]]
        lines.append(
            text + ("; also logged in " + ", ".join(others) + "." if len(oxidised) > 1 else ".")
        )
        minerals.append(f"limonite-hematite (Fe oxide) to {deepest[1]:.0f} m vertical")
    magnetic = [(a, b, lo, hi) for a, b, lo, hi, cls in chi_runs if cls >= 3]
    if magnetic:
        lines.append(
            "Magnetite (Fe oxide) is the likely carrier where the hole is strongly magnetic: "
            + "; ".join(
                f"{rngv(lo, hi, 'chi', 'SI')} at {along(a, b, dip)}" for a, b, lo, hi in magnetic
            )
            + ". Mafic and intermediate rock such as gabbro and diorite carries magnetite without "
            "any mineralisation, so this marks the rock, not a deposit."
        )
        minerals.append("magnetite (Fe oxide), strongly magnetic rock")
    if np.isfinite(chi).any():
        reach = md[np.isfinite(chi)]
        cls = int(np.digitize(np.nanmax(chi), CHI_EDGES))
        lines.append(
            f"Susceptibility {rngv(np.nanmin(chi), np.nanmax(chi), 'chi', 'SI')} ({CHI_WORDS[cls]}) "
            f"over {along(float(reach.min()), float(reach.max()), dip)}, within the magnetic "
            "model's depth of investigation."
        )
    return lines, minerals
