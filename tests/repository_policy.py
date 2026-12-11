"""Reusable tracked-artifact and secret policy for repository and CI checks."""

from __future__ import annotations

import codecs
import hashlib
import json
import re
import subprocess
import zipfile
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path, PurePosixPath
from types import MappingProxyType

FORBIDDEN_DIRECTORIES = frozenset(
    {
        ".agents",
        ".aws",
        ".azure",
        ".claude",
        ".codex",
        ".codex-local",
        ".gnupg",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".ssh",
        ".venv",
        "__pycache__",
        "artifacts",
        "build",
        "cache",
        "caches",
        "control",
        "credentials",
        "data",
        "dist",
        "evidence-authority",
        "job_stores",
        "log",
        "logs",
        "node_modules",
        "outputs",
        "results",
        "private",
        "private_evaluations",
        "qgis_profiles",
        "qgis_runtime",
        "rendered_tiles",
        "response_stores",
        "raw",
        "runs",
        "runtime",
        "secrets",
    }
)

FORBIDDEN_SUFFIXES = frozenset(
    {
        ".accdb",
        ".aux.xml",
        ".asc",
        ".avif",
        ".bmp",
        ".bpw",
        ".cer",
        ".cpg",
        ".crt",
        ".db",
        ".dbf",
        ".der",
        ".doc",
        ".docm",
        ".docx",
        ".dng",
        ".duckdb",
        ".ecw",
        ".e57",
        ".eph",
        ".exr",
        ".feather",
        ".fgb",
        ".gfw",
        ".gif",
        ".gpkg",
        ".geojson",
        ".gml",
        ".grd",
        ".h5",
        ".hdr",
        ".hdf",
        ".hdf5",
        ".heic",
        ".img",
        ".j2k",
        ".jgw",
        ".jfif",
        ".jks",
        ".jpe",
        ".jp2",
        ".jpeg",
        ".jpg",
        ".kdbx",
        ".keystore",
        ".key",
        ".kml",
        ".kmz",
        ".las",
        ".laz",
        ".mdb",
        ".mif",
        ".mid",
        ".nc",
        ".nitf",
        ".ntf",
        ".ods",
        ".odt",
        ".ovr",
        ".p12",
        ".p8",
        ".parquet",
        ".pcd",
        ".pdf",
        ".pem",
        ".pfx",
        ".pgp",
        ".pgw",
        ".pkcs8",
        ".ply",
        ".png",
        ".ppk",
        ".ppt",
        ".pptm",
        ".pptx",
        ".prj",
        ".psd",
        ".pts",
        ".ptx",
        ".qgs",
        ".qgz",
        ".qlr",
        ".qml",
        ".rpc",
        ".raw",
        ".rrd",
        ".sbn",
        ".sbx",
        ".shp",
        ".shp.xml",
        ".shx",
        ".sid",
        ".sqlite",
        ".sqlite3",
        ".tfw",
        ".tif",
        ".tiff",
        ".tab",
        ".vrt",
        ".wld",
        ".webp",
        ".xls",
        ".xlsm",
        ".xlsx",
        ".xyz",
    }
)

# A file of a forbidden kind is tracked only when it is named here with the SHA-256 of its exact
# bytes, so an exception never reaches a folder, a suffix or a changed copy: the README's icon (the
# mining-engine GitLab project's avatar).
APPROVED_EXACT_FILES: Mapping[PurePosixPath, str] = MappingProxyType(
    {
        PurePosixPath(
            "docs/images/mining-engine-logo.png"
        ): "8c8247e7071adfe3fb78de836b2489bd6e0c6bb0b50c607c155fa07d6dcf46c9",
    }
)

SECRET_PATTERNS: Mapping[str, re.Pattern[str]] = MappingProxyType(
    {
        "OpenAI-style API key": re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}\b"),
        "GitHub token": re.compile(
            r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b"
        ),
        "Anthropic token": re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b"),
        "GitLab token": re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"),
        "Hugging Face token": re.compile(r"\bhf_[A-Za-z0-9]{20,}\b"),
        "Slack token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b"),
        "Google API key": re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
        "AWS access key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
        "private key": re.compile(
            r"-----BEGIN\s+(?:(?:RSA|EC|DSA|OPENSSH|ENCRYPTED)\s+)?PRIVATE KEY-----"
        ),
        "PGP private key": re.compile(r"-----BEGIN PGP " r"PRIVATE KEY BLOCK-----"),
        "PuTTY private key": re.compile(r"(?m)^PuTTY-User-Key-File-[0-9]+:"),
        "suspicious secret assignment": re.compile(
            r"(?im)(?:^|[\s;,{])"
            r"(?:export\s+|\$env\s*:\s*)?"
            r"[\"']?(?:[A-Za-z0-9_.-]+[.:])?"
            r"(?:OPENAI_API_KEY|AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY|CLIENT_SECRET|"
            r"API[_-]?KEY|ACCESS[_-]?TOKEN|AUTH[_-]?TOKEN|BEARER[_-]?TOKEN|"
            r"REFRESH[_-]?TOKEN|TOKEN|PASSWORD|PASSWD|SECRET(?:[_-]?KEY)?)"
            r"[\"']?\s*[:=]\s*"
            r"(?:"
            r"\"(?!placeholder\"|example\"|dummy\"|redacted\"|change[_-]?me\")"
            r"[^\"\r\n]{8,}\"|"
            r"'(?!placeholder'|example'|dummy'|redacted'|change[_-]?me')"
            r"[^'\r\n]{8,}'|"
            r"(?!placeholder\b|example\b|dummy\b|redacted\b|change[_-]?me\b|"
            r"re\.compile\b|os\.environ\.get\b|os\.getenv\b)"
            r"[^\s,;#}{]{8,}"
            r")"
        ),
    }
)

_SCAN_CHUNK_BYTES = 64 * 1024
_PATTERN_OVERLAP = 16 * 1024


def tracked_files(repository_root: Path) -> tuple[PurePosixPath, ...]:
    """Return every Git-tracked path without extension or size filtering."""
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=repository_root,
        check=True,
        capture_output=True,
    )
    try:
        return tuple(
            PurePosixPath(item.decode("utf-8")) for item in result.stdout.split(b"\0") if item
        )
    except UnicodeError as exc:
        raise ValueError("tracked path is not valid UTF-8") from exc


#: The one folder of the root's ``config/`` that is shared: the engine's methodology contracts,
#: which every run reads. The rest of ``config/`` describes licences and stays on the workstation.
SHARED_CONFIGURATION = PurePosixPath("config/methodology")


def is_licence_configuration(path: PurePosixPath) -> bool:
    """Whether ``path`` lies in the root's ``config/`` outside its shared methodology."""

    parts = tuple(part.casefold() for part in path.parts)
    return (
        len(parts) > 1
        and parts[0] == "config"
        and parts[: len(SHARED_CONFIGURATION.parts)] != SHARED_CONFIGURATION.parts
    )


def artifact_violations(
    repository_root: Path,
    paths: Iterable[PurePosixPath],
) -> tuple[str, ...]:
    violations: list[str] = []
    for path in paths:
        if is_exact_approved_file(repository_root, path):
            continue
        # The root .npmrc is the repository's own npm configuration, whose one setting
        # node_toolchain_violations checks; any other .npmrc may hold a registry token.
        if path == PurePosixPath(NPM_CONFIGURATION):
            continue
        if path in APPROVED_EXACT_FILES:
            violations.append(str(path))
            continue
        parts = {part.casefold() for part in path.parts}
        name = path.name.casefold()
        if parts & FORBIDDEN_DIRECTORIES or is_licence_configuration(path):
            violations.append(str(path))
            continue
        if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
            violations.append(str(path))
            continue
        if (
            any(name.endswith(suffix) for suffix in FORBIDDEN_SUFFIXES)
            or name.endswith(".local.json")
            or name.endswith(".copc.laz")
            or name.startswith("credentials")
            or name.startswith("service-account")
            or (name.startswith(("oauth", "client_secret")) and name.endswith(".json"))
            or name.startswith("private-evaluation")
            or name.startswith("secrets.")
            or name.startswith("response-store")
            or name.startswith("job-store")
            or name.startswith("job-database")
            or name
            in {
                ".netrc",
                ".npmrc",
                ".pypirc",
                "agents.md",
                "agents.override.md",
                "architecture.md",
                "claude.md",
                "claude.local.md",
                "id_dsa",
                "id_ecdsa",
                "id_ed25519",
                "id_rsa",
            }
        ):
            violations.append(str(path))
    return tuple(violations)


def is_exact_approved_file(repository_root: Path, path: PurePosixPath) -> bool:
    expected = APPROVED_EXACT_FILES.get(path)
    if expected is None:
        return False
    return _is_safe_exact_file(repository_root, path, expected)


def _is_safe_exact_file(repository_root: Path, path: PurePosixPath, expected: str) -> bool:
    try:
        root = repository_root.resolve(strict=True)
        candidate = repository_root / Path(path.as_posix())
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
    except OSError, ValueError:
        return False
    return (
        candidate.is_file() and not candidate.is_symlink() and _sha256_file(candidate) == expected
    )


def secret_findings(path: Path) -> tuple[str, ...]:
    """Stream one non-binary text file, including BOM-marked UTF-16 text."""
    findings: set[str] = set()
    overlap = ""
    try:
        for chunk in text_chunks(path):
            combined = overlap + chunk
            for label, pattern in SECRET_PATTERNS.items():
                if pattern.search(combined):
                    findings.add(label)
            overlap = combined[-_PATTERN_OVERLAP:]
    except UnicodeError:
        findings.add("unscannable text encoding")
    return tuple(sorted(findings))


def text_chunks(path: Path) -> Iterator[str]:
    """Yield decoded text chunks, or no chunks for a detected binary file."""
    if path.suffix.casefold() == ".docx":
        yield from _docx_text_chunks(path)
        return
    with path.open("rb") as stream:
        first = stream.read(_SCAN_CHUNK_BYTES)
        encoding = _detect_encoding(first)
        if encoding is None:
            return
        decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
        if first:
            yield decoder.decode(first)
        for raw in iter(lambda: stream.read(_SCAN_CHUNK_BYTES), b""):
            yield decoder.decode(raw)
        tail = decoder.decode(b"", final=True)
        if tail:
            yield tail


def _docx_text_chunks(path: Path) -> Iterator[str]:
    """Yield text-bearing XML from a DOCX without extracting archive members."""

    try:
        with zipfile.ZipFile(path) as archive:
            members = tuple(
                sorted(
                    (
                        member
                        for member in archive.infolist()
                        if not member.is_dir()
                        and member.filename.casefold().endswith((".xml", ".rels", ".txt"))
                    ),
                    key=lambda member: member.filename.casefold(),
                )
            )
            if not members:
                raise UnicodeError("DOCX contains no text-bearing package members")
            if sum(member.file_size for member in members) > 128 * 1024 * 1024:
                raise UnicodeError("DOCX expanded text exceeds the repository scan limit")
            for member in members:
                if member.flag_bits & 0x1:
                    raise UnicodeError("encrypted DOCX members cannot be secret-scanned")
                try:
                    decoded = archive.read(member).decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise UnicodeError(
                        f"DOCX member is not valid UTF-8 XML: {member.filename}"
                    ) from exc
                yield decoded
                # Text nodes normally begin immediately after a closing angle bracket;
                # insert a scan boundary so assignment patterns see the first text token.
                yield decoded.replace(">", ">\n")
    except (OSError, zipfile.BadZipFile) as exc:
        raise UnicodeError("DOCX package is unreadable or invalid") from exc


#: The npm packages the repository depends on, each pinned exactly; none ever ships. TypeScript
#: compiles the 3-D viewer's TypeScript, whose committed JavaScript the pages carry. three.js and
#: three-mesh-bvh are what the viewer's three.js engine draws with, meshoptimizer's decoder reads
#: the page's surfaces, @types/three types them, and esbuild bundles the three into
#: vendor_three.js (`npm run vendor`), which the pages carry; the same script writes
#: meshoptimizer's WebAssembly modules for Python (core/spatial/meshopt.py).
NODE_TOOLCHAIN_PACKAGES = (
    "typescript",
    "@types/three",
    "esbuild",
    "three",
    "three-mesh-bvh",
    "meshoptimizer",
)
#: The one package whose install script the lock may record: esbuild's postinstall only checks
#: that the platform's binary, the optional @esbuild/<platform> package npm installs beside it,
#: is in place. npm never runs it here (.npmrc), and the build needs none of it: CI installs with
#: --ignore-scripts and builds vendor_three.js.
_INSTALL_SCRIPT_KEPT = frozenset({"node_modules/esbuild"})
_EXACT_VERSION = re.compile(r"\d+\.\d+\.\d+")
_DEPENDENCY_FIELDS = (
    "dependencies",
    "optionalDependencies",
    "peerDependencies",
    "bundleDependencies",
    "bundledDependencies",
    "overrides",
)
#: npm runs these on install; the pipeline installs with --ignore-scripts and declares none.
_INSTALL_SCRIPTS = frozenset(
    {"preinstall", "install", "postinstall", "prepare", "prepublish", "preprepare", "postprepare"}
)


def _lock_reach(packages: dict, roots: dict) -> dict[str, bool]:
    """Each lock entry the root's packages reach through their dependencies, with whether some
    reach of it is required (True) rather than only through optional dependencies (False)."""

    reach: dict[str, bool] = {}
    queue = [(f"node_modules/{name}", True) for name in roots]
    while queue:
        key, required = queue.pop()
        if key in reach and (reach[key] or not required):
            continue
        reach[key] = required
        entry = packages.get(key) or {}
        for field, needed in (("dependencies", True), ("optionalDependencies", False)):
            for name in entry.get(field) or {}:
                queue.append((f"node_modules/{name}", required and needed))
    return reach


def node_toolchain_violations(repository_root: Path) -> tuple[str, ...]:
    """package.json pins NODE_TOOLCHAIN_PACKAGES exactly and nothing else; its tracked lockfile
    resolves only those and what they depend on, each package to its own tarball on the public
    registry with an integrity hash and no install script but esbuild's; and the tracked .npmrc
    turns install scripts off."""

    manifest_path = repository_root / "package.json"
    lock_path = repository_root / "package-lock.json"
    if not manifest_path.is_file():
        return ("package.json is missing",)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    violations: list[str] = []
    if manifest.get("private") is not True:
        violations.append("package.json must be private: it is never published")
    for field in _DEPENDENCY_FIELDS:
        if manifest.get(field):
            violations.append(f"package.json declares {field}")
    development = manifest.get("devDependencies") or {}
    if set(development) != set(NODE_TOOLCHAIN_PACKAGES):
        violations.append(
            f"package.json devDependencies must be {sorted(NODE_TOOLCHAIN_PACKAGES)}: {sorted(development)}"
        )
    for name, version in development.items():
        if not _EXACT_VERSION.fullmatch(str(version)):
            violations.append(f"{name} must be pinned to an exact version: {version!r}")
    hooks = sorted(_INSTALL_SCRIPTS & set(manifest.get("scripts") or {}))
    if hooks:
        violations.append(f"package.json declares install scripts: {hooks}")
    if not lock_path.is_file():
        return (*violations, "package-lock.json is missing")
    if PurePosixPath("package-lock.json") not in tracked_files(repository_root):
        violations.append("package-lock.json is not tracked")
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    if lock.get("lockfileVersion") != 3:
        violations.append(f"package-lock.json lockfileVersion is {lock.get('lockfileVersion')}")
    packages = lock.get("packages") or {}
    root = packages.get("", {})
    if root.get("devDependencies") != development or any(root.get(f) for f in _DEPENDENCY_FIELDS):
        violations.append("package-lock.json does not match package.json")
    for name in development:
        if f"node_modules/{name}" not in packages:
            violations.append(f"package-lock.json does not resolve {name}")
    reach = _lock_reach(packages, development)
    # The exact version each entry is asked for, by the root or by the package depending on it
    # (TypeScript and esbuild ask for their platform packages at their own version).
    asked = {f"node_modules/{name}": str(version) for name, version in development.items()}
    for entry in packages.values():
        for field in ("dependencies", "optionalDependencies"):
            for name, spec in (entry.get(field) or {}).items():
                if _EXACT_VERSION.fullmatch(str(spec)):
                    asked.setdefault(f"node_modules/{name}", str(spec))
    for key, entry in packages.items():
        if not key:
            continue
        if key not in reach:
            violations.append(f"package-lock.json resolves another package: {key}")
            continue
        if entry.get("dev") is not True or (key in asked and entry.get("version") != asked[key]):
            violations.append(f"package-lock.json resolves {key} at {entry.get('version')}")
        # A package reached only through optional dependencies (a compiler's or a bundler's
        # binary for one platform) is installed only on its platform, and marked so.
        if not reach[key] and entry.get("optional") is not True:
            violations.append(f"package-lock.json installs {key} on every platform")
        name = key.removeprefix("node_modules/")
        # An entry naming another package installs that package under this one's name, as an
        # npm alias does.
        if entry.get("name", name) != name:
            violations.append(f"package-lock.json installs {entry.get('name')} as {key}")
        tarball = _registry_tarball(name, str(entry.get("version")))
        if entry.get("resolved") != tarball:
            violations.append(
                f"package-lock.json resolves {key} to {entry.get('resolved')!r}, not {tarball}"
            )
        if not str(entry.get("integrity", "")).startswith("sha512-"):
            violations.append(f"package-lock.json records no sha512 integrity for {key}")
    for key, entry in packages.items():
        if "hasInstallScript" in entry and key not in _INSTALL_SCRIPT_KEPT:
            violations.append(
                f"package-lock.json records an install script for {key or 'the root'}"
            )
    violations.extend(_npm_configuration_violations(repository_root))
    return tuple(violations)


def _registry_tarball(name: str, version: str) -> str:
    """The URL the public npm registry serves ``name`` at ``version`` from."""

    return f"https://registry.npmjs.org/{name}/-/{name.rpartition('/')[2]}-{version}.tgz"


#: The repository's npm configuration: npm never runs a package's install scripts here, even
#: when a command is given without --ignore-scripts. It holds nothing else, never a registry or
#: a token.
NPM_CONFIGURATION = ".npmrc"
NPM_SETTINGS = ("ignore-scripts=true",)


def _npm_configuration_violations(repository_root: Path) -> tuple[str, ...]:
    path = repository_root / NPM_CONFIGURATION
    if not path.is_file():
        return (f"{NPM_CONFIGURATION} is missing",)
    violations = []
    if PurePosixPath(NPM_CONFIGURATION) not in tracked_files(repository_root):
        violations.append(f"{NPM_CONFIGURATION} is not tracked")
    settings = tuple(
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith(("#", ";"))
    )
    if settings != NPM_SETTINGS:
        violations.append(f"{NPM_CONFIGURATION} must set {', '.join(NPM_SETTINGS)} alone")
    return tuple(violations)


def repository_policy_violations(repository_root: Path) -> tuple[str, ...]:
    paths = tracked_files(repository_root)
    violations = list(artifact_violations(repository_root, paths))
    for relative in paths:
        candidate = repository_root / Path(relative.as_posix())
        if not candidate.is_file():
            continue
        for finding in secret_findings(candidate):
            violations.append(f"{relative}: {finding}")
    return tuple(violations)


def _detect_encoding(sample: bytes) -> str | None:
    if sample.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if sample.startswith(codecs.BOM_UTF16_LE):
        return "utf-16"
    if sample.startswith(codecs.BOM_UTF16_BE):
        return "utf-16"
    if not sample:
        return "utf-8"
    if b"\0" in sample:
        return None
    controls = sum(byte < 9 or (13 < byte < 32) for byte in sample)
    if controls / len(sample) > 0.20:
        return None
    return "utf-8"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
