"""The SGS certificate reader, pinned against the lab's real layout."""

from __future__ import annotations

import pandas as pd
import pytest

from mining_pipeline.core import assay_lab

#: The delivered shape: job line, dates, analyte header, METHOD/LDETECTION/UDETECTION/UNITS,
#: then samples. Values censored with their limit, over-range with their ceiling, "-" not run.
_CERTIFICATE = """\
"UB999999      3              42"
Received 17-Jun-26,
Reported 05-Jul-26,
"260617-9","-75um","Au","Au(R)","Fe","Cu"
"METHOD","SCR34","FAA505","FAA505","IC40A","IC40A"
"LDETECTION","0.01","0.01","0.01","0.01","0.5"
"UDETECTION","100","1000","1000","15","10000"
"UNITS","%","PPM","PPM","%","PPM"
"BK26-227SS","-",<0.01,"-",4.51,67.9
"BK26-228SS",98.21,0.51,0.49,>15,I.S.
"BK26-229SS","-",0.02,"-",3.66,<0.5
"""


@pytest.fixture
def certificate(tmp_path):
    path = tmp_path / "UB999999.CSV"
    # The lab exports cp1252; the reader must not assume utf-8.
    path.write_bytes(_CERTIFICATE.encode("cp1252"))
    return assay_lab.read_sgs_certificate(path)


def test_identity_and_column_contract(certificate):
    assert certificate.job == "UB999999"
    assert certificate.batch == "260617-9"
    assert certificate.received == "17-Jun-26"
    assert certificate.reported == "05-Jul-26"
    assert certificate.sample_ids == ("BK26-227SS", "BK26-228SS", "BK26-229SS")

    by_name = {a.name: a for a in certificate.analytes}
    assert by_name["Au"].method == "FAA505"
    # The lab's own repeat is a distinct analyte of the same element, never collapsed away.
    assert by_name["Au(R)"].element == "Au" and by_name["Au(R)"].variant == "R"
    # Detection limits arrive normalised: Fe's 0.01 % is 100 ppm.
    assert by_name["Fe"].lower_detection_ppm == pytest.approx(100.0)
    assert by_name["Cu"].upper_detection_ppm == pytest.approx(10_000.0)
    # A preparation column is not a concentration.
    assert by_name["-75um"].element is None and not by_name["-75um"].is_concentration


def test_the_three_absence_states_stay_distinct(certificate):
    r = certificate.results.set_index(["sample_id", "analyte"])

    censored = r.loc[("BK26-227SS", "Au")]
    assert bool(censored["censored"]) and not bool(censored["not_analysed"])
    # Held at the censoring limit so a substitution convention has the limit in hand.
    assert censored["value_ppm"] == pytest.approx(0.01)

    not_run = r.loc[("BK26-227SS", "Au(R)")]
    assert bool(not_run["not_analysed"]) and not bool(not_run["censored"])
    assert pd.isna(not_run["value_ppm"])

    over = r.loc[("BK26-228SS", "Fe")]
    assert bool(over["over_limit"])
    assert over["value_ppm"] == pytest.approx(150_000.0)  # >15 % as ppm

    # A lab annotation (I.S.) is not analysed - never silently a zero.
    annotation = r.loc[("BK26-228SS", "Cu")]
    assert bool(annotation["not_analysed"]) and pd.isna(annotation["value_ppm"])


def test_percent_units_convert_and_prep_columns_carry_no_ppm(certificate):
    r = certificate.results.set_index(["sample_id", "analyte"])
    assert r.loc[("BK26-227SS", "Fe"), "value_ppm"] == pytest.approx(45_100.0)
    assert r.loc[("BK26-228SS", "Au(R)"), "value_ppm"] == pytest.approx(0.49)
    # 98.21 % passing a screen must not become 982,100 ppm of anything.
    prep = r.loc[("BK26-228SS", "-75um")]
    assert pd.isna(prep["value_ppm"]) and not bool(prep["not_analysed"])


def test_a_file_without_the_method_row_is_rejected(tmp_path):
    path = tmp_path / "other.CSV"
    path.write_bytes(b'"job"\r\na,b,c\r\n1,2,3\r\n4,5,6\r\n7,8,9\r\n1,2,3\r\n4,5,6\r\n7,8,9\r\n')
    with pytest.raises(assay_lab.AssayLabError, match="METHOD"):
        assay_lab.read_sgs_certificate(path)
