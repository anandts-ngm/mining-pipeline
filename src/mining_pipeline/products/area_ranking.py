"""The outputs of ``interpretation.area-ranking``: every area of the licences ranked on one basis.

Written to ``package/`` beside the operation's records, the way every package writes
(``package_outputs``), stem ``<project>_Area_Ranking``:

- ``tables/area_ranking.csv``: every area with its rank, its value before drilling and its
  uncertainty, its deposit models, the divergence of their weights from the priors, the
  families of evidence observing it, the drill calculation's targets and test, the drilled
  holes against the null, the best hole's value of information per dollar, and what it lacks;
  ``tables/licences.csv``: each licence with the runs read and what it lacks;
  ``tables/area_weights.csv``: each area's models with prior, relative weight, Bayes factor
  against barren ground and their term of the divergence; ``tables/holes.csv``: each drilled
  hole placed in an area, against the null; ``tables/rank_stability.csv``: how stable each
  ranked area's place is under the drafted likelihoods and priors (``rank_stability``), and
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
weight and Bayes factor against barren ground, never as probabilities of discovery. Nothing here
computes a value: the order is ``core.interpretation.area_ranking``'s and the stability
``core.interpretation.rank_stability``'s.
"""

from __future__ import annotations

import html
import io
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import pandas as pd

from mining_pipeline.core.datasets.atomic import atomic_bytes
from mining_pipeline.core.economics.mine_economics import BASE_RATES
from mining_pipeline.core.interpretation.area_ranking import (
    DIVERGENCE_BASIS,
    FAMILY_BASIS,
    NULL_BASIS,
    PRIOR_FLAG_BASIS,
    PRIOR_FLAG_WORDS,
    RANK_BASIS,
    TIE_BASIS,
    TRACE_BASIS,
)
from mining_pipeline.core.interpretation.deposit_maps import FAMILIES
from mining_pipeline.core.interpretation.rank_stability import BASIS as STABILITY_BASIS
from mining_pipeline.core.interpretation.rank_stability import Stability
from mining_pipeline.products import map_sheets, package_outputs, sheet_package
from mining_pipeline.products.deposit_hypotheses import factor_text
from mining_pipeline.products.deposit_value import HATCHED, decision_colours, decision_style
from mining_pipeline.products.site_page import PAGE_STYLE, RANKING, both, page_head

__all__ = [
    "COLUMNS",
    "DECISION_MONGOLIAN",
    "FOLDER",
    "MODEL_MONGOLIAN",
    "NOT_RANKED",
    "QUALIFICATION",
    "STABILITY_COLUMNS",
    "STABILITY_HEADING",
    "write_ranking",
]

FOLDER = package_outputs.FOLDER
QUALIFICATION = (
    "Each area's place is its mean value before drilling with the chance of a deposit, read "
    "from the licence's deposit-value run at the base rate its economic inputs decide by: what "
    "a deposit of each type the deposit-hypotheses run ranks there would be worth, each type "
    "weighed by its relative weight under the catalogue's drafted likelihoods and the licence's "
    "priors times its chance of holding a deposit there, from a published deposit density over "
    "the area's ground, and valued by declared economic inputs. The value and decision at the "
    "other base rate, and the conditional value (what the area would be worth if it held a "
    "deposit), stand beside it with their own ranks. Relative weights, Bayes factors and "
    "P(economic) are conditional on those likelihoods and priors, and the chance of a deposit "
    "rests on other districts' densities; none is a measured probability of discovery, and "
    "nothing here is a resource. The divergence of an area's weights from its priors says how "
    "far its own evidence moved them, not whether they are right."
)
#: The columns of ``area_ranking.csv``, in order; an area's empty columns say what was not read.
COLUMNS = (
    "rank", "licence", "area", "rank_in_licence", "rank_low", "rank_high", "rank_conditional",
    "top_three_in_licence", "top_three_overall", "leading_model_kept",
    "base_rate", "value_mean_usd", "value_p10_usd", "value_p50_usd", "value_p90_usd",
    "p_deposit", "value_mean_usd_low", "value_mean_usd_high", "p_deposit_low",
    "p_deposit_high", "conditional_value_mean_usd", "p_economic_low", "p_economic_high",
    "weight_not_valued", "decision", "decision_basis", "decision_low", "decision_high",
    "conditional_decision", "ranked_first", "leading_model", "leading_label",
    "leading_weight", "leading_bayes_factor", "barren_weight", "kl_posterior_prior_nats",
    "kl_ceiling_nats", "kl_share_of_ceiling", "rests_on_prior", "prior_flag",
    "families_observed", "families", "drill_run", "persistence_bar",
    "persistence_max", "persistence_lower_max", "belief_cutoff", "attainable_belief",
    "target_attainable", "target_volumes", "target_volume_m3",
    "undecided_volumes", "programme_holes", "target_model_test", "targets_falsified",
    "deposit_types_renewed", "drill_statement", "hole_value_run", "holes_valued", "best_hole",
    "best_hole_class", "best_value_of_information_usd", "best_hole_cost_usd",
    "best_information_per_cost", "holes_drilled", "holes", "historical_holes", "holes_also_in",
    "leading_log_bayes_factor_vs_null", "leading_below_null", "leading_falsified_over_licence",
    "holes_favour", "lacks",
)  # fmt: skip
#: The fields of the GeoPackage's ``areas`` layer, beside its label and geometry.
LAYER_COLUMNS = (
    "rank", "rank_in_licence", "top_three_in_licence", "top_three_overall", "licence", "area",
    "decision", "base_rate", "value_mean_usd",
    "value_p10_usd", "value_p90_usd", "p_deposit", "decision_low", "value_mean_usd_low",
    "decision_high", "value_mean_usd_high", "conditional_decision", "conditional_value_mean_usd",
    "p_economic_low", "p_economic_high", "leading_label", "leading_weight",
    "leading_bayes_factor", "barren_weight", "kl_posterior_prior_nats", "kl_ceiling_nats",
    "kl_share_of_ceiling", "prior_flag", "families_observed", "target_volumes",
    "persistence_max", "holes_drilled", "best_information_per_cost", "lacks",
)  # fmt: skip
#: The decision of an area its licence's runs do not value.
NOT_RANKED = "not ranked"
NOT_RANKED_COLOUR = "#bdbdbd"
#: The prior flag's words on the page (``PRIOR_FLAG_WORDS``), in Mongolian.
PRIOR_FLAG_MONGOLIAN = "голчлон априори таамаглалд тулгуурласан; өгөгдөл үүнийг бага хөдөлгөсөн"
#: The flag under a flagged area's label on the map sheet, short so labels keep clear of their
#: neighbours; the sheet's note beside the legend gives it in full.
PRIOR_SHORT = "rests on priors"


def _on_prior(row: Mapping[str, Any]) -> bool:
    flagged = row.get("rests_on_prior")
    return flagged is True or str(flagged).lower() == "true"


#: The go rule's decisions on the page, as their words.
DECISION_MONGOLIAN = {
    "go": "тийм",
    "undecided": "шийдээгүй",
    "no-go": "үгүй",
    NOT_RANKED: "эрэмбэлээгүй",
}
#: The catalogue's deposit models on the page, as the 3-D view's dictionary
#: (``products/viewer/scene_i18n.ts``) names them; a test holds the two equal.
MODEL_MONGOLIAN = {
    "Porphyry Cu-Mo(-Au) stockwork": "Порфирын Cu-Mo(-Au) штокверк",
    "Porphyry Mo(-W-Cu) stockwork, low fluorine": "Порфирын Mo(-W-Cu) штокверк, фтор багатай",
    "Buried mineralised intrusion (cupola)": "Далд хүдэржсэн интрузив (купол)",
    "Cu(-Au-Mo) skarn": "Cu(-Au-Mo) скарн",
    "Fe-Zn(-Pb) skarn": "Fe-Zn(-Pb) скарн",
    "Polymetallic Ag-Pb-Zn(-Cu) vein or replacement": "Олон металлын Ag-Pb-Zn(-Cu) судал эсвэл орлуулалт",
    "Epithermal Ag-Au vein (low or intermediate sulphidation)": "Эпитермал Ag-Au судал (бага эсвэл дунд сульфиджилттай)",
    "Greisen Sn-W": "Грейзен Sn-W",
    "Intrusion-related gold (reduced)": "Интрузитэй холбоотой алт (ангижирсан)",
    "Cu-Zn volcanogenic massive sulphide": "Cu-Zn галт уулын гаралтай массив сульфид",
    "Pyritic silicified replacement (distal or epithermal)": "Пириттэй цахиуржсан орлуулалт (алслагдсан эсвэл эпитермал)",
    "Barren rock unit": "Хүдэржилтгүй чулуулгийн нэгж",
}  # fmt: skip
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
#: share of draws in which it stays the leading one and the spread of its Bayes factor; and the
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
    "leading_model", "leading_label", "leading_model_kept", "leading_bayes_factor_p05",
    "leading_bayes_factor_p50", "leading_bayes_factor_p95", "in_words",
)  # fmt: skip
STABILITY_HEADING = ("How stable is each place?", "Байр бүр хэр тогтвортой вэ?")
#: The rank stability on the page, in English and Mongolian, given the number of draws, the two
#: concentrations and the standard error.
STABILITY_ENGLISH = (
    "The catalogue's likelihood rows and the licences' priors are drafted judgement. Every row "
    "and every prior was drawn again {draws:,} times around its drafted value (a Dirichlet "
    "distribution of concentration {rows:g} for the rows and {priors:g} for the priors, as if "
    "each had been counted over that many cases: judgement for the owner's review), barren "
    "ground keeping at least its minimum prior. In each draw every area was scored and valued "
    "again as its deposit-hypotheses and deposit-value runs score it, and the areas were ranked "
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
    "ордын үнэ цэнийн ажиллагаанууд үнэлдэг яг адил аргаар дахин үнэлж, талбайнуудыг дахин "
    "эрэмбэлсэн. Доорх хувь бүр нь эдгээр түүврийн хувь бөгөөд стандарт алдаа нь {error:g}-аас "
    "ихгүй. Бараг бүх түүвэрт эхний гуравт орсон талбай төсөөлсөн тооноос үл хамааран байраа "
    "хадгална; тэдгээрийн ойролцоогоор талд нь орсон талбай байраа эдгээр тооны ачаар эзэлдэг. "
    "Нотолгооны түвшин, тэдгээрийг уншдаг босго утгууд, ордын нягтшил болон эдийн засгийн "
    "оролтыг өөрчлөөгүй."
)
#: The base rates in the stability's words, English and Mongolian ("at the low deposit
#: density").
RATE_WORDS = {
    "low": ("at the low deposit density", "ордын бага нягтшилд"),
    "high": ("at the high", "өндөр нягтшилд"),
}


def _number(value) -> float:
    try:
        number = float(value)
    except TypeError, ValueError:
        return math.nan
    return number


def _millions(value) -> str:
    """USD in millions; below ten million to two decimals, since a value with the chance of a
    deposit is often a few hundred thousand."""

    number = _number(value)
    if not math.isfinite(number):
        return map_sheets.MISSING
    return f"{number / 1e6:,.2f}" if abs(number) < 1e7 else f"{number / 1e6:,.1f}"


def _fraction(value, digits: int = 2) -> str:
    number = _number(value)
    return f"{number:.{digits}f}" if math.isfinite(number) else map_sheets.MISSING


def _chance(value) -> str:
    """A chance to two significant figures, small ones in scientific notation."""

    number = _number(value)
    if not math.isfinite(number):
        return map_sheets.MISSING
    return f"{number:.2f}" if number >= 0.01 or number == 0 else f"{number:.1e}"


def _text(value) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    return str(value)


def _decision(row: Mapping[str, Any]) -> str:
    return _text(row.get("decision")) or NOT_RANKED


def _decision_words(row: Mapping[str, Any], column: str) -> str:
    """One of an area's decisions (``column``) in English and Mongolian on the page."""

    decision = _text(row.get(column)) or NOT_RANKED
    return both(decision, DECISION_MONGOLIAN.get(decision, decision))


def _colours() -> dict[str, str]:
    return {**decision_colours(), NOT_RANKED: NOT_RANKED_COLOUR}


def _label(row: Mapping[str, Any]) -> str:
    rank = row.get("rank")
    if rank is None or not math.isfinite(_number(rank)):
        return f"{row['area']} ({NOT_RANKED})"
    return f"{int(rank)}. {row['area']}"


#: A text in English and in Mongolian.
Words = tuple[str, str]
NOT_READ: Words = ("not read", "уншаагүй")
#: The families of evidence on the page.
FAMILY_MONGOLIAN = {
    "magnetics": "соронзон хайгуул",
    "chargeability": "цэнэглэгдэх чадвар",
    "resistivity": "хувийн цахилгаан эсэргүүцэл",
    "soils": "хөрсний түүвэр",
    "rock_chips": "чулуулгийн хэлтэрхий дээж",
    "geology": "геологи",
    "satellite": "хиймэл дагуулын зураглал",
}
#: The verdicts of a drill calculation's target model against the null on the page.
TEST_MONGOLIAN = {
    "untested": "шалгаагүй",
    "falsified": "үгүйсгэгдсэн",
    "beats the null": "тэг таамаглалаас илүү",
    "not distinguished from the null": "тэг таамаглалаас ялгагдаагүй",
}
#: What an area or a licence may lack, in English and Mongolian: the workflow names a lack by
#: its English words, joined by "; ", and the page gives both. An area its licence's run did not
#: score lacks ``NOT_SCORED`` followed by the run's id.
LACKS: dict[str, Words] = {
    "hypotheses": ("an interpretation.deposit-hypotheses run", "ордын таамаглалын ажиллагаа"),
    "value": ("an interpretation.deposit-value run", "ордын үнэ цэнийн ажиллагаа"),
    "check": (
        "a drilling.deposit-check run (holes drilled there are not read)",
        "ордын загварыг цооногоор шалгах ажиллагаа (тэнд өрөмдсөн цооногийг уншаагүй)",
    ),
    "drill": ("a drill calculation", "өрөмдлөгийн тооцоо"),
    "hole_value": ("a drilling.hole-value run", "цооногийн үнэ цэнийн ажиллагаа"),
}
NOT_SCORED: Words = ("an area scored by ", "үнэлсэн талбай: ")


def _lacks_words(text: str) -> Words:
    known = dict(LACKS.values())
    parts = [part for part in text.split("; ") if part]
    mongolian = [
        known.get(part)
        or (
            NOT_SCORED[1] + part.removeprefix(NOT_SCORED[0])
            if part.startswith(NOT_SCORED[0])
            else part
        )
        for part in parts
    ]
    return "; ".join(parts), "; ".join(mongolian)


def _families_words(row: Mapping[str, Any]) -> Words:
    count = _number(row.get("families_observed"))
    if not math.isfinite(count):
        return map_sheets.MISSING, map_sheets.MISSING
    names = [name for name in _text(row.get("families")).split(", ") if name]
    return (
        f"{int(count)} of {len(FAMILIES)}: {', '.join(names) or 'none'}",
        f"{len(FAMILIES)}-аас {int(count)}: "
        + (", ".join(FAMILY_MONGOLIAN.get(name, name) for name in names) or "алга"),
    )


def _drill_words(row: Mapping[str, Any]) -> Words:
    if not _text(row.get("drill_run")):
        return NOT_READ
    volumes = int(_number(row.get("target_volumes")) or 0)
    english = [
        f"{volumes} target volume{'s' if volumes != 1 else ''}" if volumes else "no target volume"
    ]
    mongolian = [f"{volumes} зорилтот эзлэхүүн" if volumes else "зорилтот эзлэхүүн алга"]
    top, bar = _fraction(row.get("persistence_max")), _fraction(row.get("persistence_bar"))
    english.append(f"persistence up to {top} against a bar of {bar}")
    mongolian.append(f"тогтвортой байдал {top} хүртэл, босго {bar}")
    if row.get("target_attainable") is False:
        most = _fraction(row.get("attainable_belief"), 3)
        cutoff = _fraction(row.get("belief_cutoff"))
        english.append(
            f"no target can be reached with the declared trusts: highest attainable {most} "
            f"against {cutoff}"
        )
        mongolian.append(
            f"зарласан найдвартай байдлаар зорилтод хүрэх боломжгүй: хүрч болох хамгийн их итгэл "
            f"{most}, босго {cutoff}"
        )
    holes = int(_number(row.get("programme_holes")) or 0)
    if holes:
        english.append(f"{holes} programme hole{'s' if holes != 1 else ''}")
        mongolian.append(f"хөтөлбөрийн {holes} цооног")
    test = _text(row.get("target_model_test"))
    if test and test != "untested":
        english.append(f"target model {test}")
        mongolian.append(f"зорилтын загвар {TEST_MONGOLIAN.get(test, test)}")
    return "; ".join(english), "; ".join(mongolian)  # fmt: skip


def _holes_words(row: Mapping[str, Any]) -> Words:
    drilled = _number(row.get("holes_drilled"))
    if not math.isfinite(drilled):
        return NOT_READ
    if not int(drilled):
        return "none drilled", "өрөмдөөгүй"
    holes = _text(row.get("holes"))
    model, _, count = _text(row.get("holes_favour")).partition(" (")
    english = [f"{int(drilled)} ({holes}); favour {model} ({count}"]
    mongolian = [f"{int(drilled)} ({holes}); {model}-г дэмжинэ ({count.replace(' of ', '/')}"]
    historical = _text(row.get("historical_holes"))
    if historical:
        english.append(f"historical: {historical}")
        mongolian.append(f"түүхэн цооног: {historical}")
    shared = _text(row.get("holes_also_in"))
    if shared:
        english.append(f"also in another area: {shared}")
        mongolian.append(f"өөр талбайд мөн орсон: {shared}")
    total = _number(row.get("leading_log_bayes_factor_vs_null"))
    if math.isfinite(total):
        english.append(f"leading model {total:+.1f} log against the null")
        mongolian.append(f"тэргүүлэх загвар тэг таамаглалтай харьцуулахад {total:+.1f} log")
        if row.get("leading_falsified_over_licence") is True:
            english[-1] += ", falsified over the licence"
            mongolian[-1] += ", тусгай зөвшөөрлийн хэмжээнд үгүйсгэгдсэн"
    return "; ".join(english), "; ".join(mongolian)


def _prior_words(row: Mapping[str, Any]) -> Words:
    share = _number(row.get("kl_share_of_ceiling"))
    if not math.isfinite(share):
        return map_sheets.MISSING, map_sheets.MISSING
    moved = f"{share:.0%} of the most it could move"
    if _on_prior(row):
        return f"{PRIOR_FLAG_WORDS} ({moved})", f"{PRIOR_FLAG_MONGOLIAN} ({share:.0%})"
    return (
        f"the data have moved its weights ({moved})",
        f"өгөгдөл жинг нь хөдөлгөсөн (боломжит хэмжээний {share:.0%})",
    )


def _next_hole_words(row: Mapping[str, Any]) -> Words:
    if not _text(row.get("hole_value_run")):
        return NOT_READ
    if not _text(row.get("best_hole")):
        return "no hole designed", "цооног төлөвлөөгүй"
    per = _number(row.get("best_information_per_cost"))
    value = _millions(row.get("best_value_of_information_usd"))
    cost = f"{_number(row.get('best_hole_cost_usd')) / 1e3:,.0f}"
    head = f"{row['best_hole']} ({row.get('best_hole_class')}): "
    return (
        head + f"USD {value} M for USD {cost} k"
        + (f", {per:,.1f} per dollar" if math.isfinite(per) else ""),
        head + f"мэдээллийн үнэ цэнэ {value} сая ам.доллар, зардал {cost} мянган ам.доллар"
        + (f", нэг долларт {per:,.1f}" if math.isfinite(per) else ""),
    )  # fmt: skip


def _share(value) -> str:
    """A share of draws as a percentage; below one half of one per cent, or above 99.5 % short
    of all, it is said so rather than rounded to none or all."""

    number = _number(value)
    if not math.isfinite(number):
        return map_sheets.MISSING
    if 0 < number < 0.005:
        return "<1 %"
    if 0.995 <= number < 1:
        return ">99 %"
    return f"{100 * number:.0f} %"


def _stability_words(summary: Mapping[str, Any]) -> Words:
    """An area's rank stability in a sentence a manager reads, in English and Mongolian."""

    def shares(name: str) -> list[str]:
        return [_share(summary.get(f"{name}_{rate}")) for rate in BASE_RATES]

    overall, within = shares("top_three_overall"), shares("top_three_in_licence")
    english = (
        f"In the top three of all areas in {overall[0]} of draws {RATE_WORDS[BASE_RATES[0]][0]} "
        f"and {overall[1]} {RATE_WORDS[BASE_RATES[1]][0]}; in its licence's top three in "
        f"{within[0]} and {within[1]}."
    )
    mongolian = (
        f"Бүх талбайн эхний гуравт {RATE_WORDS[BASE_RATES[0]][1]} түүврийн {overall[0]}-д, "
        f"{RATE_WORDS[BASE_RATES[1]][1]} {overall[1]}-д; тусгай зөвшөөрлийнхөө эхний гуравт "
        f"{within[0]} ба {within[1]}-д орсон."
    )
    kept = _number(summary.get("leading_model_kept"))
    if math.isfinite(kept):
        english += f" Its leading deposit model stays the leading one in {_share(kept)} of draws."
        mongolian += f" Тэргүүлэх ордын загвар нь түүврийн {_share(kept)}-д тэргүүлсээр байна."
    return english, mongolian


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
                "leading_label": row.get("leading_label"),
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


def _methods(epsg: int, prior_flag_share: float, stability: Stability | None) -> pd.DataFrame:
    statements = [
        ("Rule", RANK_BASIS),
        ("Ties", TIE_BASIS),
        (
            "Rests mostly on prior assumptions",
            f"{PRIOR_FLAG_BASIS} The share is {prior_flag_share:g}: an area is flagged "
            f'"{PRIOR_FLAG_WORDS}" where its divergence is below {prior_flag_share:g} of its '
            "ceiling (kl_share_of_ceiling, rests_on_prior).",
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
            "relative weight and Bayes factor against barren ground, and barren ground's "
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
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            [{"label": label, **{column: row.get(column) for column in LAYER_COLUMNS}}],
            geometry=[geometry],
            crs=f"EPSG:{own}",
        )
        frames.append(frame.to_crs(epsg=epsg))
    if not frames:
        return gpd.GeoDataFrame(geometry=[], crs=f"EPSG:{epsg}")  # ty: ignore[no-matching-overload]
    layer = pd.concat(frames, ignore_index=True)
    words = (
        "label", "licence", "area", "decision", "base_rate", "decision_low", "decision_high",
        "conditional_decision", "leading_label", "prior_flag", "lacks",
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
        figure, project, "Areas ranked by mean value before drilling with the chance of a deposit"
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
        "Rank 1 is the highest mean value before drilling with the chance of a deposit (each "
        "licence's deposit-value run, base rate of record); on published densities and drafted "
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
        both("Its Bayes factor, 5th-95th percentile (median)", "Түүний Байесийн фактор, 5-95-р перцентиль (медиан)"),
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
        number = _number(value)
        return str(int(number)) if math.isfinite(number) else "-"

    body = []
    for item in found:
        leading = _text(item.get("leading_label"))
        factors = " ".join(
            (
                f"{factor_text(_number(item.get('leading_bayes_factor_p05')))}-"
                f"{factor_text(_number(item.get('leading_bayes_factor_p95')))}",
                f"({factor_text(_number(item.get('leading_bayes_factor_p50')))})",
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


def _page(project, stem, rows, licences, translations, status, files, stability=None) -> str:
    mongolian = translations.get("mn", {})
    provisional = status.upper().startswith("PROVISIONAL")
    headers = [
        both("Rank", "Эрэмбэ"),
        both("Licence", "Тусгай зөвшөөрөл"),
        both("Area", "Талбай"),
        both("Mean value with the chance of a deposit (USD M), low / high deposit density", "Орд байх магадлалыг тооцсон дундаж үнэ цэнэ (сая ам.доллар), ордын бага / өндөр нягтшил"),
        both("Decision, low / high deposit density", "Шийдвэр, ордын бага / өндөр нягтшил"),
        both("Chance of a deposit, low-high", "Орд байх магадлал, бага-өндөр"),
        both("Mean value if the area held a deposit (USD M; decision)", "Талбайд орд байгаа нөхцөлд дундаж үнэ цэнэ (сая ам.доллар; шийдвэр)"),
        both("P(economic)", "P(ашигтай)"),
        both("Leading deposit model (weight, Bayes factor)", "Тэргүүлэх ордын загвар (жин, Байесийн фактор)"),
        both("Barren ground's relative weight", "Хүдэржилтгүй чулуулгийн харьцангуй жин"),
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
        cells = [
            str(int(rank)) if rank is not None and math.isfinite(_number(rank)) else "-",
            _named(str(row["licence"]), mongolian),
            _named(str(row["area"]), mongolian),
            f"{_millions(row.get('value_mean_usd_low'))} / {_millions(row.get('value_mean_usd_high'))}",
            " / ".join(_decision_words(row, f"decision_{rate}") for rate in ("low", "high")),
            f"{_chance(row.get('p_deposit_low'))}-{_chance(row.get('p_deposit_high'))}",
            f"{_millions(row.get('conditional_value_mean_usd'))} "
            f"({_decision_words(row, 'conditional_decision')})",
            f"{_fraction(row.get('p_economic_low'))}-{_fraction(row.get('p_economic_high'))}",
            (
                f"{_named(leading, mongolian)} ({_fraction(row.get('leading_weight'))}, "
                f"{factor_text(_number(row.get('leading_bayes_factor')))})"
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
def _summary(project, status, rows, licences, stability=None) -> str:
    lines = [f"# {project}", "", status, "", QUALIFICATION, "", RANK_BASIS, "", TIE_BASIS, ""]
    lines += [
        "| Rank (low, high, conditional) | Licence | Area | Mean, low / high (USD M) | "
        "Decision, low / high | Chance of a deposit, low-high | Mean if it held a deposit "
        "(USD M; decision) | P(economic) | Leading deposit model (weight, Bayes factor) | "
        "Barren weight | KL nats (ceiling) | Data or prior assumptions | Families | Drill "
        "calculation | Drilled holes | Next hole | Lacks |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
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
                    if rank is not None and math.isfinite(_number(rank))
                    else "-",
                    str(row["licence"]),
                    str(row["area"]),
                    f"{_millions(row.get('value_mean_usd_low'))} / "
                    f"{_millions(row.get('value_mean_usd_high'))}",
                    f"{_text(row.get('decision_low')) or NOT_RANKED} / "
                    f"{_text(row.get('decision_high')) or NOT_RANKED}",
                    f"{_chance(row.get('p_deposit_low'))}-{_chance(row.get('p_deposit_high'))}",
                    f"{_millions(row.get('conditional_value_mean_usd'))} "
                    f"({_text(row.get('conditional_decision')) or NOT_RANKED})",
                    f"{_fraction(row.get('p_economic_low'))}-"
                    f"{_fraction(row.get('p_economic_high'))}",
                    f"{leading} ({_fraction(row.get('leading_weight'))}, "
                    f"{factor_text(_number(row.get('leading_bayes_factor')))})"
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
        "Bayes factor 5th-95th (median) | Mean value 5th-95th (USD M), low / high |",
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
                    f"{factor_text(_number(item.get('leading_bayes_factor_p05')))}-"
                    f"{factor_text(_number(item.get('leading_bayes_factor_p95')))} "
                    f"({factor_text(_number(item.get('leading_bayes_factor_p50')))})"
                    if leading
                    else "-",
                    values,
                )
            )
            + " |"
        )
    lines += ["", _stability_settings(stability)]
    return lines


def _plain(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if hasattr(value, "item"):
        return value.item()
    return str(value)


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
) -> dict[str, Any]:
    """Write every output of the ranked ``rows`` to ``output/package`` and return the facts.

    ``outlines`` are ``(licence, area, geometry, epsg)``, each in its licence's coordinate
    system; ``licences`` each licence with the runs read and what it lacks; ``weights`` each
    area's deposit models; ``holes`` each drilled hole in an area, once for each area its trace
    crosses; ``prior_flag_share`` the share of its ceiling below which an area's divergence was
    flagged (``rests_on_prior``), which every output says in words; ``stability`` how stable
    each ranked area's place is under the drafted likelihoods and priors
    (``rank_stability.stability``).
    """

    from mining_pipeline.products.workbooks import write_workbook
    from mining_pipeline.strict_json import dump_json, finite_or_none

    folder = Path(output) / FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{sheet_package.safe_name(project, 'Licences')}_Area_Ranking"
    runs, files = provenance
    rows = [dict(row, prior_flag=PRIOR_FLAG_WORDS if _on_prior(row) else "") for row in rows]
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
        "area_weights": _frame(
            weights,
            (
                "licence",
                "area",
                "model",
                "label",
                "prior",
                "relative_weight",
                "bayes_factor_vs_barren",
                "kl_term_nats",
            ),
        ),
        "holes": _frame(
            holes,
            (
                "licence",
                "area",
                "hole_id",
                "campaign",
                "areas_crossed",
                "hole_favours",
                "hole_bayes_factor_vs_barren",
                "area_leading_model",
                "leading_log_bayes_factor_vs_null",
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
            "Stability": tables["rank_stability"],
            "Ranks": tables["rank_distribution"],
            "Methods": _methods(epsg, prior_flag_share, stability),
            "Sources": _sources(runs),
        },
        wrapped=frozenset(
            {"statement", "drill_statement", "decision_basis", "prior_flag", "lacks", "in_words"}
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
        ).encode("utf-8"),
    )
    atomic_bytes(
        folder / f"{stem}_Summary.md",
        _summary(project, status, rows, licences, stability).encode("utf-8"),
    )
    areas: list[dict[str, Any]] = [
        {
            "rank": row.get("rank"),
            "licence": row["licence"],
            "area": row["area"],
            "decision": row.get("decision"),
            "base_rate": row.get("base_rate"),
            "value_mean_usd_m": round(_number(row.get("value_mean_usd")) / 1e6, 2)
            if math.isfinite(_number(row.get("value_mean_usd")))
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
                )
            },
            **{
                name: round(_number(row.get(column)) / 1e6, 2)
                if math.isfinite(_number(row.get(column)))
                else None
                for name, column in (
                    ("value_mean_usd_m_low", "value_mean_usd_low"),
                    ("value_mean_usd_m_high", "value_mean_usd_high"),
                    ("conditional_value_mean_usd_m", "conditional_value_mean_usd"),
                )
            },
            "kl_posterior_prior_nats": row.get("kl_posterior_prior_nats"),
            "rests_on_prior": row.get("rests_on_prior"),
            "top_three_in_licence": row.get("top_three_in_licence"),
            "top_three_overall": row.get("top_three_overall"),
            "leading_model_kept": row.get("leading_model_kept"),
            "families_observed": row.get("families_observed"),
            "lacks": row.get("lacks") or None,
        }
        for row in rows
    ]
    areas = cast(
        list[dict[str, Any]], finite_or_none(json.loads(json.dumps(areas, default=_plain)))
    )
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
    atomic_bytes(
        folder / f"{stem}_Facts.json",
        dump_json(finite_or_none(json.loads(json.dumps(facts, default=_plain)))).encode("utf-8"),
    )
    package_outputs.write_index(folder, stem, project=project, package="area ranking")
    outputs = sorted(path.relative_to(Path(output)).as_posix() for path in folder.rglob("*"))
    return {
        "areas": areas,
        "licences": [
            {"licence": item["licence"], "lacks": item.get("lacks") or None} for item in licences
        ],
        "outputs": [name for name in outputs if "." in name.rsplit("/", 1)[-1]],
    }
