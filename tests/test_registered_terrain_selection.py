from types import SimpleNamespace

import pytest

from mining_pipeline.core.datasets.raw_guard import registered_ground_terrain


def _record(no, filename, role, profile=""):
    return SimpleNamespace(
        no=no, filename=filename, processing_role=role, processing_profile_id=profile
    )


def test_ground_terrain_prefers_the_modelled_ground_and_never_a_retired_source_by_name():
    palsar = _record(11, "Alos_Palsar_DEM_12.5m.tif", "retired-palsar")
    surface = _record(89, "Copernicus_DSM.tif", "dem-elevation", "copernicus-glo30-support-v1")
    ground = _record(90, "gedtm_rf_m.tif", "dem-elevation", "gedtm30-support-v1")
    review = _record(91, "gedtm_rf_m_v1.2.tif", "terrain-review-calibration", "gedtm30-support-v1")
    assert registered_ground_terrain([palsar, surface, ground, review]) is ground
    assert registered_ground_terrain([palsar, surface, review]) is surface
    assert registered_ground_terrain([palsar, review]) is None


@pytest.mark.licence_config
def test_artsat_binds_only_gedtm30_or_glo30_and_chooses_gedtm30():
    from pathlib import Path

    from mining_pipeline.config import load_register
    from mining_pipeline.core.methodology import load_terrain_profiles

    products = {
        profile.profile_id: profile.product_id for profile in load_terrain_profiles().dem_profiles
    }
    register = load_register(Path(__file__).parents[1] / "config" / "artsat_register.csv")
    terrain = [record for record in register if record.processing_role == "dem-elevation"]

    # The Artsat terrain is the global models alone: no drone surface (decision D3).
    assert {products[record.processing_profile_id] for record in terrain} == {
        "GEDTM30",
        "COPERNICUS_GLO30",
    }
    chosen = registered_ground_terrain(register)
    assert chosen is not None and products[chosen.processing_profile_id] == "GEDTM30"


@pytest.mark.licence_config
def test_nudengiin_khar_binds_its_gedtm30_window_as_ground_terrain():
    from pathlib import Path

    from mining_pipeline.config import load_register

    register = load_register(Path(__file__).parents[1] / "config" / "nudengiin_khar_register.csv")
    chosen = registered_ground_terrain(register)
    assert chosen is not None and chosen.processing_profile_id == "gedtm30-support-v1"
    assert chosen.filename == "gedtm_rf_m_Nudengiin_Khar_licence_plus_5km_v1.1.tif"
    assert "Global Terrain Sources/2026-11-03/GEDTM30_v1.1/" in chosen.relative_path
