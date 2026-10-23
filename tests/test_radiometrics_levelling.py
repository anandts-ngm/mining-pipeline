"""Gamma-ray survey lines, blocks, crossovers and flight levelling on synthetic flights."""

import json
import math

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.radiometrics import lag, levelling
from mining_pipeline.core.radiometrics.contracts import RadiometricSettings
from mining_pipeline.core.radiometrics.lines import survey_lines_of
from mining_pipeline.strict_json import dump_json, finite_or_none

VALUES = {
    "k_pct": 1.5,
    "eth_ppm": 10.0,
    "tc_cps_at_reference": 160.0,
    "eu_ppm": 3.0,
}
RELATIVE_COUNTING = {"k_pct": 0.10, "eth_ppm": 0.12, "tc_cps_at_reference": 0.04, "eu_ppm": 0.3}


def _leg(x0, y0, x1, y1, step_m=12.0) -> pd.DataFrame:
    count = int(round(math.hypot(x1 - x0, y1 - y0) / step_m)) + 1
    return pd.DataFrame(
        {
            "x": np.linspace(x0, x1, count),
            "y": np.linspace(y0, y1, count),
            "heading_deg": math.degrees(math.atan2(x1 - x0, y1 - y0)) % 360,
            "qc_speed": True,
        }
    )


def _turn(x, y) -> pd.DataFrame:
    """Three slow records between legs, which no line may take."""

    return pd.DataFrame({"x": [x] * 3, "y": [y] * 3, "heading_deg": np.nan, "qc_speed": False})


def _flight(name: str, legs, *, start_ms: float, level: float = 0.0, rng=None) -> pd.DataFrame:
    parts = []
    for leg in legs:
        parts.append(_leg(*leg))
        parts.append(_turn(leg[2], leg[3]))
    frame = pd.concat(parts, ignore_index=True)
    frame["recording"] = name
    frame["export"] = name[:8]
    frame["centre_time_ms"] = start_ms + 3000.0 * np.arange(len(frame))
    frame["qc_position"] = True
    frame["clearance_m"] = 30.0
    frame["accepted"] = frame.qc_speed
    frame["footprint_clearance_m"] = 30.0
    frame["air_density_kg_m3"] = 0.95
    # A smooth ground field, scaled by the flight's level, with counting noise.
    field = 1 + 0.1 * np.sin(frame.x / 150.0) * np.cos(frame.y / 170.0)
    for column, value in VALUES.items():
        relative = RELATIVE_COUNTING[column]
        noise = 1 + relative * rng.standard_normal(len(frame)) if rng is not None else 1.0
        scale = math.exp(level) if column != "eu_ppm" else 1.0
        frame[column] = value * field * scale * noise
        frame[f"{column}_sigma_counting"] = value * field * scale * relative
        frame[f"{column}_sigma_height"] = 0.0
        frame[f"{column}_sigma"] = frame[f"{column}_sigma_counting"]
    return frame


def _survey(levels: dict[str, float], *, seed: int | None = 0) -> pd.DataFrame:
    """North-south lines 40 m apart flown two to a flight, east-west ties 100 m apart flown two
    to a flight, and a second, north-east block over the same ground with its own north-west
    tie. Without a seed the records carry no counting noise."""

    rng = np.random.default_rng(seed) if seed is not None else None
    flights = []
    start = 1_790_000_000_000.0
    for index in range(10):
        legs = [
            (80.0 * index, 0.0, 80.0 * index, 600.0),
            (80.0 * index + 40, 600.0, 80.0 * index + 40, 0.0),
        ]
        name = f"P{index:02d}"
        flights.append(_flight(name, legs, start_ms=start, level=levels.get(name, 0.0), rng=rng))
        start += 3_600_000
    for index, y in enumerate((50.0, 250.0, 450.0)):
        name = f"T{index:02d}"
        legs = [(-20.0, y, 790.0, y), (790.0, y + 100, -20.0, y + 100)]
        flights.append(_flight(name, legs, start_ms=start, level=levels.get(name, 0.0), rng=rng))
        start += 3_600_000
    north_east = [(200.0 + 40 * i, 0.0 - 40 * i, 600.0 + 40 * i, 400.0 - 40 * i) for i in range(4)]
    flights.append(_flight("N00", north_east, start_ms=start, rng=rng))
    start += 3_600_000
    flights.append(_flight("N01", [(220.0, 380.0, 520.0, 80.0)], start_ms=start, rng=rng))
    records = pd.concat(flights, ignore_index=True)
    return records


def test_lines_form_blocks_by_direction_before_distance():
    records = _survey({})

    lines, line_id = survey_lines_of(records, RadiometricSettings(), 32646)

    roles = lines.groupby(["block_id", "line_role"]).size().to_dict()
    # The north-east block overlaps the north-south one but is its own block with its own tie.
    assert roles == {
        ("RAD-B01", "production"): 20,
        ("RAD-B01", "tie"): 6,
        ("RAD-B02", "production"): 4,
        ("RAD-B02", "tie"): 1,
    }
    assert line_id[~records.qc_speed].isna().all()
    first = lines.iloc[0]
    assert first.length_m == pytest.approx(600.0) and first.straightness == pytest.approx(1.0)
    assert lines.line_id.is_unique


def test_a_crossover_compares_window_means_on_the_log_scale():
    levels = {"P00": 0.05, "T00": -0.02}
    records = _survey(levels, seed=None)
    settings = RadiometricSettings()
    lines, line_id = survey_lines_of(records, settings, 32646)
    records["line_id"] = line_id

    table = levelling.crossover_values(records, lines, settings)

    assert set(table.kind) == {"tie", "block"}
    pair = table[(table.flight_a == "P00") & (table.flight_b == "T00")].iloc[0]
    # Without noise only the flights' levels and the field's change across the windows remain.
    assert pair.residual_k_ln == pytest.approx(0.07, abs=0.01)
    assert pair.residual_eu_ppm == pytest.approx(0.0, abs=0.03)
    # A window reaches at most halfway to the line's next crossing: the production line's next
    # tie is 100 m (eight records) on, the tie's next production line 40 m (three records).
    assert pair.records_a == 7 and pair.records_b == 3
    used: set[tuple[str, int]] = set()
    for side in ("a", "b"):
        for line_id, position, count in zip(
            table[f"line_{side}"].astype(str),
            table[f"position_{side}"].to_numpy(dtype=float),
            table[f"records_{side}"].to_numpy(dtype=int),
            strict=True,
        ):
            centre, half = int(round(float(position))), (int(count) - 1) // 2
            window = {(line_id, step) for step in range(centre - half, centre + half + 1)}
            assert not window & used
            used |= window
    # Counting sigma of each mean is the records' sigmas summed in quadrature over their count.
    relative = RELATIVE_COUNTING["k_pct"]
    assert pair.counting_uncertainty_k_ln == pytest.approx(
        math.hypot(relative / math.sqrt(7), relative / math.sqrt(3)), rel=0.02
    )


def test_flight_levels_are_found_shrunk_and_applied_only_when_they_help():
    rng = np.random.default_rng(5)
    flights = [f"P{index:02d}" for index in range(10)] + [f"T{index:02d}" for index in range(3)]
    truth = dict(zip(flights, rng.normal(0.0, 0.06, len(flights)), strict=True))
    records = _survey(truth, seed=1)
    settings = RadiometricSettings()
    lines, line_id = survey_lines_of(records, settings, 32646)
    records["line_id"] = line_id
    table = levelling.crossover_values(records, lines, settings)

    report = levelling.level(table, lines, settings)

    k = report["quantities"]["k"]
    assert k["applied"] and k["likelihood_ratio_omega_zero"] > levelling.LIKELIHOOD_RATIO_5_PERCENT
    assert k["omega_interval_95"][0] < 0.06 < k["omega_interval_95"][1]
    assert k["held_out"]["misfit_with"] < k["held_out"]["misfit_without"]
    assert k["misfit_after"] < k["misfit_before"]
    fitted = np.array([k["offsets"][flight] for flight in flights])
    true = np.array([truth[flight] for flight in flights])
    # The offsets remove the levels, so they track minus the truth, up to a common shift.
    assert np.corrcoef(fitted, -true)[0, 1] > 0.9
    eu = report["quantities"]["eu"]
    assert not eu["applied"] and eu["reason"].startswith("eU is assessed")
    levelled = levelling.apply(records, report, lines)
    flight = records.recording == "P03"
    factor = math.exp(k["offsets"]["P03"])
    assert levelled.loc[flight, "k_pct_levelled"].to_numpy() == pytest.approx(
        records.loc[flight, "k_pct"].to_numpy() * factor
    )
    # The levelled sigma adds the offset's own standard error, in proportion to the value.
    level = levelled.loc[flight, "k_pct_levelled"].to_numpy() * k["offset_standard_errors"]["P03"]
    assert levelled.loc[flight, "k_pct_levelled_sigma_level"].to_numpy() == pytest.approx(level)
    assert levelled.loc[flight, "k_pct_levelled_sigma"].to_numpy() == pytest.approx(
        np.hypot(records.loc[flight, "k_pct_sigma"].to_numpy() * factor, level)
    )
    assert 0 < k["offset_standard_errors"]["P03"] < k["omega"]
    assert (levelled.loc[flight, "level_status_k"] == "levelled").all()
    assert (levelled.eu_ppm_levelled == records.eu_ppm).all()
    entry = levelling.ledger_entry(report, settings)
    assert entry["state"].startswith("applied by flight for K")
    assert "eU" not in entry["state"]


def test_without_flight_levels_nothing_is_applied():
    records = _survey({}, seed=2)
    settings = RadiometricSettings()
    lines, line_id = survey_lines_of(records, settings, 32646)
    records["line_id"] = line_id
    table = levelling.crossover_values(records, lines, settings)

    report = levelling.level(table, lines, settings)

    assert not any(entry["applied"] for entry in report["quantities"].values())
    levelled = levelling.apply(records, report, lines)
    assert (levelled.k_pct_levelled == records.k_pct).all()
    assert levelling.ledger_entry(report, settings)["state"] == "assessed, not applied"


def test_the_likelihood_recovers_known_spreads():
    rng = np.random.default_rng(11)
    flights = [f"F{index}" for index in range(30)]
    level = rng.normal(0.0, 0.04, len(flights))
    first = rng.integers(0, len(flights), 800)
    second = (first + rng.integers(1, len(flights), 800)) % len(flights)
    counting = np.full(800, 0.04)
    residuals = level[first] - level[second] + rng.normal(0.0, np.hypot(counting, 0.03))
    likelihood = levelling._Likelihood(
        residuals, counting, [flights[i] for i in first], [flights[i] for i in second]
    )

    best = likelihood.fit()

    assert best.tau == pytest.approx(0.03, rel=0.3)
    assert best.omega == pytest.approx(0.04, rel=0.3)
    low, high = likelihood.interval("omega", best)
    assert high is not None and low < 0.04 < high and low < best.omega < high


@pytest.mark.parametrize("true_lag_s", [-1.0, 0.5])
def test_the_lag_test_finds_a_known_lag_on_lines_flown_both_ways(true_lag_s):
    records = _survey({}, seed=None)
    settings = RadiometricSettings(bootstrap_samples=50)
    lines, line_id = survey_lines_of(records, settings, 32646)
    records["line_id"] = line_id
    records["horizontal_speed_m_s"] = 4.0
    # A sharp east-west ridge crosses every north-south line; each record's value is the ridge at
    # where it truly was, while its position is where the lag puts it.
    records["tc_cps_at_reference"] = 160.0 * (
        1 + 0.3 * np.exp(-(((records.y - 300.0) / 40.0) ** 2))
    )
    heading = np.radians(records.heading_deg.fillna(0.0))
    records["x"] = records.x - np.sin(heading) * 4.0 * true_lag_s
    records["y"] = records.y - np.cos(heading) * 4.0 * true_lag_s

    result = lag.lag_test(records, lines, settings)

    block = result["blocks"]["RAD-B01"]
    assert block["pairs"] >= 10
    assert block["lag_s"] == pytest.approx(true_lag_s, abs=0.11)
    entry = lag.ledger_entry(result, settings)
    assert entry["state"] == "measured, not applied"
    declared = lag.ledger_entry(result, RadiometricSettings(lag_ms=-1000.0))
    assert declared["state"] == "applied as declared"


def test_flight_levels_are_unknown_when_no_crossover_joins_two_flights():
    # One recording flies every line and tie, so every crossover lies within one flight.
    records = _survey({}, seed=3).assign(recording="ONE")
    settings = RadiometricSettings()
    lines, line_id = survey_lines_of(records, settings, 32646)
    records["line_id"] = line_id
    table = levelling.crossover_values(records, lines, settings)

    report = levelling.level(table, lines, settings)

    k = report["quantities"]["k"]
    assert k["omega"] is None and k["likelihood_ratio_omega_zero"] is None
    assert not k["applied"] and k["reason"].startswith("flight levels not identifiable")
    assert k["tau"] >= 0
    levelled = levelling.apply(records, report, lines)
    assert (levelled.k_pct_levelled == records.k_pct).all()
    assert (levelled.level_status_k == "not levelled").all()


def test_a_block_no_flight_mostly_flies_keeps_its_own_verdict():
    rng = np.random.default_rng(4)
    start = 1_790_000_000_000.0
    flights = []
    for index in range(4):
        legs = [
            (80.0 * index, 0.0, 80.0 * index, 600.0),
            (80.0 * index + 40, 600.0, 80.0 * index + 40, 0.0),
        ]
        flights.append(_flight(f"P{index:02d}", legs, start_ms=start, rng=rng))
        start += 3_600_000
    flights.append(
        _flight(
            "T00",
            [(-20.0, 50.0, 330.0, 50.0), (330.0, 450.0, -20.0, 450.0)],
            start_ms=start,
            rng=rng,
        )
    )
    start += 3_600_000
    # Each north-south flight also flies one short north-east line, and the north-east tie is
    # flown by the east-west tie's flight, so no flight flies mostly north-east lines.
    for index in range(4):
        x = 600.0 + 60.0 * index
        flights.append(
            _flight(f"P{index:02d}", [(x, 0.0, x + 300.0, 300.0)], start_ms=start, rng=rng)
        )
        start += 3_600_000
    flights.append(_flight("T00", [(600.0, 300.0, 900.0, 0.0)], start_ms=start, rng=rng))
    records = pd.concat(flights, ignore_index=True)
    settings = RadiometricSettings()
    lines, line_id = survey_lines_of(records, settings, 32646)
    records["line_id"] = line_id
    north_east = lines.loc[(lines.azimuth_deg % 180).between(30, 60), "block_id"].unique()
    table = levelling.crossover_values(records, lines, settings)

    report = levelling.level(table, lines, settings)

    assert len(north_east) == 1
    verdicts = {block["block_id"]: block for block in report["quantities"]["k"]["blocks"]}
    assert north_east[0] in verdicts
    assert verdicts[north_east[0]]["crossovers"] == int((table.block_id == north_east[0]).sum()) > 0


def _straight(x0, y0, heading_deg, count, *, start_ms=0.0, step_m=12.0) -> pd.DataFrame:
    angle = math.radians(heading_deg)
    distance = step_m * np.arange(count)
    return pd.DataFrame(
        {
            "x": x0 + np.sin(angle) * distance,
            "y": y0 + np.cos(angle) * distance,
            "heading_deg": heading_deg % 360,
            "centre_time_ms": start_ms + 3000.0 * np.arange(count),
        }
    )


def _track(*parts: pd.DataFrame) -> pd.DataFrame:
    frame = pd.concat(parts, ignore_index=True)
    return frame.assign(
        recording="R",
        export="R",
        qc_position=True,
        qc_speed=True,
        clearance_m=30.0,
        accepted=True,
    )


def _split(frame: pd.DataFrame, **settings) -> list[int]:
    lines, _ = survey_lines_of(frame, RadiometricSettings(**settings), 32646)
    return sorted(lines.records.tolist())


def test_lines_break_at_a_gap_in_time():
    first = _straight(0.0, 0.0, 0.0, 30)
    # Seven seconds pass before the next record: more than line_max_gap_s.
    second = _straight(0.0, 360.0, 0.0, 30, start_ms=float(first.centre_time_ms.iloc[-1]) + 7000)

    assert _split(_track(first, second)) == [30, 30]
    assert _split(_track(first, second), line_max_gap_s=8.0) == [60]


def test_lines_break_where_the_heading_turns_past_the_limit():
    first = _straight(0.0, 0.0, 0.0, 30)
    end_x, end_y = float(first.x.iloc[-1]), float(first.y.iloc[-1])
    times = float(first.centre_time_ms.iloc[-1]) + 3000

    for turn, expected in ((10.0, [60]), (20.0, [30, 30])):
        second = _straight(end_x, end_y + 12.0, turn, 30, start_ms=times)
        assert _split(_track(first, second)) == expected


def test_a_zigzag_run_is_not_a_line_unless_straightness_allows_it():
    # Legs of three records at +-30 degrees: within a 70 degree heading limit, but the run's ends
    # lie only cos(30) = 0.87 of its path apart.
    heading = np.where((np.arange(48) // 3) % 2 == 0, 30.0, -30.0)
    zigzag = _track(
        pd.DataFrame(
            {
                "x": np.cumsum(12.0 * np.sin(np.radians(heading))),
                "y": np.cumsum(12.0 * np.cos(np.radians(heading))),
                "heading_deg": heading % 360,
                "centre_time_ms": 3000.0 * np.arange(48),
            }
        )
    )

    assert _split(zigzag, line_heading_break_deg=70.0) == []
    assert _split(zigzag, line_heading_break_deg=70.0, line_min_straightness=0.8) == [48]


def test_a_short_run_is_not_a_line():
    # Nine records last 24 s, short of line_min_duration_s.
    assert _split(_track(_straight(0.0, 0.0, 0.0, 9, step_m=25.0))) == []
    assert _split(_track(_straight(0.0, 0.0, 0.0, 11, step_m=25.0))) == [11]


def test_common_flight_levels_stand_out_from_shared_crossover_noise():
    settings = RadiometricSettings()
    flights = [f"P{index:02d}" for index in range(10)] + [f"T{index:02d}" for index in range(3)]
    common = dict(zip(flights, np.random.default_rng(9).normal(0.0, 0.06, 13), strict=True))
    shares = {}
    for label, levels, seed in (("common", common, 5), ("none", {}, 2)):
        records = _survey(levels, seed=seed)
        lines, line_id = survey_lines_of(records, settings, 32646)
        records["line_id"] = line_id
        table = levelling.crossover_values(records, lines, settings)
        report = levelling.level(table, lines, settings)
        factor = levelling.common_factor(report, table, records, permutations=100, seed=0)
        shares[label] = {
            pair: entry["share_of_null_at_least_observed"]
            for pair, entry in factor["correlation"].items()
        }

    # One level shared by every quantity correlates their offsets beyond what shuffled
    # crossovers, carrying the same shared noise, give.
    assert all(share <= 0.05 for share in shares["common"].values())
    # Without flight levels, K and eTh correlate no more than the shuffles do.
    assert shares["none"]["k-eth"] > 0.05


def test_a_lone_line_is_its_own_unlevelled_block_and_the_report_writes_as_json():
    records = pd.concat(
        [
            _survey({}, seed=6),
            _flight("L00", [(5000.0, 0.0, 5000.0, 600.0)], start_ms=1_800_000_000_000.0),
        ],
        ignore_index=True,
    )
    settings = RadiometricSettings()
    lines, line_id = survey_lines_of(records, settings, 32646)
    records["line_id"] = line_id
    lone = lines.loc[lines.recording == "L00", "block_id"].item()
    table = levelling.crossover_values(records, lines, settings)

    report = levelling.level(table, lines, settings)

    block = next(item for item in report["quantities"]["k"]["blocks"] if item["block_id"] == lone)
    assert block["verdict"] == "not_levelled" and block["crossovers"] == 0
    assert math.isnan(block["rms_before_k_ln"])
    written = json.loads(dump_json(finite_or_none(report)))
    block = next(item for item in written["quantities"]["k"]["blocks"] if item["block_id"] == lone)
    assert block["rms_before_k_ln"] is None
    assert finite_or_none({"a": [1.0, float("inf"), (float("nan"), 2)]}) == {
        "a": [1.0, None, [None, 2]]
    }


def test_crossovers_between_blocks_count_for_both_and_record_status_follows_the_verdict():
    rng = np.random.default_rng(5)
    flights = [f"P{index:02d}" for index in range(10)] + [f"T{index:02d}" for index in range(3)]
    truth = dict(zip(flights, rng.normal(0.0, 0.06, len(flights)), strict=True))
    records = _survey(truth, seed=1)
    settings = RadiometricSettings()
    lines, line_id = survey_lines_of(records, settings, 32646)
    records["line_id"] = line_id
    table = levelling.crossover_values(records, lines, settings)
    report = levelling.level(table, lines, settings)

    levelled = levelling.apply(records, report, lines)

    k = report["quantities"]["k"]
    assert k["applied"]
    between_blocks = table[table.kind == "block"]
    assert len(between_blocks) > 0
    for block in k["blocks"]:
        own = (table.block_id == block["block_id"]) | (table.block_id_b == block["block_id"])
        assert block["crossovers"] == int((own & table.residual_k_ln.notna()).sum())
    verdict = {block["block_id"]: block["verdict"] for block in k["blocks"]}
    on_lines = levelled[levelled.line_id.notna()]
    block_of = on_lines.line_id.map(dict(zip(lines.line_id, lines.block_id, strict=True)))
    passed = block_of.map(verdict).isin({"accepted", "partly_accepted"})
    assert (on_lines.level_status_k[~passed] != "levelled").all()
    assert (on_lines.level_status_k[passed].isin({"levelled", "untied"})).all()
    assert on_lines.level_offset_k[~passed].isna().all()


@pytest.mark.parametrize("seed", [2, 7, 8, 12])
def test_k_and_eth_offsets_correlate_no_more_than_shared_noise_without_flight_levels(seed):
    settings = RadiometricSettings()
    records = _survey({}, seed=seed)
    lines, line_id = survey_lines_of(records, settings, 32646)
    records["line_id"] = line_id
    table = levelling.crossover_values(records, lines, settings)
    report = levelling.level(table, lines, settings)

    factor = levelling.common_factor(report, table, records, permutations=100, seed=0)

    assert factor["evidence_pair"] == "k-eth"
    pair = factor["correlation"]["k-eth"]
    assert pair["share_of_null_at_least_observed"] > 0.05
