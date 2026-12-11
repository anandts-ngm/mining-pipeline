"""The pages of a body's evidence package (``products.hypothesis_evidence``): the summary, the
geometry, the evidence by family, the contribution matrix, what each observation says, the
sensitivities and variants, the context map, what would separate the leading models, the
provenance and limitations and the appendix, each a ``sheet_package.Sheet``. They draw the
account (``BodyAccount``) and compute nothing the run did not record or its scorer give. The
words every page shares are held here too: the families' titles, what an observation says of
one model against another (:func:`stance`) and the JORC Code's reserved words
(:func:`check_wording`), which every page is checked against (:func:`checked`).
"""

from __future__ import annotations

import json
import math
import re
import textwrap
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from mining_pipeline.core.interpretation import evidence_account as account_of
from mining_pipeline.core.interpretation import evidence_contract as contract
from mining_pipeline.core.interpretation.deposit_bands import TIE, evidence_band, glow_band
from mining_pipeline.products import map_sheets

if TYPE_CHECKING:
    from mining_pipeline.products.hypothesis_evidence import BodyAccount

__all__ = [
    "FAMILY_TITLES",
    "FOOTER",
    "NOT_TESTED",
    "STANCES",
    "check_wording",
    "checked",
    "family_rows",
    "matrix_rows",
    "model_name",
    "sheets",
    "stance",
    "stance_rows",
    "summary_lines",
    "variant_rows",
]

#: What a family of evidence is called on the pages, in the order the pages give them, with the
#: families no deposit-hypotheses run scores on their own (trench channels, read with the rock
#: chips, and drilling, read by ``drilling.deposit-check``).
FAMILY_TITLES = {
    "geometry": "Geometry of the body (shape, size, depth)",
    "geology": "Geology (host rock, intrusion proximity)",
    "magnetics": "Magnetics",
    "ip": "IP (chargeability)",
    "resistivity": "Resistivity",
    "soils": "Soils",
    "rock chips": "Rock chips",
    "trench channels": "Trench channels",
    "drilling": "Drilling",
    "remote sensing": "Remote sensing (satellite mineral systems)",
}
#: What an observation says of the leading model against another (barren ground or the second
#: model): it favours the leading model, favours the other, the two expect it equally, it was
#: not observed, it was set aside, or it was observed but not scored.
STANCES = ("supports", "contradicts", "inconclusive", "unobserved", "set aside", "unknown")
#: How a sensitivity the run's records cannot answer is reported, never as a result.
NOT_TESTED = "not tested"
#: The words no page may use of a body: it is an anomaly body of an inversion model and its
#: ranking an exploration result (JORC Code 2012, clauses 18 and 19), not a deposit,
#: mineralisation, an orebody, a resource, a reserve or an Exploration Target. ``deposit`` is
#: allowed only as part of the name of the method (``deposit model``, ``deposit hypotheses``,
#: ``deposit type``, ``deposit-check``) and of a body's reference (``deposit:<run>:<body>``).
FORBIDDEN = re.compile(
    r"\b(?:ore\s*bod(?:y|ies)|ores?|mineralis(?:ation|ed)|mineraliz(?:ation|ed)|resources?|"
    r"reserves?|exploration\s+targets?|deposits?(?!\s*[- ]?(?:models?|hypothes[ie]s|types?|"
    r"check|bands?)\b|:))\b",
    re.IGNORECASE,
)


def stance(item: contract.Observation, factor: float | None) -> str:
    """What an observation says of the leading model against another (:data:`STANCES`), from
    its factor between the two (``None`` where it was not scored)."""

    if item.status == contract.SET_ASIDE:
        return "set aside"
    if not item.observed:
        return "unobserved"
    if factor is None or math.isnan(factor):
        return "unknown"
    if math.isclose(factor, 1.0, rel_tol=TIE):
        return "inconclusive"
    return "supports" if factor > 1.0 else "contradicts"


def check_wording(text: str, name: str) -> None:
    """Refuse a page whose text says what a body is beyond an anomaly body and its ranked
    explanations (:data:`FORBIDDEN`), naming the page and the words."""

    found = sorted({hit.group(0) for hit in FORBIDDEN.finditer(text)})
    if found:
        raise ValueError(f"{name} uses words the JORC Code reserves: {', '.join(found)}")


def model_name(result: BodyAccount, key: str | None) -> str:
    """The catalogue's label of the model ``key``."""

    return map_sheets.MISSING if key is None else result.labels.get(key, key)


#: The line every page of a package ends with.
FOOTER = (
    "Exploration results (JORC Code 2012): an anomaly body of an inversion model, its "
    "explanations ranked by the catalogue's drafted likelihoods and the licence's priors; no "
    "tonnage or grade is estimated."
)
#: The characters a line of a text page holds at the pages' type size.
LINE = 150


def _bf(value: float | None) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return map_sheets.MISSING
    if math.isinf(value):
        return "unbounded" if value > 0 else "0"
    return f"{value:.4g}"


def _log(value: float | None) -> str:
    if value is None or math.isnan(value):
        return map_sheets.MISSING
    if math.isinf(value):
        return "unbounded" if value > 0 else "ruled out"
    return f"{value:+.3f}"


def _number(value, digits: int = 1, unit: str = "") -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return map_sheets.MISSING
    text = f"{float(value):,.{digits}f}"
    return f"{text} {unit}".strip()


def _share(value) -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return map_sheets.MISSING
    return f"{100 * float(value):.0f} %"


def _wrap(text: str, indent: str = "") -> list[str]:
    return textwrap.wrap(
        str(text), LINE, initial_indent=indent, subsequent_indent=indent + "  "
    ) or [""]


def _band_words(band: str) -> str:
    return {
        "weak": "not worth more than a bare mention",
        "positive": "positive",
        "strong": "strong",
        "very strong": "very strong",
    }[band]


def summary_lines(result: BodyAccount, project: str, run_id: str) -> list[str]:
    """The summary page: the reference, the full ranking, how far apart the leading models are,
    why barren ground is or is not first, the four things kept apart, and the next evidence
    worth reading."""

    scored, barren = result.scored, result.barren
    lines = [
        f"Reference {result.reference}",
        f"Body {result.body}, scored by {run_id}; detail area "
        f"{result.area or 'none (licence-wide)'}.",
        "",
        "Every explanation the catalogue ranks, by relative weight (the posterior under the drafted "
        "likelihoods and the licence's priors) and by Bayes factor against barren ground (the "
        "evidence alone):",
        "",
        f"  {'Rank':<5}{'Model':<58}{'Prior':>7}{'Bayes factor':>14}{'log10':>8}"
        f"{'Weight':>9}{'Needs':>8}  Band of evidence",
    ]
    for rank, key in enumerate(result.ranked, start=1):
        factor = result.recorded[key]
        lines.append(
            f"  {rank:<5}{model_name(result, key)[:57]:<58}{result.priors[key]:>7.2f}"
            f"{_bf(factor):>14}{_log(math.log10(factor) if factor > 0 else -math.inf):>8}"
            f"{scored['probabilities'][key]:>9.4f}"
            f"{(_bf(result.needed[key]) if key != barren else 'ref'):>8}  "
            f"{'reference' if key == barren else glow_band(factor)}"
        )
    lines += [
        "",
        "  Needs: the factor against barren ground a model needs for its relative weight to "
        "reach barren ground's under these priors.",
        "",
    ]
    lines += _separation_lines(result)
    lines += [""] + _barren_lines(result)
    lines += [""] + _kept_apart_lines(result)
    lines += [""] + _next_lines(result)
    return [part for line in lines for part in (_wrap(line) if len(line) > LINE else [line])]


def _separation_lines(result: BodyAccount) -> list[str]:
    if result.separation is None:
        return ["Fewer than two deposit models are ranked; no separation is given."]
    item = result.separation
    first, second = item["first"], item["second"]
    ratio = item["ratio"]
    plain = (
        "the evidence barely separates them"
        if item["band"] == "weak"
        else f"the evidence separates them ({_band_words(item['band'])})"
    )
    return [
        f"Leading deposit models: {model_name(result, first)} (Bayes factor {_bf(result.recorded[first])}) "
        f"and {model_name(result, second)} ({_bf(result.recorded[second])}). Their Bayes factor "
        f"against each other is {_bf(ratio)} (log10 {_log(item['log10'])}), "
        f"{_band_words(item['band'])} on the scale of Kass and Raftery (1995): {plain}.",
    ]


def _barren_lines(result: BodyAccount) -> list[str]:
    barren = result.barren
    leading = result.leading
    if leading is None:
        return ["No deposit model is ranked."]
    factor = result.recorded[leading]
    need = result.needed[leading]
    prior = result.priors[barren]
    if result.barren_first:
        return [
            f"Barren ground ranks first. Its prior is {prior:.2f}, so a model with prior "
            f"{result.priors[leading]:.2f} needs a Bayes factor of {_bf(need)} against it to "
            f"match its weight; the leading model's is {_bf(factor)}, short of it. The body is "
            "packaged all the same: what it showed, and what would change its ranking, are "
            "set out below.",
        ]
    return [
        f"Barren ground ranks {result.barren_rank} of {len(result.ranked)}: its prior of "
        f"{prior:.2f} would need the leading model's Bayes factor below {_bf(need)}; the "
        f"evidence gives {_bf(factor)}.",
    ]


def _kept_apart_lines(result: BodyAccount) -> list[str]:
    source = result.source
    geometry = result.geometry or {}
    status = geometry.get("threshold_extent_status") or NOT_TESTED
    inside = geometry.get("inside_doi_share")
    variants = [item for item in geometry.get("variants") or () if item.get("jaccard") is not None]
    overlap = (
        ", ".join(f"{item['name']} {item['jaccard']:.2f}" for item in variants)
        if variants
        else NOT_TESTED
    )
    leading = result.leading
    factor = result.recorded[leading] if leading else None
    return [
        "Four things kept apart:",
        f"  Survey quality: {source.get('fit_status') or map_sheets.MISSING}; depth of "
        f"investigation {source.get('doi_state') or map_sheets.MISSING}; decision use "
        f"{source.get('decision_use') or map_sheets.MISSING}.",
        f"  Geometric confidence: {_share(inside)} of its cells inside the depth of "
        f"investigation it is judged by ({geometry.get('doi_basis') or map_sheets.MISSING}); "
        f"separable at its level: {status.replace('_', ' ')}; overlap (Jaccard) with its "
        f"variants: {overlap}.",
        "  Separation of the deposit types: "
        + (
            f"{_bf(result.separation['ratio'])} between the leading two "
            f"({result.separation['band']})."
            if result.separation
            else map_sheets.MISSING
        ),
        f"  Strength of the evidence against barren ground: leading model's factor "
        f"{_bf(factor)} ({evidence_band(factor, result.barren_first)}).",
    ]


def _next_lines(result: BodyAccount) -> list[str]:
    if not result.discriminating:
        return ["Next evidence: no two deposit models to separate."]
    unread = [
        row
        for row in result.discriminating
        if row["status"] != contract.OBSERVED and row["family"] not in ("geometry",)
    ]
    best = (unread or result.discriminating)[0]
    first, second = result.leading, result.second
    how = (
        f"it is {best['status']} at the body"
        if best["status"] != contract.OBSERVED
        else f"it was read as {', '.join(best['levels'] or [])}"
    )
    return [
        f"Recommended next step: read {best['evidence']} ({best['family']}), the kind of "
        f"evidence "
        + ("not yet observed " if unread else "")
        + f"whose rows set {model_name(result, first)} and {model_name(result, second)} furthest apart "
        f"(Jeffreys divergence {best['divergence']:.2f}); {how}. Its level "
        f"{best['for_first']} would favour {model_name(result, first)} by {_bf(best['for_first_ratio'])}, "
        f"{best['for_second']} would favour {model_name(result, second)} by "
        f"{_bf(1 / best['for_second_ratio']) if best['for_second_ratio'] else 'without bound'}. "
        "This names evidence to gather; the choice of any hole is drilling.calculate's and the "
        "owner's.",
    ]


def matrix_rows(result: BodyAccount) -> list[dict[str, Any]]:
    """The evidence contribution matrix: each observation's log10 factor against barren ground
    under each model, grouped by family with each family's sum, then the sum over every
    observation and the run's recorded log10 Bayes factor, which it must equal."""

    keys = [key for key in result.ranked if key != result.barren]
    rows = []
    table = {str(row["evidence"]): row for row in result.evidence.to_dict("records")}
    for family in [
        *contract.FAMILIES,
        *sorted({contract.family_of(n) for n in result.observations} - set(contract.FAMILIES)),
    ]:
        names = [name for name in result.observations if contract.family_of(name) == family]
        if not names:
            continue
        for name in names:
            item = result.observations[name]
            contribution = result.scored["contributions"].get(name)
            record = table.get(name, {})
            rows.append(
                {
                    "family": family,
                    "evidence": name,
                    "status": item.status,
                    "levels": " or ".join(item.levels)
                    if item.observed and item.levels
                    else map_sheets.MISSING,
                    "group": record.get("group")
                    if isinstance(record.get("group"), str)
                    else map_sheets.MISSING,
                    "support": _number(item.support.weight, 3)
                    if item.support
                    else map_sheets.MISSING,
                    "weight": _number(contribution["weight"], 3)
                    if contribution
                    else map_sheets.MISSING,
                    **{
                        key: _log(result.factors[name][key])
                        if name in result.factors
                        else "not scored"
                        for key in keys
                    },
                }
            )
        if family in result.families:
            rows.append(
                {
                    "family": family,
                    "evidence": f"{family}: sum",
                    "status": "",
                    "levels": "",
                    "group": "",
                    "support": "",
                    "weight": "",
                    **{key: _log(result.families[family].get(key)) for key in keys},
                }
            )
    totals = {key: sum(row.get(key, 0.0) for row in result.factors.values()) for key in keys}
    rows.append(
        {"family": "all", "evidence": "sum over the observations", "status": "", "levels": "",
         "group": "", "support": "", "weight": "", **{key: _log(totals[key]) for key in keys}}
    )  # fmt: skip
    rows.append(
        {"family": "run", "evidence": "recorded log10 Bayes factor", "status": "", "levels": "",
         "group": "", "support": "", "weight": "",
         **{key: _log(math.log10(result.recorded[key]) if result.recorded[key] > 0 else -math.inf)
            for key in keys}}
    )  # fmt: skip
    return rows


def stance_rows(result: BodyAccount) -> list[dict[str, Any]]:
    """Each observation, what it showed and why, and what it says of the leading model against
    barren ground and against the second model (:data:`STANCES`)."""

    leading, second, barren = result.leading, result.second, result.barren
    table = {str(row["evidence"]): row for row in result.evidence.to_dict("records")}
    rows = []
    for name, item in result.observations.items():
        contribution = result.scored["contributions"].get(name)
        likelihood = contribution["likelihood"] if contribution else None
        record = table.get(name, {})
        against_barren, against_second = (
            None
            if likelihood is None or leading is None or other is None
            else account_of.ratio(likelihood[leading], likelihood[other])
            for other in (barren, second)
        )
        rows.append(
            {
                "family": contract.family_of(name),
                "evidence": name,
                "shows": " or ".join(item.levels)
                if item.observed and item.levels
                else map_sheets.MISSING,
                "reason": _readable(str(record.get("reason") or item.reason or "")),
                "vs_barren": stance(item, against_barren),
                "factor_vs_barren": against_barren,
                "vs_second": stance(item, against_second),
                "factor_vs_second": against_second,
            }
        )
    return rows


def family_rows(result: BodyAccount, populations: Sequence[Mapping[str, Any]]) -> list[dict]:
    """Every family of evidence (:data:`FAMILY_TITLES`) with what the body showed of it: its
    observations' statuses, its log10 factor for the leading model against barren ground and
    against the second, or why it has none (trench channels pooled with rock chips; drilling
    not read by the deposit hypotheses)."""

    leading, second = result.leading, result.second
    channels = [
        str(item["population"])
        for item in populations
        if "channel" in str(item.get("population", "")).lower()
    ]
    found = []
    for family, title in FAMILY_TITLES.items():
        names = [name for name in result.observations if contract.family_of(name) == family]
        if family == "trench channels":
            found.append(
                {"family": title, "status": "read with the rock chips",
                 "detail": (
                     "channel samples are read as rock-chip populations ("
                     + (", ".join(channels) if channels else "none in this run")
                     + "), so their contribution is the rock chips'; left out alone: "
                     + NOT_TESTED
                 ), "vs_barren": map_sheets.MISSING, "vs_second": map_sheets.MISSING}
            )  # fmt: skip
            continue
        if family == "drilling":
            found.append(
                {"family": title, "status": "not read by this scoring",
                 "detail": "holes are read against the same priors and rows by "
                           "drilling.deposit-check, not by the deposit hypotheses",
                 "vs_barren": map_sheets.MISSING, "vs_second": map_sheets.MISSING}
            )  # fmt: skip
            continue
        statuses = sorted({result.observations[name].status for name in names})
        sums = result.families.get(family, {})
        found.append(
            {
                "family": title,
                "status": ", ".join(statuses) if statuses else "no record",
                "detail": f"{len(names)} observation{'s' if len(names) != 1 else ''}",
                "vs_barren": _log(sums.get(leading)) if sums and leading else map_sheets.MISSING,
                "vs_second": _log(sums[leading] - sums[second])
                if sums and leading and second
                else map_sheets.MISSING,
            }
        )
    return found


def variant_rows(result: BodyAccount) -> list[dict[str, Any]]:
    """The body's threshold and depth-of-investigation variants: how much of it each keeps, its
    overlap with the body, its depths and volume, and its ranking, which no run scored."""

    geometry = result.geometry or {}
    rows = [
        {
            "variant": f"{item['family']}: {item['name']}",
            "level": item["level"],
            "drawn": "yes" if item["present"] else "no",
            "kept": _share(item.get("kept_share")),
            "jaccard": _number(item.get("jaccard"), 3),
            "top": _number(item.get("depth_to_top_m"), 1, "m"),
            "base": _number(item.get("depth_to_base_m"), 1, "m"),
            "volume": _number(item.get("volume_m3"), 0, "m3"),
            "ranking": NOT_TESTED,
        }
        for item in geometry.get("variants") or ()
    ]
    rows += [
        {"variant": item["name"], "level": item["level"], "drawn": "the body again",
         "kept": "", "jaccard": "", "top": "", "base": "", "volume": "",
         "ranking": f"coincides with the body's level ({item['with']}): tests nothing"}
        for item in result.coinciding
    ]  # fmt: skip
    return rows


# ---- the pages --------------------------------------------------------------------------------
def _text_figure(title: str, lines: list[str]):
    from mining_pipeline.products.package_pages import text_pages

    return text_pages(title, lines, per_page=60, size=6.8)


def _table(title: str, columns, rows, subtitle: str = ""):
    from mining_pipeline.products.package_pages import table_pages

    return table_pages(title, columns, rows, size=5.6, subtitle=subtitle)


def _geometry_page(result: BodyAccount, project: str):
    from mining_pipeline.products import body_figures
    from mining_pipeline.products.inversion_figures import body_method

    figure = map_sheets.new_sheet()
    map_sheets.titles(figure, project, "Anomaly body geometry", place=result.body)
    method = body_method(result.body) or ""
    dimension = result.dimension
    if result.cells is not None and method in body_figures.BODY_COLOURS:
        image = body_figures.body_figure(
            {
                "depth_to_top_m": dimension.get("depth_to_top_m"),
                "vertical_extent_m": dimension.get("vertical_extent_m"),
            },
            result.cells,
            method=method,
        )
        pixels = np.frombuffer(image.rgb, np.uint8).reshape(image.height, image.width, 3)
        axes = figure.add_axes((0.03, 0.47, 0.94, 0.38))
        axes.imshow(pixels)
        axes.set_axis_off()
    left, right = _geometry_lines(result)
    for x, lines in ((0.04, left), (0.52, right)):
        figure.text(x, 0.45, "\n".join(lines), fontsize=6.3, va="top", family="DejaVu Sans Mono")
    return figure


def _geometry_lines(result: BodyAccount) -> tuple[list[str], list[str]]:
    dimension, geometry, source = result.dimension, result.geometry or {}, result.source
    unit = str(dimension.get("unit") or "")
    size = result.observations.get("size")
    scored_length = None
    if size is not None:
        record = result.evidence[result.evidence["evidence"] == "size"]
        if len(record):
            measure = json.loads(str(record["measure"].iloc[0]) or "{}")
            scored_length = measure.get("length_m")
    axes = geometry.get("axes_m") or [None, None, None]
    percentiles = geometry.get("population_percentiles") or {}

    def cut(text: str, width: int = 70) -> list[str]:
        return textwrap.wrap(text, width, subsequent_indent="  ") or [""]

    left = [
        "Measured on the body's own cells (the run's records)",
        f"  Survey and inversion  {source.get('run', map_sheets.MISSING)}",
        f"                        {source.get('model', map_sheets.MISSING)}",
        f"  Level (threshold)     {_number(dimension.get('level'), 3, unit)}",
        f"  Peak                  {_number(dimension.get('peak'), 3, unit)}",
        f"  Cells                 {int(dimension.get('cells') or 0):,} of "
        f"{_number(dimension.get('cell_m'), 0, 'm')}",
        f"  Volume                {_number(dimension.get('volume_m3'), 0, 'm3')}",
        f"  Depth to top / base   {_number(dimension.get('depth_to_top_m'), 1)} / "
        f"{_number(dimension.get('depth_to_base_m'), 1, 'm below ground')}",
        f"  Vertical extent       {_number(dimension.get('vertical_extent_m'), 1, 'm')}; "
        f"mean thickness {_number(dimension.get('mean_vertical_thickness_m'), 1, 'm')}",
        f"  Plan length x width   {_number(dimension.get('plan_length_m'), 1)} x "
        f"{_number(dimension.get('plan_width_m'), 1, 'm')} (its footprint), long axis "
        f"bearing {_number(dimension.get('long_axis_bearing_deg'), 1, 'deg')}",
        f"  3-D principal spans   {', '.join(_number(value, 1) for value in axes)} m "
        "(its cells' principal axes)",
        f"  Size evidence read    {_number(scored_length, 1, 'm')}"
        + (_length_note(scored_length, dimension.get("plan_length_m"), axes[0])),
    ]
    if percentiles:
        shown = ", ".join(
            f"P{key.removeprefix('p')} {float(value):.3g}"
            for key, value in percentiles.items()
            if value is not None
        )
        left += cut(f"  Model's interpretable cells: {shown} {unit}")
    if result.level_basis:
        left += cut(f"  Level basis: {result.level_basis}")
    right = [
        "Attitude, depth of investigation and variants",
        f"  Shape                 {geometry.get('shape') or map_sheets.MISSING}; plane "
        f"{geometry.get('plane') or map_sheets.MISSING}",
        f"  Strike / dip          {_number(geometry.get('strike_deg'), 0)} / "
        f"{_number(geometry.get('dip_deg'), 0, 'deg')}",
        f"  Plunge / trend        {_number(geometry.get('plunge_deg'), 1)} / "
        f"{_number(geometry.get('trend_deg'), 1, 'deg')}",
        f"  Open at its base      {_share(geometry.get('open_base_share'))} of its columns",
        f"  Inside DOI            {_share(geometry.get('inside_doi_share'))} "
        f"({geometry.get('doi_basis') or map_sheets.MISSING})",
        "  Other DOI measures    "
        + (
            ", ".join(
                f"{key} {_share(value)}" for key, value in geometry["other_doi_shares"].items()
            )
            if geometry.get("other_doi_shares")
            else map_sheets.MISSING
        ),
        f"  Separable at level    "
        f"{str(geometry.get('threshold_extent_status') or NOT_TESTED).replace('_', ' ')}",
        f"  Fit                   {source.get('fit_status') or map_sheets.MISSING}",
        f"  DOI / decision use    {source.get('doi_state') or map_sheets.MISSING} / "
        f"{source.get('decision_use') or map_sheets.MISSING}",
    ]
    if result.geometry_note:
        right += cut("  " + result.geometry_note)
    return left, right


def _length_note(scored, plan, principal) -> str:
    if scored is None:
        return ""
    if principal is not None and abs(float(scored) - float(principal)) <= 0.5:
        return ": the 3-D principal span, not the footprint's plan length"
    if plan is not None and abs(float(scored) - float(plan)) <= 0.5:
        return ": the footprint's plan length"
    return ""


def _context_page(result: BodyAccount, project: str, *, epsg: int, boundary, shade):
    import geopandas as gpd
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    from mining_pipeline.products import color_ramps, sheet_package

    context = result.context
    footprint = context["footprint"]
    reach = footprint.buffer(context["reach_m"])
    area = context.get("area") or {}
    shown = [reach]
    if area.get("geometry") is not None:
        shown.append(area["geometry"])
    west, south, east, north = gpd.GeoSeries(shown).total_bounds
    frame = sheet_package.padded((west, east, south, north), 0.08)
    areas = [(result.area, area["geometry"])] if area.get("geometry") is not None else []
    page = sheet_package.map_page(
        project, "Around the anomaly body", frame, epsg=epsg, place=result.body,
        relief=shade(frame) if shade else None, boundary=boundary, areas=areas,
    )  # fmt: skip
    axes = page.axes
    drawn: dict[str, str] = {}
    for item in context["bodies_in_frame"]:
        colour = color_ramps.deposit_colour(item["leading"], barren=item["barren_first"])
        label = (
            "Body whose run ranks barren ground first"
            if item["barren_first"]
            else f"Body led by {model_name(result, item['leading'])}"
        )
        drawn[label] = colour
        gpd.GeoSeries([item["geometry"]]).plot(
            ax=axes, facecolor=colour, edgecolor=colour, alpha=0.45, lw=0.6, zorder=4
        )
    gpd.GeoSeries([footprint]).plot(
        ax=axes, facecolor="none", edgecolor="#111111", lw=1.8, zorder=6
    )
    gpd.GeoSeries([reach.boundary]).plot(ax=axes, color="#111111", lw=0.8, ls=":", zorder=6)
    key = [
        Line2D([], [], color="#111111", lw=1.8, label="This anomaly body (its footprint)"),
        Line2D([], [], color="#111111", lw=0.8, ls=":",
               label=f"Within {context['reach_m']:.0f} m of it (the geochemistry's reach)"),
        *[Patch(facecolor=colour, alpha=0.45, label=textwrap.fill(label, 44))
          for label, colour in drawn.items()],
    ]  # fmt: skip
    sheet_package.side_column(page, key=key, notes=_context_notes(result))
    return page.figure


def _context_notes(result: BodyAccount) -> list[str]:
    context = result.context
    notes = []
    area = context.get("area")
    if area and area.get("leading"):
        leading = area["leading"]
        top = area["top"]
        notes.append(
            f"The detail area {result.area}, scored as a target of its own from all its ground "
            f"(kept apart from this body): {top['label']} ranked first; leading deposit model "
            f"{leading['label']}, Bayes factor {_bf(leading['bayes_factor_vs_barren'])}."
        )
    near = context["near"]
    if near:
        named = "; ".join(
            f"{item['target'].split(' ', 1)[-1]} ({item['distance_m']:.0f} m, "
            f"{'barren ground first' if item['barren_first'] else model_name(result, item['leading'])})"
            for item in near[:8]
        )
        more = f" and {len(near) - 8} more" if len(near) > 8 else ""
        notes.append(
            f"Other anomaly bodies of the run within {context['reach_m']:.0f} m: {named}{more}."
        )
    else:
        notes.append(f"No other anomaly body of the run lies within {context['reach_m']:.0f} m.")
    for name, item in result.observations.items():
        if (
            item.support is not None
            and item.observed
            and contract.family_of(name)
            in (
                "soils",
                "magnetics",
                "ip",
                "resistivity",
            )
        ):
            notes.append(
                f"{name}: read from {_number(item.support.count, 0)} {item.support.unit}"
                f" (support weight {item.support.weight:.2f})."
            )
    return notes


def _provenance_lines(
    result: BodyAccount, record: Mapping[str, Any], notes: Sequence[str] = ()
) -> list[str]:
    lines = [
        f"Deposit-hypotheses run {record['run_id']}, finished {record.get('finished_at', '')[:19]}",
        f"  code version          {record.get('code_version', map_sheets.MISSING)}",
        f"  workflow code sha256  {record.get('workflow_code_sha256', map_sheets.MISSING)}",
        f"  methodology sha256    {record.get('methodology_contract_sha256', map_sheets.MISSING)}",
        f"  catalogue             version {record.get('catalogue_version')}, sha256 "
        f"{record.get('catalogue_sha256', map_sheets.MISSING)}",
        f"  licence priors        sha256 {record.get('priors_sha256', map_sheets.MISSING)}",
        f"  evidence settings     {record.get('evidence_settings')}",
    ]
    source = record.get("sources", {}).get(result.source.get("run"))
    if source:
        lines += [
            f"Inversion run {source['run_id']}, finished {source.get('finished_at', '')[:19]}",
            f"  code version          {source.get('code_version', map_sheets.MISSING)}",
            f"  workflow code sha256  {source.get('workflow_code_sha256', map_sheets.MISSING)}",
        ]
    lines += [
        "",
        "Every factor, weight and contribution is the run's own, read back from its tables and "
        f"scored again by evidence_contract.score; the largest difference between the summed "
        f"contributions and the recorded log10 Bayes factors is {result.reconciled:.1e}.",
        "",
        "Limitations:",
        "  Every likelihood is a drafted judgement of the catalogue for the owner's review, and "
        "the kinds of evidence are scored as independent given the model, which they are not "
        "quite.",
        "  A relative weight ranks explanations under those likelihoods and the licence's "
        "priors; it is not a chance of discovery.",
        "  The variants' rankings are not tested: the run scored each body at its own level only.",
        "  Trench channels are read with the rock chips and cannot be left out alone.",
        "  A family left out is scored again as if never observed, its dependency group's "
        "shares taken again over what is left; it is not the full score less its "
        "contribution.",
        *(f"  {note}" for note in notes),
    ]
    return [part for line in lines for part in (_wrap(line) if len(line) > LINE else [line])]


def _appendix_lines(result: BodyAccount) -> list[str]:
    lines = []
    for row in result.evidence.to_dict("records"):
        lines.append(f"{row['evidence']}  [{row['status']}]")
        for name in (
            "levels",
            "drawn_as",
            "reason",
            "group",
            "group_share",
            "support_count",
            "support_unit",
            "covered_share",
            "support_weight",
            "support_basis",
            "reliability",
            "reliability_basis",
            "source",
            "weight",
            "measure",
        ):
            value = row.get(name)
            if value is None or (isinstance(value, float) and math.isnan(value)) or value == "":
                continue
            if name == "measure":
                value = "; ".join(_flat(json.loads(str(value))))
            if name == "source":
                value = "; ".join(_run_named(part) for part in str(value).split("; "))
            lines += _wrap(_readable(f"{name}: {value}"), "    ")
        lines.append("")
    return lines


def _readable(text: str) -> str:
    """Text the run recorded, its unbounded ratios and missing numbers in words, as every
    sheet prints them (``sheet_package.check_readable``)."""

    text = re.sub(r"(?<![\w.-])inf(?!\w)", "unbounded", text)
    return re.sub(r"(?<![\w.-])(?:nan|NaN)(?!\w)", map_sheets.MISSING, text)


def _run_named(source: str) -> str:
    """A source the run recorded as a folder, named by the run that holds it (its file name
    where it is in no run), so no page prints a folder of the machine that drew it."""

    from mining_pipeline.core.datasets.package_lineage import run_root

    if "\\" not in source and "/" not in source:
        return source
    root = run_root(Path(source))
    return root.name if root is not None else Path(source).name


def _flat(value, prefix: str = "") -> list[str]:
    """A measure the run recorded as JSON, as ``name value`` parts for reading: nested records
    by their dotted names, numbers to four significant figures, empty and missing parts left
    out."""

    if isinstance(value, dict):
        return [part for key, item in value.items() for part in _flat(item, f"{prefix}{key}.")]
    if isinstance(value, list):
        if all(not isinstance(item, dict | list) for item in value):
            shown = [str(item) for item in value if item is not None]
            return [f"{prefix.rstrip('.')} {', '.join(shown)}"] if shown else []
        return [
            part for index, item in enumerate(value, 1) for part in _flat(item, f"{prefix}{index}.")
        ]
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return []
    if isinstance(value, float):
        value = f"{value:.4g}"
    return [f"{prefix.rstrip('.')} {value}"]


def sheets(
    result: BodyAccount, project: str, *, record, epsg, boundary, shade, populations, notes=()
):
    """The pages of one body's PDF, as ``sheet_package.Sheet``s, in order."""

    from mining_pipeline.products.sheet_package import Sheet

    keys = [key for key in result.ranked if key != result.barren]
    model_columns = [(model_name(result, key)[:28], 1.0, key) for key in keys]
    found: list[Sheet] = []

    def add(name: str, figures) -> None:
        for index, figure in enumerate(figures):
            found.append(Sheet(f"{name}_{index + 1}", lambda figure=figure: figure))

    add("summary", _text_figure(f"Evidence for anomaly body {result.body}",
                                summary_lines(result, project, record["run_id"])))  # fmt: skip
    found.append(Sheet("geometry", lambda: _geometry_page(result, project)))
    add(
        "families",
        _table(
            "Evidence by family",
            [("Family", 2.2, "family"), ("At this body", 1.6, "status"), ("Detail", 4.0, "detail"),
             (f"log10 {model_name(result, result.leading)[:24]} vs barren", 1.4, "vs_barren"),
             (f"log10 vs {model_name(result, result.second)[:24]}", 1.4, "vs_second")],
            family_rows(result, populations),
            subtitle="Each family's summed log10 factor for the leading model, against barren "
            "ground and against the second model; positive favours the leading model.",
        ),
    )  # fmt: skip
    add(
        "matrix",
        _table(
            "Evidence contribution matrix (log10 factor against barren ground)",
            [("Family", 0.9, "family"), ("Evidence", 2.1, "evidence"), ("Status", 0.8, "status"),
             ("Level", 1.1, "levels"), ("Group", 0.8, "group"), ("Support", 0.6, "support"),
             ("Weight", 0.6, "weight"), *model_columns],
            matrix_rows(result),
            subtitle="Each observation's likelihood under each model, raised to its weight (its "
            "support weight times its dependency group's share), over barren ground's; the sums "
            "equal the run's recorded log10 Bayes factors.",
        ),
    )  # fmt: skip
    leading, second = model_name(result, result.leading), model_name(result, result.second)
    add(
        "stances",
        _table(
            "What each observation says",
            [("Evidence", 2.0, "evidence"), ("Shows", 1.2, "shows"), ("Why", 4.2, "reason"),
             (f"{leading[:22]} vs barren", 1.1, "vs_barren"),
             (f"{leading[:22]} vs {second[:22]}", 1.1, "vs_second")],
            [{**row, "vs_barren": f"{row['vs_barren']} ({_bf(row['factor_vs_barren'])})"
              if row["factor_vs_barren"] is not None else row["vs_barren"],
              "vs_second": f"{row['vs_second']} ({_bf(row['factor_vs_second'])})"
              if row["factor_vs_second"] is not None else row["vs_second"]}
             for row in stance_rows(result)],
        ),
    )  # fmt: skip
    add(
        "sensitivity",
        _table(
            "Sensitivity: each family left out, and equal priors",
            [("Case", 1.6, "case"), ("Ranked first", 2.0, "first"), ("Leading model", 2.0, "leading"),
             ("Its factor", 0.8, "factor"), ("Second", 2.0, "second"),
             ("Between them", 0.8, "ratio"), ("Barren rank", 0.7, "barren_rank"),
             ("Leading changes", 0.8, "leading_changes")],
            [{**row, "factor": _bf(row["factor"]), "ratio": _bf(row["ratio"]),
              "leading_changes": "yes" if row["leading_changes"] else "no"}
             for row in result.sensitivity],
            subtitle="Scored again by the run's scorer with each family's observations left "
            "out (dependency groups taken again over what is left) and with every model given "
            "the same prior. Trench channels, read with the rock chips: not tested alone.",
        )
        + _table(
            "Threshold and depth-of-investigation variants",
            [("Variant", 1.8, "variant"), ("Level", 0.8, "level"), ("Drawn", 0.8, "drawn"),
             ("Keeps", 0.7, "kept"), ("Jaccard", 0.7, "jaccard"), ("Top", 0.8, "top"),
             ("Base", 0.8, "base"), ("Volume", 1.1, "volume"), ("Ranking", 2.4, "ranking")],
            variant_rows(result) or [{"variant": "none drawn", "ranking": NOT_TESTED}],
            subtitle="A variant's ranking is tested only where its evidence was evaluated; the "
            "run scored the body at its own level only.",
        ),
    )  # fmt: skip
    found.append(
        Sheet(
            "context",
            lambda: _context_page(result, project, epsg=epsg, boundary=boundary, shade=shade),
        )
    )
    add(
        "discrimination",
        _table(
            f"What would separate {leading} from {second}",
            [("Evidence", 2.0, "evidence"), ("Now", 0.9, "status"), ("Shows", 1.0, "levels"),
             ("Divergence", 0.8, "divergence"), (f"Favours {leading[:20]}", 1.5, "for_first"),
             (f"Favours {second[:20]}", 1.5, "for_second"), ("A hole shows it", 1.6, "hole")],
            _discrimination_rows(result),
            subtitle="By the catalogue's rows (their marginal rows, before any other kind is "
            "given): the Jeffreys divergence between the two models' rows over the levels open "
            "to the body, the weight of evidence one whole observation is expected to give "
            "between them. A judgement of what to read next, not a decision rule.",
        ),
    )  # fmt: skip
    add(
        "provenance",
        _text_figure("Provenance and limitations", _provenance_lines(result, record, notes)),
    )
    add(
        "appendix",
        _text_figure("Appendix: every observation as the run recorded it", _appendix_lines(result)),
    )
    return found


def _discrimination_rows(result: BodyAccount) -> list[dict[str, Any]]:
    from mining_pipeline.core.interpretation.evidence_contract import HOLE_UNSEEN as UNSEEN

    rows = []
    for row in result.discriminating:
        kind = row["evidence"].split(":", 1)[0]
        hole = UNSEEN.get(kind)
        if hole is None:
            hole = "rock chips are not core" if kind == "rock_geochemistry" else "yes"
        rows.append(
            {
                "evidence": row["evidence"],
                "status": row["status"],
                "levels": " or ".join(row["levels"]) if row["levels"] else map_sheets.MISSING,
                "divergence": "unbounded"
                if math.isinf(row["divergence"])
                else f"{row['divergence']:.3f}",
                "for_first": f"{row['for_first']} (x{_bf(row['for_first_ratio'])})",
                "for_second": f"{row['for_second']} (x{_bf(1 / row['for_second_ratio']) if row['for_second_ratio'] else 'unbounded'})",
                "hole": hole,
            }
        )
    return rows


def checked(sheet):
    """``sheet`` drawn, its text refused where it uses the words :data:`FORBIDDEN` holds."""

    from matplotlib.text import Text

    from mining_pipeline.products.sheet_package import Sheet

    def draw():
        figure = sheet.draw()
        text = "\n".join(
            artist.get_text() for artist in figure.findobj(Text) if artist.get_visible()
        )
        check_wording(text, sheet.name)
        return figure

    return Sheet(sheet.name, draw)
