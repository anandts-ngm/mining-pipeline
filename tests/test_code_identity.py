from __future__ import annotations

import hashlib
import os
import re
from collections import Counter
from pathlib import Path

import pytest

from mining_pipeline.core.datasets.code_identity import (
    CODE_IDENTITY_ALGORITHM,
    CodeIdentityError,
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


def test_dependency_scan_parses_each_source_once(tmp_path: Path, monkeypatch) -> None:
    from mining_pipeline.core.datasets import code_identity

    root = _write_package(tmp_path)
    (root / "__init__.py").write_text(
        "_LAZY_EXPORTS = {'render': 'example_pkg.rendering', 'annotate': 'example_pkg.rendering'}\n"
    )
    (root / "rendering.py").write_text("def render(): return 1\nannotate = render\n")
    (root / "runner.py").write_text(
        "from example_pkg import shared, render, annotate\n"
        "import example_pkg as pkg\npkg.render()\npkg.annotate()\n"
    )
    parsed: Counter[Path] = Counter()
    original_parse = code_identity.ast.parse

    def count_parse(source, filename="<unknown>", *args, **kwargs):
        parsed[Path(filename)] += 1
        return original_parse(source, filename, *args, **kwargs)

    monkeypatch.setattr(code_identity.ast, "parse", count_parse)

    records = static_dependency_records(_seeds(), package_name="example_pkg", package_root=root)

    assert "example_pkg.rendering" in {record.module for record in records}
    assert parsed and all(count == 1 for count in parsed.values()), parsed


def test_dependency_records_preserve_original_bytes_and_encoding(tmp_path: Path) -> None:
    root = _write_package(tmp_path)
    (root / "shared.py").write_bytes(b"# coding: cp1252\nshared_value = 'caf\xe9'\r\n")
    expected = {
        "example_pkg": "__init__.py",
        "example_pkg.base": "base.py",
        "example_pkg.phases": "phases/__init__.py",
        "example_pkg.phases.selected": "phases/selected.py",
        "example_pkg.runner": "runner.py",
        "example_pkg.shared": "shared.py",
    }

    records = static_dependency_records(_seeds(), package_name="example_pkg", package_root=root)

    assert [(record.module, record.path, record.sha256) for record in records] == [
        (
            module,
            f"example_pkg/{relative}",
            hashlib.sha256((root / relative).read_bytes()).hexdigest(),
        )
        for module, relative in sorted(expected.items())
    ]


@pytest.mark.parametrize("kind", ["import", "lazy-export"])
def test_dependency_scan_reloads_changed_source_without_stat_changes(tmp_path: Path, kind) -> None:
    root = _write_package(tmp_path)
    (root / "first.py").write_text("value = 1\n")
    (root / "other.py").write_text("value = 2\n")
    if kind == "import":
        source = root / "runner.py"
        source.write_text("import example_pkg.first\n")
    else:
        source = root / "__init__.py"
        source.write_text("_LAZY_EXPORTS = {'render': 'example_pkg.first'}\n")
        (root / "runner.py").write_text("from example_pkg import render\n")
    seeds = ("example_pkg.runner",)
    before = scoped_code_digest(seeds, package_name="example_pkg", package_root=root)
    before_modules = {
        record.module
        for record in static_dependency_records(
            seeds, package_name="example_pkg", package_root=root
        )
    }
    stat = source.stat()
    source.write_text(source.read_text().replace("example_pkg.first", "example_pkg.other"))
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    after = scoped_code_digest(seeds, package_name="example_pkg", package_root=root)
    after_modules = {
        record.module
        for record in static_dependency_records(
            seeds, package_name="example_pkg", package_root=root
        )
    }

    assert source.stat().st_size == stat.st_size
    assert source.stat().st_mtime_ns == stat.st_mtime_ns
    assert "example_pkg.first" in before_modules and "example_pkg.other" not in before_modules
    assert "example_pkg.other" in after_modules and "example_pkg.first" not in after_modules
    assert before != after


@pytest.mark.parametrize(
    ("content", "error", "message"),
    [
        ("def invalid(\n", CodeIdentityError, "cannot parse Python provenance source"),
        ("_LAZY_EXPORTS = {'render': 1}\n", CodeIdentityError, "invalid lazy export map"),
    ],
)
def test_dependency_scan_preserves_parse_and_export_errors(tmp_path: Path, content, error, message):
    root = _write_package(tmp_path)
    if message.startswith("cannot parse"):
        (root / "runner.py").write_text(content)
    else:
        (root / "__init__.py").write_text(content)
        (root / "runner.py").write_text("from example_pkg import render\n")

    with pytest.raises(error, match=message):
        static_dependency_records(
            ("example_pkg.runner",), package_name="example_pkg", package_root=root
        )


def test_dependency_scan_rejects_resolved_source_outside_package(tmp_path: Path, monkeypatch):
    from mining_pipeline.core.datasets import code_identity

    root = _write_package(tmp_path)
    outside = tmp_path / "outside.py"
    outside.write_text("value = 1\n")
    original_path = code_identity._module_path

    def redirected_path(module, **kwargs):
        return outside if module == "example_pkg.runner" else original_path(module, **kwargs)

    monkeypatch.setattr(code_identity, "_module_path", redirected_path)

    with pytest.raises(CodeIdentityError, match="Python provenance source escapes package root"):
        static_dependency_records(
            ("example_pkg.runner",), package_name="example_pkg", package_root=root
        )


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


def _write_asset_package(parent: Path, owner: str, declaration: str) -> Path:
    root = _write_package(parent)
    (root / "assets").mkdir()
    (root / "assets" / "page.js").write_bytes(b"draw();\n")
    (root / owner).write_text(declaration, encoding="utf-8")
    module = owner.removesuffix(".py").replace("/", ".")
    (root / "runner.py").write_text(f"import example_pkg.{module}\n", encoding="utf-8")
    return root


@pytest.mark.parametrize(
    ("owner", "declared"),
    [("viewer.py", "assets/page.js"), ("phases/viewer.py", "../assets/page.js")],
)
def test_a_declared_asset_is_bound_and_its_bytes_change_the_digest(
    tmp_path: Path, owner: str, declared: str
) -> None:
    root = _write_asset_package(tmp_path, owner, f"PROVENANCE_ASSETS = ({declared!r},)\n")
    importing, unrelated = ("example_pkg.runner",), ("example_pkg.base",)
    owner_module = "example_pkg." + owner.removesuffix(".py").replace("/", ".")

    records = static_dependency_records(importing, package_name="example_pkg", package_root=root)
    asset = next(record for record in records if record.module == f"{owner_module}:{declared}")
    assert asset.path == "example_pkg/assets/page.js"
    assert asset.sha256 == hashlib.sha256(b"draw();\n").hexdigest()

    before = scoped_code_digest(importing, package_name="example_pkg", package_root=root)
    elsewhere = scoped_code_digest(unrelated, package_name="example_pkg", package_root=root)
    (root / "assets" / "page.js").write_bytes(b"draw(); draw();\n")
    assert scoped_code_digest(importing, package_name="example_pkg", package_root=root) != before
    assert scoped_code_digest(unrelated, package_name="example_pkg", package_root=root) == elsewhere


@pytest.mark.parametrize(
    ("declaration", "message"),
    [
        ("PROVENANCE_ASSETS = ('assets/absent.js',)\n", "declared provenance asset is missing"),
        ("PROVENANCE_ASSETS = ('../../outside.js',)\n", "provenance asset escapes package root"),
        ("PROVENANCE_ASSETS = ('/assets/page.js',)\n", "must be relative to its module"),
        (
            "PROVENANCE_ASSETS = ('assets/page.js',)\nPROVENANCE_ASSETS = ()\n",
            "assigned more than once",
        ),
        # A computed or non-tuple declaration is refused, not ignored: ignoring it would leave the
        # files it means to bind out of the identity without a word.
        ("NAMES = ('assets/page.js',)\nPROVENANCE_ASSETS = NAMES\n", "tuple of string literals"),
        (
            "PROVENANCE_ASSETS = tuple('assets/' + n for n in ('page.js',))\n",
            "tuple of string literals",
        ),
        ("PROVENANCE_ASSETS = ['assets/page.js']\n", "tuple of string literals"),
        ("PROVENANCE_ASSETS = ('assets/page.js', 1)\n", "tuple of string literals"),
    ],
)
def test_an_asset_declaration_that_cannot_be_bound_is_refused(
    tmp_path: Path, declaration: str, message: str
) -> None:
    (tmp_path / "outside.js").write_bytes(b"outside();\n")
    root = _write_asset_package(tmp_path / "package", "viewer.py", declaration)

    with pytest.raises(CodeIdentityError, match=message):
        static_dependency_records(
            ("example_pkg.runner",), package_name="example_pkg", package_root=root
        )


@pytest.mark.parametrize(
    "declaration",
    [
        "PROVENANCE_ASSETS += ('assets/page.js',)\n",
        "PROVENANCE_ASSETS = ('assets/page.js',)\nPROVENANCE_ASSETS += ('assets/other.js',)\n",
        "if True:\n    PROVENANCE_ASSETS = ('assets/page.js',)\n",
        "try:\n    PROVENANCE_ASSETS = ('assets/page.js',)\nexcept ImportError:\n    pass\n",
        "PROVENANCE_ASSETS, OTHER = ('assets/page.js',), ()\n",
        "[PROVENANCE_ASSETS] = [('assets/page.js',)]\n",
        "OTHER = PROVENANCE_ASSETS = ('assets/page.js',)\n",
        "PROVENANCE_ASSETS: tuple[str, ...]\n",
        "for PROVENANCE_ASSETS in [('assets/page.js',)]:\n    pass\n",
        "(PROVENANCE_ASSETS := ('assets/page.js',))\n",
        "from example_pkg.base import PROVENANCE_ASSETS\n",
        "def load():\n    global PROVENANCE_ASSETS\n    PROVENANCE_ASSETS = ('assets/page.js',)\n",
    ],
)
def test_a_declaration_other_than_one_plain_top_level_assignment_is_refused(
    tmp_path: Path, declaration: str
) -> None:
    root = _write_asset_package(tmp_path, "viewer.py", declaration)

    with pytest.raises(CodeIdentityError, match="PROVENANCE_ASSETS is bound on line"):
        static_dependency_records(
            ("example_pkg.runner",), package_name="example_pkg", package_root=root
        )


@pytest.mark.parametrize(
    "declaration",
    [
        "PROVENANCE_ASSETS = ('./assets/../assets/page.js',)\n",
        "PROVENANCE_ASSETS: tuple[str, ...] = ('assets/page.js',)\n",
    ],
)
def test_a_declared_asset_is_bound_under_its_normalised_path(
    tmp_path: Path, declaration: str
) -> None:
    root = _write_asset_package(tmp_path, "viewer.py", declaration)

    records = static_dependency_records(
        ("example_pkg.runner",), package_name="example_pkg", package_root=root
    )

    assert [record.module for record in records if ":" in record.module] == [
        "example_pkg.viewer:assets/page.js"
    ]


@pytest.mark.parametrize(
    ("assets", "message"),
    [
        (("assets\\page.js",), "forward slashes"),
        (("assets/page.js", "./assets/page.js"), "names the same file as 'assets/page.js'"),
        (("assets/page.js", "assets/page.js"), "names the same file"),
        (("Assets/page.js",), "spells 'assets' as 'Assets'"),
        (("assets/Page.js",), "spells 'page.js' as 'Page.js'"),
        (("../assets/../../outside.js",), "escapes package root"),
    ],
)
def test_a_declared_asset_path_is_one_file_spelled_as_on_disk(
    tmp_path: Path, assets: tuple[str, ...], message: str
) -> None:
    (tmp_path / "outside.js").write_bytes(b"outside();\n")
    root = _write_asset_package(
        tmp_path / "package", "viewer.py", f"PROVENANCE_ASSETS = {assets!r}\n"
    )

    with pytest.raises(CodeIdentityError, match=re.escape(message)):
        static_dependency_records(
            ("example_pkg.runner",), package_name="example_pkg", package_root=root
        )


def test_pipeline_code_identity_declares_scoped_algorithm() -> None:
    identity = _code_identity()

    assert f":{CODE_IDENTITY_ALGORITHM}:" in identity
    assert len(identity.rsplit(":", maxsplit=1)[-1]) == 64


def test_pipeline_dependency_closure_does_not_expand_operation_registry_strings() -> None:
    """The registry imports an operation's adapter by name, so no adapter enters the runner's
    own code identity; each operation's identity is its own adapter's closure."""

    modules = {record.module for record in static_dependency_records({"mining_pipeline.pipeline"})}

    assert "mining_pipeline.engine.phase_registry" in modules
    assert not any(".workflows.adapters." in module for module in modules)


def test_numerical_dependencies_exclude_presentation_but_include_solvers():
    for seed in (
        "mining_pipeline.core.magnetics.numerical_inversion",
        "mining_pipeline.core.ip.inversion",
    ):
        modules = {r.module for r in static_dependency_records((seed,))}
        assert not any(".products." in m or m.endswith(".bodies") for m in modules)
        assert seed.rsplit(".", 1)[0] + ".solvers" in modules


def test_scientific_cache_identity_is_independent_of_presentation(monkeypatch):
    from mining_pipeline.core.datasets.environment_identity import computation_identity

    def identity_of():
        return computation_identity(
            (
                "mining_pipeline.core.remote_sensing.aster_spectral",
                "mining_pipeline.core.remote_sensing.aster_geology",
            )
        )

    baseline = identity_of()
    ramp = (Path(__file__).parents[1] / "src/mining_pipeline/products/color_ramps.py").resolve()
    read_bytes = Path.read_bytes

    def presentation_comment(path):
        content = read_bytes(path)
        return (
            content + b"\n# Presentation-only cache isolation probe.\n"
            if path.resolve() == ramp
            else content
        )

    monkeypatch.setattr(Path, "read_bytes", presentation_comment)

    assert identity_of() == baseline


@pytest.mark.parametrize(
    "seed",
    ["mining_pipeline.core.ip.inversion", "mining_pipeline.core.radiometrics.inversion_fit"],
)
def test_electrical_and_radiometric_fits_hold_no_magnetics_code(seed):
    # The IP checkpoints are keyed on this closure: a magnetics module in it would make every
    # magnetics-only change discard them and refit each IP line from the start.
    modules = {record.module for record in static_dependency_records((seed,))}

    assert "mining_pipeline.core.inversion_directives" in modules
    assert not [m for m in modules if m.startswith("mining_pipeline.core.magnetics")]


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
