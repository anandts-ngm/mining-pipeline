"""The ranking's areas and licences in words, for ``products.area_ranking``'s outputs.

Each area's row is said here as the page, the summary and the tables say it, in English and
Mongolian: its numbers (USD in millions, chances, shares of draws), its decisions, its deposit
models, its families of evidence, its drill calculation, its drilled holes and what they changed
after drilling, its next hole, its rank stability and what it lacks. The workflow
(``engine/workflows/area_ranking.py``) names an area's lacks and how it was ranked in the same
words (``LACKS``, ``NOT_SCORED``, ``RANKED_ON``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from mining_pipeline.core.datasets.values import as_float
from mining_pipeline.core.economics.mine_economics import BASE_RATES
from mining_pipeline.core.interpretation.area_ranking import PRIOR_FLAG_WORDS
from mining_pipeline.core.interpretation.deposit_maps import FAMILIES
from mining_pipeline.products import map_sheets
from mining_pipeline.products.deposit_hypotheses import factor_text
from mining_pipeline.products.site_page import both

__all__ = [
    "DECISION_MONGOLIAN",
    "HOLE_KINDS",
    "LACKS",
    "MODEL_MONGOLIAN",
    "NOT_RANKED",
    "NOT_SCORED",
    "PRIOR_FLAG_MONGOLIAN",
    "RANKED_ON",
    "REPLACED_UNITS",
    "Words",
]

#: A text in English and in Mongolian.
Words = tuple[str, str]
#: The decision of an area its licence's runs do not value.
NOT_RANKED = "not ranked"
#: The prior flag's words on the page (``PRIOR_FLAG_WORDS``), in Mongolian.
PRIOR_FLAG_MONGOLIAN = "голчлон априори таамаглалд тулгуурласан; өгөгдөл үүнийг бага хөдөлгөсөн"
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
#: How an area's rank was taken, in English (the workflow's ``ranked_on``) and Mongolian.
RANKED_ON: dict[str, Words] = {
    "after": ("after drilling", "өрөмдлөгийн дараах"),
    "no check": (
        "before drilling: its licence has no deposit check",
        "өрөмдлөгийн өмнөх: тусгай зөвшөөрөлд нь ордын загварыг цооногоор шалгах ажиллагаа алга",
    ),
    "no hole": (
        "before drilling: no checked hole crosses it",
        "өрөмдлөгийн өмнөх: шалгасан цооног түүнийг огтлоогүй",
    ),
    "nothing read": (
        "before drilling: its holes read no kind of evidence the deposit models score",
        "өрөмдлөгийн өмнөх: цооногууд нь ордын загваруудын үнэлдэг нотолгооны төрөл уншаагүй",
    ),
}
#: The kinds of evidence a hole reads (``drilled_update.kind_of``), in English and Mongolian.
HOLE_KINDS: dict[str, Words] = {
    "host_rock": ("host rock", "агуулагч чулуулаг"),
    "intrusion_proximity": ("intrusion proximity", "интрузид ойр байдал"),
    "magnetic": ("logged magnetite", "бүртгэсэн магнетит"),
    "ip": ("logged sulphides", "бүртгэсэн сульфид"),
    "mineral_system": ("logged alteration", "бүртгэсэн хувиралт"),
    "geochemistry": ("core geochemistry", "кернийн геохими"),
}
#: Each unit of evidence (``drilled_update.unit_of``) as the surface reads it and as a hole
#: reads it in its place (``drilled_update.SUPERSEDES``), in English and Mongolian.
REPLACED_UNITS: dict[str, tuple[Words, Words]] = {
    "geology": (
        ("mapped host rock and intrusion proximity", "зураглалын агуулагч чулуулаг ба интрузид ойр байдал"),
        ("logged host rock and intrusion proximity", "бүртгэсэн агуулагч чулуулаг ба интрузид ойр байдал"),
    ),
    "magnetic": (
        ("magnetic models' level", "соронзон загваруудын түвшин"),
        HOLE_KINDS["magnetic"],
    ),
    "ip": (("IP chargeability", "IP цэнэглэгдэх чадвар"), HOLE_KINDS["ip"]),
    "mineral_system": (
        ("satellite alteration", "хиймэл дагуулын хувиралт"),
        HOLE_KINDS["mineral_system"],
    ),
    "geochemistry": (("soil geochemistry", "хөрсний геохими"), HOLE_KINDS["geochemistry"]),
}  # fmt: skip
#: The least change of a model's weight the words name.
MOVED = 0.005
#: The base rates in the stability's words, English and Mongolian ("at the low deposit
#: density").
RATE_WORDS = {
    "low": ("at the low deposit density", "ордын бага нягтшилд"),
    "high": ("at the high", "өндөр нягтшилд"),
}


def _flagged(value) -> bool:
    return value is True or str(value).lower() == "true"


def _drilled_divergence(row: Mapping[str, Any]) -> bool:
    """Whether the area is ranked on its weights after drilling and holds their divergence."""

    return math.isfinite(as_float(row.get("drilled_kl_share_of_ceiling")))


def _on_prior(row: Mapping[str, Any]) -> bool:
    """Whether the weights the area is ranked on rest mostly on the priors: those after drilling
    where its holes add a reading, else the surface's (audit RNK-01)."""

    if _drilled_divergence(row):
        return _flagged(row.get("drilled_rests_on_prior"))
    return _flagged(row.get("rests_on_prior"))


def _millions(value) -> str:
    """USD in millions; below ten million to two decimals, since a value with the chance of a
    deposit is often a few hundred thousand."""

    number = as_float(value)
    if not math.isfinite(number):
        return map_sheets.MISSING
    return f"{number / 1e6:,.2f}" if abs(number) < 1e7 else f"{number / 1e6:,.1f}"


def _fraction(value, digits: int = 2) -> str:
    number = as_float(value)
    return f"{number:.{digits}f}" if math.isfinite(number) else map_sheets.MISSING


def _chance(value) -> str:
    """A chance to two significant figures, small ones in scientific notation."""

    number = as_float(value)
    if not math.isfinite(number):
        return map_sheets.MISSING
    return f"{number:.2f}" if number >= 0.01 or number == 0 else f"{number:.1e}"


def _text(value) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    return str(value)


def _decision(row: Mapping[str, Any]) -> str:
    """An area's decision of record: after drilling where it is ranked so, else the value
    run's."""

    return _text(row.get("drilled_decision")) or _text(row.get("decision")) or NOT_RANKED


def _decision_words(row: Mapping[str, Any], column: str) -> str:
    """One of an area's decisions (``column``) in English and Mongolian on the page."""

    decision = _text(row.get(column)) or NOT_RANKED
    return both(decision, DECISION_MONGOLIAN.get(decision, decision))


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
    count = as_float(row.get("families_observed"))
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
    volumes = int(as_float(row.get("target_volumes")) or 0)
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
    holes = int(as_float(row.get("programme_holes")) or 0)
    if holes:
        english.append(f"{holes} programme hole{'s' if holes != 1 else ''}")
        mongolian.append(f"хөтөлбөрийн {holes} цооног")
    test = _text(row.get("target_model_test"))
    if test and test != "untested":
        english.append(f"target model {test}")
        mongolian.append(f"зорилтын загвар {TEST_MONGOLIAN.get(test, test)}")
    return "; ".join(english), "; ".join(mongolian)  # fmt: skip


def _holes_words(row: Mapping[str, Any]) -> Words:
    drilled = as_float(row.get("holes_drilled"))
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
    total = as_float(row.get("leading_log_bayes_factor_vs_null"))
    if math.isfinite(total):
        english.append(f"leading model {total:+.1f} log against the null")
        mongolian.append(f"тэргүүлэх загвар тэг таамаглалтай харьцуулахад {total:+.1f} log")
        if row.get("leading_falsified_over_licence") is True:
            english[-1] += ", falsified over the licence"
            mongolian[-1] += ", тусгай зөвшөөрлийн хэмжээнд үгүйсгэгдсэн"
    return "; ".join(english), "; ".join(mongolian)


def _ranked_on_words(row: Mapping[str, Any]) -> Words:
    english = _text(row.get("ranked_on"))
    return next((words for words in RANKED_ON.values() if words[0] == english), (english, english))


def _kind_words(kind: str) -> Words:
    return HOLE_KINDS.get(kind, (kind, kind))


def _holes(count: int) -> Words:
    return f"{count} hole{'s' if count != 1 else ''}", f"{count} цооног"


def _added_words(row: Mapping[str, Any]) -> Words:
    """The kinds the holes drilled in an area read, each with how many holes read it, in
    English and Mongolian."""

    added = row.get("drilled_kinds_added") or {}
    return (
        ", ".join(f"{_kind_words(kind)[0]} ({_holes(count)[0]})" for kind, count in added.items()),
        ", ".join(f"{_kind_words(kind)[1]} ({_holes(count)[1]})" for kind, count in added.items()),
    )


def _replaced_words(row: Mapping[str, Any]) -> Words:
    """Each surface reading the holes drilled in an area replace, with the levels it showed (a
    family by its name alone), and the holes' reading in its place, in English and Mongolian."""

    english, mongolian = [], []
    for unit, item in (row.get("drilled_replaced_by_unit") or {}).items():
        surface, hole = REPLACED_UNITS.get(unit, ((unit, unit), (unit, unit)))
        kinds = item["surface"]
        # A family's members each show their own level; the family is named alone.
        levels = (
            ""
            if any(":" in name for name in kinds)
            else f" ({'; '.join(' or '.join(levels) for levels in kinds.values())})"
        )
        count = _holes(int(item["holes"]))
        english.append(f"{surface[0]}{levels} → {hole[0]} ({count[0]})")
        mongolian.append(f"{surface[1]}{levels} → {hole[1]} ({count[1]})")
    return "; ".join(english), "; ".join(mongolian)


def _moves_words(row: Mapping[str, Any], weights: Sequence[Mapping[str, Any]]) -> Words:
    """Which deposit models' weights the holes drilled in an area moved most (the two that
    moved most, by at least ``MOVED``), from what to what, and which hole moved each most with
    its Bayes factor against barren ground; barren ground's weight; and the leading model's
    change, in English and Mongolian. ``weights`` are the area's ``area_weights`` rows."""

    def change(item) -> float:
        return as_float(item.get("weight_change"))

    barren = [item for item in weights if item.get("barren") is True]
    moved = sorted(
        (
            item
            for item in weights
            if item not in barren and math.isfinite(change(item)) and abs(change(item)) >= MOVED
        ),
        key=lambda item: -abs(change(item)),
    )[:2]
    if not moved:
        return (
            f"No deposit model's weight moved by {MOVED:g} or more",
            f"Ямар ч ордын загварын жин {MOVED:g}-аас илүү хөдлөөгүй",
        )
    english, mongolian = [], []
    for item in [*moved, *barren]:
        label = str(item["label"])
        # Three decimals, so a change of at least MOVED always shows.
        span = (
            f"{_fraction(item['relative_weight'], 3)} → "
            f"{_fraction(item['drilled_relative_weight'], 3)}"
        )
        english.append(f"{label} {span}")
        mongolian.append(f"{MODEL_MONGOLIAN.get(label, label)} {span}")
        hole = _text(item.get("hole_moving_most"))
        if hole:
            factor = factor_text(as_float(item.get("hole_moving_most_bayes_factor")))
            # The weight also moves with the surface readings the holes replace, so the hole is
            # named for its own Bayes factor, not as the cause of the whole change.
            english[-1] += f" ({hole} moved its Bayes factor most, x{factor} against barren ground)"
            mongolian[-1] += (
                f" ({hole} түүний Байесийн факторыг хамгийн их хөдөлгөсөн, хүдэржилтгүй "
                f"чулуулгийн эсрэг x{factor})"
            )
    before, after = _text(row.get("leading_label")), _text(row.get("drilled_leading_label"))
    if after and after != before:
        english.append(f"leading model {before or '-'} → {after}")
        mongolian.append(
            f"тэргүүлэх загвар {MODEL_MONGOLIAN.get(before, before) or '-'} → "
            f"{MODEL_MONGOLIAN.get(after, after)}"
        )
    return "Weights moved: " + "; ".join(english), "Жин хөдөлсөн: " + "; ".join(mongolian)


def _drilled_words(row: Mapping[str, Any], weights: Sequence[Mapping[str, Any]]) -> Words:
    """What the holes drilled in an area changed, in English and Mongolian: the kinds they read,
    the surface readings those replace and which models' weights moved, or why the area is
    ranked before drilling."""

    if not _text(row.get("ranked_on")):
        return NOT_READ
    ranked = _ranked_on_words(row)
    if not math.isfinite(as_float(row.get("drilled_value_mean_usd"))):
        return ranked
    added, replaced = _added_words(row), _replaced_words(row)
    moves = _moves_words(row, weights)
    english = [f"Holes read {added[0]}."]
    mongolian = [f"Цооногууд уншсан: {added[1]}."]
    if replaced[0]:
        english.append(f"Replaced {replaced[0]}.")
        mongolian.append(f"Орлуулсан: {replaced[1]}.")
    return " ".join([*english, f"{moves[0]}."]), " ".join([*mongolian, f"{moves[1]}."])


def _rank_before_words(row: Mapping[str, Any]) -> str:
    before, change = as_float(row.get("rank_before_drilling")), as_float(row.get("rank_change"))
    if not math.isfinite(before):
        return "-"
    if not change:
        return f"{int(before)} (=)"
    return f"{int(before)} ({'+' if change > 0 else ''}{int(change)})"


def _drilled_value_words(row: Mapping[str, Any]) -> str:
    """The value after drilling at each base rate and its decision, on the page; '-' where the
    area is ranked before drilling."""

    if not math.isfinite(as_float(row.get("drilled_value_mean_usd"))):
        return "-"
    values = " / ".join(_millions(row.get(f"drilled_value_mean_usd_{rate}")) for rate in BASE_RATES)
    decisions = " / ".join(_decision_words(row, f"drilled_decision_{rate}") for rate in BASE_RATES)
    return f"{values} ({decisions})"


def _prior_words(row: Mapping[str, Any]) -> Words:
    """Whether the weights the area is ranked on rest mostly on the priors, by their own
    divergence; where those are the weights after drilling, the surface's divergence follows,
    named as the surface's (audit RNK-01)."""

    share = as_float(row.get("kl_share_of_ceiling"))
    if not math.isfinite(share):
        return map_sheets.MISSING, map_sheets.MISSING
    if not _drilled_divergence(row):
        return _moved_words(share, _flagged(row.get("rests_on_prior")))
    after = as_float(row.get("drilled_kl_share_of_ceiling"))
    english, mongolian = _moved_words(after, _flagged(row.get("drilled_rests_on_prior")))
    surface = "rests mostly on the priors" if _flagged(row.get("rests_on_prior")) else "moved"
    surface_mn = (
        "ихэвчлэн өмнөх таамаглалд тулгуурласан"
        if _flagged(row.get("rests_on_prior"))
        else "хөдөлсөн"
    )
    return (
        f"after drilling, as ranked: {english}; the surface's weights before it: {surface} "
        f"({share:.0%})",
        f"өрөмдлөгийн дараа, эрэмбэлсэн жингээр: {mongolian}; өрөмдлөгөөс өмнөх гадаргын жин: "
        f"{surface_mn} ({share:.0%})",
    )


def _moved_words(share: float, flagged: bool) -> Words:
    moved = f"{share:.0%} of the most it could move"
    if flagged:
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
    per = as_float(row.get("best_information_per_cost"))
    value = _millions(row.get("best_value_of_information_usd"))
    cost = f"{as_float(row.get('best_hole_cost_usd')) / 1e3:,.0f}"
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

    number = as_float(value)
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
    kept = as_float(summary.get("leading_model_kept"))
    if math.isfinite(kept):
        english += f" Its leading deposit model stays the leading one in {_share(kept)} of draws."
        mongolian += f" Тэргүүлэх ордын загвар нь түүврийн {_share(kept)}-д тэргүүлсээр байна."
    return english, mongolian
