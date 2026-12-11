"""Every specification that draws geological maps over declared areas refuses a map naming an
area it does not declare, by one check (``geology_maps.MapsOverDeclaredAreas``)."""

from __future__ import annotations

import pytest

from mining_pipeline.core.geology.geology_maps import MapsOverDeclaredAreas
from mining_pipeline.engine.workflows.interpretation_scene import SceneSpec
from mining_pipeline.products import geology_package, ip_package, licence_project, magnetics_package
from mining_pipeline.products.sheet_package import AreaOutline, PresentationSpec

MAP = {"title": "Zuun 1:10 000", "path": "zuun.gpkg", "unit": "unit", "area": "Zuun"}
SPEC = {"project": "Test", "epsg": 32649, "elements": ["Cu"], "geology": [MAP]}


@pytest.mark.parametrize(
    "spec",
    [
        PresentationSpec,
        geology_package.PackageSpec,
        ip_package.PackageSpec,
        magnetics_package.PackageSpec,
        licence_project.LicenceProjectSpec,
        SceneSpec,
    ],
)
def test_each_specification_of_maps_over_areas_holds_them_to_its_areas(spec):
    assert issubclass(spec, MapsOverDeclaredAreas)
    assert {spec.MAPS, spec.AREAS} <= set(spec.model_fields)


def test_a_map_naming_an_area_the_specification_does_not_declare_is_refused():
    area = {"name": "Sant", "path": "sant.gpkg"}
    with pytest.raises(ValueError, match="'Zuun'"):
        PresentationSpec.model_validate({**SPEC, "areas": [area]})
    found = PresentationSpec.model_validate({**SPEC, "areas": [{**area, "name": "Zuun"}]})
    assert [item.name for item in found.areas] == ["Zuun"]
    assert isinstance(found.areas[0], AreaOutline)
