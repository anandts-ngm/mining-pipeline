"""Electrode QC follows the coordinates used by the forward problem."""

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip.contracts import InversionSettings
from mining_pipeline.core.ip.quality import assess_readings
from mining_pipeline.core.ip.reciprocity import reciprocal_diagnostics


def located_readings():
    rows = []
    for reading in range(2):
        row = {
            "reading": reading,
            "r_ohm": 2.0,
            "m_mv_v": 10.0,
            "remote_b": False,
            "remote_n": False,
        }
        for end, position in zip("abmn", (0.0, 10.0, 30.0, 40.0), strict=True):
            row.update(
                {
                    f"x_{end}": position,
                    f"y_{end}": 0.0,
                    f"z_{end}": 0.0,
                    f"e_{end}": 500000.0 + position,
                    f"n_{end}": 5400000.0,
                    f"z_{end}_terrain": 900.0,
                }
            )
        rows.append(row)
    return pd.DataFrame(rows)


@pytest.mark.parametrize(
    "first,second", [tuple(pair) for pair in ("ab", "am", "an", "bm", "bn", "mn")]
)
def test_coincident_mapped_electrodes_are_excluded_even_when_chainages_differ(first, second):
    frame = located_readings()
    for template in ("e_{}", "n_{}", "z_{}_terrain"):
        frame.loc[1, template.format(second)] = frame.loc[1, template.format(first)]
    result = assess_readings(frame, InversionSettings())
    assert result.use_dc.tolist() == [True, False]
    assert result.use_ip.tolist() == [True, False]
    assert result.loc[1, "qc_reason"] == "coincident_electrodes"
    assert frame.loc[1, f"x_{first}"] != frame.loc[1, f"x_{second}"]
    assert "use_dc" not in frame


def test_missing_mapped_positions_do_not_fall_back_to_local_chainages():
    frame = located_readings()
    frame.loc[1, "e_m"] = np.nan
    result = assess_readings(frame, InversionSettings())
    assert result.use_dc.tolist() == [True, False]
    with pytest.raises(ValueError, match="mapped electrode"):
        assess_readings(frame.drop(columns="n_a"), InversionSettings())


def test_remote_electrodes_do_not_create_false_collisions():
    frame = located_readings()
    frame[["remote_b", "remote_n"]] = True
    for end in "bn":
        frame[f"e_{end}"] = frame.e_a
        frame[f"n_{end}"] = frame.n_a
        frame[f"z_{end}_terrain"] = frame.z_a_terrain
    result = assess_readings(frame, InversionSettings())
    assert result.use_dc.all() and result.use_ip.all()


def test_a_reading_cannot_be_its_own_reciprocal():
    frame = located_readings().iloc[:1].copy()
    frame[["remote_b", "remote_n"]] = True
    for template in ("e_{}", "n_{}", "z_{}_terrain"):
        frame[template.format("m")] = frame[template.format("a")]
    rows, summary = reciprocal_diagnostics(frame)
    assert not rows.has_dc_reciprocal.any()
    assert rows.dc_reciprocal_relative_error.isna().all()
    assert summary["paired_observations"] == 0
    assert summary["median_relative_error"] is None


def test_three_dimensional_inversion_filters_mapped_geometry_before_meshing(tmp_path, monkeypatch):
    from mining_pipeline.core.ip import inversion_3d

    frame = located_readings()
    frame.loc[1, "e_m"] = frame.loc[1, "e_a"]
    frame.insert(0, "line_id", "T1")
    support = type("Support", (), {"lines": pd.DataFrame({"line_id": ["T1"]})})()
    monkeypatch.setattr(
        inversion_3d, "_line_readings", lambda *args: (frame, ({"electrode_spacing_m": 10},))
    )

    class CheckedMeshInputs(Exception):
        pass

    captured_qc = []
    original_write = pd.DataFrame.to_parquet

    def capture_qc(table, path, *args, **kwargs):
        if str(path).endswith("_QC_v01.parquet"):
            captured_qc.append(table.copy())
        return original_write(table, path, *args, **kwargs)

    monkeypatch.setattr(pd.DataFrame, "to_parquet", capture_qc)

    def check_frame(accepted, *args):
        assert accepted.reading.tolist() == [0]
        qc = captured_qc[0]
        assert len(qc) == 2 and qc.use_dc.tolist() == [True, False]
        raise CheckedMeshInputs

    monkeypatch.setattr(inversion_3d, "_build_mesh", check_frame)
    with pytest.raises(CheckedMeshInputs):
        inversion_3d.invert_lines_3d(
            support, tmp_path, data_prefix="Test", target_epsg=32649, terrain_of=None
        )
    assert not (tmp_path / "inversion" / "IP_3D").exists()


def _remote_reading(a, b, m, n, *, r_ohm, line="L1", located=(True, True)):
    """One world-placed reading whose B and N are remote electrodes, ``located`` saying which
    stand at a declared position (``geometry.place_remote_electrodes``)."""

    row = {"line_id": line, "r_ohm": r_ohm, "use_dc": True, "remote_b": True, "remote_n": True}
    for end, east in zip("abmn", (a, b, m, n), strict=True):
        row.update({f"e_{end}": 500000.0 + east, f"n_{end}": 5400000.0, f"z_{end}_terrain": 900.0})
    row["remote_b_located"], row["remote_n_located"] = located
    return row


def test_a_reciprocal_exchanges_the_same_remote_electrodes():
    """IP-08: the current remote at 100 m and the potential remote at 200 m are two electrodes;
    a reading pairs only with the one that swaps the same four electrodes."""

    genuine = pd.DataFrame(
        [
            _remote_reading(0.0, 100.0, 30.0, 200.0, r_ohm=2.0),
            _remote_reading(30.0, 200.0, 0.0, 100.0, r_ohm=2.2),
        ]
    )
    rows, summary = reciprocal_diagnostics(genuine)
    assert rows.has_dc_reciprocal.all() and summary["paired_observations"] == 2
    np.testing.assert_allclose(rows.dc_reciprocal_relative_error, 0.2 / 2.1)

    swapped_near_only = pd.DataFrame(
        [
            _remote_reading(0.0, 100.0, 30.0, 200.0, r_ohm=2.0),
            _remote_reading(30.0, 100.0, 0.0, 200.0, r_ohm=2.0),
        ]
    )
    rows, summary = reciprocal_diagnostics(swapped_near_only)
    assert not rows.has_dc_reciprocal.any() and summary["paired_observations"] == 0


def test_a_remote_of_unknown_position_pairs_only_within_its_own_line():
    """A remote nobody placed is taken at infinity, as the forward model takes it; another
    line's remote is another electrode even where the near electrodes coincide."""

    unknown = {"located": (False, False)}
    same_line = pd.DataFrame(
        [
            _remote_reading(0.0, 9e4, 30.0, 9e4, r_ohm=2.0, **unknown),
            _remote_reading(30.0, 9e4, 0.0, 9e4, r_ohm=2.0, **unknown),
        ]
    )
    rows, summary = reciprocal_diagnostics(same_line)
    assert rows.has_dc_reciprocal.all()
    assert summary["readings_with_remote_at_infinity"] == 2
    across_lines = same_line.assign(line_id=["L1", "L2"])
    rows, summary = reciprocal_diagnostics(across_lines)
    assert not rows.has_dc_reciprocal.any()
    # A placed remote never stands in for one of unknown position.
    mixed = pd.DataFrame(
        [
            _remote_reading(0.0, 100.0, 30.0, 200.0, r_ohm=2.0),
            _remote_reading(30.0, 200.0, 0.0, 100.0, r_ohm=2.0, **unknown),
        ]
    )
    rows, _summary = reciprocal_diagnostics(mixed)
    assert not rows.has_dc_reciprocal.any()
