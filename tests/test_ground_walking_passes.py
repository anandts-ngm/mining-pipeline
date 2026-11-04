"""Walking-magnetometer lines are the walkers' passes, however far they stray from the line.

Nudengiin Khar's walkers kept to north-south lines 100 m apart but strayed tens of metres either
side and stepped round obstacles; lines reconstructed from straight runs and 22 m bands kept a
third of the good readings and split the survey into 23 blocks.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from mining_pipeline.core.magnetics.contracts import CampaignSettings
from mining_pipeline.core.magnetics.ground import _line_spacing, process_ground_campaign
from tests.helpers.magnetics import GSM19W_V7_HEADER

EPSG = 32647
START = datetime(2025, 11, 2, 1, 0, tzinfo=UTC)


def _row(easting: float, northing: float, moment: datetime, field: float) -> str:
    return (
        f"{easting:010.2f}  {northing:010.2f}  {1765:06d}  {field:.2f} 99  000000.00 10 S "
        f"{moment.strftime('%H%M%S')}.0  0  0"
    )


def _wandering_day(path):
    """Three 1.5 km passes on lines 100 m apart, straying 25 m either side, with a 60 s step
    sideways round an obstacle halfway up the first, and 100 m crossings between the lines."""

    positions: list[tuple[float, float, str]] = []
    for number, line in enumerate((560_000.0, 560_100.0, 560_200.0)):
        northings = np.arange(4_945_000.0, 4_946_500.0, 1.2)
        if number % 2:
            northings = northings[::-1]
        for step, northing in enumerate(northings):
            easting = line + 25.0 * math.sin(step / 160.0)
            positions.append((easting, float(northing), "pass"))
            if number == 0 and step == len(northings) // 2:
                positions += [(easting + 0.7 * k, float(northing), "detour") for k in range(60)]
                positions += [
                    (easting + 42.0 - 0.7 * k, float(northing), "detour") for k in range(60)
                ]
        if number < 2:
            end_e, end_n, _ = positions[-1]
            positions += [(end_e + 1.2 * k, end_n, "crossing") for k in range(1, 70)]
    rows = []
    for second, (easting, northing, _kind) in enumerate(positions):
        moment = START + timedelta(seconds=second)
        field = 58_400.0 + 30.0 * math.exp(-((easting - 560_100.0) ** 2) / 5_000.0)
        rows.append(_row(easting, northing, moment, field))
    path.write_text(GSM19W_V7_HEADER + "\n".join(rows) + "\n", encoding="utf-8")
    return positions


def test_each_pass_is_one_line_with_its_strays_and_detours(tmp_path):
    import geopandas as gpd
    from shapely.geometry import box

    positions = _wandering_day(tmp_path / "walk.txt")
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(559_800.0, 4_944_800.0, 560_400.0, 4_946_700.0)], crs=f"EPSG:{EPSG}"
    )

    campaign = process_ground_campaign(
        (tmp_path / "walk.txt",),
        base=None,
        boundary=boundary,
        settings=CampaignSettings(target_epsg=EPSG, inversion_mode="off"),
    )

    lines = campaign.lines.sort_values("cross_coordinate_m")
    assert len(lines) == 3
    assert set(lines["block_id"]) == {"GROUND-B01"}
    assert np.diff(lines["cross_coordinate_m"].to_numpy()) == pytest.approx(
        [100.0, 100.0], abs=12.0
    )
    eastings = sorted(line.centroid.x for line in lines.geometry)
    assert eastings == pytest.approx([560_000.0, 560_100.0, 560_200.0], abs=15.0)
    on_lines = sum(kind == "pass" for _e, _n, kind in positions)
    assert len(campaign.observations) >= 0.95 * on_lines
    metrics = campaign.metrics
    assert 95.0 < float(metrics["line_spacing_nominal_m"]) < 105.0
    assert metrics["walking_passes"] == 3


def _alongside(count: int) -> np.ndarray:
    return np.tile([0.0, 1_500.0], (count, 1))


def test_line_spacing_is_the_period_the_pass_centres_line_up_at():
    rng = np.random.default_rng(7)
    lines = np.repeat(np.arange(0.0, 3_000.0, 100.0), 3)
    centres = lines + rng.normal(0.0, 12.0, lines.size)
    weights = rng.uniform(200.0, 2_000.0, lines.size)

    assert _line_spacing(centres, weights, _alongside(lines.size)) == pytest.approx(100.0, abs=2.0)

    irregular = np.array([0.0, 130.0, 170.0, 420.0, 610.0, 655.0, 980.0])
    gaps = np.diff(irregular)
    assert _line_spacing(irregular, np.ones(irregular.size), _alongside(irregular.size)) == (
        pytest.approx(np.median(gaps))
    )


def test_areas_laid_out_from_different_origins_keep_their_own_spacing():
    """Nergui Undur's walked areas have 50 m lines 25 m out of step with each other; across
    the whole survey their lines line up only at 25 m, within each area at 50 m."""

    first = np.arange(0.0, 1_250.0, 50.0) + 14.0
    second = np.arange(4_000.0, 6_000.0, 50.0) + 39.0
    centres = np.concatenate([first, second])
    weights = np.full(centres.size, 1_000.0)

    assert _line_spacing(centres, weights, _alongside(centres.size)) == pytest.approx(50.0)


def test_files_of_the_same_name_in_two_folders_are_two_walkers(tmp_path):
    """Walking files are named by day and walker, so two folders can hold files of one name;
    reading them as one track would interleave two walkers and break both lines."""

    import geopandas as gpd
    from shapely.geometry import box

    paths = []
    for folder, line in (("Walker A", 560_000.0), ("Walker B", 560_100.0)):
        rows = [
            _row(line, northing, START + timedelta(seconds=step), 58_400.0)
            for step, northing in enumerate(np.arange(4_945_000.0, 4_946_500.0, 1.2))
        ]
        path = tmp_path / folder / "walk.txt"
        path.parent.mkdir()
        path.write_text(GSM19W_V7_HEADER + "\n".join(rows) + "\n", encoding="utf-8")
        paths.append(path)
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(559_800.0, 4_944_800.0, 560_400.0, 4_946_700.0)], crs=f"EPSG:{EPSG}"
    )

    campaign = process_ground_campaign(
        tuple(paths),
        base=None,
        boundary=boundary,
        settings=CampaignSettings(target_epsg=EPSG, inversion_mode="off"),
    )

    assert len(campaign.lines) == 2
    eastings = sorted(line.centroid.x for line in campaign.lines.geometry)
    assert eastings == pytest.approx([560_000.0, 560_100.0], abs=1.0)
