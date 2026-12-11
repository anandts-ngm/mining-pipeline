"""Campaign identity, population statistics and qualifiers survive the delivery boundary."""

import json
import shutil
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from typer.testing import CliRunner

from mining_pipeline.cli import app
from mining_pipeline.core.geochemistry.pxrf_campaign import load_spec, process_campaign
from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import (
    CampaignSpec,
    Population,
    Source,
    TableSource,
)
from mining_pipeline.core.geochemistry.pxrf_campaign.workflow import STAND_IN_LIMIT
from mining_pipeline.products.pxrf import write_delivery
from tests.helpers.pxrf_campaign import export, spec_for


def test_sample_means_exclude_controls_and_nondetect_values(tmp_path):
    data = process_campaign(spec_for(tmp_path))
    samples = data.samples.set_index("sample_id")
    assert samples.index.tolist() == ["A", "B"]
    assert samples.loc["A", "Cu_ppm"] == 20
    assert samples.loc["A", "readings"] == 2
    assert pd.isna(samples.loc["B", "Cu_ppm"])
    assert samples.loc["B", "Cu_raw"] == "<LOD"
    assert samples.loc["B", "Cu_detection_limit_ppm"] == 3
    assert dict(zip(data.controls.control_kind, data.controls.readings, strict=True)) == {
        "blank": 1,
        "crm": 1,
        "unknown": 3,
    }


def test_reexports_deduplicate_but_independent_equal_readings_do_not(tmp_path):
    frame = export(tmp_path / "main.xlsx")
    frame.to_excel(tmp_path / "repeat.xlsx", index=False)
    sources = tuple(Source(id=name, path=Path(f"{name}.xlsx")) for name in ("main", "repeat"))
    spec = spec_for(tmp_path, sources=sources)
    assert len(process_campaign(spec).readings) == 5
    frame["Date"] = "2026-09-02"
    frame.to_excel(tmp_path / "repeat.xlsx", index=False)
    assert len(process_campaign(spec).readings) == 10
    frame["Date"] = "2026-09-01"
    frame.loc[0, "Cu Concentration"] = 11
    frame.to_excel(tmp_path / "repeat.xlsx", index=False)
    with pytest.raises(ValueError, match="conflicting re-export"):
        process_campaign(spec)


def test_subset_must_match_full_values_not_just_reading_numbers(tmp_path):
    frame = export(tmp_path / "main.xlsx")
    frame.iloc[:2].to_excel(tmp_path / "part.xlsx", index=False)
    sources = (
        Source(id="main", path=Path("main.xlsx")),
        Source(id="part", path=Path("part.xlsx"), role="subset"),
    )
    spec = spec_for(tmp_path, sources=sources)
    assert len(process_campaign(spec).readings) == 5
    frame.loc[0, "Cu Error1s"] = 8
    frame.iloc[:2].to_excel(tmp_path / "part.xlsx", index=False)
    with pytest.raises(ValueError, match="subset values differ"):
        process_campaign(spec)


def test_population_fences_use_samples_not_repeated_readings_or_other_instruments(tmp_path):
    from mining_pipeline.engine.workflows.assay_process import laboratory_results
    from tests.helpers.laboratory import laboratory_run, results

    populations, laboratory = [], []
    for area, scale in (("low", 1), ("high", 1000)):
        values = np.arange(1.0, 101.0) * scale
        values[-1] = 1000 * scale
        ids = [f"S{i}" for i in range(100)]
        # The laboratory agrees with every sample, so the gate lets copper be fenced.
        laboratory.append(results(f"lab_{area}", {"Cu": dict(zip(ids, values, strict=True))}))
        values = np.r_[values, [values[0]] * 20]
        ids += ["S0"] * 20
        export(tmp_path / f"{area}.xlsx", values=values, ids=ids)
        populations.append(
            Population(
                id=area,
                name=area,
                sources=(Source(id="main", path=Path(f"{area}.xlsx")),),
                laboratory_populations=(f"lab_{area}",),
            )
        )
    assay_run = laboratory_run(tmp_path / "assay_run", pd.concat(laboratory))
    data = process_campaign(
        CampaignSpec(
            name="Separate populations",
            epsg=32649,
            input_root=tmp_path,
            populations=tuple(populations),
            elements=("Cu",),
        ),
        laboratory_results(assay_run),
    )
    assert data.thresholds.samples.tolist() == [100, 100]
    low, high = data.thresholds.threshold_ppm
    assert high / low == pytest.approx(1000)


def test_crosswalk_assigns_duplicate_parent_for_rpd(tmp_path):
    frame = export(tmp_path / "main.xlsx", values=(100, 120), ids=("instrument1", "duplicate1"))
    frame["matched"] = ["sample_A", "sample_A"]
    frame["status"] = ["MATCHED", "DUPLICATE_PARENT"]
    frame.to_excel(tmp_path / "main.xlsx", index=False)
    spec = spec_for(
        tmp_path,
        sources=(
            Source(
                id="main",
                path=Path("main.xlsx"),
                crosswalk_column="matched",
                crosswalk_status_column="status",
            ),
        ),
    )
    data = process_campaign(spec)
    assert data.samples.sample_id.tolist() == ["sample_A"]
    assert data.duplicates.rpd_pct.iloc[0] == pytest.approx(200 * 20 / 220)
    assert data.duplicates.verdict.iloc[0] == "GOOD"


def test_conflicting_sample_positions_fail_instead_of_averaging_locations(tmp_path):
    spec = spec_for(tmp_path)
    frame = pd.read_excel(tmp_path / "vanta.xlsx")
    frame.loc[1, "Easting_UTM49N"] = 600100.0
    frame.to_excel(tmp_path / "vanta.xlsx", index=False)
    with pytest.raises(ValueError, match="conflicting repeat positions"):
        process_campaign(spec)


def test_products_keep_nondetects_and_all_qa_rows(tmp_path):
    spec = spec_for(tmp_path).model_copy(update={"elements": ("Cu", "Au")})
    source = pd.read_excel(tmp_path / "vanta.xlsx")
    source["Au Concentration"], source["Au Error1s"] = 0, 2
    source.to_excel(tmp_path / "vanta.xlsx", index=False)
    data = process_campaign(spec)
    output = tmp_path / "products"
    result = write_delivery(data, output)
    assert result["samples"] == 2
    frame = gpd.read_file(output / "pXRF_Field_Screening.gpkg", layer="area_sample").set_index(
        "sample_id"
    )
    assert frame.loc["B", "Cu_raw"] == "<LOD"
    assert pd.isna(frame.loc["B", "Cu_ppm"])
    assert frame.loc["B", "Au_raw"] == "<LOD"
    assert pd.isna(frame.loc["B", "Au_ppm"])
    assert len(pd.read_csv(output / "pXRF_qa_readings.csv")) == 5
    assert not (output / "pXRF_Report.pdf").exists()
    chemistry = json.loads((output / "pXRF_Geochemistry_Specs.json").read_text())[0]
    assert chemistry["elements"]["Cu"]["pxrf_raw"] == "Cu_raw"
    assert not Path(chemistry["path"]).is_absolute()


def test_the_register_keeps_a_table_longer_than_a_sheet_holds(tmp_path, monkeypatch):
    """A table longer than an Excel sheet holds continues on the register's next sheets rather
    than being left out of it, as it was once the CSV beside it held it alone."""

    import openpyxl

    from mining_pipeline.products import workbooks

    monkeypatch.setattr(workbooks, "EXCEL_SHEET_ROWS", 3)
    output = tmp_path / "products"
    write_delivery(process_campaign(spec_for(tmp_path)), output)
    book = openpyxl.load_workbook(output / "pXRF_Field_Screening_Register.xlsx")
    readings = pd.read_csv(output / "pXRF_readings.csv")
    sheets = [name for name in book.sheetnames if name.startswith("readings (")]
    assert len(readings) > 2 and len(sheets) == -(-len(readings) // 2)
    rows = [row for name in sheets for row in list(book[name].iter_rows(values_only=True))[1:]]
    assert len(rows) == len(readings)
    assert [row[0] for row in rows] == [
        None if pd.isna(value) else value for value in readings.iloc[:, 0]
    ]


def test_cli_runs_the_campaign_through_its_operation(tmp_path, project):
    spec = spec_for(tmp_path)
    path = tmp_path / "campaign.json"
    document = json.loads(spec.model_dump_json(exclude_defaults=True))
    # The run is compared with a direct one of its declared elements alone.
    document["take_all_elements"] = False
    document["standard_exceptions"] = {"take_all_elements": "the declared elements, as compared"}
    path.write_text(json.dumps(document), encoding="utf8")
    config, _register, work = project
    config_path = work / "config/areas/buduunkhad.json"
    document = json.loads(config_path.read_text(encoding="utf8"))
    document["crs"]["target_epsg"] = 32649
    document["crs"]["target_name"] = "WGS 84 / UTM Zone 49N"
    config_path.write_text(json.dumps(document), encoding="utf8")
    invocation = tmp_path / "operation.json"
    invocation.write_text(json.dumps({"source_spec": str(path)}), encoding="utf8")
    result = CliRunner().invoke(
        app,
        [
            "run",
            "--config",
            str(config_path),
            "--workflow",
            "pxrf.process",
            "--spec",
            str(invocation),
            "--run-id",
            "pxrf-test",
        ],
    )
    cli_directory = config.runs_root / "pxrf-test/phases/06/scientific"

    assert result.exit_code == 0, result.output
    direct = pd.read_csv(cli_directory / "pXRF_samples.csv")
    expected = write_delivery(process_campaign(spec), tmp_path / "direct")
    assert expected
    pd.testing.assert_frame_equal(direct, pd.read_csv(tmp_path / "direct" / "pXRF_samples.csv"))
    assert not list(cli_directory.rglob("*.docx"))


def test_relative_input_root_resolves_from_campaign_location(tmp_path):
    spec = spec_for(tmp_path)
    payload = spec.model_dump(mode="json", exclude_defaults=True)
    payload["input_root"] = ".."
    config = tmp_path / "config/campaign.json"
    config.parent.mkdir()
    config.write_text(json.dumps(payload), encoding="utf8")
    assert load_spec(config).input_root == tmp_path


def test_configured_qa_source_and_certificates_are_used(tmp_path):
    export(tmp_path / "main.xlsx", values=(10, 30), ids=("A", "B"))
    export(tmp_path / "qa.xlsx")
    pd.DataFrame(
        [
            {
                "code": "502d",
                "element": "Cu",
                "unit": "ppm",
                "value": 200,
                "bounded": False,
                "low": 180,
                "high": 220,
            },
            {"code": "21f", "element": "Cu", "unit": "ppm", "value": 3, "bounded": True},
        ]
    ).to_csv(tmp_path / "cert.csv", index=False)
    spec = spec_for(
        tmp_path,
        sources=(
            Source(id="main", path=Path("main.xlsx")),
            Source(id="qa", path=Path("qa.xlsx"), role="qa"),
        ),
    )
    spec = spec.model_copy(update={"certificates": TableSource(path=Path("cert.csv"))})
    data = process_campaign(spec)
    assert len(data.readings) == 2
    assert len(data.populations[0].qa.readings) == 5
    assert data.crm.verdict.tolist() == ["PASS"]
    # The blank's 5 ppm copper lies above its certified 3 ppm but within three times its 3 ppm
    # limit, the instrument's three standard errors.
    (blank,) = data.blanks.to_dict("records")
    assert blank["verdict"] == "PASS"
    assert blank["contamination_ceiling_ppm"] == pytest.approx(9.0)
    assert blank["detection_limit_basis"] == "recorded"


def test_a_pxrf_reference_reading_is_held_to_twenty_per_cent_even_inside_its_certificate_window(
    tmp_path,
):
    """A field instrument is held to Method 6200's ±20 %, not to the laboratories' 2SD window
    the certificate prints: 200 ppm against a certified 160 ppm (window 150-170) is 25 % high,
    and 180 ppm 12.5 % high, beyond the window yet within the method's limit."""

    export(tmp_path / "main.xlsx", values=(10, 30), ids=("A", "B"))
    pd.DataFrame(
        [{"code": "502d", "element": "Cu", "unit": "ppm", "value": 160, "bounded": False,
          "low": 150, "high": 170}]
    ).to_csv(tmp_path / "cert.csv", index=False)  # fmt: skip
    verdicts = {}
    for reading in (200, 180):
        export(tmp_path / "qa.xlsx", values=(reading,), ids=("502d",))
        spec = spec_for(
            tmp_path,
            sources=(
                Source(id="main", path=Path("main.xlsx")),
                Source(id="qa", path=Path("qa.xlsx"), role="qa"),
            ),
        ).model_copy(update={"certificates": TableSource(path=Path("cert.csv"))})
        (row,) = process_campaign(spec).crm.to_dict("records")
        verdicts[reading] = row["verdict"]
        assert "Method 6200" in row["criterion"] and "2SD" not in row["criterion"]
    assert verdicts == {200: "FAIL", 180: "PASS"}


def test_a_pxrf_blank_fails_above_three_times_the_limit_and_passes_below_detection(tmp_path):
    export(tmp_path / "main.xlsx", values=(10, 30), ids=("A", "B"))
    # Without the instrument's error no limit is recorded, so the smallest copper the samples
    # show, 10 ppm, stands in for it.
    qa = export(tmp_path / "qa.xlsx", values=(31, 0), ids=("21f", "21f"))
    qa.assign(**{"Cu Error1s": np.nan}).to_excel(tmp_path / "qa.xlsx", index=False)
    pd.DataFrame(
        [{"code": "21f", "element": "Cu", "unit": "ppm", "value": 3, "bounded": True}]
    ).to_csv(tmp_path / "cert.csv", index=False)
    spec = spec_for(
        tmp_path,
        sources=(
            Source(id="main", path=Path("main.xlsx")),
            Source(id="qa", path=Path("qa.xlsx"), role="qa"),
        ),
    ).model_copy(update={"certificates": TableSource(path=Path("cert.csv"))})
    blanks = process_campaign(spec).blanks
    # One row a reading: 31 ppm lies above three times the 10 ppm stand-in limit, and the
    # reading below detection lies under any multiple of the limit.
    assert len(blanks) == 2
    assert sorted(blanks.verdict) == ["FAIL", "PASS"]
    assert set(blanks.detection_limit_basis) == {STAND_IN_LIMIT}
    assert blanks.contamination_ceiling_ppm.max() == pytest.approx(30.0)


def test_a_reference_reading_whose_certificate_states_no_sd_is_held_to_twenty_per_cent(tmp_path):
    """The 502d reading of 200 ppm is 25 % above a certified 160 ppm: within the laboratory's
    30 % window, beyond the 20 % a field pXRF calibration check allows (Method 6200)."""

    spec = spec_for(tmp_path).model_copy(
        update={"certificates": TableSource(path=Path("cert.csv"))}
    )
    verdicts = {}
    for certified in (160.0, 170.0):
        pd.DataFrame([{"code": "502d", "element": "Cu", "unit": "ppm", "value": certified}]).to_csv(
            tmp_path / "cert.csv", index=False
        )
        (row,) = process_campaign(spec).crm.to_dict("records")
        verdicts[certified] = row["verdict"]
        assert "±20%" in row["criterion"]
    assert verdicts == {160.0: "FAIL", 170.0: "PASS"}


def _censored_population(share: float, *, limit_recorded: bool):
    """400 samples of a lognormal background with three high ones, read below a detection limit
    at the given share: as a pXRF sample table and as the laboratory results of the same
    samples. Without a recorded limit the pXRF table says only ``<LOD``, and the laboratory
    table states the limit the pXRF rule assumes, the smallest detected value."""

    rng = np.random.default_rng(5)
    true = np.r_[rng.lognormal(np.log(40.0), 0.5, 400), 900.0, 1200.0, 2500.0]
    limit = float(np.quantile(true, share))
    below = true < limit
    stated = limit if limit_recorded else float(true[~below].min())
    samples = pd.DataFrame(
        {
            "sample_id": [f"S{n}" for n in range(len(true))],
            "Cu_ppm": np.where(below, np.nan, true),
            "Cu_raw": np.where(below, "<LOD", "value"),
            "Cu_detection_limit_ppm": np.where(below & limit_recorded, limit, np.nan),
        }
    )
    laboratory = pd.DataFrame(
        {
            "element": "Cu",
            "method": "IC40A",
            "value_ppm": np.where(below, np.nan, true),
            "censored": below,
            "detection_limit_ppm": np.where(below, stated, np.nan),
            "over_limit": False,
        }
    )
    return true, samples, laboratory


@pytest.mark.parametrize("limit_recorded", [True, False])
def test_a_pxrf_fence_counts_its_samples_below_detection_as_a_laboratory_fence_does(
    limit_recorded,
):
    """A fence drawn from the detections alone sits low, because the lowest part of the
    background is missing from its quartiles. The pXRF fence counts the samples below detection
    under their limits, or under the smallest detected value where no limit was recorded, by
    the rule the laboratory populations are fenced by, and refuses a fence where its lower
    quartile lies below detection."""

    from mining_pipeline.core.geochemistry import geochem
    from mining_pipeline.core.geochemistry.assay_populations import element_fences
    from mining_pipeline.core.geochemistry.pxrf_campaign.workflow import (
        sample_values,
        screen_samples,
    )

    true, samples, laboratory = _censored_population(0.2, limit_recorded=limit_recorded)
    (pxrf,) = screen_samples(samples, ("Cu",), "soil").to_dict("records")
    (lab,) = element_fences(laboratory).to_dict("records")
    assert pxrf["threshold_ppm"] == pytest.approx(lab["threshold_ppm"])
    assert (pxrf["detections"], pxrf["below_detection"]) == (322, 81)
    assert pxrf["limits_assumed"] == (0 if limit_recorded else 81)
    whole, _ = geochem.background_fence(true)
    detections_alone, _ = geochem.background_fence(true[true >= np.quantile(true, 0.2)])
    assert whole is not None and detections_alone is not None
    assert pxrf["threshold_ppm"] == pytest.approx(whole, rel=0.03)
    assert detections_alone < 0.95 * whole
    # The three high samples and the two highest of the background lie above the fence.
    assert pxrf["anomalies"] == int((true > pxrf["threshold_ppm"]).sum()) == 5
    assert samples.Cu_anomalous.sum() == 5
    assert samples.Cu_anomalous[samples.Cu_ppm.isna()].isna().all()
    # The long table the package and the scoring read keeps the unjudged samples unjudged.
    long = sample_values(samples.assign(population="soil", easting=0.0, northing=0.0))
    assert long.anomalous.isna().sum() == samples.Cu_anomalous.isna().sum() == 81
    assert long.anomalous.eq(True).sum() == 5
    for share in (0.25, 0.5, 0.75):
        _, samples, laboratory = _censored_population(share, limit_recorded=limit_recorded)
        (pxrf,) = screen_samples(samples, ("Cu",), "soil").to_dict("records")
        (lab,) = element_fences(laboratory).to_dict("records")
        assert not pxrf["screenable"] and pd.isna(lab["threshold_ppm"])
        assert pxrf["reason"] == lab["reason"]
        assert "below detection limits" in pxrf["reason"]
        assert samples.Cu_anomalous.isna().all()


def test_qgis_sample_colours_cover_extreme_detected_values(tmp_path):
    from mining_pipeline.core.geochemistry.pxrf_accuracy import GateRule
    from mining_pipeline.engine.workflows.assay_process import laboratory_results
    from tests.helpers.laboratory import laboratory_run, results

    values = (1.0, 20.0, 1000.0)
    export(tmp_path / "samples.xlsx", values=values, ids=("A", "B", "C"))
    lab = laboratory_run(
        tmp_path / "assay_run", results("lab", {"Cu": dict(zip("ABC", values, strict=True))})
    )
    # Three pairs judge the copper under this rule, so the gate passes it.
    rule = GateRule(minimum_pairs=3, minimum_r=0.7, log_transform_span=10.0, basis="test")
    sources = (Source(id="samples", path=Path("samples.xlsx")),)

    def sample_style(laboratory, folder: str, **population) -> str:
        data = process_campaign(
            spec_for(tmp_path, sources=sources, **population), laboratory, rule=rule
        )
        write_delivery(data, tmp_path / folder)
        with sqlite3.connect(tmp_path / folder / "pXRF_Field_Screening.gpkg") as database:
            return database.execute(
                "select styleQML from layer_styles where f_table_name = 'area_sample'"
            ).fetchone()[0]

    qml = sample_style(laboratory_results(lab), "products", laboratory_populations=("lab",))
    ranges = ET.fromstring(qml).findall(".//range")
    assert float(ranges[0].attrib["lower"]) <= 1
    assert float(ranges[-1].attrib["upper"]) >= 1000
    # An element the gate holds out colours nothing: the samples keep one symbol.
    assert not ET.fromstring(sample_style(None, "unjudged")).findall(".//range")


def test_native_scale_is_checked_against_configured_reference(tmp_path):
    pd.DataFrame(
        {
            "File #": [1, 2],
            "Дээжийн ID": ["A", "B"],
            "Easting": [600000, 600100],
            "Northing": [5400000, 5400000],
            "Cu": [0.001, 0.003],
        }
    ).to_excel(tmp_path / "native.xlsx", sheet_name="readings", index=False)
    reference = pd.DataFrame({"sample_id": ["A", "B"], "Cu_ppm": [10.0, 30.0]})
    reference.to_csv(tmp_path / "reference.csv", index=False)
    spec = spec_for(
        tmp_path,
        sources=(
            Source(
                id="native",
                path=Path("native.xlsx"),
                sheet="readings",
                native_unit="%",
                unit_basis="Supplied field register",
            ),
        ),
        reference_samples=TableSource(
            path=Path("reference.csv"), columns={"sample_id": "sample_id", "Cu_ppm": "Cu_ppm"}
        ),
    )
    assert process_campaign(spec).samples.Cu_ppm.tolist() == [10, 30]
    shutil.copyfile(tmp_path / "native.xlsx", tmp_path / "same_export.xlsx")
    population = spec.populations[0]
    repeated = population.sources[0].model_copy(
        update={"id": "copy", "path": Path("same_export.xlsx")}
    )
    population = population.model_copy(update={"sources": (*population.sources, repeated)})
    duplicated = spec.model_copy(update={"populations": (population,)})
    assert len(process_campaign(duplicated).readings) == 2
    reference.loc[0, "Cu_ppm"] = 100
    reference.to_csv(tmp_path / "reference.csv", index=False)
    with pytest.raises(ValueError, match="reference concentrations disagree"):
        process_campaign(spec)
