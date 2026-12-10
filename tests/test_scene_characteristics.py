"""The 3-D view's body characteristics read each model as the deposit evidence reads it."""

from __future__ import annotations

import numpy as np

from mining_pipeline.products.scene_characteristics import read_properties
from tests.test_deposit_evidence import _grouped_ip3d_run


def _body(easting: float) -> tuple[dict, np.ndarray]:
    """A body of the run's 25 m cells in one column at ``easting``, between 625 and 675 m."""

    points = np.array([[easting, 5_000_087.5, elevation] for elevation in (637.5, 662.5)])
    return {}, points


def test_a_joint_models_resistivity_is_read_once_wherever_the_model_holds_it(tmp_path):
    # A body under the east fit's line and one under the west fit's: the model's one
    # resistivity is read in both, once each, whichever fit was recorded first; read with the
    # first fit's lattice, the body beyond that fit's ground read no resistivity.
    for order in ((0, 1), (1, 0)):
        run = _grouped_ip3d_run(tmp_path / str(order[0]), order)
        bodies = [_body(600_037.5), _body(600_162.5)]
        unread = read_properties(bodies, [], [("ip-run", run)])
        assert unread == {}
        for record, _ in bodies:
            resistivity = [
                item for item in record["properties"] if item["quantity"] == "resistivity"
            ]
            assert len(resistivity) == 1
            (found,) = resistivity
            assert (found["run"], found["unit"], found["cells"]) == ("ip-run", "ohm m", 2)
            chargeability = [
                item for item in record["properties"] if item["quantity"] == "chargeability"
            ]
            assert len(chargeability) == 1


def test_the_view_reads_no_resistivity_where_the_models_dc_sensitivity_is_below_its_floor(
    tmp_path,
):
    import pyvista as pv

    run = _grouped_ip3d_run(tmp_path, (0, 1))
    path = run / "inversion" / "IP_3D" / "IP_3D_Chargeability_Model_v01.vtu"
    grid = pv.read(path)
    west = np.asarray(grid.cell_centers().points)[:, 0] < 600_025.0
    grid.cell_data["sensitivity_dc"] = np.where(west, 1e-6, 1.0)
    grid.save(path)
    bodies = [_body(600_012.5), _body(600_162.5)]
    read_properties(bodies, [], [("ip-run", run)])
    quantities = [{item["quantity"] for item in record["properties"]} for record, _ in bodies]
    # The westmost column lies below the DC fit's sensitivity floor: its chargeability, judged
    # by its own fit's sensitivity, is read there and its resistivity is not.
    assert quantities == [{"chargeability"}, {"chargeability", "resistivity"}]


def test_the_view_admits_a_joint_models_resistivity_through_the_deposit_evidences_own_layer(
    tmp_path, monkeypatch
):
    """One implementation: the view reads a joint model's resistivity in the cells
    ``deposit_sources.resistivity_layer`` admits and no others, once per model, so a change to
    what the deposit evidence admits is a change to what the view reads."""

    from mining_pipeline.core.interpretation import deposit_sources

    original = deposit_sources.resistivity_layer
    calls = []

    def admits_nothing(model, metadata, **settings):
        calls.append(model.scope)
        layer, painting, keep = original(model, metadata, **settings)
        return layer, painting, np.zeros_like(keep)

    monkeypatch.setattr(deposit_sources, "resistivity_layer", admits_nothing)
    run = _grouped_ip3d_run(tmp_path, (0, 1))
    bodies = [_body(600_037.5), _body(600_162.5)]
    read_properties(bodies, [], [("ip-run", run)])
    assert len(calls) == 1
    for record, _ in bodies:
        assert {item["quantity"] for item in record["properties"]} == {"chargeability"}
