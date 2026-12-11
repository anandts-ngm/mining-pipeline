"""A finished drillhole database, a company's rig file and a drill calculation's designs summary
are each read one way (``core.drilling.database_run``, ``contracts.read_rigs``,
``hole_value_trenches.bodies_run``), and a folder that is not what its reader expects is refused
rather than read as empty."""

import json

import pandas as pd
import pytest

from mining_pipeline.core.drilling.contracts import Rig, read_rigs
from mining_pipeline.core.drilling.database_run import SUMMARY, read_run
from mining_pipeline.engine.workflows.hole_value_trenches import bodies_run


def _database(folder, *, collars=True, operation="drilling.database"):
    csv = folder / "csv"
    csv.mkdir(parents=True)
    (folder / SUMMARY).write_text(json.dumps({"core_pxrf": {"reference": "V1"}}), "utf-8")
    (folder / "Operation_Facts.json").write_text(json.dumps({"operation": operation}), "utf-8")
    rows = {"hole_id": ["0042", "0043"], "length_m": [120.0, 80.0]} if collars else {}
    pd.DataFrame(rows).to_csv(csv / "Collars.csv", index=False)
    return folder


def test_a_database_run_is_read_once_with_its_summary_and_tables(tmp_path):
    database = read_run(_database(tmp_path / "db"))
    assert database.reference == "V1" and database.run_id == "db"
    # The tables it reads with the run, and any other table read as its reader needs it: a hole
    # id that looks like a number stays text where the reader asks for text.
    assert database.table("Collars").hole_id.tolist() == [42, 43]
    assert database.csv("Collars", dtype={"hole_id": str}).hole_id.tolist() == ["0042", "0043"]
    assert database.csv("Shift_Reports").empty


def test_a_folder_that_is_not_a_finished_database_is_refused(tmp_path):
    with pytest.raises(ValueError, match="holds no collars"):
        read_run(_database(tmp_path / "empty", collars=False))
    with pytest.raises(ValueError, match="not a drilling.database run"):
        read_run(_database(tmp_path / "other", operation="drilling.calculate"))
    missing = _database(tmp_path / "missing")
    (missing / SUMMARY).unlink()
    with pytest.raises(ValueError, match=f"no {SUMMARY}"):
        read_run(missing)


def test_a_rig_file_is_read_one_way_and_one_without_rigs_refused(tmp_path):
    path = tmp_path / "rigs.json"
    path.write_text(
        json.dumps(
            {
                "source": "supplier sheet",
                "rigs": [{"name": "C1300", "capacities_m": {"HQ": 800}, "wireline_rope_m": 1200}],
            }
        ),
        "utf-8",
    )
    rigs, document = read_rigs(path)
    assert rigs == [Rig("C1300", {"HQ": 800}, 1200)] and document["source"] == "supplier sheet"
    path.write_text(json.dumps({"machines": []}), "utf-8")
    with pytest.raises(ValueError, match="lists no rigs"):
        read_rigs(path)


def test_a_drill_calculation_without_its_designs_summary_is_refused(tmp_path):
    designs = tmp_path / "06_designs"
    designs.mkdir()
    with pytest.raises(ValueError, match="holds no 06_designs/Designs_Summary.json"):
        bodies_run(tmp_path, "drill-r1")
    (designs / "Designs_Summary.json").write_text(json.dumps({"designs": 0}), "utf-8")
    assert bodies_run(tmp_path, "drill-r1") is None
    record = {"hole_tiers": {"deposit_bodies": {"hypotheses_run": "hyp-r2"}}}
    (designs / "Designs_Summary.json").write_text(json.dumps(record), "utf-8")
    assert bodies_run(tmp_path, "drill-r1") == "hyp-r2"
