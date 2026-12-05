"""A drillhole database run's holes read as hole evidence, a register of record's listed holes
read the same way, the two joined, and the run's reference-scale readings read once for every
consumer."""

from __future__ import annotations

import pandas as pd
import pytest

from mining_pipeline.core.drilling import historical_check
from mining_pipeline.core.drilling.hole_evidence import (
    class_rules,
    database_evidence,
    joined_evidence,
)
from mining_pipeline.products.drill_database_package import read_run
from tests.helpers.database_holes import (
    HISTORICAL_ANALYSES,
    REFERENCE,
    SPACING,
    database_run,
    register_of_record,
)

EPSG = 32649
ELEMENTS = {element: {"unit": "ppm", "reliability": 0.35} for element in ("Cu", "Sr")}
RULES = class_rules([{"name": "granodiorite", "tokens": ["granodiorite", "гранодиорит"]}])


def _series(run) -> pd.DataFrame:
    series = run.reference_series()
    assert series is not None
    return series


def _evidence(run, *, logs=("ZH1",), rules=RULES, series=None):
    geology = run.table("Geology_Intervals")
    settings = run.native_spec()
    return database_evidence(
        run.table("Collars"),
        geology[geology.hole_id.isin(logs)],
        _series(run) if series is None else series,
        reference=REFERENCE,
        spacing=run.reading_spacing(),
        elements=ELEMENTS,
        source="core",
        rules=rules,
        composite_length_m=float(settings["composite_length_m"]),
        minimum_coverage=float(settings["minimum_coverage"]),
    )


def test_a_database_run_s_holes_stand_at_their_collars_with_their_reference_scale_readings(
    tmp_path,
):
    run = read_run(database_run(tmp_path / "run"))
    assert run.reading_spacing() == SPACING
    assert set(_series(run).scale) == {REFERENCE}

    evidence = _evidence(run)

    collar = evidence.positions()["ZH1"]
    assert (collar.easting, collar.dip_deg, collar.length_m) == (600_450.0, 60.0, 50.0)
    assert (collar.sd_easting_m, collar.sd_elevation_m, collar.deviation) == (5.0, 3.0, None)
    assert {record["role"] for record in evidence.records} == {"recent"}
    # Only the logs handed over are classed: ZH2's transcription is not among them.
    assert evidence.classes[["hole_id", "class_name"]].values.tolist() == [["ZH1", "granodiorite"]]
    analyses = evidence.analyses
    cu = analyses[analyses.element == "Cu"].set_index(["hole_id", "depth_m"])
    # The reading at 60 m lies below the 50 m hole: it is set aside before the core is shared.
    assert ("ZH1", 60.0) not in cu.index
    assert evidence.set_aside.sample_id.tolist() == ["ZH1-60"]
    # The Bruker's own scale is not read; its reading converted to the reference is, as a
    # method of its own carrying its conversion's scatter.
    assert ("ZH2", 13.0) not in cu.index
    assert cu.loc[("ZH1", 11.0), "method"] == f"core pXRF Bruker on the {REFERENCE} scale"
    assert cu.loc[("ZH1", 11.0), "conversion_log_sd"] == pytest.approx(0.1)
    assert cu.loc[("ZH1", 1.0), "method"] == f"core pXRF {REFERENCE}"
    # Each reading stands for the core its hole's declared spacing allows: ZH2 was read every
    # 3 m, so its reading at 6 m reaches halfway to 3 m and 9 m.
    assert (cu.loc[("ZH2", 6.0), "from_m"], cu.loc[("ZH2", 6.0), "to_m"]) == (4.5, 7.5)
    assert set(analyses.source) == {"core"} and set(analyses.unit) == {"ppm"}
    assert len(evidence.composites) and evidence.summary["holes"] == 2


def test_a_database_reading_of_a_hole_without_a_collar_or_a_spacing_is_refused(tmp_path):
    run = read_run(database_run(tmp_path / "run"))
    series = _series(run)

    with pytest.raises(ValueError, match="no collar of"):
        _evidence(run, series=pd.concat([series, series.head(1).assign(hole_id="ZH9")]))
    with pytest.raises(ValueError, match="no declared reading spacing"):
        database_evidence(
            run.table("Collars"),
            pd.DataFrame(columns=["hole_id", "from_m", "to_m", "text"]),
            series,
            reference=REFERENCE,
            spacing={"ZH1": 1.0},
            elements=ELEMENTS,
            source="core",
            rules=RULES,
            composite_length_m=2.0,
            minimum_coverage=0.5,
        )


def test_the_reference_readings_every_consumer_takes_are_the_run_s_reference_scale(tmp_path):
    from mining_pipeline.engine.workflows.deposit_check import reference_readings

    run = read_run(database_run(tmp_path / "run"))

    readings, reference = reference_readings(run, {"Pb"})

    assert reference == REFERENCE
    assert list(readings.columns) == [
        "hole_id", "depth_m", "element", "value_ppm", "censored", "detection_limit_ppm",
    ]  # fmt: skip
    assert "Pb" not in set(readings.element) and 13.0 not in set(readings.depth_m)
    assert readings.censored.dtype == bool
    without = read_run(database_run(tmp_path / "bare"))
    (without.folder / "csv" / "pXRF_Reference_Scale.csv").unlink()
    assert without.reference_series() is None
    assert reference_readings(without, set())[1] is None


def test_a_register_of_record_gives_only_the_holes_its_placements_list_and_stand(tmp_path):
    path = register_of_record(tmp_path, epsg=EPSG, origin=(600_200.0, 5_400_200.0))
    placed = historical_check.place_historical(
        historical_check.register_of_record(path),
        base=path.parent,
        epsg=EPSG,
        rules=RULES,
        analyses=HISTORICAL_ANALYSES,
    )

    evidence, unplaced = placed.listed()

    # The placement's maps also locate DH-3694-2 to -4, which it does not list.
    assert sorted(evidence.positions()) == ["DH-3694-1", "DH-3694-7"]
    assert list(unplaced) == ["DH-3694-5"]
    assert "no map position or field fix" in unplaced["DH-3694-5"]
    # The register's descriptions are classed by the reader's rules, and its assays read by the
    # reader's analyses: the spectral columns in ppm.
    classed = evidence.classes.set_index("text").class_name
    assert classed["Выветрелые гранодиориты"] == "granodiorite"
    assert set(evidence.analyses.unit) == {"ppm"}
    copper = evidence.analyses[evidence.analyses.element == "Cu"].set_index("sample_id").value
    assert copper["C-1935"] == pytest.approx(70.0)
    assert evidence.summary["holes"] == 2 and "correction" in evidence.summary["parts"][0]


def test_joined_evidence_holds_every_reading_s_holes_and_refuses_a_hole_read_twice(tmp_path):
    run = read_run(database_run(tmp_path / "run"))
    path = register_of_record(tmp_path, epsg=EPSG, origin=(600_200.0, 5_400_200.0))
    historical, _ = historical_check.place_historical(
        historical_check.register_of_record(path), base=path.parent, epsg=EPSG, rules=RULES
    ).listed()
    recent = _evidence(run)

    joined = joined_evidence([historical, recent])

    assert sorted(joined.positions()) == ["DH-3694-1", "DH-3694-7", "ZH1", "ZH2"]
    assert len(joined.analyses) == len(historical.analyses) + len(recent.analyses)
    assert len(joined.classes) == len(historical.classes) + len(recent.classes)
    assert joined.summary["holes"] == 4 and len(joined.summary["parts"]) == 2
    assert sorted(joined.only({"ZH1", "DH-3694-7"}).positions()) == ["DH-3694-7", "ZH1"]
    with pytest.raises(ValueError, match=r"read twice.*ZH1"):
        joined_evidence([recent, recent.only({"ZH1"})])
    with pytest.raises(ValueError, match="same rules"):
        joined_evidence([historical, _evidence(run, rules=class_rules([{"name": "x"}]))])
