"""Control-sample arithmetic, pinned against the register's real grammar."""

from __future__ import annotations

import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import qc_controls


def _register(tmp_path, rows):
    """The project register's shape: four banner rows, then the header at row five."""

    frame = pd.DataFrame(rows)
    path = tmp_path / "sampling.xlsx"
    with pd.ExcelWriter(path) as writer:
        frame.to_excel(writer, sheet_name="03_QAQC_Эталон", index=False, startrow=4)
    return path


def test_certified_values_are_parsed_from_the_certificate_prose(tmp_path):
    path = _register(
        tmp_path,
        [
            {
                "CRM/Blank code": "Oreos 502d",
                "Certified value": "Au 0.499 ppm; Cu 0.776 wt.%; Mo 249 ppm",
                "Tolerance / 2SD": "2SD: Au 0.477-0.522; Cu 0.730-0.821; Mo IND",
                "Certificate No.": "COA-1599-OREAS502d-R1",
            },
            {  # the register repeats a standard once per insertion; one truth each
                "CRM/Blank code": "Oreos 502d",
                "Certified value": "Au 0.499 ppm; Cu 0.776 wt.%; Mo 249 ppm",
                "Tolerance / 2SD": "2SD: Au 0.477-0.522; Cu 0.730-0.821; Mo IND",
                "Certificate No.": "COA-1599-OREAS502d-R1",
            },
            {
                "CRM/Blank code": "Oreos 21f",
                "Certified value": "Au <1 ppb; Cu 4.90 ppm",
                "Tolerance / 2SD": "2SD: Au IND; Cu 3.89-5.92",
                "Certificate No.": "COA-1607-OREAS21f-R0",
            },
            {  # a field-duplicate bookkeeping row contributes nothing rather than raising
                "CRM/Blank code": "dub",
                "Certified value": float("nan"),
                "Tolerance / 2SD": "Compare with linked original sample",
                "Certificate No.": float("nan"),
            },
        ],
    )
    certified = qc_controls.read_certified_values(path)
    by_key = {(c.code, c.element): c for c in certified}
    assert len(certified) == 5

    copper = by_key[("Oreos 502d", "Cu")]
    assert copper.value_ppm == pytest.approx(7760.0)  # 0.776 wt.% in ppm
    assert copper.low_2sd_ppm == pytest.approx(7300.0)
    assert copper.sd1_ppm == pytest.approx(227.5)

    gold = by_key[("Oreos 502d", "Au")]
    assert gold.value_ppm == pytest.approx(0.499)
    assert gold.certificate == "COA-1599-OREAS502d-R1"

    blank_gold = by_key[("Oreos 21f", "Au")]
    assert blank_gold.value_ppm is None  # "<1 ppb" is a bound, not a concentration
    assert blank_gold.upper_limit_ppm == pytest.approx(0.001)
    assert blank_gold.sd1_ppm is None  # IND

    molybdenum = by_key[("Oreos 502d", "Mo")]
    assert molybdenum.value_ppm == pytest.approx(249.0)
    assert molybdenum.sd1_ppm is None


def _certified(**overrides) -> qc_controls.CertifiedValue:
    values = {
        "code": "STD-1",
        "element": "Cu",
        "value_ppm": 1000.0,
        "upper_limit_ppm": None,
        "low_2sd_ppm": 900.0,
        "high_2sd_ppm": 1100.0,
        "certificate": None,
    }
    values.update(overrides)
    return qc_controls.CertifiedValue(**values)


def test_crm_verdicts_follow_the_certificate_windows():
    certified = (_certified(),)  # sd1 = 50
    measured = pd.DataFrame(
        [
            {"code": "STD-1", "element": "Cu", "value_ppm": 1090.0},  # within 2SD
        ]
    )
    row = qc_controls.crm_assessment(measured, certified).iloc[0]
    assert row["verdict"] == "PASS" and "2SD" in row["criterion"]

    warning = qc_controls.crm_assessment(
        pd.DataFrame([{"code": "STD-1", "element": "Cu", "value_ppm": 1130.0}]), certified
    ).iloc[0]
    assert warning["verdict"] == "WARNING"  # between 2 and 3 SD

    fail = qc_controls.crm_assessment(
        pd.DataFrame([{"code": "STD-1", "element": "Cu", "value_ppm": 1200.0}]), certified
    ).iloc[0]
    assert fail["verdict"] == "FAIL"
    assert fail["bias_pct"] == pytest.approx(20.0)


def test_two_successive_readings_beyond_2sd_on_one_side_fail_the_second():
    """The 2-2s rule of Westgard et al. (1981): one reading between 2 and 3 SD warns, and the
    next reading of the same material beyond 2SD on the same side fails."""

    certified = (_certified(),)  # 2SD window 900-1100, 3SD window 850-1150

    def judged(values, **columns):
        measured = pd.DataFrame({"code": "STD-1", "element": "Cu", "value_ppm": values} | columns)
        return qc_controls.crm_assessment(measured, certified)

    run = judged([1120.0, 1130.0, 1125.0, 1000.0, 1120.0])
    assert run.verdict.tolist() == ["WARNING", "FAIL", "FAIL", "PASS", "WARNING"]
    assert run.criterion[1].startswith(qc_controls.TWO_OF_TWO_RULE) and "above" in run.criterion[1]
    assert "beyond 3SD failure" in run.criterion[0]
    assert judged([1120.0, 880.0, 1120.0, 880.0]).verdict.tolist() == ["WARNING"] * 4
    assert judged([1000.0, 1120.0, 1000.0]).verdict.tolist() == ["PASS", "WARNING", "PASS"]
    # A reading beyond 3SD lies beyond 2SD too, so the warning after it on its side fails.
    low = judged([800.0, 880.0], sample_id=["C1", "C2"])
    assert low.verdict.tolist() == ["FAIL", "FAIL"]
    assert "(C1) both lie below" in low.criterion[1]
    # Each method's readings are a series of their own, and so are each material's.
    by_method = judged([1120.0, 1120.0, 1120.0], method=["IC40A", "ICP90A", "IC40A"])
    assert by_method.verdict.tolist() == ["WARNING", "WARNING", "FAIL"]
    # A reading below a limit inside the window could lie on either side, so it breaks the
    # succession; a control not read for the element is no observation and is passed over.
    bounded = judged([1120.0, 1000.0, 1120.0], censored=[False, True, False])
    assert bounded.verdict.tolist() == ["WARNING", "UNASSESSABLE", "WARNING"]
    unread = judged([1120.0, float("nan"), 1120.0])
    assert unread.verdict.tolist() == ["WARNING", "UNASSESSABLE", "FAIL"]


def test_crm_without_a_window_falls_back_to_the_named_bias_rule():
    certified = (_certified(low_2sd_ppm=None, high_2sd_ppm=None),)
    passing = qc_controls.crm_assessment(
        pd.DataFrame([{"code": "STD-1", "element": "Cu", "value_ppm": 1250.0}]), certified
    ).iloc[0]
    assert passing["verdict"] == "PASS" and "±30%" in passing["criterion"]

    failing = qc_controls.crm_assessment(
        pd.DataFrame([{"code": "STD-1", "element": "Cu", "value_ppm": 1400.0}]), certified
    ).iloc[0]
    assert failing["verdict"] == "FAIL"


def test_a_field_pxrf_reading_without_a_window_is_held_to_method_6200_s_twenty_per_cent():
    certified = (_certified(low_2sd_ppm=None, high_2sd_ppm=None),)
    assert (qc_controls.PXRF_BIAS_LIMIT.pct, qc_controls.LABORATORY_BIAS_LIMIT.pct) == (20.0, 30.0)

    def judged(value_ppm: float, **flags):
        reading = pd.DataFrame([{"code": "STD-1", "element": "Cu", "value_ppm": value_ppm} | flags])
        return qc_controls.crm_assessment(
            reading, certified, bias_limit=qc_controls.PXRF_BIAS_LIMIT
        ).iloc[0]

    # 25 % high passes the laboratory's window and fails the field instrument's.
    high = judged(1250.0)
    assert high["verdict"] == "FAIL"
    assert "±20%" in high["criterion"] and "Method 6200" in high["criterion"]
    assert judged(1190.0)["verdict"] == "PASS" and judged(790.0)["verdict"] == "FAIL"
    # A reading below a limit under the window's low end (800 ppm) cannot be the material.
    assert judged(750.0, censored=True)["verdict"] == "FAIL"
    assert judged(850.0, censored=True)["verdict"] == "UNASSESSABLE"


def test_without_certificate_windows_the_bias_limit_judges_every_reading():
    """A field pXRF reading is held to Method 6200's ±20 %, not to the certificate's 2SD window
    (900-1100 ppm): 1150 ppm is beyond 3SD yet 15 % high, and two readings beyond 2SD on one
    side fail nothing by the 2-2s rule."""

    certified = (_certified(),)
    measured = pd.DataFrame(
        {"code": "STD-1", "element": "Cu", "value_ppm": [1150.0, 1190.0, 1210.0, 790.0]}
    )
    table = qc_controls.crm_assessment(
        measured, certified, bias_limit=qc_controls.PXRF_BIAS_LIMIT, certificate_windows=False
    )
    assert table.verdict.tolist() == ["PASS", "PASS", "FAIL", "FAIL"]
    assert all("±20%" in text and "2SD" not in text for text in table.criterion)
    # A limit under 80 % of the certified value cannot be the material.
    bounded = qc_controls.crm_assessment(
        pd.DataFrame([{"code": "STD-1", "element": "Cu", "value_ppm": 790.0, "censored": True}]),
        certified,
        bias_limit=qc_controls.PXRF_BIAS_LIMIT,
        certificate_windows=False,
    )
    assert bounded.verdict.tolist() == ["FAIL"]


def test_a_blank_without_a_known_limit_passes_below_detection_and_cannot_be_judged_above():
    certified = (qc_controls.CertifiedValue("BLK", "Bi", None, 0.01, None, None, None),)
    measured = pd.DataFrame(
        {
            "code": "BLK",
            "element": "Bi",
            "value_ppm": [float("nan"), 11.0, 11.0, 0.005],
            "censored": [True, False, False, False],
            "lower_detection_ppm": [float("nan"), float("nan"), 2.0, float("nan")],
        }
    )
    table = qc_controls.blank_contamination(measured, certified, detection_multiple=3.0)
    # Below a limit nobody wrote is below three times it; 11 ppm against a 0.01 ppm material is
    # noise or contamination only a limit can tell, and with a 2 ppm limit it is contamination.
    assert table.verdict.tolist() == ["PASS", "UNASSESSABLE", "FAIL", "PASS"]
    assert table.contamination_ceiling_ppm.tolist()[2] == pytest.approx(6.0)


def test_blank_upper_bound_and_uncertified_element_are_their_own_verdicts():
    certified = (
        _certified(
            code="BLANK-1",
            element="Au",
            value_ppm=None,
            upper_limit_ppm=0.001,
            low_2sd_ppm=None,
            high_2sd_ppm=None,
        ),
    )
    measured = pd.DataFrame(
        [
            {"code": "BLANK-1", "element": "Au", "value_ppm": 0.0005},
            {"code": "BLANK-1", "element": "Zn", "value_ppm": 12.0},
        ]
    )
    table = qc_controls.crm_assessment(measured, certified).set_index("element")
    assert table.loc["Au", "verdict"] == "PASS"
    assert "upper bound" in table.loc["Au", "criterion"]
    # A control measured for an element its certificate never states is a finding, not a drop.
    assert table.loc["Zn", "verdict"] == "NOT_CERTIFIED"


def test_a_bounded_control_reading_is_judged_where_its_bound_settles_it():
    certified = (
        qc_controls.CertifiedValue("STD", "Cu", 1000.0, None, 950.0, 1050.0, None),
        qc_controls.CertifiedValue("BLK", "Cu", None, 1.0, None, None, None),
    )
    measured = pd.DataFrame(
        {
            "code": ["STD", "STD", "STD", "STD", "BLK", "BLK", "BLK"],
            "element": ["Cu"] * 7,
            "value_ppm": [0.5, 10000.0, 1000.0, 1000.0, 0.5, 5.0, 2.0],
            "censored": [True, False, True, False, True, False, True],
            "over_limit": [False, True, False, True, False, True, False],
        }
    )
    verdicts = qc_controls.crm_assessment(measured, certified).verdict.tolist()
    # Below a 0.5 ppm limit and over a 10,000 ppm ceiling cannot be 1,000 ppm; a limit or
    # ceiling inside the window could fall either side. A blank below a limit within its bound
    # passes, over a ceiling above it fails, and below a limit above it is open.
    assert verdicts == [
        "FAIL",
        "FAIL",
        "UNASSESSABLE",
        "UNASSESSABLE",
        "PASS",
        "FAIL",
        "UNASSESSABLE",
    ]


def test_a_blank_is_judged_on_contamination_above_its_material_and_the_noise():
    certified = (
        qc_controls.CertifiedValue("BLK", "Mo", 0.2, None, 0.15, 0.25, None),
        qc_controls.CertifiedValue("BLK", "Zn", None, 0.5, None, None, None),
    )
    measured = pd.DataFrame(
        {
            "code": ["BLK"] * 8,
            "element": ["Mo", "Mo", "Zn", "Zn", "Zn", "Cu", "Cu", "Cu"],
            "value_ppm": [30.0, 0.27, 2.0, 5.0, 1.0, 9.0, 1.2, 0.5],
            "censored": [False, False, False, False, True, False, False, True],
            "lower_detection_ppm": [0.05, 0.05, 1.0, 1.0, 1.0, 0.5, 0.5, 0.5],
        }
    )
    table = qc_controls.blank_contamination(measured, certified, detection_multiple=3.0)
    # Mo: the top of its 3SD window (0.275 ppm) exceeds three limits (0.15 ppm).
    # Zn: three limits (3 ppm) exceed its certified bound (0.5 ppm).
    assert table.contamination_ceiling_ppm.tolist()[:5] == pytest.approx(
        [0.275, 0.275, 3.0, 3.0, 3.0]
    )
    # Cu, which the material's certificate does not state: the ceiling is never below three
    # limits, so 1.2 ppm and a result below detection pass; 9 ppm could be the material's own.
    assert table.verdict.tolist() == [
        "FAIL", "PASS", "PASS", "FAIL", "PASS", "NOT_CERTIFIED", "PASS", "PASS"
    ]  # fmt: skip


def test_duplicate_rpd_bands_and_the_unassessable_pair():
    pairs = pd.DataFrame(
        [
            {"element": "Cu", "original_ppm": 100.0, "duplicate_ppm": 110.0},  # ~9.5%
            {"element": "Cu", "original_ppm": 100.0, "duplicate_ppm": 145.0},  # ~36.7%
            {"element": "Cu", "original_ppm": 100.0, "duplicate_ppm": 300.0},  # 100%
            {"element": "Cu", "original_ppm": 0.0, "duplicate_ppm": 0.0},
            {"element": "Cu", "original_ppm": None, "duplicate_ppm": 50.0},
        ]
    )
    out = qc_controls.duplicate_rpd(pairs)
    assert out["verdict"].tolist() == [
        "GOOD",
        "WARNING",
        "INVESTIGATE",
        "UNASSESSABLE",
        "UNASSESSABLE",
    ]
    assert out.loc[0, "rpd_pct"] == pytest.approx(200 * 10 / 210)


def test_insertion_rate_reports_each_control_kind_against_its_own_denominator():
    table = qc_controls.insertion_rate(139, {"blank": 7, "crm": 6, "field_duplicate": 7}).set_index(
        "control_kind"
    )
    # 139 primaries at one-in-20 requires 7; blanks and duplicates meet it, CRMs do not.
    assert bool(table.loc["blank", "meets_rate"]) and bool(
        table.loc["field_duplicate", "meets_rate"]
    )
    assert not bool(table.loc["crm", "meets_rate"])
    assert table.loc["crm", "required_at_one_in"] == 7
    assert table.loc["blank", "rate_pct"] == pytest.approx(7 / 139 * 100)
