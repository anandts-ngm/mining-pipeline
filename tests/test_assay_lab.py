"""The SGS certificate reader, pinned against the lab's real layout."""

from __future__ import annotations

import csv
import io
from pathlib import Path

import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import assay_lab
from tests.helpers.geochemistry import SGS_CERTIFICATE


@pytest.fixture
def certificate(tmp_path):
    path = tmp_path / "UB999999.CSV"
    # The lab exports cp1252; the reader must not assume utf-8.
    path.write_bytes(SGS_CERTIFICATE.encode("cp1252"))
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


def test_project_prefixed_sgs_certificate_name_is_discovered():
    assert assay_lab.is_sgs_certificate_path("NGM_XV-022904_SGS_Assay_UB124199.CSV")
    assert assay_lab.is_sgs_certificate_path("UB124199.csv")
    assert assay_lab.is_sgs_certificate_path(
        "20251202_Project_SGS_UB124199_Assay_Data_Final.csv.xlsx"
    )
    assert not assay_lab.is_sgs_certificate_path("20251120_Assay_Master.csv")


def test_sgs_csv_wrapped_in_an_excel_workbook_is_read(tmp_path):
    path = tmp_path / "Project_SGS_UB999999_Final.csv.xlsx"
    rows = list(csv.reader(io.StringIO(SGS_CERTIFICATE)))
    width = max(len(row) for row in rows)
    pd.DataFrame([row + [""] * (width - len(row)) for row in rows]).to_excel(
        path, index=False, header=False
    )

    certificate = assay_lab.read_sgs_certificate(path)

    assert certificate.job == "UB999999"
    assert certificate.sample_ids == ("BK26-227SS", "BK26-228SS", "BK26-229SS")
    copper = certificate.results[
        (certificate.results["sample_id"] == "BK26-227SS")
        & (certificate.results["analyte"] == "Cu")
    ].iloc[0]
    assert copper["value_ppm"] == pytest.approx(67.9)


def test_blank_spacer_rows_in_export_are_ignored(tmp_path):
    path = tmp_path / "UB999999.CSV"
    path.write_bytes(SGS_CERTIFICATE.replace("\n", "\n\n").encode("cp1252"))

    certificate = assay_lab.read_sgs_certificate(path)

    assert certificate.batch == "260617-9"
    assert certificate.sample_ids == ("BK26-227SS", "BK26-228SS", "BK26-229SS")
    assert len(certificate.analytes) == 5


def test_numbered_archive_copy_is_reconciled_by_sgs_job(tmp_path):
    stripped = tmp_path / "UB999999.CSV"
    stripped.write_bytes(
        b'"UB999999 3 42"\nReceived 17-Jun-26,\nReported 05-Jul-26,\n'
        b'"260617-9","Au"\n"BK26-227SS",0.1\n"BK26-228SS",0.2\n'
        b'"BK26-229SS",0.3\n'
    )
    complete = tmp_path / "UB999999 (1).CSV"
    complete.write_bytes(SGS_CERTIFICATE.encode("cp1252"))

    selected, findings = assay_lab.reconcile_certificate_copies([stripped, complete])

    assert selected == [complete]
    assert len(findings) == 1
    assert "UB999999" in findings[0]


def test_a_structural_rejection_is_distinguishable_from_an_unreadable_certificate(tmp_path):
    """A folder of certificates also holds working copies that carry a job number.

    ``NU26_UB125476-UB125479_MERGED.csv`` is a merge of four jobs, nominated by its filename
    alone. A caller that must fail on a certificate it cannot read still has to be able to
    pass over a file that was never a certificate, or one convenience copy discards the four
    real certificates beside it.
    """

    merged = tmp_path / "NU26_UB125476-UB125479_MERGED.csv"
    merged.write_bytes(b'"job"\r\na,b,c\r\n1,2,3\r\n4,5,6\r\n7,8,9\r\n1,2,3\r\n4,5,6\r\n7,8,9\r\n')

    with pytest.raises(assay_lab.NotAnSgsCertificate):
        assay_lab.read_sgs_certificate(merged)
    # Still an AssayLabError, so existing callers that catch the base class are unaffected.
    assert issubclass(assay_lab.NotAnSgsCertificate, assay_lab.AssayLabError)
    # And it is a candidate by name, which is why the distinction is needed at all.
    assert assay_lab.is_sgs_certificate_path(merged)


def test_harvesting_a_folder_keeps_the_certificates_and_reports_the_rest(tmp_path, certificate):
    """One convenience copy must not cost a caller the certificates filed beside it."""

    folder = tmp_path / "lab"
    folder.mkdir()
    real = folder / "UB125476.CSV"
    real.write_bytes(certificate.source.read_bytes())
    merged = folder / "NU26_UB125476-UB125479_MERGED.csv"
    merged.write_bytes(b'"job"\r\na,b,c\r\n1,2,3\r\n4,5,6\r\n7,8,9\r\n1,2,3\r\n4,5,6\r\n7,8,9\r\n')
    (folder / "notes.txt").write_text("carries no job token, never a candidate", encoding="utf-8")

    harvest = assay_lab.read_certificates_under(folder)

    assert [p.name for p in harvest.candidates] == [merged.name, real.name]
    assert [c.source.name for c in harvest.certificates] == [real.name]
    assert [p.name for p, _ in harvest.not_certificates] == [merged.name]
    assert harvest.unreadable == ()


#: The re-assay layout: copper twice under one name, screened by ICP in ppm to 10,000 and then
#: at ore grade by AAS in per cent to 40, which is how a lab reports a sample that saturates the
#: screening method. Gold is the same arrangement in ppb and ppm.
_DUPLICATE_ANALYTE_CERTIFICATE = """\
"UB118035      3              42"
Received 08-May-25,
Reported 26-May-25,
"KH-2025-02","Au","Cu","Au","Cu"
"METHOD","FAE303","IC40A","FAA303","AAS43B"
"LDETECTION","1","0.5","0.01","0.01"
"UDETECTION","10000","10000","1000","40"
"UNITS","PPB","PPM","PPM","%"
"13178",<1,37.4,"-","-"
"13183",117,7450,"-","-"
"13186",>10000,>10000,12.5,1.01
"""


def test_the_same_element_in_two_columns_keeps_each_column_its_own_units(tmp_path):
    """Copper by ICP in ppm must not be read through the per-cent units of the AAS re-assay.

    Keying the analytes by name kept only the last column of each name, so every earlier column
    was converted with the wrong factor: 7,450 ppm became 7.45 per cent, or 74,500,000 ppm, and
    the ceiling that says a concentration is impossible never fired because nothing checked it.
    """

    path = tmp_path / "UB118035.CSV"
    path.write_bytes(_DUPLICATE_ANALYTE_CERTIFICATE.encode("cp1252"))
    certificate = assay_lab.read_sgs_certificate(path)

    # Both columns survive as separate analytes, distinguished by method rather than name.
    copper = [a for a in certificate.analytes if a.name == "Cu"]
    assert {a.method for a in copper} == {"IC40A", "AAS43B"}
    assert {a.unit for a in copper} == {"PPM", "%"}

    results = certificate.results
    screened = results[(results["element"] == "Cu") & (results["method"] == "IC40A")]
    by_sample = screened.set_index("sample_id")["value_ppm"]
    assert by_sample["13178"] == pytest.approx(37.4)
    assert by_sample["13183"] == pytest.approx(7_450.0)

    # The ore-grade re-assay is the one that carries per cent, and only it.
    ore = results[(results["element"] == "Cu") & (results["method"] == "AAS43B")]
    assert ore.set_index("sample_id")["value_ppm"]["13186"] == pytest.approx(10_100.0)

    # Where the screen saturates it says so, and the re-assay carries on above it.
    saturated = screened.set_index("sample_id").loc["13186"]
    assert saturated["over_limit"] and saturated["value_ppm"] == pytest.approx(10_000.0)

    # Gold likewise: ppb on the fire assay, ppm on the AAS, never one factor for both.
    gold = results[results["element"] == "Au"].set_index(["sample_id", "method"])["value_ppm"]
    assert gold[("13183", "FAE303")] == pytest.approx(0.117)
    assert gold[("13186", "FAA303")] == pytest.approx(12.5)

    from mining_pipeline.core.geochemistry.geochem import PHYSICAL_CEILING_PPM

    assert results["value_ppm"].max() <= PHYSICAL_CEILING_PPM


#: A screen fire assay in SGS's layout (Buduunkhad's UB123243): the crushed sample's weight and
#: the share passing 2 mm, the 500 g pulp screened at 75 um (SCR32: the weight screened and
#: each fraction in grams and again in per cent under the same name), the fire assay of the
#: entire plus fraction and the undersize in duplicate (FAS30K: the fraction weights, each
#: fraction's gold, the two undersize assays and the calculated total), then ICP and the
#: ore-grade copper re-assay.
SCREEN_FIRE_CERTIFICATE = """\
"UB123243      1               520"
Received 13-Jun-26,
Reported 29-Jun-26,
"260613-3            ","WtKg","-2.00mm","Wt","+75µm","+75µm","-75µm","-75µm","Wt(Total)","Wt(+75)","Wt(-75)","Au(+75)","Au(-75)","Au-75 (1)","Au-75 (2)","Au(Calc)","Ag","Cu","Cu"
"METHOD","WGH79","SCR34","SCR32","SCR32","SCR32","SCR32","SCR32","FAS30K","FAS30K","FAS30K","FAS30K","FAS30K","FAS30K","FAS30K","FAS30K","IC40A","IC40A","AAS43B"
"LDETECTION","0.01","0.01","0.01","0.01","0.01","0.01","0.01","0.01","0.01","0.01","0.01","0.01","0.01","0.01","0.01","2","0.5","0.01"
"UDETECTION","100","100","0","0","0","0","0","0","0","0","1000","1000","1000","1000","1000","100","10000","40"
"UNITS","KG","%","G","G","%","G","%","G","G","G","PPM","PPM","PPM","PPM","PPM","PPM","PPM","%"
"BK26-170-1RC",1.57,83.28,500,32.01,6.40,467.99,93.60,500.00,32.01,468.0,0.05,0.02,0.01,0.02,0.02,17,>10000,1.13
"BK26-171-1RC",1.20,85.10,500,20.00,4.00,480.00,96.00,500.00,20.00,480.0,12.4,0.85,0.80,0.90,1.31,<2,85,-
"""


@pytest.fixture
def screen_fire(tmp_path):
    path = tmp_path / "UB123243.CSV"
    path.write_bytes(SCREEN_FIRE_CERTIFICATE.encode("cp1252"))
    return assay_lab.read_sgs_certificate(path)


def test_a_screen_fire_assay_reports_its_calculated_total_as_the_gold_result(screen_fire):
    by_name = {a.name: a for a in screen_fire.analytes}
    gold = by_name["Au"]
    assert (gold.element, gold.method, gold.label, gold.screen_fraction) == (
        "Au", "FAS30K", "Au(Calc)", "total"
    )  # fmt: skip
    assert gold.upper_detection_ppm == pytest.approx(1000.0)

    chosen = assay_lab.selected_assays(screen_fire.results)
    by_sample = chosen[chosen.element.eq("Au")].set_index("sample_id")
    assert by_sample.value_ppm.to_dict() == pytest.approx(
        {"BK26-170-1RC": 0.02, "BK26-171-1RC": 1.31}
    )
    assert set(by_sample.method) == {"FAS30K"} and set(by_sample.label) == {"Au(Calc)"}
    copper = chosen[chosen.element.eq("Cu")].set_index("sample_id")
    assert copper.loc["BK26-170-1RC", "method"] == "AAS43B"


def test_a_screen_fire_assay_keeps_its_fractions_apart_from_the_result(screen_fire):
    fractions = {a.name: a.screen_fraction for a in screen_fire.analytes if a.screen_fraction}
    assert fractions == {
        "Wt": "total",
        "+75µm (G)": "+75 um",
        "+75µm (%)": "+75 um",
        "-75µm (G)": "-75 um",
        "-75µm (%)": "-75 um",
        "Wt(Total)": "total",
        "Wt(+75)": "+75 um",
        "Wt(-75)": "-75 um",
        "Au(+75)": "+75 um",
        "Au(-75)": "-75 um",
        "Au-75 (1)": "-75 um assay 1",
        "Au-75 (2)": "-75 um assay 2",
        "Au": "total",
    }
    by_name = {a.name: a for a in screen_fire.analytes}
    # A weight is spelled like an element symbol and is none.
    assert by_name["Wt"].element is None and by_name["Wt(Total)"].element is None
    # The fractions' gold keeps its ppm; the weights and shares keep their own units.
    results = screen_fire.results.set_index(["sample_id", "analyte", "method"]).sort_index()
    assert results.loc[("BK26-171-1RC", "Au(+75)", "FAS30K"), "value_ppm"] == pytest.approx(12.4)
    assert pd.isna(results.loc[("BK26-171-1RC", "+75µm (G)", "SCR32"), "value_ppm"])
    assert results.loc[("BK26-171-1RC", "+75µm (%)", "SCR32"), "raw_value"] == "4.00"
    assert results.loc[("BK26-171-1RC", "+75µm (%)", "SCR32"), "label"] == "+75µm"
    selection = (
        assay_lab.assay_selection(screen_fire.results)
        .set_index(["sample_id", "analyte", "method"])
        .sort_index()
    )
    assert selection.loc[("BK26-171-1RC", "Au(+75)", "FAS30K"), "selection_status"] == (
        "not_primary"
    )
    # The repeated screening columns no longer contradict each other when jobs are combined.
    combined = assay_lab.combine_certificates([screen_fire])
    assert len(combined.analytes) == len(screen_fire.analytes)


def test_a_column_repeated_in_one_unit_is_refused(tmp_path):
    repeated = SCREEN_FIRE_CERTIFICATE.replace(',"%","G","%","G"', ',"G","G","%","G"', 1)
    path = tmp_path / "UB123244.CSV"
    path.write_bytes(repeated.encode("cp1252"))
    with pytest.raises(assay_lab.AssayLabError, match="cannot be told apart"):
        assay_lab.read_sgs_certificate(path)


def _copper_certificate(job: str, sample_id: str, value: float) -> assay_lab.SgsCertificate:
    analyte = assay_lab.Analyte(
        name="Cu",
        element="Cu",
        variant="Cu",
        method="IC40A",
        unit="PPM",
        lower_detection_ppm=1.0,
        upper_detection_ppm=10000.0,
    )
    results = pd.DataFrame(
        [
            {
                "sample_id": sample_id,
                "analyte": "Cu",
                "element": "Cu",
                "method": "IC40A",
                "value_ppm": value,
                "censored": False,
                "over_limit": False,
                "not_analysed": False,
            }
        ]
    )
    return assay_lab.SgsCertificate(
        source=Path(f"{job}.CSV"),
        job=job,
        batch=job,
        received=None,
        reported=None,
        analytes=(analyte,),
        results=results,
    )


def test_combine_certificates_merges_jobs_and_refuses_contradictions():
    combined = assay_lab.combine_certificates(
        [
            _copper_certificate("UB1", "BK26-001S", 10.0),
            _copper_certificate("UB2", "BK26-002S", 20.0),
        ]
    )
    assert combined.job == "UB1 + UB2"
    assert sorted(combined.results["sample_id"]) == ["BK26-001S", "BK26-002S"]
    with pytest.raises(assay_lab.AssayLabError, match="conflicting results"):
        assay_lab.combine_certificates(
            [
                _copper_certificate("UB1", "BK26-001S", 10.0),
                _copper_certificate("UB2", "BK26-001S", 99.0),
            ]
        )
