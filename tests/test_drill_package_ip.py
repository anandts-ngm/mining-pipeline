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


def test_the_package_leaves_out_what_the_calculation_leaves_out(tmp_path, monkeypatch):
    """The package's reader leaves out the calculation's own left-out list, record for record:
    a section and a joint model recorded diagnostic only, a section whose ensemble kept no
    member and a joint model without an ensemble whose base fit missed."""

    from types import SimpleNamespace

    from mining_pipeline.core.drilling import package_ip
    from mining_pipeline.core.drilling.package_scene import PackageScene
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
    calculation_notes: list[str] = []
    found = ip_members(spec, GRID, GROUND, resolve=Path, notes=calculation_notes, active=None)
    assert {
        (item.get("line_id") or item.get("volume_id"), item["reason"]) for item in found["left_out"]
    } == {
        ("L2", "diagnostic only"),
        ("L3", "no accepted member"),
        ("ip-3d", "diagnostic only"),
        ("ip-3d", "base fit missed and no ensemble"),
    }
    # The package's reader, with what it draws of the models it keeps stood in for.
    monkeypatch.setattr(
        package_ip, "read_ip_line", lambda path, *rest: SimpleNamespace(line_id=path.stem[:2])
    )
    monkeypatch.setattr(package_ip, "read_joint_model", lambda path, inputs: SimpleNamespace())
    scene = PackageScene()
    scene.spec, scene.spec_path = {"geophysics": {"ip": spec}}, tmp_path / "spec.json"
    scene.notes, scene.inputs, scene.ground = [], [], None
    package_ip.read_ip_models(scene)
    assert scene.ip_left_out == found["left_out"]
    assert [line.line_id for line in scene.ip_lines] == ["L1"] and scene.joint_models == []
    # It notes each model left out in the calculation's words.
    left_out_notes = [
        note for note in calculation_notes if "not used" in note or "left out" in note
    ]
    assert left_out_notes and set(left_out_notes) <= set(scene.notes)


def _drawn(tmp_path, **changes):
    """The synthetic run with the joint model of L1 and L2, its sections drawn and the joint
    model taken into them, before any hole quotes it."""

    from mining_pipeline.products.drill_package_joint import take_joint_models
    from mining_pipeline.products.drill_package_long import long_sections
    from mining_pipeline.products.drill_package_sections import prepare_drawing, section_for

    S = _scene(*_run(tmp_path, joint=True, **changes), tmp_path / "cache")
    D = prepare_drawing(S)
    sections = {d["name"]: section_for(D, d) for d in S.designs}
    take_joint_models(D, list(sections.values()), long_sections(D))
    return S, D, sections, {d["name"]: d for d in S.designs}


def test_a_hole_no_2_5_d_line_reaches_quotes_the_joint_model(tmp_path):
    """AR-02, which no 2.5-D line's electrode spread reaches, quotes the joint model's own cells
    beside L2 (30 mV/V above 900 m, 5 below), and its statements name it."""

    from mining_pipeline.products.drill_package_ip import quote_joint_models

    S, D, sections, designs = _drawn(tmp_path)
    near = designs["AR-02"]
    assert not np.isfinite(near["values"]["charge_q"]).any()
    quote_joint_models(D)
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
    # The first metres, above the model's top cells, say outright that no IP model reaches them
    # (the review of 9 December 2026: a stretch left unlabelled read as support).
    unread = [item for item in charge if item["values"] == "no IP model reaches it"]
    assert [item["from_m"] for item in unread] == [0.0]
    assert all(
        item["values"].endswith("depth of investigation") for item in charge if item not in unread
    )
    assert all(
        item["statement"].startswith("joint 3-D ip-3d IP model")
        for item in charge
        if item not in unread
    )
    assert any(
        "joint 3-D ip-3d IP model: chargeable from 17.5 mV/V" in line for line in near["expect"]
    )
    # The hole and its section share the fit's one source, after the package's 2.5-D lines.
    assert near["ip_sources"][0] is S.ip_lines[0] and len(near["ip_sources"]) == 2
    assert near["ip_sources"][-1] is sections["AR-02"].ip_sources[-1]


def test_a_hole_past_a_line_s_spread_quotes_the_joint_model_beside_another_line(tmp_path):
    """AR-01 runs east along L1 from station 150, past its last electrode at 180 and down
    beneath L2. It reads L1's 2.5-D section where L1's electrode spread reaches it and, by the
    calculation's rule, the joint model where it comes within 50 m of L2's electrodes, though
    its section's other columns hold L1: each stretch is classed and named by its own model.
    The section draws the joint model wherever it holds the plane, along L1's spread too, so
    the page shows one model continuously and names the model of each value it quotes."""

    from mining_pipeline.products.drill_package_ip import ip_stretches, quote_joint_models
    from mining_pipeline.products.drill_package_joint import JointSource

    S, D, sections, designs = _drawn(tmp_path)
    d = designs["AR-01"]
    before = {key: np.copy(d["values"][key]) for key in ("charge_q", "rho_q", "ip_pick")}
    assert "ip_sources" not in d
    quote_joint_models(D)
    v = d["values"]
    (line,) = S.ip_lines
    assert d["ip_sources"][0] is line and isinstance(d["ip_sources"][1], JointSource)
    on_line, beside = (np.asarray(v["ip_pick"]) == k for k in (0, 1))
    assert on_line.any() and beside.any()
    assert d["md"][on_line].max() < d["md"][beside].min()
    # Where L1 reads the hole, its 2.5-D values stand as they were; beside L2 the hole quoted no
    # IP before, though its section's IP panels drew L1.
    for key in ("charge_q", "rho_q"):
        np.testing.assert_array_equal(v[key][on_line], before[key][on_line])
    assert (before["ip_pick"][beside] == -1).all()
    assert not np.isfinite(before["charge_q"][beside]).any()
    # Beside L2 the joint model's cells, all below 900 m here: 5 mV/V and 100 ohm m.
    read = beside & np.isfinite(v["charge_q"])
    assert read.any() and (d["z"][read] < 899.0).all()
    assert v["charge_q"][read] == pytest.approx(5.0)
    assert v["rho_q"][read] == pytest.approx(100.0)
    assert (np.abs(v["ip_offset"][beside]) <= 50.0).all()
    stretches = ip_stretches(d)
    assert [item["model"] for item in stretches] == [
        "L1 2.5-D IP model",
        "joint 3-D ip-3d IP model",
    ]
    assert stretches[0]["to_m"] < stretches[1]["from_m"]
    charge = [item for item in d["intervals"] if item["kind"] == "chargeability"]
    # Along L1's spread the joint model holds the hole too, and its chargeability is quoted
    # beside the 2.5-D line's, so the two models stand side by side (the review of 9 December
    # 2026), without a resistivity of its own beside the line's.
    assert {item["statement"] for item in charge} == {
        "L1 2.5-D IP model, chargeable",
        "joint 3-D ip-3d IP model, low",
        "joint 3-D ip-3d IP model, chargeable, beside the 2.5-D line",
        "joint 3-D ip-3d IP model, low, beside the 2.5-D line",
    }
    besides = [item for item in charge if item["statement"].endswith("beside the 2.5-D line")]
    assert all("ohm m" not in item["values"] for item in besides)
    assert max(item["to_m"] for item in besides) <= d["md"][on_line].max() + 5.0
    # The section draws the joint model along L1's spread and beside L2, and L1's 2.5-D
    # section only in the gap between, where the joint model is not read.
    sec = sections["AR-01"]
    assert sec.ip_sources[0] is line and sec.ip_sources[1] is d["ip_sources"][1]
    picks = np.asarray(sec.fine_pick)
    east = np.asarray(sec.plane.xy(sec.fxs)[0], float) - 600_000.0
    assert (picks[(east > 0.0) & (east < 180.0)] == 1).all()
    assert (east[picks == 0] > 180.0).all()
    assert "joint 3-D ip-3d model and L1 2.5-D model" in sec.ip_words["charge"]


def test_a_joint_fit_s_recorded_weak_threshold_classes_the_hole(tmp_path):
    """A joint run that records its weakly chargeable threshold classes the hole's stretches by
    it; one written before records none, and half its chargeable threshold stands for it, as
    the package says."""

    from mining_pipeline.products.drill_package_ip import ip_reading_methods, quote_joint_models

    S, D, _sections, designs = _drawn(tmp_path / "recorded", joint_weak=4.0)
    quote_joint_models(D)
    near = designs["AR-02"]
    source = near["ip_sources"][-1]
    assert source.weak_recorded and source.weak == 4.0
    # What the hole should cut names a chargeable mineral only from the run's own chargeable
    # threshold, never the weakly chargeable one, and says chargeability alone cannot tell
    # sulphides from graphite or clay.
    assert not any("weakly chargeable from" in line for line in near["expect"])
    (said,) = [line for line in near["expect"] if line.startswith("Chargeable minerals")]
    assert "chargeable from 17.5 mV/V, its run's threshold" in said
    assert "barren pyrite, graphite and clay respond alike" in said
    # 5 mV/V is weakly chargeable from 4.0 mV/V, where half of 17.5 would call it low.
    charge = {item["statement"] for item in near["intervals"] if item["kind"] == "chargeability"}
    assert "joint 3-D ip-3d IP model, weakly chargeable" in charge
    assert not any("record no weakly chargeable" in item for item in ip_reading_methods(S))

    S, D, _sections, designs = _drawn(tmp_path / "before")
    quote_joint_models(D)
    source = designs["AR-02"]["ip_sources"][-1]
    assert not source.weak_recorded and source.weak == 8.75
    (said,) = [item for item in ip_reading_methods(S) if "record no weakly chargeable" in item]
    assert said.startswith("The runs of joint 3-D ip-3d were written before 20 November 2026")


def test_the_hole_data_and_facts_of_a_joint_hole_quote_the_joint_model(tmp_path):
    from mining_pipeline.engine.workflows.drill_package import execute

    out = tmp_path / "out"
    spec, run = _run(tmp_path, joint=True)
    execute(spec, run, out, area="Test", declination_date="2026-10-28", dpi=30, hole_data=True)
    facts = json.loads((out / FACTS).read_text("utf-8"))
    assert facts["joint_ip_quoted"] == {
        name: ["joint 3-D ip-3d"] for name in ("AR-01", "AR-02", "D-0003")
    }
    assert [item["model"] for item in facts["ip_stretches"]["AR-01"]] == [
        "L1 2.5-D IP model",
        "joint 3-D ip-3d IP model",
    ]
    assert facts["ip_left_out"] == []
    assert facts["ip_lines"][0]["decision_use"] == "eligible"
    assert facts["joint_ip_models"][0]["decision_use"] == "eligible"
    assert facts["joint_ip_models"][0]["fits"][0]["weakly_chargeable_mv_v"] is None
    assert any(item.startswith("Holes reading a joint") for item in facts["methods"])
    folder = out / "package" / "Hole_Data" / "AR-02"
    along = pd.read_csv(folder / "AR-02_Values_Along_Hole_2.5m.csv", encoding="utf-8-sig")
    assert set(along["IP line read"].dropna()) == {"joint 3-D ip-3d"}
    assert (folder / "IP_ip-3d_Joint_3D_Model_Cells_within_200m.csv").is_file()
    assert (folder / "IP_ip-3d_Joint_3D_Inversion_Record.json").is_file()
    assert not list(folder.glob("IP_L1_*"))
    # AR-01 reads both models, and its hole data holds both.
    folder = out / "package" / "Hole_Data" / "AR-01"
    along = pd.read_csv(folder / "AR-01_Values_Along_Hole_2.5m.csv", encoding="utf-8-sig")
    assert set(along["IP line read"].dropna()) == {"L1", "joint 3-D ip-3d"}
    assert list(folder.glob("IP_L1_*")) and list(folder.glob("IP_ip-3d_Joint_3D_*"))
