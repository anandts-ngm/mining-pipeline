"""Deterministic provenance for the code used by a phase selection: the Python modules it
imports and the files those modules declare they load at run time."""

from __future__ import annotations

import ast
import heapq
import os
import posixpath
import tokenize
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from mining_pipeline.core.datasets.fingerprints import sha256_bytes, sha256_json

CODE_IDENTITY_ALGORITHM = "python-static-import-closure-v3-assets"

#: A module-level tuple of string literals naming the files, other than Python, that a module
#: loads at run time (scripts it inlines, templates), relative to the module's own folder. The
#: scan reads it from the source without importing the module, so it must be literal.
ASSETS_DECLARATION = "PROVENANCE_ASSETS"


class CodeIdentityError(RuntimeError):
    """The internal Python dependency closure could not be determined safely."""


@dataclass(frozen=True, slots=True)
class SourceRecord:
    """One file bound into a scoped code identity: a Python module, or an asset a module
    declares, whose ``module`` is ``<owner module>:<declared path>``."""

    module: str
    path: str
    sha256: str

    def as_dict(self) -> dict[str, str]:
        return {"module": self.module, "path": self.path, "sha256": self.sha256}


def asset_path(owner: Path, asset: str) -> Path:
    """The file ``asset``, declared in ``PROVENANCE_ASSETS`` of the module at ``owner``."""

    if PurePosixPath(asset).is_absolute() or Path(asset).is_absolute():
        raise CodeIdentityError(f"provenance asset must be relative to its module: {asset}")
    return Path(os.path.normpath(owner.parent / asset))


def _module_path(module: str, *, package_name: str, package_root: Path) -> Path | None:
    if module == package_name:
        candidate = package_root / "__init__.py"
        return candidate if candidate.is_file() else None
    prefix = f"{package_name}."
    if not module.startswith(prefix):
        return None
    relative = module.removeprefix(prefix).split(".")
    source = package_root.joinpath(*relative).with_suffix(".py")
    if source.is_file():
        return source
    package = package_root.joinpath(*relative, "__init__.py")
    return package if package.is_file() else None


def _module_package(module: str, source: Path) -> str:
    return module if source.name == "__init__.py" else module.rpartition(".")[0]


def _absolute_import(module: str, source: Path, imported: ast.ImportFrom) -> str:
    if imported.level == 0:
        return imported.module or ""
    package = _module_package(module, source)
    parts = package.split(".") if package else []
    levels_up = imported.level - 1
    if levels_up >= len(parts):
        return ""
    base = parts[: len(parts) - levels_up]
    if imported.module:
        base.extend(imported.module.split("."))
    return ".".join(base)


def _literal_dynamic_imports(tree: ast.AST, package_name: str) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        function = node.func
        is_import = (
            isinstance(function, ast.Name) and function.id in {"__import__", "import_module"}
        ) or (isinstance(function, ast.Attribute) and function.attr == "import_module")
        first = node.args[0]
        if (
            is_import
            and isinstance(first, ast.Constant)
            and isinstance(first.value, str)
            and (first.value == package_name or first.value.startswith(f"{package_name}."))
        ):
            modules.add(first.value)
    return modules


def _source_tree(source: Path, trees: dict[Path, ast.Module]) -> ast.Module:
    key = source.resolve()
    if key not in trees:
        with tokenize.open(source) as stream:
            trees[key] = ast.parse(stream.read(), filename=str(source))
    return trees[key]


def _internal_imports(
    module: str,
    source: Path,
    *,
    package_name: str,
    package_root: Path,
    trees: dict[Path, ast.Module],
) -> set[str]:
    try:
        tree = _source_tree(source, trees)
    except (OSError, SyntaxError, UnicodeError) as exc:
        raise CodeIdentityError(f"cannot parse Python provenance source {source}: {exc}") from exc

    modules = _literal_dynamic_imports(tree, package_name)
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                aliases[alias.asname or alias.name.split(".")[0]] = (
                    alias.name if alias.asname else alias.name.split(".")[0]
                )
            modules.update(
                alias.name
                for alias in node.names
                if alias.name == package_name or alias.name.startswith(f"{package_name}.")
            )
            continue
        if not isinstance(node, ast.ImportFrom):
            continue
        base = _absolute_import(module, source, node)
        if base == package_name or base.startswith(f"{package_name}."):
            modules.add(base)
            for alias in node.names:
                source_path = _module_path(
                    base, package_name=package_name, package_root=package_root
                )
                exports = _lazy_exports(source_path, trees) if source_path else {}
                if alias.name == "*":
                    modules.update(exports.values())
                    continue
                if alias.name in exports:
                    modules.add(exports[alias.name])
                child = f"{base}.{alias.name}"
                if _module_path(child, package_name=package_name, package_root=package_root):
                    modules.add(child)
                    aliases[alias.asname or alias.name] = child
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        parts = []
        value = node
        while isinstance(value, ast.Attribute):
            parts.append(value.attr)
            value = value.value
        if isinstance(value, ast.Name) and value.id in aliases:
            qualified = ".".join((aliases[value.id], *reversed(parts)))
            base, _, name = qualified.rpartition(".")
            source_path = _module_path(base, package_name=package_name, package_root=package_root)
            if source_path and name in (exports := _lazy_exports(source_path, trees)):
                modules.add(exports[name])
    return modules


def _lazy_exports(source: Path, trees: dict[Path, ast.Module]) -> dict[str, str]:
    tree = _source_tree(source, trees)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "_LAZY_EXPORTS" for target in node.targets
        ):
            values = ast.literal_eval(node.value)
            if not isinstance(values, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in values.items()
            ):
                raise CodeIdentityError(f"invalid lazy export map in {source}")
            return values
    return {}


def _declared_assets(
    source: Path, root: Path, trees: dict[Path, ast.Module]
) -> tuple[tuple[str, Path], ...]:
    """Each asset ``source`` declares: its declared path, normalised, and its file."""

    declarations = [
        node
        for node in _source_tree(source, trees).body
        if (isinstance(node, ast.Assign) and any(_names_assets(t) for t in node.targets))
        or (isinstance(node, ast.AnnAssign) and _names_assets(node.target))
    ]
    if not declarations:
        return ()
    if len(declarations) > 1:
        raise CodeIdentityError(f"{ASSETS_DECLARATION} is assigned more than once in {source}")
    value = declarations[0].value
    # A computed value would need the module imported to read; refusing it keeps a declaration
    # from silently binding nothing.
    try:
        assets = ast.literal_eval(value) if value is not None else None
    except (ValueError, TypeError, SyntaxError) as exc:
        raise CodeIdentityError(
            f"{ASSETS_DECLARATION} in {source} must be a tuple of string literals"
        ) from exc
    names = [item for item in assets if isinstance(item, str)] if isinstance(assets, tuple) else []
    if not isinstance(assets, tuple) or len(names) != len(assets):
        raise CodeIdentityError(
            f"{ASSETS_DECLARATION} in {source} must be a tuple of string literals"
        )
    paths = []
    for asset in sorted(set(names)):
        path = asset_path(source, asset)
        try:
            path.resolve().relative_to(root)
        except ValueError as exc:
            raise CodeIdentityError(f"provenance asset escapes package root: {asset}") from exc
        if not path.is_file():
            raise CodeIdentityError(f"declared provenance asset is missing: {asset} ({source})")
        paths.append((posixpath.normpath(asset), path))
    return tuple(paths)


def _names_assets(target: ast.expr) -> bool:
    return isinstance(target, ast.Name) and target.id == ASSETS_DECLARATION


def _package_ancestors(module: str, package_name: str) -> tuple[str, ...]:
    parts = module.split(".")
    return (
        tuple(".".join(parts[:index]) for index in range(1, len(parts)))
        if (parts and parts[0] == package_name)
        else ()
    )


def static_dependency_records(
    seed_modules: Iterable[str],
    *,
    package_name: str = "mining_pipeline",
    package_root: Path | None = None,
) -> tuple[SourceRecord, ...]:
    """Resolve and hash the internal static import closure of ``seed_modules``, with the
    assets each module in it declares in ``PROVENANCE_ASSETS``.

    Parent package initializers are included because Python executes them while importing a
    submodule. External dependencies are intentionally represented by the separate execution-
    environment identity rather than by this source closure.
    """

    root = (package_root or Path(__file__).resolve().parents[2]).resolve()
    seeds = tuple(sorted(set(seed_modules)))
    if not seeds:
        raise CodeIdentityError("at least one Python provenance seed module is required")
    outside = [
        module
        for module in seeds
        if module != package_name and not module.startswith(f"{package_name}.")
    ]
    if outside:
        raise CodeIdentityError(f"provenance seed is outside {package_name}: {outside[0]}")

    queue: list[str] = list(seeds)
    heapq.heapify(queue)
    queued = set(seeds)
    visited: dict[str, Path] = {}
    assets: dict[str, tuple[tuple[str, Path], ...]] = {}
    # The same module can supply imports and lazy exports many times. Reuse its parse only
    # within this scan so edits between calls still change the dependency closure and digest.
    trees: dict[Path, ast.Module] = {}
    while queue:
        module = heapq.heappop(queue)
        source = _module_path(module, package_name=package_name, package_root=root)
        if source is None:
            if module in seeds:
                raise CodeIdentityError(f"Python provenance seed module does not exist: {module}")
            continue
        source = source.resolve()
        try:
            source.relative_to(root)
        except ValueError as exc:
            raise CodeIdentityError(
                f"Python provenance source escapes package root: {source}"
            ) from exc
        visited[module] = source

        discovered = _internal_imports(
            module,
            source,
            package_name=package_name,
            package_root=root,
            trees=trees,
        )
        assets[module] = _declared_assets(source, root, trees)
        discovered.update(_package_ancestors(module, package_name))
        for dependency in sorted(discovered):
            if dependency in queued:
                continue
            if _module_path(dependency, package_name=package_name, package_root=root) is None:
                continue
            queued.add(dependency)
            heapq.heappush(queue, dependency)

    records: list[SourceRecord] = []
    for module, source in sorted(visited.items()):
        payload = source.read_bytes()
        records.append(
            SourceRecord(
                module=module,
                path=(Path(package_name) / source.relative_to(root)).as_posix(),
                sha256=sha256_bytes(payload),
            )
        )
        for declared, asset in assets[module]:
            records.append(
                SourceRecord(
                    module=f"{module}:{declared}",
                    path=(Path(package_name) / asset.resolve().relative_to(root)).as_posix(),
                    sha256=sha256_bytes(asset.read_bytes()),
                )
            )
    return tuple(records)


def scoped_code_digest(
    seed_modules: Iterable[str],
    *,
    package_name: str = "mining_pipeline",
    package_root: Path | None = None,
) -> str:
    """Return a stable digest of an internal static Python dependency closure."""

    seeds = tuple(sorted(set(seed_modules)))
    records = static_dependency_records(
        seeds,
        package_name=package_name,
        package_root=package_root,
    )
    payload = {
        "algorithm": CODE_IDENTITY_ALGORITHM,
        "package": package_name,
        "seeds": seeds,
        "sources": [record.as_dict() for record in records],
    }
    return sha256_json(payload)
