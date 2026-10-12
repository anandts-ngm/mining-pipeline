"""Native trial inputs retain identity through the shared conversion cache."""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

import geopandas
import pytest
from shapely.geometry import box

from mining_pipeline.core.magnetics import acquisition, processing
from mining_pipeline.core.magnetics.contracts import CampaignInputs
from mining_pipeline.engine.workflows import magnetics

gpd: Any = geopandas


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


def _exports(sources, cache, converter):
    exports = acquisition.build_export_cache(
        CampaignInputs(root=cache, survey=tuple(sources)), cache, converter_path=converter
    )
    return tuple(item.csv_10hz for item in exports), tuple(item.parquet_100hz for item in exports)


def test_trial_repeated_native_names_keep_distinct_values(tmp_path, conversion_inputs):
    sources, converter, _calls = conversion_inputs
    ten, hundred = _exports(sources, tmp_path / "cache", converter)
    for exports in (ten, hundred):
        assert len(set(exports)) == 2
        assert [acquisition.read_export(path).mag_nt.iloc[0] for path in exports] == [59100, 59120]


@pytest.mark.parametrize("changed", ["source", "converter"])
def test_trial_cache_depends_on_bytes_not_mtime(tmp_path, conversion_inputs, changed):
    sources, converter, calls = conversion_inputs
    cache = tmp_path / "cache"
    _exports(sources[:1], cache, converter)
    calls.clear()
    _exports(sources[:1], cache, converter)
    assert not calls
    path = sources[0] if changed == "source" else converter
    stat = path.stat()
    path.write_text("59100" if changed == "source" else "200")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    ten, hundred = _exports(sources[:1], cache, converter)
    assert calls
    assert acquisition.read_export(ten[0]).mag_nt.iloc[0] == 59200
    assert acquisition.read_export(hundred[0]).mag_nt.iloc[0] == 59200


@pytest.mark.parametrize("changed", ["source", "converter"])
def test_configured_phases_share_native_conversion_cache(
    tmp_path, monkeypatch, conversion_inputs, changed
):
    sources, converter, calls = conversion_inputs
    boundary = gpd.GeoDataFrame(geometry=[box(400000, 5400000, 600000, 5600000)], crs=32646)
    config = SimpleNamespace(
        project_root=tmp_path / "project",
        runs_root=tmp_path / "runs",
        project=SimpleNamespace(name="Cache test", storage_slug="cache-test"),
        data_prefix="Cache_Test",
        target_epsg=32646,
        phase10_magnetic_root=tmp_path,
        phase11_magnetic_roots=tuple(source.parent for source in sources),
        phase11_magnetic_deliverables_root=None,
        ip_survey=SimpleNamespace(station_options=lambda: {}),
    )
    ctx = SimpleNamespace(config=config, register=[], run_id="cache-test")
    monkeypatch.setattr(processing, "resolve_registered_support", lambda *args: (boundary, None))
    monkeypatch.setattr(
        magnetics.magnetic_maps, "resolve_atlas_context_for_config", lambda *args: None
    )
    exports = []

    class CacheComplete(Exception):
        pass

    def normalize(inputs, output, cache_root, prefix, converter_path, refresh):
        exports[:] = acquisition.build_export_cache(
            inputs, cache_root, converter_path=converter, refresh=refresh
        )
        # Exercise both real configured entrypoints up to the native conversion boundary.
        # Subsequent survey processing does not decide whether cached exports are valid.
        raise CacheComplete

    monkeypatch.setattr(magnetics, "_normalize_campaign", normalize)

    def phase10():
        with pytest.raises(CacheComplete):
            magnetics.run_configured_phase10_trial(ctx, tmp_path / "phase10", boundary)

    def phase11():
        with pytest.raises(CacheComplete):
            magnetics.attach_configured_phase11_campaign(
                ctx, tmp_path / "phase11", boundary, None, SimpleNamespace(outputs=[]), [], [], []
            )

    phase10()
    assert len(calls) == 6
    first_exports = tuple(export.cache_dir for export in exports)
    calls.clear()
    phase11()
    assert not calls
    assert tuple(export.cache_dir for export in exports) == first_exports
    expected_root = config.project_root / "cache" / "magarrow_exports" / tmp_path.name
    assert all(export.cache_dir.is_relative_to(expected_root) for export in exports)

    path = sources[0] if changed == "source" else converter
    stat = path.stat()
    path.write_text("59100" if changed == "source" else "200")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    phase11()
    assert len(calls) == (3 if changed == "source" else 6)
    assert acquisition.read_export(exports[0].csv_10hz).mag_nt.iloc[0] == 59200
    calls.clear()
    phase10()
    assert not calls
