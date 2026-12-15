"""The outputs of ``interpretation.area-ranking``: every area of the licences ranked on one basis.

Written to ``package/`` beside the operation's records, the way every package writes
(``package_outputs``), stem ``<project>_Area_Ranking``:

- ``tables/area_ranking.csv``: every area with its rank (after drilling where its holes add
  evidence) and its rank before drilling, its value before drilling and its uncertainty, its
  value and decision after drilling, its deposit models before and after drilling and what the
  holes changed, the divergence of their weights from the priors, the families of evidence
  observing it, the drill calculation's targets and test, the drilled holes against the null,
  the best hole's value of information per dollar, and what it lacks;
  ``tables/licences.csv``: each licence with the runs read and what it lacks;
  ``tables/area_weights.csv``: each area's models with prior, relative weight, weighted support ratio
  against barren ground and their term of the divergence, and after drilling their weight,
  support ratio, the holes' support ratio and the hole that moved each most;
  ``tables/holes.csv``: each drilled hole placed in an area, against the null;
  ``tables/drilled_update.csv``: each hole's reading that entered an area's weights, with each
  model's log-likelihood of it; ``tables/rank_stability.csv``: how stable each ranked area's
  place is under the drafted likelihoods and priors (``rank_stability``), and
  ``tables/rank_distribution.csv`` its share of draws at each rank;
- ``<stem>.xlsx``: the same tables with a Methods and a Sources sheet;
- ``<stem>.gpkg`` and ``<stem>.qgz``: the areas' outlines in the declared coordinate system,
  styled by the go rule decision and labelled with their rank;
- ``<stem>_Map.png``: one panel per licence in its own coordinate system, each area filled by
  its decision and labelled with its rank, name and decision;
- ``<stem>.html``: a static page of the ranking and of how stable each place is, in English and
  Mongolian, the map and the files, which the site could serve beside the licences' views;
- ``<stem>_Summary.md``, ``<stem>_Facts.json``, ``<stem>_Sources.csv`` and ``<stem>_Index.json``.

The deposit models are presented as the deposit-hypotheses package presents them, by relative
weight and weighted support ratio against barren ground, never as probabilities of discovery. Nothing here
computes a value: the order is ``core.interpretation.area_ranking``'s and the stability
``core.interpretation.rank_stability``'s. Each area's columns are put in words, in English and
Mongolian, by ``area_ranking_words``.
"""

from __future__ import annotations

import html
import io
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.datasets.values import as_float
from mining_pipeline.core.economics.mine_economics import BASE_RATES
from mining_pipeline.core.interpretation.area_ranking import (
    DIVERGENCE_BASIS,
    DRILLED_VALUE_BASIS,
    FAMILY_BASIS,
    NULL_BASIS,
    PRIOR_FLAG_BASIS,
    PRIOR_FLAG_WORDS,
    RANK_BASIS,
    TIE_BASIS,
    TRACE_BASIS,
)
from mining_pipeline.core.interpretation.deposit_maps import FAMILIES
from mining_pipeline.core.interpretation.drilled_update import BASIS as DRILLED_BASIS
from mining_pipeline.core.interpretation.drilled_update import SUPERSEDES
from mining_pipeline.core.interpretation.rank_stability import BASIS as STABILITY_BASIS
from mining_pipeline.core.interpretation.rank_stability import Stability
from mining_pipeline.products import map_sheets, package_outputs, sheet_package
from mining_pipeline.products.area_ranking_words import (
    NOT_RANKED,
    Words,
    _added_words,
    _chance,
    _decision,
    _decision_words,
    _drill_words,
    _drilled_value_words,
    _drilled_words,
    _families_words,
    _fraction,
    _holes_words,
    _lacks_words,
    _millions,
    _moves_words,
    _next_hole_words,
    _on_prior,
    _prior_words,
    _rank_before_words,
    _replaced_words,
    _share,
    _stability_words,
    _text,
)
from mining_pipeline.products.deposit_hypotheses import factor_text
from mining_pipeline.products.deposit_value import HATCHED, decision_colours, decision_style
from mining_pipeline.products.model_names import MODEL_MONGOLIAN
from mining_pipeline.products.site_page import PAGE_STYLE, RANKING, both, page_head

__all__ = [
    "COLUMNS",
    "DRILLED_COLUMNS",
    "FOLDER",
    "QUALIFICATION",
    "STABILITY_COLUMNS",
    "STABILITY_HEADING",
    "write_ranking",
]

FOLDER = package_outputs.FOLDER
QUALIFICATION = (
    "Each area's place is its mean value with the chance of a deposit, read from the licence's "
    "deposit-value run at the base rate its economic inputs decide by: what a deposit of each "
    "type the deposit-hypotheses run ranks there would be worth, each type weighed by its "
    "relative weight under the catalogue's drafted likelihoods and the licence's priors times "
    "its chance of holding a deposit there, from a published deposit density over the area's "
    "ground, and valued by declared economic inputs. Where the licence's holes were checked and "
    "those drilled in an area read evidence the deposit models score, the weights are those "
    "after drilling, the area scored by the same likelihoods with its holes' readings in place "
    "of the surface's readings of the same evidence, and the value before drilling stands "
    "beside it with its own rank. The value and decision at the other base "
    "rate, and the conditional value (what the area would be worth if it held a deposit), stand "
    "beside it with their own ranks. Relative weights, support ratios and P(economic) are "
    "conditional on those likelihoods and priors, and the chance of a deposit rests on other "
    "districts' densities; none is a measured probability of discovery, and nothing here is a "
    "resource. The divergence of an area's weights from its priors says how far its own "
    "surface evidence moved them, not whether they are right."
)
#: The columns of ``area_ranking.csv``, in order; an area's empty columns say what was not read.
#: The value run's columns are its values before drilling; ``drilled_`` columns are after.
COLUMNS = (
    "rank", "licence", "area", "rank_in_licence", "rank_before_drilling", "rank_change",
    "ranked_on", "rank_low", "rank_high", "rank_conditional",
    "top_three_in_licence", "top_three_overall", "leading_model_kept",
    "base_rate", "value_mean_usd", "value_p10_usd", "value_p50_usd", "value_p90_usd",
    "p_deposit", "value_mean_usd_low", "value_mean_usd_high", "p_deposit_low",
    "p_deposit_high", "conditional_value_mean_usd", "p_economic_low", "p_economic_high",
    "weight_not_valued", "decision", "decision_basis", "decision_low", "decision_high",
    "conditional_decision", "drilled_value_mean_usd", "value_change_usd",
    "drilled_value_mean_usd_low", "drilled_value_mean_usd_high",
    "drilled_conditional_value_mean_usd", "drilled_p_economic_low", "drilled_p_economic_high",
    "drilled_weight_not_valued", "drilled_decision", "drilled_decision_basis",
    "drilled_decision_low", "drilled_decision_high", "drilled_conditional_decision",
    "ranked_first", "leading_model", "leading_label",
    "leading_weight", "leading_support_ratio", "barren_weight", "drilled_leading_model",
    "drilled_leading_label", "drilled_leading_weight", "drilled_leading_support_ratio",
    "drilled_barren_weight", "drilled_holes", "drilled_holes_read", "drilled_kinds",
    "drilled_replaced", "drilled_moves", "kl_posterior_prior_nats",
    "kl_ceiling_nats", "kl_share_of_ceiling", "rests_on_prior", "drilled_kl_posterior_prior_nats",
    "drilled_kl_share_of_ceiling", "drilled_rests_on_prior", "prior_flag",
    "families_observed", "families", "drill_run", "persistence_bar",
    "persistence_max", "persistence_lower_max", "belief_cutoff", "attainable_belief",
    "target_attainable", "target_volumes", "target_volume_m3",
    "undecided_volumes", "programme_holes", "target_model_test", "targets_falsified",
    "deposit_types_renewed", "drill_statement", "hole_value_run", "holes_valued", "best_hole",
    "best_hole_class", "best_value_of_information_usd", "best_hole_cost_usd",
    "best_information_per_cost", "holes_drilled", "holes", "historical_holes", "holes_also_in",
    "leading_log_support_ratio_vs_null", "leading_below_null", "leading_falsified_over_licence",
    "holes_favour", "lacks",
)  # fmt: skip
#: The fields of the GeoPackage's ``areas`` layer, beside its label and geometry. Its
#: ``decision`` is the decision of record, after drilling where the rank is, which the layer is
#: styled by; ``decision_before_drilling`` is the value run's.
LAYER_COLUMNS = (
    "rank", "rank_in_licence", "rank_before_drilling", "rank_change", "ranked_on",
    "top_three_in_licence", "top_three_overall", "licence", "area",
    "decision", "decision_before_drilling", "drilled_value_mean_usd", "base_rate", "value_mean_usd",
    "value_p10_usd", "value_p90_usd", "p_deposit", "decision_low", "value_mean_usd_low",
    "decision_high", "value_mean_usd_high", "conditional_decision", "conditional_value_mean_usd",
    "p_economic_low", "p_economic_high", "leading_label", "leading_weight",
    "leading_support_ratio", "barren_weight", "kl_posterior_prior_nats", "kl_ceiling_nats",
    "kl_share_of_ceiling", "prior_flag", "families_observed", "target_volumes",
    "persistence_max", "holes_drilled", "best_information_per_cost", "lacks",
)  # fmt: skip
NOT_RANKED_COLOUR = "#bdbdbd"
#: The flag under a flagged area's label on the map sheet, short so labels keep clear of their
#: neighbours; the sheet's note beside the legend gives it in full.
PRIOR_SHORT = "rests on priors"
RULE_MONGOLIAN = (
    "Орд байх магадлалыг тооцсон өрөмдлөгийн өмнөх үнэ цэнийн дунджаар, эдийн засгийн оролтын "
    "шийдвэр гаргахад ашигладаг ордын нягтшилаар эрэмбэлсэн: ордын таамаглалын ажиллагааны "
    "тухайн талбайд эрэмбэлсэн төрлүүдийн ордын татварын дараах хүлээгдэж буй үнэ цэнэ бөгөөд "
    "төрөл бүрийг харьцангуй жинг нь тэнд орд байх магадлалаар үржүүлж жигнэсэн; тэр магадлалыг "
    "талбайн газарт хэвлэгдсэн ордын нягтшилаас гаргасан. Ордын үнэ цэнийн ажиллагаа өөрийн "
    "зорилтуудыг ийм дарааллаар эрэмбэлдэг бөгөөд үүнийг бүх тусгай зөвшөөрөлд нэгэн зэрэг "
    "хэрэглэсэн. Дундаж нь тэнцүү бол P(ашигтай)-н доод хязгаараар эрэмбэлнэ. Ордын бага ба өндөр "
    "нягтшил тус бүрийн үнэ цэнэ, шийдвэр болон нөхцөлт үнэ цэнэ (талбайд орд байгаа гэж үзвэл) "
    "өөрсдийн эрэмбийн хамт хажууд нь байна. Бусад баганыг үнэ цэнийн хажууд харуулсан бөгөөд "
    "түүнтэй нэг оноо болгон нэгтгээгүй."
)
RULE_ENGLISH = (
    "Ranked by the mean value before drilling with the chance of a deposit, at the deposit "
    "density the economic inputs decide by: the expected after-tax value of a deposit of the "
    "types the deposit-hypotheses run ranks in the area, each type weighed by its relative "
    "weight times its chance of holding a deposit there, from a published deposit density over "
    "the area's ground. The deposit-value run orders its own targets so, and the ranking "
    "carries that order across the licences. Equal means are ordered by the lower bound of "
    "P(economic). The value and decision at the low and the high deposit density and the "
    "conditional value (if the area held a deposit) stand beside it with their own ranks. The "
    "other columns stand beside the value and are not combined with it into a score."
)
DRILLED_ENGLISH = (
    "Where a licence's holes were checked against the deposit models, an area whose holes read "
    "evidence the models score is ranked by its value after drilling instead: the area scored "
    "again by the same likelihoods with what its holes read in place of the surface's reading "
    "of the same evidence (logged rock for the map's, logged magnetite for the magnetic models', "
    "logged sulphides for the IP chargeability, logged alteration for the satellite's, the "
    "core's geochemistry for the soils'), since a hole sees the rock itself, the holes in one "
    "area together counting as one observation of each kind, and valued as the deposit-value "
    "run values it. Its rank before drilling, and how far drilling moved it, stand beside it."
)
DRILLED_MONGOLIAN = (
    "Тусгай зөвшөөрлийн цооногуудыг ордын загвартай тулган шалгасан бол цооног нь загваруудын "
    "үнэлдэг нотолгоог уншсан талбайг өрөмдлөгийн дараах үнэ цэнээр нь эрэмбэлнэ: талбайг ижил "
    "үнэний хувь бүхий функцоор дахин үнэлж, гадаргын ижил нотолгооны уншилтын оронд "
    "цооногуудын уншсан зүйлийг ашигласан (газрын зургийн чулуулгийн оронд бүртгэсэн чулуулаг, "
    "соронзон загварын оронд бүртгэсэн магнетит, IP цэнэглэгдэх чадварын оронд бүртгэсэн "
    "сульфид, хиймэл дагуулын хувиралтын оронд бүртгэсэн хувиралт, хөрсний геохимийн оронд "
    "кернийн геохими), учир нь цооног чулуулгийг өөрийг нь хардаг; нэг талбайн цооногуудыг "
    "нотолгооны төрөл бүрт хамтдаа нэг ажиглалт гэж тооцож, ордын үнэ цэнийн ажиллагааны аргаар "
    "үнэлсэн. Өрөмдлөгийн өмнөх эрэмбэ болон өрөмдлөг түүнийг хэр хөдөлгөсөн нь хажууд нь байна."
)
#: The two base rates on the page, in Mongolian.
RATE_MONGOLIAN = {"low": "бага", "high": "өндөр"}
DIVERGENCE_ENGLISH = (
    "KL(posterior || prior) is how far the area's own evidence moved its deposit-model weights "
    "from the licence's priors, in nats: 0 where nothing moved them, at most the ceiling shown "
    "beside it. An area near 0 is ranked on its priors: the data have not yet spoken there. It "
    "says where the data have spoken, not whether they are right."
)
DIVERGENCE_MONGOLIAN = (
    "KL(апостериори || априори) нь талбайн өөрийн нотолгоо ордын загваруудын жинг тусгай "
    "зөвшөөрлийн априори магадлалаас хэр хол хөдөлгөснийг натаар хэмжинэ: юу ч хөдөлгөөгүй бол "
    "0, хамгийн ихдээ хажууд нь харуулсан дээд хязгаар. 0-д ойр талбайг априори магадлалаар нь "
    "эрэмбэлсэн гэсэн үг: тэнд өгөгдөл хараахан юм хэлээгүй байна. Энэ нь өгөгдөл хаана юм "
    "хэлснийг заадаг болохоос зөв эсэхийг заадаггүй."
)
QUALIFICATION_ENGLISH = (
    "The chance of a deposit rests on published deposit densities of other districts, a low and "
    "a high one for each type; values, relative weights and P(economic) rest on drafted "
    "likelihoods, the licences' priors and declared economic inputs. None is a measured "
    "probability of discovery, and nothing here is a resource."
)
QUALIFICATION_MONGOLIAN = (
    "Орд байх магадлал нь бусад дүүргийн хэвлэгдсэн ордын нягтшилд (төрөл бүрд бага ба өндөр "
    "нэг нэг нягтшил) тулгуурласан; үнэ цэнэ, харьцангуй жин, P(ашигтай) нь төсөл үнэний хувь "
    "бүхий функц, тусгай зөвшөөрлүүдийн априори магадлал, тунхагласан эдийн засгийн оролтод "
    "тулгуурласан. Эдгээрийн аль нь ч хэмжсэн илрүүлэлтийн магадлал биш бөгөөд энд нөөц гэж "
    "тооцох зүйл алга."
)
#: The rank stability's table (``rank_stability.csv``), in order: each ranked area with its
#: place, and at each base rate the spread of its rank, its shares of draws in the top three of
#: its licence and of all areas and the spread of its value; its leading deposit model with the
#: share of draws in which it stays the leading one and the spread of its support ratio; and the
#: same in words.
STABILITY_COLUMNS = (
    "licence", "area", "rank", "rank_in_licence", "base_rate", "draws",
    *(
        f"{name}_{rate}"
        for rate in BASE_RATES
        for name in (
            "rank_p05", "rank_p50", "rank_p95", "top_three_in_licence", "top_three_overall",
            "value_mean_usd_p05", "value_mean_usd_p50", "value_mean_usd_p95",
        )
    ),
    "leading_model", "leading_label", "leading_model_kept", "leading_support_ratio_p05",
    "leading_support_ratio_p50", "leading_support_ratio_p95", "in_words",
)  # fmt: skip
STABILITY_HEADING = ("How stable is each place?", "Байр бүр хэр тогтвортой вэ?")
#: The columns of ``area_weights.csv``: each area's models before drilling, and after drilling
#: where its holes add a reading, with the holes' support ratio and the hole that moved each most.
WEIGHT_COLUMNS = (
    "licence", "area", "model", "label", "prior", "relative_weight", "support_ratio_vs_barren",
    "kl_term_nats", "drilled_relative_weight", "drilled_support_ratio_vs_barren",
    "holes_support_ratio_vs_barren", "weight_change", "hole_moving_most",
    "hole_moving_most_support_ratio",
)  # fmt: skip
#: The columns of ``drilled_update.csv``: each hole's reading that entered an area's weights
#: (the kinds it showed, the surface's reading of the same unit the holes replace and its share
#: of the area's kind weight), with each model's log-likelihood of it and its log weighted support ratio
#: against barren ground, whose sum over an area's readings is the holes' log support ratio.
DRILLED_COLUMNS = (
    "licence", "area", "hole_id", "campaign", "evidence", "replaces_surface", "share", "model",
    "label", "log_likelihood", "log_support_ratio_vs_barren",
)  # fmt: skip
#: The rank stability on the page, in English and Mongolian, given the number of draws, the two
#: concentrations and the standard error.
STABILITY_ENGLISH = (
    "The catalogue's likelihood rows and the licences' priors are drafted judgement. Every row "
    "and every prior was drawn again {draws:,} times around its drafted value (a Dirichlet "
    "distribution of concentration {rows:g} for the rows and {priors:g} for the priors, as if "
    "each had been counted over that many cases: judgement for the owner's review), barren "
    "ground keeping at least its minimum prior. In each draw every area was scored and valued "
    "again as its deposit-hypotheses and deposit-value runs score it, an area ranked after "
    "drilling updated by its holes under the same drawn rows, and the areas were ranked "
    "again. Each share below is a share of those draws, within {error:g} of its limit (one "
    "standard error). An area in the top three in nearly every draw keeps its place whatever "
    "the drafted numbers; one that is there in about half of them owes its place to them. The "
    "levels the evidence shows, the cut values that read them, the deposit densities and the "
    "economic inputs were not varied."
)
STABILITY_MONGOLIAN = (
    "Каталогийн төсөл үнэний хувь бүхий функцын мөрүүд болон тусгай зөвшөөрлүүдийн априори "
    "магадлалууд нь шинжээчийн үнэлгээгээр төсөөлсөн тоонууд. Мөр бүр болон априори магадлал "
    "бүрийг төсөөлсөн утгынх нь орчимд {draws:,} удаа дахин санамсаргүй түүвэрлэсэн (мөрүүдэд "
    "{rows:g}, априори магадлалд {priors:g} концентрацитай Дирихлегийн тархалт, тус бүрийг тэр "
    "тооны тохиолдлоор тоолсон мэт: эзэмшигчийн хянах шинжээчийн үнэлгээ), хүдэржилтгүй чулуулаг "
    "доод хязгаар априори магадлалаа хадгалсан. Түүвэр бүрт талбай бүрийг ордын таамаглалын болон "
    "ордын үнэ цэнийн ажиллагаанууд үнэлдэг яг адил аргаар дахин үнэлж, өрөмдлөгийн дараах үнэ "
    "цэнээр эрэмбэлсэн талбайг ижил түүвэрлэсэн мөрүүдээр цооногуудаар нь шинэчилж, "
    "талбайнуудыг дахин эрэмбэлсэн. Доорх хувь бүр нь эдгээр түүврийн хувь бөгөөд стандарт алдаа нь {error:g}-аас "
    "ихгүй. Бараг бүх түүвэрт эхний гуравт орсон талбай төсөөлсөн тооноос үл хамааран байраа "
    "хадгална; тэдгээрийн ойролцоогоор талд нь орсон талбай байраа эдгээр тооны ачаар эзэлдэг. "
    "Нотолгооны түвшин, тэдгээрийг уншдаг босго утгууд, ордын нягтшил болон эдийн засгийн "
    "оролтыг өөрчлөөгүй."
)


def _colours() -> dict[str, str]:
    return {**decision_colours(), NOT_RANKED: NOT_RANKED_COLOUR}


def _label(row: Mapping[str, Any]) -> str:
    rank = row.get("rank")
    if rank is None or not math.isfinite(as_float(rank)):
        return f"{row['area']} ({NOT_RANKED})"
    return f"{int(rank)}. {row['area']}"


def _stability_rows(
    stability: Stability | None, rows: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Each ranked area's rank stability (``STABILITY_COLUMNS``), in the ranking's order."""

    if stability is None:
        return []
    held = {(item["licence"], item["area"]): item for item in stability.areas}
    found = []
    for row in rows:
        summary = held.get((row["licence"], row["area"]))
        if summary is None:
            continue
        found.append(
            {
                **summary,
                "rank": row.get("rank"),
                "rank_in_licence": row.get("rank_in_licence"),
                "base_rate": stability.record["base_rate"],
                # The draws keep the leading model of record, after drilling where the rank is.
                "leading_label": _text(row.get("drilled_leading_label"))
                or row.get("leading_label"),
                "in_words": _stability_words(summary)[0],
            }
        )
    return found


def _stability_settings(stability: Stability) -> str:
    record = stability.record
    return (
        f"{record['draws']:,} draws at seed {record['seed']}; Dirichlet concentration "
        f"{record['likelihood_concentration']:g} for the likelihood rows and "
        f"{record['prior_concentration']:g} for the priors (judgement for the owner's review, "
        "the processing standard's interpretation.area-ranking stability); every share within a "
        f"standard error of {record['maximum_standard_error']:g} (the largest "
        f"{record['largest_standard_error']:.4f})."
    )


# ---- tables and layers ------------------------------------------------------------------------
def _frame(rows: Sequence[Mapping[str, Any]], columns: Sequence[str]) -> pd.DataFrame:
    return pd.DataFrame([dict(row) for row in rows], columns=list(columns))


def _methods(
    epsg: int, prior_flag_share: float, stability: Stability | None, kind_weight: float
) -> pd.DataFrame:
    statements = [
        ("Rule", RANK_BASIS),
        ("Ties", TIE_BASIS),
        (
            "Weights after drilling",
            f"{DRILLED_BASIS} The kind weight is {kind_weight:g} (the processing standard's "
            "drilled_kind_weight, judgement for the owner's review). An area is ranked after "
            "drilling (ranked_on) where its licence's deposit check placed a hole in it that "
            "reads a kind the deposit models score; drilled_replaced names each surface reading "
            "its holes replace and by what, drilled_update.csv gives each hole's reading with "
            "each model's log-likelihood of it, and area_weights.csv each model's weight after "
            "drilling, the holes' support ratio and the hole that moved it most. Each unit a "
            "hole reads replaces the surface's reading of the same unit: "
            + "; ".join(f"{unit}, {why}" for unit, why in SUPERSEDES.items())
            + ". The surface's resistivity and rock chips are never replaced: no hole reads "
            "them.",
        ),
        ("Value after drilling", DRILLED_VALUE_BASIS),
        (
            "Rests mostly on prior assumptions",
            f"{PRIOR_FLAG_BASIS} The share is {prior_flag_share:g}: an area is flagged "
            f'"{PRIOR_FLAG_WORDS}" where its divergence is below {prior_flag_share:g} of its '
            "ceiling (kl_share_of_ceiling, rests_on_prior). Where an area is ranked on its "
            "weights after drilling, the flag is read from those weights' own divergence "
            "(drilled_kl_share_of_ceiling, drilled_rests_on_prior) and the surface's stands "
            "beside it, named as the surface's.",
        ),
        (
            "Value before drilling",
            "Each area's mean, P10, P50 and P90 value with the chance of a deposit and its go "
            "rule decision at the base rate its economic inputs decide by (base_rate), its mean "
            "value, chance of a deposit and decision at the low and the high base rate, its "
            "conditional mean value and decision (if it held a deposit), its P(economic) bounds "
            "over the relative weights and the share of its weight on types no grade-tonnage "
            "model values, as the licence's deposit-value run wrote them (area_values.csv).",
        ),
        (
            "Deposit models",
            "The deposit model ranked first (barren ground among them) and the leading deposit "
            "model, the one of greatest relative weight other than barren ground, with its "
            "relative weight and weighted support ratio against barren ground, and barren ground's "
            "relative weight, as the licence's deposit-hypotheses run wrote them "
            "(area_rankings.csv).",
        ),
        ("Divergence", DIVERGENCE_BASIS),
        ("Families of evidence", FAMILY_BASIS),
        (
            "Drill calculation",
            "The drill calculation whose deposit-type link (targets.deposit_types) aims at the "
            "area or at a body in it: the persistence bar, the area's most persistent cell and "
            "the lower end of its interval, whether its declared sources can reach the belief "
            "cutoff at all (the most belief all of them together can give a cell, "
            "05_targets/Target_Summary.json target_attainability), the target volumes it "
            "decided and their volume, the undecided volumes, the programme's holes, the target "
            "model's test against the null "
            "(07_holdout/Target_Model_Test.json) and whether its deposit types were renewed, as "
            "core.drilling.no_hole reads them for the drill package.",
        ),
        ("Holes in an area", TRACE_BASIS),
        ("Drilled holes", NULL_BASIS),
        (
            "Next hole",
            "The best-ranked hole of the drill calculation's hole-value run (ranked by class, "
            "then by the value of its information less its cost), with its class and the value "
            "of its information per dollar of its cost; the values of holes into one target are "
            "alternatives, not a sum.",
        ),
        (
            "One basis",
            "Every deposit-hypotheses run read was scored with the same catalogue version, every "
            "deposit-value run valued with the same economic inputs, and every drill "
            "calculation, deposit check and hole valuation made on the licence's ranked "
            "deposit-hypotheses and deposit-value runs; otherwise the run is refused.",
        ),
        (
            "Not ranked",
            "An area whose licence has no deposit-value run, or no deposit-hypotheses run, or "
            "that its run did not score, is listed after the ranked areas with what it lacks.",
        ),
        (
            "Map",
            f"The GeoPackage and QGIS project are in EPSG:{epsg}; the map sheet draws each "
            "licence in its own coordinate system, at one scale east and north. Areas are filled "
            "in the deposit-value package's decision colours, a no-go area also hatched on the "
            "map sheet, and every area is labelled with its decision on the sheet and in the "
            "QGIS project, so the decision is never read from colour alone; the colours are "
            "Okabe and Ito's colour-universal-design blue, orange and vermillion, which readers "
            "with protan or deutan colour vision tell apart.",
        ),
        ("Qualification", QUALIFICATION),
    ]
    if stability is not None and stability.areas:
        statements.insert(
            2, ("Rank stability", f"{STABILITY_BASIS} {_stability_settings(stability)}")
        )
    return pd.DataFrame(statements, columns=["item", "statement"])


def _sources(runs) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "run": run.run_id,
                "workflow": run.workflow,
                "finished": run.finished_at[:10],
                "folder": run.folder,
            }
            for run in runs
        ],
        columns=["run", "workflow", "finished", "folder"],
    )


def _layer(rows, outlines, epsg: int):
    import geopandas as gpd

    found = {(str(row["licence"]), str(row["area"])): row for row in rows}
    frames = []
    for licence, area, geometry, own in outlines:
        row = found[licence, area]
        # The label names the decision as well as the rank, so it is never read from colour alone.
        label = f"{_label(row)} ({_decision(row)})"
        fields = {
            **{column: row.get(column) for column in LAYER_COLUMNS},
            "decision": _decision(row),
            "decision_before_drilling": row.get("decision"),
        }
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            [{"label": label, **fields}],
            geometry=[geometry],
            crs=f"EPSG:{own}",
        )
        frames.append(frame.to_crs(epsg=epsg))
    if not frames:
        return gpd.GeoDataFrame(geometry=[], crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
    layer = pd.concat(frames, ignore_index=True)
    words = (
        "label", "licence", "area", "decision", "decision_before_drilling", "ranked_on",
        "base_rate", "decision_low", "decision_high", "conditional_decision", "leading_label",
        "prior_flag", "lacks",
    )  # fmt: skip
    for column in LAYER_COLUMNS:
        if column in words:
            layer[column] = layer[column].fillna("").astype(str)
        else:
            layer[column] = pd.to_numeric(layer[column], errors="coerce")
    layer["decision"] = layer["decision"].replace("", NOT_RANKED)
    return gpd.GeoDataFrame(layer, geometry="geometry", crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]


def _style() -> str:
    return decision_style(_colours(), width_mm=0.5)


# ---- the map sheet ----------------------------------------------------------------------------
def _parts(geometry):
    from shapely.geometry import MultiPolygon, Polygon

    if isinstance(geometry, Polygon):
        return [geometry]
    if isinstance(geometry, MultiPolygon):
        return list(geometry.geoms)
    return []


def _map_sheet(project: str, rows, outlines) -> bytes:
    from matplotlib.patches import Patch
    from shapely.ops import unary_union

    figure = map_sheets.new_sheet()
    map_sheets.titles(
        figure,
        project,
        "Areas ranked by mean value with the chance of a deposit, after drilling where checked "
        "holes add evidence",
    )
    colours = _colours()
    found = {(str(row["licence"]), str(row["area"])): row for row in rows}
    licences = list(dict.fromkeys(licence for licence, *_rest in outlines))
    left, bottom, width, height, gap = 0.05, 0.12, 0.78, 0.70, 0.05
    columns = max(1, min(len(licences), 3))
    rows_of_panels = max(1, math.ceil(len(licences) / columns))
    panel_width = (width - gap * (columns - 1)) / columns
    panel_height = (height - gap * (rows_of_panels - 1)) / rows_of_panels
    for index, licence in enumerate(licences):
        column, line = index % columns, index // columns
        rect = (
            left + column * (panel_width + gap),
            bottom + (rows_of_panels - 1 - line) * (panel_height + gap),
            panel_width,
            panel_height,
        )
        own = [(area, geometry, epsg) for name, area, geometry, epsg in outlines if name == licence]
        epsg = own[0][2]
        bounds = unary_union([geometry for _area, geometry, _epsg in own]).bounds
        frame = sheet_package.to_panel(
            sheet_package.padded((bounds[0], bounds[2], bounds[1], bounds[3]), 0.08), rect
        )
        axes = map_sheets.base_map(figure, rect, frame, epsg=epsg)
        axes.set_title(licence, loc="left", fontsize=10, fontweight="bold")
        for area, geometry, _epsg in own:
            row = found[licence, area]
            decision = _decision(row)
            colour = colours[decision]
            for part in _parts(geometry):
                xs, ys = part.exterior.xy
                axes.fill(
                    xs,
                    ys,
                    facecolor=colour,
                    alpha=0.45,
                    edgecolor=colour,
                    linewidth=1.5,
                    hatch="////" if decision == HATCHED else None,
                    zorder=3,
                )
            # Above the area rather than on it, so a small area's fill stays in sight.
            west, _south, east, north = geometry.bounds
            axes.text(
                (west + east) / 2,
                north + 0.01 * (frame[3] - frame[2]),
                f"{_label(row)}\n{decision}" + (f"\n{PRIOR_SHORT}" if _on_prior(row) else ""),
                ha="center",
                va="bottom",
                fontsize=7.5,
                color="#111111",
                zorder=6,
                bbox={"boxstyle": "round,pad=0.2", "facecolor": "white", "edgecolor": "none",
                      "alpha": 0.8},
            )  # fmt: skip
    if not licences:
        figure.text(0.5, 0.5, "No ranked area has an outline.", ha="center", fontsize=11)
    handles = [
        Patch(
            facecolor=colour,
            edgecolor=colour,
            alpha=0.45,
            hatch="////" if decision == HATCHED else None,
            label=decision,
        )
        for decision, colour in colours.items()
    ]
    figure.legend(
        handles=handles,
        title="Go rule decision",
        loc="upper left",
        bbox_to_anchor=(0.86, 0.82),
        fontsize=8,
        title_fontsize=8.5,
        frameon=False,
    )
    map_sheets.wrapped(
        figure,
        [
            f'"{PRIOR_SHORT}": the area {PRIOR_FLAG_WORDS}. Its deposit-model weights are '
            "still mostly the licence's priors, so its place is mostly what they give it."
        ],
        x=0.86,
        y=0.62,
        width=27,
        bottom=0.42,
        size=7,
    )
    map_sheets.north_arrow(figure, x=0.92, y=0.28)
    map_sheets.footer(
        figure,
        "Rank 1: the highest mean value with the chance of a deposit (base rate of record), "
        "after drilling where a checked hole adds evidence; published densities and drafted "
        "likelihoods, not a probability of discovery.",
    )
    buffer = io.BytesIO()
    figure.savefig(buffer, format="png", dpi=map_sheets.SHEET_DPI)
    return buffer.getvalue()


# ---- the page ---------------------------------------------------------------------------------
def _named(name: str, translations: Mapping[str, str]) -> str:
    mongolian = translations.get(name) or MODEL_MONGOLIAN.get(name)
    return both(name, mongolian) if mongolian else html.escape(name)


def _both_words(words: Words) -> str:
    english, mongolian = words
    if not english:
        return "-"
    return both(english, mongolian) if mongolian != english else html.escape(english)


def _stability_section(stability: Stability | None, rows, mongolian: Mapping[str, str]) -> str:
    """The page's table of how stable each ranked area's place is, with how it was found, in
    English and Mongolian; nothing where no area was ranked."""

    found = _stability_rows(stability, rows)
    if stability is None or not found:
        return ""
    record = stability.record
    settings = {
        "draws": record["draws"],
        "rows": record["likelihood_concentration"],
        "priors": record["prior_concentration"],
        "error": record["maximum_standard_error"],
    }
    low, high = (RATE_MONGOLIAN[rate] for rate in BASE_RATES)
    headers = [
        both("Rank", "Эрэмбэ"),
        both("Licence", "Тусгай зөвшөөрөл"),
        both("Area", "Талбай"),
        both("In its licence's top three, share of draws: low / high deposit density", f"Тусгай зөвшөөрлийнхөө эхний гуравт орсон түүврийн хувь: ордын {low} / {high} нягтшил"),
        both("In the top three of all areas, share of draws: low / high deposit density", f"Бүх талбайн эхний гуравт орсон түүврийн хувь: ордын {low} / {high} нягтшил"),
        both("Rank, 5th-95th percentile (median): low / high deposit density", f"Эрэмбэ, 5-95-р перцентиль (медиан): ордын {low} / {high} нягтшил"),
        both("Leading deposit model (share of draws it stays the leading one)", "Тэргүүлэх ордын загвар (тэргүүлсээр байгаа түүврийн хувь)"),
        both("Its support ratio, 5th-95th percentile (median)", "Түүний дэмжлэгийн харьцаа, 5-95-р перцентиль (медиан)"),
        both("Mean value with the chance of a deposit, 5th-95th percentile (USD M): low / high deposit density", f"Орд байх магадлалыг тооцсон дундаж үнэ цэнэ, 5-95-р перцентиль (сая ам.доллар): ордын {low} / {high} нягтшил"),
        both("In words", "Үгээр"),
    ]  # fmt: skip

    def spread(item, name: str, show) -> str:
        return " / ".join(
            f"{show(item.get(f'{name}_p05_{rate}'))}-{show(item.get(f'{name}_p95_{rate}'))} "
            f"({show(item.get(f'{name}_p50_{rate}'))})"
            for rate in BASE_RATES
        )

    def rank_text(value) -> str:
        number = as_float(value)
        return str(int(number)) if math.isfinite(number) else "-"

    body = []
    for item in found:
        leading = _text(item.get("leading_label"))
        factors = " ".join(
            (
                f"{factor_text(as_float(item.get('leading_support_ratio_p05')))}-"
                f"{factor_text(as_float(item.get('leading_support_ratio_p95')))}",
                f"({factor_text(as_float(item.get('leading_support_ratio_p50')))})",
            )
        )
        cells = [
            rank_text(item.get("rank")),
            _named(str(item["licence"]), mongolian),
            _named(str(item["area"]), mongolian),
            " / ".join(_share(item.get(f"top_three_in_licence_{rate}")) for rate in BASE_RATES),
            " / ".join(_share(item.get(f"top_three_overall_{rate}")) for rate in BASE_RATES),
            spread(item, "rank", rank_text),
            f"{_named(leading, mongolian)} ({_share(item.get('leading_model_kept'))})"
            if leading
            else "-",
            factors if leading else "-",
            spread(item, "value_mean_usd", _millions),
            _both_words(_stability_words(item)),
        ]
        body.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    return (
        f"<h2>{both(*STABILITY_HEADING)}</h2>\n"
        f"<p>{both(STABILITY_ENGLISH.format(**settings), STABILITY_MONGOLIAN.format(**settings))}"
        "</p>\n<table><thead><tr>"
        + "".join(f"<th>{header}</th>" for header in headers)
        + "</tr></thead>\n<tbody>\n"
        + "\n".join(body)
        + "\n</tbody></table>\n"
    )


def _by_area(weights: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str], list]:
    found: dict[tuple[str, str], list] = {}
    for item in weights:
        found.setdefault((str(item["licence"]), str(item["area"])), []).append(item)
    return found


def _page(
    project, stem, rows, licences, translations, status, files, stability=None, weights=()
) -> str:
    mongolian = translations.get("mn", {})
    provisional = status.upper().startswith("PROVISIONAL")
    models = _by_area(weights)
    headers = [
        both("Rank", "Эрэмбэ"),
        both("Rank before drilling (places drilling moved it up)", "Өрөмдлөгийн өмнөх эрэмбэ (өрөмдлөгөөр дээшилсэн байр)"),
        both("Licence", "Тусгай зөвшөөрөл"),
        both("Area", "Талбай"),
        both("Mean value with the chance of a deposit before drilling (USD M), low / high deposit density", "Орд байх магадлалыг тооцсон өрөмдлөгийн өмнөх дундаж үнэ цэнэ (сая ам.доллар), ордын бага / өндөр нягтшил"),
        both("Decision before drilling, low / high deposit density", "Өрөмдлөгийн өмнөх шийдвэр, ордын бага / өндөр нягтшил"),
        both("Mean value after drilling (USD M; decision), low / high deposit density", "Өрөмдлөгийн дараах дундаж үнэ цэнэ (сая ам.доллар; шийдвэр), ордын бага / өндөр нягтшил"),
        both("What the drilled holes changed", "Өрөмдсөн цооногуудын өөрчилсөн зүйл"),
        both("Chance of a deposit, low-high", "Орд байх магадлал, бага-өндөр"),
        both("Mean value if the area held a deposit, before drilling (USD M; decision)", "Талбайд орд байгаа нөхцөлд өрөмдлөгийн өмнөх дундаж үнэ цэнэ (сая ам.доллар; шийдвэр)"),
        both("P(economic) before drilling", "Өрөмдлөгийн өмнөх P(ашигтай)"),
        both("Leading deposit model before drilling (weight, support ratio)", "Өрөмдлөгийн өмнөх тэргүүлэх ордын загвар (жин, дэмжлэгийн харьцаа)"),
        both("Barren ground's relative weight before drilling", "Хүдэржилтгүй чулуулгийн өрөмдлөгийн өмнөх харьцангуй жин"),
        both("KL(posterior || prior), nats (ceiling)", "KL(апостериори || априори), нат (дээд хязгаар)"),
        both("Data or prior assumptions?", "Өгөгдөл үү, априори таамаглал уу?"),
        both("Families of evidence", "Нотолгооны бүлгүүд"),
        both("Drill calculation", "Өрөмдлөгийн тооцоо"),
        both("Drilled holes", "Өрөмдсөн цооног"),
        both("Next hole", "Дараагийн цооног"),
        both("Lacks", "Дутуу"),
    ]  # fmt: skip
    body = []
    for row in rows:
        rank = row.get("rank")
        leading = _text(row.get("leading_label"))
        own = models.get((str(row["licence"]), str(row["area"])), [])
        cells = [
            str(int(rank)) if rank is not None and math.isfinite(as_float(rank)) else "-",
            _rank_before_words(row),
            _named(str(row["licence"]), mongolian),
            _named(str(row["area"]), mongolian),
            f"{_millions(row.get('value_mean_usd_low'))} / {_millions(row.get('value_mean_usd_high'))}",
            " / ".join(_decision_words(row, f"decision_{rate}") for rate in ("low", "high")),
            _drilled_value_words(row),
            _both_words(_drilled_words(row, own)),
            f"{_chance(row.get('p_deposit_low'))}-{_chance(row.get('p_deposit_high'))}",
            f"{_millions(row.get('conditional_value_mean_usd'))} "
            f"({_decision_words(row, 'conditional_decision')})",
            f"{_fraction(row.get('p_economic_low'))}-{_fraction(row.get('p_economic_high'))}",
            (
                f"{_named(leading, mongolian)} ({_fraction(row.get('leading_weight'))}, "
                f"{factor_text(as_float(row.get('leading_support_ratio')))})"
                if leading
                else "-"
            ),
            _fraction(row.get("barren_weight")),
            f"{_fraction(row.get('kl_posterior_prior_nats'), 3)} "
            f"({_fraction(row.get('kl_ceiling_nats'))})",
            _both_words(_prior_words(row)),
            _both_words(_families_words(row)),
            _both_words(_drill_words(row)),
            _both_words(_holes_words(row)),
            _both_words(_next_hole_words(row)),
            _both_words(_lacks_words(_text(row.get("lacks")))),
        ]
        body.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    licence_rows = "\n".join(
        "<tr>"
        + "".join(
            f"<td>{cell}</td>"
            for cell in (
                _named(str(item["licence"]), mongolian),
                "<br>".join(
                    html.escape(str(item[key]))
                    for key in (
                        "hypotheses_run",
                        "value_run",
                        "check_run",
                        "drill_runs",
                        "hole_value_runs",
                    )
                    if _text(item.get(key))
                ),
                _both_words(_lacks_words(_text(item.get("lacks")))),
            )
        )
        + "</tr>"
        for item in licences
    )
    links = " · ".join(
        f'<a href="{html.escape(quote(name))}">{both(english, mongolian_word)}</a>'
        for name, english, mongolian_word in files
    )
    title = mongolian.get(project) or "Тусгай зөвшөөрөл ба талбайн эрэмбэ"
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(project)}</title>\n"
        + page_head(RANKING, {"en": project, "mn": title})
        + f"<style>{PAGE_STYLE}td{{font-size:13px}}img{{max-width:100%;margin-top:12px}}</style>"
        "</head>\n"
        f"<body><h1>{html.escape(project)}</h1>\n"
        f'<p class="mn" lang="mn">{html.escape(title)}</p>\n'
        + (
            "<p>"
            + both(
                "Provisional: the economic inputs await the owner's confirmation.",
                "Түр: эдийн засгийн оролтууд эзэмшигчийн баталгаажуулалтыг хүлээж байна.",
            )
            + "</p>\n"
            if provisional
            else ""
        )
        + f"<p>{both(RULE_ENGLISH, RULE_MONGOLIAN)}</p>\n"
        f"<p>{both(DRILLED_ENGLISH, DRILLED_MONGOLIAN)}</p>\n"
        f"<p>{both(DIVERGENCE_ENGLISH, DIVERGENCE_MONGOLIAN)}</p>\n"
        f"<p>{both(QUALIFICATION_ENGLISH, QUALIFICATION_MONGOLIAN)}</p>\n"
        f"<p>{links}</p>\n"
        f'<img src="{html.escape(quote(stem))}_Map.png" alt="{html.escape(project)}">\n'
        "<table><thead><tr>"
        + "".join(f"<th>{header}</th>" for header in headers)
        + "</tr></thead>\n<tbody>\n"
        + "\n".join(body)
        + "\n</tbody></table>\n"
        + _stability_section(stability, rows, mongolian)
        + f"<h2>{both('Licences and the runs read', 'Тусгай зөвшөөрлүүд ба уншсан ажиллагаанууд')}</h2>\n"
        "<table><thead><tr>"
        f"<th>{both('Licence', 'Тусгай зөвшөөрөл')}</th>"
        f"<th>{both('Runs read', 'Уншсан ажиллагаанууд')}</th>"
        f"<th>{both('Lacks', 'Дутуу')}</th></tr></thead>\n<tbody>\n"
        + licence_rows
        + "\n</tbody></table></body></html>\n"
    )  # fmt: skip


# ---- the summary ------------------------------------------------------------------------------
def _drilled_summary(rows, weights) -> list[str]:
    """The summary's section on what the holes drilled in each area changed: the rule, and per
    area its ranks before and after, its value and decision before and after, the kinds its
    holes added and the weights they moved."""

    models = _by_area(weights)
    lines = ["", "## Weights and value after drilling", "", DRILLED_BASIS, "", DRILLED_VALUE_BASIS]
    lines += [""]
    drilled = [row for row in rows if _text(row.get("ranked_on"))]
    if not drilled:
        return [*lines, "No ranked licence has a deposit check."]
    for row in drilled:
        head = f"- {row['licence']}, {row['area']}: {_text(row.get('ranked_on'))}"
        if math.isfinite(as_float(row.get("drilled_value_mean_usd"))):
            head += (
                f"; rank {_text(row.get('rank_before_drilling'))} before drilling, "
                f"{_text(row.get('rank'))} after; mean value USD "
                f"{_millions(row.get('value_mean_usd'))} M ({_text(row.get('decision'))}) before, "
                f"{_millions(row.get('drilled_value_mean_usd'))} M "
                f"({_text(row.get('drilled_decision'))}) after. "
                + _drilled_words(row, models.get((str(row["licence"]), str(row["area"])), []))[0]
            )
        else:
            head += "."
        lines.append(head)
    return lines


def _summary(project, status, rows, licences, stability=None, weights=()) -> str:
    lines = [f"# {project}", "", status, "", QUALIFICATION, "", RANK_BASIS, "", TIE_BASIS, ""]
    lines += [
        "| Rank (low, high, conditional) | Rank before drilling (moved up) | Licence | Area | "
        "Mean before drilling, low / high (USD M) | Decision before drilling, low / high | "
        "Mean after drilling, low / high (USD M; decision) | Chance of a deposit, low-high | "
        "Mean if it held a deposit (USD M; decision) | P(economic) | Leading deposit model "
        "(weight, support ratio) | Barren weight | KL nats (ceiling) | Data or prior "
        "assumptions | Families | Drill calculation | Drilled holes | Next hole | Lacks |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        rank = row.get("rank")
        leading = _text(row.get("leading_label"))
        lines.append(
            "| "
            + " | ".join(
                (
                    (
                        f"{int(rank)} ("
                        + ", ".join(
                            _text(row.get(name)) or "-"
                            for name in ("rank_low", "rank_high", "rank_conditional")
                        )
                        + ")"
                    )
                    if rank is not None and math.isfinite(as_float(rank))
                    else "-",
                    _rank_before_words(row),
                    str(row["licence"]),
                    str(row["area"]),
                    f"{_millions(row.get('value_mean_usd_low'))} / "
                    f"{_millions(row.get('value_mean_usd_high'))}",
                    f"{_text(row.get('decision_low')) or NOT_RANKED} / "
                    f"{_text(row.get('decision_high')) or NOT_RANKED}",
                    (
                        " / ".join(
                            _millions(row.get(f"drilled_value_mean_usd_{rate}"))
                            for rate in BASE_RATES
                        )
                        + " ("
                        + " / ".join(
                            _text(row.get(f"drilled_decision_{rate}")) for rate in BASE_RATES
                        )
                        + ")"
                    )
                    if math.isfinite(as_float(row.get("drilled_value_mean_usd")))
                    else "-",
                    f"{_chance(row.get('p_deposit_low'))}-{_chance(row.get('p_deposit_high'))}",
                    f"{_millions(row.get('conditional_value_mean_usd'))} "
                    f"({_text(row.get('conditional_decision')) or NOT_RANKED})",
                    f"{_fraction(row.get('p_economic_low'))}-"
                    f"{_fraction(row.get('p_economic_high'))}",
                    f"{leading} ({_fraction(row.get('leading_weight'))}, "
                    f"{factor_text(as_float(row.get('leading_support_ratio')))})"
                    if leading
                    else "-",
                    _fraction(row.get("barren_weight")),
                    f"{_fraction(row.get('kl_posterior_prior_nats'), 3)} "
                    f"({_fraction(row.get('kl_ceiling_nats'))})",
                    _prior_words(row)[0],
                    _families_words(row)[0],
                    _drill_words(row)[0],
                    _holes_words(row)[0],
                    _next_hole_words(row)[0],
                    _text(row.get("lacks")) or "-",
                )
            )
            + " |"
        )
    lines += ["", "## Licences", ""]
    for item in licences:
        lacks = _text(item.get("lacks"))
        lines.append(
            f"- {item['licence']}: deposit hypotheses {item.get('hypotheses_run') or '-'}, "
            f"deposit value {item.get('value_run') or '-'}, deposit check "
            f"{item.get('check_run') or '-'}" + (f"; lacks {lacks}" if lacks else "") + "."
        )
    lines += _drilled_summary(rows, weights)
    lines += _stability_summary(stability, rows)
    lines += ["", "## Divergence", "", DIVERGENCE_BASIS, "", "## Families", "", FAMILY_BASIS]
    lines += ["", "## Drilled holes", "", NULL_BASIS]
    return "\n".join(lines) + "\n"


def _stability_summary(stability: Stability | None, rows) -> list[str]:
    found = _stability_rows(stability, rows)
    if stability is None or not found:
        return []
    record = stability.record
    settings = {
        "draws": record["draws"],
        "rows": record["likelihood_concentration"],
        "priors": record["prior_concentration"],
        "error": record["maximum_standard_error"],
    }
    lines = ["", f"## {STABILITY_HEADING[0]}", "", STABILITY_ENGLISH.format(**settings), ""]
    lines += [
        "| Rank | Licence | Area | Top three of its licence, low / high | Top three of all, "
        "low / high | Rank 5th-95th (median), low / high | Leading deposit model (kept) | Its "
        "support ratio 5th-95th (median) | Mean value 5th-95th (USD M), low / high |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for item in found:
        ranks = " / ".join(
            f"{item[f'rank_p05_{rate}']}-{item[f'rank_p95_{rate}']} ({item[f'rank_p50_{rate}']})"
            for rate in BASE_RATES
        )
        values = " / ".join(
            f"{_millions(item.get(f'value_mean_usd_p05_{rate}'))}-"
            f"{_millions(item.get(f'value_mean_usd_p95_{rate}'))}"
            for rate in BASE_RATES
        )
        leading = _text(item.get("leading_label"))
        lines.append(
            "| "
            + " | ".join(
                (
                    _text(item.get("rank")) or "-",
                    str(item["licence"]),
                    str(item["area"]),
                    " / ".join(_share(item[f"top_three_in_licence_{r}"]) for r in BASE_RATES),
                    " / ".join(_share(item[f"top_three_overall_{r}"]) for r in BASE_RATES),
                    ranks,
                    f"{leading} ({_share(item.get('leading_model_kept'))})" if leading else "-",
                    f"{factor_text(as_float(item.get('leading_support_ratio_p05')))}-"
                    f"{factor_text(as_float(item.get('leading_support_ratio_p95')))} "
                    f"({factor_text(as_float(item.get('leading_support_ratio_p50')))})"
                    if leading
                    else "-",
                    values,
                )
            )
            + " |"
        )
    lines += ["", _stability_settings(stability)]
    return lines


def write_ranking(
    output: Path,
    *,
    project: str,
    epsg: int,
    rows: Sequence[Mapping[str, Any]],
    licences: Sequence[Mapping[str, Any]],
    weights: Sequence[Mapping[str, Any]],
    holes: Sequence[Mapping[str, Any]],
    outlines: Sequence[tuple[str, str, Any, int]],
    translations: Mapping[str, Mapping[str, str]],
    status: str,
    prior_flag_share: float,
    provenance: tuple[Sequence[Any], Sequence[Any]],
    stability: Stability | None = None,
    drilled: Sequence[Mapping[str, Any]] = (),
    drilled_kind_weight: float = 1.0,
) -> dict[str, Any]:
    """Write every output of the ranked ``rows`` to ``output/package`` and return the facts.

    ``outlines`` are ``(licence, area, geometry, epsg)``, each in its licence's coordinate
    system; ``licences`` each licence with the runs read and what it lacks; ``weights`` each
    area's deposit models, before and after drilling; ``holes`` each drilled hole in an area,
    once for each area its trace crosses; ``drilled`` each hole's reading that entered an area's
    weights, with each model's log-likelihood of it (``DRILLED_COLUMNS``), weighted by
    ``drilled_kind_weight``; ``prior_flag_share`` the share of its ceiling below which an area's
    divergence was flagged (``rests_on_prior``), which every output says in words;
    ``stability`` how stable each ranked area's place is under the drafted likelihoods and
    priors (``rank_stability.stability``).
    """

    from mining_pipeline.products.workbooks import write_workbook
    from mining_pipeline.strict_json import finite_or_none, write_json

    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{sheet_package.safe_name(project, 'Licences')}_Area_Ranking"
    runs, files = provenance
    models = _by_area(weights)
    rows = [
        dict(
            row,
            prior_flag=PRIOR_FLAG_WORDS if _on_prior(row) else "",
            drilled_kinds=_added_words(row)[0] or None,
            drilled_replaced=_replaced_words(row)[0] or None,
            drilled_moves=_moves_words(
                row, models.get((str(row["licence"]), str(row["area"])), [])
            )[0]
            if math.isfinite(as_float(row.get("drilled_value_mean_usd")))
            else None,
        )
        for row in rows
    ]
    tables = {
        "area_ranking": _frame(rows, COLUMNS),
        "licences": _frame(
            licences,
            (
                "licence",
                "hypotheses_run",
                "value_run",
                "check_run",
                "drill_runs",
                "hole_value_runs",
                "holes_outside_areas",
                "historical_holes_not_tested",
                "lacks",
                "status",
            ),
        ),
        "area_weights": _frame(weights, WEIGHT_COLUMNS),
        "drilled_update": _frame(drilled, DRILLED_COLUMNS),
        "holes": _frame(
            holes,
            (
                "licence",
                "area",
                "hole_id",
                "campaign",
                "areas_crossed",
                "hole_favours",
                "hole_support_ratio_vs_barren",
                "area_leading_model",
                "leading_log_support_ratio_vs_null",
                "leading_below_null",
            ),
        ),
        "rank_stability": _frame(_stability_rows(stability, rows), STABILITY_COLUMNS),
        "rank_distribution": _frame(
            stability.distribution if stability is not None else [],
            ("licence", "area", "base_rate", "rank", "share_of_draws"),
        ),
    }
    layer = _layer(rows, outlines, epsg)
    extent = None
    if len(layer):
        west, south, east, north = (float(value) for value in layer.total_bounds)
        margin = 0.05 * max(east - west, north - south)
        extent = (west - margin, south - margin, east + margin, north + margin)
    package_outputs.write_outputs(
        folder,
        stem,
        title=project,
        epsg=epsg,
        layers=[
            package_outputs.Layer(
                name="areas",
                frame=layer,
                title="Areas by rank and go rule decision",
                group="Area ranking",
                style=_style(),
                label="label",
                tip='<b>[% "label" %]</b> ([% "licence" %]): [% "decision" %]',
            )
        ],
        tables=[package_outputs.Table(name, frame) for name, frame in tables.items()],
        files=files,
        extent=extent,
    )
    write_workbook(
        folder / f"{stem}.xlsx",
        {
            "Ranking": tables["area_ranking"],
            "Licences": tables["licences"],
            "Weights": tables["area_weights"],
            "Holes": tables["holes"],
            "Drilled": tables["drilled_update"],
            "Stability": tables["rank_stability"],
            "Ranks": tables["rank_distribution"],
            "Methods": _methods(epsg, prior_flag_share, stability, drilled_kind_weight),
            "Sources": _sources(runs),
        },
        wrapped=frozenset(
            {
                "statement",
                "drill_statement",
                "decision_basis",
                "drilled_decision_basis",
                "drilled_kinds",
                "drilled_replaced",
                "drilled_moves",
                "prior_flag",
                "lacks",
                "in_words",
            }
        ),
    )
    atomic_bytes(folder / f"{stem}_Map.png", _map_sheet(project, rows, outlines))
    links = [
        ("tables/area_ranking.csv", "Table (CSV)", "Хүснэгт (CSV)"),
        (
            "tables/rank_stability.csv",
            "Rank stability (CSV)",
            "Эрэмбийн тогтвортой байдал (CSV)",
        ),
        (
            "tables/drilled_update.csv",
            "Holes' readings in the weights (CSV)",
            "Жинд орсон цооногийн уншилтууд (CSV)",
        ),
        (f"{stem}.xlsx", "Workbook with Methods and Sources", "Арга зүй, эх сурвалжтай ажлын ном"),
        (f"{stem}.gpkg", "GeoPackage", "GeoPackage"),
        (f"{stem}.qgz", "QGIS project", "QGIS төсөл"),
    ]
    atomic_bytes(
        folder / f"{stem}.html",
        _page(
            project,
            stem,
            rows,
            licences,
            translations,
            status,
            [item for item in links if (folder / item[0]).is_file()],
            stability,
            weights,
        ).encode("utf-8"),
    )
    atomic_bytes(
        folder / f"{stem}_Summary.md",
        _summary(project, status, rows, licences, stability, weights).encode("utf-8"),
    )
    areas: list[dict[str, Any]] = [
        {
            "rank": row.get("rank"),
            "licence": row["licence"],
            "area": row["area"],
            "rank_before_drilling": row.get("rank_before_drilling"),
            "rank_change": row.get("rank_change"),
            "ranked_on": row.get("ranked_on"),
            "decision": row.get("decision"),
            "drilled_decision": row.get("drilled_decision"),
            "base_rate": row.get("base_rate"),
            "value_mean_usd_m": round(as_float(row.get("value_mean_usd")) / 1e6, 2)
            if math.isfinite(as_float(row.get("value_mean_usd")))
            else None,
            **{
                name: row.get(name)
                for name in (
                    "rank_low",
                    "rank_high",
                    "rank_conditional",
                    "decision_low",
                    "decision_high",
                    "conditional_decision",
                    "p_deposit_low",
                    "p_deposit_high",
                    "drilled_holes",
                    "drilled_kinds",
                    "drilled_replaced",
                    "drilled_moves",
                    "drilled_leading_model",
                )
            },
            **{
                name: round(as_float(row.get(column)) / 1e6, 2)
                if math.isfinite(as_float(row.get(column)))
                else None
                for name, column in (
                    ("value_mean_usd_m_low", "value_mean_usd_low"),
                    ("value_mean_usd_m_high", "value_mean_usd_high"),
                    ("conditional_value_mean_usd_m", "conditional_value_mean_usd"),
                    ("drilled_value_mean_usd_m", "drilled_value_mean_usd"),
                    ("drilled_value_mean_usd_m_low", "drilled_value_mean_usd_low"),
                    ("drilled_value_mean_usd_m_high", "drilled_value_mean_usd_high"),
                )
            },
            "kl_posterior_prior_nats": row.get("kl_posterior_prior_nats"),
            "rests_on_prior": row.get("rests_on_prior"),
            "drilled_kl_posterior_prior_nats": row.get("drilled_kl_posterior_prior_nats"),
            "drilled_rests_on_prior": row.get("drilled_rests_on_prior"),
            "top_three_in_licence": row.get("top_three_in_licence"),
            "top_three_overall": row.get("top_three_overall"),
            "leading_model_kept": row.get("leading_model_kept"),
            "families_observed": row.get("families_observed"),
            "lacks": row.get("lacks") or None,
        }
        for row in rows
    ]
    areas = cast(list[dict[str, Any]], finite_or_none(areas))
    facts = {
        "project": project,
        "epsg": epsg,
        "status": status,
        "qualification": QUALIFICATION,
        "rule": {
            "rank": RANK_BASIS,
            "ties": TIE_BASIS,
            "divergence": DIVERGENCE_BASIS,
            "families": FAMILY_BASIS,
            "prior_flag": PRIOR_FLAG_BASIS,
            "prior_flag_share": prior_flag_share,
            "prior_flag_words": PRIOR_FLAG_WORDS,
            "holes_placed": TRACE_BASIS,
            "holes": NULL_BASIS,
            "weights_after_drilling": DRILLED_BASIS,
            "drilled_kind_weight": drilled_kind_weight,
            "value_after_drilling": DRILLED_VALUE_BASIS,
        },
        "families": list(FAMILIES),
        "stability": (
            {**stability.record, "areas": _stability_rows(stability, rows)}
            if stability is not None
            else None
        ),
        "licences": [dict(item) for item in licences],
        "areas": areas,
        "runs": [getattr(item, "run_id", str(item)) for item in runs],
    }
    write_json(folder / f"{stem}_Facts.json", facts)
    package_outputs.write_index(folder, stem, project=project, package="area ranking")
    outputs = sorted(path.relative_to(Path(output)).as_posix() for path in folder.rglob("*"))
    return {
        "areas": areas,
        "licences": [
            {"licence": item["licence"], "lacks": item.get("lacks") or None} for item in licences
        ],
        "outputs": [name for name in outputs if "." in name.rsplit("/", 1)[-1]],
    }
