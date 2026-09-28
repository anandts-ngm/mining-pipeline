"""The shared 0-100 score ramp and the surfaces, sheets and QGIS layers built on it."""

from __future__ import annotations

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from shapely.geometry import box

from mining_pipeline.core.spatial import raster_writers
from mining_pipeline.products import color_ramps, pdf_map, prospect_maps, qgis_project

CRITERIA = (("geology", 20), ("occurrence", 15), ("structure", 10))


def _cells(scores):
    rows = []
    for index, score in enumerate(scores):
        x = 500_000 + (index % 3) * 250
        y = 5_000_000 + (index // 3) * 250
        rows.append(
            {
                "grid_id": f"c{index}",
                "score": score,
                "priority": "A" if score >= 75 else "B" if score >= 55 else "C",
                "score_geology": min(20, score // 4),
                "score_occurrence": min(15, score // 6),
                "score_structure": min(10, score // 10),
                "local_evidence_count": 3,
                "evidence_signature": "geology+structure",
                "geometry": box(x, y, x + 250, y + 250),
            }
        )
    frame = pd.DataFrame(rows) if rows else pd.DataFrame({"score": [], "geometry": []})
    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        frame, geometry="geometry", crs="EPSG:32647"
    )


def test_score_ramp_is_the_standard_spectral_ramp():
    assert prospect_maps.SCORE_RAMP == "spectral" == color_ramps.ROLES["magnitude"]
    stops = color_ramps.stops(prospect_maps.SCORE_RAMP)
    # Indigo lows to magenta peaks, eight equally spaced stops: the geophysics rainbow.
    assert stops[0] == (0.0, "#210d70")
    assert stops[-1] == (1.0, "#b826a1")
    assert [round(position * 7) for position, _ in stops] == list(range(8))
    assert prospect_maps.score_colour(0) == pytest.approx(color_ramps.hex_to_rgb("#210d70"))
    assert prospect_maps.score_colour(100) == pytest.approx(color_ramps.hex_to_rgb("#b826a1"))
    # Between stops the colour interpolates linearly, exactly as the QGIS shader does.
    mid = prospect_maps.score_colour(100 * (5 / 7 + 6 / 7) / 2)
    lower, upper = color_ramps.hex_to_rgb("#f58c1c"), color_ramps.hex_to_rgb("#d92121")
    assert mid == pytest.approx(tuple((a + b) / 2 for a, b in zip(lower, upper, strict=True)))


def test_every_ramp_named_in_the_code_is_a_standard_ramp():
    """Products name a ramp from the standard; nobody hand-picks a colour table."""

    import re
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src" / "mining_pipeline"
    named = {
        (path.relative_to(src).as_posix(), match)
        for path in src.rglob("*.py")
        for match in re.findall(r'ramp="([a-z_]+)"', path.read_text(encoding="utf-8"))
    }
    assert named, "expected ramp names in the products"
    unknown = {(where, name) for where, name in named if name not in color_ramps.RAMPS}
    assert not unknown, f"ramps outside the colour standard: {sorted(unknown)}"
    assert set(color_ramps.ROLES.values()) <= set(color_ramps.RAMPS)


def test_ramp_sample_clamps_and_rejects_nonfinite():
    assert color_ramps.sample("spectral", -1.0) == color_ramps.sample("spectral", 0.0)
    assert color_ramps.sample("spectral", 2.0) == color_ramps.sample("spectral", 1.0)
    with pytest.raises(ValueError, match="finite"):
        color_ramps.sample("spectral", float("nan"))
    assert len(color_ramps.sample_colours("spectral", 64)) == 64
    assert color_ramps.rgb_to_hex(color_ramps.hex_to_rgb("#f58c1c")) == "#f58c1c"
    table = color_ramps.lut("spectral", 256)
    assert table.shape == (256, 3) and table.dtype.name == "uint8"
    assert tuple(int(v) for v in table[0]) == (0x21, 0x0D, 0x70)
    assert tuple(int(v) for v in table[-1]) == (0xB8, 0x26, 0xA1)


def test_pdf_heatmap_layers_draw_each_integer_score_in_its_own_colour():
    layers = prospect_maps.score_heatmap_layers(_cells([37, 72, 72, 97]))
    assert [layer.name for layer in layers] == ["Score 37", "Score 72", "Score 97"]
    assert len(layers[1].geometries) == 2
    for layer, score in zip(layers, (37, 72, 97), strict=True):
        assert layer.fill == pytest.approx(prospect_maps.score_colour(score))
        assert layer.stroke == layer.fill
        assert not layer.show_in_legend
    assert prospect_maps.score_heatmap_layers(_cells([])) == []


def test_ramp_legend_carries_class_floors_and_where_this_licence_sits():
    ramp = prospect_maps.score_ramp_legend([37, 72, 97])
    assert [label for _, label in ramp.ticks] == ["0", "35 C", "55 B", "75 A", "100"]
    assert ramp.marks == ((0.37, "min 37"), (0.97, "max 97"))
    assert len(ramp.colours) == 29
    narrow = prospect_maps.score_ramp_legend([40, 41])
    assert narrow.marks == ((0.41, "cells 40-41"),)
    assert prospect_maps.score_ramp_legend([]).marks == ()


def test_ranking_and_field_maps_render_from_plain_data(tmp_path):
    cells = _cells([37, 72, 72, 97])
    prospects = [
        {
            "candidate_id": "XV-023222-P0001",
            "prospect_class": "A",
            "max_score": 97,
            "_geometry": cells.geometry.iloc[3],
        },
        {
            "candidate_id": "XV-023222-P0002",
            "prospect_class": "B",
            "max_score": 72,
            "_geometry": cells.geometry.iloc[1],
        },
    ]
    identity = prospect_maps.MapIdentity("XV-023222", "Test", "EPSG:32647", "run-1")
    boundary = (cells.geometry.union_all(),)
    ranking = prospect_maps.write_ranking_map(
        tmp_path / "ranking.pdf",
        identity=identity,
        grid=cells,
        prospects=prospects,
        boundary=boundary,
        data_gaps=("access",),
    )
    field = prospect_maps.write_field_priority_map(
        tmp_path / "field.pdf",
        identity=identity,
        grid=cells,
        prospects=prospects,
        class_counts={"A": 1, "B": 1},
        routes=(cells.geometry.iloc[0].exterior,),
        boundary=boundary,
    )
    for path in (ranking, field):
        text = path.read_bytes()
        assert text.startswith(b"%PDF")
        # PDF strings escape parentheses, so match the title in two pieces.
        assert rb"Score 0-100 \(blue low, magenta peak\)" in text
        assert b"min 37" in text and b"max 97" in text
    assert b"Mapped routes/tracks" in field.read_bytes()
    assert b"Mapped routes/tracks" not in ranking.read_bytes()


def test_cell_and_criterion_surfaces_keep_exact_values(tmp_path):
    cells = _cells([37, 72, 72, 97])
    score = prospect_maps.write_cell_surface(
        cells,
        tmp_path / "score.tif",
        field="score",
        epsg=32647,
        description="score",
        scale_min=0.0,
        scale_max=100.0,
        pixel_metres=25.0,
        cell_metres=250.0,
    )
    assert raster_writers.is_cog(score)
    with rasterio.open(score) as source:
        values = source.read(1, masked=True)
        assert source.res == pytest.approx((25.0, 25.0))
        assert sorted(np.unique(values.compressed()).tolist()) == [37.0, 72.0, 97.0]
        assert source.tags()["spatial_smoothing"] == "none"

    criteria = prospect_maps.write_criterion_surfaces(
        cells,
        tmp_path / "criteria.tif",
        criteria=CRITERIA,
        epsg=32647,
        pixel_metres=25.0,
        cell_metres=250.0,
    )
    with rasterio.open(criteria) as source:
        assert source.count == 3
        assert source.descriptions[0] == "geology (percent of 20 points)"
        geology = source.read(1, masked=True).compressed()
        # 97 // 4 = 24 -> capped at 20 -> 100 %; 37 // 4 = 9 -> 45 %.
        assert np.isclose(geology.max(), 100.0)
        assert np.isclose(geology.min(), 45.0)
        assert source.tags()["criteria"] == "geology:20,occurrence:15,structure:10"

    with pytest.raises(ValueError, match="criterion columns"):
        prospect_maps.write_criterion_surfaces(
            cells,
            tmp_path / "bad.tif",
            criteria=(("geochem", 20),),
            epsg=32647,
            pixel_metres=25.0,
            cell_metres=250.0,
        )


def test_relative_range_is_the_licence_percentile_span():
    assert prospect_maps.relative_range([]) is None
    assert prospect_maps.relative_range([50.0]) is None
    assert prospect_maps.relative_range([50.0, 50.0]) is None
    span = prospect_maps.relative_range(list(range(0, 101)))
    assert span is not None
    assert span[0] == pytest.approx(2.0)
    assert span[1] == pytest.approx(98.0)


def test_surface_layers_put_only_the_fixed_score_on_by_default():
    sources = prospect_maps.SurfaceSources(
        score="score.tif",
        breadth="breadth.tif",
        criteria="criteria.tif",
        grid="grid.gpkg|layername=g",
    )
    surface, contribution = prospect_maps.surface_layers(
        sources, criteria=CRITERIA, breadth_max=6, relative=(37.0, 97.0)
    )
    assert [layer.name for layer in surface] == [
        prospect_maps.SCORE_LAYER_NAME,
        prospect_maps.RELATIVE_LAYER_NAME,
        prospect_maps.BREADTH_LAYER_NAME,
        prospect_maps.GRID_LAYER_NAME,
    ]
    assert [layer.visible for layer in surface] == [True, False, False, False]
    assert {layer.group for layer in surface} == {prospect_maps.SURFACE_GROUP}
    score_style = surface[0].raster_style
    assert score_style is not None
    assert (score_style.minimum, score_style.maximum) == (0.0, 100.0)
    assert score_style.opacity == pytest.approx(prospect_maps.SURFACE_OPACITY)
    assert score_style.continuous_legend
    relative_style = surface[1].raster_style
    assert relative_style is not None
    assert (relative_style.minimum, relative_style.maximum) == (37.0, 97.0)
    assert surface[3].map_tip is not None and '"score_geology"' in surface[3].map_tip

    styles = [layer.raster_style for layer in contribution]
    assert all(style is not None for style in styles)
    assert [style.band for style in styles if style is not None] == [1, 2, 3]
    assert all(not layer.visible for layer in contribution)
    assert {layer.group for layer in contribution} == {prospect_maps.CRITERIA_GROUP}
    assert contribution[0].name == "Geology contribution (% of 20 pts)"

    # Without the score raster there is no relative view either.
    surface_only, _ = prospect_maps.surface_layers(
        prospect_maps.SurfaceSources(grid="g.gpkg|layername=g"),
        criteria=CRITERIA,
        breadth_max=6,
        relative=(1.0, 2.0),
    )
    assert [layer.name for layer in surface_only] == [prospect_maps.GRID_LAYER_NAME]


def test_products_layer_writes_a_qgis_project_with_continuous_legends(tmp_path):
    surface, contribution = prospect_maps.surface_layers(
        prospect_maps.SurfaceSources(score="score.tif", criteria="criteria.tif"),
        criteria=CRITERIA,
        breadth_max=6,
        relative=None,
    )
    project = qgis_project.write_layered_qgz(
        tmp_path / "surfaces.qgz",
        epsg=32647,
        title="Surfaces",
        layers=[*surface, *contribution],
    )
    entries = qgis_project.read_qgz_layers(project)
    assert [entry["group"] for entry in entries] == [prospect_maps.SURFACE_GROUP] + [
        prospect_maps.CRITERIA_GROUP
    ] * 3
    assert pdf_map is not None
