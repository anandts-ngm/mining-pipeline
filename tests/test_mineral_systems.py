"""Mineral-system maps show where each declared surface assemblage is best expressed in an area."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import box

from mining_pipeline.core.remote_sensing import indicator_floor, mineral_inputs
from mining_pipeline.core.remote_sensing import mineral_systems as ms
from tests.helpers.rasters import write_raster

LIBRARY = Path(__file__).resolve().parents[1] / "config" / "methodology" / "mineral_systems.json"
EPSG = 32649
X0, Y1, CELL, SIZE = 600000.0, 5403000.0, 30.0, 100


def _raster(tmp_path, name, values, bands_from="AST_07XT", surface=True, acquisition=None):
    """An ASTER index on the grid. By default its bands are crosstalk-corrected surface
    reflectance, so the band-5 indices are read and featureless values hold; the L1B case is
    tested on its own. Each index is its own acquisition unless one is named, so the feature
    rules are tested apart from the rule that one acquisition counts once."""

    path = tmp_path / f"{name}.tif"
    write_raster(
        path,
        values.astype("float32"),
        crs=EPSG,
        transform=from_origin(X0, Y1, CELL, CELL),
        nodata=np.nan,
    )
    return ms.Product(
        "geology", "ASTER_TEST", "ASTER L1B", name, path, "0" * 64,
        surface=surface, bands_from=bands_from, acquisition=acquisition or f"ASTER {name}",
    )  # fmt: skip


def _scene(tmp_path):
    """Background near 1 everywhere; a porphyry block (rows and columns 20-34) high in white mica,
    kaolinite, chlorite and ferric iron; an east-west silica strip (rows 70-72, columns 40-79);
    and a vegetated patch (rows 80-94, columns 5-19) high in white mica that NDVI must remove.
    The kaolinite is seen through the argillic proxy, which reads band 5 alone: the kaolinite
    index also rises on white mica and would not be a group of its own beside it."""

    rng = np.random.default_rng(1)

    def background():
        return 1.0 + 0.05 * rng.random((SIZE, SIZE))

    porphyry = (slice(20, 35), slice(20, 35))
    products = []
    for name in (
        "SWIR_AlOH_Proxy",
        "SWIR_Argillic_Proxy",
        "SWIR_MgOH_Carbonate_Proxy",
        "VNIR_Ferric_Proxy",
    ):
        values = background()
        values[porphyry] = 2.0
        if name == "SWIR_AlOH_Proxy":
            values[80:95, 5:20] = 3.0
        products.append(_raster(tmp_path, name, values))
    quartz = background()
    quartz[70:73, 40:80] = 2.0
    products.append(_raster(tmp_path, "TIR_Quartz_Index", quartz))
    ndvi = np.full((SIZE, SIZE), 0.1)
    ndvi[80:95, 5:20] = 0.6
    products.append(_raster(tmp_path, "VNIR_NDVI", ndvi))
    return products


def _spec(**values):
    return ms.MineralSystemsSpec(
        project="Test",
        epsg=EPSG,
        boundary="area.gpkg",
        library=str(LIBRARY),
        percentile=97.0,
        **values,
    )


def test_the_shipped_library_declares_every_system_the_owner_named():
    library = ms.load_library(LIBRARY)
    assert {"porphyry", "epithermal", "skarn", "vms", "bif", "greisen", "quartz_veins"} <= set(
        library.systems
    )
    assert library.systems["porphyry"].minimum_groups == 3
    # No published rule sets how many groups make a candidate area, and each count says so.
    for name, system in library.systems.items():
        assert system.minimum_groups_basis.startswith("Judgement: ") or len(system.groups) == 1, (
            name
        )
    # The Sentinel-2 ratios and the EMIT depths name the source their method was checked in.
    cited = {
        "IronOxideIndex_B04B02": "van der Werff and van der Meer 2016",
        "FerricIndex_B11B08": "van der Werff and van der Meer 2016",
        **{
            i.key: "Clark and Roush 1984"
            for g in library.groups.values()
            for i in g.indicators
            if i.key.startswith("EMIT_")
        },
    }
    assert len(cited) == 7
    bases = {i.key: i.basis for g in library.groups.values() for i in g.indicators}
    for key, source in cited.items():
        assert source in bases[key], key
    for author in ("van der Werff", "Clark, R.N. and Roush", "Benjamini", "Theiler", "Saura"):
        assert any(reference.startswith(author) for reference in library.references)
    # No multispectral indicator measures ferrous iron: the group is declared, so the systems
    # holding it count it as not shown, with the reason and the product it no longer reads.
    ferrous = library.groups["ferrous_iron"]
    assert not ferrous.indicators and ferrous.unmapped
    assert ferrous.not_read == ["FerrousIndex_B12B08"]
    assert all("ferrous_iron" in library.systems[name].groups for name in ("skarn", "vms", "bif"))


def test_a_group_without_indicators_says_why():
    library = json.loads(LIBRARY.read_text(encoding="utf-8"))
    del library["groups"]["ferrous_iron"]["unmapped"]
    with pytest.raises(ValueError, match="unmapped"):
        ms.Library.model_validate(library)


def test_a_system_naming_an_undeclared_group_is_refused():
    library = json.loads(LIBRARY.read_text(encoding="utf-8"))
    library["systems"]["porphyry"]["groups"].append("topaz")
    with pytest.raises(ValueError, match="unknown groups"):
        ms.Library.model_validate(library)


def test_emissivity_indices_follow_ninomiya():
    e = {band: np.array([0.95]) for band in ms.EMISSIVITY_BANDS}
    e.update({"10": np.array([0.7]), "11": np.array([0.8]), "12": np.array([0.7])})
    assert ms.emissivity_index("quartz", e)[0] == pytest.approx(0.8**2 / (0.7 * 0.7))
    assert ms.emissivity_index("carbonate", e)[0] == pytest.approx(1.0)
    assert ms.emissivity_index("mafic", e)[0] == pytest.approx(0.7 * 0.95**3 / 0.95**4)


def test_the_porphyry_block_the_silica_strip_and_the_ranking_are_found(tmp_path):
    area = gpd.GeoDataFrame(geometry=[box(X0, Y1 - SIZE * CELL, X0 + SIZE * CELL, Y1)], crs=EPSG)  # ty: ignore[no-matching-overload]
    out = tmp_path / "out"
    summary = ms.map_mineral_systems(
        _spec(), ms.load_library(LIBRARY), area, _scene(tmp_path), out, read_vector=None
    )
    porphyry = summary["systems"]["porphyry"]
    assert porphyry["candidates"] >= 1
    best = porphyry["top_candidates"][0]
    assert set(best["groups_anomalous"].split(", ")) == {
        "sericite",
        "kaolinite",
        "chlorite_epidote",
        "ferric_oxide",
    }
    # The block's centre lies 27.5 cells from the north-west corner.
    assert best["centroid"] == pytest.approx([X0 + 27.5 * CELL, Y1 - 27.5 * CELL], abs=CELL)
    # Groups no product observes are reported, not counted against the system: no scene here
    # holds the alunite index. Jarosite is not a porphyry group: no indicator measures it.
    assert summary["systems"]["epithermal"]["groups_not_observed"] == ["alunite"]
    assert porphyry["groups_not_observed"] == [] and "jarosite" not in porphyry["groups"]
    # Observed, observable and testable ground are published apart (SAT-02).
    states = porphyry["support_states"]
    assert states["any_group_observed"] >= states["groups_observable"] >= states["testable"]
    assert states["any_group_observed"] == porphyry["area_observed_fraction"]
    assert (out / states["capacity_path"]).is_file()
    # The vegetated patch's high white-mica values are masked by its scene's NDVI.
    candidates = gpd.read_file(out / "Mineral_Systems.gpkg", layer="porphyry_candidates")
    assert not candidates.intersects(
        box(X0 + 5 * CELL, Y1 - 95 * CELL, X0 + 20 * CELL, Y1 - 80 * CELL)
    ).any()
    # The silica strip is one elongate east-west trend.
    trends = gpd.read_file(out / "Mineral_Systems.gpkg", layer="silica_trends")
    assert len(trends) == 1
    assert trends.grid_azimuth_deg.iloc[0] == pytest.approx(90.0, abs=5.0)
    assert trends.length_m.iloc[0] == pytest.approx(40 * CELL, rel=0.1)
    # Surrogates of the silica map that keep how far its anomalies cluster but no direction
    # draw no trend this long, so this one is not chance.
    chance = summary["silica_trend_null"]
    assert (chance["trends"], chance["null_p95"]) == (1, 0.0)
    assert chance["p_value"] < 0.01
    assert "not evidence of structure" in chance["reading"]
    assert chance["reading"] in summary["qualification"]
    # The ranking calls the block's assemblage most like porphyry and keeps it a ranking.
    zone = summary["assemblage_zones"][0]
    # The zone shows white mica, kaolinite, chlorite and ferric iron: four of porphyry's five
    # groups and nothing porphyry does not predict, so 4/5; greisen shares two groups but leaves
    # two shown groups unexplained (2/5).
    assert zone["most_like"] == zone["most_like_systems"] == "porphyry"
    assert zone["most_like_share"] == pytest.approx(4 / 5, abs=1e-3)
    assert "porphyry" in zone["candidate_systems"].split(", ")
    assert zone["runner_up"] and zone["shared_groups"]
    assert "not that a deposit exists" not in summary["qualification"]
    assert "never that a deposit exists" in summary["qualification"]
    # SAT-08: the surrogates keep the spectra of the rank-normalised values, not the values.
    assert "keep every indicator's values" not in summary["qualification"]
    assert "relative to that surrogate model alone" in summary["qualification"]
    assert (out / "systems" / "porphyry.tif").is_file() and (
        out / "groups" / "silica.tif"
    ).is_file()


def _satellite(tmp_path, scene, name, values):
    path = tmp_path / f"{scene}_{name}.tif"
    write_raster(
        path,
        values.astype("float32"),
        crs=EPSG,
        transform=from_origin(X0, Y1, CELL, CELL),
        nodata=np.nan,
    )
    return ms.Product("satellite", scene, scene.split("_")[0], name, path, "0" * 64)


def _area():
    return gpd.GeoDataFrame(geometry=[box(X0, Y1 - SIZE * CELL, X0 + SIZE * CELL, Y1)], crs=EPSG)  # ty: ignore[no-matching-overload]


def _record(summary, indicator):
    return next(item for item in summary["indicators"] if item["indicator"] == indicator)


def test_noise_is_the_spread_of_neighbouring_differences_and_ignores_copied_pixels():
    rng = np.random.default_rng(3)
    values = 0.2 + rng.normal(0.0, 0.01, (200, 200))
    assert indicator_floor.native_noise(values) == pytest.approx(0.01, rel=0.05)
    # Nearest-neighbour resampling copies each pixel into its neighbour; the copies carry no
    # noise and are left out, so the estimate holds.
    copied = np.repeat(np.repeat(values, 2, axis=0), 2, axis=1)
    assert indicator_floor.native_noise(copied) == pytest.approx(0.01, rel=0.1)
    assert np.isnan(indicator_floor.native_noise(np.full((3, 3), 0.2)))


def test_a_product_at_10_m_and_its_20_m_means_land_on_the_grid_alike(tmp_path):
    """The satellite run delivers a 10 m band's index at 10 m and a SWIR index at 20 m; the
    mapping averages either onto its own grid, so the grid reads the same ground from both."""

    area = gpd.GeoDataFrame(geometry=[box(X0, Y1 - 240, X0 + 240, Y1)], crs=EPSG)  # ty: ignore[no-matching-overload]
    grid = ms.area_grid(area, EPSG, 30.0)
    rng = np.random.default_rng(5)
    fine = 0.8 + rng.normal(0.0, 0.05, (24, 24))
    coarse = fine.reshape(12, 2, 12, 2).mean(axis=(1, 3))
    paths = {}
    for name, values, cell in (("fine", fine, 10.0), ("coarse", coarse, 20.0)):
        paths[name] = tmp_path / f"{name}.tif"
        write_raster(
            paths[name],
            values.astype("float32"),
            crs=EPSG,
            transform=from_origin(X0, Y1, cell, cell),
            nodata=np.nan,
        )
    from_fine, from_coarse = ms.on_grid(paths["fine"], grid), ms.on_grid(paths["coarse"], grid)
    exact = fine.reshape(8, 3, 8, 3).mean(axis=(1, 3))
    assert from_fine == pytest.approx(exact, abs=1e-6)
    # A 20 m pixel straddles two 30 m cells, so the grid weighs it by the area it covers there.
    assert from_coarse == pytest.approx(exact, abs=0.02)
    assert ms.native_pixel_m(paths["fine"], grid) == 10.0
    assert ms.native_pixel_m(paths["coarse"], grid) == 20.0


def test_a_band_depth_with_no_absorption_above_its_noise_is_never_anomalous(tmp_path):
    """The area percentile always picks cells; the floor keeps it from calling a depth below
    zero an absorption, as the review found for the 2.20 um depth at Nergui Undur."""

    rng = np.random.default_rng(2)
    depth = -0.04 + 0.002 * rng.standard_normal((SIZE, SIZE))
    depth[20:35, 20:35] = -0.01
    library = ms.load_library(LIBRARY)
    (tmp_path / "flat").mkdir()
    flat = _satellite(tmp_path / "flat", "EMIT_TEST", "EMIT_Ferric_0p88um", depth)
    summary = ms.map_mineral_systems(
        _spec(systems=["bif"]), library, _area(), [flat], tmp_path / "out", read_vector=None
    )
    record = _record(summary, "EMIT_Ferric_0p88um")
    assert record["anomalous_cells"] == 0 and record["binding"] == "noise floor"
    assert record["featureless"] == 0 and record["feature"] == "fe_crystal_field_0p9um"
    assert record["floor"] == pytest.approx(3 * record["noise"], abs=1e-5)
    assert record["noise"] == pytest.approx(0.002, rel=0.15)
    assert record["percentile_threshold"] < 0 < record["floor"]
    # A real absorption above the floor is anomalous, and only there.
    depth[20:35, 20:35] = 0.05
    (tmp_path / "real").mkdir()
    real = _satellite(tmp_path / "real", "EMIT_TEST", "EMIT_Ferric_0p88um", depth)
    summary = ms.map_mineral_systems(
        _spec(systems=["bif"]), library, _area(), [real], tmp_path / "out2", read_vector=None
    )
    assert _record(summary, "EMIT_Ferric_0p88um")["anomalous_cells"] == 15 * 15
    assert summary["noise_multiple"] == library.anomaly.noise_multiple == 3


def test_groups_seen_only_through_one_shared_feature_count_once(tmp_path):
    """Chlorite and calcite both absorb at 2.33 um (ASTER band 8): anomalous only there they are
    one group, and two only where the calcite also shows its 11.3 um emissivity minimum."""

    m, c = ("m",), ("c",)
    assert ms.independent_count({"chlorite_epidote": {m}, "carbonate": {m}}) == 1
    assert ms.independent_count({"chlorite_epidote": {m}, "carbonate": {m, c}}) == 2
    assert ms.independent_count({"a": {("f",)}, "b": {("f",)}, "c": {("g",), ("h",)}}) == 2
    skarn = ["carbonate", "chlorite_epidote", "ferrous_iron", "ferric_oxide"]
    share, matched = ms.zone_share(skarn, {"chlorite_epidote": {m}, "carbonate": {m}})
    assert (share, matched) == (pytest.approx(1 / 4), 1)
    rng = np.random.default_rng(4)

    def block():
        values = 1.0 + 0.05 * rng.random((SIZE, SIZE))
        values[20:35, 20:35] = 2.0
        return values

    products = [_raster(tmp_path, name, block()) for name in ("SWIR_MgOH_Carbonate_Proxy",
                                                             "SWIR_Calcite_Index")]  # fmt: skip
    library = ms.load_library(LIBRARY)
    out = tmp_path / "one"
    summary = ms.map_mineral_systems(
        _spec(systems=["skarn"]), library, _area(), products, out, read_vector=None
    )
    assert summary["systems"]["skarn"]["candidates"] == 0
    assert summary["systems"]["skarn"]["area_ha_by_groups_anomalous"]["1"] >= 15 * 15 * 0.09
    products.append(_raster(tmp_path, "TIR_Carbonate_Index", block()))
    summary = ms.map_mineral_systems(
        _spec(systems=["skarn"]), library, _area(), products, tmp_path / "two", read_vector=None
    )
    (candidate,) = summary["systems"]["skarn"]["top_candidates"]
    assert set(candidate["groups_anomalous"].split(", ")) == {"carbonate", "chlorite_epidote"}
    frame = gpd.read_file(tmp_path / "two" / "Mineral_Systems.gpkg", layer="skarn_candidates")
    assert frame.groups_count.iloc[0] == 2
    # Where the 11.3 um index observes, it answers for carbonate before the calcite index, whose
    # band 8 the chlorite's MgOH absorption also lowers, so the two groups share no feature.
    assert not frame.shared_features.iloc[0]


def _aster_scene(shape, rng, depressed: dict[str, float], block):
    """The ASTER SWIR indices of a flat spectrum with 1 % noise in each band, each band of
    ``depressed`` lowered by its share inside ``block``."""

    from mining_pipeline.core.remote_sensing.aster_spectral import spectral_indices

    bands = {band: 0.3 * (1.0 + 0.01 * rng.standard_normal(shape)) for band in "456789"}
    for band, share in depressed.items():
        bands[band][block] *= 1.0 - share
    return {
        name: values
        for name, (values, _, _) in spectral_indices(bands, telescopes=("SWIR",)).items()
    }


def test_white_mica_alone_is_one_group_though_it_raises_the_kaolinite_index(tmp_path):
    """The kaolinite index (R4/R5)(R8/R6) divides by band 6, so a 2.20 um absorption with band
    5 untouched raises it as it raises the AlOH proxy: one absorption, one group."""

    library = ms.load_library(LIBRARY)
    declared = {i.key: i.responds_to for g in library.groups.values() for i in g.indicators}
    assert declared["SWIR_Kaolinite_Index"] == ("aloh_2p17um", "aloh_2p20um")
    assert declared["SWIR_Alunite_Index"] == ("aloh_2p17um", "mgoh_co3_2p33um")
    assert declared["SWIR_AlOH_Proxy"] == ("aloh_2p20um",)
    block = (slice(20, 35), slice(20, 35))
    indices = _aster_scene((SIZE, SIZE), np.random.default_rng(6), {"6": 0.08}, block)
    # The formulas do what the library declares of them.
    assert np.median(indices["SWIR_Kaolinite_Index"][block]) > 1.05
    assert np.median(indices["SWIR_Argillic_Proxy"][block]) < 1.0
    products = [
        _raster(tmp_path, name, indices[name]) for name in ("SWIR_AlOH_Proxy", "SWIR_Kaolinite_Index")
    ]  # fmt: skip
    out = tmp_path / "out"
    summary = ms.map_mineral_systems(
        _spec(systems=["greisen"]), library, _area(), products, out, read_vector=None
    )
    import rasterio

    with rasterio.open(out / "groups" / "sericite.tif") as raster:
        assert (raster.read(1)[block] == 1).mean() > 0.95
    with rasterio.open(out / "groups" / "kaolinite.tif") as raster:
        assert (raster.read(1)[block] == 1).mean() > 0.7
    greisen = summary["systems"]["greisen"]
    assert greisen["candidates"] == 0 and set(greisen["area_ha_by_groups_anomalous"]) == {"1"}
    assert _record(summary, "SWIR_Kaolinite_Index")["also_responds_to"] == ["aloh_2p20um"]
    # A response to two features is taken by either: it adds a group only where the group it
    # shares a feature with has another response of its own.
    white_mica, kaolinite_index = ("aloh_2p20um",), ("aloh_2p17um", "aloh_2p20um")
    argillic, alunite_index = ("aloh_2p17um",), ("aloh_2p17um", "mgoh_co3_2p33um")
    count = ms.independent_count
    assert count({"sericite": {white_mica}, "kaolinite": {kaolinite_index}}) == 1
    assert count({"sericite": {white_mica}, "kaolinite": {kaolinite_index, argillic}}) == 2
    assert count({"alunite": {alunite_index}, "chlorite_epidote": {("mgoh_co3_2p33um",)}}) == 1
    assert count({"alunite": {alunite_index}, "kaolinite": {argillic}}) == 1
    # A chlorite or calcite absorption in band 8 raises the alunite index as band 5 would.
    chlorite = _aster_scene((SIZE, SIZE), np.random.default_rng(7), {"8": 0.08}, block)
    assert np.median(chlorite["SWIR_Alunite_Index"][block]) > 1.05
    undeclared = json.loads(LIBRARY.read_text(encoding="utf-8"))
    undeclared["groups"]["kaolinite"]["indicators"][0]["also_responds_to"] = ["aloh_2p19um"]
    with pytest.raises(ValueError, match="undeclared features"):
        ms.Library.model_validate(undeclared)


def test_a_ratio_with_distant_shoulders_stands_on_the_area_median_not_on_one(tmp_path):
    """The argillic proxy (R4+R6)/(2 R5) lies near 1.25 on ground with no absorption, because
    band 4 is far from band 5: a floor of 1 plus the noise would lie below every value and
    leave the percentile alone to call the top of a featureless scene anomalous."""

    library = ms.load_library(LIBRARY)
    without = {
        i.key for g in library.groups.values() for i in g.indicators if i.featureless is None
    }
    assert {
        "SWIR_Argillic_Proxy", "SWIR_Alunite_Index", "IronOxideIndex_B04B02",
        "FerricIndex_B11B08",
    } <= without  # fmt: skip
    rng = np.random.default_rng(8)
    flat = 1.25 + 0.01 * rng.standard_normal((SIZE, SIZE))
    summary = ms.map_mineral_systems(
        _spec(systems=["greisen"]), library, _area(),
        [_raster(tmp_path, "SWIR_Argillic_Proxy", flat)], tmp_path / "out", read_vector=None,
    )  # fmt: skip
    record = _record(summary, "SWIR_Argillic_Proxy")
    assert record["featureless"] is None and record["binding"] == "noise floor"
    assert record["floor_baseline"] == pytest.approx(1.25, abs=0.001)
    assert record["floor"] == pytest.approx(1.25 + 3 * 0.01, abs=0.003)
    # Three noise deviations above the median leave the 0.13 % a normal tail holds, not the
    # top 3 % the percentile alone would call.
    assert record["anomalous_cells"] < 0.004 * SIZE * SIZE
    assert summary["groups"]["kaolinite"]["anomalous_fraction"] < 0.004


def _dated(tmp_path, scene, values):
    path = tmp_path / f"{scene}.tif"
    write_raster(
        path,
        values.astype("float32"),
        crs=EPSG,
        transform=from_origin(X0, Y1, CELL, CELL),
        nodata=np.nan,
    )
    return ms.Product("geology", scene, "ASTER L1B", "SWIR_AlOH_Proxy", path, "0" * 64)


def test_an_indicator_read_on_several_dates_needs_half_of_them_and_at_least_two(tmp_path):
    """Each date calls its own top share of cells, so a union over three dates would call up to
    three times as many and count a response seen once like one seen every time."""

    rng = np.random.default_rng(9)
    once, twice = (slice(10, 17), slice(10, 17)), (slice(30, 37), slice(30, 37))
    alone, of_two, both = (
        (slice(60, 67), slice(10, 17)),
        (slice(60, 67), slice(40, 47)),
        (slice(60, 67), slice(70, 77)),
    )
    # The background lies below 1, the proxy's featureless value, so only the blocks rise
    # above the floor.
    first, second, third = (0.9 + 0.02 * rng.random((SIZE, SIZE)) for _ in range(3))
    for block in (once, twice, alone, of_two, both):
        first[block] = 2.0
    second[twice] = second[both] = 2.0
    # Only the first date observes the columns of ``alone``; the third misses ``of_two`` and
    # ``both`` as well.
    second[55:75, :25] = third[55:75, :25] = np.nan
    third[55:75, 25:] = np.nan
    products = [
        _dated(tmp_path, scene, values)
        for scene, values in (("ASTER_2001", first), ("ASTER_2004", second), ("ASTER_2005", third))
    ]
    out = tmp_path / "out"
    summary = ms.map_mineral_systems(
        _spec(systems=["greisen"]), ms.load_library(LIBRARY), _area(), products, out,
        read_vector=None,
    )  # fmt: skip
    import rasterio

    with rasterio.open(out / "groups" / "sericite.tif") as raster:
        sericite = raster.read(1)
    # Seen on one date of three, and on one of the two that observe the cell: not anomalous.
    assert (sericite[once] == 0).all() and (sericite[of_two] == 0).all()
    # Seen on two of three, on both of two, and on the only date that observes the cell.
    assert (sericite[twice] == 1).all() and (sericite[both] == 1).all()
    assert (sericite[alone] == 1).all()
    # Each date's own record still counts what that date called anomalous.
    cells = {item["scene"]: item["anomalous_cells"] for item in summary["indicators"]}
    assert cells == {"ASTER_2001": 5 * 49, "ASTER_2004": 2 * 49, "ASTER_2005": 0}
    group = summary["groups"]["sericite"]
    assert group["anomalous_cells"] == 3 * 49
    assert group["anomalous_fraction"] == pytest.approx(3 * 49 / SIZE**2, abs=1e-4)
    assert "at least two" in summary["qualification"]


def test_a_system_no_indicator_observes_is_recorded_as_untested_not_as_nan(tmp_path):
    """A coverage that cannot be computed is null with its reason; a bare NaN in the summary
    would stop every reader that loads it strictly."""

    from mining_pipeline.strict_json import load_json

    rng = np.random.default_rng(10)
    values = 1.0 + 0.05 * rng.random((SIZE, SIZE))
    values[20:35, 20:35] = 2.0
    out = tmp_path / "out"
    summary = ms.map_mineral_systems(
        _spec(systems=["greisen", "skarn"]), ms.load_library(LIBRARY), _area(),
        [_raster(tmp_path, "SWIR_AlOH_Proxy", values)], out, read_vector=None,
    )  # fmt: skip
    skarn = summary["systems"]["skarn"]["coverage"]
    assert skarn["coverage"] is None and "none of the system's groups" in skarn["not_tested"]
    assert skarn["p_value"] is None and skarn["p_value_adjusted"] is None
    assert summary["systems"]["greisen"]["coverage"]["not_tested"] is None
    assert summary["groups"]["carbonate"]["anomalous_fraction"] is None
    written = cast("dict[str, Any]", load_json(out / ms.SUMMARY_FILE))
    assert written["systems"]["skarn"]["coverage"] == skarn


def test_coverage_and_zones_are_reported_against_surrogate_maps(tmp_path):
    """Aligned anomalies cover more than the surrogates' do; the record says by how much, where
    the observed value falls among the surrogate sets, and the same seed gives the same
    answer."""

    library = ms.load_library(LIBRARY)
    summary = ms.map_mineral_systems(
        _spec(systems=["porphyry", "greisen"]), library, _area(), _scene(tmp_path),
        tmp_path / "out", read_vector=None,
    )  # fmt: skip
    porphyry = summary["systems"]["porphyry"]["coverage"]
    assert porphyry["null_percentile"] >= 95 and porphyry["p_value"] <= 0.05
    assert porphyry["null_median"] < porphyry["coverage"] / 2
    # Where chance never reaches the minimum, the ratio has no denominator and is not given.
    assert porphyry["coverage_over_chance"] is None or porphyry["coverage_over_chance"] > 2
    null = summary["null"]
    assert (null["draws"], null["seed"]) == (library.null.draws, library.null.seed)
    assert null["zones"] == len(summary["assemblage_zones"]) >= 1
    zone = summary["assemblage_zones"][0]
    # The scene's background is white noise, whose surrogates scatter each group's anomalies
    # apart: chance draws no zone, so a zone's share has no chance zones to stand among, and the
    # record says the zones themselves are rarer than chance.
    assert null["null_zones_p95"] == 0 and null["null_best_share_p95"] is None
    assert zone["null_percentile"] is None and zone["p_value"] is None
    from mining_pipeline.products.mineral_systems_sheets import _null_statement

    assert "No surrogate set draws a zone" in _null_statement(summary)
    # Two systems and every zone are tested at once: each p-value stands beside its value
    # adjusted for the tests made together, and the zones above the null's 95th percentile
    # beside the number chance alone would put there.
    greisen = summary["systems"]["greisen"]["coverage"]
    assert porphyry["p_value"] <= porphyry["p_value_adjusted"] <= 2 * porphyry["p_value"]
    assert greisen["p_value"] <= greisen["p_value_adjusted"] <= 1.0
    assert null["zones_expected_above_null_p95"] is None
    ranked = gpd.read_file(tmp_path / "out" / "Mineral_Systems.gpkg", layer="assemblage_ranking")
    assert {"p_value", "p_value_adjusted"} <= set(ranked.columns)
    again = ms.map_mineral_systems(
        _spec(systems=["porphyry", "greisen"]), library, _area(), _scene(tmp_path),
        tmp_path / "again", read_vector=None,
    )  # fmt: skip
    assert again["systems"]["porphyry"]["coverage"] == porphyry


def test_dry_vegetation_hides_the_swir_depths_of_its_own_scene(tmp_path):
    """Dry grass absorbs at 2.10 um and mimics the 2.20 um feature: where the scene's cellulose
    depth rises above its floor its AlOH depth is not read, and without a cellulose depth the
    scene's SWIR depths are not used at all."""

    rng = np.random.default_rng(5)
    aloh = -0.02 + 0.002 * rng.standard_normal((SIZE, SIZE))
    aloh[20:35, 20:35] = 0.08
    aloh[60:75, 60:75] = 0.08
    # Bare soil has no cellulose absorption: its depth lies below zero (Nagler et al. 2003).
    cellulose = -0.02 + 0.002 * rng.standard_normal((SIZE, SIZE))
    cellulose[60:75, 60:75] = 0.1
    library = ms.load_library(LIBRARY)
    products = [
        _satellite(tmp_path, "EMIT_TEST", "EMIT_AlOH_Sericite_2p20um", aloh),
        _satellite(tmp_path, "EMIT_TEST", "EMIT_Cellulose_2p10um", cellulose),
    ]
    out = tmp_path / "screened"
    summary = ms.map_mineral_systems(
        _spec(systems=["greisen"]), library, _area(), products, out, read_vector=None
    )
    record = _record(summary, "EMIT_AlOH_Sericite_2p20um")
    assert record["dry_vegetation_screened_cells"] == 15 * 15
    assert record["anomalous_cells"] == 15 * 15
    import rasterio

    with rasterio.open(out / "groups" / "sericite.tif") as raster:
        sericite = raster.read(1)
    assert (sericite[20:35, 20:35] == 1).all() and (sericite[60:75, 60:75] == 255).all()
    assert "cannot be told" in summary["dry_vegetation"]["unscreened"]
    summary = ms.map_mineral_systems(
        _spec(systems=["greisen"]), library, _area(), products[:1], tmp_path / "bare",
        read_vector=None,
    )  # fmt: skip
    assert not summary["indicators"]
    assert any("has no EMIT_Cellulose_2p10um" in note for note in summary["notes"])


def _package(
    tmp_path,
    *,
    provenance=((), ()),
    systems=("porphyry", "greisen", "quartz_veins"),
    details=(),
):
    """A mapping of porphyry, greisen and quartz veins (or ``systems``) in ``out``, drawn as its
    package into ``drawn`` from the mapping's files, with a terrain, a mapped vein and a detail
    area over the porphyry block before ``details``; the grid's north-east corner lies outside
    the area. Returns the summary, the two folders and the package's facts."""

    from shapely.geometry import LineString, Polygon

    from mining_pipeline.products.mineral_systems import read_run
    from mining_pipeline.products.mineral_systems_sheets import write_package

    corner = [
        (X0, Y1 - SIZE * CELL), (X0 + SIZE * CELL, Y1 - SIZE * CELL),
        (X0 + SIZE * CELL, Y1 - 20 * CELL), (X0 + 80 * CELL, Y1), (X0, Y1),
    ]  # fmt: skip
    area = gpd.GeoDataFrame(geometry=[Polygon(corner)], crs=EPSG)  # ty: ignore[no-matching-overload]
    out = tmp_path / "out"
    summary = ms.map_mineral_systems(
        _spec(systems=list(systems)),
        ms.load_library(LIBRARY),
        area,
        _scene(tmp_path),
        out,
        read_vector=None,
    )
    terrain = tmp_path / "terrain.tif"
    rows, columns = np.mgrid[0:SIZE, 0:SIZE]
    write_raster(
        terrain,
        (1500.0 + 2.0 * columns + 20.0 * np.sin(rows / 8.0)).astype("float32"),
        crs=EPSG,
        transform=from_origin(X0, Y1, CELL, CELL),
        nodata=np.nan,
    )
    vein = LineString([(X0 + 40 * CELL, Y1 - 71.5 * CELL), (X0 + 80 * CELL, Y1 - 71.5 * CELL)])
    block = box(X0 + 15 * CELL, Y1 - 40 * CELL, X0 + 40 * CELL, Y1 - 15 * CELL)
    drawn = tmp_path / "drawn"
    facts = write_package(
        read_run(out),
        drawn,
        terrain=terrain,
        structures=[("Mapped quartz vein", [vein])],
        details=[("Porphyry block", block), *details],
        provenance=provenance,
    )
    return summary, out, drawn, facts


def test_the_package_draws_every_sheet_into_one_pdf(tmp_path, monkeypatch):
    from PIL import Image
    from pypdf import PdfReader

    from mining_pipeline.products import map_sheets
    from tests.helpers.sheets import a4_landscape, record

    panels = record(monkeypatch)
    _, _, drawn, facts = _package(tmp_path)
    names = [page.split("_", 2)[2].removesuffix(".png") for page in facts["pages"]]
    assert names == [
        "Summary",
        "Ranking",
        "System_porphyry",
        "System_greisen",
        "System_quartz_veins",
        "Silica",
        "Groups",
        "Detail_Porphyry_block",
        "Zones",
        "Methods",
        "Sources",
        "Terms_Used",
    ]
    folder = drawn / facts["folder"]
    assert facts["pdf"] == "Test_Mineral_Systems.pdf"
    assert len(PdfReader(folder / facts["pdf"]).pages) == len(facts["pages"])
    width, height = map_sheets.SHEET_SIZE_IN
    with Image.open(folder / facts["pages"][1]) as image:
        assert image.size == (
            round(width * map_sheets.SHEET_DPI),
            round(height * map_sheets.SHEET_DPI),
        )
    # The area's map and the detail block's take the same whole panel, neither shrunk to the
    # shape of its ground.
    assert not [(p.sheet, p.title) for p in panels if p.equal and p.shrunk]
    assert a4_landscape(folder / facts["pdf"])
    maps = [p for p in panels if p.equal and ("_Ranking" in p.sheet or "_Detail_" in p.sheet)]
    assert len({tuple(round(value, 2) for value in p.drawn) for p in maps}) == 1


def test_a_long_line_layers_name_is_wrapped_in_the_key_not_cut():
    """Buduunkhad's keys cut its contractor's lineaments to "(contractor's 1:25 000 han...",
    dropping that they are a draft not checked in the field."""

    from types import SimpleNamespace

    from mining_pipeline.products import mineral_systems_sheets as sheets

    name = (
        "Interpreted fault or lineament (contractor's 1:25 000 hand interpretation of "
        "satellite imagery, draft, not field checked)"
    )
    context = cast(Any, SimpleNamespace(layers={}, structures=[(name, [])]))
    label = sheets._context_handles(context)[-1].get_label()
    assert " ".join(label.split()) == name
    assert max(len(line) for line in label.splitlines()) <= sheets.KEY_WIDTH


def test_the_keys_name_the_mapped_outline_as_the_licence_boundary():
    """Nergui Undur's silica map keyed its licence boundary as "Area"."""

    from types import SimpleNamespace

    from mining_pipeline.products import mineral_systems_sheets as sheets

    context = cast(Any, SimpleNamespace(layers={}, structures=[]))
    assert [handle.get_label() for handle in sheets._context_handles(context)] == [
        "Licence boundary"
    ]


@pytest.mark.parametrize(
    ("cells", "words"),
    [(0, "none anomalous"), (3, "0.27 ha anomalous"), (2967, "267 ha anomalous")],
)
def test_a_groups_anomalous_area_is_never_written_0_ha(cells, words):
    """Nudengiin Khar's group maps wrote "kaolinite observed 100 %, 0 ha anomalous"."""

    from mining_pipeline.products.mineral_systems_sheets import anomalous_words

    assert anomalous_words(cells, 0.09) == words


def test_a_system_without_a_candidate_and_an_empty_area_are_said_on_one_page(tmp_path, monkeypatch):
    """Nergui Undur's systems had no candidate area and two of its detail areas no zone, so
    their pages showed outlines alone; one page now says why, and their maps stay in the
    package's rasters. Banded iron needs two of ferric oxide, ferrous iron and silica together;
    the scene observes no ferrous iron and puts its ferric oxide in the porphyry block and its
    silica in a strip apart, so the two meet in no patch of a candidate area's size."""

    from mining_pipeline.products import map_sheets

    said: list[str] = []
    wrapped = map_sheets.wrapped

    def record(figure, notes, **values):
        said.extend(str(note) for note in notes)
        return wrapped(figure, notes, **values)

    monkeypatch.setattr(map_sheets, "wrapped", record)
    empty = box(X0 + 5 * CELL, Y1 - 60 * CELL, X0 + 15 * CELL, Y1 - 50 * CELL)
    summary, _, drawn, facts = _package(
        tmp_path,
        systems=("porphyry", "greisen", "quartz_veins", "bif"),
        details=[("Empty ground", empty)],
    )

    names = [page.split("_", 2)[2].removesuffix(".png") for page in facts["pages"]]
    assert summary["systems"]["bif"]["candidates"] == 0
    assert names[2:8] == [
        "System_porphyry",
        "System_greisen",
        "System_quartz_veins",
        "Not_mapped",
        "Silica",
        "Groups",
    ]
    assert "Detail_Porphyry_block" in names and "Detail_Empty_ground" not in names
    label = summary["systems"]["bif"]["label"]
    (reason,) = [note for note in said if note.startswith(f"{label}: ")]
    assert "where at least 2 of its 3 groups are anomalous cover" in reason
    assert (
        "in connected patches each smaller than the 2 ha or the 4 of its sensors' own pixels a "
        "candidate area needs" in reason
    )
    assert reason.endswith("; no indicator observes ferrous-iron over the area.")
    assert any(
        note.startswith("Empty ground holds none of the area's ranked zones") for note in said
    )
    assert (drawn / facts["folder"] / "rasters").is_dir()
    assert any("bif" in name for name in facts["rasters"])


def test_a_system_short_of_its_minimum_everywhere_says_the_most_any_cell_shows():
    from mining_pipeline.products.mineral_systems_sheets import _no_candidate

    porphyry = {"minimum_groups": 3, "groups": ["a", "b", "c", "d", "e"],
                "area_ha_by_groups_anomalous": {"1": 516.78, "2": 6.66},
                "groups_not_observed": []}  # fmt: skip
    summary = {"minimum_polygon_area_m2": 20000.0}

    assert _no_candidate(porphyry, summary) == (
        "no cell shows 3 of its 5 groups anomalous together; the most any cell shows is 2, "
        "over 6.66 ha"
    )
    nothing = porphyry | {"area_ha_by_groups_anomalous": {}}
    assert (
        _no_candidate(nothing, summary) == "none of its 5 groups is anomalous anywhere in the area"
    )
    veins = {"minimum_groups": 1, "groups": ["silica"], "groups_not_observed": [],
             "area_ha_by_groups_anomalous": {"1": 18.09}}  # fmt: skip
    assert _no_candidate(veins, summary).startswith(
        "the cells where its one group is anomalous cover 18.09 ha in all"
    )


def test_the_package_writes_the_standard_outputs_in_its_sheets_colours(tmp_path):
    import csv
    import zipfile
    from xml.etree import ElementTree as ET

    import pandas as pd
    import pyogrio
    import rasterio

    from mining_pipeline.core.datasets.package_lineage import RunRecord, SourceFile
    from mining_pipeline.products import mineral_systems

    runs = [RunRecord("sat-r1", "remote-sensing.process", "2026-11-03T01:00:00", "0.8.1", "f")]
    files = [SourceFile("C:/INPUTS/lic/scene.tif", "a" * 64, 10, "native_source", "sat-r1")]
    summary, out, drawn, facts = _package(tmp_path, provenance=(runs, files))
    package = drawn / "package"
    index = json.loads((package / "Test_Mineral_Systems_Index.json").read_text(encoding="utf-8"))
    roles = {item["file"]: item["role"] for item in index["outputs"]}
    assert roles["Test_Mineral_Systems.gpkg"] == "layers"
    assert roles["Test_Mineral_Systems.qgz"] == "project"
    assert roles["Test_Mineral_Systems_Sources.csv"] == "sources"
    assert roles["Test_Mineral_Systems_Facts.json"] == "facts"
    assert roles["rasters/system_porphyry.tif"] == roles["rasters/group_silica.tif"] == "raster"
    assert roles["tables/systems.csv"] == roles["tables/zones.csv"] == "table"
    assert facts["runs"] == ["sat-r1"] and facts["project"] == "Test_Mineral_Systems.qgz"
    # The mapping's own outputs stay where the drill calculation and the 3-D view read them, and
    # the package writes nothing beside them.
    assert (out / "systems" / "porphyry.tif").is_file()
    assert (out / "Mineral_Systems.gpkg").is_file() and not (out / "package").exists()
    # Every vector the sheets draw is a GeoPackage table carrying its style.
    gpkg = package / "Test_Mineral_Systems.gpkg"
    held = {str(name) for name, _ in pyogrio.list_layers(gpkg)}
    assert {
        "area", "detail_areas", "structures_1", "porphyry_candidates", "assemblage_ranking",
        "silica_trends", "silica_trend_axes", "layer_styles",
    } <= held  # fmt: skip
    assert held - {"layer_styles"} <= set(gpd.read_file(gpkg, layer="layer_styles").f_table_name)
    # The tables hold the numbers the sheets print.
    systems = pd.read_csv(package / "tables" / "systems.csv").set_index("system")
    porphyry = summary["systems"]["porphyry"]["candidates"]
    assert systems.loc["porphyry", "candidates"] == porphyry
    candidates = pd.read_csv(package / "tables" / "candidates.csv")
    assert (candidates.system == "porphyry").sum() == porphyry
    with (package / "Test_Mineral_Systems_Sources.csv").open(encoding="utf-8") as handle:
        assert next(csv.DictReader(handle))["read_by_run"] == "sat-r1"
    # A package raster holds the run's classes inside the area and no data beyond it, so a cell
    # no indicator observes (255) is told apart from the ground outside the area.
    with (
        rasterio.open(out / "systems" / "porphyry.tif") as run,
        rasterio.open(package / "rasters" / "system_porphyry.tif") as copy,
    ):
        before, after = run.read(1), copy.read(1)
        assert copy.nodata == mineral_systems.OUTSIDE
    beyond = after == mineral_systems.OUTSIDE
    assert beyond[0, -1] and before[0, -1] == 255 and 0 < beyond.sum() < beyond.size // 10
    assert np.array_equal(after[~beyond], before[~beyond])
    # The project draws each class raster in its sheet's classes and opacities, one layer per
    # opacity, beside the GeoPackage's tables; every path is relative to it.
    with zipfile.ZipFile(package / "Test_Mineral_Systems.qgz") as archive:
        project = ET.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )
    drawn: dict[str, dict[int, tuple]] = {}
    for layer in project.iter("maplayer"):
        renderer = layer.find("pipe/rasterrenderer")
        if renderer is None:
            continue
        assert renderer.get("type") == "paletted"
        drawn.setdefault(str(layer.findtext("datasource")), {}).update(
            {
                int(str(entry.get("value"))): (
                    entry.get("color"),
                    float(str(renderer.get("opacity"))),
                )
                for entry in renderer.iter("paletteEntry")
            }
        )
    record = next(r for r in summary["rasters"] if r["name"] == "porphyry")
    expected = mineral_systems.system_classes(record["groups"], record["minimum_groups"])
    assert drawn["rasters/system_porphyry.tif"] == {
        code: (colour, opacity) for code, (colour, opacity, _) in expected.items()
    }
    assert drawn["rasters/group_silica.tif"] == {
        code: (colour, opacity)
        for code, (colour, opacity, _) in mineral_systems.GROUP_CLASSES.items()
    }
    sources = [str(layer.findtext("datasource")) for layer in project.iter("maplayer")]
    assert "Test_Mineral_Systems.gpkg|layername=porphyry_candidates" in sources
    assert not any(Path(source.split("|")[0]).is_absolute() for source in sources)


def test_table_1_gathers_the_scenes_indicators_grid_and_systems_the_mapping_read(tmp_path):
    import pandas as pd

    from mining_pipeline.products import table1

    summary, _, drawn, _ = _package(tmp_path)
    package = drawn / "package"
    index = json.loads((package / "Test_Mineral_Systems_Index.json").read_text(encoding="utf-8"))
    roles = {item["file"]: item["role"] for item in index["outputs"]}
    assert roles["Test_Mineral_Systems_JORC_Table1.csv"] == "jorc table 1"
    table = pd.read_csv(
        package / "Test_Mineral_Systems_JORC_Table1.csv", encoding="utf-8-sig"
    ).fillna("")
    assert list(dict.fromkeys(table.criterion)) == [name for _, name in table1.CRITERIA]

    def held(criterion: str) -> str:
        return " ".join(table[table.criterion == criterion].statement)

    indicators = len({item["indicator"] for item in summary["indicators"]})
    assert f"ASTER L1B, scene ASTER_TEST: {indicators} indicators" in held(table1.SAMPLING)
    assert "TIR_Quartz_Index (silica)" in held(table1.QUALITY)
    assert "one 30 m grid" in held(table1.SPACING)
    assert "top 3 % of its own values" in held(table1.AGGREGATION)
    other = held(table1.OTHER_DATA)
    candidates = summary["systems"]["porphyry"]["candidates"]
    assert f"Porphyry Cu-Mo-Au: {candidates} candidate area" in other
    assert "each detail area (Porphyry block)" in held(table1.DIAGRAMS)
    assert (table[table.criterion == table1.SAMPLING].source == (
        "interpretation.mineral-systems mapping, Mineral_Systems.json"
    )).all()  # fmt: skip
    for criterion in (table1.DRILLING, table1.SUBSAMPLING, table1.GEOLOGY, table1.FURTHER):
        assert held(criterion) == table1.NOT_HELD


def test_the_mapping_leaves_the_package_settings_aside(tmp_path):
    """A licence file written before the package became an operation of its own holds the
    package's settings beside the mapping's and stays valid; the mapping neither reads nor binds
    them, and the package's own specification names those files."""

    from mining_pipeline.engine.workflows import mineral_systems_package
    from mining_pipeline.engine.workflows.mineral_systems import (
        PACKAGE_SETTINGS,
        mapping_spec,
        source_paths,
    )
    from mining_pipeline.products.mineral_systems import PackageSpec

    assert set(PackageSpec.model_fields) == PACKAGE_SETTINGS
    governance = tmp_path / "governance"
    governance.mkdir()
    (governance / "NU_File_Inventory.csv").write_text("current_path\n", encoding="utf-8")
    for name in ("area.gpkg", "veins.gpkg", "dem.tif", "block.gpkg"):
        (tmp_path / name).write_bytes(b"file")
    package = {
        "terrain": "dem.tif", "detail_areas": [{"name": "Block", "path": "block.gpkg"}],
        "archive_root": str(tmp_path),
        "provenance": [{"folder": str(governance), "root": str(tmp_path)}],
    }  # fmt: skip
    document = {
        "project": "Test", "epsg": EPSG, "boundary": "area.gpkg", "library": str(LIBRARY),
        "structures": [{"path": "veins.gpkg", "description": "Mapped quartz vein"}], **package,
    }  # fmt: skip
    mapping = mapping_spec(document)
    assert mapping.boundary == "area.gpkg" and mapping.structures[0].path == "veins.gpkg"
    assert set(source_paths(document, tmp_path)) == {
        tmp_path / "area.gpkg", tmp_path / "veins.gpkg", LIBRARY.resolve(),
    }  # fmt: skip
    assert set(mineral_systems_package.source_paths(package, tmp_path)) == {
        tmp_path / "dem.tif", tmp_path / "block.gpkg", governance / "NU_File_Inventory.csv",
    }  # fmt: skip
    with pytest.raises(ValueError, match="score"):
        mapping_spec({**document, "score": 1})


def test_a_structure_layer_without_a_crs_is_refused_not_stamped(tmp_path):
    from shapely.geometry import LineString

    from mining_pipeline.core.spatial.vector_io import read_layer_in

    lines = gpd.GeoDataFrame(geometry=[LineString([(0, 0), (1, 1)])], crs=None)  # ty: ignore[no-matching-overload]
    lines.to_file(tmp_path / "veins.gpkg", layer="veins")
    with pytest.raises(ValueError, match="declares no CRS"):
        read_layer_in(tmp_path / "veins.gpkg", "veins", EPSG)
    gpd.GeoDataFrame(geometry=lines.geometry.values, crs=4326).to_file(  # ty: ignore[no-matching-overload]
        tmp_path / "veins.gpkg", layer="veins"
    )
    assert read_layer_in(tmp_path / "veins.gpkg", "veins", EPSG).crs.to_epsg() == EPSG


def _evidence_runs(tmp_path):
    """A satellite run with an index, a colour composite, a mask and an uncertainty grid, and an
    ASTER run with an indicator, a composite and a calibrated band."""

    single = (1.0 + np.arange(16, dtype="float32").reshape(4, 4) / 16).astype("float32")
    transform = from_origin(X0, Y1, CELL, CELL)
    satellite = tmp_path / "satellite"
    scene = satellite / "S2_TEST"
    scene.mkdir(parents=True)
    for name in ("FerricIndex", "Cloud_Mask", "FerricIndex_Uncertainty"):
        write_raster(scene / f"{name}.tif", single, crs=EPSG, transform=transform, nodata=np.nan)
    write_raster(
        scene / "NaturalRGB.tif", np.stack([single] * 3), crs=EPSG, transform=transform,
        count=3, nodata=np.nan,
    )  # fmt: skip
    scale = {"minimum": 0.9, "maximum": 2.1}
    layers = [
        {"scene_id": "S2_TEST", "name": "FerricIndex", "path": "S2_TEST/FerricIndex.tif",
         "quantity": "spectral_index", "unit": "ratio", "scale": scale, "bands": [1],
         "band_limits": [], "categories": [], "purpose": "geological_support"},
        {"scene_id": "S2_TEST", "name": "NaturalRGB", "path": "S2_TEST/NaturalRGB.tif",
         "quantity": "reflectance", "unit": "1", "scale": None, "bands": [1, 2, 3],
         "band_limits": [[0.0, 0.3], [0.0, 0.3], [0.0, 0.3]], "categories": [],
         "purpose": "optical_context"},
        {"scene_id": "S2_TEST", "name": "Cloud_Mask", "path": "S2_TEST/Cloud_Mask.tif",
         "quantity": "mask", "unit": "1", "scale": None, "bands": [1], "band_limits": [],
         "categories": [], "purpose": "quality"},
        {"scene_id": "S2_TEST", "name": "FerricIndex_Uncertainty",
         "path": "S2_TEST/FerricIndex_Uncertainty.tif", "quantity": "spectral_index",
         "unit": "ratio", "scale": scale, "bands": [1], "band_limits": [], "categories": [],
         "purpose": "uncertainty"},
    ]  # fmt: skip
    (satellite / "Satellite_Layer_Styles.json").write_text(
        json.dumps({"profile": "essentials", "layers": layers}), encoding="utf-8"
    )
    geology = tmp_path / "geology"
    spectral = geology / "ASTER_TEST" / "spectral"
    spectral.mkdir(parents=True)
    for name in ("SWIR_AlOH_Proxy", "ASTER_B1_Radiance"):
        write_raster(spectral / f"{name}.tif", single, crs=EPSG, transform=transform, nodata=np.nan)
    write_raster(
        spectral / "ASTER_VNIR_RGB.tif", np.stack([single] * 3), crs=EPSG, transform=transform,
        count=3, nodata=np.nan,
    )  # fmt: skip
    products = [
        {"path": "SWIR_AlOH_Proxy.tif", "name": "SWIR AlOH Proxy",
         "group": "ASTER spectral indicators", "units": "ratio", "minimum": 0.9, "maximum": 2.1},
        {"path": "ASTER_VNIR_RGB.tif", "name": "ASTER VNIR RGB", "group": "ASTER composites",
         "kind": "rgb", "units": "display RGB"},
        {"path": "ASTER_B1_Radiance.tif", "name": "ASTER B1 Radiance",
         "group": "ASTER calibrated bands", "units": "W/m2/sr/um", "minimum": 1.0, "maximum": 2.0},
    ]  # fmt: skip
    (spectral / "ASTER_Processing.json").write_text(
        json.dumps({"products": products}), encoding="utf-8"
    )
    return satellite, geology


def test_the_package_carries_the_satellite_and_aster_layers_it_read(tmp_path):
    """A mapped assemblage can be checked against the scenes it was read from: the package's
    project carries the runs' evidence, styled as the runs style it, and leaves their masks,
    uncertainty grids and calibrated bands with them."""

    from mining_pipeline.products.mineral_systems import EVIDENCE_TITLE, evidence_rasters

    satellite, geology = _evidence_runs(tmp_path)
    folder = tmp_path / "package"

    rasters, groups = evidence_rasters(folder, satellite_run=satellite, geology_run=geology)

    by_title = {raster.title: raster for raster in rasters}
    assert set(by_title) == {
        "S2_TEST: FerricIndex",
        "S2_TEST: NaturalRGB",
        "ASTER_TEST: SWIR AlOH Proxy",
        "ASTER_TEST: ASTER VNIR RGB",
    }
    assert groups == [f"{EVIDENCE_TITLE}: S2_TEST", f"{EVIDENCE_TITLE}: ASTER_TEST"]
    ferric = by_title["S2_TEST: FerricIndex"]
    assert ferric.style.kind == "pseudocolor"
    assert (ferric.style.minimum, ferric.style.maximum) == pytest.approx((0.9, 2.1))
    natural = by_title["S2_TEST: NaturalRGB"].style
    assert natural.kind == "rgb" and natural.band_limits == ((0.0, 0.3),) * 3
    assert by_title["ASTER_TEST: ASTER VNIR RGB"].style.kind == "rgb"
    for raster in rasters:
        assert (folder / raster.file).is_file() and not raster.visible
    assert not (folder / "rasters" / "evidence" / "S2_TEST" / "Cloud_Mask.tif").exists()


def _block_scene(rng):
    values = 1.0 + 0.05 * rng.random((SIZE, SIZE))
    values[20:35, 20:35] = 2.0
    return values


def test_band_5_indices_are_read_only_from_crosstalk_corrected_swir(tmp_path):
    """ASTER L1B carries band 4's crosstalk in band 5, so the indices that measure band 5 run
    against EMIT's 2.165 um depth at Nudengiin Khar; from AST_07XT they are read, and the AlOH
    and MgOH proxies, which use band 5 or 9 only as a shoulder, are read from either."""

    library = ms.load_library(LIBRARY)
    band_5 = {"SWIR_Kaolinite_Index", "SWIR_Argillic_Proxy", "SWIR_Alunite_Index"}
    assert set(library.crosstalk.products) == band_5
    assert library.crosstalk.corrected_by == ["AST_07XT"]
    shoulders = {"SWIR_AlOH_Proxy", "SWIR_MgOH_Carbonate_Proxy"}
    rng = np.random.default_rng(11)
    for bands_from, kept in (("ASTER L1B", shoulders), ("AST_07XT", shoulders | band_5)):
        folder = tmp_path / bands_from.replace(" ", "_")
        folder.mkdir()
        products = [
            _raster(folder, name, _block_scene(rng), bands_from=bands_from)
            for name in sorted(shoulders | band_5)
        ]
        summary = ms.map_mineral_systems(
            _spec(systems=["porphyry", "epithermal"]), library, _area(), products,
            folder / "out", read_vector=None,
        )  # fmt: skip
        assert {item["indicator"] for item in summary["indicators"]} == kept
        dropped = [note for note in summary["notes"] if "crosstalk" in note]
        assert len(dropped) == (3 if bands_from == "ASTER L1B" else 0)
        assert summary["crosstalk"]["products"] == library.crosstalk.products
        assert "crosstalk" in summary["qualification"]
    # The scene record says where each telescope's bands came from.
    corrected = {"corrected_products": [{"band": b, "product": "AST_07XT"} for b in "456789"]}
    bands_from = mineral_inputs.aster_bands_from
    assert bands_from(corrected, "SWIR_Kaolinite_Index") == "AST_07XT"
    assert bands_from(corrected, "VNIR_Ferric_Proxy") == "ASTER L1B"
    assert bands_from({"corrected_products": []}, "SWIR_AlOH_Proxy") == "ASTER L1B"
    assert bands_from(corrected, "TIR_Quartz_Index") is None


def test_a_featureless_value_holds_only_on_surface_reflectance(tmp_path):
    """In top-of-atmosphere reflectance the MgOH proxy lies near 1.09 on ground without the
    absorption (Nudengiin Khar), so a floor on 1 lies below all of it and lets the percentile
    alone call the top of the area; read from TOA the floor stands on the area median."""

    rng = np.random.default_rng(12)
    values = 1.09 + 0.01 * rng.standard_normal((SIZE, SIZE))
    values[20:35, 20:35] = 1.2
    library = ms.load_library(LIBRARY)
    found = {}
    for surface in (False, True):
        folder = tmp_path / str(surface)
        folder.mkdir()
        product = _raster(
            folder, "SWIR_MgOH_Carbonate_Proxy", values, bands_from="ASTER L1B", surface=surface
        )
        summary = ms.map_mineral_systems(
            _spec(systems=["skarn"]), library, _area(), [product], folder / "out",
            read_vector=None,
        )  # fmt: skip
        found[surface] = _record(summary, "SWIR_MgOH_Carbonate_Proxy")
    toa, surface = found[False], found[True]
    assert toa["featureless"] == surface["featureless"] == 1
    assert toa["floor_basis"] == "area median: read from top-of-atmosphere reflectance"
    assert toa["floor_baseline"] == pytest.approx(1.09, abs=0.002)
    assert toa["binding"] == "noise floor"
    # The block, and no more than the normal tail three noise deviations above the median.
    assert 15 * 15 <= toa["anomalous_cells"] < 15 * 15 + 0.004 * SIZE * SIZE
    assert surface["floor_basis"] == "featureless value" and surface["floor_baseline"] == 1
    assert surface["binding"] == "percentile" and surface["anomalous_cells"] == 0.03 * SIZE**2


def test_the_noise_floor_does_not_depend_on_the_delivered_resolution():
    """A grid cell averages the support pixels inside it, so its value's noise is a support
    pixel's over the square root of their number: the same ground delivered at 10 m or at 20 m
    gives one floor. A bilinearly resampled product shares inputs between neighbours, which
    hides its noise from neighbouring differences."""

    rng = np.random.default_rng(13)
    sigma = 0.04
    fine = rng.normal(0.0, sigma, (240, 240))
    coarse = fine.reshape(120, 2, 120, 2).mean(axis=(1, 3))
    truth = float(np.std(fine.reshape(80, 3, 80, 3).mean(axis=(1, 3))))
    at_10 = indicator_floor.cell_noise(fine, 10.0, None, 30.0, smoothed=False)
    at_20 = indicator_floor.cell_noise(coarse, 20.0, None, 30.0, smoothed=False)
    assert (at_10.per_cell, at_20.per_cell) == (9.0, 2.25)
    assert at_10.cell == pytest.approx(truth, rel=0.1)
    assert at_20.cell == pytest.approx(truth, rel=0.1)
    # Delivered at 10 m by copying 20 m pixels, with its 20 m sampling recorded: one support
    # pixel is two delivered pixels, and the cell averages 2.25 of them.
    copied = np.repeat(np.repeat(coarse, 2, axis=0), 2, axis=1)
    recorded = indicator_floor.cell_noise(copied, 10.0, 20.0, 30.0, smoothed=False)
    assert recorded.support_m == 20.0 and recorded.cell == pytest.approx(at_20.cell, rel=0.1)
    # A bilinear resampling half a pixel off averages four pixels into each.
    blurred = (fine[:-1, :-1] + fine[1:, :-1] + fine[:-1, 1:] + fine[1:, 1:]) / 4.0
    weights = np.convolve(np.ones(3) / 3.0, [0.5, 0.5])
    blurred_truth = sigma * float(np.sum(weights**2))
    smoothed = indicator_floor.cell_noise(blurred, 10.0, None, 30.0, smoothed=True)
    assert 0.8 < smoothed.cell / blurred_truth < 1.25
    assert (
        indicator_floor.cell_noise(blurred, 10.0, None, 30.0, smoothed=False).cell
        < 0.6 * blurred_truth
    )
    # A pixel coarser than the cell is never averaged below its own noise.
    assert indicator_floor.cell_noise(coarse, 60.0, None, 30.0, smoothed=False).per_cell == 1.0


def test_a_group_takes_its_most_specific_observing_indicator_at_each_cell():
    """With every indicator counted where it alone is anomalous, the least specific one decides
    and a group with four indicators is anomalous over about four times the share of a group
    with one; one answer per cell keeps it at its indicators' own share."""

    from mining_pipeline.core.remote_sensing.mineral_features import GroupMap, Reading

    shape = (40, 40)
    everywhere = np.ones(shape, bool)
    west, patch = np.zeros(shape, bool), np.zeros(shape, bool)
    west[:, :20] = True
    patch[5:9, 5:9] = True
    group = GroupMap.of(
        shape, [Reading(("specific",), [west], [patch]), Reading(("broad",), [everywhere], [everywhere])]
    )  # fmt: skip
    assert group.observed.all()
    assert (group.anomalous[:, :20] == patch[:, :20]).all() and group.anomalous[:, 20:].all()
    assert (group.responses[("specific",)] == patch).all()
    rng = np.random.default_rng(14)
    readings = [Reading((f"f{k}",), [everywhere], [rng.random(shape) > 0.95]) for k in range(4)]
    union = np.logical_or.reduce([reading.agreed() for reading in readings])
    assert union.mean() > 0.15
    assert GroupMap.of(shape, readings).anomalous.mean() == pytest.approx(
        readings[0].agreed().mean()
    )
    library = ms.load_library(LIBRARY)
    first = {
        name: group.indicators[0].key for name, group in library.groups.items() if group.indicators
    }
    assert first["sericite"] == "EMIT_AlOH_Sericite_2p20um"
    assert first["ferric_oxide"] == "EMIT_Ferric_0p88um"
    assert first["carbonate"] == "emissivity_carbonate_index"
    assert first["silica"] == "emissivity_quartz_index"
    assert library.groups["ferric_oxide"].indicators[-1].key == "FerricIndex_B11B08"


def test_an_indicator_that_detects_nothing_does_not_overrule_the_next():
    """At Nudengiin Khar the ASTER GED and AST05 carbonate indices called no cell anomalous and,
    observing every cell first, held the ASTER calcite index's 2,752 anomalous cells to one: a
    reading whose floor lies above every value it read says only that the group is below what
    it can see."""

    from mining_pipeline.core.remote_sensing.mineral_features import GroupMap, Reading

    shape = (40, 40)
    everywhere, nowhere = np.ones(shape, bool), np.zeros(shape, bool)
    calcite = np.zeros(shape, bool)
    calcite[10:30, 10:30] = True
    group = GroupMap.of(
        shape, [Reading(("co3",), [everywhere], [nowhere]), Reading(("mgoh",), [everywhere], [calcite])]
    )  # fmt: skip
    assert (group.anomalous == calcite).all() and group.observed.all()
    assert list(group.responses) == [("mgoh",)]


def test_groups_read_from_one_acquisition_count_once(tmp_path):
    """The 2.20 um and 0.88 um depths of one EMIT scene share its illumination, atmosphere and
    surface on the day, so they do not corroborate each other: two groups seen only in one
    acquisition are one, and two when a second acquisition shows one of them."""

    from mining_pipeline.core.remote_sensing.mineral_features import (
        ACQUISITION,
        shared_acquisitions,
    )

    emit = ACQUISITION + "EMIT 2026-06-07T03:20:02"
    sericite, ferric = ("aloh_2p20um", emit), ("fe_crystal_field_0p9um", emit)
    assert ms.independent_count({"sericite": {sericite}, "ferric_oxide": {ferric}}) == 1
    other = ("fe3_charge_transfer", ACQUISITION + "SENTINEL2 2026-09-14T04:32:31")
    assert ms.independent_count({"sericite": {sericite}, "ferric_oxide": {ferric, other}}) == 2
    assert shared_acquisitions({"sericite": {sericite}, "ferric_oxide": {ferric}}) == (
        "EMIT 2026-06-07T03:20:02 (sericite, ferric_oxide)"
    )
    # The acquisition is the instrument's overpass to the second, from the contract's ids or the
    # scene's name: ASTER's L1B indices and its AST05 emissivities of one overpass are one.
    assert ms.acquisition_of("ASTER L1B", (), "ASTER_20000923T045041") == ms.acquisition_of(
        "ASTER", ["2000-09-23T04:50:41Z"], "AST05_20000923T045041"
    ) == "ASTER 2000-09-23T04:50:41"  # fmt: skip
    assert ms.acquisition_of("ASTER_GED", ["AG100.v003.46.096.0001"], "AG100_46_096") == (
        "ASTER_GED AG100.v003.46.096.0001"
    )
    rng = np.random.default_rng(21)

    def block():
        values = 1.0 + 0.05 * rng.random((SIZE, SIZE))
        values[20:35, 20:35] = 2.0
        return values

    one = [
        _raster(tmp_path, name, block(), acquisition="ASTER 2000-09-23T04:50:41")
        for name in ("SWIR_AlOH_Proxy", "SWIR_Argillic_Proxy")
    ]
    library = ms.load_library(LIBRARY)
    summary = ms.map_mineral_systems(
        _spec(systems=["epithermal"]), library, _area(), one, tmp_path / "one", read_vector=None
    )
    assert summary["systems"]["epithermal"]["candidates"] == 0
    assert set(summary["systems"]["epithermal"]["area_ha_by_groups_anomalous"]) == {"1"}
    apart = [
        _raster(tmp_path / "apart", name, block())
        for name in ("SWIR_AlOH_Proxy", "SWIR_Argillic_Proxy")
        if (tmp_path / "apart").mkdir(exist_ok=True) is None
    ]
    summary = ms.map_mineral_systems(
        _spec(systems=["epithermal"]), library, _area(), apart, tmp_path / "two", read_vector=None
    )
    assert summary["systems"]["epithermal"]["candidates"] == 1


def test_no_group_is_read_as_jarosite_and_no_system_counts_the_feoh_depth():
    """The EMIT 2.26 um depth runs against the 2.20 um depth (Spearman -0.81 at Nudengiin
    Khar), so it measures FeOH minerals and the absence of white mica, not jarosite."""

    library = ms.load_library(LIBRARY)
    assert "jarosite" not in library.groups
    assert [i.key for i in library.groups["feoh"].indicators] == ["EMIT_FeOH_2p26um"]
    assert not [name for name, s in library.systems.items() if "feoh" in s.groups]
    assert library.features["feoh_2p26um"].label.startswith("FeOH 2.25-2.26 um")
    from mining_pipeline.core.interpretation.deposit_models import load_catalogue

    catalogue, _ = load_catalogue(LIBRARY.parent / "deposit_models.json")
    assert not [k for k, m in catalogue.models.items() if "jarosite" in m.alteration_groups]


def _contract(path, left, centre, right):
    definition = {"left_um": left, "center_um": centre, "right_um": right}
    path.write_text(
        json.dumps({"provenance": {"parameters_json": json.dumps({"definition": definition})}}),
        encoding="utf-8",
    )
    return path


def test_the_dry_vegetation_screen_fires_on_clay_ground(tmp_path):
    """White mica and clays absorb at the cellulose depth's right shoulder (2.21 um) and lower
    it, so litter on clay ground showed no cellulose; the screen adds the shoulder's share of
    the 2.20 um depth back. Bare clay, whose cellulose depth stays below zero (Daughtry 2001),
    is still read."""

    share = (2.10 - 2.03) / (2.21 - 2.03)
    rng = np.random.default_rng(15)
    aloh = -0.02 + 0.002 * rng.standard_normal((SIZE, SIZE))
    litter = -0.02 + 0.002 * rng.standard_normal((SIZE, SIZE))
    clay, littered = (slice(20, 35), slice(20, 35)), (slice(60, 75), slice(60, 75))
    aloh[clay] += 0.10
    aloh[littered] += 0.10
    litter[littered] += 0.045
    measured = litter - share * aloh
    products = [
        _satellite(tmp_path, "EMIT_TEST", "EMIT_AlOH_Sericite_2p20um", aloh),
        _satellite(tmp_path, "EMIT_TEST", "EMIT_Cellulose_2p10um", measured),
    ]
    library = ms.load_library(LIBRARY)
    assert library.dry_vegetation.aloh_product == "EMIT_AlOH_Sericite_2p20um"
    uncorrected = ms.map_mineral_systems(
        _spec(systems=["greisen"]), library, _area(), products, tmp_path / "uncorrected",
        read_vector=None,
    )  # fmt: skip
    assert _record(uncorrected, "EMIT_AlOH_Sericite_2p20um")["dry_vegetation_screened_cells"] == 0
    assert any("without the AlOH correction" in note for note in uncorrected["notes"])
    products[1].contract = _contract(tmp_path / "cellulose.contract.json", 2.03, 2.10, 2.21)
    out = tmp_path / "corrected"
    summary = ms.map_mineral_systems(
        _spec(systems=["greisen"]), library, _area(), products, out, read_vector=None
    )
    screen = summary["dry_vegetation"]["scenes"]["EMIT_TEST"]
    assert screen["aloh_corrected"] and screen["right_shoulder_share"] == pytest.approx(share, 1e-3)
    assert screen["cells_screened"] == 15 * 15
    import rasterio

    with rasterio.open(out / "groups" / "sericite.tif") as raster:
        sericite = raster.read(1)
    assert (sericite[clay] == 1).all() and (sericite[littered] == 255).all()


def _group(shape, response, anomalous, pixel=float("nan")):
    from mining_pipeline.core.remote_sensing.mineral_features import GroupMap, Reading

    seen = np.ones(shape, bool)
    return GroupMap.of(shape, [Reading(response, [seen], [anomalous], pixel_m=pixel)])


def test_a_zone_is_labelled_only_by_systems_with_a_candidate_area_there_and_ties_stay_ties():
    """Nudengiin Khar's ranking broke equal shares by the systems' names and labelled zones with
    systems whose own criterion they did not meet. A zone now takes only a system with a
    candidate area in it, and an equal share is a tie between the systems that hold it."""

    from mining_pipeline.core.remote_sensing.mineral_features import zones
    from mining_pipeline.products.mineral_systems import zone_counts

    shape = (30, 30)
    block = np.zeros(shape, bool)
    block[5:15, 5:15] = True
    maps = {
        "a": _group(shape, ("fa", "acquisition: one"), block),
        "b": _group(shape, ("fb", "acquisition: two"), block),
        "c": _group(shape, ("fc", "acquisition: three"), np.zeros(shape, bool)),
    }
    declared = {"skarn": ["a", "b"], "porphyry": ["a", "b"], "bif": ["a", "b"], "vms": ["a", "c"]}
    candidates = {"skarn": block, "porphyry": block, "bif": np.zeros(shape, bool)}
    _, (zone,) = zones(declared, maps, candidates)
    # Bif matches as well as the two others, but has no candidate area here.
    assert zone.best == 1.0 and zone.most_like == ("skarn", "porphyry")
    assert set(zone.candidates) == {"skarn", "porphyry"}
    frame = gpd.GeoDataFrame({"most_like_systems": ["skarn, porphyry", "skarn"]})
    assert zone_counts(frame) == {"skarn": 2, "porphyry": 1}


def test_a_candidate_area_must_hold_four_of_its_coarsest_sensors_own_pixels():
    """Twenty-three 30 m cells make 2 ha, but read from 100 m ASTER GED pixels they rest on two
    of them: an area that small is two measurements, not a mapped patch."""

    from mining_pipeline.core.remote_sensing.mineral_features import (
        Limits,
        candidate_cells,
        native_weights,
    )

    shape = (30, 30)
    patch = np.zeros(shape, bool)
    patch[5:10, 5:10] = True
    limits = Limits(23, 4.0)
    for pixel, kept in ((30.0, True), (100.0, False)):
        maps = {
            "a": _group(shape, ("fa", "acquisition: one"), patch, pixel),
            "b": _group(shape, ("fb", "acquisition: two"), patch, 30.0),
        }
        weights = native_weights(["a", "b"], maps, 900.0)
        assert weights[patch].sum() == pytest.approx(25 * 900.0 / pixel**2)
        keep = candidate_cells(["a", "b"], 2, maps, np.ones(shape, bool), 900.0, limits)[0]
        assert keep.any() == kept, pixel


def test_the_providers_reflectance_uncertainty_carries_into_the_band_depth():
    """EMIT's L2A product gives each reflectance its uncertainty; the depth's standard deviation
    follows from it to first order, and matches the spread of depths drawn from it."""

    from mining_pipeline.core.remote_sensing.spectral_features import (
        continuum_depth,
        continuum_depth_sigma,
    )

    reflectance = (np.array([0.30]), np.array([0.25]), np.array([0.32]))
    sigma = (np.array([0.004]), np.array([0.003]), np.array([0.005]))
    rng = np.random.default_rng(0)
    drawn = [r + s * rng.standard_normal(200_000) for r, s in zip(reflectance, sigma, strict=True)]
    left, centre, right = drawn
    spread = np.nanstd(continuum_depth(left, centre, right, 0.4))
    assert continuum_depth_sigma(reflectance, sigma, 0.4)[0] == pytest.approx(spread, rel=0.02)
    missing = (np.array([np.nan]), *reflectance[1:])
    assert np.isnan(continuum_depth_sigma(missing, sigma, 0.4)[0])
    # The floor takes the provider's uncertainty where it is the larger, and the image's noise
    # elsewhere; the image's floor alone where the provider records none.
    noise = indicator_floor.Noise(0.01, 60.0, 1.0)
    provider = np.array([0.005, 0.02, np.nan])
    floor = indicator_floor.indicator_floor(np.zeros(3), 0.0, noise, 3, provider=provider)
    assert floor.cells == pytest.approx([0.03, 0.06, 0.03])
    assert floor.value == pytest.approx(0.03)


def test_the_zone_table_prints_each_p_value_beside_its_adjusted_value():
    """The review found the chance tests in the summary alone; each zone's row now carries its
    p-value and, in brackets, the value adjusted for the zones tested together."""

    from mining_pipeline.products.mineral_systems_sheets import _p_value, _zone_rows

    assert _p_value({"p_value": 0.004, "p_value_adjusted": 0.028}) == "0.004 (0.028)"
    assert _p_value({"p_value": None, "p_value_adjusted": None}) == ""
    frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "zone_id": ["ZONE-001"],
            "most_like_systems": ["skarn, porphyry"],
            "most_like_share": [0.5],
            "p_value": [0.012],
            "p_value_adjusted": [0.03],
            "runner_up": ["bif"],
            "runner_up_share": [0.25],
            "area_ha": [4.2],
            "ranking": ["skarn 0.50, porphyry 0.50, bif 0.25"],
        },
        geometry=[box(X0, Y1 - 300, X0 + 300, Y1)],
        crs=EPSG,
    )
    (row,) = _zone_rows(frame)
    assert row[1:4] == ("skarn = porphyry", "0.50", "0.012 (0.03)")


def test_a_product_the_library_no_longer_reads_says_so_in_its_title():
    """The Sentinel-2 B12/B08 ratio rises on ferric iron, vegetation and moisture as much as on
    ferrous iron, so no group reads it; its page says what it measures and that."""

    from mining_pipeline.products.satellite_readings import not_read

    library = ms.load_library(LIBRARY)
    group = not_read("FerrousIndex_B12B08", library)
    assert group is library.groups["ferrous_iron"] and group.unmapped
    assert not_read("FerricIndex_B11B08", library) is None


@pytest.mark.parametrize(("dates", "needed"), [(254, 127), (255, 128), (256, 128), (257, 129)])
def test_the_date_majority_holds_for_any_number_of_dates(dates, needed):
    """SAT-07: the dates were counted in one byte, so 255 dates needed two votes and 256 dates
    read as a cell no date sees. A cell every date sees needs half of them, however many."""

    from mining_pipeline.core.remote_sensing.mineral_features import Reading

    seen = [np.ones(3, bool)] * dates
    calls = [np.array([k < needed, k < needed - 1, k < 2]) for k in range(dates)]
    reading = Reading(("f",), seen, calls)
    assert reading.observed.all()
    np.testing.assert_array_equal(reading.needed, needed)
    np.testing.assert_array_equal(reading.agreed(), [True, False, False])
    unseen = Reading(("f",), [np.zeros(3, bool)] * dates, [np.ones(3, bool)] * dates)
    assert not unseen.observed.any() and not unseen.agreed().any()


def test_a_cell_counts_as_tested_only_where_enough_independent_groups_could_respond():
    """SAT-02: a system cell was "observed" wherever any of its groups had a value, so a cell
    where one of three groups is seen, or three are seen through one acquisition's feature,
    entered the coverage of a three-group test it could never pass. The capacity counts the
    groups that could count once each were every observing reading anomalous."""

    from mining_pipeline.core.remote_sensing.mineral_features import (
        GroupMap,
        Reading,
        capacity_support,
    )

    shape = (1, 3)
    all_cells = np.ones(shape, bool)
    none = np.zeros(shape, bool)
    # Cell 0: only group a is seen. Cell 1: a, b and c seen through one acquisition alone.
    # Cell 2: a, b and c seen through three distinct features and acquisitions.
    maps = {
        "a": GroupMap.of(shape, [Reading(("fa", "acq:A"), [all_cells], [none])]),
        "b": GroupMap.of(
            shape,
            [
                Reading(("fb", "acq:B"), [np.array([[False, False, True]])], [none]),
                Reading(("fa", "acq:A"), [np.array([[False, True, False]])], [none]),
            ],
        ),
        "c": GroupMap.of(
            shape,
            [
                Reading(("fc", "acq:C"), [np.array([[False, False, True]])], [none]),
                Reading(("fa", "acq:A"), [np.array([[False, True, False]])], [none]),
            ],
        ),
    }
    observable = np.sum([maps[g].observed for g in "abc"], axis=0)
    assert observable.tolist() == [[1, 3, 3]]
    assert capacity_support(list("abc"), maps, shape).tolist() == [[1, 1, 3]]


def test_the_capacity_never_falls_below_what_the_mapping_shows():
    """SAT-02: the capacity took each group's first observing reading as the one that would
    answer, but a reading that detects nothing in the area passes every cell on to the next. Here
    group a's first reading (feature X) detects nothing, so its second (feature Y) answers and
    the cell shows a and b (X) apart: two groups, where the capacity counted one, so a cell that
    shows the system would have been called untestable. Any observing reading up to the first
    that detects something may answer."""

    from mining_pipeline.core.remote_sensing.mineral_features import (
        GroupMap,
        Reading,
        capacity_support,
        feature_support,
    )

    shape = (1, 3)
    seen = np.ones(shape, bool)
    hit = np.array([[True, False, False]])
    maps = {
        "a": GroupMap.of(
            shape,
            [Reading(("X",), [seen], [np.zeros(shape, bool)]), Reading(("Y",), [seen], [hit])],
        ),
        "b": GroupMap.of(shape, [Reading(("X",), [seen], [hit])]),
    }
    shown = feature_support(["a", "b"], maps, shape)
    capacity = capacity_support(["a", "b"], maps, shape)
    assert shown.tolist() == [[2, 0, 0]]
    assert capacity.tolist() == [[2, 2, 2]]
    assert (capacity >= shown).all()
    # A first reading that does detect something in the area answers wherever it observes, so
    # the second can never answer there: a and b share feature X and count once.
    maps["a"] = GroupMap.of(shape, [Reading(("X",), [seen], [hit]), Reading(("Y",), [seen], [hit])])
    assert capacity_support(["a", "b"], maps, shape).tolist() == [[1, 1, 1]]
    assert feature_support(["a", "b"], maps, shape).tolist() == [[1, 0, 0]]


@pytest.mark.parametrize(
    ("moments", "lengths_m"),
    [("cell_centres", (333.6, 315.9)), ("cell_areas", (300.0, 300.0))],
)
def test_a_bar_keeps_its_length_however_finely_it_is_sampled_only_by_cell_areas(moments, lengths_m):
    """SAT-04: a 300 x 90 m bar measured on its cells' centres, with the sample covariance and
    a cell added after the square root, is 333.6 m long at 30 m and 315.9 m at 15 m, and its
    elongation crosses 3 between them. Measured by its cells' areas (each cell's own second
    moment added to the population covariance) it is 300 x 90 m at any sampling, turned or
    not; the default stays the method of record."""

    from mining_pipeline.core.remote_sensing.mineral_features import Limits, elongate_parts

    found = []
    for cell, size in ((30.0, (3, 10)), (15.0, (6, 20))):
        bar = np.zeros((size[0] + 4, size[1] + 4), bool)
        bar[2 : 2 + size[0], 2 : 2 + size[1]] = True
        _, (part,) = elongate_parts(bar, Limits(2, 0.0), 1.0, 1.0, moments=moments)
        found.append((part.length * cell, part.width * cell))
    assert [round(length, 1) for length, _ in found] == list(lengths_m)
    if moments == "cell_areas":
        assert all(width == pytest.approx(90.0) for _, width in found)
        square = np.zeros((9, 9), bool)
        square[2:7, 2:7] = True
        _, (part,) = elongate_parts(square, Limits(2, 0.0), 1.0, 1.0, moments=moments)
        assert part.length == pytest.approx(5.0) and part.width == pytest.approx(5.0)
