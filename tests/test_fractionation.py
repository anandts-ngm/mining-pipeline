"""The fractionation screen: a detection limit must never be read as a fertile ratio."""

from __future__ import annotations

import pandas as pd

from mining_pipeline.core.interpretation import fractionation


def _results(rows: list[tuple[str, str, float | None, bool, bool]]) -> pd.DataFrame:
    """Tidy assay rows shaped like :mod:`core.assay_lab` output."""

    return pd.DataFrame(
        [
            {
                "sample_id": sample,
                "analyte": element,
                "element": element,
                "method": "IC40A",
                "value_ppm": value,
                "censored": censored,
                "over_limit": False,
                "not_analysed": missing,
            }
            for sample, element, value, censored, missing in rows
        ]
    )


def test_a_censored_denominator_is_a_bound_and_never_counts_as_fertile():
    """Ta reported as '<0.05' means the true Nb/Ta is larger, not smaller.

    Computing the ratio at the limit gives 40, which already fails the threshold; but had Nb
    been small the same arithmetic could land under 8 and manufacture a fertile pegmatite out
    of a detection limit. The flag is what stops that, so it is asserted directly.
    """

    frame = _results(
        [
            ("S1", "Nb", 2.0, False, False),
            ("S1", "Ta", 0.05, True, False),  # censored: true Ta is smaller
            ("S2", "Nb", 4.0, False, False),
            ("S2", "Ta", 1.0, False, False),  # measured, Nb/Ta = 4 -> fertile
        ]
    )
    table = fractionation.fractionation_table(frame)
    assert table.loc["S1", "Nb_Ta"] == 40.0
    assert not table.loc["S1", "Nb_Ta_measured"]
    assert table.loc["S1", "Nb_Ta_bound"] == "lower"
    assert table.loc["S2", "Nb_Ta"] == 4.0
    assert table.loc["S2", "Nb_Ta_measured"]
    assert pd.isna(table.loc["S2", "Nb_Ta_bound"])

    screen = fractionation.screen_pegmatites(frame)
    # One measured ratio, one bounded; only the measured one can be called fertile.
    assert screen.summary["Nb_Ta"]["measured"] == 1
    assert screen.summary["Nb_Ta"]["bounded"] == 1
    assert screen.summary["Nb_Ta"]["fertile_count"] == 1


def test_evolved_ratios_with_background_contents_are_not_called_fertile():
    """Two of three ratios evolved but lithium at 40 ppm is not a rare-element pegmatite."""

    rows = []
    for sample in ("S1", "S2", "S3"):
        rows += [
            (sample, "K", 20_000.0, False, False),
            (sample, "Rb", 100.0, False, False),  # K/Rb = 200, not fertile
            (sample, "Nb", 4.0, False, False),
            (sample, "Ta", 1.0, False, False),  # Nb/Ta = 4, fertile
            (sample, "Zr", 60.0, False, False),
            (sample, "Hf", 4.0, False, False),  # Zr/Hf = 15, fertile
            (sample, "Li", 40.0, False, False),
            (sample, "Cs", 5.0, False, False),
        ]
    screen = fractionation.screen_pegmatites(_results(rows))
    assert screen.samples == 3
    assert screen.summary["K_Rb"]["fertile_count"] == 0
    assert screen.summary["Nb_Ta"]["fertile_count"] == 3
    assert screen.summary["Zr_Hf"]["fertile_count"] == 3
    assert screen.indicator_max_ppm["Li"] == 40.0
    assert "not rare-element fertile" in screen.verdict


def test_contents_and_ratios_together_do_call_it_fertile():
    rows = []
    for sample in ("S1", "S2"):
        rows += [
            (sample, "K", 10_000.0, False, False),
            (sample, "Rb", 400.0, False, False),  # K/Rb = 25
            (sample, "Nb", 2.0, False, False),
            (sample, "Ta", 2.0, False, False),  # Nb/Ta = 1
            (sample, "Zr", 30.0, False, False),
            (sample, "Hf", 3.0, False, False),  # Zr/Hf = 10
            (sample, "Li", 4_200.0, False, False),
            (sample, "Cs", 180.0, False, False),
        ]
    screen = fractionation.screen_pegmatites(_results(rows))
    assert screen.verdict.startswith("rare-element fertile")


def test_a_censored_indicator_does_not_set_the_ceiling():
    """The maximum content has to come from a measurement, not from a limit."""

    frame = _results(
        [
            ("S1", "Li", 5_000.0, True, False),  # censored at a high limit: not a measurement
            ("S2", "Li", 12.0, False, False),
        ]
    )
    screen = fractionation.screen_pegmatites(frame)
    assert screen.indicator_max_ppm["Li"] == 12.0
