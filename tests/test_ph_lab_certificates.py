"""Phases 07, 08 and 09 read laboratory certificates and judge CRMs by one policy.

Each phase used to discover, parse and reconcile SGS certificates its own way, so the same
archive gave three different answers: a revised certificate copy was adopted by Phase 07 but
made Phases 08 and 09 refuse the batch, one unreadable file stopped Phase 09 while the others
read on, and a journal's shorthand CRM code found its certificate in Phase 09 only.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from mining_pipeline.core.geochemistry import assay_lab
from mining_pipeline.phases.phase07_rock_chip_sampling import (
    Phase07DataError,
    Phase07RockChipSampling,
)
from mining_pipeline.phases.phase08_orientation_geochem import (
    Phase08DataError,
    Phase08OrientationGeochem,
)
from mining_pipeline.phases.phase09_soil_grid import Phase09DataError, Phase09SoilGrid

SAMPLES = [f"NU26-{index}-SS" for index in range(1, 11)]
PHASES = ("07", "08", "09")


def _certificate(path, sample_ids, *, value="1.25", reported="05-Jul-26", job=None):
    rows = [
        f'"{job or path.stem}      {len(sample_ids)}              42"',
        "Received 17-Jun-26,",
        f"Reported {reported},",
        '"260617-9","Au"',
        '"METHOD","FAA505"',
        '"LDETECTION","0.01"',
        '"UDETECTION","1000"',
        '"UNITS","PPM"',
        *(f'"{sample_id}",{value}' for sample_id in sample_ids),
    ]
    path.write_bytes(("\n".join(rows) + "\n").encode("cp1252"))
    return path


def _context(**config) -> Any:
    return SimpleNamespace(dry_run=False, config=SimpleNamespace(**config))


def _read(phase_id: str, root, ids):
    """One phase's laboratory read of ``root`` for a survey of ``ids``: (phase, results)."""

    survey = pd.DataFrame({"sample_id": ids})
    phase: Any
    if phase_id == "07":
        phase = Phase07RockChipSampling()
        ctx = _context(phase07_geochem_root=root, phase07_lab_roots=())
        certificates = phase._read_certificates(ctx, survey)
        results = (
            pd.concat([c.results for c in certificates], ignore_index=True)
            if certificates
            else None
        )
        return phase, results
    if phase_id == "08":
        phase = Phase08OrientationGeochem()
        ctx = _context(phase08_geochem_root=root)
    else:
        phase = Phase09SoilGrid()
        ctx = _context(phase09_lab_root=root)
    lab = phase._read_lab(ctx, survey)
    return phase, (lab.results if lab is not None else None)


@pytest.mark.parametrize("phase_id", PHASES)
def test_a_revised_certificate_copy_supersedes_the_earlier_one_in_every_phase(tmp_path, phase_id):
    _certificate(tmp_path / "UB100001.CSV", SAMPLES, value="1.25", reported="05-Jul-26")
    revised = tmp_path / "revised"
    revised.mkdir()
    _certificate(
        revised / "UB100001 (1).CSV", SAMPLES, value="1.30", reported="10-Jul-26", job="UB100001"
    )

    phase, results = _read(phase_id, tmp_path, SAMPLES)

    assert results is not None
    assert set(results.loc[results["analyte"].eq("Au"), "value_ppm"]) == {1.30}
    assert phase.ingest_failures() == ()
    assert any("superseded" in note for note in phase.pending_notes())


@pytest.mark.parametrize("phase_id", PHASES)
def test_an_unreadable_candidate_is_recorded_and_the_rest_are_read_in_every_phase(
    tmp_path, phase_id
):
    _certificate(tmp_path / "UB100001.CSV", SAMPLES)
    (tmp_path / "UB000001.CSV").write_text("not a certificate", encoding="utf-8")

    phase, results = _read(phase_id, tmp_path, SAMPLES)

    assert results is not None
    assert set(results["sample_id"]) == set(SAMPLES)
    failures = phase.ingest_failures()
    assert [failure.source.name for failure in failures] == ["UB000001.CSV"]
    assert failures[0].input_kind == "sgs_certificate"


@pytest.mark.parametrize("phase_id", PHASES)
def test_a_merged_convenience_copy_is_an_ingest_failure_in_every_phase(tmp_path, phase_id):
    """A merge of four jobs named after them is not a copy of the first job's certificate."""

    _certificate(tmp_path / "UB125476.CSV", SAMPLES)
    merged = tmp_path / "NU26_UB125476-UB125479_MERGED.csv"
    merged.write_bytes(b'"job"\r\na,b,c\r\n1,2,3\r\n4,5,6\r\n7,8,9\r\n1,2,3\r\n4,5,6\r\n7,8,9\r\n')

    phase, results = _read(phase_id, tmp_path, SAMPLES)

    assert results is not None and set(results["sample_id"]) == set(SAMPLES)
    assert [failure.source.name for failure in phase.ingest_failures()] == [merged.name]


@pytest.mark.parametrize("phase_id", PHASES)
def test_a_root_where_nothing_parses_stops_every_phase_with_the_failure_recorded(
    tmp_path, phase_id
):
    (tmp_path / "UB000001.CSV").write_text("not a certificate", encoding="utf-8")
    phase = {"07": Phase07RockChipSampling, "08": Phase08OrientationGeochem}.get(
        phase_id, Phase09SoilGrid
    )

    with pytest.raises((Phase07DataError, Phase08DataError, Phase09DataError), match="parse"):
        _read(phase_id, tmp_path, SAMPLES)
    del phase


def _certified_register(tmp_path, *, with_sheet: bool = True):
    path = tmp_path / "journal.xlsx"
    with pd.ExcelWriter(path) as writer:
        if with_sheet:
            pd.DataFrame(
                [
                    {
                        "CRM/Blank code": "OREAS 24d",
                        "Certified value": "Au 1.25 ppm",
                        "Tolerance / 2SD": "2SD: Au 1.20-1.30",
                        "Certificate No.": "COA-24d",
                    }
                ]
            ).to_excel(writer, sheet_name="03_QAQC_Эталон", index=False, startrow=4)
        else:
            pd.DataFrame({"note": ["no certified values"]}).to_excel(writer, index=False)
    return path


def _assess(phase_id: str, journal, controls: pd.DataFrame, certificate):
    """One phase's laboratory CRM assessment of ``controls`` (sample_id, code)."""

    phase: Any
    if phase_id == "07":
        phase = Phase07RockChipSampling()
        ctx = _context(phase07_journal_root=journal)
        journal_rows = controls.assign(control_kind="crm").rename(columns={"code": "qa_qc"})
        return phase, phase._crm_assessment(ctx, journal_rows, [certificate])
    if phase_id == "08":
        phase = Phase08OrientationGeochem()
        ctx = _context(phase08_journal_root=journal)
        soil = controls.assign(control_kind="crm").rename(columns={"code": "qa_qc"})
        return phase, phase._lab_crm_assessment(ctx, soil, certificate)
    phase = Phase09SoilGrid()
    ctx = _context(phase09_journal_root=journal)
    return phase, phase._crm_assessment(ctx, controls.assign(kind="crm"), certificate)


@pytest.mark.parametrize("phase_id", PHASES)
def test_a_shorthand_crm_code_finds_its_certificate_in_every_phase(tmp_path, phase_id):
    journal = _certified_register(tmp_path)
    certificate = assay_lab.read_sgs_certificate(
        _certificate(tmp_path / "UB100001.CSV", ["NU26-1-SS", "NU26-2-SS"])
    )
    controls = pd.DataFrame({"sample_id": ["NU26-2-SS"], "code": ["24d"]})

    _phase, assessment = _assess(phase_id, journal, controls, certificate)

    row = assessment.set_index("element").loc["Au"]
    assert row["code"] == "OREAS 24d"
    assert row["verdict"] == "PASS"


@pytest.mark.parametrize("phase_id", PHASES)
def test_a_journal_without_certified_values_is_a_stated_gap_in_every_phase(tmp_path, phase_id):
    journal = _certified_register(tmp_path, with_sheet=False)
    certificate = assay_lab.read_sgs_certificate(
        _certificate(tmp_path / "UB100001.CSV", ["NU26-1-SS", "NU26-2-SS"])
    )
    controls = pd.DataFrame({"sample_id": ["NU26-2-SS"], "code": ["24d"]})

    phase, assessment = _assess(phase_id, journal, controls, certificate)

    assert assessment is None
    assert phase.ingest_failures() == ()
    assert any("certified" in note.casefold() for note in phase.pending_notes())
