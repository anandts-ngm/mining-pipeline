"""A licence owner's dated acceptances of what a magnetic campaign's production checks ask for.

A campaign that has not passed every production check stays ``PROVISIONAL_NON_SCORING``, and its
models are drawn for diagnosis only. A walking survey always stays so, because no walking
campaign is ever production-corrected. An owner may accept the licence's walking surveys for
decision use, once per licence, with the day of the decision and its basis. The campaign keeps
its status; the acceptance is recorded beside it in the record of each walked block only, so a
flown block, whose provisional status has other causes, is never covered, and the models'
decision basis quotes it.

A flown campaign's production checks can also rest on the owner's declarations, each with its
day and basis: that the sensor QA/QC was validated, that the readings' vertical reference was,
that lines shorter than the production rule are accepted, and a heading correction measured
from the survey's own readings (``checked_measured_heading_compensation``). A declaration says
what was established and on what evidence; the checks still apply it to the run's own readings.
Each declaration says which flights it covers (``declaration_coverage``): those flown on the UTC
days ``flights_from`` to ``flights_until``, so a flight added later is not covered and the check
it stands behind fails until a declaration covers it; or, deliberately, every flight of the
licence (``licence_wide: true``), as for an instrument validated for all its use. A declaration
naming neither, as every one made before 14 December 2026, still covers every flight, but the
run names the flights flown after the day it was made, which it cannot have reviewed.

An owner may also accept a licence's flown survey for decision use while it fails some of its
production checks (``checked_flown_decision_use``), naming each failing check accepted, such as
a drone survey flown without a base station, and the UTC days of the flights it was made for
(``flights_from`` to ``flights_until``). The campaign keeps its status; the acceptance is
recorded beside it in the record of each flown block only, with the result of every production
check (``production_checks``), whether the tie-line network is complete, and the first and last
UTC day of the campaign's flights (``campaign_flight_dates``). It covers a model only where every
check that failed is one it names and every flight of the campaign was flown within its days: a
flight added later needs an acceptance of its own, because the checks are the campaign's and a
new flight changes them. Levelling by tie lines is never accepted: without a base record it is
what removes the diurnal drift.

An incomplete tie-line network (``tie_line_network_complete`` false: a line no tie crosses, or a
block whose lines fall into parts no crossover joins) is not a production check, and the
levelling passes where it is only partly accepted, but an acceptance of a flown survey must name
it all the same. Without a base record the tie lines are the only control of the drift through
each flight. Each unjoined part is levelled about its own mean, so the level steps between the
parts are never measured, and a line no tie crosses keeps the drift it was flown with.
Microlevelling (decorrugation) smooths the steps between neighbouring lines without measuring a
level, so it is no evidence that the levels are right.

The area configuration (``magnetic_survey``), the campaign settings and the model support all
check these here; the module imports nothing from the project so the configuration can use it
without depending on the magnetic campaign.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date
from numbers import Real
from typing import Any

#: The only campaign status an acceptance covers. A ``DATA_GAP`` campaign lacks data its models
#: need, which no acceptance can supply.
ACCEPTED_CAMPAIGN_STATUS = "PROVISIONAL_NON_SCORING"
_FIELDS = ("accepted_on", "basis")
#: What a declaration behind a flown check may add to say which flights it covers.
_SCOPE_FIELDS = ("flights_from", "flights_until", "licence_wide")
#: A flown campaign's production checks: it is ``PRODUCTION`` only when every one passes. Each is
#: a key of the campaign's checks and of its inversion records' ``production_correction_checks``,
#: except ``platform_compensation``, which passes where the vendor's compensation was applied
#: (``vendor_platform_compensation``) or the licence's measured heading correction passed its
#: check (``measured_heading_compensation``).
PRODUCTION_CHECKS = (
    "geometry_valid",
    "sensor_qaqc_valid",
    "platform_compensation",
    "base_diurnal_coverage_complete",
    "tie_line_leveling_passed",
    "terrain_clearance_resolved",
)
#: The campaign check that says every line of every block is tied into one network
#: (``levelling.accept_levelling``). It is not a production check, but an acceptance of a flown
#: survey whose network is incomplete must name it.
TIE_LINE_NETWORK_CHECK = "tie_line_network_complete"
#: What a flown survey may be accepted for decision use without, each in the plain words a
#: model's decision basis quotes: three of the production checks and the tie-line network. An
#: acceptance holds and quotes them in this order, the production checks' with the network after
#: the levelling it qualifies.
FLOWN_ACCEPTABLE_CHECKS = {
    "platform_compensation": "platform compensation",
    "base_diurnal_coverage_complete": "base-station coverage of every reading",
    TIE_LINE_NETWORK_CHECK: "a complete tie-line network",
    "terrain_clearance_resolved": "a validated terrain clearance",
}
#: The production checks no acceptance of a flown survey covers, and why.
_FLOWN_REFUSED_CHECKS = {
    "tie_line_leveling_passed": (
        "without a base record, levelling by tie lines is what removes the diurnal drift, so a "
        "failed levelling is never accepted"
    ),
    "geometry_valid": (
        "lines shorter than the production rule are accepted by its own declaration, "
        "short_line_acceptance"
    ),
    "sensor_qaqc_valid": (
        "a validated sensor QA/QC is declared by its own declaration, sensor_qaqc_acceptance, "
        "and readings noisier than the limit are not accepted"
    ),
}
_FLOWN_FIELDS = ("accepted_on", "accepts", "flights_from", "flights_until", "basis")
#: The keys of an inversion record that state its campaign and the licence's acceptances of it.
#: A run reads them from the campaign as it now is, never from a record made with an earlier
#: numerical model.
CAMPAIGN_RECORD_KEYS = (
    "campaign_status",
    "production_correction_checks",
    "campaign_flight_dates",
    "provisional_decision_use",
    "flown_decision_use",
)
#: The fields of a measured heading compensation: those it must state, then those it may.
_HEADING_REQUIRED = (
    "accepted_on",
    "east_west_nt",
    "east_west_standard_error_nt",
    "north_south_uncertainty_nt",
    "tolerance_nt",
    "tolerance_basis",
    "valid_from",
    "valid_until",
    "basis",
    "limits",
)
_HEADING_OPTIONAL = ("north_south_nt",)


def _iso_day(value: object, field: str, name: str) -> str:
    try:
        valid = isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(f"{name} needs {field} as YYYY-MM-DD, not {value!r}")
    return str(value)


def _is_day(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _text(value: object, field: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} needs {field}")
    return value.strip()


def _number(value: object, field: str, name: str, *, positive: bool = False) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, Real)
        or not math.isfinite(value)
        or (positive and value <= 0)
    ):
        kind = "a positive number" if positive else "a finite number"
        raise ValueError(f"{name} needs {field} as {kind} of nT, not {value!r}")
    return float(value)


def checked_acceptance(value: object, name: str) -> dict[str, object] | None:
    """An owner's acceptance as ``{"accepted_on": YYYY-MM-DD, "basis": text}`` with, where it
    states which flights it covers, either ``flights_from`` and ``flights_until`` (UTC days, in
    order) or ``licence_wide: true``; ``None`` where none is declared. ValueError for one without
    a real day or a stated basis, with other fields, or with a scope stated by halves or both
    ways. A field given as ``None`` is taken as left out. ``name`` is the declaration's own name,
    which the errors quote."""

    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be an object with accepted_on and basis")
    unknown = sorted(str(key) for key in value if key not in (*_FIELDS, *_SCOPE_FIELDS))
    if unknown:
        raise ValueError(f"{name} has unknown fields: {', '.join(unknown)}")
    declaration: dict[str, object] = {
        "accepted_on": _iso_day(value.get("accepted_on"), "accepted_on", name),
        "basis": _text(value.get("basis"), "the basis of the acceptance", name),
    }
    days = [value.get(field) for field in ("flights_from", "flights_until")]
    licence_wide = value.get("licence_wide")
    if licence_wide is not None:
        if licence_wide is not True:
            raise ValueError(
                f"{name} names licence_wide only as true, a deliberate declaration for every "
                f"flight of the licence, not {licence_wide!r}"
            )
        if any(day is not None for day in days):
            raise ValueError(
                f"{name} is either limited to the days of its flights or licence_wide, not both"
            )
        declaration["licence_wide"] = True
    elif any(day is not None for day in days):
        if any(day is None for day in days):
            raise ValueError(f"{name} needs both flights_from and flights_until")
        flights_from = _iso_day(days[0], "flights_from", name)
        flights_until = _iso_day(days[1], "flights_until", name)
        if flights_until < flights_from:
            raise ValueError(
                f"{name} has flights_until {flights_until} before flights_from {flights_from}"
            )
        declaration.update(flights_from=flights_from, flights_until=flights_until)
    return declaration


def declaration_coverage(acceptance: Mapping, days: Sequence[str]) -> dict[str, Any]:
    """Which of the UTC ``days`` (``YYYY-MM-DD``) of the acquisitions a check judges a checked
    declaration covers.

    ``scope`` is ``flights`` for one limited to its days, which leaves the days outside them
    ``uncovered_days``; ``licence_wide`` for a deliberate declaration for every flight; and
    ``unscoped`` for one naming neither, which covers every day as such declarations always
    have. ``days_after_declaration`` are the days flown after the day it was made, which it
    cannot have reviewed, named for an unscoped declaration. ``covers`` is whether no day is
    left uncovered. A day that is not a ``YYYY-MM-DD`` day, an acquisition with no time, is
    outside every flight days' scope.
    """

    flown = sorted({str(day) for day in days})
    known = [day for day in flown if _is_day(day)]
    if "flights_from" in acceptance:
        scope = "flights"
        first, last = str(acceptance["flights_from"]), str(acceptance["flights_until"])
        uncovered = [day for day in flown if day not in known or not first <= day <= last]
    else:
        scope = "licence_wide" if acceptance.get("licence_wide") else "unscoped"
        uncovered = []
    after = (
        [day for day in known if day > str(acceptance["accepted_on"])]
        if scope == "unscoped"
        else []
    )
    return {
        "scope": scope,
        "days": flown,
        "uncovered_days": uncovered,
        "days_after_declaration": after,
        "covers": not uncovered,
    }


def checked_provisional_decision_use(value: object) -> dict[str, object] | None:
    """The acceptance of a licence's walking surveys for decision use (``checked_acceptance``),
    which covers every walking survey of the licence and so states no flights."""

    acceptance = checked_acceptance(value, "provisional_decision_use")
    if acceptance is not None and set(acceptance) - set(_FIELDS):
        raise ValueError(
            "provisional_decision_use covers the licence's walking surveys and names no flights"
        )
    return acceptance


def checked_flown_decision_use(value: object) -> dict[str, object] | None:
    """The acceptance of a licence's flown survey for decision use while it fails the checks
    named in ``accepts``, for the flights flown on the UTC days ``flights_from`` to
    ``flights_until``, as ``{"accepted_on": YYYY-MM-DD, "accepts": [check names],
    "flights_from": YYYY-MM-DD, "flights_until": YYYY-MM-DD, "basis": text}`` with the checks in
    the order of ``FLOWN_ACCEPTABLE_CHECKS``; ``None`` where none is declared.

    ValueError for one without a real day of decision, real flight days in order or a stated
    basis, with other fields, or whose ``accepts`` is empty, repeats a check or names one outside
    ``FLOWN_ACCEPTABLE_CHECKS``: the levelling never, and the geometry and sensor QA/QC only
    through their own declarations.
    """

    name = "flown_decision_use"
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError(
            f"{name} must be an object with accepted_on, accepts, flights_from, flights_until "
            "and basis"
        )
    unknown = sorted(str(key) for key in value if key not in _FLOWN_FIELDS)
    if unknown:
        raise ValueError(f"{name} has unknown fields: {', '.join(unknown)}")
    accepts = value.get("accepts")
    if (
        isinstance(accepts, str | bytes)
        or not isinstance(accepts, Sequence)
        or not accepts
        or not all(isinstance(check, str) for check in accepts)
    ):
        raise ValueError(
            f"{name} needs accepts as a list of the failing production checks it accepts "
            f"({', '.join(FLOWN_ACCEPTABLE_CHECKS)}), not {accepts!r}"
        )
    checks = [str(check) for check in accepts]
    repeated = sorted({check for check in checks if checks.count(check) > 1})
    if repeated:
        raise ValueError(f"{name} accepts {', '.join(repeated)} more than once")
    for check in checks:
        if check in _FLOWN_REFUSED_CHECKS:
            raise ValueError(f"{name} cannot accept {check}: {_FLOWN_REFUSED_CHECKS[check]}")
        if check not in FLOWN_ACCEPTABLE_CHECKS:
            raise ValueError(
                f"{name} accepts an unknown check {check!r}; it may accept "
                f"{', '.join(FLOWN_ACCEPTABLE_CHECKS)}"
            )
    flights_from = _iso_day(value.get("flights_from"), "flights_from", name)
    flights_until = _iso_day(value.get("flights_until"), "flights_until", name)
    if flights_until < flights_from:
        raise ValueError(
            f"{name} has flights_until {flights_until} before flights_from {flights_from}"
        )
    return {
        "accepted_on": _iso_day(value.get("accepted_on"), "accepted_on", name),
        "accepts": [check for check in FLOWN_ACCEPTABLE_CHECKS if check in checks],
        "flights_from": flights_from,
        "flights_until": flights_until,
        "basis": _text(value.get("basis"), "the basis of the acceptance", name),
    }


def production_checks(checks: object) -> dict[str, bool] | None:
    """Whether each of ``PRODUCTION_CHECKS`` passed, read from a campaign's checks or a record's
    ``production_correction_checks``; ``None`` where any is missing, as in a record made before
    the geometry and sensor QA/QC checks were recorded with the others (11 December 2026)."""

    if not isinstance(checks, Mapping):
        return None
    results = {str(key): result for key, result in checks.items()}
    recorded = [check for check in PRODUCTION_CHECKS if check != "platform_compensation"]
    if any(key not in results for key in (*recorded, "vendor_platform_compensation")):
        return None
    passed = {check: bool(results[check]) for check in recorded}
    passed["platform_compensation"] = bool(results["vendor_platform_compensation"]) or bool(
        results.get("measured_heading_compensation", False)
    )
    return {check: passed[check] for check in PRODUCTION_CHECKS}


def checked_measured_heading_compensation(value: object) -> dict[str, object] | None:
    """A heading correction measured from a survey's own readings, ``None`` where none is
    declared; ValueError for one that leaves out what it rests on.

    ``east_west_nt`` is how far readings flown east lie above readings flown west, with its
    ``east_west_standard_error_nt``; ``north_south_nt`` likewise north over south, or ``None``
    (left out) where it was not established, in which case it is not applied.
    ``north_south_uncertainty_nt`` is its standard error, or how large it may be where it was not
    established. ``tolerance_nt`` bounds the heading error left in each heading, with
    ``tolerance_basis``; ``valid_from`` and ``valid_until`` are the days the measurement holds for
    (the platform and mount it was measured on); ``basis`` is the evidence and ``limits`` what
    the measurement does not establish.
    """

    name = "measured_heading_compensation"
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be an object")
    unknown = sorted(
        str(key) for key in value if key not in (*_HEADING_REQUIRED, *_HEADING_OPTIONAL)
    )
    if unknown:
        raise ValueError(f"{name} has unknown fields: {', '.join(unknown)}")
    missing = [key for key in _HEADING_REQUIRED if key not in value]
    if missing:
        raise ValueError(f"{name} needs {', '.join(missing)}")
    fields = {str(key): item for key, item in value.items()}
    north_south = fields.get("north_south_nt")
    declaration: dict[str, object] = {
        "accepted_on": _iso_day(fields["accepted_on"], "accepted_on", name),
        "east_west_nt": _number(fields["east_west_nt"], "east_west_nt", name),
        "east_west_standard_error_nt": _number(
            fields["east_west_standard_error_nt"],
            "east_west_standard_error_nt",
            name,
            positive=True,
        ),
        "north_south_nt": (
            None if north_south is None else _number(north_south, "north_south_nt", name)
        ),
        "north_south_uncertainty_nt": _number(
            fields["north_south_uncertainty_nt"], "north_south_uncertainty_nt", name, positive=True
        ),
        "tolerance_nt": _number(fields["tolerance_nt"], "tolerance_nt", name, positive=True),
        "tolerance_basis": _text(fields["tolerance_basis"], "its tolerance_basis", name),
        "valid_from": _iso_day(fields["valid_from"], "valid_from", name),
        "valid_until": _iso_day(fields["valid_until"], "valid_until", name),
        "basis": _text(fields["basis"], "its basis", name),
        "limits": _text(fields["limits"], "its limits", name),
    }
    if str(declaration["valid_until"]) < str(declaration["valid_from"]):
        raise ValueError(f"{name} is valid until a day before it is valid from")
    return declaration


def accepted_provisional_use(metadata: Mapping) -> Mapping[str, object] | None:
    """The acceptance an inversion record's campaign is covered by, or ``None``: the walking
    surveys' (``provisional_decision_use``), else the flown survey's (:func:`accepted_flown_use`),
    the latter with ``accepted_checks``, the failing checks it covers.

    Only a ``PROVISIONAL_NON_SCORING`` campaign is covered, and only by a complete acceptance:
    a record whose acceptance lost its day or basis is read as having none.
    """

    if metadata.get("campaign_status") != ACCEPTED_CAMPAIGN_STATUS:
        return None
    try:
        walking = checked_provisional_decision_use(metadata.get("provisional_decision_use"))
    except ValueError:
        walking = None
    return walking if walking is not None else accepted_flown_use(metadata)


def accepted_flown_use(metadata: Mapping) -> dict[str, object] | None:
    """The acceptance of a flown survey that covers an inversion record's campaign, with
    ``accepted_checks``, the failing checks it covers; ``None`` unless the campaign is
    ``PROVISIONAL_NON_SCORING``, the record holds every production check and the network's
    completeness, at least one production check failed, the acceptance names each that failed
    and the network where it is incomplete, and the record's ``campaign_flight_dates`` lie
    within the acceptance's days. It may name a check that passed; one that leaves out a failing
    check covers nothing.
    """

    if metadata.get("campaign_status") != ACCEPTED_CAMPAIGN_STATUS:
        return None
    try:
        acceptance = checked_flown_decision_use(metadata.get("flown_decision_use"))
    except ValueError:
        return None
    checks = metadata.get("production_correction_checks")
    passed = production_checks(checks)
    if acceptance is None or passed is None or not isinstance(checks, Mapping):
        return None
    if TIE_LINE_NETWORK_CHECK not in checks:
        return None
    failing = [check for check, result in passed.items() if not result]
    if not failing:
        return None
    if not bool(checks[TIE_LINE_NETWORK_CHECK]):
        failing.append(TIE_LINE_NETWORK_CHECK)
    accepts = acceptance["accepts"]
    if not isinstance(accepts, list) or not set(failing) <= set(accepts):
        return None
    flights = _flight_dates(metadata.get("campaign_flight_dates"))
    if flights is None:
        return None
    first, last = flights
    if first < str(acceptance["flights_from"]) or last > str(acceptance["flights_until"]):
        return None
    covered = [check for check in FLOWN_ACCEPTABLE_CHECKS if check in failing]
    return {**acceptance, "accepted_checks": covered}


def _flight_dates(value: object) -> tuple[str, str] | None:
    """The first and last UTC day of a record's ``campaign_flight_dates``, or ``None`` where it
    holds no such days in order."""

    if not isinstance(value, Mapping):
        return None
    try:
        first = _iso_day(value.get("first"), "first", "campaign_flight_dates")
        last = _iso_day(value.get("last"), "last", "campaign_flight_dates")
    except ValueError:
        return None
    return (first, last) if first <= last else None
