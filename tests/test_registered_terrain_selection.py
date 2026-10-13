from types import SimpleNamespace

from mining_pipeline.core.magnetics.processing import registered_ground_terrain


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
