"""A licence owner's acceptance of the licence's provisional walking surveys for decision use.

A campaign that has not passed every production check stays ``PROVISIONAL_NON_SCORING``, and its
models are drawn for diagnosis only. A walking survey always stays so, because no walking
campaign is ever production-corrected. An owner may accept the licence's walking surveys for
decision use, once per licence, with the day of the decision and its basis. The campaign keeps
its status; the acceptance is recorded beside it in the record of each walked block only, so a
flown block, whose provisional status has other causes, is never covered, and the models'
decision basis quotes it.

The area configuration (``magnetic_survey.provisional_decision_use``), the campaign settings and
the model support all check an acceptance here; it imports nothing from the project so the
configuration can use it without depending on the magnetic campaign.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date

#: The only campaign status an acceptance covers. A ``DATA_GAP`` campaign lacks data its models
#: need, which no acceptance can supply.
ACCEPTED_CAMPAIGN_STATUS = "PROVISIONAL_NON_SCORING"
_FIELDS = ("accepted_on", "basis")


def checked_provisional_decision_use(value: object) -> dict[str, str] | None:
    """The acceptance as ``{"accepted_on": YYYY-MM-DD, "basis": text}``, ``None`` where none is
    declared; ValueError for one without a real day or a stated basis, or with other fields."""

    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError("provisional_decision_use must be an object with accepted_on and basis")
    unknown = sorted(str(key) for key in value if key not in _FIELDS)
    if unknown:
        raise ValueError(f"provisional_decision_use has unknown fields: {', '.join(unknown)}")
    accepted_on = value.get("accepted_on")
    try:
        valid_day = (
            isinstance(accepted_on, str)
            and date.fromisoformat(accepted_on).isoformat() == accepted_on
        )
    except ValueError:
        valid_day = False
    if not valid_day:
        raise ValueError(
            f"provisional_decision_use needs accepted_on as YYYY-MM-DD, not {accepted_on!r}"
        )
    basis = value.get("basis")
    if not isinstance(basis, str) or not basis.strip():
        raise ValueError("provisional_decision_use needs the basis of the acceptance")
    return {"accepted_on": str(accepted_on), "basis": basis.strip()}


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
