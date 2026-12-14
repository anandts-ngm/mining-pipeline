"""Conductivity-scaled quantities, the class section and the depth strips of a 2.5-D section."""

from __future__ import annotations

import json
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip import section_products
from mining_pipeline.core.ip.contracts import InversionSettings


def _cells(**columns):
    base = {
        "line_id": "L",
        "along_m": [0.0, 10.0, 20.0, 30.0, 40.0],
        "elevation_m": 95.0,
        "depth_m": 5.0,
        "cell_m": 10.0,
        "resistivity_ohm_m": [50.0, 400.0, 50.0, 400.0, 50.0],
        "chargeability_mv_v": [12.0, 12.0, 5.0, 2.0, 30.0],
        "doi_index": [0.1, 0.1, 0.1, 0.1, 0.9],
        "doi_dc_index": 0.1,
    }
    return pd.DataFrame({**base, **columns})


def test_the_class_section_names_properties_not_rocks_or_ore():
    """IP-04: low chargeability does not exclude oxide, sparse, non-polarisable or unresolved
    mineralisation, and high chargeability can be graphite, clay or barren sulphide. Each class
    names the recovered properties only; the record says what else each can be."""

    from mining_pipeline.core.ip.section_products import HISTORICAL_CLASSES, IP_CLASSES
    from mining_pipeline.products.color_ramps import IP_CLASS_COLOURS

    words = ("barren", "sulphide", "graphite", "silicified", "ore", "mineralis")
    for key, label in IP_CLASSES:
        assert not any(word in f"{key} {label}".casefold() for word in words), (key, label)
    assert set(IP_CLASS_COLOURS) == {key for key, _label in IP_CLASSES}
    cells = _cells()
    record = section_products.classify(
        cells, threshold_mv_v=12.0, split_ohm_m=100.0, settings=InversionSettings()
    )
    assert "low_chargeability" in set(cells["ip_class"])
    limitation = record["limitation"].casefold()
    assert "does not exclude" in limitation and "graphite" in limitation
    # Runs written before keep their own key, drawn as the class it was renamed to.
    assert HISTORICAL_CLASSES == {"low_barren": "low_chargeability"}


def test_a_runs_class_style_draws_the_key_older_runs_wrote():
    from mining_pipeline.products.magnetics import _ip_class_qml

    qml = _ip_class_qml()
    assert 'value="low_chargeability"' in qml and 'value="low_barren"' in qml
    assert "barren" not in qml.replace('value="low_barren"', "")


def test_normalized_chargeability_and_metal_factor_follow_their_definitions():
    cells = _cells(resistivity_ohm_m=[50.0, 400.0, 0.0, 400.0, 50.0])
    section_products.add_conductivity_scaled(cells)
    # 12 mV/V over 50 ohm m is 0.24 mS/m; the metal factor is the same ratio times 1000.
    assert cells.loc[0, "normalized_chargeability_ms_m"] == pytest.approx(0.24)
    assert cells.loc[0, "metal_factor"] == pytest.approx(240.0)
    assert np.isnan(cells.loc[2, "normalized_chargeability_ms_m"])


def test_cells_are_classed_by_the_zone_threshold_the_split_and_the_doi():
    cells = _cells()
    settings = InversionSettings()
    threshold = section_products.chargeable_threshold(cells, settings)
    # P90 of the four cells inside the IP DOI is 12, above the 8 mV/V floor.
    assert threshold == pytest.approx(12.0)
    record = section_products.classify(
        cells, threshold_mv_v=threshold, split_ohm_m=100.0, settings=settings
    )
    assert cells["ip_class"].tolist() == [
        "chargeable_conductive",
        "chargeable_resistive",
        "low_chargeability",
        "low_chargeability",
        "unconstrained",  # 30 mV/V, but outside the IP depth of investigation
    ]
    assert record["weakly_chargeable_threshold_mv_v"] == pytest.approx(6.0)
    assert record["cells"]["low_chargeability"] == 2 and record["cells"]["weakly_chargeable"] == 0

    weak = replace(settings, weakly_chargeable_fraction=0.4)
    section_products.classify(cells, threshold_mv_v=threshold, split_ohm_m=100.0, settings=weak)
    assert cells.loc[2, "ip_class"] == "weakly_chargeable"

    # A cell outside the resistivity DOI is unconstrained too, and so is every cell when no
    # resistivity split could be derived.
    cells.loc[0, "doi_dc_index"] = 0.9
    section_products.classify(cells, threshold_mv_v=threshold, split_ohm_m=100.0, settings=settings)
    assert cells.loc[0, "ip_class"] == "unconstrained"
    section_products.classify(cells, threshold_mv_v=threshold, split_ohm_m=None, settings=settings)
    assert set(cells["ip_class"]) == {"unconstrained"}


def test_a_weighted_percentile_is_the_level_a_share_of_the_weight_lies_at_or_below():
    values = np.array([20.0] * 8 + [4.0, 6.0])
    areas = np.array([12.5**2] * 8 + [50.0**2] * 2)
    # The eight fine cells are four fifths of the cells and a fifth of the area.
    assert np.percentile(values, 50) == 20.0
    assert section_products.weighted_percentile(values, areas, 50.0) == 6.0
    assert section_products.weighted_percentile(values, areas, 90.0) == 20.0
    # On cells of one size it is a cell's own value, never one interpolated between two cells.
    assert section_products.weighted_percentile(np.arange(1.0, 11.0), np.ones(10), 90.0) == 9.0
    assert section_products.weighted_percentile(np.array([7.0]), np.array([2.0]), 90.0) == 7.0


def test_the_chargeable_threshold_is_the_p90_of_the_sections_area_not_of_its_cell_count():
    settings = InversionSettings(chargeable_min_mv_v=8.0)
    # Four fine cells near the electrodes are half the cells and 625 of 10,625 m2: by count the
    # P90 is theirs, by area it is the most chargeable coarse cell.
    shallow_hot = pd.DataFrame(
        {
            "chargeability_mv_v": [30.0] * 4 + [9.0, 10.0, 11.0, 12.0],
            "cell_m": [12.5] * 4 + [50.0] * 4,
            "doi_index": 0.1,
        }
    )
    assert np.percentile(shallow_hot["chargeability_mv_v"], 90) == pytest.approx(30.0)
    assert section_products.chargeable_threshold(shallow_hot, settings) == pytest.approx(12.0)
    # Twelve quiet fine cells outvote two chargeable coarse ones by count and leave the line at
    # its floor, although the coarse cells are most of its area.
    deep_hot = pd.DataFrame(
        {
            "chargeability_mv_v": [2.0] * 12 + [10.0, 12.0],
            "cell_m": [12.5] * 12 + [50.0] * 2,
            "doi_index": 0.1,
        }
    )
    assert np.percentile(deep_hot["chargeability_mv_v"], 90) < settings.chargeable_min_mv_v
    assert section_products.chargeable_threshold(deep_hot, settings) == pytest.approx(12.0)
    quiet = deep_hot.assign(chargeability_mv_v=2.0)
    assert section_products.chargeable_threshold(quiet, settings) == settings.chargeable_min_mv_v


GDP = "Zonge GDP-32 Mx chargeability over 450-1100 ms after turn-off"
IRIS = "IRIS M chargeability over 240-1840 ms after turn-off"


def test_a_lines_chargeable_floor_is_the_floor_of_its_own_chargeability_definition():
    # One number is two levels of ground under two definitions: Nudengiin Khar's GDP-32 Mx
    # reads 2.09 times the IRIS M of the same decay, so its floor is given apart.
    settings = InversionSettings(
        chargeable_min_mv_v=8.0, chargeable_min_by_definition_mv_v={GDP: 16.7}
    )
    quiet = pd.DataFrame({"chargeability_mv_v": [2.0] * 10, "cell_m": 10.0, "doi_index": 0.1})
    assert section_products.chargeable_threshold(quiet, settings, IRIS) == 8.0
    assert section_products.chargeable_threshold(quiet, settings, GDP) == 16.7
    assert section_products.chargeable_threshold(quiet, settings) == 8.0
    with pytest.raises(ValueError, match="finite and nonnegative"):
        InversionSettings(chargeable_min_by_definition_mv_v={GDP: -1.0})


@pytest.mark.parametrize(
    ("declared", "message"),
    [
        ({"max_iterations": 2.5}, "max_iterations"),
        ({"max_iterations": True}, "max_iterations"),
        ({"max_cg_iterations": 0}, "max_cg_iterations"),
        ({"maximum_nrms": True}, "maximum_nrms"),
        ({"eta_upper": True}, "eta_upper"),
        ({"doi_threshold": float("nan")}, "doi_threshold"),
        ({"conductivity_max": -1.0}, "conductivity_max"),
        ({"chargeable_min_mv_v": False}, "chargeable floors"),
        ({"chargeable_min_by_definition_mv_v": {GDP: True}}, "chargeable floors"),
        ({"chargeable_min_by_definition_mv_v": {GDP: "16.7"}}, "chargeable floors"),
        ({"regularization_lengths": [1.0, True]}, "regularization_lengths"),
        ({"strip_depths_m": [50.0, False]}, "strip_depths_m"),
        ({"doi": 1}, "doi"),
        ({"sparse_ip": "yes"}, "sparse_ip"),
    ],
)
def test_a_boolean_or_fractional_value_never_reaches_the_section_inversion(declared, message):
    """CFG-02: a Boolean is no calibrated quantity and a fractional count no solver limit; JSON
    declares both, so the settings refuse them before any fit (false would read as a 0 floor)."""

    from mining_pipeline.core.ip.contracts import section_settings

    with pytest.raises(ValueError, match=message):
        section_settings(json.loads(json.dumps(declared)))


def test_an_explicit_zero_floor_is_kept_and_an_unlisted_definition_takes_the_default():
    from mining_pipeline.core.ip.contracts import section_settings

    settings = section_settings(
        {"chargeable_min_mv_v": 8.0, "chargeable_min_by_definition_mv_v": {GDP: 0, IRIS: 16.7}}
    )
    assert settings.chargeable_floor(GDP) == 0.0
    assert settings.chargeable_floor(IRIS) == 16.7
    assert settings.chargeable_floor("a definition no table lists") == 8.0
    assert section_settings({"max_iterations": 33}).max_iterations == 33


def test_a_runs_record_gives_the_floor_its_threshold_kept_to():
    from mining_pipeline.core.ip.contracts import recorded_chargeable_floor

    section = {"chargeable_zones": {"threshold_mv_v": 17.0, "floor_mv_v": 16.7}}
    assert recorded_chargeable_floor(section) == 16.7
    assert recorded_chargeable_floor({"chargeable_floor_mv_v": 8.0}) == 8.0
    # A run from before the floors were given per definition recorded its one floor.
    assert recorded_chargeable_floor({"settings": {"chargeable_min_mv_v": 8.0}}) == 8.0
    assert recorded_chargeable_floor({}) is None


def test_the_resistivity_split_is_shared_by_the_lines_inverted_together_or_declared():
    settings = InversionSettings()
    fine = _cells(resistivity_ohm_m=[10.0] * 5, cell_m=1.0)
    coarse = _cells(resistivity_ohm_m=[1000.0] * 5, cell_m=10.0, doi_dc_index=[0.1] * 4 + [0.9])
    derived = section_products.resistivity_split([("A", fine), ("B", coarse)], settings)
    # Five small cells cannot outvote four large ones: the median is area-weighted.
    assert derived["resistivity_split_ohm_m"] == 1000.0
    assert derived["lines"] == ["A", "B"] and "area-weighted median" in derived["basis"]
    declared = section_products.resistivity_split(
        [("A", fine)], replace(settings, resistivity_split_ohm_m=250.0)
    )
    assert declared["resistivity_split_ohm_m"] == 250.0 and declared["basis"].startswith("declared")
    outside = section_products.resistivity_split([("A", _cells(doi_dc_index=0.9))], settings)
    assert outside["resistivity_split_ohm_m"] is None


def test_depth_strips_follow_the_cut_through_the_cells_without_interpolating():
    # Two rows of 20 m cells under flat ground at 100 m: centres at 90 m and 70 m.
    along = np.arange(10.0, 100.0, 20.0)
    cells = pd.DataFrame(
        {
            "along_m": np.r_[along, along],
            "elevation_m": np.r_[np.full(5, 90.0), np.full(5, 70.0)],
            "cell_m": 20.0,
            "chargeability_mv_v": np.r_[np.arange(5.0), 10 + np.arange(5.0)],
            "resistivity_ohm_m": 100.0,
            "normalized_chargeability_ms_m": 0.1,
            "metal_factor": 100.0,
            "ip_class": "low_barren",
            "doi_index": 0.2,
            "doi_dc_index": 0.2,
        }
    )
    strips = section_products.depth_strips(
        cells, lambda x: np.full_like(x, 100.0), chainage_range=(0.0, 100.0), depths_m=(5, 25, 60)
    )
    shallow = strips[strips["depth_m"] == 5]
    assert shallow["chargeability_mv_v"].tolist() == [0.0, 1.0, 2.0, 3.0, 4.0]
    assert shallow["along_from_m"].tolist() == pytest.approx([0.0, 20.0, 40.0, 60.0, 80.0])
    assert shallow["along_to_m"].tolist() == pytest.approx([20.0, 40.0, 60.0, 80.0, 100.0])
    assert strips[strips["depth_m"] == 25]["chargeability_mv_v"].tolist() == [10, 11, 12, 13, 14]
    # 60 m is below the modelled core: no cell, no strip.
    assert set(strips["depth_m"]) == {5, 25}

    # On ground falling eastward the cut leaves the upper row 75 m along, inside the cell
    # centred at 70 m, so that cell's column gives two strips and the lower one starts there.
    sloping = section_products.depth_strips(
        cells, lambda x: 100.0 - 0.2 * x, chainage_range=(0.0, 100.0), depths_m=(5,)
    )
    assert sloping["chargeability_mv_v"].tolist() == [0.0, 1.0, 2.0, 3.0, 13.0, 14.0]
    assert sloping.iloc[4]["along_from_m"] == pytest.approx(75.0)
    assert sloping.iloc[4]["along_to_m"] == pytest.approx(80.0)

    from shapely.geometry import LineString

    mapper = lambda x: (500_000.0 + np.asarray(x), 5_000_000.0 + 0 * np.asarray(x), None)  # noqa: E731
    geometries = section_products.strip_geometries(shallow, mapper, [0.0, 50.0, 100.0])
    assert geometries[2] == LineString([(500_040.0, 5e6), (500_050.0, 5e6), (500_060.0, 5e6)])


def test_the_class_palette_and_scales_are_registered_in_the_shared_scheme():
    from mining_pipeline.products import color_ramps

    assert set(color_ramps.IP_CLASS_COLOURS) == {key for key, _ in section_products.IP_CLASSES}
    for quantity in ("normalized_chargeability_ms_m", "metal_factor"):
        style = color_ramps.quantity_style(quantity, unit="mS/m")
        assert (style.ramp, style.normalization) == ("resistivity", "log")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"weakly_chargeable_fraction": 1.0},
        {"resistivity_split_ohm_m": -5.0},
        {"strip_depths_m": ()},
        {"strip_depths_m": (50.0, 50.0)},
    ],
)
def test_invalid_section_product_settings_are_rejected(kwargs):
    with pytest.raises(ValueError):
        InversionSettings(**kwargs)


def test_section_product_settings_do_not_invalidate_a_fit():
    from mining_pipeline.core.ip.checkpoints import fingerprint

    base = InversionSettings()
    key = fingerprint(base, [np.zeros(2)])
    for changed in (
        replace(base, strip_depths_m=(25.0,)),
        replace(base, resistivity_split_ohm_m=300.0),
        replace(base, weakly_chargeable_fraction=0.3),
        replace(base, chargeable_min_mv_v=5.0),
    ):
        assert fingerprint(changed, [np.zeros(2)]) == key
    assert fingerprint(replace(base, data_loss="huber"), [np.zeros(2)]) != key
