"""How far the readings constrain each cell of a geophysical model, as a weight on its evidence.

A magnetic model, a DC/IP section or a joint 3-D DC/IP model whose run asked for its linearised
posterior (``core/linearised_posterior.py``) holds, per cell, the ratio of the posterior
standard deviation to the regularisation's own read as a prior (``posterior_sd_ratio_*``): 1
where the readings add nothing to the prior, towards 0 where they fix the value. A drill
calculation reads it as the cell's information::

    information = 1 - ratio^2

the share of the cell's prior variance that the readings remove. Where the prior ties no cell to
another this is exactly the cell's entry on the diagonal of the resolution operator
``I - C_post C_prior^-1`` (Tarantola 2005, ch. 3; Aster, Borchers & Thurber, *Parameter
Estimation and Inverse Problems*, ch. 11); under the smoothing prior the inversions use it is the
variance reduction itself, a measure of model appraisal (Alumbaugh & Newman 2000, *Geophysics*
65, 1455-1467). It is the measure the grade model already uses for kriged grades, one minus the
relative kriging variance (``target_sources.grade_source``), so both kinds of model say in the
same terms how much their data know about a cell.

Each option of a geophysical source then commits, in a cell it supports, ``reliability *
information`` instead of ``reliability``::

    m(T)    = reliability * information * favour
    m(notT) = reliability * information * (1 - favour)

which is Shafer's discounting (Shafer 1976, *A Mathematical Theory of Evidence*) with a factor
that differs from cell to cell: what the readings leave open stays uncommitted. ``favour`` is
the logistic step of the cell's value against the option's threshold, or the halo reading's
indicator, as before.

Why the ratio and not the standard deviation. The other route would read each threshold against
the spread, ``P(value > threshold) = Phi((value - threshold) / sd)``, in the model's own
parameter. Where the readings see a cell weakly its standard deviation is the prior's, set by the
trade-off the discrepancy principle chose and by the regularisation's weights, not by knowledge
of the ground: a chargeability prior can be wider than the chargeability's bounds (the record's
``prior_wider_than_bounds``; a synthetic section cooled to a trade-off of 2e-4 gave 8 to 150 V/V
against a ceiling of 0.5).
That probability would then sit near one half in every such cell and commit half the
reliability for the target and half against it where the readings say nothing, which a belief
function keeps uncommitted instead. The IP source's thresholds are also ranks within each line,
not values. The ratio does not carry the prior's absolute scale, so it is what is read until the
trade-off or the prior is calibrated.

How it sits beside the depth of investigation. The DOI mask and the ratio both say how far the
readings constrain a cell, so they are not two independent doubts to multiply. The weight is
the smaller of the two (judgement: two measures of one property, combined so that a weakness is
counted once). The mask either admits a cell (1) or not (0), so the weight is the information
inside the mask, and outside it the cell stays as it was: uncommitted, or bounded by the body
test, whose own detection statistic already measures what the readings would have seen and
which the information leaves alone. The thresholds stay those of the cells the mask admits.

Judgements, recorded with every run:

- The base fit's ratio stands for every accepted member of its ensemble. The members refit the
  same readings on the same mesh at other error scales and smoothing lengths, and their own
  posteriors are not estimated, just as their own reference-pair DOIs are not
  (``geophysics.ip.member_doi`` ``base_judged``).
- An IP member is weighed by its chargeability's ratio alone, the quantity it contributes; the
  spread of the conductivity, on which the chargeability fit is conditional, is not carried over.
- A supported cell without a ratio in a model that has one is classed by why (audit finding
  NUM-04): the base fit held it at a bound its model marks (``*_at_bound``), where the estimate
  conditions on the cell and leaves it no spread, or nothing explains it. An unexplained gap is
  a lost or corrupted field and is refused, as a ratio no estimate can give (negative or
  infinite) is, never read as full information. A held cell is read under
  ``geophysics.posterior_unknown`` (below) and counted by its reason in the record.
- The weight is read as the run recorded it whether or not the estimate's own check verified
  it, and each model's record says which (``linearised_posterior.verification``): a check whose
  reference solves did not converge measured no error of the estimate.
- A line or model without the fields is read exactly as before, and so is every model when the
  specification sets ``geophysics.posterior`` to ``ignore``, the sensitivity variant that shows
  what the posterior changed.

``verified_information`` is the alternative to the method of record that the audit of 13
December 2026 described (finding NUM-03) and the owner's decision of 15 December 2026 had built
off by default: a model whose estimate's check verified it is read as under ``information``,
and one whose check did not (its reference solves stopped short, or it recorded none) is read
as a cell whose information is not known, its record keeping the verification that set it
aside.

``geophysics.posterior_unknown`` says how a supported cell whose information is not known is
read: a cell its fit held at a bound, and, under ``verified_information``, every cell of a model
whose estimate was not verified. ``doi_only``, the method of record, reads it on its depth of
investigation alone at the source's full reliability, as a model without a posterior is: the
cell commits more, for the target and against it, than any measured information lets it.
``abstain``, the alternative the review of 16 December 2026 asked to compare (NUM-03, NUM-04),
gives it no information, so it commits nothing from its value, for or against, and only a body
test may still bound it. Numerical verification (whether the estimate's own error was measured)
and the decision weight (how much a cell's evidence counts) are kept apart: the first is
recorded, the second is what this setting decides. Judgement: a variance whose own error could not be measured
gives no numerical assurance, so it weighs nothing until it is verified or the owner accepts it
unverified. A verified check of 16 sampled cells shows the error's typical size, not its
largest (``tests/test_posterior_acceptance.py`` compares the ratio on the cells near a body's
level with a dense reference); it is no acceptance test of the ratio itself.

What it leaves out: the ratio still depends on the trade-off (a stronger prior is narrowed
less), and the linearisation ignores the forward operator's curvature. A reliability fitted on
drilled intervals is fitted to the weighed source, but a declared one (every source of an area
never drilled) is not raised to make up for the mass the weight takes away, so a source whose
cells the readings constrain weakly commits less than before everywhere.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np

__all__ = [
    "IGNORED",
    "NO_FIELD",
    "POSTERIOR_READINGS",
    "POSTERIOR_UNKNOWN",
    "UNVERIFIED",
    "WEIGHT",
    "cell_information",
    "missing_ratios",
    "estimate_check",
    "information_record",
    "not_read",
    "posterior_brief",
    "posterior_note",
    "posterior_reading",
    "posterior_summary",
    "posterior_unknown_reading",
    "read_posterior",
]

#: How a drill calculation reads a model's linearised posterior (``geophysics.posterior``):
#: as the information that weighs each supported cell's evidence, as that information only where
#: the estimate's own check verified it, or not at all.
POSTERIOR_READINGS = ("information", "verified_information", "ignore")
#: How a drill calculation reads a supported cell whose information is not known
#: (``geophysics.posterior_unknown``): on its depth of investigation alone at full reliability,
#: or with no information, committing nothing from its value.
POSTERIOR_UNKNOWN = ("doi_only", "abstain")

#: What every record says the weight is.
WEIGHT = (
    "within the depth of investigation, each supported cell commits reliability x information, "
    "information = 1 - (posterior standard deviation / prior standard deviation)^2, the share "
    "of the cell's prior variance the readings remove (the base fit's posterior_sd_ratio_* "
    "field, for every member)"
)

#: Why a model's posterior was not read.
IGNORED = "the specification sets geophysics.posterior to ignore"
NO_FIELD = "the model has no {field}: its run did not estimate the linearised posterior"
UNVERIFIED = (
    "the specification sets geophysics.posterior to verified_information and the estimate's "
    "own check did not verify it, so the model is read on its depth of investigation alone"
)
UNVERIFIED_ABSTAINS = (
    "the specification sets geophysics.posterior to verified_information and the estimate's "
    "own check did not verify it, and geophysics.posterior_unknown to abstain, so no cell of "
    "the model commits anything from its value"
)


def posterior_reading(geophysics: Mapping[str, Any] | None) -> str:
    """The specification's ``geophysics.posterior`` (``information`` where it sets none)."""

    reading = str((geophysics or {}).get("posterior", "information"))
    if reading not in POSTERIOR_READINGS:
        raise ValueError(f"geophysics.posterior must be one of {POSTERIOR_READINGS}")
    return reading


def posterior_unknown_reading(geophysics: Mapping[str, Any] | None) -> str:
    """The specification's ``geophysics.posterior_unknown``, the processing standard's where it
    sets none (``doi_only``)."""

    found = (geophysics or {}).get("posterior_unknown")
    if found is None:
        from mining_pipeline.core.processing_standard import operation_standard

        found = operation_standard("drilling.calculate")["geophysics"]["posterior_unknown"]
    if found not in POSTERIOR_UNKNOWN:
        raise ValueError(f"geophysics.posterior_unknown must be one of {POSTERIOR_UNKNOWN}")
    return str(found)


#: What a record says of the supported cells without a ratio, by the reading of unknown cells.
WITHOUT_POSTERIOR = {
    "doi_only": "read on their depth of investigation alone at the source's full reliability, "
    "as a model without a posterior is: the base fit held them at a bound, so the readings' "
    "information there is not measured",
    "abstain": "given no information, so they commit nothing from their values: the base fit "
    "held them at a bound, so the readings' information there is not measured",
}


def cell_information(ratio, unknown: str = "doi_only") -> np.ndarray:
    """Each cell's information, ``1 - ratio^2``, from its posterior-over-prior standard deviation
    ratio, which is clipped to 1 against the estimate's own error. A missing ratio is read by
    ``unknown`` (:data:`POSTERIOR_UNKNOWN`): 1 under ``doi_only``, so that the cell is read on
    its depth of investigation alone, and 0 under ``abstain``; :func:`read_posterior` refuses a
    supported cell missing one for no reason before it gets here. A negative or infinite ratio,
    which no estimate gives, is refused."""

    if unknown not in POSTERIOR_UNKNOWN:
        raise ValueError(f"unknown must be one of {POSTERIOR_UNKNOWN}, not {unknown!r}")
    ratio = np.asarray(ratio, dtype=float)
    impossible = np.isinf(ratio) | (ratio < 0.0)
    if impossible.any():
        raise ValueError(
            f"{int(impossible.sum())} posterior ratios are negative or infinite, which no "
            "standard deviation over another is: the field is lost or corrupted, not information"
        )
    missing = 1.0 if unknown == "doi_only" else 0.0
    return np.where(np.isnan(ratio), missing, 1.0 - np.minimum(ratio, 1.0) ** 2)


def missing_ratios(ratio, supported, held=None) -> dict[str, np.ndarray]:
    """Each supported cell without a posterior ratio, by why (audit finding NUM-04):
    ``held_at_bound`` where the model marks that its fit held the cell at a bound (``held``, the
    model's ``*_at_bound`` field per cell; ``None`` where it marks none), which the estimate
    conditions on and leaves without a spread, and ``unexplained`` where nothing does."""

    lost = np.asarray(supported, dtype=bool) & np.isnan(np.asarray(ratio, dtype=float))
    explained = lost & np.asarray(held, dtype=bool) if held is not None else np.zeros_like(lost)
    return {"held_at_bound": explained, "unexplained": lost & ~explained}


def not_read(reason: str) -> dict[str, Any]:
    return {"read": False, "reason": reason}


def read_posterior(
    reading: str,
    field: str,
    ratio,
    supported,
    estimate: Mapping[str, Any] | None = None,
    *,
    held=None,
    unknown: str = "doi_only",
) -> tuple[np.ndarray | None, dict[str, Any]]:
    """A model's information per cell under the specification's ``reading`` and its record:
    no information where the posterior is ignored, was not estimated (``ratio`` ``None``) or,
    under ``verified_information``, was not verified by its estimate's own check, where the
    model is read as its cells' information is not known (``unknown``, :data:`POSTERIOR_UNKNOWN`:
    ``None`` under ``doi_only``, zeros under ``abstain``). ``ratio`` is the model's ``field``
    per cell, ``supported`` the cells its members support, ``estimate`` its run's record of the
    estimate (:func:`estimate_check`) and ``held`` the cells the model marks its fit held at a
    bound (:func:`missing_ratios`). A supported cell without a ratio that ``held`` does not
    explain is refused."""

    if reading == "ignore":
        return None, not_read(IGNORED)
    if ratio is None:
        return None, not_read(NO_FIELD.format(field=field))
    record = information_record(field, ratio, supported, estimate, held=held, unknown=unknown)
    lost = record["supported_cells_without_posterior_by_reason"]["unexplained"]
    if lost:
        raise ValueError(
            f"{field}: {lost} supported cells have no posterior ratio, and the model marks none "
            "of them held at a bound: the field is lost or corrupted, not information"
        )
    if reading == "verified_information" and not record["verification"]["verified"]:
        abstains = unknown == "abstain"
        return np.zeros(len(np.asarray(ratio))) if abstains else None, {
            **not_read(UNVERIFIED_ABSTAINS if abstains else UNVERIFIED),
            "field": field,
            "unknown": unknown,
            "verification": record["verification"],
        }
    return cell_information(ratio, unknown), record


def estimate_check(metadata: Mapping[str, Any] | None, kind: str) -> Mapping[str, Any] | None:
    """The estimate record of a model's ``kind`` of posterior (``ip`` for a section or a joint
    model, ``scalar`` or ``mvi`` for a magnetic scope), as its run's ``linearised_posterior``
    holds it, or ``None``."""

    entry = ((metadata or {}).get("linearised_posterior") or {}).get(kind) or {}
    return entry.get("estimate")


def information_record(
    field: str,
    ratio,
    supported,
    estimate: Mapping[str, Any] | None = None,
    *,
    held=None,
    unknown: str = "doi_only",
) -> dict[str, Any]:
    """What a line or a model records of the posterior that weighed it: the field, the weight,
    the information over the cells its members support, how many of them have no ratio and why
    (:func:`missing_ratios`, ``held`` the cells the model marks held at a bound) and how they
    are read (``unknown``), and whether the estimate's own check verified it (``estimate``, its
    run's record of the estimate)."""

    from mining_pipeline.core.linearised_posterior import verification

    ratio = np.asarray(ratio, dtype=float)
    seen = np.asarray(supported, dtype=bool)
    known = seen & np.isfinite(ratio)
    information = cell_information(ratio[known])
    without = int((seen & ~known).sum())
    reasons = {
        reason: int(cells.sum()) for reason, cells in missing_ratios(ratio, seen, held).items()
    }
    return {
        "read": True,
        "field": field,
        "weight": WEIGHT,
        "verification": verification(estimate.get("check"))
        if estimate is not None
        else {
            "verified": False,
            "status": "the model's record holds no record of its estimate to verify it by",
        },
        "supported_cells": int(seen.sum()),
        "supported_cells_without_posterior": without,
        "supported_cells_without_posterior_by_reason": reasons,
        "unknown": unknown,
        **({"without_posterior": WITHOUT_POSTERIOR[unknown]} if without else {}),
        "information_on_supported_cells": {
            "min": float(information.min()),
            "median": float(np.median(information)),
            "mean": float(information.mean()),
            "max": float(information.max()),
        }
        if information.size
        else None,
    }


def posterior_summary(
    reading: str,
    lines: list[dict[str, Any]],
    scopes: list[dict[str, Any]],
    volumes: list[dict[str, Any]] | None = None,
    unknown: str = "doi_only",
) -> dict[str, Any]:
    """The run's record of how the posterior was read: the reading, how a cell whose
    information is not known was read (``unknown``, :data:`POSTERIOR_UNKNOWN`), the weight, and
    which IP lines, joint 3-D IP models (where the specification lists any) and magnetic models
    were weighed by it (each line's, model's and scope's ``posterior``)."""

    def split(items, name):
        read = [name(item) for item in items if item.get("posterior", {}).get("read")]
        return {"read": read, "not_read": [name(item) for item in items if name(item) not in read]}

    def unverified(items, name, read=True):
        # A model set aside for want of verification is the one unread model whose record
        # carries a verification (``read_posterior``).
        return [
            name(item)
            for item in items
            if bool(item.get("posterior", {}).get("read")) == read
            and (read or "verification" in item["posterior"])
            and not (item["posterior"].get("verification") or {}).get("verified")
        ]

    def every(read):
        return [
            *unverified(lines, lambda line: str(line["line_id"]), read),
            *unverified(volumes or [], lambda volume: str(volume["volume_id"]), read),
            *unverified(scopes, lambda scope: Path(scope["path"]).name, read),
        ]

    return {
        "reading": reading,
        "unknown": unknown,
        "unverified": every(True),
        **({"unverified_set_aside": every(False)} if reading == "verified_information" else {}),
        "weight": WEIGHT if reading != "ignore" else None,
        "ip_lines": split(lines, lambda line: str(line["line_id"])),
        **(
            {"ip_volumes": split(volumes, lambda volume: str(volume["volume_id"]))}
            if volumes is not None
            else {}
        ),
        "magnetic_models": split(scopes, lambda scope: Path(scope["path"]).name),
        "basis": "core/interpretation/posterior_weight.py: the share of each cell's prior "
        "variance the readings remove weighs its evidence, the depth of investigation still "
        "deciding which cells count; a model without the posterior, or a run that ignores it, "
        "is read on its depth of investigation alone.",
    }


#: The kinds of model a summary counts, in the order its notes name them.
_KINDS = (
    ("ip_lines", "IP lines"),
    ("ip_volumes", "joint 3-D IP models"),
    ("magnetic_models", "magnetic models"),
)


def _counts(summary: Mapping[str, Any]) -> str:
    return ", ".join(
        f"{label} {len(summary[key]['read'])} of "
        f"{len(summary[key]['read']) + len(summary[key]['not_read'])}"
        for key, label in _KINDS
        if key in summary
    )


def _named(summary: Mapping[str, Any], state: str) -> list[str]:
    return [name for key, _ in _KINDS if key in summary for name in summary[key][state]]


def posterior_brief(summary: Mapping[str, Any]) -> str:
    """The reading in a few words, for a table of sensitivity variants."""

    if not summary:
        return ""
    if summary["reading"] == "ignore":
        return "ignored"
    return f"{summary['reading'].replace('_', ' ')}: {_counts(summary)}"


def posterior_note(summary: Mapping[str, Any]) -> str:
    """The run note on how the inversions' posteriors were read."""

    if summary["reading"] == "ignore":
        return (
            "Geophysical posterior: ignored (geophysics.posterior ignore); every IP and magnetic "
            "member counts each cell its depth of investigation admits at the source's full "
            "reliability."
        )
    set_aside = summary.get("unverified_set_aside") or []
    read = _named(summary, "read")
    not_read = [name for name in _named(summary, "not_read") if name not in set_aside]
    unverified = summary.get("unverified") or []
    caution = (
        f" The posteriors of {', '.join(unverified)} are read as their runs recorded them but are "
        "not verified: their estimates' own checks did not converge or were not recorded."
        if unverified
        else ""
    )
    abstains = summary.get("unknown") == "abstain"
    if set_aside:
        caution += (
            f" The posteriors of {', '.join(set_aside)} are not verified (their estimates' own "
            "checks did not converge or were not recorded), so under geophysics.posterior "
            "verified_information "
            + (
                "and posterior_unknown abstain no cell of theirs commits anything from its value."
                if abstains
                else "they are read on their depth of investigation alone."
            )
        )
    if abstains:
        caution += (
            " A supported cell whose fit held it at a bound has no measured information and "
            "commits nothing from its value (geophysics.posterior_unknown abstain)."
        )
    if not read:
        return (
            "Geophysical posterior: no IP line or magnetic model the specification reads carries "
            "a "
            + ("verified " if set_aside else "")
            + "posterior standard deviation ratio, so every member is read on its depth of "
            "investigation alone." + caution
        )
    return (
        "Geophysical posterior: within its depth of investigation each cell counts at the "
        "source's reliability times the readings' information there, 1 - (posterior over prior "
        f"standard deviation)^2, the base fit's for every member. Read on {_counts(summary)} "
        f"({', '.join(read)}); "
        + (
            f"{', '.join(not_read)} have none and are read on their depth of investigation alone."
            if not_read
            else "every model the specification reads has one."
        )
        + caution
    )
