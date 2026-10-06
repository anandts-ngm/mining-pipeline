"""Merged Fourier products must abstain from undocumented north references."""

import hashlib
import json

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from mining_pipeline.engine.workflows.merged_field import write_merged_field_derivatives


@pytest.mark.parametrize("location", ["metrics", "inversion"])
@pytest.mark.parametrize(
    "reference,crs,expected",
    [
        (None, None, False),
        ("geographic north", "EPSG:32649", False),
        ("projected grid north", "EPSG:32647", False),
        ("projected grid north", "EPSG:32649", True),
        ("conflicting projected grid north", "EPSG:32649", False),
        ("contradictory grid aliases", "EPSG:32649", False),
    ],
)
def test_merged_rtp_requires_an_explicit_matching_grid_north_basis(
    tmp_path, location, reference, crs, expected
):
    source = tmp_path / "inputs"
    source.mkdir()
    raster = source / "Test_Phase11_Magnetic_Merged_residual_tmi_v01.tif"
    yy, xx = np.mgrid[:16, :16]
    values = (xx**2 + yy).astype("float32")
    values[:3, :5] = -9999.0
    with rasterio.open(
        raster,
        "w",
        driver="GTiff",
        width=16,
        height=16,
        count=1,
        dtype="float32",
        crs="EPSG:32649",
        transform=from_origin(685_500, 5_452_400, 10, 10),
        nodata=-9999,
    ) as writer:
        writer.write(values, 1)
    before = hashlib.sha256(raster.read_bytes()).hexdigest()
    metrics = {"rtp_inclination_deg": 69.0, "rtp_assumption_supported": False}
    if location == "metrics":
        metrics["rtp_declination_deg"] = -10.7282
        metrics["rtp_declination_reference"] = reference
        metrics["rtp_crs"] = crs
    else:
        model = source / "inversion" / "block_B01"
        model.mkdir(parents=True)
        (model / "block_B01_Inversion_Metadata_v01.json").write_text(
            json.dumps(
                {
                    "inducing_field": {
                        "declination_deg": -10.7282,
                        "declination_reference": (
                            "projected grid north"
                            if reference
                            in {"conflicting projected grid north", "contradictory grid aliases"}
                            else reference
                        ),
                        "crs": crs,
                        **(
                            {"grid_declination_deg": 20.0}
                            if reference == "contradictory grid aliases"
                            else {}
                        ),
                    },
                }
            ),
            encoding="utf8",
        )
        if reference == "conflicting projected grid north":
            second = source / "inversion" / "block_B02"
            second.mkdir()
            (second / "block_B02_Inversion_Metadata_v01.json").write_text(
                json.dumps(
                    {
                        "inducing_field": {
                            "declination_deg": 20.0,
                            "declination_reference": "projected grid north",
                            "crs": "EPSG:32649",
                        }
                    }
                ),
                encoding="utf8",
            )
    (source / "Test_Phase11_Magnetic_Campaign_Manifest_v01.json").write_text(
        json.dumps({"metrics": metrics}), encoding="utf8"
    )
    result = write_merged_field_derivatives(
        source,
        tmp_path / "outputs",
        data_prefix="Test",
        upward_heights_m=(25.0,),
    )
    assert result.reduced_to_pole is expected
    names = {path.name for path in result.grids}
    assert any("analytic_signal" in name for name in names)
    assert any("first_vertical_derivative" in name for name in names)
    assert any("upward_25m" in name for name in names)
    assert hashlib.sha256(raster.read_bytes()).hexdigest() == before
    document = json.loads(result.document.read_text(encoding="utf8"))
    if expected:
        assert document["rtp_field_basis"]["declination_reference"] == "projected grid north"
        assert document["rtp_field_basis"]["crs"] == "EPSG:32649"
        with rasterio.open(
            next(path for path in result.grids if "reduced_to_pole" in path.name)
        ) as saved:
            assert saved.tags()["declination_reference"] == "projected grid north"
            assert "do not separate induced and remanent" in saved.tags()["RTP_CAVEAT"]
    else:
        assert document["rtp_unavailable_reason"]
        assert not any("reduced_to_pole" in name for name in names)


@pytest.mark.parametrize("inclination", ["not measured", None, float("nan"), 91.0])
def test_merged_invalid_inclination_preserves_nondirectional_products(tmp_path, inclination):
    _merged_source(tmp_path, inclination=inclination)
    result = write_merged_field_derivatives(tmp_path, tmp_path / "out", data_prefix="Test")
    assert not result.reduced_to_pole
    assert any("analytic_signal" in path.name for path in result.grids)
    document = json.loads(result.document.read_text(encoding="utf8"))
    assert "inclination" in document["rtp_unavailable_reason"]


def _merged_source(directory, *, inclination=69.0, reference="projected grid north"):
    values = np.arange(256, dtype="float32").reshape(16, 16)
    with rasterio.open(
        directory / "Test_Phase11_Magnetic_Merged_residual_tmi_v01.tif",
        "w",
        driver="GTiff",
        width=16,
        height=16,
        count=1,
        dtype="float32",
        crs=32649,
        transform=from_origin(685_500, 5_452_400, 10, 10),
        nodata=-9999.0,
    ) as writer:
        writer.write(values, 1)
    manifest = directory / "Test_Phase11_Magnetic_Campaign_Manifest_v01.json"
    manifest.write_text(
        json.dumps(
            {
                "metrics": {
                    "rtp_inclination_deg": inclination,
                    "rtp_declination_deg": -10.7282,
                    "rtp_declination_reference": reference,
                    "rtp_crs": "EPSG:32649",
                }
            }
        ),
        encoding="utf8",
    )
    return manifest


def test_successful_directional_abstention_removes_only_its_stale_managed_rtp(tmp_path):
    manifest = _merged_source(tmp_path)
    out = tmp_path / "out"
    first = write_merged_field_derivatives(tmp_path, out, data_prefix="Test")
    stale = next(path for path in first.grids if "reduced_to_pole" in path.name)
    unrelated = out / "Historic_Phase11_Magnetic_Merged_reduced_to_pole_v01.tif"
    unrelated.write_bytes(b"preserve unrelated result")
    manifest.write_text(json.dumps({"metrics": {"rtp_inclination_deg": 69.0}}), encoding="utf8")
    second = write_merged_field_derivatives(tmp_path, out, data_prefix="Test")
    assert not second.reduced_to_pole
    assert not stale.exists()
    assert unrelated.read_bytes() == b"preserve unrelated result"
    assert any("analytic_signal" in path.name for path in second.grids)
