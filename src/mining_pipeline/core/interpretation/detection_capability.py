"""Whether a survey could have seen a target, the one record by which a missing response may
count against it (audit findings HYP-04 and DRL-09 of 13 December 2026).

A geophysical reading that finds no response under a target says the target is absent only
where a target of its kind would have been seen there: the survey's acquisition (which readings,
how far from the target), the target's physical contrast (in the readings' units, with its
basis), the target's geometry (its size and depth), the support the model has there, and the
readings' noise. Relative background, physical floors, the depth of investigation and the
posterior's information each speak to part of this; none tests the target itself
(AGENTS.md: absence of evidence is not evidence of absence).

:class:`DetectionCapability` holds those five parts and the test's verdict. The drill
calculation's body test (``body_detection``) is such a test for a cube of the body test's size
at each grid cell, against each option's threshold: :func:`drill_capability` writes its record
in this form, and ``target_sources.exclusion`` reads its belief cell by cell. The deposit
evidence's levels have no such test yet: under its ``negative_support`` ``detection`` a level
that rests on a missing response is kept only where its target carries a capability record
that shows the target detectable (:func:`censored`), and is otherwise read as the levels the
missing response cannot exclude.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

__all__ = [
    "BESIDE_LEVELS",
    "MISSING_RESPONSE_LEVELS",
    "NEGATIVE_SUPPORT",
    "DetectionCapability",
    "NegativeSupport",
    "censored",
    "drill_capability",
]

#: How ground where a survey found no response counts against a target: by the reading's value
#: (``value``, the method of record) or only where a detection test shows the target would have
#: been seen (``detection``). The drill calculation's ``geophysics.negative_support`` and the
#: deposit evidence's ``negative_support`` take the same two readings.
NegativeSupport = Literal["value", "detection"]
NEGATIVE_SUPPORT: tuple[NegativeSupport, ...] = ("value", "detection")

#: Each kind's levels that say no response was found under the target or near it: they count
#: against a target only where it would have been seen.
MISSING_RESPONSE_LEVELS: Mapping[str, tuple[str, ...]] = {
    "magnetic": ("absent",),
    "ip": ("not_chargeable",),
}
#: Each kind's levels that say a response was found near the target and not under it: the
#: response near it is measured, the lack of one under it is a missing response.
BESIDE_LEVELS: Mapping[str, tuple[str, ...]] = {
    "magnetic": ("adjacent",),
    "ip": ("adjacent_chargeable",),
}


@dataclass(frozen=True)
class DetectionCapability:
    """Whether a survey could have seen a specified target, and on what.

    ``method`` names the survey's method (``magnetic``, ``ip``); ``acquisition`` the readings
    the test used (their survey, count and where they lie); ``contrast`` the target's physical
    contrast tested, in the readings' units, with its basis; ``geometry`` the body tested (its
    shape, size and depth); ``support`` where the model interprets the ground; ``noise`` the
    readings' error and background the test assumed. ``detectable`` is the test's verdict by its
    own ``criterion``, stated with the record so that no reader sets a number of its own
    (``None`` where the test judges cell by cell, as the drill calculation's does, and the record
    holds no single verdict), and ``excluded``, where the test gives one, its belief that such a
    target would have been seen and is not there."""

    method: str
    acquisition: Mapping[str, Any]
    contrast: Mapping[str, Any]
    geometry: Mapping[str, Any]
    support: Mapping[str, Any]
    noise: Mapping[str, Any]
    criterion: str
    detectable: bool | None = None
    excluded: float | None = None

    def __post_init__(self) -> None:
        if not self.criterion.strip():
            raise ValueError("a detection capability states the criterion it was judged by")
        if self.excluded is not None and not 0.0 <= self.excluded <= 1.0:
            raise ValueError(f"an excluded share lies in [0, 1], not {self.excluded}")

    def record(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "acquisition": dict(self.acquisition),
            "contrast": dict(self.contrast),
            "geometry": dict(self.geometry),
            "support": dict(self.support),
            "noise": dict(self.noise),
            "criterion": self.criterion,
            "detectable": self.detectable,
            "excluded": self.excluded,
        }


#: The criterion of the drill calculation's body test, as its records state it.
DRILL_CRITERION = (
    "per grid cell and option, the belief that a cube of the body test's size at the option's "
    "threshold (never under the member's least target) is ruled out by the readings: one minus "
    "its likelihood relative to the best-supported contrast (core/interpretation/"
    "body_detection.py, Shafer 1976, Denoeux 2014); a mass against the target in a cell is at "
    "most the source's reliability times that belief"
)


#: Where each drill reader's scope records how many cells its members see in each state.
_STATES = (
    "cell_states_per_member",
    "section_cell_states_per_member",
    "model_cell_states_per_member",
    "bounded_grid_cells_per_member",
)


def drill_capability(method: str, scope: Mapping[str, Any]) -> dict[str, Any]:
    """The record of one IP line's, joint model's or magnetic block's body test in the common
    form, from the ``scope`` its reader wrote (its ``body_test``: the background's fit and the
    cube tested). The verdict is cell by cell, so the record holds the criterion and no single
    ``detectable``."""

    test = scope["body_test"]
    noise = ("covariance", "smoothness", "noise_scale", "sill", "ranges_m")
    return DetectionCapability(
        method=method,
        acquisition={
            key: test[key]
            for key in ("readings", "tested_readings", "fitted_readings", "section_cells")
            if key in test
        },
        contrast={
            "tested": "each option's threshold over the member's typical value, never under "
            "its least target (geophysical_members: the physical floor and standing out)",
            **({"floor": scope["floor"]} if "floor" in scope else {}),
        },
        geometry={
            key: test[key] for key in ("body_size_m", "magnetisation", "offsets_m") if key in test
        },
        support={
            key: value
            for key, value in (*scope.items(), *test.items())
            if key in _STATES or key == "supported_cells"
        },
        noise={key: test[key] for key in noise if key in test},
        criterion=DRILL_CRITERION,
    ).record()


def censored(
    observation,
    kind: str,
    levels: Sequence[str],
    capability: DetectionCapability | None,
):
    """``observation`` of ``kind`` (``magnetic`` or ``ip``) under the deposit evidence's
    ``negative_support`` ``detection``: a level that rests on a missing response stands only
    where ``capability`` shows the target detectable.

    Without that showing, a reading that found no response under the target or near it
    (:data:`MISSING_RESPONSE_LEVELS`) cannot tell which response the target has, and is not
    observed; one that found a response near it but none under it (:data:`BESIDE_LEVELS`) is
    read as every level of ``levels`` (the catalogue's for the kind) but the missing-response
    ones, which the scorer sums: the response near it is measured, what lies under it is not.
    Every other observation is returned as it is."""

    from mining_pipeline.core.interpretation.evidence_contract import unobserved

    if not observation.observed or kind not in MISSING_RESPONSE_LEVELS:
        return observation
    if capability is not None and capability.detectable:
        return observation
    found = set(observation.levels)
    missing = set(MISSING_RESPONSE_LEVELS[kind])
    why = (
        "no test shows the survey would have seen this target here"
        if capability is None
        else f"its detection test does not show the target detectable ({capability.criterion})"
    )
    if found & missing:
        return unobserved(
            f"read {', '.join(observation.levels)} ({observation.reason}), which rests on a "
            f"missing response; inconclusive: {why} (negative_support detection)",
            **dict(observation.measure),
        )
    if found <= set(BESIDE_LEVELS[kind]):
        widened = tuple(level for level in levels if level not in missing)
        return replace(
            observation,
            levels=widened,
            reason=f"{observation.reason}; what lies under it is a missing response, so it is "
            f"read as any level but {', '.join(sorted(missing))}: {why} "
            "(negative_support detection)",
        )
    return observation
