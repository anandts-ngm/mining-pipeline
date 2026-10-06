from __future__ import annotations

from pathlib import Path

from mining_pipeline.core.datasets.code_identity import (
    CODE_IDENTITY_ALGORITHM,
    scoped_code_digest,
    static_dependency_records,
)
from mining_pipeline.pipeline import _code_identity


def _write_package(parent: Path) -> Path:
    root = parent / "example_pkg"
    phases = root / "phases"
    phases.mkdir(parents=True)
    sources = {
        root / "__init__.py": "VERSION = 'test'\n",
        root / "runner.py": "from example_pkg import shared\n",
        root / "base.py": "from .shared import shared_value\n",
        root / "shared.py": "shared_value = 1\n",
        phases / "__init__.py": "\n",
        phases / "selected.py": "from ..shared import shared_value\nvalue = shared_value\n",
        phases / "unselected.py": "value = 'not used'\n",
    }
    for path, content in sources.items():
        path.write_text(content, encoding="utf-8")
    return root


def _seeds() -> tuple[str, ...]:
    return (
        "example_pkg.runner",
        "example_pkg.base",
        "example_pkg.phases.selected",
    )


def test_static_dependency_records_include_selected_and_shared_code_only(tmp_path: Path) -> None:
    root = _write_package(tmp_path)

    modules = {
        record.module
        for record in static_dependency_records(
            _seeds(), package_name="example_pkg", package_root=root
        )
    }

    assert "example_pkg.phases.selected" in modules
    assert "example_pkg.shared" in modules
    assert "example_pkg.phases.unselected" not in modules
    assert {"example_pkg", "example_pkg.phases"} <= modules


def test_scoped_digest_ignores_unselected_phase_but_tracks_dependency_bytes(
    tmp_path: Path,
) -> None:
    root = _write_package(tmp_path)
    original = scoped_code_digest(_seeds(), package_name="example_pkg", package_root=root)

    (root / "phases" / "unselected.py").write_text("value = 'changed'\n", encoding="utf-8")
    assert scoped_code_digest(_seeds(), package_name="example_pkg", package_root=root) == original

    (root / "shared.py").write_text("shared_value = 2\n", encoding="utf-8")
    assert scoped_code_digest(_seeds(), package_name="example_pkg", package_root=root) != original


def test_scoped_digest_is_order_and_absolute_location_independent(tmp_path: Path) -> None:
    first = _write_package(tmp_path / "first")
    second = _write_package(tmp_path / "second")

    first_digest = scoped_code_digest(
        reversed(_seeds()), package_name="example_pkg", package_root=first
    )
    second_digest = scoped_code_digest(_seeds(), package_name="example_pkg", package_root=second)

    assert first_digest == second_digest


def test_pipeline_code_identity_declares_scoped_algorithm() -> None:
    identity = _code_identity(["00"])

    assert f":{CODE_IDENTITY_ALGORITHM}:" in identity
    assert len(identity.rsplit(":", maxsplit=1)[-1]) == 64


def test_pipeline_dependency_closure_does_not_expand_phase_registry_strings() -> None:
    records = static_dependency_records(
        {
            "mining_pipeline.pipeline",
            "mining_pipeline.phases.base",
            "mining_pipeline.phases.phase00_archive",
        }
    )
    modules = {record.module for record in records}

    assert "mining_pipeline.phases.phase00_archive" in modules
    assert "mining_pipeline.phases.phase01_data_audit" not in modules


def test_numerical_dependencies_exclude_presentation_but_include_solvers():
    for seed in (
        "mining_pipeline.core.magnetics.numerical_inversion",
        "mining_pipeline.core.ip.inversion",
    ):
        modules = {r.module for r in static_dependency_records((seed,))}
        assert not any(".products." in m or m.endswith(".bodies") for m in modules)
        assert seed.rsplit(".", 1)[0] + ".solvers" in modules


def test_magnetic_fit_dependencies_exclude_electrical_mapping():
    modules = {
        record.module
        for record in static_dependency_records(("mining_pipeline.core.magnetics.model_quality",))
    }

    assert "mining_pipeline.core.ip.model_support" not in modules
    assert "mining_pipeline.core.ip.survey" not in modules


def test_body_products_keep_electrical_station_qualification_dependencies():
    modules = {
        record.module
        for record in static_dependency_records(("mining_pipeline.products.magnetic_inversion",))
    }

    assert "mining_pipeline.core.ip.model_support" in modules
    assert "mining_pipeline.core.ip.survey" in modules


def test_named_lazy_export_is_included_only_when_imported(tmp_path):
    root = tmp_path / "example_pkg"
    root.mkdir()
    (root / "__init__.py").write_text("_LAZY_EXPORTS = {'render': 'example_pkg.rendering'}\n")
    (root / "rendering.py").write_text("def render(): return 1\n")
    (root / "numeric.py").write_text("value = 1\n")
    (root / "client.py").write_text("from example_pkg import render\n")
    numerical = {
        r.module
        for r in static_dependency_records(
            ("example_pkg.numeric",), package_name="example_pkg", package_root=root
        )
    }
    client = {
        r.module
        for r in static_dependency_records(
            ("example_pkg.client",), package_name="example_pkg", package_root=root
        )
    }
    assert "example_pkg.rendering" not in numerical
    assert "example_pkg.rendering" in client

    for statement in (
        "import example_pkg; example_pkg.render()",
        "import example_pkg as pkg; pkg.render()",
    ):
        (root / "client.py").write_text(statement)
        client = {
            r.module
            for r in static_dependency_records(
                ("example_pkg.client",), package_name="example_pkg", package_root=root
            )
        }
        assert "example_pkg.rendering" in client
