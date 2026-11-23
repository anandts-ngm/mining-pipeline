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

The area configuration (``magnetic_survey``), the campaign settings and the model support all
check these here; the module imports nothing from the project so the configuration can use it
without depending on the magnetic campaign.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date
from numbers import Real

#: The only campaign status an acceptance covers. A ``DATA_GAP`` campaign lacks data its models
#: need, which no acceptance can supply.
ACCEPTED_CAMPAIGN_STATUS = "PROVISIONAL_NON_SCORING"
_FIELDS = ("accepted_on", "basis")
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


def checked_acceptance(value: object, name: str) -> dict[str, str] | None:
    """An owner's acceptance as ``{"accepted_on": YYYY-MM-DD, "basis": text}``, ``None`` where
    none is declared; ValueError for one without a real day or a stated basis, or with other
    fields. ``name`` is the declaration's own name, which the errors quote."""

    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be an object with accepted_on and basis")
    unknown = sorted(str(key) for key in value if key not in _FIELDS)
    if unknown:
        raise ValueError(f"{name} has unknown fields: {', '.join(unknown)}")
    return {
        "accepted_on": _iso_day(value.get("accepted_on"), "accepted_on", name),
        "basis": _text(value.get("basis"), "the basis of the acceptance", name),
    }


def checked_provisional_decision_use(value: object) -> dict[str, str] | None:
    """The acceptance of a licence's walking surveys for decision use (``checked_acceptance``)."""

    return checked_acceptance(value, "provisional_decision_use")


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


def accepted_provisional_use(metadata: Mapping) -> dict[str, str] | None:
    """The acceptance an inversion record's campaign is covered by, or ``None``.

    Only a ``PROVISIONAL_NON_SCORING`` campaign is covered, and only by a complete acceptance:
    a record whose acceptance lost its day or basis is read as having none.
    """

    if metadata.get("campaign_status") != ACCEPTED_CAMPAIGN_STATUS:
        return None
    try:
        return checked_provisional_decision_use(metadata.get("provisional_decision_use"))
    except ValueError:
        return None
