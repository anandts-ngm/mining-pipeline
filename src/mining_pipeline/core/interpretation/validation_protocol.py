"""The frozen validation protocol (``config/methodology/validation_protocol.json``; audit VAL-06
and VAL-11): how an independent or prospective dataset of drilled holes is scored, written and
frozen before any such hole is read.

It declares one primary endpoint (:func:`endpoint`), the unit of independence (the hole, joined
into groups by place, overlapping evidence windows and declared acquisition groups:
:func:`independence_groups`), a null that keeps each group's coverage (:func:`matched_null`),
the resampling (whole groups) and the acceptance rule (:func:`evaluate`), each with its basis.
The protocol's digest (:func:`digest`, of everything but its signature) is registered here as
frozen (:data:`FROZEN`), so the file cannot change after its freeze without a new version, and
:func:`refusal` says why a dataset cannot be scored under it: unsigned, unregistered, changed
after its freeze, or a benchmark frozen under another protocol. The development holes are not
scored by it; the scorecard's descriptive comparisons serve them.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "FILE",
    "FROZEN",
    "Protocol",
    "digest",
    "evaluate",
    "independence_groups",
    "load_protocol",
    "matched_null",
    "record",
    "refusal",
]

#: The protocol, with its bases, under ``config/methodology``.
FILE = "validation_protocol.json"
#: Every version of the protocol frozen so far, by its :func:`digest`. A protocol whose version
#: is missing here was never frozen; one whose digest differs was changed after its freeze.
FROZEN = {"1.0.0": "b1002e2f2b5d3d90f2dc89d6c0bf86d0469497b316c20372c4a394db4e8b746f"}
#: The endpoint's verdicts.
MEETS, DOES_NOT_MEET, INSUFFICIENT = "meets", "does not meet", "insufficient"


class _Block(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Signature(_Block):
    signed_by: str | None = None
    signed_on: date | None = None


class Endpoint(_Block):
    name: str = Field(pattern=r"^within_model_auc$")
    source: str = Field(pattern=r"^deposit maps$")
    score: str = Field(pattern=r"^against_barren$")
    label_kind: str = Field(pattern=r"^core_pxrf_cut$")
    abstained_score: float


class Independence(_Block):
    unit: str = Field(pattern=r"^hole$")
    links: tuple[str, ...]
    evidence_window_factor: float = Field(gt=0)


class Null(_Block):
    kind: str = Field(pattern=r"^matched_coverage_group_permutation$")
    draws: int = Field(ge=1)
    seed: int


class Resampling(_Block):
    kind: str = Field(pattern=r"^group_bootstrap$")
    draws: int = Field(ge=1)
    seed: int
    confidence: float = Field(gt=0, lt=1)


class Acceptance(_Block):
    minimum_groups: int = Field(ge=2)
    minimum_groups_per_outcome: int = Field(ge=1)
    significance: float = Field(gt=0, lt=1)


class Protocol(_Block):
    """``validation_protocol.json``, every number with its basis."""

    schema_: str = Field(alias="schema", pattern=r"^mining-pipeline\.validation-protocol\.v1$")
    version: str = Field(min_length=1)
    frozen_on: date
    status: str = Field(min_length=1)
    signature: Signature
    applies_to: tuple[str, ...]
    endpoint: Endpoint
    independence: Independence
    null: Null
    resampling: Resampling
    acceptance: Acceptance
    basis: dict[str, str]

    def model_post_init(self, _context: Any) -> None:
        links = set(self.independence.links) - {"place", "evidence_window", "acquisition_group"}
        if links:
            raise ValueError(f"{FILE}: unknown independence links {sorted(links)}")
        leaves = ["frozen_on", "applies_to"] + [
            f"{block}.{key}"
            for block in ("endpoint", "independence", "null", "resampling", "acceptance")
            for key in type(getattr(self, block)).model_fields
        ]
        missing = [leaf for leaf in leaves if leaf not in self.basis]
        if missing:
            raise ValueError(f"{FILE} gives no basis for {', '.join(missing)}")

    @property
    def signed(self) -> bool:
        return bool(self.signature.signed_by) and self.signature.signed_on is not None


def digest(document: Mapping[str, Any]) -> str:
    """The digest the protocol is frozen by: of its parsed content without its signature, so
    the owner's signature does not change it and no change of layout does."""

    from mining_pipeline.core.datasets.fingerprints import sha256_json

    return sha256_json({key: value for key, value in document.items() if key != "signature"})


def load_protocol() -> tuple[Protocol, str]:
    """The protocol and its :func:`digest`."""

    from mining_pipeline.core.methodology import methodology_resource_bytes
    from mining_pipeline.strict_json import parse_json

    parsed = parse_json(methodology_resource_bytes(FILE), label=FILE)
    if not isinstance(parsed, dict):
        raise ValueError(f"{FILE} is not a JSON object")
    document: dict[str, Any] = {str(key): value for key, value in parsed.items()}
    return Protocol.model_validate(document), digest(document)


def record(protocol: Protocol, found: str) -> dict[str, Any]:
    """What a frozen benchmark records of the protocol in force when it was frozen."""

    return {
        "file": FILE,
        "version": protocol.version,
        "frozen_on": protocol.frozen_on.isoformat(),
        "sha256": found,
        "signed": protocol.signed,
    }


def refusal(
    protocol: Protocol,
    found: str,
    frozen_with: Mapping[str, Any] | None,
    registry: Mapping[str, str] = FROZEN,
) -> str | None:
    """Why no independent or prospective dataset can be scored under ``protocol`` (of digest
    ``found``) against a benchmark that recorded ``frozen_with``; ``None`` where it can."""

    registered = registry.get(protocol.version)
    if registered is None:
        return f"the validation protocol {protocol.version} was never frozen (it is not registered)"
    if registered != found:
        return (
            f"the validation protocol {protocol.version} was changed after its freeze on "
            f"{protocol.frozen_on:%Y-%m-%d} (digest {found[:12]}, frozen {registered[:12]}); a "
            "change is a new version with a new freeze date"
        )
    if not protocol.signed:
        return f"the validation protocol {protocol.version} awaits the owner's signature"
    if not frozen_with:
        return "the benchmark was frozen under no validation protocol; freeze it again"
    if frozen_with.get("sha256") != found:
        return (
            f"the benchmark was frozen under validation protocol {frozen_with.get('version')} "
            f"({str(frozen_with.get('sha256'))[:12]}), not {protocol.version} ({found[:12]})"
        )
    return None


def independence_groups(
    collars: pd.DataFrame,
    places: Sequence[Sequence[str]],
    *,
    window_m: float | None,
    acquisition: Mapping[str, Sequence[str]] | None = None,
    links: Sequence[str] = ("place", "evidence_window", "acquisition_group"),
) -> dict[str, str]:
    """Each hole's independence group: holes joined, transitively, where they are one place
    (``places``), where their straight traces come within ``window_m`` in plan (each other's
    evidence windows), or where ``acquisition`` declares them one group. A group is named by its
    holes in natural order; a hole of ``places`` the collars do not hold is joined by place and
    acquisition only."""

    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import KDTree

    from mining_pipeline.core.datasets.values import natural_key
    from mining_pipeline.core.drilling.crossings import hole_samples

    holes = sorted({str(hole) for place in places for hole in place}, key=natural_key)
    index = {hole: k for k, hole in enumerate(holes)}
    pairs: list[tuple[int, int]] = []

    def join(members: Sequence[str]) -> None:
        found = [index[str(hole)] for hole in members if str(hole) in index]
        pairs.extend((found[0], other) for other in found[1:])

    if "place" in links:
        for place in places:
            join(place)
    if "acquisition_group" in links:
        for members in (acquisition or {}).values():
            join(members)
    if "evidence_window" in links and window_m is not None:
        held = collars[collars["hole_id"].astype(str).isin(index)]
        if len(held):
            samples = hole_samples(held.assign(hole_id=held["hole_id"].astype(str)), 10.0)
            owner = samples["hole_id"].map(index).to_numpy(int)
            tree = KDTree(samples[["easting", "northing"]].to_numpy(float))
            for a, b in tree.query_pairs(float(window_m), output_type="ndarray"):
                if owner[a] != owner[b]:
                    pairs.append((int(owner[a]), int(owner[b])))
    count = len(holes)
    rows = np.array([a for a, _ in pairs] + list(range(count)), dtype=int)
    columns = np.array([b for _, b in pairs] + list(range(count)), dtype=int)
    graph = coo_matrix((np.ones(len(rows)), (rows, columns)), shape=(count, count))
    _, label = connected_components(graph, directed=False)
    members: dict[int, list[str]] = {}
    for hole, group in zip(holes, label, strict=True):
        members.setdefault(int(group), []).append(hole)
    return {hole: " + ".join(members[int(group)]) for hole, group in zip(holes, label, strict=True)}


def endpoint(rows: pd.DataFrame) -> float | None:
    """The primary endpoint over ``rows`` (``model``, ``score``, ``label``): the ROC AUC over
    pairs of places of the same model (``validation.within_group_auc``)."""

    from mining_pipeline.core.drilling.validation import within_group_auc

    if rows.empty:
        return None
    value, _ = within_group_auc(rows["score"], rows["label"], rows["model"])
    return value


def _blocks(rows: pd.DataFrame) -> tuple[list[np.ndarray], list[tuple], list[tuple]]:
    """Each independence group's rows in a fixed order, the signature that says which groups
    may exchange labels (its models and abstentions, in that order) and its labels."""

    order = rows.sort_values(["group", "model", "abstained", "unit"], kind="stable")
    found, signatures, labels = [], [], []
    for _, part in order.groupby("group", sort=True):
        found.append(part.index.to_numpy())
        signatures.append(tuple(zip(part["model"], part["abstained"].astype(bool), strict=True)))
        labels.append(tuple(part["label"].astype(bool)))
    return found, signatures, labels


def _arrangements(signatures: Sequence[tuple], labels: Sequence[tuple]) -> int:
    """How many distinct labellings the matched permutation can make: within each class of
    exchangeable groups, the arrangements of its groups' label blocks, identical blocks
    counted once."""

    total = 1
    for signature in set(signatures):
        blocks = [
            label for found, label in zip(signatures, labels, strict=True) if found == signature
        ]
        ways = math.factorial(len(blocks))
        for repeated in Counter(blocks).values():
            ways //= math.factorial(repeated)
        total *= ways
    return total


def matched_null(rows: pd.DataFrame, draws: int, seed: int) -> tuple[np.ndarray, int]:
    """The endpoint under the matched-coverage null: whole groups' label blocks exchanged only
    among groups of the same models and abstention pattern, scores, models and abstentions kept
    where they are; with the number of distinct arrangements the null can make."""

    rows = rows.reset_index(drop=True)
    index, signatures, labels = _blocks(rows)
    arrangements = _arrangements(signatures, labels)
    classes: dict[tuple, list[int]] = {}
    for k, signature in enumerate(signatures):
        classes.setdefault(signature, []).append(k)
    rng = np.random.default_rng(seed)
    values = []
    label = rows["label"].astype(bool).to_numpy().copy()
    for _ in range(int(draws)):
        drawn = label.copy()
        for members in classes.values():
            for target, source in zip(members, rng.permutation(members), strict=True):
                drawn[index[target]] = labels[source]
        found = endpoint(rows.assign(label=drawn))
        if found is not None:
            values.append(found)
    return np.asarray(values, dtype=float), arrangements


def evaluate(rows: pd.DataFrame, protocol: Protocol) -> dict[str, Any]:
    """The primary endpoint of one dataset, its interval, its matched null and its verdict.

    ``rows`` holds one row per model and place: ``model``, ``unit`` (the place), ``group`` (its
    independence group), ``label``, ``score`` and ``abstained``; an abstained place's score is
    the protocol's ``abstained_score`` whatever it holds."""

    from mining_pipeline.core.drilling.validation import cluster_bootstrap

    rows = rows.reset_index(drop=True)
    rows = rows.assign(
        score=np.where(
            rows["abstained"].astype(bool), protocol.endpoint.abstained_score, rows["score"]
        ),
        label=rows["label"].astype(bool),
    )
    accept = protocol.acceptance
    value = endpoint(rows)
    groups = int(rows["group"].nunique())
    outcome = {
        "reaching": int(rows.loc[rows["label"], "group"].nunique()),
        "not_reaching": int(rows.loc[~rows["label"], "group"].nunique()),
    }
    found: dict[str, Any] = {
        "endpoint": protocol.endpoint.name,
        "value": value,
        "places": int(rows["unit"].nunique()),
        "groups": groups,
        "groups_by_outcome": outcome,
        "models": sorted(rows["model"].unique()),
        "abstained_places": int(rows.loc[rows["abstained"].astype(bool), "unit"].nunique()),
    }
    short = []
    if value is None:
        short.append("no model holds both outcomes, so the endpoint is undefined")
    if groups < accept.minimum_groups:
        short.append(f"{groups} independence groups; {accept.minimum_groups} needed")
    if min(outcome.values()) < accept.minimum_groups_per_outcome:
        short.append(
            f"{outcome['reaching']} groups reach the cut and {outcome['not_reaching']} do not; "
            f"{accept.minimum_groups_per_outcome} of each needed"
        )
    null, arrangements = matched_null(rows, protocol.null.draws, protocol.null.seed)
    found["null_arrangements"] = arrangements
    if arrangements < math.ceil(1.0 / accept.significance):
        short.append(
            f"the matched null makes {arrangements} distinct arrangements, too few for any to "
            f"reach the {accept.significance:g} level"
        )
    lower = median = p_value = None
    if value is not None:

        def statistic(drawn):
            return endpoint(rows.iloc[drawn])

        interval = cluster_bootstrap(
            statistic,
            rows["group"].to_numpy(),
            draws=protocol.resampling.draws,
            seed=protocol.resampling.seed,
            confidence=protocol.resampling.confidence,
        )
        lower = interval["interval"][0] if interval["interval"] else None
        median = float(np.median(null)) if null.size else None
        # The observed arrangement counts among the draws (Phipson and Smyth 2010), so the
        # p-value is never zero.
        p_value = float((1 + np.sum(null >= value)) / (1 + null.size)) if null.size else None
        found |= {
            "interval": interval["interval"],
            "resamples": interval["resamples"],
            "null_median": median,
            "p_value": p_value,
        }
    if short:
        return {**found, "verdict": INSUFFICIENT, "reason": "; ".join(short)}
    if p_value is None or lower is None or median is None:
        return {**found, "verdict": INSUFFICIENT, "reason": "the interval or the null is undefined"}
    met = p_value <= accept.significance and lower > median
    reason = (
        f"p {p_value:.3g} against the matched null (at most {accept.significance:g} needed); "
        f"the interval's lower bound {lower:.3g} against the null's median {median:.3g}"
    )
    return {**found, "verdict": MEETS if met else DOES_NOT_MEET, "reason": reason}
