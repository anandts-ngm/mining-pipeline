import json

from mining_pipeline.core.drilling.model_quality import model_fit


def test_ip_chargeability_cannot_hide_failed_dc_fit(tmp_path):
    sidecar = tmp_path / "IP_3D_Inversion_Metadata_v01.json"
    sidecar.write_text(json.dumps({"dc": {"normalised_rms": 4.0}, "ip": {"normalised_rms": 0.9}}))
    spec = {
        "name": "IP",
        "family": "ip",
        "quantity": "chargeability_mv_v",
        "path": tmp_path / "IP.vtu",
    }
    result = model_fit(spec)
    assert result["status"] == "FIT_REJECTED"
    assert result["fits"] == {"dc": 4, "ip": 0.9}
    assert result["metadata_path"] == str(sidecar)


def test_magnetic_quantities_use_their_own_fit_and_unknown_is_explicit(tmp_path):
    spec = {
        "name": "MVI",
        "family": "magnetic",
        "quantity": "magnetization_amplitude_si",
        "path": tmp_path / "MVI.vtu",
    }
    assert model_fit(spec)["status"] == "FIT_UNKNOWN"
    (tmp_path / "B01_Inversion_Metadata_v01.json").write_text(
        json.dumps({"fit": {"scalar_normalized_rmse": 7, "mvi_normalized_rmse": 1.05}})
    )
    assert model_fit(spec)["status"] == "FIT_ACCEPTED"
    assert model_fit(dict(spec, quantity="susceptibility_si"))["status"] == "FIT_REJECTED"


def test_missing_dc_fit_does_not_become_accepted_from_ip_override(tmp_path):
    result = model_fit(
        {
            "name": "IP",
            "family": "ip",
            "path": tmp_path / "IP.vtu",
            "quantity": "chargeability_mv_v",
            "normalized_rms": 1,
        }
    )
    assert result["status"] == "FIT_UNKNOWN"
    assert result["missing_fit"] == ["dc", "ip"]
