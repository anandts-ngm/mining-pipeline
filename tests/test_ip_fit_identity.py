"""A checkpointed DC/IP fit is keyed by what it reads, and by nothing else (PER-01).

A setting, column or attribute no fit reads must not make a fit be computed again; anything a fit
reads must key it apart, since reusing a fit made of other inputs is the worse failure.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import fields, replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mining_pipeline.core.ip import checkpoints, inversion
from mining_pipeline.core.ip.checkpoints import fingerprint
from mining_pipeline.core.ip.contracts import (
    UNFITTED_SETTINGS,
    InversionSettings,
    Settings3D,
)
from mining_pipeline.core.ip.quality import (
    DC_FIT_COLUMNS,
    IP_FIT_COLUMNS,
    _ip_standard_deviation,
    dc_standard_deviation,
)
from tests.helpers.ip import toy_problem as _toy_fixture

toy_problem = _toy_fixture


def _unfitted_variant(
    settings, directory: Path, *, posterior_sd: bool = True, ensemble_workers: int = 2
):
    """``settings`` with every setting no fit reads given another valid value (the posterior's
    switch and the ensemble's workers as asked)."""

    return replace(
        settings,
        chargeable_min_mv_v=3.0,
        chargeable_min_by_definition_mv_v={"a receiver's window": 5.0},
        weakly_chargeable_fraction=0.3,
        resistivity_split_ohm_m=250.0,
        strip_depths_m=(30.0, 60.0),
        body_levels=(80.0,),
        body_min_sensitivity_percentile=10.0,
        slice_depths_m=(40.0,),
        line_workers=3,
        ensemble_workers=ensemble_workers,
        sensitivity_directory=directory,
        sensitivity_ensemble=True,
        doi=False,
        doi_method="both",
        doi_threshold=0.3,
        doi_sensitivity_mode="percentile",
        doi_sensitivity_cutoff=40.0,
        sparse_ip=True,
        posterior_sd=posterior_sd,
        posterior_max_rank=7,
        posterior_period_cells=3,
        posterior_check_cells=2,
    )


def test_every_setting_either_keys_the_fits_or_is_one_no_fit_reads(tmp_path):
    names = [item.name for item in fields(Settings3D)]
    assert set(names) >= UNFITTED_SETTINGS, sorted(UNFITTED_SETTINGS - set(names))
    base = Settings3D()
    changed = _unfitted_variant(base, tmp_path)
    assert {name for name in names if getattr(changed, name) != getattr(base, name)} == set(
        UNFITTED_SETTINGS
    )
    arrays = [np.arange(3.0)]
    assert fingerprint(changed, arrays) == fingerprint(base, arrays)
    # Every other setting is read by a fit or by what builds its inputs, and keys it.
    fitted = {
        "uncertainty_scale": 1.5,
        "cell_fraction": 0.4,
        "dc_relative_error": 0.04,
        "dc_noise_floor_fraction": 0.03,
        "ip_relative_error": 0.04,
        "ip_noise_floor_mv_v": 0.3,
        "repeat_uncertainty": True,
        "max_iterations": 7,
        "max_cg_iterations": 9,
        "sparse_norms": (0.0, 2.0, 2.0, 2.0),
        "data_loss": "huber",
        "linear_solver": "scipy",
        "huber_threshold": 2.0,
        "maximum_nrms": 1.1,
        "eta_upper": 0.4,
        "conductivity_min": 1e-4,
        "conductivity_max": 5.0,
        "regularization_alpha_s": 0.02,
        "regularization_length_cells": 2.0,
        "regularization_lengths": (1.0, 2.0, 1.0),
        "doi_reference_factor": 3.0,
        "doi_ip_reference_factor": 1.2,
        "sensitivity_mode": "bounded",
        "sensitivity_batch_rows": 8,
    }
    for name, value in fitted.items():
        assert name not in UNFITTED_SETTINGS
        assert fingerprint(replace(base, **{name: value}), arrays) != fingerprint(base, arrays), (
            name
        )


def _stages(folder: Path) -> dict[str, dict[str, str]]:
    """Every checkpoint under ``folder``: by key, each stage's arrays and record digested."""

    found: dict[str, dict[str, str]] = {}
    for path in sorted(folder.rglob("*.npz")):
        with np.load(path, allow_pickle=False) as saved:
            digest = hashlib.sha256()
            for name in ("model", "predicted", "sensitivity", "record"):
                value = np.ascontiguousarray(saved[name])
                digest.update(name.encode() + str((value.dtype.str, value.shape)).encode())
                digest.update(value.tobytes())
        found.setdefault(path.parent.name, {})[path.stem] = digest.hexdigest()
    return found


def _base_fits(folder: Path) -> tuple[str, dict[str, str]]:
    """The base fits' key and stages: the key holding the reference-pair fits."""

    (found,) = [
        (key, stages)
        for key, stages in _stages(folder).items()
        if any(stage.startswith("dc_reference") for stage in stages)
    ]
    return found


def test_settings_no_fit_reads_change_no_fit_and_reuse_every_fit_made(
    toy_problem, tmp_path, caplog
):
    mesh, active, survey, ip_survey, frame, settings = toy_problem
    (tmp_path / "rows").mkdir()
    # The posterior is a stage checkpointed beside the fits under its own settings
    # (``checkpoints.cached_spread``), and a 3-D fit keeps its ensemble's workers in its key
    # (the test below); both are left as they were here.
    changed = _unfitted_variant(
        settings,
        tmp_path / "rows",
        posterior_sd=False,
        ensemble_workers=settings.ensemble_workers,
    )

    def solve(chosen, folder):
        return inversion.solve_models(
            mesh, active, survey, ip_survey, frame, frame, chosen, 100.0, checkpoint_dir=folder
        )

    solve(settings, tmp_path / "base")
    solve(changed, tmp_path / "changed")
    key, base = _base_fits(tmp_path / "base")
    changed_key, changed_fits = _base_fits(tmp_path / "changed")
    # Each fit both made, computed afresh, is the same bit for bit and kept under one key; the
    # changed run adds only the stage it newly asks for.
    assert changed_key == key
    assert set(changed_fits) - set(base) == {"ip_sparse"}
    assert {stage: changed_fits[stage] for stage in base} == base

    # Resumed with the changed settings, the run loads every fit it made and computes only the
    # stages it newly asks for: the sparse fit beside them and the ensemble's members, each
    # under a key of its own, as a fresh run makes them.
    made = {path: path.stat().st_mtime_ns for path in (tmp_path / "base" / key).glob("*.npz")}
    caplog.set_level(logging.INFO, logger=checkpoints.__name__)
    caplog.clear()
    resumed = solve(changed, tmp_path / "base")
    messages = [record.getMessage() for record in caplog.records]
    loaded = {m.split()[2].rstrip(":") for m in messages if "loaded completed" in m}
    assert loaded == set(base)
    kept = {path: path.stat().st_mtime_ns for path in (tmp_path / "base" / key).glob("*.npz")}
    assert {path: kept[path] for path in made} == made
    assert {path.stem for path in set(kept) - set(made)} == {"ip_sparse"}
    assert _stages(tmp_path / "base") == _stages(tmp_path / "changed")
    assert resumed.ensemble_metadata is not None and resumed.sparse_ip is not None


def _key(toy_problem, monkeypatch, **changes) -> str:
    """The key the base DC fit of the toy problem is checkpointed under, with ``changes`` to its
    inputs, found without fitting anything."""

    mesh, active, survey, ip_survey, frame, settings = toy_problem
    inputs = {
        "mesh": mesh,
        "active": active,
        "survey": survey,
        "ip_survey": ip_survey,
        "frame": frame,
        "ip_frame": frame,
        "settings": settings,
        "background_rho": 100.0,
        **changes,
    }

    class Keyed(Exception):
        pass

    def keep(directory, key, stage, compute, **_kwargs):
        raise Keyed(key)

    monkeypatch.setattr(checkpoints, "cached_fit", keep)
    with pytest.raises(Keyed) as found:
        inversion.solve_models(*inputs.values(), checkpoint_dir=Path("unused"))
    return str(found.value)


def _moved(survey, *, dc: bool):
    """A copy of ``survey`` whose first receiver stands a metre further east; an IP survey of
    the same electrodes where ``dc`` is false."""

    from simpeg.electromagnetics.static import resistivity

    from mining_pipeline.core.ip.geometry import ip_survey_from

    sources = []
    for number, source in enumerate(survey.source_list):
        receivers = []
        for receiver in source.receiver_list:
            locations = np.array(receiver.locations, dtype=float)
            if number == 0 and not receivers:
                locations[0, 0] += 1.0
            receivers.append(resistivity.receivers.Pole(locations))
        sources.append(resistivity.sources.Pole(receivers, np.asarray(source.location)))
    moved = resistivity.Survey(sources)
    return moved if dc else ip_survey_from(moved)


def test_a_column_or_attribute_no_fit_reads_keys_no_fit(toy_problem, monkeypatch):
    frame = toy_problem[4]
    key = _key(toy_problem, monkeypatch)
    noted = frame.assign(note="a field note", temperature_c=21.5, source_file="elsewhere.bin")
    noted.attrs["scientific_contract_fingerprint"] = "another provenance record"
    noted.attrs["normalized_dataset"] = "C:/elsewhere"
    assert _key(toy_problem, monkeypatch, frame=noted, ip_frame=noted) == key
    # Which labels the rows carry is no reading either; their order is.
    relabelled = frame.set_axis(range(10, 10 + len(frame)))
    assert _key(toy_problem, monkeypatch, frame=relabelled, ip_frame=relabelled) == key


@pytest.mark.parametrize(
    "change",
    [
        "dc_electrode",
        "ip_electrode",
        "resistance",
        "chargeability",
        "resistance_error",
        "chargeability_error",
        "starting_model",
        "mesh",
        "noise_model",
        "bound",
        "kernel",
        "solver",
    ],
)
def test_any_input_a_fit_reads_keys_it_apart(toy_problem, monkeypatch, change):
    mesh, active, survey, ip_survey, frame, settings = toy_problem
    changes = {
        "dc_electrode": {"survey": _moved(survey, dc=True)},
        "ip_electrode": {"ip_survey": _moved(survey, dc=False)},
        "resistance": {"frame": frame.assign(r_ohm=frame["r_ohm"] * (1 + 1e-12))},
        "chargeability": {"ip_frame": frame.assign(m_mv_v=frame["m_mv_v"] + 1e-9)},
        "resistance_error": {"frame": frame.assign(r_std_ohm=0.01)},
        "chargeability_error": {"ip_frame": frame.assign(q=0.5, q_unit="mV/V")},
        "starting_model": {"background_rho": 101.0},
        "mesh": {"active": np.r_[False, active[1:]]},
        "noise_model": {"settings": replace(settings, ip_noise_floor_mv_v=0.3)},
        "bound": {"settings": replace(settings, eta_upper=0.4)},
        "kernel": {"settings": replace(settings, sensitivity_mode="bounded")},
        "solver": {"settings": replace(settings, linear_solver="auto")},
    }[change]
    assert _key(toy_problem, monkeypatch, **changes) != _key(toy_problem, monkeypatch)


def test_a_chargeability_fit_on_a_given_conductivity_is_keyed_by_it_and_its_survey(
    toy_problem, monkeypatch
):
    mesh, active, survey, ip_survey, frame, settings = toy_problem
    models = inversion.solve_models(mesh, active, survey, ip_survey, frame, frame, settings, 100.0)

    class Keyed(Exception):
        pass

    def keep(directory, key, stage, compute, **_kwargs):
        raise Keyed(key)

    monkeypatch.setattr(checkpoints, "cached_fit", keep)

    def key(fitted=models, chosen_survey=ip_survey, readings=frame) -> str:
        with pytest.raises(Keyed) as found:
            inversion.solve_chargeability(
                mesh, active, fitted, chosen_survey, readings, settings, checkpoint_dir="unused"
            )
        return str(found.value)

    base = key()
    noted = frame.assign(note="a field note")
    noted.attrs["scientific_contract_fingerprint"] = "another provenance record"
    assert key(readings=noted) == base
    other_dc = replace(models, dc=replace(models.dc, model=models.dc.model + 1e-12))
    assert key(fitted=other_dc) != base
    assert key(chosen_survey=_moved(survey, dc=False)) != base
    assert key(readings=frame.assign(m_mv_v=frame["m_mv_v"] * 2)) != base


def test_a_3d_fit_keeps_its_ensembles_workers_in_its_key(toy_problem, monkeypatch):
    # Whether a member solved on one thread equals one solved on the whole pool has been shown
    # only for 2.5-D lines solved by SuperLU (``tests/test_ip_ensemble.py``).
    settings = toy_problem[5]
    assert _key(toy_problem, monkeypatch, settings=replace(settings, ensemble_workers=3)) != _key(
        toy_problem, monkeypatch
    )


def test_where_bounded_sensitivities_are_kept_changes_no_fit(toy_problem, tmp_path):
    mesh, active, survey, ip_survey, frame, settings = toy_problem
    bounded = replace(settings, sensitivity_mode="bounded", sensitivity_batch_rows=3)
    (tmp_path / "rows").mkdir()
    for name, chosen in (
        ("temporary", bounded),
        ("chosen", replace(bounded, sensitivity_directory=tmp_path / "rows")),
    ):
        inversion.solve_models(
            mesh,
            active,
            survey,
            ip_survey,
            frame,
            frame,
            chosen,
            100.0,
            checkpoint_dir=tmp_path / name,
        )
    assert _stages(tmp_path / "temporary") == _stages(tmp_path / "chosen")


class _Reads:
    """A reading table that records every column asked for or looked for."""

    def __init__(self, frame: pd.DataFrame):
        self.frame, self.names = frame, set()

    def __contains__(self, name) -> bool:
        self.names.add(name)
        return name in self.frame

    def __getitem__(self, name):
        self.names.add(name)
        return self.frame[name]

    def __len__(self) -> int:
        return len(self.frame)


def test_the_error_models_read_only_the_columns_a_fit_is_handed():
    from mining_pipeline.core.ip.quality import IP_NOISE_FLOOR, REPEAT_SPREAD_DC, REPEAT_SPREAD_IP

    frame = pd.DataFrame(
        {
            "line_id": ["L1", "L1", "L2"],
            "r_ohm": [1.0, 2.0, 3.0],
            REPEAT_SPREAD_DC: [0.1, np.nan, 0.2],
            "r_std_ohm": [np.nan, 0.05, 0.0],
            "m_mv_v": [5.0, 6.0, 7.0],
            IP_NOISE_FLOOR: [0.1, 0.2, np.nan],
            "q": [0.3, 0.2, 0.1],
            "q_unit": ["mV/V", "mV/V", "unknown"],
            "stacks": [4.0, np.nan, 2.0],
            REPEAT_SPREAD_IP: [0.4, np.nan, 0.1],
            "ip_error_factor": [1.0, 3.0, 1.0],
            "note": ["a", "b", "c"],
        }
    )
    settings = InversionSettings()
    dc = _Reads(frame)
    dc_standard_deviation(dc, settings)
    assert dc.names <= set(DC_FIT_COLUMNS), sorted(dc.names - set(DC_FIT_COLUMNS))
    ip = _Reads(frame)
    _ip_standard_deviation(ip, frame["m_mv_v"].to_numpy() / 1000, settings)
    assert ip.names <= set(IP_FIT_COLUMNS), sorted(ip.names - set(IP_FIT_COLUMNS))
    # Handed only those columns, without the rows' labels (QC leaves gaps in them), the error
    # models give what they give of the whole table.
    frame.index = [3, 7, 20]
    frame.attrs["normalized_dataset"] = "C:/elsewhere"
    eta = frame["m_mv_v"].to_numpy() / 1000
    dc_handed, ip_handed = (
        inversion.fitted_readings(frame, columns) for columns in (DC_FIT_COLUMNS, IP_FIT_COLUMNS)
    )
    for handed in (dc_handed, ip_handed):
        assert list(handed.index) == [0, 1, 2] and json.dumps(handed.attrs) == "{}"
    np.testing.assert_array_equal(
        dc_standard_deviation(dc_handed, settings)[0], dc_standard_deviation(frame, settings)[0]
    )
    np.testing.assert_array_equal(
        _ip_standard_deviation(ip_handed, eta, settings),
        _ip_standard_deviation(frame, eta, settings),
    )
