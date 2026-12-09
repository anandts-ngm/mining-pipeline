"""A drawn hole's class and value in a drill design package, from its row of the
``drilling.hole-value`` run the package was given: the words of its design page and summary, its
value at each base rate, and the design table's class column.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np

from mining_pipeline.core.drilling.package_models import num
from mining_pipeline.products.drill_package_contingent import contingent_role
from mining_pipeline.products.hole_value import (
    at_base_rates,
    information_usd,
    rig_days_brief,
    rig_time_words,
)

if TYPE_CHECKING:
    from mining_pipeline.core.drilling.package_scene import PackageScene

__all__ = [
    "CLASS_NOTE",
    "RIG_DAYS_NOTE",
    "RIG_TIME_COLUMNS",
    "VALUE_FIELDS",
    "class_cell",
    "rate_words",
    "value_brief",
    "value_of",
    "value_words",
]


#: A drawn hole's class and value as the design table and the collars name them, each from its
#: row of the ``drilling.hole-value`` run the package was given.
VALUE_COLUMNS = {
    "hole_class": "hole_class",
    "target_tested": "target",
    "target_value_mean_usd": "target_value_mean_usd",
    "target_value_p10_usd": "target_value_p10_usd",
    "target_value_p90_usd": "target_value_p90_usd",
    "value_of_information_usd": "value_of_information_usd",
    "information_target": "information_target",
    "hole_cost_usd": "hole_cost_usd",
}
#: A drawn hole's time on each of the company's rigs, in words and by rig (JSON), where the
#: hole-value run timed its holes from a drillhole database's shift reports; a package given a run
#: that timed none carries neither column.
RIG_TIME_COLUMNS = ("rig_time", "rig_time_by_rig")
#: ``VALUE_COLUMNS``, the rig times and the other drawn holes whose value of information is of
#: the same target (``package_scene.value_alternatives``).
VALUE_FIELDS = (*VALUE_COLUMNS, *RIG_TIME_COLUMNS, "value_alternatives")


#: The classes a package names; a hole the hole values class otherwise carries its value with no
#: class, as the package names no hole as not worth drilling.
NAMED_CLASSES = ("resource", "exploration")
#: What the design table page's class column holds, under its table.
CLASS_NOTE = (
    "Class: a resource hole tests a target valued as a go; an exploration hole will show more than "
    "it costs, or opens the economic contingent plan. The target's mean value with its P10-P90, "
    "the value of the hole's information with the target it is about and its cost, in USD M. The "
    "values of holes about the same target are alternatives, not a sum."
)
#: What the class column's days on each rig are, under the table, where the holes were timed.
RIG_DAYS_NOTE = (
    "Days on each rig: drilling at the rig's pooled rate measured from the company's shift "
    "reports, and moving onto the hole (Methods; the CSV gives the measured range)."
)


def value_of(d: dict) -> dict[str, Any]:
    """A drawn hole's class and value (``VALUE_FIELDS``), or nothing without hole values; the
    class is left empty unless it is one the package names (``NAMED_CLASSES``)."""

    value = d["row"].get("value")
    if not isinstance(value, dict):
        return {}
    found = {name: value.get(key) for name, key in VALUE_COLUMNS.items()}
    found |= {key: value[key] for key in RIG_TIME_COLUMNS if key in value}
    if found["hole_class"] not in NAMED_CLASSES:
        found["hole_class"] = ""
    return {**found, "value_alternatives": "; ".join(d.get("value_alternatives", ()))}


def _text(value) -> bool:
    """Whether a design-table cell holds text: the table's empty cells read back as NaN."""

    return isinstance(value, str) and bool(value)


def usd_m(value) -> str:
    number = num(value)
    return f"{number / 1e6:,.1f}" if np.isfinite(number) else "-"


def about(value) -> str:
    target = value.get("information_target")
    return f" about {target}" if isinstance(target, str) else ""


def value_words(value: dict[str, Any]) -> str:
    """A drawn hole's class and value: the target it tests with its value (mean, P10-P90), the
    value of what the hole will show about the target it learns about against its cost, and the
    other drawn holes whose value is of that target, which are its alternatives. A hole of no
    class the package names carries its value with no class."""

    tested = value.get("target_tested")
    low, high = usd_m(value["target_value_p10_usd"]), usd_m(value["target_value_p90_usd"])
    # A target worth nothing in most outcomes and much in a few has a mean above its P90; a
    # range 'USD 0.0-0.0 M' beside a mean of millions read as an error.
    spread = (
        "P10-P90 not recorded"
        if "-" in (low, high)
        else f"P10-P90 USD {low}-{high} M"
        if low != high
        else f"P10 and P90 both USD {low} M: the mean comes from the rarer outcomes above the P90"
    )
    target = (
        f"it tests {tested}, valued at a mean of USD {usd_m(value['target_value_mean_usd'])} M "
        f"({spread})"
        if _text(tested)
        else "its predicted interval lies in no valued target"
    )
    learn = (
        f"the value of what it will show{about(value)} is "
        f"{information_usd(value['value_of_information_usd'], millions=True)} against its cost "
        f"of USD {num(value['hole_cost_usd']) / 1e3:,.0f} k"
    )
    others = [name for name in str(value.get("value_alternatives") or "").split("; ") if name]
    alternatives = (
        f" Its value and {'that' if len(others) == 1 else 'those'} of {', '.join(others)} are of "
        "the same target: they are alternatives, not a sum."
        if 0 < len(others) <= 3
        else f" Its value and those of the {len(others)} other drawn holes valued on the same "
        "target are alternatives, not a sum."
        if others
        else ""
    )
    label = {"resource": "Resource hole: ", "exploration": "Exploration hole: "}.get(
        str(value.get("hole_class") or ""), ""
    )
    sentence = f"{target}; {learn}."
    # Worded again from the hole-value run's record of each rig, so a package drawn again words
    # it as the code now does; the run's own words where it wrote no record.
    timed = rig_time_words(value.get("rig_time_by_rig")) or (
        value["rig_time"] if _text(value.get("rig_time")) else ""
    )
    rigs = (
        f" Time on the company's rigs, at their rates measured from the shift reports: {timed}."
        if timed
        else ""
    )
    return (label + sentence if label else sentence[0].upper() + sentence[1:]) + alternatives + rigs


def _flip_words(row: dict[str, Any], rate: str) -> str:
    """What a mineralised log alone would need of the target a hole learns about to turn its
    decision to a go at one base rate (``information_value._flip``), in words; nothing for a
    run made before it was recorded."""

    if f"information_flip_p_deposit_now_{rate}" not in row:
        return ""
    now = num(row.get(f"information_p_deposit_now_{rate}"))
    flip = num(row.get(f"information_flip_p_deposit_now_{rate}"))
    worth = num(row.get(f"information_flip_value_mean_now_usd_{rate}"))
    chance = f"its chance of a deposit is {now:.3f}" if np.isfinite(now) else ""
    if row.get(f"target_decision_{rate}") == "go":
        turned = "the target is a go now"
    elif not np.isfinite(flip):
        turned = "no chance of a deposit would let one mineralised log turn its decision to a go"
    elif np.isfinite(now) and flip <= now * (1 + 1e-9):
        turned = "a mineralised log alone turns its decision to a go"
    else:
        turned = (
            f"a mineralised log alone would turn its decision to a go only at a chance of "
            f"{flip:.3f} or more (a mean value of USD {usd_m(worth)} M)"
        )
    return "; ".join(part for part in (chance, turned) if part)


def rate_words(value: dict[str, Any], base_rate: str | None = None) -> str:
    """A drawn hole's value of information at each published base rate its hole-value run valued
    it at (``hole_value.at_base_rates``), the rate its class of record is taken at named, each
    with the target's chance of a deposit and the least chance at which a mineralised log alone
    would turn the decision on the target to a go (the review of 9 December 2026: a value of
    nought says nothing of how far the decision is from changing). Empty for a run made before
    the two rates."""

    parts = []
    for item in at_base_rates(value, "hole_class"):
        rate = item["rate"]
        named = item["class"] if item["class"] in NAMED_CLASSES else ""
        head = f"at the {rate} base rate" + (" (of record)" if rate == base_rate else "")
        worth = information_usd(item["value_of_information_usd"], millions=True)
        flipped = _flip_words(value, rate)
        parts.append(
            f"{head}, value of information {worth}"
            + (f", {named} hole" if named else "")
            + (f"; {flipped}" if flipped else "")
        )
    if not parts:
        return ""
    sentence = "; ".join(parts) + "."
    return sentence[0].upper() + sentence[1:]


def value_brief(value: dict[str, Any]) -> str:
    """A drawn option's class and value in a few words, for the summary's list of options."""

    kind = f"{value['hole_class']} hole, " if _text(value.get("hole_class")) else ""
    return (
        f"{kind}value of information{about(value)} "
        f"{information_usd(value['value_of_information_usd'], millions=True)}"
    )


def class_cell(S: PackageScene, r) -> str:
    """The design table page's class column for the design-table row ``r``: its class where it
    has one the package names, the target it tests with that target's mean and P10-P90, the
    value of its information with the target it is about and its alternatives, and its cost; a
    hole drawn because a contingent plan names it, with no value, says only that."""

    if not np.isfinite(num(r.get("value_of_information_usd"))):
        named = contingent_role(S, {"design_id": str(r["design_id"])})
        return "in the contingent plan" if named else ""
    tested = (
        f"{r['target_tested']} {usd_m(r['target_value_mean_usd'])} "
        f"({usd_m(r['target_value_p10_usd'])}-{usd_m(r['target_value_p90_usd'])}); "
        if _text(r.get("target_tested"))
        else ""
    )
    others = (
        str(r.get("value_alternatives") or "").split("; ")
        if _text(r.get("value_alternatives"))
        else []
    )
    # As on the design page, more than three alternatives are counted rather than named: valued
    # on the realisations every drawn hole shares one target, and naming them all filled pages.
    alternatives = (
        f", alternatives {', '.join(others)}"
        if 0 < len(others) <= 3
        else f", alternatives: {len(others)} other drawn holes of the same target"
        if others
        else ""
    )
    rigs = rig_days_brief(r.get("rig_time_by_rig"))
    return (
        (f"{r['hole_class']}; " if _text(r.get("hole_class")) else "")
        + f"{tested}information {usd_m(r['value_of_information_usd'])}{about(r)}{alternatives}"
        + f"; cost {num(r['hole_cost_usd']) / 1e6:,.2f}"
        + (f"; days {rigs}" if rigs else "")
    )
