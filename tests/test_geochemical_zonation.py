"""Metal zonation: censored ratios are bounds, surfaces stop where samples stop, and the
operation delivers its GeoPackage, sheets and summary from a configured pXRF campaign."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

from mining_pipeline.core.drilling.positions import HolePosition
from mining_pipeline.core.geochemistry import zonation, zonation_sources
from mining_pipeline.core.geostatistics import experimental_variogram, fit_variogram
from mining_pipeline.core.interpretation.fractionation import (
    AffinityRatio,
    screen_intrusion_affinity,
    wide_values,
)
from mining_pipeline.engine.phase_registry import operation_spec
from mining_pipeline.engine.workflows import geochemical_zonation as workflow
from mining_pipeline.products import color_ramps

CU_ZN = zonation.Quantity("Cu_Zn", numerator="Cu", denominator="Zn", proximal="high")


def _wide(values: dict[str, list[float]], censored: dict[str, list[bool]] | None = None):
    frame = pd.DataFrame(values)
    flags = pd.DataFrame(censored or {}, index=frame.index).reindex(
        columns=frame.columns, fill_value=False
    )
    return wide_values(frame, flags)


def _interval(bounds: pd.DataFrame, row: int) -> list[float]:
    return [float(bounds["lower"].iloc[row]), float(bounds["upper"].iloc[row])]


def test_a_censored_element_is_an_interval_from_zero_to_its_limit_never_a_zero():
    wide = _wide({"W": [12.0, 300.0, np.nan]}, {"W": [False, True, False]})
    bounds = zonation.quantity_bounds(wide, zonation.Quantity("W", element="W"))
    assert bounds.state.tolist() == ["measured", "upper", "absent"]
    assert _interval(bounds, 0) == [12.0, 12.0]
    assert _interval(bounds, 1) == [0.0, 300.0]
    assert np.isnan(_interval(bounds, 2)).all()


def test_ratio_bounds_point_the_way_the_true_ratio_lies():
    wide = _wide(
        {"Cu": [40.0, 40.0, 5.0, 5.0], "Zn": [80.0, 10.0, 50.0, 10.0]},
        {"Cu": [False, False, True, True], "Zn": [False, True, False, True]},
    )
    bounds = zonation.quantity_bounds(wide, CU_ZN)
    assert bounds.state.tolist() == ["measured", "lower", "upper", "indeterminate"]
    # A limit in the denominator: the true Cu/Zn is at least 40/10.
    assert _interval(bounds, 1)[0] == 4.0 and np.isnan(_interval(bounds, 1)[1])
    # A limit in the numerator: the true Cu/Zn lies between zero and 5/50.
    assert _interval(bounds, 2) == [0.0, 0.1]
    assert np.isnan(_interval(bounds, 3)).all()


def test_a_known_total_fixes_the_sill_at_one_minus_the_nugget():
    rng = np.random.default_rng(5)
    points = rng.uniform(0, 1000, size=(400, 2))
    values = np.sin(points[:, 0] / 150.0) + rng.normal(0, 0.5, 400)
    values = (values - values.mean()) / values.std()
    experimental = experimental_variogram(points, values, lag_m=50.0, max_distance_m=600.0)
    model = fit_variogram(experimental, total=1.0)
    assert model.total == pytest.approx(1.0)
    assert 0.0 < model.nugget < 1.0
    with pytest.raises(ValueError, match="below the known total"):
        fit_variogram(experimental, total=1.0, nugget_floor=1.0)


def _grid_samples(spacing=100.0, size=12, seed=1):
    rng = np.random.default_rng(seed)
    x, y = np.meshgrid(np.arange(size) * spacing, np.arange(size) * spacing)
    xy = np.column_stack([x.ravel(), y.ravel()])
    trend = np.exp((xy[:, 0] / (size * spacing)) * 2.0)
    cu = 30.0 * trend * rng.lognormal(0, 0.15, len(xy))
    zn = 60.0 * rng.lognormal(0, 0.15, len(xy))
    return xy, cu, zn


def test_a_surface_stops_where_its_samples_stop_and_keeps_its_quantiles_ordered():
    xy, cu, zn = _grid_samples()
    settings = zonation.SurfaceSettings(cell_m=50.0, reach_m=150.0, lag_m=100.0, max_lag_m=900.0)
    xs, ys = zonation.grid_axes(xy, settings)
    # A far cell column: widen the grid so part of it lies beyond every sample's reach.
    xs = np.append(xs, xs[-1] + np.arange(1, 9) * settings.cell_m)
    bounds = zonation.quantity_bounds(_wide({"Cu": list(cu), "Zn": list(zn)}), CU_ZN)
    surface = zonation.map_quantity(xy, bounds, CU_ZN, settings, xs, ys)
    assert surface.status == "mapped" and surface.method == "normal_score"
    assert surface.informed is not None
    assert not surface.informed[:, -1].any()
    assert np.isnan(surface.layers["p50"][:, -1]).all()
    inside = surface.informed
    p10, p50, p90 = (surface.layers[name][inside] for name in ("p10", "p50", "p90"))
    assert (p10 <= p50 + 1e-9).all() and (p50 <= p90 + 1e-9).all()
    # The declared trend survives the transform: the east end reads higher than the west.
    west = np.nanmedian(surface.layers["p50"][:, : len(xs) // 4])
    east = np.nanmedian(surface.layers["p50"][:, len(xs) // 2 : len(xs) - 10])
    assert east > west
    assert surface.summary["cross_validation"]["skill"] > 0.2


def test_censored_readings_enter_as_intervals_and_pull_their_ground_low():
    xy, cu, zn = _grid_samples()
    west = xy[:, 0] < 300
    # The western samples read below a 10 ppm limit: their Cu/Zn is somewhere under 10/Zn.
    values = np.where(west, 10.0, cu)
    wide = _wide({"Cu": list(values), "Zn": list(zn)}, {"Cu": list(west)})
    bounds = zonation.quantity_bounds(wide, CU_ZN)
    assert (bounds.state[west] == "upper").all()
    settings = zonation.SurfaceSettings(cell_m=50.0, reach_m=150.0, lag_m=100.0, max_lag_m=900.0)
    xs, ys = zonation.grid_axes(xy, settings)
    surface = zonation.map_quantity(xy, bounds, CU_ZN, settings, xs, ys)
    assert surface.summary["transform"]["bounded"] == int(west.sum())
    western_cells = xs < 250
    assert np.nanmedian(surface.layers["p50"][:, western_cells]) < np.nanmin((cu / zn)[~west]) * 1.5


def test_a_sparse_element_maps_as_an_exceedance_probability_only_when_declared():
    xy, cu, _ = _grid_samples()
    measured = np.zeros(len(xy), dtype=bool)
    measured[::7] = True
    values = np.where(measured, np.where(xy[:, 0] > 600, 80.0, 5.0), 8.0)
    wide = _wide({"W": list(values)}, {"W": list(~measured)})
    settings = zonation.SurfaceSettings(
        cell_m=50.0, reach_m=150.0, lag_m=100.0, max_lag_m=900.0, minimum_measured=40
    )
    xs, ys = zonation.grid_axes(xy, settings)
    without = zonation.Quantity("W", element="W")
    surface = zonation.map_quantity(
        xy, zonation.quantity_bounds(wide, without), without, settings, xs, ys
    )
    assert surface.status == "unmapped" and "no indicator level" in surface.summary["reason"]
    declared = zonation.Quantity("W", element="W", level_ppm=20.0)
    surface = zonation.map_quantity(
        xy, zonation.quantity_bounds(wide, declared), declared, settings, xs, ys
    )
    assert surface.method == "indicator"
    # Limits of 8 ppm lie under the 20 ppm level, so those readings count as below it.
    assert surface.summary["indicator"]["known"] == len(xy)
    probability = surface.layers["probability"]
    assert np.nanmax(probability) <= 1.0 and np.nanmin(probability) >= 0.0


def _surface(name, sign, scores, skill):
    quantity = zonation.Quantity(
        name, numerator="A", denominator="B", proximal="high" if sign > 0 else "low"
    )
    return zonation.Surface(
        quantity,
        "normal_score",
        "mapped",
        {"cross_validation": {"skill": skill}},
        {"score": scores},
        np.isfinite(scores),
    )


def test_the_proximity_index_signs_its_quantities_and_ignores_noise_surfaces():
    high = np.array([[1.0, 2.0], [np.nan, 0.0]])
    low = np.array([[-1.0, 0.0], [3.0, 2.0]])
    index, count, names = zonation.proximity_index(
        [_surface("A_B", 1, high, 0.4), _surface("C_D", -1, low, 0.4)], minimum_quantities=2
    )
    assert names == ("A_B", "C_D")
    assert index[0, 0] == pytest.approx(1.0)  # (1 + 1) / 2
    assert index[0, 1] == pytest.approx(1.0)  # (2 + 0) / 2
    assert np.isnan(index[1, 0]) and count[1, 0] == 1
    _, _, kept = zonation.proximity_index(
        [_surface("A_B", 1, high, 0.4), _surface("C_D", -1, low, 0.02)], minimum_skill=0.1
    )
    assert kept == ("A_B",)


def test_separate_proximal_highs_are_reported_apart_not_averaged():
    xs = np.arange(20) * 10.0
    ys = np.arange(10) * 10.0
    gx, gy = np.meshgrid(xs, ys)
    field = np.exp(-((gx - 30) ** 2 + (gy - 40) ** 2) / 400) + 0.8 * np.exp(
        -((gx - 160) ** 2 + (gy - 50) ** 2) / 400
    )
    highs = zonation.proximal_highs(field, xs, ys, top_share=0.1, minimum_cells=2)
    assert len(highs) == 2
    assert highs[0]["peak"] == [30.0, 40.0] and highs[0]["rank"] == 1
    assert highs[1]["peak"] == [160.0, 50.0]
    # Between the two highs the field is low: a single centroid would have landed there.
    record = zonation.proximal_vector(field, xs, ys)
    assert record["highs"] == zonation.proximal_highs(field, xs, ys)


def test_affinity_votes_only_with_measured_ratios():
    ratios = [
        AffinityRatio("K_Rb", "K", "Rb", "Sn-W", "below", 150.0, "test"),
        AffinityRatio("Sr_Y", "Sr", "Y", "Cu-Mo", "above", 35.0, "test"),
    ]
    wide = _wide(
        {
            "K": [30000.0, 9000.0, 30000.0, 30000.0],
            "Rb": [100.0, 120.0, 100.0, 100.0],
            "Sr": [800.0, 50.0, 800.0, 800.0],
            "Y": [10.0, 40.0, 5.0, 10.0],
        },
        {"Y": [False, False, True, False], "Rb": [False, False, False, True]},
    )
    screen = screen_intrusion_affinity(wide, ratios)
    # Sample 3: Y below a 5 ppm limit makes Sr/Y a lower bound, which does not vote, and K/Rb
    # says unfractionated, so neither affinity is supported.
    assert screen.table["affinity"].tolist() == ["Cu-Mo", "Sn-W", "neither", "Cu-Mo"]
    assert screen.summary["Sr_Y"]["lower_bounds"] == 1
    assert screen.summary["K_Rb"]["upper_bounds"] == 0
    assert screen.classes["Cu-Mo"] == 2 and screen.classes["Sn-W"] == 1
    with pytest.raises(ValueError, match="points_to"):
        AffinityRatio("X", "A", "B", "Au", "above", 1.0, "")  # ty: ignore[invalid-argument-type]


def test_an_instrument_beyond_the_declared_bias_is_not_quantitative():
    crm = pd.DataFrame(
        {
            "population": ["p"] * 5,
            "code": ["502d"] * 5,
            "element": ["Cu", "Cu", "Ag", "Ag", "W"],
            "bias_pct": [2.0, -4.0, 450.0, 480.0, None],
            "verdict": ["PASS", "PASS", "FAIL", "FAIL", "NOT_CERTIFIED"],
        }
    )
    table = zonation_sources.crm_calibration(crm, maximum_bias_pct=100.0).set_index("element")
    assert bool(table.loc["Cu", "quantitative"]) is True
    assert bool(table.loc["Ag", "quantitative"]) is False
    assert pd.isna(table.loc["W", "quantitative"])
    assert table.loc["Ag", "recovery_factor"] == pytest.approx(5.65)
    wide = _wide({"Ag": [10.0], "Pb": [20.0], "Cu": [30.0]})
    gated, excluded = workflow._gate(wide, table.reset_index(), "p")
    assert set(excluded) == {"Ag"}
    ratio = zonation.Quantity("Ag_Pb", numerator="Ag", denominator="Pb")
    assert zonation.quantity_bounds(gated, ratio).state.tolist() == ["absent"]
    reason = workflow._excluded_reason(ratio, excluded, "Vanta")
    assert reason is not None and "not quantitative" in reason


def _flat(easting, northing):
    return np.zeros(np.broadcast_shapes(np.shape(easting), np.shape(northing)))


def test_drilled_readings_keep_limits_rereads_and_their_own_depth():
    position = HolePosition("H1", 100.0, 200.0, 0.0, 0.0, 0.0, 90.0, 60.0, 100.0, None, "test")
    analyses = pd.DataFrame(
        [
            ("H1", "S1", 9.75, 10.5, 10.0, "Cu", 0.5, "%", False, np.nan, "core"),
            ("H1", "S1", 9.75, 10.5, 10.0, "Zn", 0.0, "%", True, 0.002, "core"),
            ("H1", "S1", 9.9, 10.1, 10.0, "Cu", 0.4, "%", False, np.nan, "core"),
            ("H1", "L1", 20.0, 22.0, np.nan, "Cu", 0.1, "%", False, np.nan, "lab"),
        ],
        columns=[
            "hole_id", "sample_id", "from_m", "to_m", "depth_m", "element", "value", "unit",
            "censored", "detection_limit", "source",
        ],
    ).assign(flagged=False)  # fmt: skip
    holes = SimpleNamespace(analyses=analyses, positions=lambda: {"H1": position})
    intervals, wide = zonation_sources.drill_intervals(
        holes,
        terrain=_flat,
        sources={"core": {"label": "core pXRF", "instrument": "Vanta"}, "lab": {"label": "lab"}},
    )
    assert len(intervals) == 3  # the re-read of 10 m stays its own row
    first = intervals.index[(intervals.source == "core") & (intervals.reread == 0)][0]
    assert intervals.loc[first, "mid_m"] == 10.0
    assert wide["value"].loc[first, "Cu"] == pytest.approx(5000.0)
    assert wide["value"].loc[first, "Zn"] == pytest.approx(20.0)
    assert bool(wide["censored"].loc[first, "Zn"])
    lab = intervals.index[intervals.source == "lab"][0]
    assert intervals.loc[lab, "mid_m"] == 21.0
    # An inclined hole puts its reading east of the collar, at half the depth along the dip.
    assert intervals.loc[first, "easting"] == pytest.approx(105.0, abs=1e-6)
    assert intervals.loc[first, "elevation"] == pytest.approx(-10.0 * np.sin(np.radians(60)))


def _vanta(path: Path, rows):
    frame = pd.DataFrame(
        {
            "Instrument Serial Num": [801119] * len(rows),
            "Reading #": range(1, len(rows) + 1),
            "Date": ["2026-09-01"] * len(rows),
            "Time": [f"11:{i:02d}:00" for i in range(len(rows))],
            "Units": ["PPM"] * len(rows),
            "Sample ID": [r[0] for r in rows],
            "Cu Concentration": [r[1] for r in rows],
            "Cu Error1s": [1.0] * len(rows),
            "Zn Concentration": [r[2] for r in rows],
            "Zn Error1s": [1.0] * len(rows),
            "Pb Concentration": [r[3] for r in rows],
            "Pb Error1s": [2.0] * len(rows),
            "Easting_UTM49N": [r[4] for r in rows],
            "Northing_UTM49N": [r[5] for r in rows],
        }
    )
    frame.to_excel(path, index=False)


def test_trench_readings_are_numbered_from_their_codes_and_leave_controls_out(tmp_path):
    path = tmp_path / "trench.xlsx"
    _vanta(
        path,
        [
            ("NU26-DT-TR04-CH-001", 20, 40, 10, None, None),
            ("NU26-DT-TR04-CH-002", 25, 50, "<LOD", None, None),
            ("502d", 7700, 300, 30, None, None),
            ("no number", 10, 10, 10, None, None),
        ],
    )
    readings, wide, notes = zonation_sources.trench_readings(
        [{"trench_id": "TR2604", "instrument": "Vanta", "path": path}],
        resolve=Path,
        elements=["Cu", "Pb", "Zn"],
    )
    assert readings.sample_number.tolist() == [1, 2]
    assert bool(wide["censored"].loc[1, "Pb"])
    # The limit is three counting errors, never zero.
    assert wide["value"].loc[1, "Pb"] == pytest.approx(6.0)
    assert any("without a sample number" in note for note in notes)


def _soil_campaign(root: Path) -> None:
    rng = np.random.default_rng(3)
    rows = []
    for i in range(12):
        for j in range(12):
            east = 600000.0 + i * 100.0
            north = 5400000.0 + j * 100.0
            cu = 20.0 * np.exp(i / 6.0) * rng.lognormal(0, 0.1)
            zn = 50.0 * rng.lognormal(0, 0.1)
            pb = 20.0 * np.exp(-j / 8.0) * rng.lognormal(0, 0.1)
            rows.append((f"S{i:02d}{j:02d}", round(cu, 1), round(zn, 1), round(pb, 1), east, north))
    _vanta(root / "soil.xlsx", rows)
    (root / "pxrf.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "name": "Test",
                "epsg": 32649,
                "elements": ["Cu", "Zn", "Pb"],
                "populations": [
                    {"id": "soil", "name": "Soil", "sources": [{"id": "a", "path": "soil.xlsx"}]}
                ],
            }
        ),
        encoding="utf-8",
    )
    gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["licence"]}, geometry=[box(599900, 5399900, 601200, 5401200)], crs=32649
    ).to_file(root / "boundary.gpkg", driver="GPKG")


def _spec(root: Path) -> dict:
    return {
        "project": "Test",
        "epsg": 32649,
        "boundary": "boundary.gpkg",
        "pxrf_spec": "pxrf.json",
        "input_root": ".",
        "calibration": {"maximum_crm_bias_pct": 100.0, "instruments": {"Vanta": "soil"},
                        "basis": "test"},
        "surface": [
            {"population": "soil", "label": "Soil, Vanta", "medium": "soil", "instrument": "Vanta"}
        ],
        "quantities": [
            {"name": "Cu_Zn", "numerator": "Cu", "denominator": "Zn", "proximal": "high",
             "basis": "Cu nearer the source than Zn."},
            {"name": "Zn_Pb", "numerator": "Zn", "denominator": "Pb", "proximal": "high",
             "basis": "Zn nearer the source than Pb."},
        ],
        "grid": {"cell_m": 50.0, "max_lag_m": 900.0, "minimum_index_skill": 0.0, "basis": "test"},
    }  # fmt: skip


def test_the_operation_delivers_its_package_sheets_and_summary(tmp_path):
    _soil_campaign(tmp_path)
    path = tmp_path / "zonation.json"
    path.write_text(json.dumps(_spec(tmp_path)), encoding="utf-8")
    sources = workflow.source_paths(json.loads(path.read_text()), tmp_path)
    assert {p.name for p in sources} == {"boundary.gpkg", "pxrf.json", "soil.xlsx"}
    result = workflow.execute(
        path, tmp_path / "out", data_prefix="T", project_name="Test", run_id="r1"
    )
    assert result["surface"]["soil"] == {"Cu_Zn": "mapped", "Zn_Pb": "mapped"}
    out = tmp_path / "out"
    summary = json.loads((out / "T_Geochemical_Zonation_Summary.json").read_text("utf-8"))
    population = summary["surface"][0]
    assert population["station_spacing_m"] == pytest.approx(100.0)
    assert population["reach_m"] == pytest.approx(150.0)
    assert set(population["proximity_index"]["quantities"]) == {"Cu_Zn", "Zn_Pb"}
    highs = population["vectors"]["proximity_index"]["highs"]
    assert highs and highs[0]["rank"] == 1
    counts = pd.DataFrame(summary["data_counts"]).set_index("element")
    assert counts.loc["Cu", "measured"] == 144
    layers = gpd.list_layers(out / "T_Geochemical_Zonation.gpkg").name.tolist()
    assert {"soil_samples", "soil_grid", "soil_vectors", "data_counts"} <= set(layers)
    grid = gpd.read_file(out / "T_Geochemical_Zonation.gpkg", layer="soil_grid")
    assert {"Cu_Zn_p10", "Cu_Zn_p50", "Cu_Zn_p90", "proximity_index"} <= set(grid.columns)
    sheets = out / "T_Geochemical_Zonation_Sheets"
    names = {p.name for p in sheets.glob("*.png")}
    assert {"00_Zonation_Summary.png", "soil_00_proximity_index.png", "soil_01_Cu_Zn.png"} <= names
    methods = json.loads((sheets / "Map_Methods.json").read_text("utf-8"))
    scales = [s["color_scale"] for s in methods["sheets"] if s.get("quantity") == "Cu_Zn"]
    assert scales[0]["normalization"] == "log" and scales[0]["palette_name"] == "YlOrRd"


def test_the_specification_names_its_keys_and_every_instrument_s_calibration(tmp_path):
    assert operation_spec("interpretation.geochemical-zonation").native_keys == workflow.SPEC_KEYS
    spec = _spec(tmp_path)
    spec["calibration"]["instruments"] = {"Bruker": "soil"}
    with pytest.raises(ValueError, match="without a calibration population"):
        workflow.ZonationSpec.model_validate(spec)
    path = tmp_path / "spec.json"
    path.write_text(json.dumps({**_spec(tmp_path), "colours": "rainbow"}), encoding="utf-8")
    with pytest.raises(ValueError, match="no consumer reads"):
        workflow.load_spec(path)


def test_a_population_without_an_index_still_delivers_its_grid(tmp_path):
    _soil_campaign(tmp_path)
    spec = _spec(tmp_path)
    spec["quantities"] = spec["quantities"][:1]
    path = tmp_path / "zonation.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    workflow.execute(path, tmp_path / "out", data_prefix="T", project_name="Test", run_id="r1")
    package = tmp_path / "out" / "T_Geochemical_Zonation.gpkg"
    assert "soil_grid" in gpd.list_layers(package).name.tolist()
    summary = json.loads(
        (tmp_path / "out" / "T_Geochemical_Zonation_Summary.json").read_text("utf-8")
    )
    assert "proximity_index" not in summary["surface"][0]["vectors"]
    assert any(line.startswith("No proximity index") for line in summary["findings"])


def test_a_reading_below_an_unrecorded_limit_is_counted_below_detection_not_absent():
    wide = wide_values(
        pd.DataFrame({"Cu": [12.0, np.nan, 3.0, np.nan]}),
        pd.DataFrame({"Cu": [False, True, True, False]}),
    )
    (row,) = zonation_sources.data_counts(wide, source="s", kind="k", elements=["Cu"])
    assert (row["measured"], row["below_detection"], row["limit_unknown"], row["absent"]) == (
        1,
        2,
        1,
        1,
    )


def test_a_consumer_binds_only_the_campaign_populations_it_reads(tmp_path):
    from mining_pipeline.core.geochemistry.pxrf_campaign import load_spec
    from mining_pipeline.core.geochemistry.pxrf_campaign.ingest import campaign_source_paths

    _soil_campaign(tmp_path)
    campaign = load_spec(tmp_path / "pxrf.json")
    assert [p.name for p in campaign_source_paths(campaign, {"soil"})] == ["soil.xlsx"]
    with pytest.raises(ValueError, match="no population"):
        campaign_source_paths(campaign, {"rock"})


def test_geochemical_quantities_take_the_shared_scientific_scales():
    assert color_ramps.quantity_style("element_ratio").normalization == "log"
    assert color_ramps.quantity_style("concentration_ppm").ramp == "geochemistry"
    assert color_ramps.quantity_style("proximity_index").normalization == "symmetric"
    scale = color_ramps.resolve_scale(
        color_ramps.quantity_style("exceedance_probability"), [0.2, 0.3]
    )
    assert (scale.minimum, scale.maximum) == (0.0, 1.0)
