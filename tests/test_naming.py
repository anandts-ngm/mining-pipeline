"""Tests for the output-naming convention."""

from __future__ import annotations

import pytest

from mining_pipeline.core.datasets import naming

DATA_PREFIX = "XV023222_Buduunkhad"
REG_PREFIX = "XV-023222_Buduunkhad"


def test_version_tag():
    assert naming.version_tag(1) == "v01"
    assert naming.version_tag(12) == "v12"
    with pytest.raises(ValueError):
        naming.version_tag(0)


def test_register_name_matches_methodology():
    name = naming.register_name(REG_PREFIX, "79Input_Master_Inventory", ext="xlsx")
    assert name == "XV-023222_Buduunkhad_79Input_Master_Inventory.xlsx"


def test_data_name_matches_methodology():
    name = naming.data_name(
        DATA_PREFIX, "L23222_LicenseBoundary", crs_or_param="EPSG32647", version=1, ext="gpkg"
    )
    assert name == "XV023222_Buduunkhad_L23222_LicenseBoundary_EPSG32647_v01.gpkg"


def test_data_name_without_a_version():
    name = naming.data_name(
        DATA_PREFIX, "Project", crs_or_param="Buffer_500m_EPSG32647", version=None, ext="gpkg"
    )
    assert name == "XV023222_Buduunkhad_Project_Buffer_500m_EPSG32647.gpkg"


def test_draft_suffix():
    name = naming.data_name(
        DATA_PREFIX, "Target", crs_or_param="EPSG32647", version=2, ext="gpkg", draft=True
    )
    assert name == "XV023222_Buduunkhad_Target_EPSG32647_v02_DRAFT.gpkg"


def test_ext_normalisation():
    assert naming.data_name(DATA_PREFIX, "X", version=1, ext=".tif").endswith("_v01.tif")
