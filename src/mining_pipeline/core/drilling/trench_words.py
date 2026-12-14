"""The plain words of a trench programme: why a ground has the trenches it has along its strike
(``count_reason``), why a ground whose best trench would settle nothing is not proposed, why each
trench is proposed and what it would settle (``purpose``), and where a trench stands among its
ground's trenches along the strike. They read the rows and ground records
:func:`~mining_pipeline.core.drilling.trench_design.design_trenches` writes, as written or as read
back, and the search settings, and change none of them."""

from __future__ import annotations

import math

import numpy as np

from mining_pipeline.core.datasets.values import as_float
from mining_pipeline.core.drilling.information import information_words
from mining_pipeline.core.drilling.trench_grounds import (
    DEPOSIT_BODY_GROUND,
    NEAR_MISS_GROUND,
    TARGET_GROUND,
)
from mining_pipeline.core.drilling.trench_settings import TrenchSearch

__all__ = [
    "COUNT_RULES",
    "along_strike_words",
    "count_words",
    "purpose",
    "settles_nothing",
]


def count_words(record: dict, search: TrenchSearch, *, shared=None) -> str:
    """Why a trenched ground has the trenches it has, in plain words: its strike length, the
    stations along it at the spacing, the trenches taken, whether they are enough to test its
    continuity along strike (``continuity_trenches``), the rule that ended the count
    (:data:`COUNT_RULES`) and why, and any trench the continuity floor took that the share of the
    first would not have."""

    if shared is not None:
        return f"its best trench is {shared['trench_id']}, which another ground's trench already is"
    count = record.get("_count") or {}
    trenches = int(count.get("trenches") or 1)
    if record.get("strike_deg") is None:
        return "no strike is known, so it is crossed by one trench, which tests its width"
    if "stop" not in count:
        return "one trench across it"
    spacing = float(count.get("spacing_m") or search.strike_spacing_m)
    length = float(record.get("strike_length_m") or 0.0)
    enough = search.continuity_trenches
    share = float(count.get("share_nats") or 0.0)
    laid = (
        f"{trenches} trenches {spacing:g} m apart along its {length:.0f} m strike length"
        if trenches > 1
        else f"one trench across its {length:.0f} m strike length"
    )
    tested = (
        f"enough to test its continuity along strike (at least {enough})"
        if trenches >= enough
        else f"too few to test its continuity along strike (at least {enough}), so it tests its "
        "width only"
    )
    refused = count.get("refused") or {}
    refusals = (
        "; at the stations refused: "
        + ", ".join(f"{n} {_station_refusal(key)}" for key, n in sorted(refused.items()))
        if refused
        else ""
    )
    stop = count["stop"]
    if stop == "no station":
        why = f"no line {spacing:g} m along strike from its first trench still crosses it"
    elif stop in ("stations refused", "every station taken"):
        others = int(record.get("stations") or 1) - 1
        state = (
            "refused" if stop == "stations refused" else "taken or refused" if refused else "taken"
        )
        why = (
            f"the one other station where a line crosses it is {state}"
            if others == 1
            else f"every one of the {others} other stations where a line crosses it is {state}"
        )
    elif stop in ("minimum", "share"):
        following = count["next"]
        bar = (
            f"below the {search.minimum_information_nats:g} nats a trench must add"
            if stop == "minimum"
            else f"under the {share:.4f} nats a trench beyond the continuity floor must add, "
            f"{search.minimum_share_of_first:g} of the {float(count['first_nats']):.4f} nats its "
            "first tells alone"
        )
        why = (
            f"the next trench, {following['along_strike_m']:+.0f} m along strike from its first, "
            f"would add {following['nats']:.4f} nats (standard error {following['se']:.4f}) to "
            + ("what the first tells" if trenches == 1 else f"what the {trenches} before it tell")
            + f", {bar}"
        )
    elif stop == "cap":
        why = f"designs.trenches.maximum_per_ground allows {search.maximum_per_ground}"
    elif stop == "budget":
        why = (
            f"the next would take the programme past its budget of USD "
            f"{float(search.budget_usd or 0.0):,.0f} (USD {float(count.get('spent') or 0.0):,.0f} "
            "already)"
        )
    else:
        same = count["same"]
        why = (
            f"the next would lie within a grid cell of {same.get('trench_id') or same['design_id']}"
            ", another trench of the programme"
        )
    floor = [row for row in count.get("floor") or () if row.get("programme")]
    taken = (
        "; "
        + ", ".join(f"{row['trench_id']} ({float(row['_added'].nats):.4f} nats)" for row in floor)
        + (" is" if len(floor) == 1 else " are")
        + f" taken for the continuity floor, though under the {share:.4f} nats a trench beyond "
        "it must add"
        if floor
        else ""
    )
    if stop not in ("no station", "cap", "budget", "same"):
        taken += refusals
    rule = COUNT_RULES["floor" if floor and stop in _FLOOR_STOPS else stop]
    return f"{laid}, {tested}; the count ends {rule}: {why}{taken}"


#: The rule that ended a ground's count of trenches along its strike, as ``count_reason`` names
#: it, by the reason the count stopped. A count the continuity floor raised, by taking a trench
#: that adds under the share of the first, ends at the floor where the share or the stations then
#: stopped it (:data:`_FLOOR_STOPS`); a count whose trenches each clear the share ends at the share.
COUNT_RULES = {
    "floor": "at the continuity floor",
    "share": "at the share of the first",
    "no station": "with the stations exhausted",
    "stations refused": "with the stations exhausted",
    "every station taken": "with the stations exhausted",
    "minimum": "at the minimum information",
    "cap": "at the maximum per ground",
    "budget": "at the budget",
    "same": "at another trench",
}

#: The stops after which a count the continuity floor raised is said to end at the floor; a
#: declared cap or budget, a trench already taken, or a next trench settling nothing keeps its own
#: name.
_FLOOR_STOPS = ("share", "every station taken", "stations refused")


def _station_refusal(key: str) -> str:
    """A station's refused line, in words."""

    words = {
        "too_long": "too long",
        "outside_boundary": "leaving the licence or the analysis extent",
        "off_terrain": "off the terrain",
        "too_steep": "with nothing in the ground it can dig",
        "in_no_go": "crossing a no-go area",
        "beyond_track": "too far from a track",
        "unreachable": "where no vehicle reaches",
        "misses the body": "reading none of the body's own columns",
    }
    return words.get(key, key)


def settles_nothing(row: dict, search: TrenchSearch) -> str:
    """Why a ground's best trench is not proposed, in plain words."""

    return (
        f"its best trench ({row['design_id']}, {row['length_m']:.0f} m at azimuth "
        f"{row['azimuth_deg']:.0f}) would settle nothing in the models: its channel samples are "
        + information_words(
            row["information_gain_nats"], ".4f", error=row["information_gain_se_nats"]
        )
        + f", below the {search.minimum_information_nats:g} nats a proposed trench must tell, "
        f"and it crosses target in {row['crossing_fraction']:.2f} of the plausible models"
    )


def purpose(row: dict, record: dict, interpretations: dict | None = None) -> str:
    """Why a trench is proposed and what it would settle, in plain words; its information gain
    is worded against the ``interpretations`` (their prior ``entropy`` and number of ``groups``,
    ``information.information_words``) where given."""

    kind, ground = record["ground_kind"], record["ground_id"]
    top = record.get("persistence_max_in_reach") or 0.0
    if kind == TARGET_GROUND:
        what = (
            f"target volume {ground}, which reaches the ground (persistence up to {top:.2f} there)"
        )
    elif kind == NEAR_MISS_GROUND:
        named = (
            f"undecided volume {record['holds']} ({ground})"
            if record.get("ground_status") == "undecided" and record.get("holds")
            else f"near miss {ground}"
        )
        what = (
            f"{named}, ground whose persistence came near the bar without clearing it (up to "
            f"{top:.2f} within the trench's reach); NOT A TARGET"
        )
    else:
        what = (
            f"shared anomaly {ground}, shallow ground where "
            f"{str(record.get('families') or '').replace('; ', ' and ')} argue for a "
            f"target (mean belief up to {(record.get('belief_max_in_reach') or 0.0):.2f}); NOT A "
            "TARGET"
        )
    strike = row.get("strike_deg")
    across = (
        f"laid at azimuth {row['azimuth_deg']:.0f}, {row['angle_to_strike_deg']:.0f} degrees from "
        f"the strike {strike:.0f} of the {row['strike_source']}"
        if strike is not None and np.isfinite(float(strike))
        else f"laid at azimuth {row['azimuth_deg']:.0f} ({row['orientation']}; no strike is known)"
    )
    along = along_strike_words(row, record, interpretations)
    if kind == DEPOSIT_BODY_GROUND:
        from mining_pipeline.core.drilling.body_trenches import body_purpose

        return body_purpose(row, record, across, interpretations) + (f" {along}" if along else "")
    settle = (
        f"it crosses target in {row['crossing_fraction']:.2f} of the plausible models (expected "
        f"{row['expected_target_m']:.1f} m of target) and its channel samples are "
        + information_words(row["information_gain_nats"], **(interpretations or {}))
    )
    return f"Tests {what}; {across}; {settle}." + (f" {along}" if along else "")


def along_strike_words(row: dict, record: dict, interpretations: dict | None = None) -> str:
    """Where a programme trench stands among its ground's trenches along the strike, and what it
    adds to those chosen before it, in plain words; nothing for a ground with one trench.
    ``row`` is its row of ``Trench_Designs.csv`` and ``record`` its ground's of
    ``Trench_Grounds.csv``, as written or as read back; ``interpretations`` as :func:`purpose`
    takes them."""

    ids = [name for name in str(record.get("programme_trenches") or "").split("; ") if name]
    place = as_float(row.get("ground_trench"))
    if not math.isfinite(place) or len(ids) < 2 or str(row.get("programme")).lower() != "true":
        return ""
    number = int(place)
    ground, first = row.get("region_id"), record.get("programme_trench")
    if number == 1:
        return (
            f"It is the first chosen of the {len(ids)} trenches across {ground} along its strike "
            f"(in their order along it: {', '.join(ids)}), which together test its continuity "
            "along strike as well as its width."
        )
    added = information_words(
        row.get("added_information_nats"),
        error=row.get("added_information_se_nats"),
        what="the competing interpretations beyond what those trenches give",
        **(interpretations or {}),
    )
    return (
        f"It is trench {number} of the {len(ids)} across {ground} along its strike, laid parallel "
        f"to {first} {float(row['along_strike_m']):+.0f} m along the strike from it, to test the "
        f"ground's continuity; given the trenches chosen before it there, its channel samples "
        f"are {added}."
    )
