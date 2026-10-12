from __future__ import annotations

import pytest

from mining_pipeline.phases import phase02_remote_sensing as module
from tests.helpers.phase02 import _context, _record, _run_routing_only


@pytest.mark.parametrize("role", ["dem-elevation", "dem-support", "sar-support", "sar-mask"])
def test_palsar_inputs_are_retired_before_any_numerical_read(tmp_path, monkeypatch, role):
    phase = module.Phase02RemoteSensing()
    ctx = _context(tmp_path, binding="primary_phase")
    source = _record(501, "ALOS_PALSAR_received.tif", role=role)

    def forbidden(*args, **kwargs):
        raise AssertionError("Retired PALSAR data entered numerical processing")

    ctx.phase00_input_path = forbidden
    monkeypatch.setattr(phase, "_do_passthrough", forbidden)
    monkeypatch.setattr(phase, "_do_dem_elev", forbidden)
    result = _run_routing_only(phase, ctx, source, tmp_path, monkeypatch)
    assert phase._outputs == []
    assert phase._rows[0]["decision"] == "Unsupported"
    assert "PALSAR" in str(phase._rows[0]["note"])
    assert result.facts["unsupported_inputs"][0]["no"] == 501


def test_generic_dem_default_is_independent_of_numbered_sensor_profiles(tmp_path):
    ctx = _context(tmp_path, binding="primary_phase")
    profile = module._dem_processing_profile(
        ctx, _record(12, "independent_dem.tif", role="dem-elevation")
    )
    assert profile.profile_id == "generic-dem-support-v1"


def test_default_global_terrain_profiles_are_selected_explicitly(tmp_path):
    ctx = _context(tmp_path, binding="primary_phase")
    for name in ("copernicus-glo30-support-v1", "gedtm30-support-v1", "alos-aw3d30-support-v1"):
        rec = _record(502, "elevation.tif", role="dem-elevation")
        rec.processing_profile_id = name
        assert module._dem_processing_profile(ctx, rec).profile_id == name
