"""Coincidence is only evidence where the evidence could have spoken."""

from __future__ import annotations

import numpy as np
import pytest

from mining_pipeline.core.interpretation.volume_stack import (
    EvidenceVolume,
    VoxelGrid,
    coincidence_summary,
    section_layer,
    stack_evidence,
    surface_layer,
    volume_layer,
)

GRID = VoxelGrid(origin=(0.0, 0.0, 0.0), cell=100.0, shape=(6, 6, 4))


def test_a_soil_anomaly_is_not_carried_down_the_column():
    """Geochemistry has no depth. Projecting it down invents the thing being looked for."""

    columns = np.zeros(GRID.shape[:2], bool)
    columns[2, 2] = True

    layer = surface_layer("geochem", columns, grid=GRID)

    assert layer.present[2, 2, -1]
    # Nothing below the surface, and no support to be counted against down there either.
    assert not layer.present[2, 2, :-1].any()
    assert not layer.support[:, :, :-1].any()
    assert layer.support[:, :, -1].all()


def test_an_ip_section_supports_only_ground_near_its_own_line():
    """A 2.5-D inversion has no width; the width it is given is a tolerance, not a finding."""

    present = np.ones(GRID.shape, bool)
    layer = section_layer(
        "ip",
        present,
        grid=GRID,
        line_easting=np.array([50.0, 550.0]),
        line_northing=np.array([250.0, 250.0]),
        half_width_m=120.0,
    )

    # The line runs east at N=250, so the two rows either side of it are in and the rest out.
    _, northings, _ = GRID.centres()
    near = np.abs(northings - 250.0) <= 120.0
    assert layer.support[:, near, :].all()
    assert not layer.support[:, ~near, :].any()
    # present was everywhere; it is clipped to what the layer can support.
    assert not layer.present[:, ~near, :].any()


def test_an_ip_section_stops_supporting_below_the_depth_its_data_reach():
    present = np.ones(GRID.shape, bool)
    layer = section_layer(
        "ip",
        present,
        grid=GRID,
        line_easting=np.array([50.0, 550.0]),
        line_northing=np.array([250.0, 250.0]),
        half_width_m=1000.0,
        min_elevation_m=200.0,
    )

    # Cell centres sit at 50, 150, 250, 350 m elevation; the inversion resolved to 200 m,
    # so the two rows above that are supported and the two below are not.
    assert layer.support[:, :, -1].all() and layer.support[:, :, -2].all()
    assert not layer.support[:, :, 0].any() and not layer.support[:, :, 1].any()


def test_evidence_asserted_outside_its_own_support_is_refused():
    """This is the failure the whole module exists to prevent, so it is not a warning."""

    present = GRID.empty()
    present[0, 0, 0] = True
    support = GRID.empty()

    with pytest.raises(ValueError, match="outside the ground this layer supports"):
        EvidenceVolume("ip", "section", present, support)


def test_a_partial_look_cannot_be_read_as_a_full_one():
    """Two agreeing of two possible is corroboration; two of four is a partial look."""

    volume_present = GRID.empty()
    volume_present[2, 2, :] = True
    mvi = volume_layer("mvi", volume_present, np.ones(GRID.shape, bool))
    geology = volume_layer("geology", volume_present, np.ones(GRID.shape, bool))
    columns = np.zeros(GRID.shape[:2], bool)
    columns[2, 2] = True
    geochem = surface_layer("geochem", columns, grid=GRID)

    table = stack_evidence(GRID, [mvi, geology, geochem])
    deep = table[table["elevation_m"] < 300.0]
    surface = table[table["elevation_m"] > 300.0]

    # At depth only two layers can speak, and both do: full agreement of a partial look.
    cell = deep[(deep["easting_m"] == 250.0) & (deep["northing_m"] == 250.0)].iloc[0]
    assert cell["present"] == 2 and cell["support"] == 2
    assert cell["agreement"] == 1.0
    # At the surface all three can, and all three do.
    top = surface[(surface["easting_m"] == 250.0) & (surface["northing_m"] == 250.0)].iloc[0]
    assert top["present"] == 3 and top["support"] == 3


def test_ground_no_layer_can_speak_about_is_dropped_not_reported_as_disagreement():
    columns = np.zeros(GRID.shape[:2], bool)
    columns[0, 0] = True
    geochem = surface_layer("geochem", columns, grid=GRID)

    table = stack_evidence(GRID, [geochem])

    # Only the surface layer is supported, so only those cells appear at all.
    assert len(table) == GRID.shape[0] * GRID.shape[1]
    assert (table["elevation_m"] > 300.0).all()


def test_the_summary_says_how_many_layers_could_ever_agree():
    volume_present = GRID.empty()
    volume_present[1, 1, :] = True
    mvi = volume_layer("mvi", volume_present, np.ones(GRID.shape, bool))
    columns = np.zeros(GRID.shape[:2], bool)
    columns[1, 1] = True
    geochem = surface_layer("geochem", columns, grid=GRID)

    table = stack_evidence(GRID, [mvi, geochem])
    summary = coincidence_summary(table, [mvi, geochem])

    assert summary["max_support_anywhere"] == 2
    # Only the surface row has both layers available.
    assert summary["cells_where_every_layer_could_speak"] == GRID.shape[0] * GRID.shape[1]
    # Each layer is named with the kind of space it describes, so a reader of the summary
    # alone can tell a volume's claim from a surface's.
    layers = summary["layers"]
    assert isinstance(layers, list)
    assert "mvi (volume)" in layers
    assert "geochem (surface)" in layers


def test_support_follows_the_line_not_its_stations():
    """A survey line is recorded as a few stations; the ground between them is where it walked.

    Measuring to the nearest station supports blobs around each and abandons the middle,
    which would drop the very cells a line was run to look at.
    """

    present = np.ones(GRID.shape, bool)
    # Two stations 500 m apart. The cell centre at easting 250 is 200 m from the nearer of
    # them but sits directly on the line, so a 120 m corridor must include it.
    layer = section_layer(
        "ip",
        present,
        grid=GRID,
        line_easting=np.array([50.0, 550.0]),
        line_northing=np.array([250.0, 250.0]),
        half_width_m=120.0,
    )

    eastings, northings, _ = GRID.centres()
    mid_e = int(np.argmin(np.abs(eastings - 250.0)))
    on_line = int(np.argmin(np.abs(northings - 250.0)))

    assert layer.support[mid_e, on_line, :].all()


def test_a_soil_sample_lands_on_the_terrain_not_the_top_of_the_grid():
    """A grid cut from an inversion mesh has air above the ground, sometimes 600 m of it.

    Supporting the soil layer at the grid's top slice puts every sample in the air, where it
    can coincide with nothing - and a dataset whose evidence lands nowhere reads as one that
    found nothing, which is the overstatement's mirror image and just as wrong.
    """

    ground = GRID.empty()
    # The terrain steps down a row: the eastern half is one cell lower than the western.
    ground[:3, :, :3] = True
    ground[3:, :, :2] = True
    columns = np.zeros(GRID.shape[:2], bool)
    columns[1, 1] = True
    columns[4, 4] = True

    layer = surface_layer("geochem", columns, grid=GRID, below_ground=ground)

    assert layer.present[1, 1, 2] and not layer.present[1, 1, 3]
    assert layer.present[4, 4, 1] and not layer.present[4, 4, 2]
    # Exactly one cell per column is supported, and none of it is in the air.
    assert layer.support.sum(axis=2).max() == 1
    assert not layer.support[:, :, 3].any()
    assert not (layer.support & ~ground).any()


def test_a_sample_over_ground_the_grid_does_not_reach_is_refused_not_dropped():
    """Clipping it away silently loses the evidence, which is the one unrecoverable outcome."""

    ground = GRID.empty()
    ground[:3, :, :2] = True
    columns = np.zeros(GRID.shape[:2], bool)
    columns[5, 5] = True

    with pytest.raises(ValueError, match="nowhere to go"):
        surface_layer("geochem", columns, grid=GRID, below_ground=ground)


def test_the_terrain_mask_has_to_be_the_grids_own():
    ground = np.ones((2, 2, 2), bool)
    columns = np.zeros(GRID.shape[:2], bool)

    with pytest.raises(ValueError, match="match the grid"):
        surface_layer("geochem", columns, grid=GRID, below_ground=ground)


def test_a_soil_survey_supports_only_the_columns_it_sampled():
    """Two samples clipping the corner of a block do not speak for the block.

    Without a sampled footprint the layer's support is every column in the grid, so a cell
    where the magnetics and the geology agree reads as 2 of 3 - the soil survey counted as
    having looked and found nothing over ground no sampler ever walked.
    """

    ground = GRID.empty()
    ground[:, :, :3] = True
    sampled = np.zeros(GRID.shape[:2], bool)
    sampled[0, 0] = True
    sampled[0, 1] = True
    columns = np.zeros(GRID.shape[:2], bool)
    columns[0, 1] = True

    layer = surface_layer("soil", columns, grid=GRID, below_ground=ground, sampled_columns=sampled)

    assert layer.support.sum() == 2
    assert layer.support[0, 0, 2] and layer.support[0, 1, 2]
    assert layer.present.sum() == 1

    # Same evidence, no footprint: the survey now claims the whole grid.
    blanket = surface_layer("soil", columns, grid=GRID, below_ground=ground)
    assert blanket.support.sum() == GRID.shape[0] * GRID.shape[1]


def test_an_anomaly_outside_the_sampled_footprint_is_a_contradiction():
    ground = GRID.empty()
    ground[:, :, :3] = True
    sampled = np.zeros(GRID.shape[:2], bool)
    sampled[0, 0] = True
    columns = np.zeros(GRID.shape[:2], bool)
    columns[3, 3] = True

    with pytest.raises(ValueError, match="took no sample"):
        surface_layer("soil", columns, grid=GRID, below_ground=ground, sampled_columns=sampled)
