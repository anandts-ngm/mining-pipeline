"""The body tests of a drill calculation's geophysical members, each kept in the run's
:class:`~mining_pipeline.core.interpretation.body_test_cache.BodyTestCache` under a key naming
the content of the files it reads and every setting it takes, so a sensitivity variant that
changes none of them is handed the run's test (see :mod:`body_test_cache`).

A section is tested at each distance across its line on its own (:func:`ip_line_test`), a
joint 3-D model at the grid cells beside its lines (:func:`ip_volume_test`) and a magnetic
block at the cells inside it (:func:`magnetic_block_test`); each fits its readings' background
through the cache, so a test of other cells or cubes against the same readings refits nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from mining_pipeline.core.interpretation.body_test_cache import (
    BodyTestCache,
    digest,
    files_digest,
)
from mining_pipeline.core.interpretation.volume_body_test import VolumeTest

__all__ = ["ip_line_test", "ip_volume_test", "magnetic_block_test"]


def ip_line_test(
    path: str, body_test: dict[str, Any], offsets: np.ndarray, cache: BodyTestCache
) -> dict[str, Any]:
    """Every section cell's body estimate at each offset across the line, for one line.

    Each offset's estimates are kept in the run's ``cache`` by the section's files, the cube's
    size and the offset: a cube's response at one offset is computed from that offset alone and
    tested against the background of the line's readings, so the run's offsets serve a variant
    that reads the line out to a farther lateral limit, and only the new offsets are tested.
    """

    from mining_pipeline.core.interpretation.body_detection import fit_background
    from mining_pipeline.core.ip.body_response import (
        cube_responses,
        line_sensitivity,
        section_files,
    )

    size = float(body_test["body_size_m"])
    line = files_digest(section_files(path))
    keys = [("ip line offset", line, size, float(offset)) for offset in offsets]
    found: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    for k, key in enumerate(keys):
        kept = cache.get(key)
        if kept is not None:
            found[k] = kept
    missing = [k for k in range(len(keys)) if k not in found]
    # The line's own record: its background's, and how its section's cells were rebuilt.
    described: dict[str, Any] | None = cache.get(("ip line", line))
    if missing or described is None:
        section = line_sensitivity(path)
        readings = section.readings
        pseudo_depth = readings["pseudo_depth_m"].to_numpy(float)
        background = fit_background(
            readings[["pseudo_x_m", "pseudo_depth_m"]].to_numpy(float),
            readings["m_mv_v"].to_numpy(float),
            readings["m_uncertainty_mv_v"].to_numpy(float),
            np.column_stack([np.ones(len(readings)), pseudo_depth / 100.0]),
            anisotropic=True,
            cache=cache,
        )
        rows = np.arange(len(section.core_cells))
        if missing:
            responses = cube_responses(section, rows, size_m=size, offsets_m=offsets[missing])
            for position, k in enumerate(missing):
                found[k] = cache.keep(keys[k], background.estimates(responses[position]))
        described = cache.keep(
            ("ip line", line),
            {
                **background.record(),
                "rebuilt_section_cells_matched": section.matched,
                "section_cells": len(rows),
            },
        )
    line_record = dict(described)
    matched = line_record.pop("rebuilt_section_cells_matched")
    cells = line_record.pop("section_cells")
    return {
        "estimate": np.stack([found[k][0] for k in range(len(keys))]),
        "information": np.stack([found[k][1] for k in range(len(keys))]),
        "record": {
            **line_record,
            "body_size_m": size,
            "offsets_m": offsets.tolist(),
            "rebuilt_section_cells_matched": matched,
            "section_cells": cells,
        },
    }


def ip_volume_test(
    path: str,
    files: list[Path],
    body_test: dict[str, Any],
    centres: np.ndarray,
    cache: BodyTestCache,
) -> VolumeTest:
    """A joint model's cube at each grid cell centre in ``centres``, tested against the readings
    of the fit whose ground holds it (``volume_body_test.volume_test``), kept in the run's
    ``cache`` by the model's files (the model at ``path`` and ``files``, its record and fitted
    readings), the cube's size and the centres. A test of other centres reuses the backgrounds
    fitted to the same readings."""

    from mining_pipeline.core.interpretation.volume_body_test import volume_test

    size = float(body_test["body_size_m"])
    key = ("ip volume", files_digest([Path(path), *files]), size, digest(centres))
    return cache.remember(key, lambda: volume_test(path, files, size, centres, cache=cache))


def magnetic_block_test(
    path: str,
    kind: str,
    body_test: dict[str, Any],
    centres: np.ndarray,
    ground: np.ndarray,
    cells: np.ndarray,
    cache: BodyTestCache,
) -> dict[str, Any]:
    """The body estimate of every listed cell for one magnetic block's readings, kept in the
    run's ``cache`` by the block's files, its kind, the cube's size and the cells.

    ``ground`` is each cell's ground elevation, where its body is cut off. A body whose signature
    is undefined at some reading (a reading on its edge) is left untested: no information.
    """

    from mining_pipeline.core.interpretation.body_detection import fit_background
    from mining_pipeline.core.magnetics.body_response import (
        block_files,
        block_readings,
        cube_anomalies,
    )

    size = float(body_test["body_size_m"])
    # The cells' indices alone would let another grid's cells with the same indices reuse this
    # block's estimates, so the key holds where each cell's body stands and where it is cut off.
    key = (
        "magnetic block",
        files_digest(block_files(path, kind)),
        kind,
        size,
        digest(
            np.asarray(cells, dtype=np.int64),
            np.asarray(centres, dtype=float)[cells],
            np.asarray(ground, dtype=float)[cells],
        ),
    )

    def test() -> dict[str, Any]:
        readings = block_readings(path, kind)
        xy = readings.receivers[:, :2]
        centred = (xy - xy.mean(axis=0)) / 1000.0
        background = fit_background(
            xy,
            readings.observed_nt,
            readings.uncertainty_nt,
            np.column_stack([np.ones(len(xy)), centred]),
            cache=cache,
        )
        vector = kind == "mvi"
        estimates, information = [], []
        untested = 0
        for start in range(0, len(cells), 2000):
            chosen = cells[start : start + 2000]
            responses = cube_anomalies(
                readings, centres[chosen], size, tops=ground[chosen], vector=vector
            )
            broken = ~np.isfinite(responses).all(
                axis=tuple(i for i in range(responses.ndim) if i != 1)
            )
            responses[:, broken] = 0.0
            untested += int(broken.sum())
            estimate, info = background.estimates(responses)
            estimates.append(estimate)
            information.append(info)
        shape = (0, 3) if vector else (0,)
        return {
            "estimate": np.concatenate(estimates) if estimates else np.zeros(shape),
            "information": np.concatenate(information)
            if information
            else np.zeros(shape + shape[1:]),
            "record": {
                **background.record(),
                "body_size_m": size,
                "magnetisation": "in any direction (remanence allowed)"
                if vector
                else "along the inducing field",
                "tested_cells": len(cells),
                "untested_cells": untested,
            },
        }

    return cache.remember(key, test)
