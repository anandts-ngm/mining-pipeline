"""A campaign delivered only as GSM-19W walking-magnetometer files must process end to end.

Darkhan Suujiin Khudag's 2025-11 ground survey (Altain Khar Azarga) is the first campaign with no
airborne acquisition at all: 145 GEM rover files from two firmware generations, 30 GSM-19T base
files (one with its banner line lost), a handful of corrupted serial-transfer rows, and a
contractor processed-TMI table beside them. These tests build a small synthetic copy of that
layout, including both header variants and the corrupted rows.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
import rasterio

from mining_pipeline.core.magnetics import base_readers, corrections
from mining_pipeline.core.magnetics.acquisition import discover_campaign
from mining_pipeline.core.magnetics.base_readers import has_gsm19w_header
from mining_pipeline.core.magnetics.contracts import (
    CampaignSettings,
    CampaignStage,
    CampaignStatus,
    MagneticCampaignError,
)
from mining_pipeline.core.magnetics.ground import (
    _parse_gsm_walking_file,
    is_gsm_walking_survey,
    utm_zone_epsg,
)
from mining_pipeline.engine.workflows.magnetics import process_campaign
from tests.helpers.magnetics import GSM19W_V7_HEADER, GSM19W_V9_HEADER, GSM_MALFORMED_ROWS

EPSG = 32647
BASE_FIELD = 58_400.0
DAY = datetime(2025, 11, 2, tzinfo=UTC)


def _hhmmss(moment: datetime) -> str:
    return moment.strftime("%H%M%S") + ".0"


def _anomaly(easting: float, northing: float) -> float:
    # A compact 120 nT body (about 60 m half-width) centred on the middle line, so the survey
    # keeps a quiet background around it as a real target would.
    return 120.0 * math.exp(-((easting - 560_100.0) ** 2 + (northing - 4_945_500.0) ** 2) / 8_000.0)


def _write_walking_file(
    path: Path,
    *,
    easting: float,
    start: datetime,
    northbound: bool,
    firmware: str = "v7",
    zone: str = "47T",
    step_m: float = 1.4,
    malformed: tuple[str, ...] = (),
) -> datetime:
    """Write one GSM-19W rover file for a 1 km north-south line and return its end time."""

    northings = np.arange(4_945_000.0, 4_946_000.0 + step_m, step_m)
    if not northbound:
        northings = northings[::-1]
    rows = []
    moment = start
    for index, northing in enumerate(northings):
        field = BASE_FIELD + _anomaly(easting, float(northing)) + 0.05 * math.sin(index / 3.0)
        if firmware == "v7":
            rows.append(
                f"{easting:010.2f}  {northing:010.2f}  {1765:06d}  {field:.2f} 99  000000.00 10 S "
                f"{_hhmmss(moment)}  0  0"
            )
        else:
            rows.append(
                f"{easting:.2f} {northing:.2f}  {1765:4d}  {field:.2f} 99  000000.00 09 W "
                f"{_hhmmss(moment)}  528  0"
            )
        moment += timedelta(seconds=1)
        if index == 200:
            rows.extend(malformed)
    path.parent.mkdir(parents=True, exist_ok=True)
    header = GSM19W_V7_HEADER if firmware == "v7" else GSM19W_V9_HEADER.format(zone=zone)
    path.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
    return moment


def _write_base_file(path: Path, *, start: datetime, end: datetime, truncated: bool) -> None:
    rows = []
    moment = start
    while moment <= end:
        drift = 4.0 * math.sin((moment - start).total_seconds() / 900.0)
        rows.append(f"{_hhmmss(moment)}  {BASE_FIELD + drift:.2f} 99 ")
        moment += timedelta(seconds=5)
    if truncated:
        # The first bytes of DSH_BaseStation_20251110_b.txt were lost in the field: no banner,
        # and the /ID prefix is gone from the dated line.
        header = " file 15survey.b   02 XI 25\n/datum  58545.00\n"
    else:
        header = (
            "Gem Systems GSM-19T 1104708 BL45 10 III 2023 Canada\n\n"
            "/Gem Systems GSM-19T 1104708 v7.0 4 X 2023 M t-e2.v7 \n"
            "/ID 1 file 01survey.b   02 XI 25\n"
            "/datum  58545.00\n"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        header + "/50Hz AC filter\n/12.5V\n/tune initialize Y auto-tune Y 057.5uT\n/115200bps\n"
        "/BL45 10 III 2023\n/time nT sq \n" + "\n".join(rows) + "\n",
        encoding="utf-8",
    )


def _write_processed_tmi(path: Path, *, rows: int = 50) -> None:
    lines = ["Line,elevation,Lat,Long,TMI_diurnal_corrected,TMI_IGRF_removed,TMI_raw,X,Y"]
    for index in range(rows):
        x = 560_000.0 + 10.0 * (index % 10)
        y = 4_945_000.0 + 10.0 * (index // 10)
        lines.append(
            f"L{x:.0f},1831,44.744,99.718,{BASE_FIELD + 1.5:.3f},{300.0 + index:.3f},"
            f"{BASE_FIELD:.2f},{x:.2f},{y:.2f}"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def ground_only_root(tmp_path: Path) -> Path:
    root = tmp_path / "Report data"
    raw = root / "01_RAW DATA"
    moment = DAY.replace(hour=1)
    ends = []
    for index, easting in enumerate((560_000.0, 560_100.0, 560_200.0), start=1):
        end = _write_walking_file(
            raw / "01_DSH_Raw_Magnetic_Data" / f"DSH_Mag_Raw_20251102_w_id{index}_1.txt",
            easting=easting,
            start=moment,
            northbound=index % 2 == 1,
            firmware="v9" if index == 2 else "v7",
            malformed=GSM_MALFORMED_ROWS if index == 1 else (),
        )
        ends.append(end)
        moment = end + timedelta(seconds=90)
    _write_base_file(
        raw / "02_DSH_Base_Station_Data" / "DSH_BaseStation_20251102_b.txt",
        start=DAY.replace(hour=0, minute=50),
        end=max(ends) + timedelta(minutes=5),
        truncated=True,
    )
    _write_processed_tmi(
        root / "02_PROCESSED DATA" / "CSV file" / "Darkhansuuj_Magnetic_Processed_Data.csv"
    )
    _write_processed_tmi(
        root / "02_PROCESSED DATA" / "CSV file" / "Darkhansuuj_Magnetic_Repeatline_Data.csv"
    )
    (root / "04_REPORTS").mkdir()
    (root / "04_REPORTS" / "DSH_Magnetic_Survey_Report.pdf").write_bytes(b"%PDF-1.4 report")
    return root


@pytest.fixture
def boundary():
    import geopandas as gpd
    from shapely.geometry import box

    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["XV-022954"]},
        geometry=[box(559_800.0, 4_944_800.0, 560_400.0, 4_946_200.0)],
        crs=f"EPSG:{EPSG}",
    )


def test_both_firmware_headers_and_a_truncated_base_are_recognised(ground_only_root):
    raw = ground_only_root / "01_RAW DATA"
    v7 = raw / "01_DSH_Raw_Magnetic_Data" / "DSH_Mag_Raw_20251102_w_id1_1.txt"
    v9 = raw / "01_DSH_Raw_Magnetic_Data" / "DSH_Mag_Raw_20251102_w_id2_1.txt"
    base = raw / "02_DSH_Base_Station_Data" / "DSH_BaseStation_20251102_b.txt"

    assert is_gsm_walking_survey(v7) and is_gsm_walking_survey(v9)
    assert not is_gsm_walking_survey(base)
    assert has_gsm19w_header(base) and not has_gsm19w_header(v9)

    frame = _parse_gsm_walking_file(v9)
    assert frame["declared_utm_zone"].eq("47T").all()
    assert frame["satellite_count"].eq(9).all()
    assert frame["timestamp_utc"].iloc[0].date().isoformat() == "2025-11-02"
    assert frame.attrs["malformed_rows"] == 0

    corrupted = _parse_gsm_walking_file(v7)
    assert corrupted["declared_utm_zone"].eq("").all()
    assert corrupted.attrs["malformed_rows"] == len(GSM_MALFORMED_ROWS)
    assert corrupted["timestamp_utc"].is_monotonic_increasing

    parsed_base = corrections.parse_base_files((base,))
    assert len(parsed_base) > 100
    assert parsed_base["timestamp_utc"].dt.date.astype(str).eq("2025-11-02").all()

    assert base_readers.gsm_header_date("/ID 1 file 01survey.wm  02 XI 25") == DAY
    assert base_readers.gsm_header_date(" file 15survey.b   10 XI 25") == DAY.replace(day=10)
    # Nergui Undur's 2026-09-02 base file: padded survey name, no /ID prefix.
    assert base_readers.gsm_header_date(" file 08      .b   02 IX 26") == datetime(
        2026, 9, 2, tzinfo=UTC
    )
    assert (
        base_readers.gsm_header_date("004       .b   0019898 30 VIII 2026 024048.0 000002BC")
        is None
    )
    assert base_readers.gsm_header_date("/datum  58545.00") is None
    assert (utm_zone_epsg("47T"), utm_zone_epsg("48T"), utm_zone_epsg("33H")) == (
        32647,
        32648,
        32733,
    )


def test_discovery_accepts_ground_only_root_and_ignores_delivered_tmi(ground_only_root):
    inputs = discover_campaign(ground_only_root)

    assert inputs.survey == ()
    assert [path.name for path in inputs.ground_survey] == [
        "DSH_Mag_Raw_20251102_w_id1_1.txt",
        "DSH_Mag_Raw_20251102_w_id2_1.txt",
        "DSH_Mag_Raw_20251102_w_id3_1.txt",
    ]
    assert [path.name for path in inputs.base] == ["DSH_BaseStation_20251102_b.txt"]
    assert [path.name for path in inputs.reports] == ["DSH_Magnetic_Survey_Report.pdf"]
    assert {path.name for path in inputs.ignored} == {
        "Darkhansuuj_Magnetic_Processed_Data.csv",
        "Darkhansuuj_Magnetic_Repeatline_Data.csv",
    }


def test_discovery_still_rejects_a_root_with_no_survey_at_all(tmp_path):
    (tmp_path / "notes.docx").write_bytes(b"x")
    with pytest.raises(MagneticCampaignError, match="ground walking survey"):
        discover_campaign(tmp_path)


def test_ground_only_campaign_runs_end_to_end_as_non_scoring(ground_only_root, boundary, tmp_path):
    import geopandas as gpd

    result = process_campaign(
        source_root=ground_only_root / "01_RAW DATA",
        output_dir=tmp_path / "deliverables",
        cache_root=tmp_path / "cache",
        project_name="Darhan Suujiin Hudag",
        data_prefix="XV022954_Test",
        target_epsg=EPSG,
        boundary=boundary,
        dem_path=None,
        run_id="ground-only",
        settings=CampaignSettings(
            target_epsg=EPSG,
            inversion_mode="off",
            inversion_sensitivity_directory=tmp_path / "sensitivity",
        ),
    )

    assert result.status is CampaignStatus.PROVISIONAL_NON_SCORING
    assert result.stage is CampaignStage.BASE_CORRECTED
    assert result.production_line_count == 3
    assert result.ground_line_count == 3
    assert result.observation_count_10hz == result.ground_observation_count > 1_500
    assert result.metrics["campaign_kind"] == "ground_gsm19w_only"
    assert result.metrics["airborne_source_files"] == 0
    assert result.metrics["base_coverage_fraction"] == 1.0
    assert result.rasters and all("Ground_Magnetic" in path.name for path in result.rasters)
    assert all(path.is_file() and path.stat().st_size for path in result.outputs)
    assert any("Ground-only campaign" in gap for gap in result.gaps)
    assert any("2 malformed GSM-19W row(s)" in gap for gap in result.gaps)
    # Every walked grid gets its map sheet, named for its walking block.
    sheets = [path for path in result.outputs if path.suffix == ".png"]
    assert len(sheets) == len(result.rasters) == result.metrics["map_sheets"]
    assert all(path.name.startswith("GROUND-B01_") for path in sheets)

    lines = gpd.read_file(result.geopackage, layer="flight_lines")
    assert len(lines) == 3
    # 100 m line spacing must stay one grid block, as at Darkhan Suujiin Khudag.
    assert set(lines["block_id"]) == {"GROUND-B01"}

    assert not any(path.suffix.lower() in {".pdf", ".docx"} for path in result.outputs)
    assert any(path.name.endswith("_Anomaly_Picks_v01.csv") for path in result.outputs)
    picks = gpd.read_file(result.geopackage, layer="magnetic_anomaly_picks")
    assert result.metrics["anomaly_picks"] == len(picks) >= 1
    # The synthetic body sits at E560100 N4945500; the strongest pick must land on it.
    top = picks.sort_values("rank").iloc[0]
    assert abs(top.easting_m - 560_100.0) <= 30.0 and abs(top.northing_m - 4_945_500.0) <= 30.0
    assert 44.0 < top.latitude < 45.0 and 99.0 < top.longitude < 100.0
    observations = gpd.read_file(result.geopackage, layer="magnetic_observations_10hz", rows=5)
    assert {"tmi_anomaly_nt", "diurnal_corrected_nt", "igrf_total_nt"} <= set(observations.columns)

    manifest = json.loads(result.manifest.read_text(encoding="utf-8"))
    assert manifest["settings"]["inversion_sensitivity_directory"] == str(tmp_path / "sensitivity")
    ground_metrics = manifest["ground_campaign"]["metrics"]
    assert ground_metrics["reconstructed_lines"] == 3
    assert ground_metrics["grid_blocks"] == 1
    assert ground_metrics["malformed_rows_skipped"] == 2
    assert ground_metrics["declared_utm_zones"] == "47T"
    assert 95.0 < ground_metrics["line_spacing_nominal_m"] < 105.0
    assert ground_metrics["block_gap_threshold_m"] == pytest.approx(
        2.5 * ground_metrics["line_spacing_nominal_m"]
    )
    assert manifest["cache"] == []
    assert [row["role"] for row in manifest["sources"]] == [
        "base magnetometer",
        "ground walking magnetic survey",
        "ground walking magnetic survey",
        "ground walking magnetic survey",
    ]

    # A walking survey's reduction to the pole is not accepted, so it is picked on the
    # analytic signal, and every pick is kept.
    assert result.metrics["anomaly_pick_basis"] == "analytic_signal"
    assert set(picks["pick_basis"]) == {"analytic_signal"}
    assert "picks_dropped_by_cap" not in picks.columns
    assert {"dominant_lobe_nt", "remanence_indicated"} <= set(picks.columns)
    # Euler is solved on flown grids only, and the run says why with its own numbers.
    (euler_gap,) = [gap for gap in result.gaps if gap.startswith("Euler deconvolution is not")]
    assert "skill of only" in euler_gap and "left to the 3-D inversion" in euler_gap
    # The fit to the lines it was given is reported beside the withheld-line check.
    assert ground_metrics["grid_training_rmse_nt"] < ground_metrics["grid_lolo_rmse_nt"]
    assert ground_metrics["grid_training_skill"] > ground_metrics["grid_lolo_skill"]
    # How well each cell is measured: written, tagged and in the QGIS project.
    from mining_pipeline.products import magnetic_maps
    from mining_pipeline.products import magnetics as magnetic_products

    mask_path, distance_path, error_path = magnetic_maps.ground_support_paths(
        result.output_dir, "XV022954_Test"
    )
    assert {mask_path, distance_path, error_path} <= set(result.outputs)
    with rasterio.open(error_path) as dataset:
        error = dataset.read(1, masked=True)
        assert dataset.tags()["units"] == "nT" and "withheld lines" in dataset.tags()["meaning"]
    with rasterio.open(distance_path) as dataset:
        distance = dataset.read(1, masked=True)
    assert error.count() and distance.count() >= error.count()
    assert float(error.min()) >= 0.0
    names = [
        layer.name
        for layer in magnetic_products._support_qgis_layer_set(
            result.output_dir / "Test.qgz", result.output_dir, "XV022954_Test"
        )
    ]
    assert "Walking grid: expected error (nT)" in names
    assert "Walking grid: distance to nearest reading (m)" in names


def test_identical_rover_export_does_not_reweight_the_field(ground_only_root, boundary, tmp_path):
    import shutil

    import pandas as pd

    from mining_pipeline.core.magnetics.ground import process_ground_campaign

    inputs = discover_campaign(ground_only_root / "01_RAW DATA")
    base = corrections.parse_base_files(inputs.base)
    settings = CampaignSettings(target_epsg=EPSG, inversion_mode="off")
    original = process_ground_campaign(
        inputs.ground_survey, base=base, boundary=boundary, settings=settings
    )
    duplicate = tmp_path / "duplicate.txt"
    shutil.copyfile(inputs.ground_survey[0], duplicate)
    repeated = process_ground_campaign(
        (*inputs.ground_survey, duplicate), base=base, boundary=boundary, settings=settings
    )
    pd.testing.assert_frame_equal(original.observations, repeated.observations)
    assert repeated.metrics["duplicate_export_rows"] == len(_parse_gsm_walking_file(duplicate))
    assert (
        json.loads(str(repeated.metrics["normalized_sources"]))[-1]["disposition"]
        == "DUPLICATE_EXPORT"
    )


def test_declared_utm_zone_must_match_the_project_crs(tmp_path, boundary):
    root = tmp_path / "wrong_zone"
    _write_walking_file(
        root / "DSH_Mag_Raw_20251102_w_id2_1.txt",
        easting=560_000.0,
        start=DAY.replace(hour=1),
        northbound=True,
        firmware="v9",
        zone="48T",
    )
    with pytest.raises(MagneticCampaignError, match=r"UTM zone 48T \(EPSG:32648\)"):
        process_campaign(
            source_root=root,
            output_dir=tmp_path / "deliverables",
            cache_root=tmp_path / "cache",
            project_name="Darhan Suujiin Hudag",
            data_prefix="XV022954_Test",
            target_epsg=EPSG,
            boundary=boundary,
            dem_path=None,
            run_id="wrong-zone",
            settings=CampaignSettings(target_epsg=EPSG, inversion_mode="off"),
        )


def test_contractor_processed_tables_are_not_read_as_acquisitions(ground_only_root):
    processed = {
        "Darkhansuuj_Magnetic_Processed_Data.csv",
        "Darkhansuuj_Magnetic_Repeatline_Data.csv",
    }

    inputs = discover_campaign(ground_only_root)

    assert processed <= {path.name for path in inputs.ignored}
    assert not processed & {path.name for path in inputs.survey}


@pytest.mark.parametrize(
    "mode,acceptance",
    [
        ("scalar", None),
        ("auto", {"accepted_on": "2026-11-05", "basis": "walking surveys are all there is"}),
    ],
    ids=["scalar-undeclared", "auto-accepted"],
)
def test_a_ground_only_campaign_inverts_its_walked_block_when_asked(
    ground_only_root, boundary, tmp_path, mode, acceptance
):
    """A walk is inverted like a flight when the mode asks for it.

    The ground processor has already base-corrected and IGRF-reduced every reading; the inverter
    stands the sensor at its carried height over the terrain and writes the same scope products
    a flown block gets, so the scene, the project and the target table read them unchanged. A
    licence's acceptance of its provisional campaigns is recorded beside the campaign's status,
    which it does not change, and lifts the campaign's bar on the models' decision use.
    """

    from mining_pipeline.core.magnetics.model_quality import magnetic_model_support

    pytest.importorskip("simpeg")
    result = process_campaign(
        source_root=ground_only_root / "01_RAW DATA",
        output_dir=tmp_path / "deliverables",
        cache_root=tmp_path / "cache",
        project_name="Darhan Suujiin Hudag",
        data_prefix="XV022954_Test",
        target_epsg=EPSG,
        boundary=boundary,
        dem_path=None,
        run_id="ground-only-inverted",
        settings=CampaignSettings(
            target_epsg=EPSG,
            inversion_mode=mode,
            inversion_min_lines_per_scope=3,
            inversion_observation_selection="block",
            inversion_noise_floor_nt=2.0,
            inversion_max_iterations=2,
            inversion_irls_iterations=0,
            provisional_decision_use=acceptance,
        ),
    )

    assert result.stage is CampaignStage.INVERSION_READY
    assert result.status is CampaignStatus.PROVISIONAL_NON_SCORING
    assert result.metrics["block_GROUND_B01_observations"] > 0
    assert result.metrics["block_GROUND_B01_production_lines"] == 3
    assert result.metrics["block_GROUND_B01_representative_agl_m"] == 2.0
    assert not any("No inversion was run" in gap for gap in result.gaps)
    scope = result.output_dir / "inversion" / "block_GROUND_B01"
    metadata = json.loads(
        (scope / "block_GROUND_B01_Inversion_Metadata_v01.json").read_text(encoding="utf-8")
    )
    assert metadata["platform"].startswith("ground walking magnetometer")
    assert "no DEM" in metadata["observation_elevation_basis"]
    assert metadata["mesh"]["representative_agl_m"] == 2.0
    assert metadata["campaign_status"] == "PROVISIONAL_NON_SCORING"
    assert metadata.get("provisional_decision_use") == acceptance
    campaign_bar = "source campaign PROVISIONAL_NON_SCORING excludes decision use"
    support = magnetic_model_support(metadata, "scalar")
    assert (campaign_bar in support.decision_basis) is (acceptance is None)
    assert (scope / "block_GROUND_B01_Scalar_Susceptibility_Model_v01.vtu").is_file()
    if mode == "auto":
        assert (scope / "block_GROUND_B01_MVI_Sparse_Spherical_Model_v01.vtu").is_file()
    assert any(path.parent == scope for path in result.inversion_outputs)
    assert set(result.inversion_outputs) <= set(result.outputs)
    manifest = json.loads(result.manifest.read_text(encoding="utf-8"))
    assert manifest["checks"]["inversion_completed"] is True
    assert manifest["settings"]["provisional_decision_use"] == acceptance
    assert any(item.startswith("inversion/block_GROUND_B01/") for item in manifest["outputs"])


@pytest.mark.parametrize("models_only", [False, True])
def test_a_models_only_campaign_keeps_its_models_and_draws_nothing_from_them(
    ground_only_root, boundary, tmp_path, monkeypatch, models_only
):
    """``inversion_models_only`` keeps what ``drilling.calculate`` reads and skips the renderings.

    The models keep their depth of investigation and ensemble members either way; with the switch
    on, no body shell or its PLY and OBJ mesh, no body record and no 3-D scene is written. The
    ensemble is replaced by one member per model so the test runs a single pair of fits.
    """

    pytest.importorskip("simpeg")
    import pyvista as pv

    from mining_pipeline.core.magnetics import ensemble
    from mining_pipeline.engine.workflows.magnetic_inversions import MODELS_ONLY_NOTE

    def one_member(mesh, active, prepared, settings, *, scalar, vector, **_):
        return (
            {
                "scalar": {"susceptibility_si_member_01": scalar},
                "mvi": {"magnetization_amplitude_si_member_01": np.linalg.norm(vector, axis=1)},
            },
            {"members": [], "outcomes": {}},
        )

    monkeypatch.setattr(ensemble, "run", one_member)
    result = process_campaign(
        source_root=ground_only_root / "01_RAW DATA",
        output_dir=tmp_path / "deliverables",
        cache_root=tmp_path / "cache",
        project_name="Darhan Suujiin Hudag",
        data_prefix="XV022954_Test",
        target_epsg=EPSG,
        boundary=boundary,
        dem_path=None,
        run_id="ground-only-models",
        settings=CampaignSettings(
            target_epsg=EPSG,
            inversion_mode="both",
            inversion_min_lines_per_scope=3,
            inversion_observation_selection="block",
            inversion_noise_floor_nt=2.0,
            inversion_max_iterations=2,
            inversion_irls_iterations=0,
            inversion_sensitivity_ensemble=True,
            inversion_models_only=models_only,
        ),
    )

    scope = result.output_dir / "inversion" / "block_GROUND_B01"
    for stem, member in (
        ("Scalar_Susceptibility", "susceptibility_si_member_01"),
        ("MVI_Sparse_Spherical", "magnetization_amplitude_si_member_01"),
    ):
        cells = pv.read(scope / f"block_GROUND_B01_{stem}_Model_v01.vtu").cell_data
        assert {"doi_index", "sensitivity_doi_index", "sensitivity", member} <= set(cells)
    assert (scope / "block_GROUND_B01_Inversion_Metadata_v01.json").is_file()

    drawn = {
        "body meshes": [*scope.glob("*_Body_v01.ply"), *scope.glob("*_Body_v01.obj")],
        "body records": list(scope.glob("*_Inversion_Bodies_v01.*")),
    }
    # The bodies are drawn in 3-D by interpretation.scene, never by the campaign itself.
    assert not list(result.output_dir.glob("*_3D_Scene_v01.html"))
    for name, paths in drawn.items():
        assert bool(paths) is not models_only, name
    assert (MODELS_ONLY_NOTE in result.gaps) is models_only
    assert ("inversion_bodies" in result.metrics) is not models_only


def test_a_ground_only_campaign_with_ground_inversion_disabled_says_so(
    ground_only_root, boundary, tmp_path
):
    result = process_campaign(
        source_root=ground_only_root / "01_RAW DATA",
        output_dir=tmp_path / "deliverables",
        cache_root=tmp_path / "cache",
        project_name="Darhan Suujiin Hudag",
        data_prefix="XV022954_Test",
        target_epsg=EPSG,
        boundary=boundary,
        dem_path=None,
        run_id="ground-only-auto",
        settings=CampaignSettings(
            target_epsg=EPSG, inversion_mode="auto", invert_ground_survey=False
        ),
    )
    assert result.inversion_outputs == ()
    assert any(
        "No inversion was run" in gap and "explicitly disabled" in gap for gap in result.gaps
    )


def test_an_airborne_survey_wearing_the_rover_header_is_not_a_walking_survey(tmp_path):
    """A drone survey re-exported through GEM's tooling copies the rover header verbatim.

    Khetsuu Khutul was delivered this way: the ``/X Y elevation nT sq ...`` line is present, but
    the rows carry only the columns through the time, so the signal quality and satellite count
    the walking gate reads are simply absent. Believing the header would route the flight into
    the ground campaign, which models its readings a couple of metres above terrain rather than
    the hundred metres the aircraft actually flew.
    """

    header = (
        "/Gem Systems GSM-19W 2025006 v7.0 12 IX 2011 M ew3fl.v7o\n"
        "/ID 1 file 19survey.wm  23 IX 25\n"
        "/\n"
        "/X Y elevation nT sq cor-nT sat time picket-x picket-y\n"
        "line  000000\n"
    )

    flown = tmp_path / "0923_utm.txt"
    # X Y elevation nT time latitude longitude - no sq, no cor-nT, no sat.
    flown.write_text(
        header
        + "".join(
            f"444969.5444 509431{index}.3296 2102.9 58397.8293 03473{index} 46.0001649 92.2893061\n"
            for index in range(1, 10)
        ),
        encoding="utf-8",
    )
    assert not is_gsm_walking_survey(flown)

    walked = tmp_path / "Walk_006_0806.txt"
    walked.write_text(
        header
        + "".join(
            f" 0686163.3{index}  5452991.98  000912  59466.73 99  000000.00 10 S 01011{index}.0 * *\n"
            for index in range(1, 10)
        ),
        encoding="utf-8",
    )
    assert is_gsm_walking_survey(walked)


@pytest.mark.parametrize("coverage", ["absent", "unrelated", "partial", "complete"])
def test_ground_interpretation_retains_truthful_base_coverage(
    ground_only_root, boundary, tmp_path, coverage
):
    import pandas as pd

    from mining_pipeline.core.magnetics.ground import process_ground_campaign

    inputs = discover_campaign(ground_only_root / "01_RAW DATA")
    base = corrections.parse_base_files(inputs.base)
    if coverage == "absent":
        base = None
    elif coverage == "unrelated":
        base["timestamp_utc"] -= pd.Timedelta(days=1)
    elif coverage == "partial":
        base = base.iloc[: len(base) // 2].copy()
    result = process_ground_campaign(
        inputs.ground_survey,
        base=base,
        boundary=boundary,
        settings=CampaignSettings(target_epsg=EPSG, inversion_mode="off"),
        cache_root=tmp_path / "normalized",
    )
    points = result.observations
    times = pd.to_datetime(points.timestamp_utc, utc=True)
    covered = (
        np.zeros(len(points), dtype=bool)
        if base is None
        else times.between(base.timestamp_utc.min(), base.timestamp_utc.max()).to_numpy()
    )
    np.testing.assert_array_equal(points.diurnal_correction_applied, covered)
    np.testing.assert_array_equal(points.diurnal_corrected_nt.notna(), covered)
    np.testing.assert_allclose(
        points.loc[~covered, "interpretation_field_nt"], points.loc[~covered, "mag_nt"]
    )
    np.testing.assert_allclose(
        points.loc[covered, "interpretation_field_nt"], points.loc[covered, "diurnal_corrected_nt"]
    )
    np.testing.assert_allclose(
        points.tmi_anomaly_nt + points.igrf_total_nt, points.interpretation_field_nt
    )
    assert np.isfinite(points.tmi_anomaly_nt).all()
    assert np.isfinite(points.uncertainty_nt).all()
    assert np.isfinite(result.grids["residual_tmi"]).any()
    assert result.metrics["base_corrected_observations"] == int(covered.sum())
    assert result.metrics["base_uncorrected_observations"] == int((~covered).sum())
    assert result.metrics["stage"] == ("BASE_CORRECTED" if coverage == "complete" else "QA_VALID")
    if coverage != "complete":
        assert not result.coverage.coverage_status.eq("GROUND_BASE_CORRECTED_PROVISIONAL").all()
        expected = (
            "No contemporaneous base record"
            if coverage == "absent"
            else "lie outside the base record or across a gap in it too wide to bridge"
        )
        assert any(expected in gap for gap in result.gaps)
        assert not any("unquantified" in gap for gap in result.gaps)


def _mixed_campaign(ground_only_root, boundary, tmp_path):
    """The walked survey without its base, beside a UAV point survey over the same lines."""

    import geopandas as gpd
    import pandas as pd

    raw = ground_only_root / "01_RAW DATA"
    for base_file in (raw / "02_DSH_Base_Station_Data").glob("*.txt"):
        base_file.unlink()
    times = pd.date_range("2025-11-02T03:00:00Z", periods=200, freq="s")
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "Counter": np.arange(200),
            "Date": times.strftime("%Y/%m/%d"),
            "Time": times.strftime("%H:%M:%S"),
            "Mag": BASE_FIELD + 30.0 * np.sin(np.arange(200) / 20.0),
            "MagValid": 1,
            "Altitude": 1_900.0,
        },
        geometry=gpd.points_from_xy(
            560_000.0 + np.tile(np.arange(20) * 10.0, 10),
            4_945_200.0 + np.repeat(np.arange(10) * 10.0, 20),
        ),
        crs=f"EPSG:{EPSG}",
    ).to_file(raw / "uav_points.gpkg", layer="readings")

    return process_campaign(
        source_root=raw,
        output_dir=tmp_path / "deliverables",
        cache_root=tmp_path / "cache",
        project_name="Mixed",
        data_prefix="Mixed",
        target_epsg=EPSG,
        boundary=boundary,
        dem_path=None,
        run_id="mixed",
        settings=CampaignSettings(
            target_epsg=EPSG, survey_selection="all_valid", inversion_mode="off"
        ),
    )


def test_a_mixed_campaign_reports_the_ground_stage_its_corrections_reached(
    ground_only_root, boundary, tmp_path
):
    import geopandas as gpd

    result = _mixed_campaign(ground_only_root, boundary, tmp_path)
    manifest = json.loads(result.manifest.read_text(encoding="utf-8"))
    ground = manifest["ground_campaign"]
    assert manifest["metrics"]["airborne_source_files"] == 1
    assert ground["metrics"]["base_corrected_observations"] == 0
    assert ground["stage"] == ground["metrics"]["stage"] == CampaignStage.QA_VALID.value
    walked = gpd.read_file(result.geopackage, layer="ground_magnetic_observations")
    assert not walked.diurnal_correction_applied.any()
    assert walked.diurnal_corrected_nt.isna().all()
    coverage = gpd.read_file(result.geopackage, layer="ground_magnetic_coverage")
    assert coverage.coverage_status.eq("GROUND_BASE_UNAVAILABLE_PROVISIONAL").all()


def test_a_mixed_campaign_project_opens_with_only_the_merged_field_ticked(
    ground_only_root, boundary, tmp_path
):
    from mining_pipeline.products.qgis_project import read_qgz_layers

    result = _mixed_campaign(ground_only_root, boundary, tmp_path)
    project = next(path for path in result.outputs if path.suffix == ".qgz")
    residual_fields = {
        layer["datasource"]: layer["checked"]
        for layer in read_qgz_layers(project)
        if layer["geometry"] == "Raster" and "_residual_tmi" in layer["datasource"]
    }
    ticked = [source for source, checked in residual_fields.items() if checked == "Qt::Checked"]
    assert len(residual_fields) > 1
    assert len(ticked) == 1 and "_Merged_residual_tmi" in ticked[0]


def _as_geographic(path: Path) -> None:
    """Rewrite a v7 walking file's UTM positions as WGS 84 latitude then longitude in decimal
    degrees, as Nudengiin Khar's Walk_006_0807-2.txt was written."""

    from pyproj import Transformer

    inverse = Transformer.from_crs(EPSG, 4326, always_xy=True)
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        tokens = line.split()
        try:
            easting, northing = float(tokens[0]), float(tokens[1])
        except IndexError, ValueError:
            lines.append(line)
            continue
        if not 100_000.0 <= easting <= 900_000.0:
            lines.append(line)
            continue
        longitude, latitude = inverse.transform(easting, northing)
        lines.append(f"{latitude:011.7f} {longitude:011.7f} " + " ".join(tokens[2:]))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_a_walking_file_in_latitude_and_longitude_is_read_and_projected(
    ground_only_root, boundary, tmp_path
):
    import shutil

    from mining_pipeline.core.magnetics.ground import process_ground_campaign

    inputs = discover_campaign(ground_only_root / "01_RAW DATA")
    base = corrections.parse_base_files(inputs.base)
    settings = CampaignSettings(target_epsg=EPSG, inversion_mode="off")
    projected = process_ground_campaign(
        inputs.ground_survey, base=base, boundary=boundary, settings=settings
    )
    copy = tmp_path / "geographic"
    shutil.copytree(ground_only_root / "01_RAW DATA", copy)
    walked = discover_campaign(copy)
    geographic_file = walked.ground_survey[2]
    _as_geographic(geographic_file)

    assert is_gsm_walking_survey(geographic_file)
    frame = _parse_gsm_walking_file(geographic_file, epsg=EPSG)
    assert frame.attrs["geographic_positions"] == len(frame) > 500
    with pytest.raises(MagneticCampaignError, match="latitude and longitude"):
        _parse_gsm_walking_file(geographic_file)

    geographic = process_ground_campaign(
        walked.ground_survey, base=base, boundary=boundary, settings=settings
    )
    assert len(geographic.observations) == len(projected.observations)
    order = ["timestamp_utc", "mag_nt"]
    ours = geographic.observations.sort_values(order)
    theirs = projected.observations.sort_values(order)
    for column in ("easting_m", "northing_m"):
        np.testing.assert_allclose(ours[column], theirs[column], atol=0.02)
    assert json.loads(str(geographic.metrics["geographic_position_files"])) == {
        geographic_file.name: len(frame)
    }
    assert any("WGS 84 latitude and longitude" in gap for gap in geographic.gaps)
