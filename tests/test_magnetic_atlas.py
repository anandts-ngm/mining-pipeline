"""Anomaly picking and the PDF anomaly atlas, with and without registered context layers."""

from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np
import pytest
import rasterio
from affine import Affine

from mining_pipeline.core.magnetics import anomalies
from mining_pipeline.products import magnetic_atlas, pdf_map

EPSG = 32647
SPACING = 10.0
# South-first grids with a north-up transform, exactly as the interpretation module returns them.
TRANSFORM = Affine(SPACING, 0.0, 559_800.0, 0.0, -SPACING, 4_946_200.0)
SHAPE = (140, 60)  # rows (northings), columns (eastings)
BODY = (560_100.0, 4_945_500.0)


def test_summary_slices_include_every_inversion_scope():
    paths = [
        Path(f"block_{scope}_{quantity}_Depth_{depth:03}m_v01.tif")
        for scope in ("MAG_B01", "MAG_B02", "GROUND_B01")
        for quantity in ("Scalar_Susceptibility", "MVI_Amplitude")
        for depth in (25, 50, 100, 150)
    ]
    selected = magnetic_atlas._lean_slices(paths)
    assert len(selected) == 12
    for scope in ("MAG_B01", "MAG_B02", "GROUND_B01"):
        assert sum(f"block_{scope}_" in path.name for path in selected) == 4
    assert all("_Depth_050m" in path.name or "_Depth_100m" in path.name for path in selected)


@pytest.mark.parametrize("airborne,ground", [(True, False), (False, True), (True, True)])
def test_merged_sheet_labels_only_present_platforms(boundary, lines, airborne, ground):
    extent = (559_800.0, 4_944_800.0, 560_400.0, 4_946_200.0)
    page = magnetic_atlas._merged_field_page(
        pdf_map.map_frame(extent),
        np.ones((20, 20)),
        extent,
        subtitle="Date-specific campaign",
        boundary=boundary,
        lines=lines,
        anomalies=lines.iloc[:0],
        airborne_coverage=boundary if airborne else None,
        ground_coverage=boundary if ground else None,
        inferred_top_first=None,
        summary=[],
        page_number=1,
    )
    assert ("UAV flight coverage" in page.content) is airborne
    assert ("Ground walking coverage" in page.content) is ground
    if not ground:
        assert "UAV survey" in page.content and "ground survey" not in page.content
    if not airborne:
        assert "ground survey" in page.content and "UAV" not in page.content


def test_merged_overlap_caption_survives_a_long_legend(tmp_path, boundary, lines, monkeypatch):
    from pypdf import PdfReader

    overlays = [
        magnetic_atlas.VectorOverlay(name=f"Historical reference {i}", frame=lines.iloc[:0])
        for i in range(6)
    ]
    monkeypatch.setattr(magnetic_atlas, "delivered_overlay_vectors", lambda *args: overlays)
    field = _synthetic_grids()["residual_tmi"]
    paths = magnetic_atlas.write_anomaly_atlas(
        tmp_path,
        "Long_Legend",
        project_name="Measured overlap",
        run_id="fixture",
        epsg=EPSG,
        grids={"residual_tmi": field},
        transform=TRANSFORM,
        boundary=boundary,
        lines=lines,
        anomalies=lines.iloc[:0],
        status="PROVISIONAL_NON_SCORING",
        stage="INTERPRETATION_READY",
        grid_spacing_m=SPACING,
        airborne_coverage=boundary,
        ground_coverage=boundary,
        merged={
            "field": field,
            "transform": TRANSFORM,
            "metrics": {
                "merged_overlap_median_difference_nt": 6.0,
                "merged_overlap_gain": 1.41,
                "merged_overlap_prefers_gain": True,
            },
        },
    )
    page = PdfReader(paths[0]).pages[0]
    chunks = []
    text = page.extract_text(
        visitor_text=lambda text, cm, tm, font, size: chunks.append((text, tm))
    )
    text = " ".join(text.split()).lower()
    assert "1.41x the uav" in text and "+6 nt" in text
    assert "cause" in text and "inversion fit" in text
    caption_chunks = [(text, matrix) for text, matrix in chunks if "cause" in text.lower()]
    assert caption_chunks
    assert all(40 <= matrix[5] <= 275 for _, matrix in caption_chunks)
    assert all(0 <= matrix[4] < float(page.mediabox.width) for _, matrix in caption_chunks)


def _synthetic_grids() -> dict[str, np.ndarray]:
    eastings, northings = anomalies.grid_axes(SHAPE, TRANSFORM)
    xx, yy = np.meshgrid(eastings, northings)
    residual = 120.0 * np.exp(-((xx - BODY[0]) ** 2 + (yy - BODY[1]) ** 2) / 60_000.0)
    residual += 0.2 * np.sin(xx / 37.0) * np.cos(yy / 53.0)
    dy, dx = np.gradient(residual, SPACING)
    horizontal = np.hypot(dx, dy)
    vertical = np.gradient(np.gradient(residual, SPACING, axis=0), SPACING, axis=0) * 5.0
    analytic = np.sqrt(dx**2 + dy**2 + vertical**2)
    tilt = np.degrees(np.arctan2(vertical, horizontal + 1e-9))
    grids = {
        "residual_tmi": residual,
        "analytic_signal": analytic,
        "tilt_derivative": tilt,
        "first_vertical_derivative": vertical,
        "horizontal_gradient": horizontal,
        "upward_50m": residual * 0.6,
    }
    # A no-data margin like the real grids carry outside the line buffers.
    for grid in grids.values():
        grid[:4, :] = np.nan
    return grids


def _write_raster(path: Path, array: np.ndarray, transform, *, count: int = 1, nodata=-9999.0):
    import rasterio

    data = np.asarray(array, dtype="float32")
    if data.ndim == 2:
        data = data[None, ...]
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=data.shape[2],
        height=data.shape[1],
        count=count,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=transform,
        nodata=nodata,
    ) as dataset:
        for band in range(count):
            dataset.write(data[band], band + 1)
    return path


@pytest.fixture
def boundary():
    import geopandas as gpd
    from shapely.geometry import box

    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["XV-022954"]},
        geometry=[box(559_850.0, 4_944_850.0, 560_350.0, 4_946_150.0)],
        crs=f"EPSG:{EPSG}",
    )


@pytest.fixture
def lines():
    import geopandas as gpd
    from shapely.geometry import LineString

    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {
            "line_id": ["L001", "L002", "L003"],
            "block_id": ["B01", "B01", "B01"],
        },
        geometry=[
            LineString([(560_000.0, 4_945_000.0), (560_000.0, 4_946_000.0)]),
            LineString([(560_100.0, 4_946_000.0), (560_100.0, 4_945_000.0)]),
            LineString([(560_200.0, 4_945_000.0), (560_200.0, 4_946_000.0)]),
        ],
        crs=f"EPSG:{EPSG}",
    )


@pytest.fixture
def context_layers(tmp_path):
    """A DEM, a 3-band composite, one ASTER ratio and a geology package around the survey."""

    import geopandas as gpd
    from shapely.geometry import LineString, box

    wide = Affine(25.0, 0.0, 559_000.0, 0.0, -25.0, 4_947_000.0)
    rows, columns = 100, 80
    yy, xx = np.mgrid[0:rows, 0:columns]
    dem = 1700.0 + 40.0 * np.sin(xx / 9.0) + 25.0 * np.cos(yy / 7.0)
    dem_path = _write_raster(tmp_path / "Alos_Palsar_DEM_12.5m.tif", dem, wide)
    composite = np.stack([xx * 3.0, yy * 2.5, (xx + yy) * 1.5]).astype("float32")
    basemap_path = _write_raster(
        tmp_path / "T49UFQ_20250527_True.tif", composite, wide, count=3, nodata=None
    )
    ratio = 0.8 + 0.4 * np.exp(-((xx - 44) ** 2 + (yy - 60) ** 2) / 80.0)
    ratio_path = _write_raster(tmp_path / "Silica_B13_B12_LicenseOnly.tif", ratio, wide)
    geology = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"utga_code": ["P1gd", "D2"], "lithology_value": ["Granodiorite", "Argillite"]},
        geometry=[
            box(559_900.0, 4_945_200.0, 560_150.0, 4_945_800.0),
            box(560_150.0, 4_944_900.0, 560_400.0, 4_946_100.0),
        ],
        crs=f"EPSG:{EPSG}",
    )
    faults = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"type": ["fault"]},
        geometry=[LineString([(559_900.0, 4_945_000.0), (560_350.0, 4_946_100.0)])],
        crs=f"EPSG:{EPSG}",
    )
    geology_path = tmp_path / "Nergui_undur_2026.gpkg"
    geology.to_file(geology_path, layer="Nergui_undur_geology", driver="GPKG")
    faults.to_file(geology_path, layer="Nergui_undur_line", driver="GPKG", mode="a")
    # The real package also carries a plain attribute table (no geometry); it must be skipped.
    import pandas as pd

    from mining_pipeline.core.spatial import vector_io

    vector_io.write_attribute_table(
        pd.DataFrame({"utga_code": ["P1gd"], "note": ["legend row"]}), geology_path, "legend"
    )
    return {
        "dem": dem_path,
        "basemap": basemap_path,
        "ratio": ratio_path,
        "geology": geology_path,
    }


def test_pdf_document_embeds_images_and_keeps_the_single_page_writer(tmp_path):
    image = pdf_map.PdfImage(width=2, height=2, rgb=bytes(range(12)))
    masked = pdf_map.PdfImage(
        width=2, height=2, rgb=bytes(range(12)), alpha=bytes([0, 128, 255, 64])
    )
    pages = (
        pdf_map.PdfPage(
            "0 0 1 rg 0 0 100 100 re f\nq 50 0 0 50 10 10 cm /Im1 Do Q\nq 50 0 0 50 60 60 cm /Im2 Do Q",
            {"Im1": image, "Im2": masked},
        ),
        pdf_map.PdfPage(pdf_map.pdf_text(20, 20, "second page", 10)),
    )
    path = pdf_map.write_pdf_document(tmp_path / "doc.pdf", pages, page_width=200, page_height=200)
    data = path.read_bytes()
    assert data.startswith(b"%PDF-1.4")
    assert b"/Count 2" in data
    assert data.count(b"/Type /Page ") == 2
    assert b"/Subtype /Image /Width 2 /Height 2" in data and b"/Filter /FlateDecode" in data
    assert data.count(b"/SMask ") == 1 and b"/ColorSpace /DeviceGray" in data
    assert data.rstrip().endswith(b"%%EOF")

    single = pdf_map.write_pdf_stream(
        tmp_path / "one.pdf", b"0 0 m 1 1 l S", page_width=100, page_height=100
    )
    assert b"/Count 1" in single.read_bytes()
    with pytest.raises(ValueError):
        pdf_map.PdfImage(width=2, height=2, rgb=b"short")
    with pytest.raises(ValueError):
        pdf_map.PdfImage(width=2, height=2, rgb=bytes(12), alpha=b"xy")


def test_pick_anomalies_finds_the_synthetic_body_with_coordinates(boundary, lines):
    grids = _synthetic_grids()
    picks = anomalies.pick_anomalies(grids, TRANSFORM, boundary, epsg=EPSG)

    assert len(picks) >= 1
    top = picks.sort_values("rank").iloc[0]
    assert top.anomaly_id == "AN-001" and top.strength == "high"
    assert abs(top.easting_m - BODY[0]) <= 2 * SPACING
    assert abs(top.northing_m - BODY[1]) <= 2 * SPACING
    assert 44.6 < top.latitude < 44.7 and 99.7 < top.longitude < 99.8
    assert (
        top.footprint_m > 0 and np.isfinite(top.analytic_signal_nt_m) and np.isfinite(top.tilt_deg)
    )
    # residual_tmi_nt is the detrended residual, so the fitted plane takes a little off the peak.
    assert top.residual_tmi_nt > 80.0 and top.polarity == "positive"
    assert top.pick_basis == "residual_tmi"
    assert list(picks.columns[: len(anomalies.PICK_COLUMNS)]) == list(anomalies.PICK_COLUMNS)

    summary = anomalies.pick_summary(picks, grids)
    assert summary["anomaly_picks"] == len(picks) and int(summary["anomaly_picks_high"]) >= 1
    assert 0 < float(summary["anomaly_threshold"]) < 100.0
    assert summary["anomaly_regional_removed"] == "first-order plane"

    empty = anomalies.pick_anomalies(
        {"analytic_signal": np.full(SHAPE, np.nan)}, TRANSFORM, boundary, epsg=EPSG
    )
    assert len(empty) == 0 and list(empty.columns[: len(anomalies.PICK_COLUMNS)]) == list(
        anomalies.PICK_COLUMNS
    )


def test_write_anomaly_atlas_renders_one_page_per_grid_plus_the_table(tmp_path, boundary, lines):
    grids = _synthetic_grids()
    picks = anomalies.pick_anomalies(grids, TRANSFORM, boundary, epsg=EPSG)
    atlas, *side_reports = magnetic_atlas.write_anomaly_atlas(
        tmp_path,
        "XV022954_Test",
        project_name="Darhan Suujiin Hudag",
        run_id="atlas-test",
        epsg=EPSG,
        grids=grids,
        transform=TRANSFORM,
        boundary=boundary,
        lines=lines,
        anomalies=picks,
        status="PROVISIONAL_NON_SCORING",
        stage="INTERPRETATION_READY",
        grid_spacing_m=SPACING,
    )
    data = atlas.read_bytes()
    assert atlas.name == "XV022954_Test_Phase11_Magnetic_Anomaly_Atlas_v01.pdf"
    # The summary sheet, four grid sheets (the horizontal gradient and the upward continuation
    # stay in the QGIS project only) and the table.
    assert b"/Count 5" in data
    assert data.count(b"/Subtype /Image") == 4  # one image per grid sheet
    assert b"/SMask" not in data  # no underlay, so the grids are opaque
    assert b"(AN-001)" in data and b"(Anomaly picks with coordinates)" in data
    assert b"(Tilt derivative \\(degrees\\))" in data

    csv_path = magnetic_atlas.write_anomaly_csv(tmp_path, "XV022954_Test", picks)
    header = csv_path.read_text(encoding="utf-8").splitlines()[0]
    assert header.startswith("anomaly_id,rank,easting_m,northing_m,longitude,latitude,")


def test_atlas_with_registered_context_adds_imagery_ratio_and_geology_pages(
    tmp_path, boundary, lines, context_layers
):
    from types import SimpleNamespace

    records = [
        SimpleNamespace(
            no=11,
            filename="Alos_Palsar_DEM_12.5m.tif",
            processing_role="dem-elevation",
            evidence_group="02_Topography",
            is_sidecar=False,
        ),
        SimpleNamespace(
            no=77,
            filename="T49UFQ_20250527_True.tif",
            processing_role="sentinel-composite",
            evidence_group="06_Remote_Sensing",
            is_sidecar=False,
        ),
        SimpleNamespace(
            no=76,
            filename="T49UFQ_20250527_Lith.tif",
            processing_role="sentinel-composite",
            evidence_group="06_Remote_Sensing",
            is_sidecar=False,
        ),
        SimpleNamespace(
            no=50,
            filename="Silica_B13_B12_LicenseOnly.tif",
            processing_role="received-alteration",
            evidence_group="06_Remote_Sensing",
            is_sidecar=False,
        ),
        SimpleNamespace(
            no=58,
            filename="Silica_B13_B12_WorkingArea.tif",
            processing_role="received-alteration",
            evidence_group="06_Remote_Sensing",
            is_sidecar=False,
        ),
        SimpleNamespace(
            no=13,
            filename="Nergui_undur_2026.gpkg",
            processing_role="",
            evidence_group="03_Geology",
            is_sidecar=False,
        ),
        SimpleNamespace(
            no=99,
            filename="missing_on_disk.tif",
            processing_role="dem-elevation",
            evidence_group="02_Topography",
            is_sidecar=False,
        ),
    ]
    index = {
        "Alos_Palsar_DEM_12.5m.tif": context_layers["dem"],
        "T49UFQ_20250527_True.tif": context_layers["basemap"],
        "T49UFQ_20250527_Lith.tif": context_layers["basemap"],
        "Silica_B13_B12_LicenseOnly.tif": context_layers["ratio"],
        "Silica_B13_B12_WorkingArea.tif": _write_raster(
            tmp_path / "Silica_B13_B12_WorkingArea.tif",
            np.linspace(0.8, 1.2, 8000).reshape(100, 80),
            Affine(25.0, 0.0, 559_000.0, 0.0, -25.0, 4_947_000.0),
        ),
        "Nergui_undur_2026.gpkg": context_layers["geology"],
    }
    context = magnetic_atlas.resolve_atlas_context(records, index, epsg=EPSG)

    assert context.dem == context_layers["dem"] and context.basemap == context_layers["basemap"]
    # The same ratio is registered clipped two ways; the working-area clip covers the survey
    # around the licence, so it is the one drawn, and the ratio appears once.
    assert list(context.rasters) == [("ASTER Silica", index["Silica_B13_B12_WorkingArea.tif"])]
    assert any("Silica_B13_B12_WorkingArea.tif (register #58)" in s for s in context.sources)
    # True colour wins the one basemap slot; the other band combination stays as imagery.
    assert [title for title, _path in context.composites] == [
        "Satellite composite T49UFQ_20250527_Lith"
    ]
    assert [overlay.name for overlay in context.vectors] == [
        "Nergui_undur_2026: Nergui_undur_geology",
        "Nergui_undur_2026: Nergui_undur_line",
    ]
    assert context.vectors[0].label_field == "utga_code"
    assert context.vectors[1].stroke == magnetic_atlas.FAULT_STROKE
    assert any(source.startswith("Basemap: T49UFQ") for source in context.sources)
    assert any("register #13" in source for source in context.sources)

    grids = _synthetic_grids()
    picks = anomalies.pick_anomalies(grids, TRANSFORM, boundary, epsg=EPSG)
    atlas, *side_reports = magnetic_atlas.write_anomaly_atlas(
        tmp_path,
        "XV023099_Test",
        project_name="Nergui Undur",
        run_id="context-test",
        epsg=EPSG,
        grids=grids,
        transform=TRANSFORM,
        boundary=boundary,
        lines=lines,
        anomalies=picks,
        status="PROVISIONAL_NON_SCORING",
        stage="INTERPRETATION_READY",
        grid_spacing_m=SPACING,
        context=context,
    )
    data = atlas.read_bytes()
    # 6 grids + basemap + 1 further composite + residual-over-imagery + 1 ASTER + table + sources
    # Four grid sheets, the one location sheet on the satellite basemap, and the table: the
    # band-combination composites and the ASTER ratio stay in the QGIS project only.
    # Summary, four grid sheets, the location sheet on the satellite basemap, the sources sheet
    # and the table: composites and ASTER ratios stay in the QGIS project only.
    assert re.findall(rb"/Count (\d+)", data) == [b"7"]
    assert data.count(b"/SMask ") == 4  # the four hillshaded grid sheets
    assert (
        b"(Satellite composite T49UFQ_20250527_True with survey lines, geology and anomaly picks)"
        in data
    )
    # The other band combinations and the alteration ratios are QGIS-only context now.
    assert b"T49UFQ_20250527_Lith with survey lines" not in data
    assert b"(ASTER Silica ratio with geology and magnetic anomaly picks)" not in data
    assert b"(Context layers and their sources)" in data
    assert b"(P1gd)" in data and b"(Mapped structure)" in data and b"(Geology unit outline)" in data


def test_build_atlas_from_an_existing_deliverables_folder(tmp_path, boundary, lines):
    import geopandas as gpd

    from mining_pipeline.core.spatial import vector_io

    prefix = "XV022954_Test"
    grids = _synthetic_grids()
    for name in ("residual_tmi", "analytic_signal", "tilt_derivative"):
        array = np.flipud(grids[name]).astype("float32")
        array[~np.isfinite(array)] = -9999.0
        _write_raster(tmp_path / f"{prefix}_Phase11_Magnetic_{name}_v01.tif", array, TRANSFORM)
    gpkg = tmp_path / f"{prefix}_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    vector_io.write_layer(lines, gpkg, "flight_lines")
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["B01"]}, geometry=[lines.union_all().buffer(35.0)], crs=f"EPSG:{EPSG}"
    )
    vector_io.write_layer(coverage, gpkg, "survey_coverage")
    (tmp_path / f"{prefix}_Phase11_Magnetic_Campaign_Manifest_v01.json").write_text(
        json.dumps(
            {
                "run_id": "earlier-run",
                "status": "PROVISIONAL_NON_SCORING",
                "stage": "INTERPRETATION_READY",
                "settings": {"grid_spacing_m": SPACING},
            }
        ),
        encoding="utf-8",
    )

    outputs = magnetic_atlas.build_atlas_from_deliverables(
        tmp_path, boundary=boundary, epsg=EPSG, project_name="Darhan Suujiin Hudag"
    )

    assert [path.name for path in outputs] == [
        f"{prefix}_Phase11_Magnetic_Anomaly_Atlas_v01.pdf",
        f"{prefix}_Phase11_Magnetic_Anomaly_Picks_v01.csv",
        f"{prefix}_Phase11_Magnetic_Anomaly_Atlas_Manifest_v01.json",
    ]
    assert all(path.is_file() and path.stat().st_size for path in outputs)
    assert b"Terrain reference: assumed flat" in outputs[0].read_bytes()
    picks = gpd.read_file(gpkg, layer="magnetic_anomaly_picks")
    assert len(picks) >= 1 and picks.iloc[0]["block_id"] == "B01"
    sidecar = json.loads(outputs[2].read_text(encoding="utf-8"))
    assert sidecar["anomaly_picks"] == len(picks)
    assert sidecar["grids"] == ["analytic_signal", "residual_tmi", "tilt_derivative"]
    assert any("assumed flat" in note for note in sidecar["context_sources"])
    assert sidecar["terrain_reference"]["basis"] == "assumed_flat"
    assert "not evidence of grade" in sidecar["caveat"]


def test_residual_raster_prefers_the_airborne_grid_over_the_ground_grid(tmp_path):
    """A ground walking-magnetometer grid covers a fraction of the survey.

    Alphabetical order puts ``Ground_Magnetic`` first, which draped a small patch under a scene
    the airborne bodies filled; the airborne family has to win when both exist.
    """

    prefix = "XV023099_Nergui_Undur"
    ground = tmp_path / f"{prefix}_Phase11_Ground_Magnetic_residual_tmi_v01.tif"
    airborne = tmp_path / f"{prefix}_Phase11_Magnetic_residual_tmi_v01.tif"
    assert magnetic_atlas.residual_raster(tmp_path, prefix) is None
    ground.touch()
    assert magnetic_atlas.residual_raster(tmp_path, prefix) == ground
    airborne.touch()
    assert magnetic_atlas.residual_raster(tmp_path, prefix) == airborne


def test_residual_rgba_makes_unsurveyed_ground_transparent():
    """The 3-D scene hangs this over the bodies; no-data must not paint over them."""

    grid = np.full((4, 3), 20.0)
    grid[0, 0] = np.nan  # south-west corner has no data
    rgba = magnetic_atlas.residual_rgba(grid)
    rgb = magnetic_atlas.residual_rgb(grid)
    assert rgba.shape == (4, 3, 4) and rgba.dtype == np.uint8
    assert (rgba[..., :3] == rgb).all()  # colours are unchanged
    assert rgba[-1, 0, 3] == 0  # top-first: the NaN cell is the last row
    assert (np.delete(rgba[..., 3].ravel(), -3) == 255).all()


def _write_context_raster(path, *, bands, values, epsg=EPSG):
    import rasterio

    height, width = values.shape[-2:]
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=bands,
        dtype="float32",
        crs=f"EPSG:{epsg}",
        transform=Affine(20.0, 0.0, 559_800.0, 0.0, -20.0, 4_946_200.0),
        nodata=-9999.0,
    ) as dataset:
        for band in range(bands):
            dataset.write(np.asarray(values if bands == 1 else values[band], "float32"), band + 1)
    return path


def test_context_drapes_render_every_registered_image_on_one_extent(tmp_path):
    """The scene swaps drapes in place, so each must share the survey extent and pixel grid."""

    ramp = np.tile(np.linspace(0.0, 1.0, 40, dtype="float32"), (30, 1))
    ratio = _write_context_raster(
        tmp_path / "Clay_AlOH_B05_B06_LicenseOnly.tif", bands=1, values=ramp
    )
    truecolour = _write_context_raster(
        tmp_path / "T49UFQ_True.tif", bands=3, values=np.stack([ramp, ramp * 0.5, ramp * 0.2])
    )
    dem = _write_context_raster(tmp_path / "dem.tif", bands=1, values=ramp * 100.0 + 900.0)
    lithology = _write_context_raster(
        tmp_path / "T49UFQ_Lith.tif", bands=3, values=np.stack([ramp * 0.2, ramp, ramp * 0.5])
    )
    context = magnetic_atlas.AtlasContext(
        dem=dem,
        basemap=truecolour,
        basemap_title="Satellite composite",
        composites=(("Satellite composite lithology", lithology),),
        rasters=(("ASTER Clay AlOH", ratio),),
    )
    extent = (559_800.0, 4_945_600.0, 560_600.0, 4_946_200.0)
    drapes = magnetic_atlas.context_drapes(context, extent, epsg=EPSG, pixels=64)

    assert [name for name, _rgb, _extent in drapes] == [
        "Satellite composite",
        "Satellite composite lithology",
        "DEM hillshade",
        "ASTER Clay AlOH",
    ]
    for _name, rgb, drape_extent in drapes:
        assert drape_extent == extent
        assert rgb.shape == (48, 64, 4) and rgb.dtype == np.uint8  # 800 x 600 m at 64 px wide
        assert rgb[..., 3].max() == 255  # the raster covers this extent

    # Ground with no source data is transparent, so it cannot hide a body beneath it.
    off_extent = (600_000.0, 4_945_600.0, 600_800.0, 4_946_200.0)
    off = magnetic_atlas.context_drapes(context, off_extent, epsg=EPSG, pixels=32)
    assert all(rgb[..., 3].max() == 0 for _name, rgb, _extent in off)
    assert magnetic_atlas.context_drapes(magnetic_atlas.AtlasContext(), extent, epsg=EPSG) == ()


def test_context_qgis_layers_add_imagery_and_geology_without_stacking_them(tmp_path):
    import geopandas as gpd
    from shapely.geometry import LineString, box

    from mining_pipeline.products import magnetics as magnetic_products

    ramp = np.tile(np.linspace(0.0, 1.0, 20, dtype="float32"), (20, 1))
    ratio = _write_context_raster(tmp_path / "Silica_B13_B12_LicenseOnly.tif", bands=1, values=ramp)
    truecolour = _write_context_raster(
        tmp_path / "T49UFQ_True.tif", bands=3, values=np.stack([ramp, ramp, ramp])
    )
    faults = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["F1"]},
        geometry=[LineString([(559_800.0, 4_945_800.0), (560_200.0, 4_946_000.0)])],
        crs=f"EPSG:{EPSG}",
    )
    units = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"name": ["unit"]},
        geometry=[box(559_800.0, 4_945_800.0, 560_200.0, 4_946_000.0)],
        crs=f"EPSG:{EPSG}",
    )
    geology = tmp_path / "geology.gpkg"
    units.to_file(geology, layer="units", driver="GPKG")
    lithology = _write_context_raster(
        tmp_path / "T49UFQ_Lith.tif", bands=3, values=np.stack([ramp, ramp, ramp])
    )
    context = magnetic_atlas.AtlasContext(
        basemap=truecolour,
        basemap_title="Satellite composite T49UFQ",
        composites=(("Satellite composite lithology", lithology),),
        rasters=(("ASTER Silica", ratio),),
        vectors=(
            magnetic_atlas.VectorOverlay(
                name="geology: units", frame=units, path=geology, layer="units"
            ),
            magnetic_atlas.VectorOverlay(
                name="faults",
                frame=faults,
                stroke=magnetic_atlas.FAULT_STROKE,
                line_width=0.9,
                path=tmp_path / "faults.shp",
            ),
        ),
    )
    (tmp_path / "faults.shp").touch()
    layers = magnetic_products._context_qgis_layers(context, tmp_path / "project.qgz")

    assert [layer.name for layer in layers] == [
        "Satellite composite T49UFQ",
        "Satellite composite lithology",
        "ASTER Silica",
        "geology: units",
        "faults",
    ]
    assert [layer.group for layer in layers] == [
        magnetic_products.IMAGERY_GROUP,
        magnetic_products.IMAGERY_GROUP,
        magnetic_products.IMAGERY_GROUP,
        magnetic_products.GEOLOGY_GROUP,
        magnetic_products.GEOLOGY_GROUP,
    ]
    # Only the true-colour basemap opens ticked; the rest would just stack colour on top of it.
    assert [layer.visible for layer in layers] == [True, False, False, False, False]
    assert all(layer.read_only for layer in layers)
    assert layers[0].source == "T49UFQ_True.tif" and layers[0].raster_style.kind == "rgb"
    assert layers[1].raster_style.kind == "rgb"
    assert layers[2].raster_style.kind == "pseudocolor"
    assert layers[3].source == "geology.gpkg|layername=units"
    assert layers[3].geometry == "MultiPolygon" and layers[4].geometry == "MultiLineString"
    assert magnetic_products._context_qgis_layers(None, tmp_path / "project.qgz") == []


def test_deliverable_projects_never_link_the_raw_archive(tmp_path):
    """A published project is flattened beside its own files; raw imagery cannot travel with it.

    ``process_campaign`` therefore links the registered context only for working projects. This
    checks the switch at its narrowest point: the project writer itself.
    """

    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.core.magnetics.contracts import CampaignStatus
    from mining_pipeline.core.spatial import vector_io
    from mining_pipeline.products import magnetics as magnetic_products
    from mining_pipeline.products.qgis_project import read_qgz_layers

    archive = tmp_path / "raw_archive"
    archive.mkdir()
    ramp = np.tile(np.linspace(0.0, 1.0, 20, dtype="float32"), (20, 1))
    truecolour = _write_context_raster(
        archive / "T49UFQ_True.tif", bands=3, values=np.stack([ramp, ramp, ramp])
    )
    dem = _write_context_raster(archive / "dem.tif", bands=1, values=ramp * 100.0 + 900.0)
    context = magnetic_atlas.AtlasContext(
        dem=dem, basemap=truecolour, basemap_title="Satellite composite"
    )

    deliverables = tmp_path / "deliverables"
    deliverables.mkdir()
    gpkg = deliverables / "X_Phase11_Magnetic_Campaign_Data_v01.gpkg"
    vector_io.write_layer(
        gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            {"block_id": ["B01"]},
            geometry=[box(559_800.0, 4_945_800.0, 560_200.0, 4_946_000.0)],
            crs=f"EPSG:{EPSG}",
        ),
        gpkg,
        "survey_coverage",
    )

    def build(**kwargs):
        return magnetic_products.write_qgis(
            deliverables,
            "Test",
            "X",
            EPSG,
            gpkg,
            (),
            (),
            CampaignStatus.PROVISIONAL_NON_SCORING,
            None,
            **kwargs,
        )

    linked = read_qgz_layers(build(dem_path=dem, context=context))
    assert {"Context imagery", "Terrain"} <= {layer["group"] for layer in linked}
    assert any(".." in layer["datasource"] for layer in linked)

    # What a deliverable gets: its own files only.
    deliverable = read_qgz_layers(build(dem_path=None, context=None))
    assert not {"Context imagery", "Context geology", "Terrain"} & {
        layer["group"] for layer in deliverable
    }
    for layer in deliverable:
        source = layer["datasource"].partition("|")[0]
        resolved = (deliverables / source).resolve()
        assert resolved.is_relative_to(deliverables.resolve()), f"links outside: {resolved}"
        assert not resolved.is_relative_to(archive.resolve())


def test_composite_title_admits_when_the_drawn_bands_are_a_guess(tmp_path):
    """A three-band file is RGB by convention; a bigger undeclared stack is not."""

    ramp = np.tile(np.linspace(0.0, 1.0, 8, dtype="float32"), (8, 1))
    three = _write_context_raster(
        tmp_path / "T49UFQ_20250527_True.tif", bands=3, values=np.stack([ramp] * 3)
    )
    eight = _write_context_raster(
        tmp_path / "T49UFQ_20250527_Lith.tif", bands=8, values=np.stack([ramp] * 8)
    )
    assert magnetic_atlas._composite_title("T49UFQ_20250527_True.tif", three) == (
        "Satellite composite T49UFQ_20250527_True"
    )
    assert magnetic_atlas._composite_title("T49UFQ_20250527_Lith.tif", eight) == (
        "Satellite composite T49UFQ_20250527_Lith (bands 1-3 of 8, combination undocumented)"
    )
    # An unreadable file still gets a name rather than sinking the context.
    assert magnetic_atlas._composite_title("gone.tif", tmp_path / "gone.tif") == (
        "Satellite composite gone"
    )


def test_raster_to_frame_keeps_north_up_and_east_right(tmp_path):
    """Every drape is built on this warp, so a flip here would flip all of them silently."""

    values = np.zeros((30, 40), dtype="float32")
    values[:15, :20] = 100.0  # north-west quadrant: row 0 is north, column 0 is west
    values[15:, 20:] = 50.0  # south-east quadrant, a different value
    source = _write_context_raster(tmp_path / "corner.tif", bands=1, values=values)
    with rasterio.open(source) as dataset:
        west, south, east, north = dataset.bounds
    bounds = magnetic_atlas._Bounds(west, south, east, north)
    stack, _cell = magnetic_atlas._raster_to_frame(source, bounds, EPSG, bands=[1], pixels=40)
    warped = stack[0]
    rows, columns = warped.shape
    north_west = float(np.nanmean(warped[: rows // 4, : columns // 4]))
    south_east = float(np.nanmean(warped[-rows // 4 :, -columns // 4 :]))
    north_east = float(np.nanmean(warped[: rows // 4, -columns // 4 :]))
    assert north_west == pytest.approx(100.0, abs=1.0)
    assert south_east == pytest.approx(50.0, abs=1.0)
    assert north_east == pytest.approx(0.0, abs=1.0)


def _survey_frame(eastings, northings, altitude, *, field):
    """A minimal observation frame: the columns the merged gridder actually reads."""

    import pandas as pd

    ee, nn = np.meshgrid(eastings, northings)
    return pd.DataFrame(
        {
            "easting_m": ee.ravel(),
            "northing_m": nn.ravel(),
            "gps_altitude_m": np.full(ee.size, float(altitude)),
            "levelled_nt": field(ee.ravel(), nn.ravel()),
        }
    )


def _merged_inputs():
    """A UAV block on 50 m lines plus a ground patch on 10 m lines, over one anomaly."""

    import geopandas as gpd
    from shapely.geometry import box

    def field(e, n):
        return 300.0 * np.exp(-(((e - 560_300.0) ** 2 + (n - 4_946_300.0) ** 2) / 40_000.0))

    airborne = _survey_frame(
        np.arange(560_000.0, 560_601.0, 10.0),
        np.arange(4_946_000.0, 4_946_601.0, 50.0),
        1_020.0,
        field=field,
    )
    ground = _survey_frame(
        np.arange(560_200.0, 560_401.0, 10.0),
        np.arange(4_946_200.0, 4_946_401.0, 10.0),
        1_000.0,
        field=field,
    )
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["B01"]},
        geometry=[box(560_000.0, 4_946_000.0, 560_600.0, 4_946_600.0)],
        crs=f"EPSG:{EPSG}",
    )
    ground_coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["G01"]},
        geometry=[box(560_200.0, 4_946_200.0, 560_400.0, 4_946_400.0)],
        crs=f"EPSG:{EPSG}",
    )
    return airborne, ground, coverage, ground_coverage


def test_merged_field_covers_the_whole_recorded_area_without_a_gap():
    """The point of the merged sheet: one field, both systems, no holes inside the mask."""

    from mining_pipeline.core.magnetics import interpretation
    from mining_pipeline.core.magnetics.contracts import CampaignSettings

    airborne, ground, coverage, ground_coverage = _merged_inputs()
    mask = interpretation.merged_mask_geometry(coverage, ground_coverage)
    merged = interpretation.build_merged_field(
        airborne,
        ground,
        mask,
        CampaignSettings(target_epsg=EPSG, grid_spacing_m=20.0),
        nominal_spacing_m=50.0,
    )
    field, metrics = merged["field"], merged["metrics"]

    assert metrics["merged_gap_cells"] == 0
    assert np.isfinite(field[merged["mask"]]).all()  # every cell inside the mask has a value
    assert not np.isfinite(field[~merged["mask"]]).any()  # and nothing is invented outside
    assert metrics["merged_bins_airborne"] > 0 and metrics["merged_bins_ground"] > 0
    assert metrics["merged_area_ha"] == pytest.approx(36.0, abs=1.0)  # 600 x 600 m
    # Both surveys feed one model, so the prediction surface clears the higher of the two.
    assert metrics["merged_prediction_height_m"] >= 1_020.0
    # The anomaly comes back in the right place.
    rows = field.shape[0]
    peak = np.unravel_index(np.nanargmax(field), field.shape)
    easting = merged["transform"].c + (peak[1] + 0.5) * 20.0
    northing = merged["transform"].f - (rows - peak[0] - 0.5) * 20.0
    assert abs(easting - 560_300.0) < 60.0 and abs(northing - 4_946_300.0) < 60.0
    # Distance to the nearest reading is small where lines are dense, and drives the caveat.
    assert np.nanmedian(merged["distance_m"]) < 50.0
    assert metrics["merged_inferred_beyond_m"] == pytest.approx(200.0)


def test_merged_field_works_from_one_survey_and_refuses_too_little_data():
    from mining_pipeline.core.magnetics import interpretation
    from mining_pipeline.core.magnetics.contracts import CampaignSettings, MagneticCampaignError

    airborne, _ground, coverage, _ground_coverage = _merged_inputs()
    settings = CampaignSettings(target_epsg=EPSG, grid_spacing_m=20.0)
    mask = interpretation.merged_mask_geometry(coverage)
    only_air = interpretation.build_merged_field(airborne, None, mask, settings)
    assert only_air["metrics"]["merged_bins_ground"] == 0
    assert only_air["metrics"]["merged_gap_cells"] == 0
    assert "merged_overlap_median_difference_nt" not in only_air["metrics"]

    with pytest.raises(MagneticCampaignError, match="too few readings"):
        interpretation.build_merged_field(airborne.head(5), None, mask, settings)
    with pytest.raises(MagneticCampaignError, match="at least one survey"):
        interpretation.build_merged_field(None, None, mask, settings)
    with pytest.raises(MagneticCampaignError, match="coverage polygon"):
        interpretation.merged_mask_geometry()


def test_acquisition_paths_do_not_define_inter_line_support_distance():
    from mining_pipeline.core.magnetics import interpretation
    from mining_pipeline.core.magnetics.contracts import CampaignSettings

    airborne, _, coverage, _ = _merged_inputs()
    merged = interpretation.build_merged_field(
        airborne,
        None,
        interpretation.merged_mask_geometry(coverage),
        CampaignSettings(
            target_epsg=EPSG, grid_spacing_m=20, line_buffer_m=60, survey_selection="all_valid"
        ),
        nominal_spacing_m=500,
    )
    assert merged["metrics"]["merged_inferred_beyond_m"] == 60


def test_merged_mask_closes_holes_and_swallows_the_gap_between_blocks():
    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.core.magnetics import interpretation

    # Two blocks 200 m apart, with the unsurveyed strip between them recorded as a gap.
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["B01", "B02"]},
        geometry=[
            box(0.0, 0.0, 400.0, 400.0).difference(box(150.0, 150.0, 250.0, 250.0)),
            box(600.0, 0.0, 1_000.0, 400.0),
        ],
        crs=f"EPSG:{EPSG}",
    )
    gaps = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"gap_id": ["G1"]},
        geometry=[box(400.0, 0.0, 600.0, 400.0)],
        crs=f"EPSG:{EPSG}",
    )
    without_gap = interpretation.merged_mask_geometry(coverage)
    assert without_gap.geom_type == "MultiPolygon"
    assert without_gap.area == pytest.approx(400.0 * 400.0 * 2)  # the interior hole is closed
    with_gap = interpretation.merged_mask_geometry(coverage, None, gaps)
    assert with_gap.area == pytest.approx(1_000.0 * 400.0)  # one contiguous sheet


def test_drop_slivers_keeps_patches_and_discards_inter_line_strips():
    from mining_pipeline.core.magnetics import interpretation

    mask = np.zeros((120, 120), dtype=bool)
    mask[10, :] = True  # a one-cell strip between two lines: 1.2 km long yet only 10 m wide
    mask[40:55, 40:55] = True  # a 150 x 150 m patch = 2.25 ha
    kept = interpretation._drop_slivers(mask, 10.0)
    # The strip is 1.2 ha, so area alone would keep it; width is what rules it out.
    assert mask[10, :].sum() * 100 > 1e4
    assert kept[40:55, 40:55].all() and not kept[10, :].any()
    assert not interpretation._drop_slivers(np.zeros((5, 5), dtype=bool), 10.0).any()


def test_coverage_outline_collapses_a_comb_of_flight_line_buffers():
    """150 parallel line buffers must read as one boundary, not a tooth per gap."""

    import geopandas as gpd
    from shapely.geometry import box

    strips = [box(0.0, y, 3_000.0, y + 35.0) for y in np.arange(0.0, 3_000.0, 60.0)]
    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"line_id": [f"L{index:03d}" for index in range(len(strips))]},
        geometry=strips,
        crs=f"EPSG:{EPSG}",
    )
    raw_coordinates = sum(len(strip.exterior.coords) for strip in strips)
    outlines = magnetic_atlas._coverage_outline(coverage)
    assert len(outlines) == 1
    assert sum(len(outline.exterior.coords) for outline in outlines) < raw_coordinates / 10
    # Sealing the gaps grows the area, and it must stay inside the flown envelope.
    assert coverage.geometry.union_all().area < outlines[0].area <= 3_000.0 * 3_000.0


def test_merged_raster_is_skipped_by_the_grid_loader_but_leads_the_scene(tmp_path):
    """The merged field is a product of the grids, not one of them.

    On a case-sensitive filesystem its filename sorts before every airborne grid; if the loader
    read it, it would set the transform every real grid is then rejected against, and the atlas
    would have nothing to draw. The scene, by contrast, wants it first: no holes, both systems.
    """

    prefix = "XV023099_Nergui_Undur"
    airborne = tmp_path / f"{prefix}_Phase11_Magnetic_residual_tmi_v01.tif"
    ground = tmp_path / f"{prefix}_Phase11_Ground_Magnetic_residual_tmi_v01.tif"
    merged = (
        tmp_path / f"{prefix}_Phase11_Magnetic_{magnetic_atlas.MERGED_TAG}_residual_tmi_v01.tif"
    )
    for path in (airborne, ground, merged):
        path.touch()
    # The scene drape prefers the merged field, then UAV, then ground.
    assert magnetic_atlas.residual_raster(tmp_path, prefix) == merged
    merged.unlink()
    assert magnetic_atlas.residual_raster(tmp_path, prefix) == airborne
    # Names tell the reader which survey a drape came from.
    assert magnetic_atlas.field_drape_name(merged) == "Merged residual field"
    assert magnetic_atlas.field_drape_name(airborne) == "Residual field, UAV survey only"
    assert magnetic_atlas.field_drape_name(ground) == "Residual field, ground walking survey only"
    # And the family name used everywhere is a single constant.
    assert f"Magnetic_{magnetic_atlas.MERGED_TAG}" == magnetic_atlas.RASTER_FAMILIES[0]


def test_only_the_merged_field_opens_ticked_in_the_qgis_project(tmp_path):
    from mining_pipeline.products import magnetics as magnetic_products

    prefix = "X_Phase11"
    airborne = tmp_path / f"{prefix}_Magnetic_residual_tmi_v01.tif"
    ground = tmp_path / f"{prefix}_Ground_Magnetic_residual_tmi_v01.tif"
    merged = tmp_path / f"{prefix}_Magnetic_{magnetic_atlas.MERGED_TAG}_residual_tmi_v01.tif"
    gradient = tmp_path / f"{prefix}_Magnetic_horizontal_gradient_v01.tif"
    visible = magnetic_products._field_layer_visible
    with_merged = (airborne, ground, merged, gradient)
    assert [visible(path, with_merged) for path in with_merged] == [False, False, True, False]
    without = (airborne, ground, gradient)
    assert [visible(path, without) for path in without] == [True, True, False]


def test_composite_layers_get_a_finite_per_band_stretch_despite_undeclared_nan(tmp_path):
    """A float composite with NaN outside its footprint and no declared nodata.

    QGIS rendered these black because one 0-255 stretch was written for reflectance that tops
    out near 0.36, and the first attempt to compute a real stretch died on the NaN. Each band
    must get finite limits from its own finite values.
    """

    import rasterio
    from affine import Affine

    from mining_pipeline.products import magnetics as magnetic_products

    band = np.tile(np.linspace(0.02, 0.36, 40, dtype="float32"), (30, 1))
    band[:5, :] = np.nan  # outside the tile: undeclared no-data
    path = tmp_path / "T49UFQ_True.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=40,
        height=30,
        count=3,
        dtype="float32",
        crs=f"EPSG:{EPSG}",
        transform=Affine(10.0, 0.0, 559_800.0, 0.0, -10.0, 4_946_200.0),
    ) as dataset:
        for index, scale in enumerate((1.0, 0.5, 0.25), start=1):
            dataset.write(band * scale, index)
    with rasterio.open(path) as dataset:
        limits = [magnetic_products._percentile_limits(dataset, b) for b in (1, 2, 3)]
    for (low, high), scale in zip(limits, (1.0, 0.5, 0.25), strict=True):
        assert np.isfinite(low) and np.isfinite(high) and high > low
        assert 0.0 < low < high <= 0.36 * scale + 1e-6
    # And the style built from those limits is what the project writer accepts.
    from mining_pipeline.products.qgis_project import rgb_style

    assert rgb_style(band_limits=tuple(limits)).band_limits == tuple(limits)


def _polygon(*bounds, epsg: int = EPSG):
    import geopandas as gpd
    from shapely.geometry import box

    return gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"id": [1]}, geometry=[box(*bounds)], crs=f"EPSG:{epsg}"
    )


def _ground_grids(peaks) -> dict[str, np.ndarray]:
    """A walking-survey grid: read at the surface, so far larger amplitudes than at flight height."""

    eastings, northings = anomalies.grid_axes(SHAPE, TRANSFORM)
    xx, yy = np.meshgrid(eastings, northings)
    residual = 0.2 * np.sin(xx / 37.0) * np.cos(yy / 53.0)
    for (x, y), amplitude in peaks:
        residual = residual + amplitude * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / 20_000.0)
    dy, dx = np.gradient(residual, SPACING)
    vertical = np.gradient(np.gradient(residual, SPACING, axis=0), SPACING, axis=0) * 5.0
    horizontal = np.hypot(dx, dy)
    return {
        "residual_tmi": residual,
        "analytic_signal": np.sqrt(dx**2 + dy**2 + vertical**2),
        "tilt_derivative": np.degrees(np.arctan2(vertical, horizontal + 1e-9)),
        "first_vertical_derivative": vertical,
        "horizontal_gradient": horizontal,
    }


WALKED_ONLY = (559_900.0, 4_945_000.0)


def test_ground_picks_are_added_only_where_the_walk_went_and_no_flight_did(boundary):
    """One body must not appear twice with two irreconcilable amplitudes.

    A walking magnetometer reads at the surface and an aircraft 40 m above it, so the same body
    gives wildly different numbers to the two systems. The ground grid therefore contributes only
    where the walk actually went and no flight covered, and the merged table is re-ranked so the
    strongest anomaly leads whichever system found it.
    """

    flown = _polygon(559_950.0, 4_945_200.0, 560_350.0, 4_946_150.0)
    walked = _polygon(559_850.0, 4_944_900.0, 560_340.0, 4_945_700.0)
    ground = _ground_grids(
        [
            (WALKED_ONLY, 900.0),  # walked, never flown: this is what the ground survey adds
            (BODY, 700.0),  # under the flight lines: the aircraft already reported it
            ((559_880.0, 4_946_050.0), 800.0),  # beyond the walk: grid buffer, not a reading
        ]
    )

    picks = anomalies.pick_with_ground_survey(
        _synthetic_grids(),
        TRANSFORM,
        boundary,
        epsg=EPSG,
        coverage=flown,
        ground_grids=ground,
        ground_transform=TRANSFORM,
        ground_coverage=walked,
    )

    from_ground = picks[picks["block_id"] == anomalies.GROUND_BLOCK_ID]
    assert len(from_ground) == 1
    added = from_ground.iloc[0]
    assert added.anomaly_id == f"{anomalies.GROUND_PICK_PREFIX}001"
    assert added.pick_basis.startswith("ground_")
    assert abs(added.easting_m - WALKED_ONLY[0]) <= 2 * SPACING
    assert abs(added.northing_m - WALKED_ONLY[1]) <= 2 * SPACING
    # The ground reads the strongest amplitude, so it leads the merged, re-ranked table.
    assert list(picks["rank"]) == list(range(1, len(picks) + 1))
    assert picks.sort_values("rank").iloc[0].anomaly_id == added.anomaly_id

    airborne_ids = set(picks.loc[picks["block_id"] != anomalies.GROUND_BLOCK_ID, "anomaly_id"])
    assert airborne_ids and all(
        not str(value).startswith(anomalies.GROUND_PICK_PREFIX) for value in airborne_ids
    )

    summary = anomalies.pick_summary(picks, _synthetic_grids())
    assert summary["anomaly_picks_ground_survey"] == 1
    # The threshold belongs to the system this summary describes, not to whichever row came first.
    airborne_thresholds = set(
        picks.loc[picks["pick_basis"] == "residual_tmi", "threshold_value"].round(6)
    )
    assert round(float(summary["anomaly_threshold"]), 6) in airborne_thresholds

    without = anomalies.pick_with_ground_survey(
        _synthetic_grids(), TRANSFORM, boundary, epsg=EPSG, coverage=flown
    )
    assert not (without["block_id"] == anomalies.GROUND_BLOCK_ID).any()


def test_ground_survey_support_measures_the_ground_no_flight_covered(lines):
    """The walking survey earns its sheets by the hectares the aircraft never saw."""

    grids = _ground_grids([(WALKED_ONLY, 900.0)])
    walked = _polygon(559_900.0, 4_945_000.0, 560_100.0, 4_945_400.0)  # 200 x 400 m = 8 ha
    flown = _polygon(560_000.0, 4_945_000.0, 560_300.0, 4_945_400.0)  # overlaps the eastern half
    metrics = {"reconstructed_lines": 7, "retained_line_observations": 4_321}

    support = magnetic_atlas.ground_survey_support(
        grids,
        TRANSFORM,
        walked,
        flown,
        manifest={"ground_campaign": {"metrics": metrics}},
        lines=lines,
    )

    assert support is not None
    assert support["grids"] is grids and support["transform"] is TRANSFORM
    assert support["metrics"] == metrics
    assert support["outside_flight_ha"] == pytest.approx(4.0)
    assert len(support["blocks"]) == 1
    assert support["blocks"][0]["title"].startswith("Walking block B01")

    assert magnetic_atlas.ground_survey_support({}, TRANSFORM, walked, flown) is None
    assert magnetic_atlas.ground_survey_support(grids, None, walked, flown) is None
    # No flight to compare against: the walking survey still reports, without the comparison.
    alone = magnetic_atlas.ground_survey_support(grids, TRANSFORM, walked, None)
    assert alone is not None and alone["outside_flight_ha"] is None and alone["metrics"] == {}


def test_crop_grid_frames_the_walking_block_and_declines_when_it_is_elsewhere():
    """A walking block is a fraction of the licence, so its sheet is cut to its own ground."""

    grid = _ground_grids([(WALKED_ONLY, 900.0)])["residual_tmi"]
    bounds = (560_000.0, 4_945_300.0, 560_200.0, 4_945_600.0)

    cropped = magnetic_atlas._crop_grid(grid, TRANSFORM, bounds, margin_m=50.0)

    assert cropped is not None
    sub, extent = cropped
    assert sub.shape == (40, 30)  # (300 + 2 * 50) / 10 rows by (200 + 2 * 50) / 10 columns
    assert extent[0] <= bounds[0] - 50.0 and extent[2] >= bounds[2] + 50.0
    assert extent[1] <= bounds[1] - 50.0 and extent[3] >= bounds[3] + 50.0
    assert sub.size < grid.size

    assert magnetic_atlas._crop_grid(grid, TRANSFORM, (0.0, 0.0, 100.0, 100.0)) is None


def test_the_regional_plane_is_fitted_inside_each_block_not_across_the_gap_between_them():
    """Two survey blocks kilometres apart are two datums, not one regional trend.

    Each block is levelled against its own base, so their backgrounds differ by hundreds of nT.
    Fitting one plane through both lays a ramp across ground nobody surveyed, and that ramp is
    large enough to report a low inside the high block as a high, and to rank a block by its
    datum rather than by its geology.
    """

    eastings, northings = anomalies.grid_axes(SHAPE, TRANSFORM)
    xx, _yy = np.meshgrid(eastings, northings)
    west = xx < 560_100.0
    field = np.where(west, -160.0, 240.0)
    # A genuine low inside the eastern block: 180 nT under its own background, still positive.
    low = (xx > 560_250.0) & (xx < 560_310.0)
    field = np.where(low, 60.0, field)
    field[~(west | (xx > 560_200.0))] = np.nan  # unsurveyed ground between the two blocks

    import geopandas as gpd
    from shapely.geometry import box

    coverage = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        {"block_id": ["W", "E"]},
        geometry=[
            box(559_805.0, 4_944_805.0, 560_095.0, 4_946_195.0),
            box(560_205.0, 4_944_805.0, 560_395.0, 4_946_195.0),
        ],
        crs=f"EPSG:{EPSG}",
    )

    # The same eastern block, with the western block's datum moved 660 nT.
    far = np.where(west, 500.0, field)
    far[~np.isfinite(field)] = np.nan

    per_block = anomalies._remove_plane(field, TRANSFORM, coverage)
    per_block_far = anomalies._remove_plane(far, TRANSFORM, coverage)
    single = anomalies._remove_plane(field, TRANSFORM, None)
    single_far = anomalies._remove_plane(far, TRANSFORM, None)

    east = np.isfinite(field) & ~west
    # Each block sits on its own zero, so a value means the same thing in either of them.
    assert abs(float(np.nanmedian(per_block[west]))) < 1.0
    assert abs(float(np.nanmedian(per_block[east]))) < 100.0
    # The low reads as a low against its own background, which is the whole point.
    assert float(np.nanmean(per_block[low])) < -100.0

    # What the eastern block reports must not depend on the western block's datum.
    assert float(np.nanmean(per_block_far[low])) == pytest.approx(
        float(np.nanmean(per_block[low])), abs=1.0
    )
    # Fitted across the gap it does: someone else's level lands on this reading. These two
    # blocks are 300 m apart and the same size, which is the mild case; at licence scale they
    # are kilometres apart and unequal, and the drift runs to hundreds of nT.
    drift = abs(float(np.nanmean(single_far[low])) - float(np.nanmean(single[low])))
    assert drift > 50.0

    # One block is nothing to partition, so the whole-grid fit stands.
    whole = anomalies._remove_plane(
        field, TRANSFORM, _polygon(559_805.0, 4_944_805.0, 560_395.0, 4_946_195.0)
    )
    assert np.allclose(whole[np.isfinite(whole)], single[np.isfinite(single)], atol=1e-6)


def test_only_magnetic_interpretation_is_drawn_over_a_magnetic_field():
    """A licence-wide delivery brings twenty layers; nineteen of them bury the field."""

    from mining_pipeline.core.interpretation import delivered_vectors

    def layer(name, source_file):
        return delivered_vectors.DeliveredLayer(
            name=name, source_file=source_file, source_layer=name, frame=None
        )

    keep = layer("hesegUul_magnetic_anomaly_final_h", "HesegUul_magnetic_anomaly.gpkg")
    assert delivered_vectors.is_magnetic_interpretation(keep)

    for name, source in (
        ("hesegUul_magnetic_anomaly_removed_rows_h", "HesegUul_magnetic_anomaly.gpkg"),
        ("ip_anomaly_segments", "profile_2_30_integrated_targeting.gpkg"),
        ("historical_geochem_near", "profile_2_30_integrated_targeting.gpkg"),
        ("current_pxrf_near", "profile_2_30_integrated_targeting.gpkg"),
        ("candidate_trenches", "profile_2_30_integrated_targeting.gpkg"),
        ("profile_stations_20m", "profile_2_30_processed.gpkg"),
        ("digitized_vertices", "profile_2_30_processed.gpkg"),
        ("beresite_projected_points", "profile_2_30_historical_section_constraints.gpkg"),
        ("structure_surface_intersections", "profile_2_30_historical_section_constraints.gpkg"),
        ("current_field_geology", "profile_2_30_integrated_targeting.gpkg"),
    ):
        assert not delivered_vectors.is_magnetic_interpretation(layer(name, source)), name


def test_one_anomaly_is_picked_once_not_once_per_shoulder(boundary):
    """A body a few hundred metres across offers several local maxima; it is still one body.

    The maximum filter runs at five cells, so on a 10 m grid a broad anomaly is listed six times
    over, its shoulders ranked as separate finds. That crowds the ranking and stacks six labels
    on one spot until none of them can be read.
    """

    eastings, northings = anomalies.grid_axes(SHAPE, TRANSFORM)
    xx, yy = np.meshgrid(eastings, northings)
    # One broad body, plus a small separate one far enough away to survive on its own.
    residual = 900.0 * np.exp(-((xx - BODY[0]) ** 2 + (yy - BODY[1]) ** 2) / 90_000.0)
    residual += 800.0 * np.exp(-((xx - 559_950.0) ** 2 + (yy - 4_944_950.0) ** 2) / 9_000.0)
    residual += 0.2 * np.sin(xx / 37.0) * np.cos(yy / 53.0)
    dy, dx = np.gradient(residual, SPACING)
    vertical = np.gradient(np.gradient(residual, SPACING, axis=0), SPACING, axis=0) * 5.0
    grids = {
        "residual_tmi": residual,
        "analytic_signal": np.sqrt(dx**2 + dy**2 + vertical**2),
        "tilt_derivative": np.degrees(np.arctan2(vertical, np.hypot(dx, dy) + 1e-9)),
        "first_vertical_derivative": vertical,
    }

    picks = anomalies.pick_anomalies(grids, TRANSFORM, boundary, epsg=EPSG)

    assert len(picks) == 2
    top = picks.sort_values("rank").iloc[0]
    assert abs(top.easting_m - BODY[0]) <= 2 * SPACING
    assert abs(top.northing_m - BODY[1]) <= 2 * SPACING
    # Nothing kept sits inside another pick's half-width.
    xy = list(zip(picks["easting_m"], picks["northing_m"], picks["footprint_m"], strict=True))
    for index, (east, north, _foot) in enumerate(xy):
        for other_east, other_north, other_foot in xy[:index]:
            assert np.hypot(east - other_east, north - other_north) >= other_foot / 2.0
    # The ids run without gaps, so a reader is not hunting for a missing anomaly.
    assert list(picks.sort_values("rank")["anomaly_id"]) == ["AN-001", "AN-002"]


def test_a_decimated_image_still_covers_the_ground_it_is_drawn_over():
    """A big grid is shrunk to fit the page, and the shrunken image must not slide.

    Sampling every nth cell drops the remainder at the far edge; the smaller array is then
    stretched across the full extent, which walks the image against the coverage outlines, the
    picks and the other system's grid on the same sheet. Averaging in blocks tiles the input
    exactly, however ragged the last block.
    """

    # 7 columns in blocks of 3 is the ragged case: 3 + 3 + 1.
    array = np.arange(35, dtype=float).reshape(5, 7)
    reduced = magnetic_atlas._block_mean(array, 3)

    assert reduced.shape == (2, 3)
    # Top-left block is the mean of rows 0-2 and columns 0-2 of the original.
    assert reduced[0, 0] == pytest.approx(array[0:3, 0:3].mean())
    # The last column is the remainder on its own, not dropped.
    assert reduced[0, 2] == pytest.approx(array[0:3, 6].mean())
    assert reduced[1, 2] == pytest.approx(array[3:5, 6].mean())

    # Cells with no data are ignored rather than poisoning their block.
    holed = array.copy()
    holed[0, 0] = np.nan
    assert magnetic_atlas._block_mean(holed, 3)[0, 0] == pytest.approx(
        (array[0:3, 0:3].sum() - array[0, 0]) / 8.0
    )
    # A block with nothing in it stays empty.
    empty = np.full((3, 3), np.nan)
    assert np.isnan(magnetic_atlas._block_mean(empty, 3)[0, 0])
