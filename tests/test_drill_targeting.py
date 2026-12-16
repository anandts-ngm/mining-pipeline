import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.drilling.hole_evidence import HoleEvidence
from mining_pipeline.core.drilling.positions import HolePosition
from mining_pipeline.core.drilling.structure_zones import crush_zones
from mining_pipeline.core.interpretation.evidence_sources import downhole_favour
from mining_pipeline.core.interpretation.geophysical_members import within_line_ranks
from mining_pipeline.engine.workflows.drill_targeting import source_paths
from tests.helpers.ip import ELIGIBLE_SUPPORT

ELEMENTS = {
    "Cu": {"threshold": 0.1, "width_log10": 0.25},
    "Mo": {"threshold": 0.01, "width_log10": 0.25},
}


def test_an_interval_takes_its_strongest_metal_with_that_metal_reliability():
    table = pd.DataFrame(
        {
            "hole_id": ["A", "A", "A"],
            "from_m": [0.0, 0.0, 4.0],
            "to_m": [4.0, 4.0, 8.0],
            "element": ["Cu", "Mo", "Cu"],
            "value": [0.01, 0.05, 0.1],
            "reliability": [0.75, 0.5, 0.75],
        }
    )
    result = downhole_favour(table, ELEMENTS).sort_values("from_m")
    favour, reliability = result.favour.to_numpy(float), result.reliability.to_numpy(float)
    # Mo at five times its threshold outranks a weak Cu value in the same interval.
    assert favour[0] > 0.9
    assert reliability[0] == 0.5
    assert favour[1] == pytest.approx(0.5)


def test_a_reading_below_detection_leaves_the_interval_open_up_to_its_limit():
    from mining_pipeline.core.interpretation.evidence_sources import outcome_known

    table = pd.DataFrame(
        {
            "hole_id": ["A"] * 5,
            "from_m": [0.0, 4.0, 8.0, 8.0, 12.0],
            "to_m": [4.0, 8.0, 12.0, 12.0, 16.0],
            "element": ["Mo", "Mo", "Mo", "Cu", "Mo"],
            # 0-4 m: below a 0.04 % limit, above the 0.01 % threshold. 4-8 m: below a 0.001 %
            # limit. 8-12 m: Mo open, but Cu above its threshold. 12-16 m: limit unrecorded.
            "value": [0.0, 0.0, 0.0, 0.5, 0.0],
            "censored_bound": [0.04, 0.001, 0.04, 0.0, np.nan],
            "reliability": [0.35] * 5,
        }
    )
    result = downhole_favour(table, ELEMENTS).sort_values("from_m").reset_index(drop=True)
    assert result.favour.tolist()[:2] == [0.0, 0.0]
    assert result.favour_upper[0] > 0.9 and result.favour_upper[1] < 0.1
    assert result.favour[2] > 0.9
    assert result.favour_upper[3] == 1.0
    assert outcome_known(result, 0.5)[[1, 2]].tolist() == [0.0, 1.0]
    assert np.isnan(outcome_known(result, 0.5)[[0, 3]]).all()


def test_a_converted_reading_spans_its_conversion_and_can_leave_the_interval_open():
    from mining_pipeline.core.drilling.hole_analyses import (
        CONVERSION_RANGE_SD,
        censored_composites,
        composite_range,
    )
    from mining_pipeline.core.interpretation.evidence_sources import outcome_known

    # Mo at 0.012 %, just over its 0.01 % threshold: read by the reference at 0-2 m, converted
    # from another instrument (log10 scatter 0.2) at 2-4 m, and converted far above it at 4-6 m.
    analyses = pd.DataFrame(
        {
            "hole_id": "A",
            "element": "Mo",
            "source": "core",
            "from_m": [0.0, 2.0, 4.0],
            "to_m": [2.0, 4.0, 6.0],
            "value": [0.012, 0.012, 0.5],
            "reliability": 0.35,
            "censored": False,
            "detection_limit": np.nan,
            "conversion_log_sd": [0.0, 0.2, 0.2],
        }
    )
    table = censored_composites(analyses, length_m=2.0, minimum_coverage=0.5)
    lower, upper = composite_range(table)
    spread = 10 ** (CONVERSION_RANGE_SD * 0.2)
    assert lower.tolist() == pytest.approx([0.012, 0.012 / spread, 0.5 / spread])
    assert upper.tolist() == pytest.approx([0.012, 0.012 * spread, 0.5 * spread])
    result = downhole_favour(table, ELEMENTS).sort_values("from_m").reset_index(drop=True)
    known = outcome_known(result, 0.5)
    # The reference reading counts as over the threshold; the converted one beside it could lie
    # on either side and stays open; one converted far above it still counts.
    assert known[0] == 1.0 and np.isnan(known[1]) and known[2] == 1.0


def test_an_open_interval_neither_calibrates_nor_tests_a_source():
    from mining_pipeline.core.interpretation.evidence_sources import outcome_intervals

    composites = pd.DataFrame(
        {
            "hole_id": ["A", "A", "A"],
            "from_m": [0.0, 4.0, 8.0],
            "to_m": [4.0, 8.0, 12.0],
            "element": ["Mo", "Mo", "Mo"],
            "value": [0.0, 0.0, 0.05],
            "censored_bound": [0.04, 0.001, 0.0],
            "reliability": [0.35] * 3,
            "source": ["2026 core pXRF"] * 3,
        }
    )
    holes = HoleEvidence(
        records=[],
        holes=pd.DataFrame(),
        classes=pd.DataFrame(),
        analyses=pd.DataFrame(),
        composites=composites,
        rules=(),
    )
    spec = {
        "calibration": {"outcome_sources": ["2026 core pXRF"]},
        "sources": {"downhole": {"elements": ELEMENTS}},
    }
    intervals = outcome_intervals(holes, spec)
    assert intervals.from_m.tolist() == [4.0, 8.0]
    assert intervals.mineralised.tolist() == [False, True]


def test_an_unconfigured_element_never_counts_as_evidence():
    table = pd.DataFrame(
        {
            "hole_id": ["A"],
            "from_m": [0.0],
            "to_m": [4.0],
            "element": ["Au"],
            "value": [5.0],
            "reliability": [0.75],
        }
    )
    assert downhole_favour(table, ELEMENTS).empty


def test_a_line_of_one_value_ranks_in_its_middle_not_at_its_top():
    """A uniform section has no high ground: every cell takes the rank 0.5. Taken as the share
    at or below its own value, every cell ranked 1.0, the line's top, until 10 December 2026."""

    from mining_pipeline.core.interpretation.geophysical_members import within_line_rank_of

    area = np.array([25.0, 100.0, 400.0, 1600.0])
    ranks = within_line_ranks(np.full(4, 2.0), np.ones(4, bool), area)
    assert ranks.tolist() == pytest.approx([0.5] * 4)
    # A level above every value ranks 1, one at them 0.5, one below them 0.
    assert within_line_rank_of(8.0, np.full(4, 2.0), np.ones(4, bool), area) == 1.0
    assert within_line_rank_of(2.0, np.full(4, 2.0), np.ones(4, bool), area) == 0.5
    assert within_line_rank_of(1.0, np.full(4, 2.0), np.ones(4, bool), area) == 0.0


def test_line_ranks_ignore_unsupported_cells():
    values = np.array([5.0, 1.0, 100.0, 3.0])
    supported = np.array([True, True, False, True])
    ranks = within_line_ranks(values, supported, np.full(4, 25.0))
    assert np.isnan(ranks[2])
    # Each cell's mid-rank: the share below it and half its own.
    assert ranks[[1, 3, 0]].tolist() == pytest.approx([1 / 6, 1 / 2, 5 / 6])


def test_line_ranks_are_shares_of_the_section_area_not_of_the_cell_count():
    # Forty 5 m cells near the electrodes hold the highest chargeabilities, above nine 31.6 m
    # cells at depth: a tenth of the section's area in four-fifths of its cells.
    area = np.concatenate([np.full(40, 25.0), np.full(9, 1000.0)])
    values = np.concatenate([np.linspace(60.0, 99.0, 40), np.linspace(1.0, 9.0, 9)])
    order = np.random.default_rng(4).permutation(49)
    area, values = area[order], values[order]
    ranks = within_line_ranks(values, np.ones(49, bool), area)
    top_tenth = ranks > 0.9
    # Ranked by count, the top tenth was the four highest cells: a hundredth of the area.
    assert area[top_tenth].sum() / area.sum() == pytest.approx(0.1)
    assert top_tenth.sum() == 40
    assert ranks.max() == pytest.approx(1.0 - 12.5 / 10_000.0)
    # A cell's rank is the share of the area below its own value and half the share equal to
    # it, so equal values share one rank.
    tied = within_line_ranks(np.array([2.0, 2.0, 5.0]), np.ones(3, bool), np.array([1.0, 3.0, 4.0]))
    assert tied.tolist() == pytest.approx([0.25, 0.25, 0.75])
    with pytest.raises(ValueError, match="area"):
        within_line_ranks(np.array([1.0, 2.0]), np.ones(2, bool), np.array([1.0, 0.0]))


def _structure_context(tmp_path, **structure_changes):
    import geopandas as gpd
    from shapely.geometry import LineString

    for trench_id, zone in (("K-1", "CRUSH"), ("K-2", "CRUSH")):
        folder = tmp_path / "tables" / trench_id / "csv"
        folder.mkdir(parents=True)
        (folder / f"{trench_id}_COLLAR.csv").write_text(
            f"HOLE_ID,LENGTH,AZ\n{trench_id},120.0,270.0\n", encoding="utf-8"
        )
        (folder / f"{trench_id}_ZONE.csv").write_text(
            f"HOLE_ID,FROM,TO,ZONE\n{trench_id},0,50,NONE\n{trench_id},50,55,{zone}\n",
            encoding="utf-8",
        )
        (folder / f"{trench_id}_STRUCT.csv").write_text(
            "HOLE_ID,AT,TYPE,AZ,DIP,FLAG_CONF\n"
            f"{trench_id},48.0,fault,80.0,70.0,H\n{trench_id},90.0,fault,100.0,65.0,H\n",
            encoding="utf-8",
        )
    lines = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "hole_id": ["K-1", "K-2"],
            "status": ["PLACED", "UNRESOLVED"],
            "sd_m": [15.0, 80.0],
        },
        geometry=[LineString([(1000, 0), (880, 0)]), LineString([(0, 500), (120, 500)])],
        crs=32649,
    )
    lines.to_file(tmp_path / "lines.gpkg", layer="trench_centrelines", driver="GPKG")
    structure = {
        "trench_tables": "tables",
        "trench_centrelines": {
            "path": "lines.gpkg",
            "layer": "trench_centrelines",
            "statuses": ["PLACED", "PROVISIONAL"],
        },
        "trench_zones": ["CRUSH"],
        "trench_depth_m": 1.2,
        "crush_tokens": ["дроблен"],
        "maximum_gap_m": 2.0,
        "located_length_m": 10.0,
        "position_draws": 8,
        "attitude_types": ["fault"],
        "attitude_tolerance_m": 5.0,
        **structure_changes,
    }

    def hole(hole_id, easting):
        return HolePosition(hole_id, easting, 0.0, 0.0, 0.0, 0.0, 0.0, 90.0, 100.0, None, "test")

    holes = HoleEvidence(
        records=[{"position": hole("DH-1", 0.0)}, {"position": hole("DH-2", 500.0)}],
        holes=pd.DataFrame(),
        analyses=pd.DataFrame(),
        composites=pd.DataFrame(),
        rules=(),
        classes=pd.DataFrame(
            {
                "hole_id": ["DH-1", "DH-1", "DH-2"],
                "from_m": [20.0, 24.0, 40.0],
                "to_m": [24.0, 30.0, 80.0],
                "text": ["Зона дробления", "Гранодиорит", "Дробленый гранодиорит"],
            }
        ),
    )

    def run(**options):
        return crush_zones(
            structure,
            holes,
            terrain=lambda e, n: np.full(np.broadcast(np.asarray(e), np.asarray(n)).shape, 1000.0),
            resolve=lambda value: tmp_path / value,
            seed=1,
            **options,
        )

    return run


def test_crush_zones_come_from_logged_holes_and_placed_trenches_and_respect_a_hold_out(
    tmp_path,
):
    run = _structure_context(tmp_path)
    zones, attitudes, table = run()
    by_group = {zone.group: zone for zone in zones}
    # The unresolved trench K-2 is not placed, so its zone is not evidence.
    assert sorted(by_group) == ["DH-1", "DH-2", "trench K-1"]
    hole_zone = by_group["DH-1"]
    # Followed down the vertical hole: 22 m down is 22 m below the 1000 m ground.
    assert hole_zone.at(22.0) == pytest.approx((0.0, 0.0, 978.0))
    assert hole_zone.observed_length_m == pytest.approx(4.0) and hole_zone.bounded
    assert hole_zone.dip_deg is None and hole_zone.position_sd_m == pytest.approx(0.0)
    # A 40 m entry that only mentions crushing says where crushing may be, not its extent.
    assert not by_group["DH-2"].bounded
    trench_zone = by_group["trench K-1"]
    # Chainage 52.5 m along a line drawn westwards from E 1000, 1.2 m below ground.
    assert trench_zone.at(52.5) == pytest.approx((947.5, 0.0, 998.8))
    assert trench_zone.bounded
    assert (trench_zone.dip_azimuth_deg, trench_zone.dip_deg) == (80.0, 70.0)
    assert trench_zone.position_sd_m == 15.0
    assert attitudes.tolist() == [[80.0, 70.0], [100.0, 65.0]] * 2
    assert len(table) == 3

    held_out, _, _ = run(exclude_holes=("DH-2",))
    assert sorted(zone.group for zone in held_out) == ["DH-1", "trench K-1"]


def test_a_declared_azimuth_correction_turns_every_drawn_trench_bearing_to_grid(tmp_path):
    from mining_pipeline.core.drilling.trench_tables import read_trench_logs, rotated_bearings

    # Magnetic bearings with a declination of -6.75 and a grid convergence of +1.93 degrees:
    # 80 drawn becomes 71.32 on the grid, and 5 drawn wraps round to 356.32.
    run = _structure_context(tmp_path, trench_azimuth_correction_deg=-8.68)
    zones, attitudes, table = run()
    trench_zone = {zone.group: zone for zone in zones}["trench K-1"]
    assert (trench_zone.dip_azimuth_deg, trench_zone.dip_deg) == pytest.approx((71.32, 70.0))
    assert attitudes == pytest.approx(np.array([[71.32, 70.0], [91.32, 65.0]] * 2))
    trench_row = table[table.source == "trench"].iloc[0]
    assert (trench_row.dip_azimuth_deg, trench_row.dip_deg) == pytest.approx((71.32, 70.0))
    # Hole zones carry no drawn bearing and are placed exactly as without the correction.
    _, _, plain = _structure_context(tmp_path / "plain")()
    columns = ["group", "from_m", "to_m", "x", "y", "z"]
    holes_only = table[table.source == "hole"][columns].reset_index(drop=True)
    pd.testing.assert_frame_equal(
        holes_only, plain[plain.source == "hole"][columns].reset_index(drop=True)
    )

    logs = read_trench_logs(tmp_path / "tables")
    logs[0].structures.loc[0, "AZ"] = 5.0
    turned = rotated_bearings(logs, -8.68)
    assert turned[0].structures.AZ.tolist() == pytest.approx([356.32, 91.32])
    assert turned[0].structures.DIP.tolist() == [70.0, 65.0]
    assert turned[0].azimuth_deg == pytest.approx(261.32)
    # The logs read are left as they were.
    assert logs[0].structures.AZ.tolist() == [5.0, 100.0]
    with pytest.raises(ValueError, match="finite angle"):
        rotated_bearings(logs, float("nan"))


def test_a_specification_reading_neither_ip_nor_magnetics_is_refused():
    """No drill hole is calculated where there are no magnetics or IP (the owner's decision of
    1 December 2026): a specification whose geophysical sources are absent or null is refused,
    and one that reads either is not."""

    from mining_pipeline.engine.workflows.drill_targeting import check_geophysical_evidence

    for sources in (
        {"surface": {"reliability": 0.35}},
        {"surface": {"reliability": 0.35}, "magnetics": None, "geology": {"reliability": 0.0}},
    ):
        with pytest.raises(ValueError, match="neither IP nor magnetics"):
            check_geophysical_evidence({"targets": {"sources": sources}})
    check_geophysical_evidence({"targets": {"sources": {"ip": {"reliability": 0.4}}}})
    check_geophysical_evidence({"targets": {"sources": {"magnetics": {"reliability": 0.3}}}})


def test_missing_inputs_stop_the_calculation_before_it_starts(tmp_path):
    spec = {
        "terrain": str(tmp_path / "absent.tif"),
        "grid": {"extent": str(tmp_path / "area.gpkg")},
        "holes": {
            "historical": {
                "register_workbook": str(tmp_path / "register.xlsx"),
                "map_positions": [],
                "field_controls": {"path": str(tmp_path / "controls.gpkg")},
            }
        },
        "geology": {"map": {"path": str(tmp_path / "map.gpkg")}},
        "targets": {"sources": {"downhole": {}, "ip": {"reliability": 0.6}}},
    }
    (tmp_path / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="absent.tif"):
        source_paths(spec, tmp_path)


def test_a_section_binds_the_readings_that_place_its_electrodes(tmp_path):
    (tmp_path / "L1_Model_v01.parquet").touch()
    (tmp_path / "L1_Metadata_v01.json").touch()
    spec = {
        "terrain": str(tmp_path / "absent.tif"),
        "grid": {"extent": str(tmp_path / "area.gpkg")},
        "holes": {
            "historical": {
                "register_workbook": str(tmp_path / "register.xlsx"),
                "map_positions": [],
                "field_controls": {"path": str(tmp_path / "controls.gpkg")},
            }
        },
        "geology": {"map": {"path": str(tmp_path / "map.gpkg")}},
        "targets": {"sources": {"downhole": {}, "ip": {"reliability": 0.6}}},
        "geophysics": {"ip": {"section_models": [str(tmp_path / "*_Model_v01.parquet")]}},
    }
    with pytest.raises(FileNotFoundError, match="L1_Data_v01.parquet"):
        source_paths(spec, tmp_path)


def _chargeability(along, elevation):
    return along / 10.0 - elevation / 100.0


def _section_with_padding(tmp_path):
    """One line of 10 m cells from 5 to 95 m along, measured by electrodes from 20 to 80 m.

    Chargeability rises along the line and with depth (:func:`_chargeability`). Member 01 records
    its bounds, member 02 none. The deep cell at 35 m sits at the 500 mV/V chargeability ceiling,
    the padding cell at 95 m is the next most chargeable, the cell at 45 m lies at the
    resistivity floor, and the deep cell at 65 m reads zero chargeability.
    """

    import math

    from mining_pipeline.core.interpretation.ip_members import ip_section_members
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    along, elevation = (
        grid.ravel() for grid in np.meshgrid(np.arange(5.0, 100.0, 10.0), [-15.0, -5.0])
    )
    chargeability = _chargeability(along, elevation)
    resistivity = np.full(along.size, 100.0)
    chargeability[(along == 95.0) & (elevation == -5.0)] = 50.0
    at_floor = (along == 45.0) & (elevation == -5.0)
    chargeability[at_floor], resistivity[at_floor] = 40.0, 0.1
    chargeability[(along == 65.0) & (elevation == -15.0)] = 0.0
    chargeability[(along == 35.0) & (elevation == -15.0)] = 500.0
    cells = pd.DataFrame(
        {
            "line_id": "L1",
            "along_m": along,
            "easting": along,
            "northing": 5.0,
            "elevation_m": elevation,
            "cell_m": 10.0,
            "in_core": True,
            "doi_ip_index": 0.1,
            "doi_dc_index": 0.1,
            **{
                f"{name}_member_{number:02d}": values
                for number in (1, 2)
                for name, values in (
                    ("chargeability_mv_v", chargeability),
                    ("resistivity_ohm_m", resistivity),
                )
            },
        }
    )
    cells.to_parquet(tmp_path / "L1_Model_v01.parquet")
    pd.DataFrame(
        {
            "x_a": [20.0, 50.0, 80.0],
            "x_m": [50.0, 80.0, 90.0],
            "x_b": 99999.99,
            "x_n": 99999.99,
            "remote_b": True,
            "remote_n": True,
            # The reading that reaches 90 m carries no chargeability.
            "use_ip": [True, True, False],
        }
    ).to_parquet(tmp_path / "L1_Data_v01.parquet")
    bounded = {
        "dc_fit": {"bounds": [math.log(1e-5), math.log(10.0)]},
        "ip_fit": {"bounds": [0.0, 0.5]},
    }
    members = [
        {"accepted": True, "member_field_suffix": "member_01", **bounded},
        {"accepted": True, "member_field_suffix": "member_02"},
    ]
    (tmp_path / "L1_Metadata_v01.json").write_text(
        json.dumps(
            {
                "dc": {"status": "FIT_TARGET_REACHED"},
                "model_support": ELIGIBLE_SUPPORT,
                "ip": {"status": "FIT_TARGET_REACHED"},
                "sensitivity_ensemble": {"members": members},
            }
        ),
        encoding="utf-8",
    )
    notes: list[str] = []
    grid = VoxelGrid(origin=(0.0, 0.0, -20.0), cell=10.0, shape=(10, 1, 2))
    found = ip_section_members(
        {
            "section_models": ["*_Model_v01.parquet"],
            "lateral_support_m": 20.0,
            "doi_threshold": 0.4,
            "member_doi": "base_judged",
        },
        grid,
        np.zeros((10, 1)),
        resolve=lambda pattern: tmp_path / pattern,
        notes=notes,
    )
    return found, notes


def test_a_section_cell_beyond_the_electrodes_or_at_a_chosen_limit_is_unknown(tmp_path):
    from scipy.stats import rankdata

    from mining_pipeline.core.interpretation.target_model import cell_centres
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    found, notes = _section_with_padding(tmp_path)
    bounded, unbounded = found["members"]
    centres = cell_centres(VoxelGrid(origin=(0.0, 0.0, -20.0), cell=10.0, shape=(10, 1, 2)))
    along, elevation = centres[:, 0], centres[:, 2]
    spanned = (along >= 20.0) & (along <= 80.0)
    at_floor = (along == 45.0) & (elevation == -5.0)
    at_ceiling = (along == 35.0) & (elevation == -15.0)
    uncharged = (along == 65.0) & (elevation == -15.0)
    # Past the electrodes nothing supports or opposes, however chargeable.
    assert not bounded.supported[~spanned].any()
    assert not unbounded.supported[~spanned].any()
    # A member that records its bounds loses its cells held at the resistivity floor and the
    # chargeability ceiling; one that records none keeps them.
    assert not bounded.supported[at_floor | at_ceiling].any()
    assert unbounded.supported[at_floor | at_ceiling].all()
    # Every other measured cell supports as before, ranked by chargeability among the cells
    # left, so the deep cell at 75 m now ranks highest. Zero chargeability is the physical
    # floor, not a chosen limit: that cell stays, ranked lowest, and still counts against.
    kept = spanned & ~at_floor & ~at_ceiling
    assert bounded.supported[kept].all()
    expected = np.where(uncharged, 0.0, _chargeability(along, elevation))
    # Equal areas: each cell's mid-rank is its rank less a half, over the count.
    mid = (rankdata(expected[kept]) - 0.5) / kept.sum()
    assert bounded.values[kept] == pytest.approx(mid)
    top = (along == 75.0) & (elevation == -15.0)
    assert bounded.values[top] == pytest.approx(1.0 - 0.5 / kept.sum())
    assert bounded.values[uncharged] == pytest.approx(0.5 / kept.sum())
    (line,) = found["lines"]
    assert line["electrode_span_m"] == [20.0, 80.0]
    assert line["members_without_recorded_bounds"] == ["member_02"]
    assert line["doi_admitted_section_cells_per_member"] == [20, 20]
    assert line["unknown_section_cells_per_member"] == {
        "outside_electrode_span": [8, 8],
        "at_resistivity_bound": [1, 0],
        "at_chargeability_bound": [1, 0],
    }
    assert line["supported_section_cells_per_member"] == [10, 12]
    assert any("20 to 80 m along" in note and "8/8 lie outside" in note for note in notes)
    assert any("member_02 record no inversion bounds" in note for note in notes)
    assert any("zero chargeability stays evidence" in note for note in notes)


def _write_line(folder, line_id, northing, chargeability, *, unseen=(), cell_m=10.0, record=None):
    """One line running east at ``northing``: ten section cells 5 m below ground, 5 to 95 m
    along, measured from end to end, with one accepted member. The cells at the ``unseen``
    positions along lie below its depth of investigation. ``record`` adds to its run's
    record."""

    along = np.arange(5.0, 100.0, 10.0)
    pd.DataFrame(
        {
            "line_id": line_id,
            "along_m": along,
            "easting": along,
            "northing": northing,
            "elevation_m": -5.0,
            "cell_m": cell_m,
            "in_core": True,
            "doi_ip_index": np.where(np.isin(along, unseen), 0.9, 0.1),
            "doi_dc_index": 0.1,
            "chargeability_mv_v_member_01": chargeability,
            "resistivity_ohm_m_member_01": 100.0,
        }
    ).to_parquet(folder / f"{line_id}_Model_v01.parquet")
    pd.DataFrame(
        {
            "x_a": [0.0],
            "x_m": [100.0],
            "x_b": 99999.99,
            "x_n": 99999.99,
            "remote_b": True,
            "remote_n": True,
            "use_ip": [True],
        }
    ).to_parquet(folder / f"{line_id}_Data_v01.parquet")
    members = [{"accepted": True, "member_field_suffix": "member_01"}]
    (folder / f"{line_id}_Metadata_v01.json").write_text(
        json.dumps(
            {
                "dc": {"status": "FIT_TARGET_REACHED"},
                "model_support": ELIGIBLE_SUPPORT,
                "ip": {"status": "FIT_TARGET_REACHED"},
                "sensitivity_ensemble": {"members": members},
                **(record or {}),
            }
        ),
        encoding="utf-8",
    )


def _line_member(folder, patterns, shape=(10, 4, 1)):
    """The one option of the lines under ``folder``, as (east, north) tables of its ranks and
    its support on a grid of 10 m cells whose single layer is the sections' own."""

    from mining_pipeline.core.interpretation.ip_members import ip_section_members
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    found = ip_section_members(
        {"section_models": patterns, "lateral_support_m": 20.0, "doi_threshold": 0.4},
        VoxelGrid(origin=(0.0, 0.0, -10.0), cell=10.0, shape=shape),
        np.zeros(shape[:2]),
        resolve=lambda pattern: folder / pattern,
        notes=[],
    )
    (member,) = found["members"]
    return member.values.reshape(shape[:2]), member.supported.reshape(shape[:2])


@pytest.mark.parametrize("second_northing", [28.0, 25.0])
def test_where_two_corridors_overlap_a_cell_keeps_the_nearer_line_that_sees_it(
    tmp_path, second_northing
):
    # L1 runs along the grid's first row of cells and L2 beside its third, each reaching 20 m
    # to either side, so both reach the second and third rows. L1 is the nearer in the second
    # row and L2 in the third. With L2 at 25 m the second row is as near to one as the other
    # and goes to L1, whose id sorts first, and L2 just reaches the first row too.
    # Chargeability rises along L1 and falls along L2, so a cell's rank says which line it was
    # read from.
    _write_line(tmp_path, "L1", 5.0, np.arange(1.0, 11.0), unseen=(45.0, 55.0, 95.0))
    falling = np.arange(10.0, 0.0, -1.0)
    _write_line(tmp_path, "L2", second_northing, falling, unseen=(75.0, 85.0, 95.0))
    nan = np.nan
    first = (np.array([1, 2, 3, 4, nan, nan, 5, 6, 7, nan]) - 0.5) / 7.0
    second = (np.array([7, 6, 5, 4, 3, 2, 1, nan, nan, nan]) - 0.5) / 7.0
    # Where the nearer line cannot see, the farther one that can is read.
    first_nearer = np.where(np.isnan(first), second, first)
    expected = np.column_stack(
        [
            first_nearer if second_northing == 25.0 else first,
            first_nearer,
            np.where(np.isnan(second), first, second),
            second,
        ]
    )
    listed = ["L1_Model_v01.parquet", "L2_Model_v01.parquet"]
    # The result is the same whichever line the specification lists first.
    for patterns in (listed, listed[::-1]):
        values, supported = _line_member(tmp_path, patterns)
        assert np.array_equal(supported, np.isfinite(expected)), patterns
        assert values[supported] == pytest.approx(expected[supported]), patterns


def test_a_section_of_mixed_cell_sizes_is_ranked_by_area(tmp_path):
    # Five 10 m cells, then five 20 m cells with four times their area, chargeability rising.
    sizes = np.repeat([10.0, 20.0], 5)
    _write_line(tmp_path, "L1", 5.0, np.arange(1.0, 11.0), cell_m=sizes)
    values, supported = _line_member(tmp_path, ["L1_Model_v01.parquet"], shape=(10, 1, 1))
    assert supported.all()
    area = sizes**2
    assert values[:, 0] == pytest.approx((np.cumsum(area) - area / 2.0) / np.sum(area))


#: A line's run as the IP processing records it: the chargeable floor of its definition and
#: the error model of one chargeability reading.
FLOORED = {
    "settings": {"chargeable_min_mv_v": 8.0, "ip_relative_error": 0.03, "ip_noise_floor_mv_v": 0.2}
}


def _floored_line(folder, chargeability, *, floored=True):
    """The one option of one line of ten cells holding ``chargeability``, its run recording
    :data:`FLOORED`, on a grid of one row of ten 10 m cells, with the line's record and the
    option's layer at the 90th percentile."""

    from mining_pipeline.core.interpretation.ip_members import ip_section_members
    from mining_pipeline.core.interpretation.target_sources import geophysical_source
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    _write_line(folder, "L1", 5.0, np.asarray(chargeability, dtype=float), record=FLOORED)
    found = ip_section_members(
        {
            "section_models": ["L1_Model_v01.parquet"],
            "lateral_support_m": 20.0,
            "doi_threshold": 0.4,
        },
        VoxelGrid(origin=(0.0, 0.0, -10.0), cell=10.0, shape=(10, 1, 1)),
        np.zeros((10, 1)),
        resolve=lambda pattern: folder / pattern,
        notes=[],
        floored=floored,
    )
    (member,) = found["members"]
    (line,) = found["lines"]
    source = geophysical_source(
        "ip",
        [member],
        threshold_percentiles=[90.0],
        reliability=0.6,
        width_fraction=0.25,
        ranked=True,
    )
    return member, line, source.layer(0)


def test_a_uniform_section_under_its_floor_is_neither_a_target_nor_evidence_against_one(tmp_path):
    """A line of 2 mV/V throughout, under its definition's floor of 8 mV/V: no cell stands out
    and none is chargeable, and with no body test nothing says a target is ruled out there, so
    it commits nothing either way. Ranked as the share at or below its own value, every cell
    ranked 1.0 and committed target mass, until 10 December 2026."""

    member, line, layer = _floored_line(tmp_path, np.full(10, 2.0))
    assert member.supported.all() and member.below_floor.all()
    assert not member.positive.any() and not member.reads().any()
    assert layer.target == pytest.approx(0.0) and layer.against == pytest.approx(0.0)
    assert line["physical_floor_applied"] is True
    assert line["chargeable_floor_mv_v"] == 8.0
    assert line["section_cell_states_per_member"] == [
        {"may_be_target": 0, "above_floor_not_standing_out": 0, "below_floor": 10}
    ]
    # Not held to its floor, the method of record, the line ranks 0.5 throughout, under every
    # threshold, and counts against a target everywhere; its record says what the floor would do.
    member, line, layer = _floored_line(tmp_path, np.full(10, 2.0), floored=False)
    assert member.values == pytest.approx(np.full(10, 0.5))
    assert member.below_floor is None and member.positive is None and member.least is None
    assert layer.target.max() < 0.01 and (layer.against > 0.5).all()
    assert line["physical_floor_applied"] is False
    assert line["section_cell_states_per_member"][0]["below_floor"] == 10


def test_a_uniform_section_above_its_floor_stands_out_nowhere_and_is_no_target(tmp_path):
    """A line of 20 mV/V throughout is chargeable everywhere but holds nothing standing above
    its own ground by more than one reading's error (3 % of 20 and 0.2 mV/V): no target, and,
    with no body test to show a target there would have been seen, nothing against one either.
    Not held to its floor, the method of record, every cell counts against."""

    member, line, layer = _floored_line(tmp_path, np.full(10, 20.0))
    assert member.supported.all() and not member.below_floor.any() and not member.positive.any()
    assert not member.reads().any()
    assert line["background_mv_v_per_member"] == [20.0]
    assert line["least_target_mv_v_per_member"] == pytest.approx([20.0 + 0.6 + 0.2])
    assert line["section_cell_states_per_member"] == [
        {"may_be_target": 0, "above_floor_not_standing_out": 10, "below_floor": 0}
    ]
    assert layer.target == pytest.approx(0.0) and layer.against == pytest.approx(0.0)
    _member, _line, unfloored = _floored_line(tmp_path, np.full(10, 20.0), floored=False)
    assert (unfloored.against > 0.5).all()


def test_on_a_line_with_contrast_only_ground_above_the_floor_and_its_background_may_be_a_target(
    tmp_path,
):
    """Chargeability 1 to 10 mV/V along a line whose floor is 8: the cells under 8 commit
    nothing, without a body test; 8, 9 and 10 stand above the median of 5.5 by more than one
    reading's error and may be targets, judged at the line's 90th percentile as before."""

    chargeability = np.arange(1.0, 11.0)
    member, line, layer = _floored_line(tmp_path, chargeability)
    assert np.array_equal(member.below_floor, chargeability < 8.0)
    assert np.array_equal(member.positive, chargeability >= 8.0)
    assert line["section_cell_states_per_member"] == [
        {"may_be_target": 3, "above_floor_not_standing_out": 0, "below_floor": 7}
    ]
    under = chargeability < 8.0
    assert layer.target[under] == pytest.approx(0.0) and layer.against[under] == pytest.approx(0.0)
    # The floor's rank, 0.75, lies under the 90th percentile, so the cells above it are judged
    # exactly as without the floor.
    plain, _line, unfloored = _floored_line(tmp_path, chargeability, floored=False)
    assert layer.target[~under] == pytest.approx(unfloored.target[~under])
    assert layer.against[~under] == pytest.approx(unfloored.against[~under])
    assert layer.target[-1] > 0.5 and unfloored.target[under].max() > 0.0


def test_the_least_target_is_the_definitions_floor_or_one_reading_error_above_the_ground():
    from mining_pipeline.core.interpretation.geophysical_members import ChargeableLeast

    # A GDP-32 definition's floor, as a section records it beside its zones.
    gdp = ChargeableLeast.of({"chargeable_zones": {"floor_mv_v": 16.7}, **FLOORED})
    assert gdp.floor == 16.7
    assert gdp.least(5.0) == 16.7
    assert gdp.least(20.0) == pytest.approx(20.0 + 0.03 * 20.0 + 0.2)
    # A run that recorded no floor and no error model asks only to stand above its ground.
    bare = ChargeableLeast.of({})
    assert bare.floor is None and bare.relative == 0.0 and bare.noise == 0.0
    assert 3.0 < bare.least(3.0) < 3.0 + 1e-12
    assert "no chargeability error model" in bare.basis
    assert gdp.record()["least_excess"] == {
        "relative": 0.03,
        "noise_mv_v": 0.2,
        "basis": gdp.basis,
    }


def test_the_physical_floor_is_on_unless_a_specification_says_why_not():
    """The owner's decision of 15 December 2026: the processing standard holds every member to
    its physical floor, the one default a specification read with or without the standard
    shares; a specification turning it off names why, and one restating it is refused."""

    from mining_pipeline.core.interpretation.geophysical_members import physical_floor_reading
    from mining_pipeline.core.processing_standard import (
        operation_standard,
        processing_standard,
        standard_specification,
    )

    assert operation_standard("drilling.calculate")["geophysics"]["physical_floor"] is True
    basis = processing_standard()["operations"]["drilling.calculate"]["basis"]
    assert "15 December 2026" in basis["geophysics.physical_floor"]
    assert physical_floor_reading(None) is True
    assert physical_floor_reading({}) is True
    assert physical_floor_reading({"physical_floor": False}) is False
    with pytest.raises(ValueError, match="physical_floor"):
        physical_floor_reading({"physical_floor": "yes"})
    laid = standard_specification("drilling.calculate", {"geophysics": {}})
    assert physical_floor_reading(laid["geophysics"]) is True
    with pytest.raises(ValueError, match="standard_exceptions"):
        standard_specification("drilling.calculate", {"geophysics": {"physical_floor": False}})
    with pytest.raises(ValueError, match="restates"):
        standard_specification("drilling.calculate", {"geophysics": {"physical_floor": True}})
    off = standard_specification(
        "drilling.calculate",
        {
            "geophysics": {"physical_floor": False},
            "standard_exceptions": {"geophysics.physical_floor": "An ablation of the floor."},
        },
    )
    assert physical_floor_reading(off["geophysics"]) is False


def test_a_section_run_without_an_ensemble_is_refused(tmp_path):
    # The licence standard leaves the ensemble off; a drill calculation reads only accepted
    # members, so such a section is refused by name rather than read as if it had none.
    from mining_pipeline.core.interpretation.ip_members import ip_section_members
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid

    _section_with_padding(tmp_path)
    metadata = tmp_path / "L1_Metadata_v01.json"
    record = json.loads(metadata.read_text(encoding="utf-8"))
    metadata.write_text(json.dumps({**record, "sensitivity_ensemble": None}), encoding="utf-8")
    with pytest.raises(ValueError, match="L1 .*made no sensitivity ensemble"):
        ip_section_members(
            {
                "section_models": ["*_Model_v01.parquet"],
                "lateral_support_m": 20.0,
                "doi_threshold": 0.4,
            },
            VoxelGrid(origin=(0.0, 0.0, -20.0), cell=10.0, shape=(10, 1, 2)),
            np.zeros((10, 1)),
            resolve=lambda pattern: tmp_path / pattern,
            notes=[],
        )


def test_an_area_no_ip_line_crosses_declares_no_ip_and_has_no_ip_source():
    from mining_pipeline.core.interpretation.evidence_sources import fixed_sources
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
    from mining_pipeline.engine.workflows.drill_context import Context
    from mining_pipeline.engine.workflows.drill_geophysics import geophysical_members

    grid = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=25.0, shape=(4, 4, 4))
    magnetics = {"models": [], "maximum_depth_m": 400.0, "doi_threshold": 0.2}
    ctx = Context(
        spec={"geophysics": {"magnetics": {**magnetics, "sensitivity_percentile": 25.0}}},
        spec_dir=Path("."),
        output=Path("."),
        rng=np.random.default_rng(0),
        grid=grid,
        ground=np.full((4, 4), 100.0),
    )
    members = geophysical_members(ctx)
    assert members["ip"] == {"members": [], "lines": [], "footprints": [], "left_out": []}
    # The targets block then declares no IP source either.
    sources = fixed_sources(
        {"magnetics": {}},
        grid,
        depth=np.zeros(grid.count),
        geophysics=members,
        surface={"results": {}},
    )
    assert sources == []


def test_an_undrilled_area_reads_no_hole_and_writes_its_tables_empty(tmp_path):
    from mining_pipeline.core.drilling.hole_evidence import NO_DRILLING
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
    from mining_pipeline.engine.workflows.drill_targeting import (
        Context,
        hole_source_paths,
        prepare_holes,
    )

    spec = {"epsg": 32647, "geology": {"classes": [{"name": "granite", "map_codes": ["γ"]}]}}
    ctx = Context(
        spec=spec,
        spec_dir=tmp_path,
        output=tmp_path / "run",
        rng=np.random.default_rng(0),
        terrain=lambda e, n: np.full(np.broadcast(np.asarray(e), np.asarray(n)).shape, 100.0),
        grid=VoxelGrid(origin=(0.0, 0.0, 0.0), cell=25.0, shape=(4, 4, 4)),
    )
    holes = prepare_holes(ctx)
    assert holes.records == [] and holes.summary["basis"] == NO_DRILLING
    assert ctx.notes == [NO_DRILLING]
    # The tables keep their columns, so a package drawing the run reads them as empty.
    for name in ("Holes", "Logged_Classes", "Analyses", "Analyses_QC", "Composites"):
        table = pd.read_csv(tmp_path / "run" / "01_holes" / f"{name}.csv")
        assert table.empty and "hole_id" in table.columns, name
    written = json.loads((tmp_path / "run" / "01_holes" / "Holes_Summary.json").read_text())
    assert written["holes"] == 0
    assert hole_source_paths(spec, tmp_path) == []


def test_an_undrilled_area_s_tables_have_the_columns_of_a_drilled_one():
    from mining_pipeline.core.drilling.hole_analyses import READING_COLUMNS, censored_composites
    from mining_pipeline.core.drilling.hole_evidence import HOLE_COLUMNS, no_hole_evidence

    evidence = no_hole_evidence(())
    assert list(evidence.holes.columns) == HOLE_COLUMNS
    assert list(evidence.analyses.columns) == [*READING_COLUMNS, "composited"]
    analyses = pd.DataFrame(
        {
            "hole_id": "A",
            "element": "Cu",
            "source": "historical analysis",
            "from_m": [0.0, 2.0],
            "to_m": [2.0, 4.0],
            "value": [0.1, 0.3],
            "reliability": 0.5,
            "censored": False,
            "detection_limit": np.nan,
        }
    )
    drilled = censored_composites(analyses, length_m=2.0, minimum_coverage=0.5)
    assert len(drilled) == 2
    assert list(evidence.composites.columns) == list(drilled.columns)
    nothing = censored_composites(analyses.iloc[:0], length_m=2.0, minimum_coverage=0.5)
    assert nothing.empty and list(nothing.columns) == list(drilled.columns)


@pytest.mark.parametrize(
    "spec,refusal",
    [
        (
            {"holes": {}, "targets": {"sources": {}}},
            "declares holes but no targets.sources.downhole",
        ),
        (
            {"targets": {"sources": {"downhole": {}}}, "grade_model": {}},
            "declares no holes but targets.sources.downhole, grade_model",
        ),
        (
            {"targets": {"sources": {}}, "holdout": {"blind_holes": ["DH-1"]}},
            "declares no holes but holdout.blind_holes",
        ),
    ],
    ids=["holes-without-downhole", "downhole-without-holes", "blind-holes-without-holes"],
)
def test_holes_and_the_evidence_read_from_them_are_declared_together(spec, refusal):
    from mining_pipeline.engine.workflows.drill_targeting import check_drilled_evidence

    with pytest.raises(ValueError, match=refusal):
        check_drilled_evidence(spec)
    check_drilled_evidence({"targets": {"sources": {}}, "holdout": {"blind_holes": []}})
    check_drilled_evidence({"holes": {}, "targets": {"sources": {"downhole": {}}}})


def test_a_footprint_cannot_take_ip_sections_an_area_does_not_declare():
    from mining_pipeline.core.interpretation.analysis_extent import declared_footprint

    with pytest.raises(ValueError, match="declares no geophysics.ip block"):
        declared_footprint({"ip_sections": "declared"}, {"geophysics": {"magnetics": {}}})


def test_with_no_hole_every_reliability_stands_as_declared_and_nothing_is_held_out(tmp_path):
    from mining_pipeline.core.drilling.hole_evidence import no_hole_evidence
    from mining_pipeline.engine.workflows import drill_holdout, drill_targeting
    from tests.test_satellite_source import SATELLITE, _anomalous_above, _context, _shared

    evidence = no_hole_evidence(())
    # No downhole source: an area never drilled has no drilled analyses to score.
    sources = {"ip": {}, "magnetics": {}, "satellite": SATELLITE}
    shared = _shared(evidence, sources, satellite=_anomalous_above(410.0))
    assert shared.intervals.empty and "mineralised" in shared.intervals
    assert shared.cells.shape == (0, 2) and shared.support == {}
    ctx = _context(tmp_path, sources)
    model = drill_targeting.target_model(ctx, evidence, shared, rng=np.random.default_rng(5))
    assert model["fits"] == []
    assert model["summary"]["reliability_fits"] == []
    assert model["attainable"] == [
        {"source": "geology", "largest_target_mass": 0.0, "reaches_cutoff_alone": False},
        {
            "source": "satellite",
            "largest_target_mass": pytest.approx(0.2),
            "reaches_cutoff_alone": False,
        },
    ]
    holdout = drill_holdout.historical_holdout(ctx, evidence, shared, out=ctx.stage("07_holdout"))
    assert holdout["table"].empty
    assert holdout["summary"]["composites"] == 0 and holdout["summary"]["roc_auc"] is None
    blind = drill_holdout.blind_tests(ctx, evidence, shared)
    assert blind["holes"] == [] and blind["summary"]["measured_bins"] == 0


def test_a_section_reads_only_the_electrode_columns_of_its_readings(tmp_path, monkeypatch):
    # A real section's readings hold 64 columns; the span needs seven of them.
    reads: list[tuple[str, list[str] | None]] = []
    read_parquet = pd.read_parquet

    def recording(path, *args, **kwargs):
        reads.append((Path(path).name, kwargs.get("columns")))
        return read_parquet(path, *args, **kwargs)

    monkeypatch.setattr(pd, "read_parquet", recording)
    _section_with_padding(tmp_path)
    readings = [columns for name, columns in reads if name == "L1_Data_v01.parquet"]
    assert readings == [["x_a", "x_b", "x_m", "x_n", "remote_b", "remote_n", "use_ip"]]


def test_a_specification_without_surface_sampling_records_the_surface_as_unknown(tmp_path):
    from mining_pipeline.core.interpretation.volume_stack import VoxelGrid
    from mining_pipeline.engine.workflows.drill_targeting import (
        NO_SURFACE_SAMPLING,
        Context,
        surface_geochemistry,
    )

    ctx = Context(
        spec={"seed": 3},
        spec_dir=tmp_path,
        output=tmp_path / "run",
        rng=np.random.default_rng(0),
        grid=VoxelGrid(origin=(0.0, 0.0, 0.0), cell=25.0, shape=(4, 4, 4)),
    )
    surface = surface_geochemistry(ctx)
    assert surface["results"] == {}
    written = json.loads((tmp_path / "run" / "04_surface" / "Surface_Summary.json").read_text())
    assert written["basis"] == NO_SURFACE_SAMPLING
    assert written["elements"] == {}


def test_a_sensitivity_variant_keeps_the_extent_its_collars_are_confined_to(tmp_path):
    from shapely.geometry import box

    from mining_pipeline.engine.workflows.drill_holdout import variant_context
    from mining_pipeline.engine.workflows.drill_targeting import Context

    spec = {"seed": 3, "targets": {"belief_threshold": 0.5}}
    ctx = Context(
        spec=spec,
        spec_dir=tmp_path,
        output=tmp_path / "run",
        rng=np.random.default_rng(0),
        extent=box(0, 0, 100, 100),
        active=np.ones(8, dtype=bool),
    )
    ctx.notes.append("base note")
    variant = {"name": "cutoff_0.3", "overrides": {"targets.belief_threshold": 0.3}}
    changed = variant_context(ctx, variant, index=0, root=tmp_path / "sensitivity")
    # Designs confine collars to the licence inside the analysis extent, so a variant that
    # lost the extent would find no collar at all.
    assert changed.extent is ctx.extent
    assert changed.active is ctx.active
    # The run's fits are the variant's: a variant reuses every fit it does not change.
    assert changed.grade_fits is ctx.grade_fits and changed.body_tests is ctx.body_tests
    assert changed.spec["targets"]["belief_threshold"] == 0.3
    assert spec["targets"]["belief_threshold"] == 0.5
    assert changed.output == tmp_path / "sensitivity" / "cutoff_0.3"
    assert changed.notes == [] and changed.rng is not ctx.rng


def test_a_variant_rebuilds_what_it_overrides_and_cannot_override_shared_stages():
    from mining_pipeline.engine.workflows.drill_targeting import variant_rebuilds

    assert variant_rebuilds({"targets.belief_threshold": 0.3}) == set()
    # The run builds its geophysical members once; a variant changing how IP members are
    # judged must build its own, or the override would be silently ignored.
    assert variant_rebuilds({"geophysics.ip.member_doi": "member_sensitivity"}) == {"geophysics"}
    assert variant_rebuilds({"surface.lag_m": 25.0, "structure.observations": []}) == {"surface"}
    with pytest.raises(ValueError, match="grid"):
        variant_rebuilds({"grid.cell_m": 50.0})


def test_the_designs_run_after_the_hold_out_and_read_its_table_in_the_run_and_every_variant(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from mining_pipeline.engine.workflows import drill_calculation, drill_holdout

    calls: list[tuple[str, object]] = []
    tables = iter(["base table", "variant table"])

    def historical(ctx, *_, **__):
        # An empty table, named, so that the variant has no withheld interval to pair.
        table = pd.DataFrame()
        table.attrs["name"] = next(tables)
        calls.append(("holdout", table.attrs["name"]))
        return {"summary": {}, "table": table}

    def designs(ctx, holes, targets, *, holdout=None):
        calls.append(("designs", None if holdout is None else holdout.attrs["name"]))
        return {"programme": pd.DataFrame({"region_id": []}), "trenches": pd.DataFrame()}

    geophysics = {
        "ip": {"lines": [], "members": [], "left_out": []},
        "magnetics": {"scopes": []},
        "posterior": {},
        "physical_floor": False,
        "negative_support": "value",
        "cell_states": {"ip": {}, "magnetics": {}},
    }
    stand_ins = {
        "build_grid": lambda ctx: None,
        "prepare_holes": lambda ctx: SimpleNamespace(summary={}),
        "satellite_evidence": lambda ctx: None,
        "surface_geochemistry": lambda ctx: {"summary": {}},
        "geology_ensemble": lambda ctx, holes, **_: {"summary": {}},
        "geophysical_members": lambda ctx: geophysics,
        "shared_evidence": lambda *_: None,
        "target_model": lambda *_, **__: {"summary": {"regions": 0}},
        "blind_tests": lambda *_: {"holes": [], "summary": {}},
        "historical_holdout": historical,
        "design_programme": designs,
        "hole_tiers": lambda *_, **__: {
            "hole_tiers": {},
            "near_misses": [],
            "deposit_bodies": [],
            "regions": {},
        },
        "trench_programme": lambda *_, **__: {"trenches": {}, "programme": pd.DataFrame()},
    }
    for module in (drill_calculation, drill_holdout):
        for name, stand_in in stand_ins.items():
            if hasattr(module, name):
                monkeypatch.setattr(module, name, stand_in)
    spec = tmp_path / "spec.json"
    variant = {"name": "lower", "overrides": {"targets.belief_threshold": 0.4}}
    spec.write_text(
        json.dumps(
            {
                "seed": 1,
                "targets": {"belief_threshold": 0.5},
                "holdout": {},
                "sensitivity": {"variants": [variant]},
            }
        ),
        encoding="utf-8",
    )
    drill_calculation.execute(
        spec, tmp_path / "run", stages=("targets", "designs", "holdout", "sensitivity")
    )
    # Each design stage reads the hold-out made just before it, the variant's its own.
    assert calls == [
        ("holdout", "base table"),
        ("designs", "base table"),
        ("holdout", "variant table"),
        ("designs", "variant table"),
    ]
    # A run that holds nothing out designs from the declared target reading.
    calls.clear()
    drill_calculation.execute(spec, tmp_path / "designs_only", stages=("targets", "designs"))
    assert calls == [("designs", None)]


def test_the_operation_result_records_the_ip_models_the_reader_left_out(tmp_path, monkeypatch):
    """Beside the lines and joint models read, the result lists those the IP reader left out,
    each with why, as the run's notes name them."""

    from types import SimpleNamespace

    from mining_pipeline.engine.workflows import drill_calculation

    left_out = [
        {
            "line_id": "L2",
            "path": str(tmp_path / "L2_Model_v01.parquet"),
            "decision_use": "diagnostic_only",
            "decision_basis": "ambiguous station geometry",
            "reason": "diagnostic only",
        }
    ]
    geophysics = {
        "ip": {"lines": [{"line_id": "L1"}], "members": [], "left_out": left_out},
        "magnetics": {"scopes": []},
        "posterior": {},
        "physical_floor": False,
        "negative_support": "value",
        "cell_states": {"ip": {}, "magnetics": {}},
    }
    stand_ins = {
        "build_grid": lambda ctx: None,
        "prepare_holes": lambda ctx: SimpleNamespace(summary={}),
        "satellite_evidence": lambda ctx: None,
        "surface_geochemistry": lambda ctx: {"summary": {}},
        "geology_ensemble": lambda ctx, holes, **_: {"summary": {}},
        "geophysical_members": lambda ctx: geophysics,
        "shared_evidence": lambda *_: None,
        "target_model": lambda *_, **__: {"summary": {"regions": 0}},
    }
    for name, stand_in in stand_ins.items():
        monkeypatch.setattr(drill_calculation, name, stand_in)
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"seed": 1, "targets": {}}), encoding="utf-8")
    result = drill_calculation.execute(spec, tmp_path / "run", stages=("targets",))
    assert result["geophysics"]["ip_lines"] == [{"line_id": "L1"}]
    assert result["geophysics"]["ip_left_out"] == left_out


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        ({"dip_deg": 60.0}, "negative down"),
        ({"length_m": 0.0}, "length_m must be positive"),
        ({"region_id": None}, r"lacks \['region_id'\]"),
    ],
)
def test_a_declared_hole_the_designs_could_not_score_is_refused_before_the_first_stage(
    tmp_path, monkeypatch, change, refusal
):
    """A declared hole (one sketched in the 3-D view among them) with a rising dip, no length or
    no target region is refused before the grid is built, not after the hours of geology."""

    from mining_pipeline.engine.workflows import drill_calculation

    def reached(ctx):
        raise AssertionError("the run reached its grid")

    monkeypatch.setattr(drill_calculation, "build_grid", reached)
    hole = {
        "hole_id": "SK-01",
        "easting": 500.0,
        "northing": 500.0,
        "azimuth_deg": 90.0,
        "dip_deg": -60.0,
        "length_m": 200.0,
        "region_id": "TV01",
    }
    hole = {key: value for key, value in {**hole, **change}.items() if value is not None}
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps({"seed": 1, "targets": {}, "designs": {"declared": [hole]}}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match=refusal):
        drill_calculation.execute(spec, tmp_path / "run", stages=("targets", "designs"))


def test_declared_holes_must_be_a_list_of_objects_with_unique_ids():
    from mining_pipeline.engine.workflows.drill_declared import check_declared

    with pytest.raises(ValueError, match="list of holes"):
        check_declared({"hole_id": "SK-01"})
    with pytest.raises(ValueError, match="list of holes"):
        check_declared(["SK-01"])
    with pytest.raises(ValueError, match="repeats a hole_id"):
        check_declared([{"hole_id": "SK-01"}, {"hole_id": "SK-01"}])
    check_declared([])
