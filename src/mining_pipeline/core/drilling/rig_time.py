"""How long a hole would take on each of the company's rigs, from the company's own shift reports.

A drillhole database run keeps the shift reports of the holes it records (``drilling.database``,
``csv/Shift_Reports.csv``): for each shift the rig as the crew wrote it, the date, the shift's
name and the depths the shift drilled from and to. Rates are measured from them alone.

A rig's rate is measured hole by hole, as the depth the hole advanced between its first and its
last recorded shift on that rig over the shifts that elapsed between them, both counted. The
shifts are counted on the calendar, every declared shift of every day, whether or not it has a
row, because a proposed hole's time on a rig is calendar time: it holds the shifts lost to
casing, repairs, standby and moving that a shift's own metres leave out. Counting the depth
advanced rather than adding the metres of the rows keeps a missing row from biasing the rate: the
depth the missing shift reached is recorded at the next shift, and the elapsed shifts hold it.
Metres drilled before a hole's first recorded shift or after its last lie outside both the metres
and the shifts counted. A rig's central rate is pooled over its holes (all the depth advanced
over all the shifts elapsed), so a hole counts by its time and a short record by little; the
measured range is that of its slowest and fastest hole.

A move is the whole shifts between one hole's last recorded shift and the next hole's first on
the same rig. It is measured only where nothing of either hole was drilled in the gap: the next
hole's first shift starts at its collar and the earlier hole's last shift reaches the length the
database gives it. A move that shares a shift with drilling is inside that hole's time already.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from typing import Any, Self

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from mining_pipeline.core.drilling.contracts import Rig

__all__ = [
    "HOLE_COLUMNS",
    "METHOD",
    "MOVE_COLUMNS",
    "SHIFT_COLUMNS",
    "TOTALS",
    "Measured",
    "RigRate",
    "RigTimeSpec",
    "capacity",
    "hole_time",
    "measure",
    "programme_totals",
]


class RigTimeSpec(BaseModel):
    """Where a hole's time on each of the company's rigs is measured from and what it is
    measured against.

    ``equipment`` is the company's rig file (each rig's capacity by core size and its wireline
    rope, ``contracts.Rig``). ``shift_table`` is the name the database gives its drilling-shift
    rows (``Shift_Reports.csv``'s ``table``); its other tables, casing among them, are not read.
    ``shifts`` names a day's shifts as the reports write them, in the order they are worked.
    ``rigs`` maps each rig of the equipment file to the names the reports write for it, and
    ``left_out`` every other name the reports write to why its rows are not read; a name the
    reports write that neither names is refused, so no row is dropped or credited to a rig
    unseen. ``basis`` says who said which name is which rig.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    equipment: str = Field(min_length=1)
    shift_table: str = Field(min_length=1)
    shifts: tuple[str, ...] = Field(min_length=1)
    rigs: dict[str, tuple[str, ...]] = Field(min_length=1)
    left_out: dict[str, str] = Field(default_factory=dict)
    basis: str = Field(min_length=1)

    @model_validator(mode="after")
    def names_once(self) -> Self:
        shifts = [name.strip() for name in self.shifts]
        if any(not name for name in shifts) or len(set(shifts)) != len(shifts):
            raise ValueError("rig_time.shifts names each shift of a day once")
        written = [name.strip() for names in self.rigs.values() for name in names]
        if any(not name for name in written) or any(not names for names in self.rigs.values()):
            raise ValueError("rig_time.rigs gives every rig the names its shift reports write")
        if len(set(written)) != len(written):
            raise ValueError("a name in rig_time.rigs is given to more than one rig")
        both = sorted(set(written) & {name.strip() for name in self.left_out})
        if both:
            raise ValueError(f"rig_time names {both} both as a rig's and as left out")
        if any(not str(why).strip() for why in self.left_out.values()):
            raise ValueError("rig_time.left_out says why each name's rows are left out")
        return self

    def rig_of(self) -> dict[str, str]:
        """Each name the reports write for a company rig, to that rig."""

        return {name.strip(): rig for rig, names in self.rigs.items() for name in names}

    def why_left_out(self) -> dict[str, str]:
        return {name.strip(): why for name, why in self.left_out.items()}


#: The method, each statement a reader needs to read the times; the judgements say so.
METHOD = (
    "Rates come only from the company's shift reports, as the drillhole database run records "
    "them. Each report's rig is read by the names the specification gives each company rig; "
    "rows with no rig, or a rig the specification leaves out (unverified, or no company rig), "
    "are not read, and are counted with the reason.",
    "A hole's rate on a rig is the depth it advanced from its first to its last recorded shift "
    "on that rig over the shifts that elapsed between them, both counted, every declared shift "
    "of every day whether or not it has a row (judgement: a proposed hole's time is calendar "
    "time, which holds the shifts lost to casing, repairs, standby and moving that a shift's own "
    "metres leave out). The first and last shifts count whole, so a hole's time holds the "
    "setting up and closing that share those shifts with drilling.",
    "A hole whose shifts do not cover its whole length is measured over the stretch its shifts "
    "span: metres drilled before its first recorded shift or after its last are left out with "
    "the time they took, and metres inside the stretch that no row records count with the "
    "shifts that elapsed while they were drilled, since the next shift records the depth they "
    "reached. Each hole's stretch, the metres outside it and the metres inside it with no row "
    "are recorded. A hole whose stretch holds a row of another rig, or of a rig not read, is "
    "not measured, since some of its depth may be that rig's.",
    "A rig's central rate is pooled over its measured holes, all the depth advanced over all the "
    "shifts elapsed, so a hole counts by its time; the measured range is that of its slowest and "
    "fastest hole (judgement: with a few holes a rig, their extremes state the spread more "
    "honestly than a fitted interval). A hole's shifts are its length over the rate, its days "
    "its shifts over the shifts of a day.",
    "The rate is taken as the same at every depth and in every ground the rig meets (judgement: "
    "the few holes a rig drilled cannot separate depth from ground); a hole deeper than the "
    "deepest shift measured on a rig says so, as its rate is carried beyond what was measured.",
    "A move is the whole shifts between one hole's last recorded shift and the next hole's first "
    "on the same rig, measured only where nothing of either hole was drilled in the gap (the "
    "next hole's first shift starts at its collar and the earlier hole's last shift reaches the "
    "length the database gives it); a move that shares a shift with drilling is inside that "
    "hole's time already. Each hole adds the rig's mean move with the range of the moves "
    "measured, and a programme one move a hole, onto its collar (judgement).",
    "A rig drills a hole only to its capacity at the hole's core size, within its wireline rope "
    "and its inclinations (the equipment file); where the drill calculation declares no core "
    "size, the rig's most conservative capacity stands. A hole beyond a rig's capacity takes no "
    "time on it, and says so.",
)


@dataclass(frozen=True)
class RigRate:
    """What a rig's measured holes give: its pooled rate a shift with the slowest and fastest
    hole's, the deepest shift measured on it and its measured moves (in shifts)."""

    rig: str
    holes: int
    metres: float
    shifts: int
    metres_per_shift: float
    slowest_metres_per_shift: float
    slowest_hole: str
    fastest_metres_per_shift: float
    fastest_hole: str
    median_metres_per_shift: float
    deepest_m: float
    deepest_hole: str
    sizes: tuple[str, ...]
    moves: int
    move_shifts: float | None
    move_shifts_min: float | None
    move_shifts_max: float | None

    def record(self, shifts_per_day: int) -> dict[str, Any]:
        return asdict(self) | {
            "sizes": list(self.sizes),
            "metres_per_day": self.metres_per_shift * shifts_per_day,
            "slowest_metres_per_day": self.slowest_metres_per_shift * shifts_per_day,
            "fastest_metres_per_day": self.fastest_metres_per_shift * shifts_per_day,
        }


@dataclass(frozen=True)
class Measured:
    """The rates measured from one database run's shift reports.

    ``holes`` holds each hole's stretch on each rig with its rate, or why it is not measured;
    ``moves`` each pair of consecutive holes on a rig with the gap between them and whether it
    is a measured move; ``left_out`` every drilling-shift row not read with its reason;
    ``other_tables`` how many rows of each other table were not read; ``rates`` each rig's
    rate."""

    shifts_per_day: int
    rows: int
    holes: pd.DataFrame
    moves: pd.DataFrame
    left_out: pd.DataFrame
    other_tables: dict[str, int]
    rates: dict[str, RigRate]

    def left_out_by_reason(self) -> dict[str, int]:
        if not len(self.left_out):
            return {}
        return {str(k): int(v) for k, v in self.left_out["reason"].value_counts().items()}


def _covered(intervals: Sequence[tuple[float, float]]) -> float:
    """The metres a set of depth intervals covers, each overlap once."""

    total, reach = 0.0, -math.inf
    for start, end in sorted(intervals):
        start = max(start, reach)
        if end > start:
            total += end - start
        reach = max(reach, end)
    return total


#: The columns of a database's shift reports that rig time reads.
SHIFT_COLUMNS = ("hole_id", "table", "rig", "date", "shift", "from_m", "to_m")


def _read(shifts: pd.DataFrame, spec: RigTimeSpec) -> tuple[pd.DataFrame, dict[str, int]]:
    """Every drilling-shift row with its company rig (``rig``, empty where it has none), the
    index of its shift on the calendar (``slot``) and why it is not read (``reason``, empty
    where it is); and how many rows of each other table there are. A rig or shift name the
    specification does not give is refused."""

    missing = sorted(set(SHIFT_COLUMNS) - set(shifts.columns))
    if missing:
        raise ValueError(f"the shift reports have no {missing} column, which rig time reads")
    tables = shifts["table"].astype("string").fillna("").str.strip()
    other = {str(k): int(v) for k, v in tables[tables != spec.shift_table].value_counts().items()}
    rows = shifts[(tables == spec.shift_table).to_numpy(bool)].reset_index(drop=True)
    if not len(rows):
        raise ValueError(f"the shift reports hold no '{spec.shift_table}' rows")
    written = rows["rig"].astype("string").fillna("").str.strip()
    named, why = spec.rig_of(), spec.why_left_out()
    unknown = sorted(set(written) - set(named) - set(why) - {""})
    if unknown:
        raise ValueError(
            f"the shift reports write the rigs {unknown}, which rig_time neither gives to a "
            "company rig (rigs) nor leaves out with a reason (left_out)"
        )
    shift = rows["shift"].astype("string").fillna("").str.strip()
    order = {name.strip(): i for i, name in enumerate(spec.shifts)}
    strange = sorted(set(shift) - set(order) - {""})
    if strange:
        raise ValueError(
            f"the shift reports name the shifts {strange}, which rig_time.shifts omits"
        )
    when = pd.to_datetime(rows["date"], format="ISO8601", errors="coerce")
    start = pd.to_numeric(rows["from_m"], errors="coerce")
    end = pd.to_numeric(rows["to_m"], errors="coerce")
    reason = np.select(
        [
            (written == "").to_numpy(bool),
            written.isin(list(why)).to_numpy(bool),
            (shift == "").to_numpy(bool),
            when.isna().to_numpy(bool),
            (start.isna() | end.isna()).to_numpy(bool),
            (end < start).to_numpy(bool),
        ],
        [
            "no rig written",
            [f"rig written as {name}: {why.get(name, '')}" for name in written],
            "no shift named",
            "no date",
            "no depths",
            "the shift ends above where it starts",
        ],
        default="",
    )
    days = when.map(lambda day: day.toordinal() if pd.notna(day) else -1)
    slot = np.where(
        days >= 0, days * len(order) + shift.map(order).fillna(0).astype(int).to_numpy(), -1
    )
    rows = rows.assign(
        rig_written=written.to_numpy(object),
        rig=written.map(named).fillna("").to_numpy(object),
        shift=shift.to_numpy(object),
        from_m=start,
        to_m=end,
        slot=slot,
        reason=reason,
    )
    return rows, other


def _when(slot: int, names: Sequence[str]) -> tuple[str, str]:
    day, shift = divmod(int(slot), len(names))
    return date.fromordinal(day).isoformat(), names[shift]


def _not_this_rig(rows: pd.DataFrame, rig: str, first: int, last: int, start, end) -> list[str]:
    """The rows of a hole not credited to ``rig`` that lie in its stretch on the rig, by their
    shift or their depths."""

    others = rows[rows["rig"] != rig]
    inside = ((others["slot"] >= first) & (others["slot"] <= last)) | (
        (others["from_m"] < end) & (others["to_m"] > start)
    )
    return [
        f"{row.rig_written or 'no rig'} {row.from_m:g}-{row.to_m:g} m"
        for row in others[inside.to_numpy(bool)].itertuples()
    ]


def _hole_rows(rows: pd.DataFrame, lengths: Mapping[str, float], names) -> pd.DataFrame:
    kept = rows[rows["reason"] == ""]
    found = []
    for (rig, hole), group in kept.groupby(["rig", "hole_id"], sort=True):
        first, last = int(group["slot"].min()), int(group["slot"].max())
        start, end = float(group["from_m"].min()), float(group["to_m"].max())
        recorded = _covered(list(zip(group["from_m"], group["to_m"], strict=True)))
        ordered = group.sort_values(["slot", "from_m"])
        # A row wholly above the one before it in calendar order was dated out of turn (a night
        # shift dated by the morning it ended, say), which can lengthen the stretch by a shift.
        backwards = int((ordered["to_m"].to_numpy()[1:] <= ordered["from_m"].to_numpy()[:-1]).sum())
        length = float(lengths.get(str(hole), math.nan))
        elapsed = last - first + 1
        advanced = end - start
        sizes = sorted(
            {str(v).strip() for v in group.get("size", pd.Series(dtype=object)).dropna()} - {""}
        )
        inside = _not_this_rig(rows[rows["hole_id"] == hole], str(rig), first, last, start, end)
        why = (
            "it advanced no depth"
            if advanced <= 0
            else f"its stretch holds rows not of the {rig}: {'; '.join(inside)}"
            if inside
            else ""
        )
        first_date, first_shift = _when(first, names)
        last_date, last_shift = _when(last, names)
        found.append(
            {
                "rig": str(rig),
                "hole_id": str(hole),
                "measured": not why,
                "not_measured_because": why,
                "first_date": first_date,
                "first_shift": first_shift,
                "last_date": last_date,
                "last_shift": last_shift,
                "first_slot": first,
                "last_slot": last,
                "from_m": start,
                "to_m": end,
                "advanced_m": advanced,
                "recorded_m": recorded,
                "unrecorded_in_stretch_m": max(advanced - recorded, 0.0),
                "length_m": length,
                "before_first_shift_m": start,
                "after_last_shift_m": max(length - end, 0.0) if math.isfinite(length) else math.nan,
                "shift_rows": len(group),
                "rows_out_of_depth_order": backwards,
                "elapsed_shifts": elapsed,
                "metres_per_shift": advanced / elapsed,
                "metres_per_day": advanced / elapsed * len(names),
                "sizes": "; ".join(sizes),
            }
        )
    return pd.DataFrame(found, columns=HOLE_COLUMNS)


#: The columns of each hole's stretch on a rig; ``Rig_Rates.csv`` gives all but the shifts'
#: places on the calendar (``first_slot``, ``last_slot``), which only order the holes.
HOLE_COLUMNS = (
    "rig", "hole_id", "measured", "not_measured_because", "first_date", "first_shift",
    "last_date", "last_shift", "first_slot", "last_slot", "from_m", "to_m", "advanced_m",
    "recorded_m", "unrecorded_in_stretch_m", "length_m", "before_first_shift_m",
    "after_last_shift_m", "shift_rows", "rows_out_of_depth_order", "elapsed_shifts",
    "metres_per_shift", "metres_per_day", "sizes",
)  # fmt: skip
#: The columns of each pair of consecutive holes on a rig.
MOVE_COLUMNS = (
    "rig", "from_hole", "to_hole", "last_shift", "next_shift", "gap_shifts", "measured",
    "not_measured_because",
)  # fmt: skip


def _move(before: Mapping[Any, Any], after: Mapping[Any, Any], names) -> dict[str, Any]:
    gap = int(after["first_slot"]) - int(before["last_slot"]) - 1
    length = float(before["length_m"])
    if gap < 0:
        why = "the two holes' shifts overlap on the rig"
    elif round(float(after["from_m"]), 1) > 0:
        why = (
            f"{after['hole_id']} has no recorded shift of 0-{after['from_m']:g} m, drilled in or "
            "before the gap"
        )
    elif not math.isfinite(length):
        why = (
            f"the database gives no length of {before['hole_id']}, so whether its last shift "
            "closed it is unknown"
        )
    elif round(float(before["to_m"]), 1) < round(length, 1):
        why = (
            f"{before['hole_id']}'s shifts end at {before['to_m']:g} m of its {length:g} m, so "
            "the rest was drilled in the gap"
        )
    else:
        why = ""
    return {
        "rig": before["rig"],
        "from_hole": before["hole_id"],
        "to_hole": after["hole_id"],
        "last_shift": " ".join(_when(int(before["last_slot"]), names)),
        "next_shift": " ".join(_when(int(after["first_slot"]), names)),
        "gap_shifts": gap,
        "measured": not why,
        "not_measured_because": why,
    }


def _moves(holes: pd.DataFrame, names) -> pd.DataFrame:
    found = []
    for _rig, group in holes.groupby("rig", sort=True):
        ordered = group.sort_values(["first_slot", "last_slot"]).to_dict("records")
        found += [_move(a, b, names) for a, b in zip(ordered, ordered[1:], strict=False)]
    return pd.DataFrame(found, columns=MOVE_COLUMNS)


def _rate(rig: str, holes: pd.DataFrame, moves: pd.DataFrame, rows: pd.DataFrame) -> RigRate:
    ordered = holes.sort_values(["metres_per_shift", "hole_id"])
    slowest, fastest = ordered.iloc[0], ordered.iloc[-1]
    deepest = rows["to_m"].idxmax()
    measured = moves.loc[moves["measured"].astype(bool), "gap_shifts"].astype(float)
    sizes = {s for text in holes["sizes"] for s in str(text).split("; ") if s}
    return RigRate(
        rig=rig,
        holes=len(holes),
        metres=float(holes["advanced_m"].sum()),
        shifts=int(holes["elapsed_shifts"].sum()),
        metres_per_shift=float(holes["advanced_m"].sum() / holes["elapsed_shifts"].sum()),
        slowest_metres_per_shift=float(slowest["metres_per_shift"]),
        slowest_hole=str(slowest["hole_id"]),
        fastest_metres_per_shift=float(fastest["metres_per_shift"]),
        fastest_hole=str(fastest["hole_id"]),
        median_metres_per_shift=float(holes["metres_per_shift"].median()),
        deepest_m=float(rows["to_m"].max()),
        deepest_hole=str(rows.at[deepest, "hole_id"]),
        sizes=tuple(sorted(sizes)),
        moves=len(measured),
        move_shifts=float(measured.mean()) if len(measured) else None,
        move_shifts_min=float(measured.min()) if len(measured) else None,
        move_shifts_max=float(measured.max()) if len(measured) else None,
    )


def measure(
    shifts: pd.DataFrame, spec: RigTimeSpec, lengths: Mapping[str, float] | None = None
) -> Measured:
    """Each company rig's rate and moves from a database run's shift reports (``shifts``, its
    ``Shift_Reports.csv``), with ``lengths`` the length the database gives each hole."""

    rows, other = _read(shifts, spec)
    names = [name.strip() for name in spec.shifts]
    holes = _hole_rows(rows, dict(lengths or {}), names)
    moves = _moves(holes, names)
    kept = rows[rows["reason"] == ""]
    measured = holes[holes["measured"].astype(bool)]
    rates = {
        rig: _rate(
            rig,
            measured[measured["rig"] == rig],
            moves[moves["rig"] == rig],
            kept[kept["rig"] == rig],
        )
        for rig in spec.rigs
        if (measured["rig"] == rig).any()
    }
    left = rows[rows["reason"] != ""]
    columns = [
        c
        for c in (
            "hole_id", "date", "shift", "rig_written", "from_m", "to_m", "drilled_m", "reason",
            "source_file", "source_sheet", "source_row",
        )
        if c in left
    ]  # fmt: skip
    return Measured(
        shifts_per_day=len(names),
        rows=len(rows),
        holes=holes,
        moves=moves,
        left_out=left[columns].reset_index(drop=True),
        other_tables=other,
        rates=rates,
    )


def capacity(rig: Rig, core_size: str | None) -> tuple[float, str]:
    """The deepest hole ``rig`` drills at ``core_size``, with what it rests on; with no size, its
    most conservative capacity over the sizes it is rated for."""

    if core_size:
        return rig.limit(core_size), f"{core_size} capacity within the wireline rope"
    least = min([*rig.capacities_m.values(), rig.wireline_rope_m])
    return float(least), "most conservative capacity, no core size declared"


def hole_time(
    length_m: float,
    inclination_deg: float,
    core_size: str | None,
    rig: Rig,
    rate: RigRate | None,
    shifts_per_day: int,
) -> dict[str, Any]:
    """A hole's time on ``rig``: its shifts and days of drilling at the rig's measured rate with
    the range of its slowest and fastest hole, the rig's mean move with the range of its
    measured moves, and their sum; or, where the rig cannot drill the hole or was never
    measured, no time and why."""

    deepest, basis = capacity(rig, core_size)
    found: dict[str, Any] = {
        "rig": rig.name,
        "core_size": core_size,
        "capacity_m": deepest,
        "capacity_basis": basis,
        "drillable": False,
        "beyond_measured_depth": False,
    }
    if not deepest:
        return found | {"note": f"the {rig.name} is rated for no {core_size} core"}
    if not length_m <= deepest:
        return found | {
            "note": f"{length_m:,.0f} m is beyond the {rig.name}'s {deepest:,.0f} m ({basis})"
        }
    if not rig.minimum_inclination_deg <= inclination_deg <= rig.maximum_inclination_deg:
        return found | {
            "note": f"its inclination of {inclination_deg:.0f} degrees is outside the "
            f"{rig.name}'s {rig.minimum_inclination_deg:.0f}-{rig.maximum_inclination_deg:.0f}"
        }
    if rate is None:
        return found | {
            "drillable": True,
            "note": f"no shift of the {rig.name} is measured, so it takes no time here",
        }
    rates = {
        "": rate.metres_per_shift,
        "_low": rate.fastest_metres_per_shift,
        "_high": rate.slowest_metres_per_shift,
    }
    moves = {"": rate.move_shifts, "_low": rate.move_shifts_min, "_high": rate.move_shifts_max}
    found |= {"drillable": True, "beyond_measured_depth": length_m > rate.deepest_m}
    for end, per_shift in rates.items():
        shifts, move = length_m / per_shift, moves[end]
        found |= {
            f"shifts{end}": shifts,
            f"days{end}": shifts / shifts_per_day,
            f"move_days{end}": move / shifts_per_day if move is not None else None,
            f"total_days{end}": (shifts + (move or 0.0)) / shifts_per_day,
        }
    notes = []
    if found["beyond_measured_depth"]:
        notes.append(
            f"deeper than the deepest shift measured on the {rig.name} ({rate.deepest_m:,.1f} m "
            f"in {rate.deepest_hole}): its rate is carried beyond what was measured"
        )
    if rate.move_shifts is None:
        notes.append(f"no move of the {rig.name} is measured, so no move is added")
    return found | {"note": "; ".join(notes)}


#: The sums a programme's time on a rig gives, each with its measured range.
TOTALS = ("shifts", "days", "move_days", "total_days")


def programme_totals(
    times: Sequence[tuple[str, Mapping[str, Mapping[str, Any]]]], rigs: Sequence[str]
) -> dict[str, dict[str, Any]]:
    """Each rig's time for a programme of holes (``times``: each hole's id and its times by rig,
    from ``hole_time``): the sums over the holes it can drill and was measured for, each with
    one move, and the holes it cannot drill or drills beyond its measured depth."""

    totals = {}
    for rig in rigs:
        timed = [by_rig[rig] for _, by_rig in times if by_rig[rig].get("days") is not None]
        found: dict[str, Any] = {
            "holes": len(times),
            "holes_timed": len(timed),
            "not_drillable": [hole for hole, by_rig in times if not by_rig[rig]["drillable"]],
            "beyond_measured_depth": [
                hole for hole, by_rig in times if by_rig[rig]["beyond_measured_depth"]
            ],
        }
        for name in TOTALS:
            for end in ("", "_low", "_high"):
                known = [float(t[f"{name}{end}"]) for t in timed if t[f"{name}{end}"] is not None]
                found[f"{name}{end}"] = sum(known) if known else None
        totals[rig] = found
    return totals
