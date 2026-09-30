"""The overlap caption: the median alone hides an amplitude difference."""

from __future__ import annotations

import pytest

from mining_pipeline.products.magnetic_atlas import _overlap_caption


def test_no_overlap_metric_says_nothing():
    assert _overlap_caption({}) == ()
    assert _overlap_caption({"merged_overlap_median_difference_nt": None}) == ()


def test_a_datum_offset_is_reported_as_a_difference():
    caption = _overlap_caption(
        {
            "merged_overlap_median_difference_nt": 120.0,
            "merged_overlap_gain": 1.01,
            "merged_overlap_prefers_gain": 0,
        }
    )
    assert len(caption) == 1
    assert "+120 nT" in caption[0]
    assert "x the UAV" not in caption[0], "a level shift must not be dressed up as a gain"


def test_an_amplitude_difference_leads_with_the_gain():
    """+6 nT reads as agreement; 1.30x is the finding a reader needs."""

    caption = _overlap_caption(
        {
            "merged_overlap_median_difference_nt": 6.156,
            "merged_overlap_gain": 1.304,
            "merged_overlap_prefers_gain": 1,
        }
    )
    assert len(caption) == 1
    text = caption[0]
    assert "1.30x the UAV" in text
    assert "+6 nT" in text, "the median still belongs in the caption, just not alone"
    assert text.index("1.30x") < text.index("+6 nT"), "the larger fact goes first"


def test_a_non_finite_gain_falls_back_to_the_median():
    caption = _overlap_caption(
        {
            "merged_overlap_median_difference_nt": 40.0,
            "merged_overlap_gain": float("nan"),
            "merged_overlap_prefers_gain": 1,
        }
    )
    assert len(caption) == 1
    assert "+40 nT" in caption[0]
    assert "nanx" not in caption[0]


@pytest.mark.parametrize("gain", [False, True])
def test_overlap_metrics_do_not_identify_an_elevation_cause(gain):
    text = " ".join(
        _overlap_caption(
            {
                "merged_overlap_median_difference_nt": 120.0,
                "merged_overlap_gain": 1.3,
                "merged_overlap_prefers_gain": gain,
            }
        )
    ).lower()
    assert "absorbs" not in text
    assert "not a datum offset" not in text
    assert "closer sensor" not in text
    assert "cause" in text and "not" in text


def test_nonfinite_overlap_is_not_reported_as_a_measurement():
    assert _overlap_caption({"merged_overlap_median_difference_nt": float("nan")}) == ()
