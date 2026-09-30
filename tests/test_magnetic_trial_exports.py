"""Native trial inputs retain identity through the shared conversion cache."""

from __future__ import annotations

import os

import numpy as np
import pytest

from mining_pipeline.core.magnetics import acquisition, processing


@pytest.fixture
def conversion_inputs(tmp_path, monkeypatch):
    calls = []

    def convert(converter, source, output, rate):
        calls.append((source, rate))
        output.parent.mkdir(parents=True, exist_ok=True)
        field = float(source.read_text()) + float(converter.read_text())
        output.write_text(
            "Counter,Date,Time,Latitude,Longitude,Altitude,Mag,MagValid,Track,SpeedOverGround,LocationSource\n"
            + "".join(
                f"{index},2026/08/01,00:00:{index:02d}.000,49.2,113.5,1000,{field},1,0,5,G\n"
                for index in range(12)
            ),
            encoding="utf8",
        )

    monkeypatch.setattr(processing, "_run_converter", convert)
    monkeypatch.setattr(acquisition, "_run_converter", convert)
    converter = tmp_path / "converter.exe"
    converter.write_text("100")
    sources = []
    for day, field in (("day1", "59000"), ("day2", "59020")):
        source = tmp_path / day / "survey.magdata"
        source.parent.mkdir()
        source.write_text(field)
        sources.append(source)
    return tuple(sources), converter, calls


def test_trial_repeated_native_names_keep_distinct_values(tmp_path, conversion_inputs):
    sources, converter, _calls = conversion_inputs
    ten, hundred = processing.export_magarrow_files(
        sources, tmp_path / "cache", converter, reuse=True
    )
    for exports in (ten, hundred):
        assert len(set(exports)) == 2
        assert [acquisition.read_export(path).mag_nt.iloc[0] for path in exports] == [59100, 59120]


@pytest.mark.parametrize("changed", ["source", "converter"])
def test_trial_cache_depends_on_bytes_not_mtime(tmp_path, conversion_inputs, changed):
    sources, converter, calls = conversion_inputs
    cache = tmp_path / "cache"
    processing.export_magarrow_files(sources[:1], cache, converter, reuse=True)
    calls.clear()
    processing.export_magarrow_files(sources[:1], cache, converter, reuse=True)
    assert not calls
    path = sources[0] if changed == "source" else converter
    stat = path.stat()
    path.write_text("59100" if changed == "source" else "200")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    ten, hundred = processing.export_magarrow_files(sources[:1], cache, converter, reuse=True)
    assert calls
    assert acquisition.read_export(ten[0]).mag_nt.iloc[0] == 59200
    assert acquisition.read_export(hundred[0]).mag_nt.iloc[0] == 59200


def test_trial_workflow_keys_frames_by_native_source(tmp_path, conversion_inputs, monkeypatch):
    import geopandas as gpd
    from shapely.geometry import box

    from mining_pipeline.engine.workflows.magnetic_trial import run_magnetic_trial

    sources, converter, _calls = conversion_inputs
    seen = {}

    class CapturedFrames(Exception):
        pass

    def capture(frames, *_args):
        seen.update(frames)
        raise CapturedFrames

    monkeypatch.setattr(processing, "_survey_axis", capture)
    boundary = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
        geometry=[box(0, 0, 1, 1)], crs=32649
    )
    with pytest.raises(CapturedFrames):
        run_magnetic_trial(
            source_root=tmp_path,
            output_dir=tmp_path / "output",
            project_name="Trial",
            data_prefix="Test",
            target_epsg=32649,
            boundary=boundary,
            dem_path=None,
            run_id="trial",
            converter_path=converter,
        )
    assert len(seen) == len(sources)
    np.testing.assert_allclose(sorted(frame.Mag.iloc[0] for frame in seen.values()), [59100, 59120])
