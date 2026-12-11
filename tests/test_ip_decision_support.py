"""An electrical model that missed its fit or lost its DOI stays drawable but supports no decision."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip.model_support import electrical_model_support
from tests.helpers.ip import _write_ip3d_scope

EPSG = 32649
PREFIX = "XV_Test"
DOI_REASON = "Conductivity background did not achieve the configured fit target."


def _metadata(dc="FIT_TARGET_REACHED", ip="FIT_TARGET_REACHED", *, doi="computed") -> dict:
    pair = {"usable": True, "method": "reference pair"}
    records = {
        "computed": {"dc": pair, "ip": pair},
        "failed": {
            "dc": pair,
            "ip": {"usable": False, "method": "reference pair", "reason": DOI_REASON},
        },
        "disabled": {
            "dc": {"usable": False, "method": "not computed"},
            "ip": {"usable": False, "method": "not computed"},
        },
    }
    return {
        "dc": {"status": dc, "normalised_rms": 1.0},
        "ip": {"status": ip, "normalised_rms": 1.0},
        "settings": {"doi": doi != "disabled"},
        "depth_of_investigation": {**records[doi], "threshold": 0.4},
    }


@pytest.mark.parametrize(
    ("metadata", "use", "doi_state"),
    [
        (_metadata(), "eligible", "computed"),
        (_metadata(doi="disabled"), "eligible", "disabled"),
        (_metadata(dc="ITERATION_LIMIT", doi="failed"), "diagnostic_only", "failed"),
        (_metadata(ip="MISFIT_ABOVE_TARGET"), "diagnostic_only", "computed"),
        (_metadata(doi="failed"), "diagnostic_only", "failed"),
        ({"dc": {}, "ip": {}}, "diagnostic_only", "unrecorded"),
    ],
)
def test_decision_use_follows_the_models_own_fit_and_doi_record(metadata, use, doi_state):
    support = electrical_model_support(metadata)
    assert (support.decision_use, support.doi_state) == (use, doi_state)


def test_the_basis_names_every_reason_a_model_is_diagnostic_only():
    support = electrical_model_support(_metadata(dc="ITERATION_LIMIT", doi="failed"))
    assert "DC fit ITERATION_LIMIT" in support.decision_basis
    assert DOI_REASON in support.decision_basis
    assert support.fit_status == "DC ITERATION_LIMIT; IP FIT_TARGET_REACHED"
    disabled = electrical_model_support(_metadata(doi="disabled"))
    assert "not assessed" in disabled.decision_basis


@pytest.mark.parametrize(
    ("metadata", "use", "doi_state"),
    [
        (_metadata(), "eligible", "computed"),
        # The chargeability fit and its DOI do not bear on the resistivity's own bodies.
        (_metadata(ip="MISFIT_ABOVE_TARGET"), "eligible", "computed"),
        (_metadata(doi="failed"), "eligible", "computed"),
        (_metadata(doi="disabled"), "eligible", "disabled"),
        (_metadata(dc="ITERATION_LIMIT"), "diagnostic_only", "computed"),
        ({"dc": {}, "ip": {}}, "diagnostic_only", "unrecorded"),
    ],
)
def test_a_conductor_is_judged_on_the_conductivity_fit_and_dc_doi_alone(metadata, use, doi_state):
    from mining_pipeline.core.body_model_support import body_model_support
    from mining_pipeline.core.ip.model_support import resistivity_model_support

    support = resistivity_model_support(metadata)
    assert (support.decision_use, support.doi_state) == (use, doi_state)
    assert support.fit_status.startswith("DC ") and "IP" not in support.fit_status
    for quantity in ("conductivity", "resistivity"):
        assert body_model_support(metadata, quantity) == support
    if use == "eligible" and doi_state == "computed":
        assert "resistivity judged against its reference-model DOI" in support.decision_basis
    # The chargeability's own bodies still answer to both fits.
    assert body_model_support(metadata, "chargeability") == electrical_model_support(metadata)


def test_a_conductor_names_the_dc_doi_it_lost():
    from mining_pipeline.core.ip.model_support import resistivity_model_support

    metadata = _metadata()
    metadata["depth_of_investigation"]["dc"] = {
        "usable": False,
        "method": "reference pair",
        "reason": DOI_REASON,
    }
    support = resistivity_model_support(metadata)
    assert (support.decision_use, support.doi_state) == ("diagnostic_only", "failed")
    assert "DC DOI was requested but is unusable" in support.decision_basis
    assert DOI_REASON in support.decision_basis
    sensitivity = _metadata()
    sensitivity["depth_of_investigation"]["basis"] = {"dc": "sensitivity", "ip": "sensitivity"}
    assert "resistivity judged against its sensitivity DOI" in (
        resistivity_model_support(sensitivity).decision_basis
    )


def _legacy(dc_phi: float, dc_target: float, ip_phi: float, ip_target: float) -> dict:
    """A record from before fit statuses: misfits and targets only, one resistivity DOI."""

    return {
        "dc": {"phi_d": dc_phi, "target_phi_d": dc_target, "normalised_rms": 1.0},
        "ip": {"phi_d": ip_phi, "target_phi_d": ip_target, "normalised_rms": 1.0},
        "depth_of_investigation": {
            "method": "two smooth resistivity inversions with reference models",
            "threshold": 0.4,
            "constrained_fraction_of_core": 0.41,
        },
    }


def test_a_record_written_before_fit_statuses_is_judged_by_its_own_misfit_and_target():
    """The delivered ZN-L6 and ZN-L5 records, by their recorded numbers."""

    reached = electrical_model_support(_legacy(525.4, 802, 592.0, 802))
    assert reached.decision_use == "eligible"
    assert reached.doi_state == "resistivity_only"
    assert "derived from the recorded misfit" in reached.fit_status
    assert "only a resistivity DOI" in reached.decision_basis

    missed = electrical_model_support(_legacy(2134.3, 804, 629.5, 804))
    assert missed.decision_use == "diagnostic_only"
    assert "DC fit MISFIT_ABOVE_TARGET" in missed.decision_basis

    blank = electrical_model_support({"dc": {"phi_d": None}, "ip": {}})
    assert blank.fit_status == "DC UNRECORDED; IP UNRECORDED"


def test_a_refused_reference_pair_names_the_reference_that_failed():
    metadata = _metadata()
    metadata["depth_of_investigation"]["ip"] = {
        "usable": False,
        "method": "reference pair",
        "runs": {"low": {"status": "FIT_TARGET_REACHED"}, "high": {"status": "ITERATION_LIMIT"}},
    }
    support = electrical_model_support(metadata)
    assert support.decision_use == "diagnostic_only"
    assert "high reference ITERATION_LIMIT" in support.decision_basis


def _held(quantity: str, held: int, total: int) -> dict:
    """A record whose ``quantity`` fit (``dc`` or ``ip``) held ``held`` of ``total`` core cells."""

    metadata = _metadata()
    metadata[quantity]["held_at_bound"] = {
        "tolerance": 0.05,
        "held_core_cells": held,
        "total_core_cells": total,
    }
    return metadata


def test_a_model_with_much_of_its_core_held_at_a_bound_is_diagnostic_only_for_that_quantity():
    """Nudengiin Khar Line-5: 60 of its section's 749 core cells sat at the 500 mV/V ceiling,
    and the section reached its fit target and was recorded eligible."""

    from mining_pipeline.core.ip.model_support import (
        HELD_CORE_SHARE_LIMIT,
        resistivity_model_support,
    )

    assert HELD_CORE_SHARE_LIMIT == 0.05
    line_5 = _held("ip", 60, 749)
    support = electrical_model_support(line_5)
    assert support.decision_use == "diagnostic_only"
    assert support.fit_status == "DC FIT_TARGET_REACHED; IP FIT_TARGET_REACHED"
    assert "chargeability held at a bound in 8.0% of its core cells (60 of 749" in (
        support.decision_basis
    )
    # The resistivity is another quantity: its bodies answer to its own held cells.
    assert resistivity_model_support(line_5).eligible
    # The limit itself is still eligible: more than the share is not.
    assert electrical_model_support(_held("ip", 50, 1000)).eligible
    assert not electrical_model_support(_held("ip", 51, 1000)).eligible

    # A quarter of the core at a resistivity bound is recorded and judges neither quantity:
    # resistive rock sits at the ceiling without the readings being misfitted, and a held cell
    # is kept out of every conductor and resistor body one by one.
    ceiling = _held("dc", 250, 1000)
    assert electrical_model_support(ceiling).eligible
    assert resistivity_model_support(ceiling).eligible
    # A record written before the count existed says nothing of it and is judged as it was.
    assert electrical_model_support(_metadata()).eligible
    assert resistivity_model_support(_metadata()).eligible


def test_a_fit_records_the_core_cells_it_held_at_each_bound_it_was_given():
    import math

    from mining_pipeline.core.ip.contracts import InversionSettings
    from mining_pipeline.core.ip.inversion import ElectricalModels
    from mining_pipeline.core.ip.model_support import resistivity_model_support
    from mining_pipeline.core.ip.results import inversion_metadata
    from mining_pipeline.core.ip.solvers import FitResult

    settings = InversionSettings()
    # Ten cells, the first eight the core: one core cell at the resistivity ceiling and one
    # padding cell at its floor; two core cells at the chargeability ceiling and one at zero,
    # which is physics and no chosen limit.
    sigma = np.full(10, 0.01)
    sigma[0], sigma[9] = settings.conductivity_min, settings.conductivity_max
    eta = np.full(10, 0.01)
    eta[[1, 2]], eta[3] = settings.eta_upper, 0.0
    reached = {"status": "FIT_TARGET_REACHED", "normalised_rms": 1.0}
    log_bounds = [math.log(settings.conductivity_min), math.log(settings.conductivity_max)]
    models = ElectricalModels(
        dc=FitResult(np.log(sigma), np.zeros(1), np.ones(10), {**reached, "bounds": log_bounds}),
        ip=FitResult(
            eta,
            np.zeros(1),
            np.ones(10),
            {**reached, "bounds": [0.0, settings.eta_upper], "reference_min": 0.005},
        ),
        sparse_ip=None,
        dc_doi=np.zeros(10),
        ip_doi=np.zeros(10),
        doi_metadata={"dc": {"usable": True}, "ip": {"usable": True}},
        dc_uncertainty=np.ones(1),
        ip_uncertainty=np.ones(1),
        dc_floor=0.1,
    )
    core = np.arange(10) < 8

    record = inversion_metadata(models, settings, 100.0, core, np.ones(10))

    assert record["dc"]["held_at_bound"] == {
        "bounds_ohm_m": pytest.approx([0.1, 1e5]),
        "tolerance": 0.05,
        "held_core_cells": 1,
        "total_core_cells": 8,
    }
    assert record["ip"]["held_at_bound"] == {
        "bounds_mv_v": pytest.approx([500.0]),
        "tolerance": 0.05,
        "held_core_cells": 2,
        "total_core_cells": 8,
    }
    chargeability = electrical_model_support(record)
    assert chargeability.decision_use == "diagnostic_only"
    assert "25.0% of its core cells (2 of 8" in chargeability.decision_basis
    # The resistivity's count is recorded and judges nothing.
    assert resistivity_model_support(record).eligible


def test_a_3d_model_that_missed_its_fit_keeps_its_bodies_but_not_their_decision_use(tmp_path):
    from mining_pipeline.core.interpretation import target_table

    failed = _write_ip3d_scope(
        tmp_path / "failed",
        _metadata(dc="ITERATION_LIMIT", doi="failed"),
        doi_value=float("nan"),
    )
    passed = _write_ip3d_scope(tmp_path / "passed", _metadata(), doi_value=0.1)

    failed_targets, _masks, _lattices, failed_facts = target_table.ip3d_targets(failed)
    passed_targets, _masks, _lattices, passed_facts = target_table.ip3d_targets(passed)

    assert failed_targets, "a failed fit must still be drawable"
    assert passed_targets
    assert {t.decision_use for t in failed_targets} == {"diagnostic_only"}
    assert {t.doi_state for t in failed_targets} == {"failed"}
    assert all("DC fit ITERATION_LIMIT" in t.decision_basis for t in failed_targets)
    assert {t.decision_use for t in passed_targets} == {"eligible"}
    # No DOI mask was applied to the failed model, so its level basis must not claim one.
    assert all("DOI <=" not in t.level_basis for t in failed_targets)
    assert all("DOI <= 0.4" in t.level_basis for t in passed_targets)
    assert failed_facts["IP_3D:IP3D"]["model_support"]["decision_use"] == "diagnostic_only"
    assert failed_facts["IP_3D:IP3D"]["doi_applied"] is False
    assert passed_facts["IP_3D:IP3D"]["doi_applied"] is True
    row = target_table.target_row(failed_targets[0])
    assert row["decision_use"] == "diagnostic_only" and row["fit_status"].startswith("DC ")


def _section_cells(line_id: str, *, northing: float, doi: float) -> pd.DataFrame:
    along = np.arange(5.0, 400.0, 10.0)
    elevation = np.arange(605.0, 700.0, 10.0)
    a, z = np.meshgrid(along, elevation)
    a, z = a.ravel(), z.ravel()
    chargeability = np.where((a > 150) & (a < 250) & (z > 640) & (z < 680), 20.0, 2.0)
    return pd.DataFrame(
        {
            "line_id": line_id,
            "along_m": a,
            "elevation_m": z,
            "depth_m": 700.0 - z,
            "cell_m": 10.0,
            "resistivity_ohm_m": 100.0,
            "chargeability_mv_v": chargeability,
            "doi_index": doi,
            "in_core": True,
            "easting": 600_000.0 + a,
            "northing": northing,
        }
    )


def _write_section_collection(root: Path, lines: dict[str, tuple[str, dict, float, float]]) -> Path:
    """A delivered 2.5-D collection; ``lines`` maps line id to (file stem, metadata, northing, doi)."""

    import geopandas as gpd
    from shapely.geometry import LineString

    root.mkdir(parents=True)
    rows = []
    for line_id, (stem, metadata, northing, doi) in lines.items():
        base = root / f"{PREFIX}_Phase11_IP_Inversion_{stem}"
        _section_cells(line_id, northing=northing, doi=doi).to_parquet(
            f"{base}_Model_v01.parquet", index=False
        )
        # One pole-pole reading between electrodes at either end of the section's cells.
        pd.DataFrame(
            {
                "line_id": [line_id],
                "r_ohm": [1.0],
                "x_a": [0.0],
                "x_m": [400.0],
                "x_b": [99999.99],
                "x_n": [99999.99],
                "remote_b": [True],
                "remote_n": [True],
                "use_ip": [True],
            }
        ).to_parquet(f"{base}_Data_v01.parquet", index=False)
        Path(f"{base}_Metadata_v01.json").write_text(
            json.dumps(
                {
                    **metadata,
                    "line_id": line_id,
                    "array": "pole-pole",
                    "chargeable_zones": {"threshold_mv_v": 10.0, "count": 1},
                }
            ),
            encoding="utf-8",
        )
        rows.append(
            {
                "line_id": line_id,
                "array": "pole-pole",
                "readings": 1,
                "chargeable_threshold_mv_v": 10.0,
                "geometry": LineString([(600_000.0, northing), (600_400.0, northing)]),
            }
        )
    gpd.GeoDataFrame(rows, geometry="geometry", crs=f"EPSG:{EPSG}").to_file(  # ty: ignore[no-matching-overload]
        root / f"{PREFIX}_Phase11_IP_Inversion_v01.gpkg", layer="ip_inversion_line", driver="GPKG"
    )
    return root


def test_section_targets_carry_each_lines_own_fit_state_and_resolve_any_line_id(tmp_path):
    """The writer names files by its own token, so a line id with a space must still resolve."""

    from mining_pipeline.core.interpretation import target_table

    root = _write_section_collection(
        tmp_path / "deliverables",
        {
            "ZN-L8": ("ZN_L8", _metadata(dc="ITERATION_LIMIT", doi="failed"), 5_000_000.0, np.nan),
            "ZN L9": ("ZN_L9", _metadata(), 5_000_300.0, 0.1),
        },
    )

    processing = target_table._section_processing_for(root, PREFIX)
    targets, cells, geometry = processing.targets, processing.cells, processing.geometry

    by_line = {line: [t for t in targets if t.line_id == line] for line in ("ZN-L8", "ZN L9")}
    assert all(by_line.values()), "every delivered line yields its zone"
    assert set(geometry) == {"ZN-L8", "ZN L9"}
    assert set(cells) == {t.target_id for t in targets}
    assert {t.decision_use for t in by_line["ZN-L8"]} == {"diagnostic_only"}
    assert {t.decision_use for t in by_line["ZN L9"]} == {"eligible"}
    assert all(t.doi_state == "failed" for t in by_line["ZN-L8"])


def _line(line_id: str, metadata: dict, *, easting: float, northing: float):
    from mining_pipeline.core.ip.contracts import LineInversion

    zones = pd.DataFrame(
        [
            {
                "zone_id": f"{line_id}-IP01",
                "line_id": line_id,
                "easting": easting,
                "northing": northing,
                "depth_from_m": 40.0,
                "chargeability_max_mv_v": 25.0,
            }
        ]
    )
    return LineInversion(
        line_id=line_id,
        array="pole-pole",
        readings=pd.DataFrame(),
        cells=pd.DataFrame(),
        zones=zones,
        metadata=metadata,
    )


@pytest.mark.parametrize("threshold", [0.0, 1.0, -0.1, float("nan")])
def test_invalid_ip_doi_threshold_is_not_assessed_as_supported(threshold):
    from mining_pipeline.core.ip.model_support import electrical_cell_support

    metadata = _metadata()
    metadata["depth_of_investigation"]["threshold"] = threshold
    frame = _section_cells("L1", northing=5_000_000.0, doi=0.0)
    assert not electrical_cell_support(frame, metadata).any()


def test_section_support_fraction_uses_the_recorded_threshold(tmp_path):
    from mining_pipeline.core.interpretation import target_table

    root = _write_section_collection(
        tmp_path / "deliverables", {"L1": ("L1", _metadata(), 5_000_000.0, 0.3)}
    )
    processing = target_table._section_processing_for(root, PREFIX)
    targets, cells = processing.targets, processing.cells
    assert targets and all(target.doi_constrained_fraction == 1.0 for target in targets)
    assert all(frame["decision_supported"].all() for frame in cells.values())


def test_section_cells_past_the_electrodes_or_at_a_bound_support_no_decision(tmp_path):
    """The table reads a section's decision support by the drill calculation's rules: a zone's
    cells past the end electrodes or held at a bound the inversion was given support nothing."""

    import math

    from mining_pipeline.core.interpretation import target_table

    metadata = _metadata()
    metadata["dc"]["bounds"] = [math.log(1e-5), math.log(10.0)]
    metadata["ip"]["bounds"] = [0.0, 0.5]
    root = _write_section_collection(
        tmp_path / "deliverables", {"L1": ("L1", metadata, 5_000_000.0, 0.1)}
    )
    base = root / f"{PREFIX}_Phase11_IP_Inversion_L1"
    # Electrodes 25 m apart from 50 to 200 m along. The chargeable zone runs from 155 to 245 m
    # along, so its cells from 205 m on lie past the end electrode, where none stood.
    pd.DataFrame(
        {
            "line_id": "L1",
            "r_ohm": 1.0,
            "x_a": [50.0, 125.0],
            "x_m": [125.0, 200.0],
            "x_b": 99999.99,
            "x_n": 99999.99,
            "remote_b": True,
            "remote_n": True,
            "use_ip": True,
        }
    ).to_parquet(f"{base}_Data_v01.parquet", index=False)
    model = pd.read_parquet(f"{base}_Model_v01.parquet")
    # One zone cell at the resistivity floor, one at the chargeability ceiling, both inside the
    # electrode span.
    floor = ((model.along_m == 165.0) & (model.elevation_m == 655.0)).to_numpy()
    ceiling = ((model.along_m == 185.0) & (model.elevation_m == 665.0)).to_numpy()
    model.loc[floor, "resistivity_ohm_m"] = 0.1
    model.loc[ceiling, "chargeability_mv_v"] = 500.0
    model.to_parquet(f"{base}_Model_v01.parquet", index=False)

    processing = target_table._section_processing_for(root, PREFIX)
    (zone,) = processing.cells.values()
    outside = ~zone.along_m.between(50.0, 200.0)
    held = ((zone.along_m == 165.0) & (zone.elevation_m == 655.0)) | (
        (zone.along_m == 185.0) & (zone.elevation_m == 665.0)
    )
    assert outside.any() and (~outside).any() and held.sum() == 2
    assert not zone.loc[outside | held, "decision_supported"].any()
    assert zone.loc[~(outside | held), "decision_supported"].all()


def test_3d_ip_target_extraction_honors_the_persisted_horizontal_core(tmp_path):
    import pyvista as pv

    from mining_pipeline.core.interpretation import target_table

    root = _write_ip3d_scope(tmp_path / "scope", _metadata(), doi_value=0.1)
    model_path = root / "inversion/IP_3D/IP_3D_Chargeability_Model_v01.vtu"
    model = pv.read(model_path)
    model.cell_data["in_core"] = np.zeros(model.n_cells)
    model.save(model_path)
    targets, _masks, _lattices, _facts = target_table.ip3d_targets(root)
    assert not targets, "padding outside the persisted electrode footprint is not a target"


@pytest.mark.parametrize("threshold", [None, 0.0, 1.0, 1.2, -0.1, float("nan")])
def test_3d_ip_invalid_recorded_doi_threshold_keeps_diagnostics_without_decision_use(
    tmp_path, threshold
):
    from mining_pipeline.core.interpretation import target_table

    metadata = _metadata()
    metadata["depth_of_investigation"]["threshold"] = threshold
    root = _write_ip3d_scope(tmp_path / "scope", metadata, doi_value=0.1)
    targets, _masks, _lattices, facts = target_table.ip3d_targets(root)
    assert targets
    assert all(target.decision_use == "diagnostic_only" for target in targets)
    assert all("threshold" in target.decision_basis for target in targets)
    assert not facts["IP_3D:IP3D"]["doi_applied"]


@pytest.mark.parametrize("threshold", [None, 1.2, float("nan")])
def test_2d_ip_invalid_recorded_doi_threshold_is_truthfully_unassessed(tmp_path, threshold):
    from mining_pipeline.core.interpretation import target_table

    metadata = _metadata()
    metadata["depth_of_investigation"]["threshold"] = threshold
    root = _write_section_collection(
        tmp_path / "deliverables", {"L1": ("L1", metadata, 5_000_000.0, 0.1)}
    )
    processing = target_table._section_processing_for(root, PREFIX)
    targets, cells = processing.targets, processing.cells
    assert targets
    assert all(
        target.decision_use == "diagnostic_only" and np.isnan(target.doi_constrained_fraction)
        for target in targets
    )
    assert all(not frame.decision_supported.any() for frame in cells.values())


def test_legacy_resistivity_doi_does_not_claim_ip_zone_depth_support(tmp_path):
    from mining_pipeline.core.interpretation import target_table

    metadata = _legacy(100.0, 100.0, 100.0, 100.0)
    root = _write_section_collection(
        tmp_path / "deliverables", {"L1": ("L1", metadata, 5_000_000.0, 0.1)}
    )
    processing = target_table._section_processing_for(root, PREFIX)
    targets, cells = processing.targets, processing.cells
    assert targets
    assert all(
        target.doi_state == "resistivity_only" and np.isnan(target.doi_constrained_fraction)
        for target in targets
    )
    assert all(not frame.decision_supported.any() for frame in cells.values())


def test_the_measured_span_runs_between_the_electrodes_of_the_chargeability_readings():
    from mining_pipeline.core.ip.model_support import chargeability_electrode_span

    readings = pd.DataFrame(
        {
            "x_a": [-100.0, 0.0, 300.0],
            "x_m": [-50.0, 150.0, 400.0],
            "x_b": [99999.99, 50.0, 99999.99],
            "x_n": [99999.99, 200.0, 99999.99],
            "remote_b": [True, False, True],
            "remote_n": [True, False, True],
            "use_ip": [True, True, False],
        }
    )
    # Remote electrodes stand nowhere on the line, and the reading at 300-400 m has no
    # chargeability.
    assert chargeability_electrode_span(readings) == (-100.0, 200.0)
    with pytest.raises(ValueError, match="no reading carries"):
        chargeability_electrode_span(readings.assign(use_ip=False))


def test_a_member_is_held_at_the_bounds_its_own_fits_record():
    import math

    from mining_pipeline.core.ip.model_support import at_bound, member_bounds
    from mining_pipeline.core.model_support import BOUND_RELATIVE_TOLERANCE

    record = {
        "dc_fit": {"bounds": [math.log(1e-5), math.log(10.0)]},
        "ip_fit": {"bounds": [0.0, 0.5]},
    }
    bounds = member_bounds(record)
    assert bounds is not None
    # The fits bound the log of conductivity and the chargeability in V/V; zero chargeability is
    # the physical floor, not a chosen limit.
    assert bounds.resistivity_ohm_m == pytest.approx((0.1, 1e5))
    assert bounds.chargeability_mv_v == pytest.approx((500.0,))
    raised = member_bounds({**record, "ip_fit": {"bounds": [0.002, 0.5]}})
    assert raised is not None and raised.chargeability_mv_v == pytest.approx((2.0, 500.0))
    assert member_bounds({"dc_fit": {}, "ip_fit": {"bounds": [0.0, 0.5]}}) is None
    assert member_bounds({"accepted": True}) is None
    inside = 1.0 + 0.9 * BOUND_RELATIVE_TOLERANCE
    outside = 1.0 + 1.1 * BOUND_RELATIVE_TOLERANCE
    resistivity = [0.1, 0.1 * inside, 0.1 * outside, 300.0, 1e5 / inside, 1e5 / outside]
    held = [True, True, False, False, True, False]
    assert at_bound(resistivity, bounds.resistivity_ohm_m).tolist() == held
    # A cell at zero chargeability is the readings asking for none, so only the ceiling holds.
    chargeability = [0.0, 0.3, 470.0, 499.0]
    assert at_bound(chargeability, bounds.chargeability_mv_v).tolist() == [
        False,
        False,
        False,
        True,
    ]


def test_electrical_and_magnetic_fits_are_held_at_their_bounds_by_one_rule():
    """A DC/IP model and a magnetic model judge a value against a bound with the same tolerance;
    they differ only in which bounds count (a floor of zero is no limit for either, and only a
    magnetic ceiling of zero, a relative tolerance being none there, takes a tolerance in SI)."""

    from mining_pipeline.core.ip.model_support import at_bound
    from mining_pipeline.core.magnetics.model_quality import ZERO_BOUND_TOLERANCE_SI, held_at_bounds
    from mining_pipeline.core.model_support import BOUND_RELATIVE_TOLERANCE

    inside = 1.0 + 0.99 * BOUND_RELATIVE_TOLERANCE
    outside = 1.0 + 1.01 * BOUND_RELATIVE_TOLERANCE
    values = np.array([0.5, 0.5 * inside, 0.5 * outside, 0.3, 0.02, 0.02 / inside, np.nan])
    electrical = at_bound(values, (0.02, 0.5))
    magnetic = held_at_bounds(values, 0.02, 0.5)
    assert electrical.tolist() == magnetic.tolist() == [True, True, False, False, True, True, False]
    # An unbounded side holds nothing, however far the values lie.
    assert not at_bound(values, (np.inf, -np.inf)).any()
    assert not held_at_bounds(values, -np.inf, np.inf).any()
    near_zero = np.array([0.0, 0.5 * ZERO_BOUND_TOLERANCE_SI, 2 * ZERO_BOUND_TOLERANCE_SI])
    assert held_at_bounds(near_zero, -1.0, 0.0).tolist() == [True, True, False]
    assert at_bound(near_zero, (0.0,)).tolist() == [True, False, False]


def _ijk(model) -> list[np.ndarray]:
    """Each cell's column, row and layer index in a model written by ``_write_ip3d_scope``."""

    centres = np.asarray(model.cell_centers().points, dtype=float)
    return [
        np.floor((centres[:, axis] - model.bounds[2 * axis]) / 25.0).astype(int)
        for axis in range(3)
    ]


def _masked_cells(masks, lattice, model) -> np.ndarray:
    """The model cells under any target's mask, on the lattice ``(origin, cell, shape)``."""

    origin, cell, shape = lattice
    centres = np.asarray(model.cell_centers().points, dtype=float)
    index = np.floor((centres - np.asarray(origin)) / cell).astype(int)
    inside = ((index >= 0) & (index < np.asarray(shape)[::-1])).all(axis=1)
    covered = np.zeros(model.n_cells, dtype=bool)
    for mask in masks.values():
        covered[inside] |= mask[index[inside, 2], index[inside, 1], index[inside, 0]]
    return covered


def test_3d_ip_targets_leave_out_the_cells_the_run_marked_held_and_count_them(tmp_path):
    import pyvista as pv

    from mining_pipeline.core.interpretation import target_table
    from mining_pipeline.core.interpretation.section_cells import (
        CHARGEABILITY_AT_BOUND,
        RESISTIVITY_AT_BOUND,
    )

    root = _write_ip3d_scope(tmp_path / "scope", _metadata(), doi_value=0.1)
    _targets, _masks, _lattices, facts = target_table.ip3d_targets(root)
    # A model written before the runs marked their held cells sets none aside.
    assert facts["IP_3D:IP3D"]["cells_set_aside"] is None
    model_path = root / "inversion/IP_3D/IP_3D_Chargeability_Model_v01.vtu"
    model = pv.read(model_path)
    i, j, k = _ijk(model)
    hot = (i >= 2) & (i < 6) & (j >= 2) & (j < 6) & (k >= 1) & (k < 3)
    # The chargeable block's east column sits at the chargeability ceiling and its west column at
    # a resistivity bound: values the bounds set, which say nothing of the ground.
    ceiling, limit = hot & (i == 5), hot & (i == 2)
    model.cell_data[CHARGEABILITY_AT_BOUND] = ceiling.astype(float)
    model.cell_data[RESISTIVITY_AT_BOUND] = limit.astype(float)
    model.save(model_path)
    targets, masks, lattices, facts = target_table.ip3d_targets(root)
    assert facts["IP_3D:IP3D"]["cells_set_aside"] == {
        "at_resistivity_bound": 8,
        "at_chargeability_bound": 8,
    }
    assert facts["IP_3D:IP3D"]["octree_cells_interpretable"] == model.n_cells - 16
    assert targets
    covered = _masked_cells(masks, lattices["IP_3D:IP3D"], model)
    assert covered[hot & ~ceiling & ~limit].all() and not covered[ceiling | limit].any()


def test_3d_ip_targets_read_a_model_of_two_chargeability_fits_fit_by_fit(tmp_path):
    import pyvista as pv

    from mining_pipeline.core.interpretation import target_table
    from mining_pipeline.core.ip.contracts import CHARGEABILITY_GROUP_FIELD

    metadata = {
        **_metadata(),
        "chargeability_groups": [
            {"group": 1, "scope": "IP_3D", "lines": ["T1"], "chargeable_threshold_mv_v": 5.0},
            {"group": 2, "scope": "IP_3D_2", "lines": ["T2"], "chargeable_threshold_mv_v": 50.0},
        ],
    }
    root = _write_ip3d_scope(tmp_path / "scope", metadata, doi_value=0.1)
    meta_path = root / "inversion/IP_3D/IP_3D_Inversion_Metadata_v01.json"
    document = json.loads(meta_path.read_text(encoding="utf-8"))
    document["lines"] = [{"line_id": "T1"}, {"line_id": "T2"}]
    meta_path.write_text(json.dumps(document), encoding="utf-8")
    model_path = root / "inversion/IP_3D/IP_3D_Chargeability_Model_v01.vtu"
    model = pv.read(model_path)
    i, j, k = _ijk(model)
    # The west half is the first fit's ground and the east half the second's, each with a
    # chargeable block of its own; the second fit's window reads ten times the first's values.
    fit = np.where(i < 4, 1.0, 2.0)
    block = (j >= 2) & (j < 6) & (k >= 1) & (k < 3) & np.isin(i, (1, 2, 5, 6))
    values = np.where(block, 10.0, 1.0) * np.where(fit == 2, 10.0, 1.0)
    model.cell_data[CHARGEABILITY_GROUP_FIELD] = fit
    model.cell_data["chargeability_mv_v"] = values + 0.001 * np.arange(model.n_cells)
    model.save(model_path)
    targets, _masks, lattices, facts = target_table.ip3d_targets(root)
    assert set(lattices) == {"IP_3D:IP3D", "IP_3D:IP3D2"}
    first, second = facts["IP_3D:IP3D"], facts["IP_3D:IP3D2"]
    # Each fit is read as a model of its own: its own cells, threshold, lines and scope.
    assert first["octree_cells_finite"] == second["octree_cells_finite"] == model.n_cells // 2
    assert (first["chargeable_threshold_mv_v"], second["chargeable_threshold_mv_v"]) == (5.0, 50.0)
    assert (first["lines"], second["lines"]) == (["T1"], ["T2"])
    assert second["chargeability_scope"] == "IP_3D_2"
    assert {target.target_id.split("-")[0] for target in targets} == {"IP3D", "IP3D2"}
    assert all(target_table.is_ip3d_target(target.target_id) for target in targets)
    assert {target.acquisition_ids for target in targets} == {("IP:T1",), ("IP:T2",)}
