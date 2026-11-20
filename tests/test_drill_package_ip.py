"""A drill design package reads the IP models its specification lists as the drill calculation
reads them: a section or joint model the calculation leaves out is neither drawn nor quoted and
the package says why, and a hole whose IP panels draw a joint model quotes its IP from it."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tests.helpers.ip import ELIGIBLE_SUPPORT
from tests.test_drill_package_joint import _run

pytest.importorskip("pyvista")

DIAGNOSTIC = {
    **ELIGIBLE_SUPPORT,
    "decision_use": "diagnostic_only",
    "decision_basis": "L1: ambiguous station geometry at chainage 60 m. Drawn for diagnosis, not "
    "for decisions.",
}
SETTINGS = {"area": "Test", "declination_date": "2026-10-28"}
FACTS = Path("package") / "Test_Drill_Design_Package_Facts.json"


def _scene(spec: Path, run: Path, cache: Path):
    from mining_pipeline.core.drilling.package_scene import PackageSettings, load_scene

    return load_scene(spec, run, PackageSettings.model_validate(SETTINGS), cache)


def test_a_section_its_run_records_as_diagnostic_only_is_left_out_unless_admitted(tmp_path):
    left = _scene(*_run(tmp_path / "left", joint=False, support=DIAGNOSTIC), tmp_path / "c1")
    assert left.ip_lines == []
    (record,) = left.ip_left_out
    assert record["line_id"] == "L1" and record["reason"] == "diagnostic only"
    assert record["decision_use"] == "diagnostic_only"
    assert "ambiguous station geometry" in record["decision_basis"]
    assert record["path"].endswith("L1_Model_v01.parquet")
    assert any(note.startswith("IP L1:") and "left out" in note for note in left.notes)
    # No hole quotes the section it leaves out.
    for d in left.designs:
        assert not np.isfinite(d["values"]["chargeability_mv_v"]).any()
        assert not [item for item in d["intervals"] if item["kind"] == "chargeability"]

    basis = "its stations are placed within 5 m beside the target corridor"
    admitted = _scene(
        *_run(
            tmp_path / "admitted",
            joint=False,
            support=DIAGNOSTIC,
            admit_diagnostic={"L1": basis},
        ),
        tmp_path / "c2",
    )
    (line,) = admitted.ip_lines
    assert admitted.ip_left_out == []
    assert line.decision["admitted_diagnostic"] == basis
    assert line.decision["decision_use"] == "diagnostic_only"
    eligible = _scene(*_run(tmp_path / "eligible", joint=False), tmp_path / "c3")
    (line,) = eligible.ip_lines
    assert (
        line.decision["decision_use"] == "eligible" and "admitted_diagnostic" not in line.decision
    )
    # Admitted, the section is read exactly as an eligible one.
    for ours, theirs in zip(admitted.designs, eligible.designs, strict=True):
        assert ours["expect"] == theirs["expect"]
        assert np.array_equal(
            ours["values"]["charge_q"], theirs["values"]["charge_q"], equal_nan=True
        )


def test_the_package_s_facts_and_methods_name_what_was_left_out_and_why(tmp_path):
    from mining_pipeline.engine.workflows.drill_package import execute

    spec, run = _run(tmp_path / "a", joint=False, support=DIAGNOSTIC)
    execute(spec, run, tmp_path / "left", area="Test", declination_date="2026-10-28", dpi=30)
    facts = json.loads((tmp_path / "left" / FACTS).read_text("utf-8"))
    (record,) = facts["ip_left_out"]
    assert record["line_id"] == "L1" and record["reason"] == "diagnostic only"
    assert facts["ip_lines"] == [] and facts["joint_ip_quoted"] == {}
    (statement,) = [item for item in facts["methods"] if item.startswith("IP models left out")]
    assert "L1 (diagnostic only: L1: ambiguous station geometry" in statement
    assert not [page for page in facts["pages"] if page.startswith("Test_Long_Section_L1")]


def test_the_package_leaves_out_what_the_calculation_leaves_out(tmp_path):
    """The package's reading of each model's record gives the calculation's own left-out list:
    a section and a joint model recorded diagnostic only, a section whose ensemble kept no
    member and a joint model without an ensemble whose base fit missed."""

    from mining_pipeline.core.drilling.package_ip import decision
    from mining_pipeline.core.interpretation.geophysical_members import ip_members
    from tests.test_ip_volume_members import (
        DIAGNOSTIC_SUPPORT,
        GRID,
        GROUND,
        _write_section,
        _write_volume,
    )

    sections = [
        _write_section(tmp_path / "eligible"),
        _write_section(tmp_path / "diagnostic", "L2", DIAGNOSTIC_SUPPORT),
        _write_section(tmp_path / "unaccepted", "L3"),
    ]
    record = sections[2].with_name("L3_Metadata_v01.json")
    meta = json.loads(record.read_text("utf-8"))
    meta["sensitivity_ensemble"]["members"][0]["accepted"] = False
    record.write_text(json.dumps(meta), encoding="utf-8")
    volumes = [_write_volume(tmp_path / "joint", support=DIAGNOSTIC_SUPPORT)]
    missed = _write_volume(tmp_path / "missed")
    record = missed.with_name("IP_3D_Inversion_Metadata_v01.json")
    meta = json.loads(record.read_text("utf-8"))
    meta["ip"]["status"] = "MISFIT_ABOVE_TARGET"
    record.write_text(json.dumps(meta), encoding="utf-8")
    spec = {
        "section_models": [str(path) for path in sections],
        "volume_models": [str(path) for path in (*volumes, missed)],
        "lateral_support_m": 10.0,
        "doi_threshold": 0.4,
    }
    found = ip_members(spec, GRID, GROUND, resolve=Path, notes=[], active=None)
    calculation = {
        (item.get("line_id") or item.get("volume_id"), item["reason"]) for item in found["left_out"]
    }
    package = set()
    for path in sections:
        line_id = str(pd.read_parquet(path, columns=["line_id"]).line_id.iloc[0])
        meta = json.loads(path.with_name(f"{line_id}_Metadata_v01.json").read_text("utf-8"))
        package.add((line_id, decision(meta, line_id, {}, [], line_id)[1]))
    for path in (*volumes, missed):
        meta = json.loads(path.with_name("IP_3D_Inversion_Metadata_v01.json").read_text("utf-8"))
        package.add(("ip-3d", decision(meta, "ip-3d", {}, [], "joint", joint=True)[1]))
    assert calculation == {
        ("L2", "diagnostic only"),
        ("L3", "no accepted member"),
        ("ip-3d", "diagnostic only"),
        ("ip-3d", "base fit missed and no ensemble"),
    }
    assert package - {("L1", None)} == calculation


def test_a_hole_whose_panels_draw_a_joint_model_quotes_its_ip_from_it(tmp_path):
    """AR-02's section, which no 2.5-D line reaches, draws the joint model beside L2; the hole
    then quotes the joint model's own cells (30 mV/V above 900 m, 5 below), and its statements
    name it. AR-01, beside L1's 2.5-D section, still quotes the section."""

    from mining_pipeline.products.drill_package_ip import quote_joint_models
    from mining_pipeline.products.drill_package_joint import take_joint_models
    from mining_pipeline.products.drill_package_long import long_sections
    from mining_pipeline.products.drill_package_sections import prepare_drawing, section_for

    S = _scene(*_run(tmp_path, joint=True), tmp_path / "cache")
    D = prepare_drawing(S)
    sections = {d["name"]: section_for(D, d) for d in S.designs}
    take_joint_models(D, list(sections.values()), long_sections(D))
    designs = {d["name"]: d for d in S.designs}
    near, beside_l1 = designs["AR-02"], designs["AR-01"]
    assert not np.isfinite(near["values"]["charge_q"]).any()
    kept = list(beside_l1["expect"])
    quote_joint_models(D, sections)
    v = near["values"]
    # The model's top cells end at 1,000 m, below AR-02's collar, so the hole's first metres
    # lie above every cell and quote nothing.
    assert v["ip_pick"][0] >= 0 and np.isnan(v["charge_q"][near["z"] > 1000.0]).all()
    read = (v["ip_pick"] >= 0) & (near["z"] < 1000.0) & (np.abs(near["z"] - 900.0) > 1.0)
    assert read.any()
    expected = np.where(near["z"][read] > 900.0, 30.0, 5.0)
    assert v["charge_q"][read] == pytest.approx(expected)
    assert v["rho_q"][read] == pytest.approx(np.where(near["z"][read] > 900.0, 1000.0, 100.0))
    assert np.isfinite(v["ip_offset"][read]).all() and (np.abs(v["ip_offset"][read]) <= 50.0).all()
    charge = [item for item in near["intervals"] if item["kind"] == "chargeability"]
    assert charge and all(
        item["statement"].startswith("joint 3-D ip-3d IP model") for item in charge
    )
    assert any("joint 3-D ip-3d; chargeable from 17.5 mV/V" in line for line in near["expect"])
    assert near["ip_sources"] is sections["AR-02"].ip_sources
    assert beside_l1["expect"] == kept and "ip_sources" not in beside_l1


def test_the_hole_data_and_facts_of_a_joint_hole_quote_the_joint_model(tmp_path):
    from mining_pipeline.engine.workflows.drill_package import execute

    out = tmp_path / "out"
    spec, run = _run(tmp_path, joint=True)
    execute(spec, run, out, area="Test", declination_date="2026-10-28", dpi=30, hole_data=True)
    facts = json.loads((out / FACTS).read_text("utf-8"))
    assert facts["joint_ip_quoted"] == {"AR-02": ["joint 3-D ip-3d"]}
    assert facts["ip_left_out"] == []
    assert facts["ip_lines"][0]["decision_use"] == "eligible"
    assert facts["joint_ip_models"][0]["decision_use"] == "eligible"
    assert any(item.startswith("Holes whose IP panels draw a joint") for item in facts["methods"])
    folder = out / "package" / "Hole_Data" / "AR-02"
    along = pd.read_csv(folder / "AR-02_Values_Along_Hole_2.5m.csv", encoding="utf-8-sig")
    assert set(along["IP line read"].dropna()) == {"joint 3-D ip-3d"}
    assert (folder / "IP_ip-3d_Joint_3D_Model_Cells_within_200m.csv").is_file()
    assert (folder / "IP_ip-3d_Joint_3D_Inversion_Record.json").is_file()
    assert not list(folder.glob("IP_L1_*"))
