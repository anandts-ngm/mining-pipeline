"""A block-averaged bin's predicted field as the mean of its own readings' responses.

A fit of block-averaged bins (``numerical_inversion._prepare_block_averaged``) observes each
bin as the weighted mean of its readings. The centre operator, the method of record, predicts it
as the model's response at the readings' mean position. Wherever the field curves inside a bin
the two differ: over a peak the centre reads more than the mean of the readings around it. On
known models (audit MAG-01, 16 December 2026) the centre missed the pooled response of a bin's
own readings by more than the bin's whole uncertainty in 19 to 24 of 240 flown bins over a 20 m
dyke and in 2 to 5 of 102 walked bins, and the bin's representation term (its readings' scatter
about a plane) cannot see a bias every reading of the bin shares.

The pooled operator (``inversion_bin_operator`` ``pooled``) predicts each bin as exactly what it
observes: the weighted mean, by ``source_weights``, of the responses at the positions of the
readings ``source_row_to_observation`` assigns to it, each reading placed as the
original-response check places it (``response_validation.placed_receivers``). Its kernel is the
projection of the readings' kernel onto the bins, P G, computed a block of whole bins at a time
so that the readings' kernel is never held whole: what is kept has one row per bin, the size of
the centre operator's, and costs the readings' kernel evaluations once to build. Within a bin
the readings are summed in their own order by one sparse product, so the kernel is the same, bit
for bit, whatever block it was built in. Without a stored kernel (``forward_only``) every
product evaluates the readings' kernel again.

Only total-field (TMI) data are pooled, the only component a magnetic fit uses. This module
holds the readings; ``pooled_operator.py`` the SimPEG simulations that evaluate them.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

import numpy as np

from mining_pipeline.core.magnetics.contracts import MagneticCampaignError

#: The largest block of the readings' kernel the pooled operator computes at once, in bytes
#: (``pooled_operator.py``). An execution setting: it changes how much memory a block holds,
#: not the kernel.
BLOCK_BYTES = 64 * 2**20
#: Why a pooled fit cannot place a bin, as its omission record states it
#: (``receiver_heights.without_observations``).
OMISSION_RULE = (
    "a pooled observation is evaluated at each of its readings; one whose own position, or one "
    "of whose readings, lies inside the model's ground at or below the terrain cannot stand "
    "above it, so it is left out of the fit"
)


@dataclass(frozen=True, eq=False)
class PooledReadings:
    """The readings a pooled fit evaluates, in bin order.

    ``positions`` (n, 3) are where each reading is evaluated, ``observation`` the bin each
    belongs to, non-decreasing, and ``weights`` its weight in that bin's mean; every bin of
    ``bins`` holds at least one reading and its weights sum to one.
    """

    positions: np.ndarray
    observation: np.ndarray
    weights: np.ndarray
    bins: int

    def __post_init__(self):
        positions = np.ascontiguousarray(self.positions, dtype=np.float64)
        observation = np.asarray(self.observation, dtype=np.int64)
        weights = np.asarray(self.weights, dtype=np.float64)
        count = len(observation)
        if positions.shape != (count, 3) or weights.shape != (count,):
            raise MagneticCampaignError("pooled readings need a position and a weight each")
        if not (np.isfinite(positions).all() and np.isfinite(weights).all()):
            raise MagneticCampaignError("pooled readings need finite positions and weights")
        if count and (np.diff(observation) < 0).any():
            raise MagneticCampaignError("pooled readings must be in the order of their bins")
        held = np.bincount(observation, minlength=self.bins) if count else np.zeros(self.bins)
        if len(held) != self.bins or (held == 0).any() or (observation < 0).any():
            raise MagneticCampaignError("every pooled bin needs readings, and only its own")
        sums = np.bincount(observation, weights=weights, minlength=self.bins)
        if (weights < 0).any() or not np.allclose(sums, 1.0, rtol=1e-12, atol=1e-12):
            raise MagneticCampaignError("a pooled bin's weights must be non-negative, summing to 1")
        object.__setattr__(self, "positions", positions)
        object.__setattr__(self, "observation", observation)
        object.__setattr__(self, "weights", weights)

    @property
    def starts(self) -> np.ndarray:
        """Where each bin's readings begin, and the end of the last (``bins + 1`` entries)."""

        return np.searchsorted(self.observation, np.arange(self.bins + 1))

    def projection(self):
        """P, bins by readings (CSR): each bin's row holds its readings' weights."""

        from scipy import sparse

        return sparse.csr_matrix(
            (self.weights, np.arange(len(self.weights)), self.starts),
            shape=(self.bins, len(self.weights)),
        )

    def subset(self, rows) -> PooledReadings:
        """The readings of the bins ``rows`` (indices of bins), renumbered in that order."""

        rows = np.asarray(rows, dtype=np.int64)
        starts = self.starts
        taken = np.concatenate(
            [np.arange(starts[row], starts[row + 1]) for row in rows] or [np.array([], int)]
        )
        return PooledReadings(
            self.positions[taken],
            np.repeat(np.arange(len(rows)), starts[rows + 1] - starts[rows]),
            self.weights[taken],
            len(rows),
        )

    def identity(self) -> str:
        """The SHA-256 of the positions, bins and weights."""

        digest = hashlib.sha256()
        for name, values in (
            ("positions", self.positions),
            ("observation", self.observation),
            ("weights", self.weights),
        ):
            array = np.ascontiguousarray(values, dtype="<f8")
            digest.update(name.encode())
            digest.update(str(array.shape).encode())
            digest.update(array.tobytes())
        return digest.hexdigest()


def pooled_readings(
    frame, prepared: dict, mesh, active, cell: float
) -> tuple[PooledReadings, dict]:
    """The readings behind ``prepared``'s bins, placed where the fit evaluates them, and the
    record of their placement.

    Each reading assigned to a bin (``source_row_to_observation`` at least zero) is placed by
    itself, as the original-response check places it: off the mesh's node planes, raised above
    the ground where it lies inside a ground cell, and off the node planes again. A reading
    recorded at or below the terrain inside a ground cell cannot be placed and the fit stops; a
    scope that declares such bins omitted leaves them out before this
    (``numerical_inversion._invert_scope``).
    """

    from mining_pipeline.core.magnetics.response_validation import placed_receivers

    membership = np.asarray(prepared["source_row_to_observation"], dtype=np.int64)
    weights = np.asarray(prepared["source_weights"], dtype=float)
    used = np.flatnonzero(membership >= 0)
    order = used[np.argsort(membership[used], kind="stable")]
    recorded = np.column_stack(
        (frame.geometry.x, frame.geometry.y, frame["gps_altitude_m"].to_numpy(float))
    )[order]
    placed, record = placed_receivers(
        recorded, frame["terrain_m"].to_numpy(float)[order], mesh, active, cell
    )
    readings = PooledReadings(placed, membership[order], weights[order], len(prepared["observed"]))
    return readings, {
        **record,
        "rule": "each reading of a bin placed by itself as the original-response check places "
        "it; " + record["rule"],
    }


def reading_receivers(frame, prepared: dict, mesh, cell: float) -> np.ndarray:
    """Each bin's readings, as recorded and off the node planes, in the order of
    ``prepared``'s bins; what :func:`unplaceable_bins` tests."""

    from mining_pipeline.core.magnetics.response_validation import off_node_planes

    membership = np.asarray(prepared["source_row_to_observation"], dtype=np.int64)
    recorded = np.column_stack(
        (frame.geometry.x, frame.geometry.y, frame["gps_altitude_m"].to_numpy(float))
    )
    return off_node_planes(recorded[membership >= 0], mesh, cell)


def unplaceable_bins(frame, prepared: dict, mesh, active, cell: float) -> np.ndarray:
    """Whether each bin holds a reading the placement rule cannot place: one recorded at or below
    the terrain inside a ground cell (``receiver_heights.unplaceable_receivers``)."""

    from mining_pipeline.core.magnetics.receiver_heights import unplaceable_receivers

    membership = np.asarray(prepared["source_row_to_observation"], dtype=np.int64)
    used = membership >= 0
    refused = unplaceable_receivers(
        reading_receivers(frame, prepared, mesh, cell),
        frame["terrain_m"].to_numpy(float)[used],
        mesh,
        active,
    )
    return np.bincount(membership[used][refused], minlength=len(prepared["observed"])) > 0


def workspace_bytes(prepared: dict) -> int:
    """The memory a pooled fit holds beyond the centre operator's: the readings' positions,
    bins and weights, their projection and one block of their kernel; nothing for a fit at the
    bins' centres."""

    readings = prepared.get("pooled_readings")
    if readings is None:
        return 0
    # A block of the readings' kernel and the bins' rows it is projected onto, no larger.
    return int(len(readings.weights) * (3 * 8 + 8 + 8 + 8 + 8) + 2 * BLOCK_BYTES)


def record(readings: PooledReadings) -> dict[str, Any]:
    """What a scope's record says of its pooled operator."""

    held = np.diff(readings.starts)
    return {
        "method": "pooled",
        "predicted_bin": "the weighted mean (source_weights) of the responses at the bin's own "
        "readings' positions, each placed as the original-response check places it",
        "kernel": "P G: the readings' prism kernel projected onto the bins a block of whole "
        "bins at a time; one row per bin is kept",
        "bins": int(readings.bins),
        "readings": len(readings.weights),
        "readings_per_bin_median": float(np.median(held)) if len(held) else 0.0,
        "readings_per_bin_maximum": int(held.max()) if len(held) else 0,
        "readings_sha256": readings.identity(),
        "block_bytes": BLOCK_BYTES,
        "basis": "audit MAG-01: a bin's centre misses its readings' pooled response where the "
        "field curves inside the bin, by more than the bin's uncertainty on known models",
    }
