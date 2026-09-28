"""Campaign identity, population statistics and qualifiers survive the delivery boundary."""

import json
import shutil
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from pypdf import PdfReader
from typer.testing import CliRunner

from mining_pipeline.core.geochemistry.pxrf_campaign import load_spec, process_campaign
from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import (
    CampaignSpec,
    Population,
    Source,
    TableSource,
)
from mining_pipeline.phases.phase06_recon_pxrf import Phase06ReconPXRF
from mining_pipeline.products.pxrf import scene_overlays, write_delivery
from mining_pipeline.pxrf_cli import pxrf_app


def export(path, *, values=(10, 30, 0, 200, 5), ids=("A", "A", "B", "502d", "21f")):
    count = len(values)
    frame = pd.DataFrame(
        {
            "Instrument Serial Num": [801119] * count,
            "Reading #": range(1, count + 1),
            "Date": ["2026-09-01"] * count,
            "Time": ["11:00:00"] * count,
            "Units": ["PPM"] * count,
            "Sample ID": ids,
            "Cu Concentration": values,
            "Cu Error1s": [1.0] * count,
            "Easting_UTM49N": [600000.0] * count,
            "Northing_UTM49N": [5400000.0] * count,
        }
    )
    frame.to_excel(path, index=False)
    return frame


def spec_for(tmp_path, *, sources=None, **population):
    if sources is None:
        export(tmp_path / "vanta.xlsx")
        sources = (Source(id="main", path=Path("vanta.xlsx")),)
    return CampaignSpec(
        name="Test campaign",
        epsg=32649,
        input_root=tmp_path,
        elements=("Cu",),
        populations=(
            Population(
                id="area",
                name="Area",
                sources=sources,
                control_codes={"21f": "blank", "502d": "crm"},
                **population,
            ),
        ),
    )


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
    populations = []
    for area, scale in (("low", 1), ("high", 1000)):
        values = np.arange(1.0, 101.0) * scale
        values[-1] = 1000 * scale
        ids = [f"S{i}" for i in range(100)]
        values = np.r_[values, [values[0]] * 20]
        ids += ["S0"] * 20
        export(tmp_path / f"{area}.xlsx", values=values, ids=ids)
        populations.append(
            Population(id=area, name=area, sources=(Source(id="main", path=Path(f"{area}.xlsx")),))
        )
    data = process_campaign(
        CampaignSpec(
            name="Separate populations",
            epsg=32649,
            input_root=tmp_path,
            populations=tuple(populations),
            elements=("Cu",),
        )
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
    assert len(pd.read_csv(output / "pXRF_qa_readings.csv")) == 5
    rings = scene_overlays(data)[0]["rings"]
    item = next(r for r in rings if r["attributes"]["sample_id"] == "B")
    assert item["attributes"]["Cu_raw"] == "<LOD"
    assert item["attributes"]["Au_raw"] == "<LOD"
    assert item["attributes"]["Au_ppm"] is None
    json.dumps(scene_overlays(data), allow_nan=False)
    assert len(PdfReader(output / "pXRF_Report.pdf").pages) >= 3
    chemistry = json.loads((output / "pXRF_Geochemistry_Specs.json").read_text())[0]
    assert chemistry["elements"]["Cu"]["pxrf_raw"] == "Cu_raw"
    assert not Path(chemistry["path"]).is_absolute()


def test_cli_and_phase06_execute_the_same_campaign_without_qfield(tmp_path):
    spec = spec_for(tmp_path)
    path = tmp_path / "campaign.json"
    path.write_text(spec.model_dump_json(), encoding="utf8")
    result = CliRunner().invoke(
        pxrf_app, ["process", "--spec", str(path), "--output", str(tmp_path / "cli")]
    )
    assert result.exit_code == 0, result.output
    config = SimpleNamespace(
        paths=SimpleNamespace(phase06_pxrf_campaign=path, phase06_pxrf_input_root=tmp_path),
        _resolve=lambda value: value,
        target_epsg=32649,
        phase06_capture_root=None,
        phase06_pxrf_roots=(),
        data_prefix="TEST",
        register_prefix="TEST",
        project=SimpleNamespace(name="Test", project_code="TEST", license_code="TEST"),
        crs=SimpleNamespace(target_authority="EPSG:32649"),
    )
    root = tmp_path / "phase06"
    ctx = SimpleNamespace(config=config, dry_run=False, phase_dir=lambda _: root, run_id="test")
    phase = Phase06ReconPXRF()
    phase.run(cast(Any, ctx))
    direct = pd.read_csv(tmp_path / "cli/pXRF_samples.csv")
    routed = pd.read_csv(root / "03_pXRF_VantaM_Primary/pXRF_samples.csv")
    pd.testing.assert_frame_equal(direct, routed)
    assert phase._control_counts["blank"] == 1
    from docx import Document

    report = Document(root / "07_Recon_Report/TEST_Recon_Mapping_Report_v01.docx")
    assert "No usable background threshold" in " ".join(p.text for p in report.paragraphs)


def test_relative_input_root_resolves_from_campaign_location(tmp_path):
    spec = spec_for(tmp_path)
    payload = spec.model_dump(mode="json")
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
    assert data.blanks.verdict.tolist() == ["ABOVE_CERTIFIED"]


def test_qgis_sample_colours_cover_extreme_detected_values(tmp_path):
    export(tmp_path / "samples.xlsx", values=(1.0, 20.0, 1000.0), ids=("A", "B", "C"))
    data = process_campaign(
        spec_for(tmp_path, sources=(Source(id="samples", path=Path("samples.xlsx")),))
    )
    output = tmp_path / "products"
    write_delivery(data, output)
    with sqlite3.connect(output / "pXRF_Field_Screening.gpkg") as database:
        qml = database.execute(
            "select styleQML from layer_styles where f_table_name = 'area_sample'"
        ).fetchone()[0]
    ranges = ET.fromstring(qml).findall(".//range")
    assert float(ranges[0].attrib["lower"]) <= 1
    assert float(ranges[-1].attrib["upper"]) >= 1000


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
