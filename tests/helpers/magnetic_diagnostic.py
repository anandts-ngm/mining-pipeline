"""Shared synthetic fixtures for magnetic diagnostic tests."""

from __future__ import annotations

from datetime import datetime, timedelta

import geopandas as gpd
import pytest
from pyproj import Transformer
from shapely.geometry import box

from mining_pipeline.core.magnetics import acquisition, processing
from mining_pipeline.engine.workflows.magnetics import run_magnetic_trial


@pytest.fixture
def diagnostic_trial(tmp_path, monkeypatch):
    inverse = Transformer.from_crs(32649, 4326, always_xy=True)
    converter = tmp_path / "converter.exe"
    converter.write_text("synthetic converter v1", encoding="utf8")
    sources = []
    for index in range(3):
        source = tmp_path / "sources" / f"day{index}" / "survey.magdata"
        source.parent.mkdir(parents=True)
        source.write_text(str(index), encoding="utf8")
        sources.append(source)

    def convert(_converter, source, output, _rate):
        index = int(source.read_text(encoding="utf8"))
        output.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            "Counter,Date,Time,Latitude,Longitude,Altitude,Mag,MagValid,Track,"
            "SpeedOverGround,LocationSource"
        ]
        for counter in range(41):
            x = 500_000 + 100 * index
            y = 5_500_000 + 10 * counter
            longitude, latitude = inverse.transform(x, y)
            timestamp = datetime(2026, 8, 1, 12 + index) + timedelta(seconds=3 * counter)
            field = 59_000 + 20 * index + counter / 10
            rows.append(
                f"{counter},{timestamp:%Y/%m/%d},{timestamp:%H:%M:%S}.000,"
                f"{latitude:.10f},{longitude:.10f},1000,{field:.1f},1,0,5,G"
            )
        output.write_text("\n".join(rows) + "\n", encoding="utf8")

    monkeypatch.setattr(processing, "_run_converter", convert)
    monkeypatch.setattr(acquisition, "_run_converter", convert)
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(499_900, 5_499_900, 500_300, 5_500_500)], crs=32649
    )
    result = run_magnetic_trial(
        source_root=tmp_path / "sources",
        output_dir=tmp_path / "output",
        project_name="Diagnostic synthetic survey",
        data_prefix="Diagnostic",
        target_epsg=32649,
        boundary=boundary,
        dem_path=None,
        run_id="synthetic-diagnostic",
        converter_path=converter,
        settings=processing.MagneticTrialSettings(
            target_epsg=32649,
            grid_spacing_m=25,
            block_reduce_m=25,
            line_min_duration_s=60,
            line_min_length_m=200,
        ),
    )
    return result, tuple(sources), boundary
