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
        pd.DataFrame({"line_id": [line_id], "r_ohm": [1.0]}).to_parquet(
            f"{base}_Data_v01.parquet", index=False
        )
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

    from mining_pipeline.core.ip.model_support import (
        BOUND_RELATIVE_TOLERANCE,
        at_bound,
        member_bounds,
    )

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
