"""Reusable tracked-artifact and secret policy for repository and CI checks."""

from __future__ import annotations

import codecs
import hashlib
import re
import subprocess
import zipfile
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path, PurePosixPath
from types import MappingProxyType

FORBIDDEN_DIRECTORIES = frozenset(
    {
        ".codex-local",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        "__pycache__",
        "artifacts",
        "build",
        "cache",
        "caches",
        "control",
        "data",
        "dist",
        "evidence-authority",
        "job_stores",
        "log",
        "logs",
        "outputs",
        "results",
        "private_evaluations",
        "qgis_profiles",
        "qgis_runtime",
        "rendered_tiles",
        "response_stores",
        "raw",
        "runs",
        "runtime",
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

# Synthetic fixture exceptions must identify one file and its exact bytes.
APPROVED_SYNTHETIC_FIXTURES: Mapping[PurePosixPath, str] = MappingProxyType({})

# Reviewed methodology sources are the only approved production-document artifacts. Each
# exception binds one repository path to the exact source bytes reviewed on 2026-07-20.
# The master and Phase 01-05 mirrors are markdown conversions rather than DOCX: markdown is
# directly parseable by the pipeline, and each conversion was verified to carry the whole
# vocabulary of the DOCX it replaced. Markdown needs no artifact exception of its own, but
# the mirrors stay pinned here so the byte-binding survives the format change.
APPROVED_METHODOLOGY_DOCUMENTS: Mapping[PurePosixPath, str] = MappingProxyType(
    {
        PurePosixPath(
            "docs/methodology/buduunkhad/master/"
            "XV-023222_Buduunkhad_Exploration_Workflow_Methodology_78Inputs_v9_25km_"
            "Clickable_TOC_PageNumbers.docx.md"
        ): "ea4493c405f8b27af8fd3e627d7004c3743c5e96137b8dd13eaa9ccdbdb7fa7c",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_01/XV-023222_Buduunkhad_Phase1_Methodology.docx.md"
        ): "535655ff469eca6f902c7dd79a86f56dd862f5234d3c29d4349de13829fbe82a",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_02/Phase_2_Remote_Sensing_Preprocessing_Guide_MN.docx.md"
        ): "da12cb24944acb60c3576cd6e070a41992be1e3f3b8c0f945331e65b1958abde",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_03/"
            "Phase_3_Geological_Metallogenic_and_CMCS_Synthesis_Guide_MN.docx.md"
        ): "850df54b1bb36b0aaf0521374659409bebd0b9fa5da4d56ffd1f1206139f9c55",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_04/"
            "Phase_4_Preliminary_Prospect_Delineation_and_Ranking_Guide_MN.docx.md"
        ): "837472748a4a8caadfe93499f6ebdd8620766b9d9021a9b56458b68fcc46d5a6",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_05/Phase_5_Drone_LiDAR_Photogrammetry_Detailed_Guide_MN.docx.md"
        ): "bc86aea413c2507f1e1e0c1a8cd25c2a8825ab528cb62cbaa5e39e516657f963",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_05/Drone_Data_Integrated_Phase5_SOP_v1.1_Detailed.docx.md"
        ): "36b01a18eddb16abea9c2893a9e0a851126a0a6bd13254afd5bd0bccc19f59e1",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_06/"
            "Phase_6_Recon_Mapping_and_pXRF_Field_Screening_Detailed_Guide_MN.docx.md"
        ): "e78b3a42cebeeff0fee41b82e29ea27db78b05b342ec19207a73f749ac997019",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_07/"
            "Phase_7_Rock_Chip_Channel_Verification_Sampling_Guide_MN.docx.md"
        ): "46a2efeb5ed36675a2a19e3d8d0fb6738ecf07078dd7668dac0976b18cd86bc5",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_08/"
            "Phase_8_Orientation_Soil_StreamSediment_HeavyMineral_Check_Detailed_Guide_MN.docx.md"
        ): "41482658794fc25eab6ff7188b2f970a091a8dd8efe0203881fb9bcbead74dce",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_09/"
            "Phase_9_Systematic_Soil_Grid_Laboratory_QAQC_Detailed_Guide_MN.docx.md"
        ): "2a4e040c2ef6b7ed5ed6cd058e217dbef24813b17aa35771fb11cce468b0d757",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_10/"
            "Phase_10_Integrated_Interpretation_Final_Target_Ranking_Guide_MN.docx.md"
        ): "8c3bae7ba24c508750bd906a424de7a973adfe93689d7321b22c191616ad820f",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_11/"
            "Phase_11_Follow_Up_Trench_Geophysics_Scout_Drill_Planning_Guide_MN.docx.md"
        ): "8e15247f1447d4311c2684a2b78b8ff14df99e5adf815ce350fa0934088627ac",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_99/99_Final_Deliverables_Detailed_Guide_MN.docx.md"
        ): "3e125e124ede180cd8ef1fe1c2c9012452165bf3495a942e9a83b26d1ae51775",
        # Per-phase deliverable expectations derived from the guides: the working reference each
        # phase implementation is reviewed against. Pinned like the mirrors so a change to what a
        # phase is expected to deliver is a deliberate, hash-moving act.
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_01_deliverables.md"
        ): "a0bb99be50e703662eb6cad1179f2c54fa806b0cd560ecc3ce24b6eb684fd4ac",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_02_deliverables.md"
        ): "628d217ab6b725a223490adf3b37768186708c98bf42403d56b0c168adbe1827",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_03_deliverables.md"
        ): "9dc511af41bf7cce0dafe882557e1d5a9db0f1da8711e315fe111f6c67980957",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_04_deliverables.md"
        ): "8d86b6f5290a879e50265ec642f8b5bf2445fc55bc1d85fa2c657b388fc1b394",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_05_deliverables.md"
        ): "95038f0c8a0beffbc36bad391af6505b8f8527b581586cd69142faad55720627",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_06_deliverables.md"
        ): "4b43ce7bc9e5fdd600453cb358c474cc2038c1bd5a8c69ee6d0f2f7a46faa6c6",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_07_deliverables.md"
        ): "717599ba5f996a58a1855b71fd760f260b68d7db724eac115cff2c46c22ab9fb",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_08_deliverables.md"
        ): "36441b4273d2f11b2737889f25b7dbf2f8d6bd5a2f8ec24851872c01fa1b70fa",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_09_deliverables.md"
        ): "edf220ab7e08f7a8916cb442a5ad352f31d3960b3bb940091bfc11bc16337dfb",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_10_deliverables.md"
        ): "1861bb2d20b672b30ae716f3d61d43cd9e22eda5b4eef8dd3ce418aa33a52312",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_11_deliverables.md"
        ): "84c7953955067247ba654cf1bf4a4d80063a7a9258edf6cd2d2361283db8c8da",
        PurePosixPath(
            "docs/methodology/buduunkhad/phase_99_deliverables.md"
        ): "4e9b10c8e01f390955075f59f7a95343ec2cff9a6a220846aa0c961d63064ede",
    }
)

# Repository-native workflow documentation is kept separate from the byte-pinned source mirrors:
# these files describe the proposed consolidated operating contract rather than claiming to be
# copies of externally supplied methodology. Hash pinning keeps the repository's deliberately small
# Markdown surface explicit and reviewable.
APPROVED_REPOSITORY_DOCUMENTS: Mapping[PurePosixPath, str] = MappingProxyType(
    {
        PurePosixPath(
            "docs_v2/catalog.md"
        ): "30267754760dc881b3febdcc0b9a332ec6ff7cef6ad7c2e194b12762a92097f3",
        PurePosixPath(
            "docs_v2/data-qaqc-delivery.md"
        ): "b4519b9d194e0b4f8ba234241f74a981f9f69e7d5dd74215fedd58192eecd8ce",
        PurePosixPath(
            "docs_v2/evidence-decisions.md"
        ): "293a2dae0d29ea8b39d17c6578c5f4f10c5a3f837d6c98accfec36b2a0b49c8b",
        PurePosixPath(
            "docs_v2/inversion-reference.md"
        ): "30ed5c8563dc2538c1047d6aad155fee198933ec9a8b3c6f18918ab395124a13",
        PurePosixPath(
            "docs_v2/magnetics.md"
        ): "f7d3751df8ef6823c8915fbf361f65b31c4e8d4143072a23aa65bd1ea9bfa186",
        PurePosixPath(
            "docs_v2/phase-contracts.md"
        ): "ee67987d90063b0e82b4e2d7d7497ded26af484966f8463860cc82c6e4b6767d",
        PurePosixPath(
            "docs_v2/README.md"
        ): "be7957859f0a8c339d72cbada4aecef94135218afb9883cc7d21c22e4472e2d9",
        PurePosixPath(
            "docs_v2/workflow.md"
        ): "9bbbb356d575a14350cdf0a55236b1f2d08597096c94606c7ace66dd2a967fa1",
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


def artifact_violations(
    repository_root: Path,
    paths: Iterable[PurePosixPath],
) -> tuple[str, ...]:
    violations: list[str] = []
    for path in paths:
        if is_exact_approved_artifact(repository_root, path):
            continue
        if (
            path in APPROVED_METHODOLOGY_DOCUMENTS
            or path in APPROVED_REPOSITORY_DOCUMENTS
            or path in APPROVED_SYNTHETIC_FIXTURES
        ):
            # Reaching here means a pinned path exists but its bytes no longer match the
            # reviewed hash. Flag it whatever the suffix: a markdown mirror carries no
            # forbidden extension, so without this the pin would only bind formats that are
            # prohibited by default and a tampered conversion would pass unnoticed.
            violations.append(str(path))
            continue
        parts = {part.casefold() for part in path.parts}
        name = path.name.casefold()
        if parts & FORBIDDEN_DIRECTORIES:
            violations.append(str(path))
            continue
        if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
            violations.append(str(path))
            continue
        if (
            any(name.endswith(suffix) for suffix in FORBIDDEN_SUFFIXES)
            or name.endswith(".copc.laz")
            or name.startswith("credentials")
            or name.startswith("service-account")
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
                "id_dsa",
                "id_ecdsa",
                "id_ed25519",
                "id_rsa",
            }
        ):
            violations.append(str(path))
    return tuple(violations)


def is_exact_approved_fixture(repository_root: Path, path: PurePosixPath) -> bool:
    expected = APPROVED_SYNTHETIC_FIXTURES.get(path)
    if expected is None:
        return False
    return _is_safe_exact_file(repository_root, path, expected)


def is_exact_approved_artifact(repository_root: Path, path: PurePosixPath) -> bool:
    expected = APPROVED_METHODOLOGY_DOCUMENTS.get(path)
    if expected is None:
        expected = APPROVED_REPOSITORY_DOCUMENTS.get(path)
    if expected is not None:
        return _is_safe_exact_file(repository_root, path, expected)
    return is_exact_approved_fixture(repository_root, path)


def _is_safe_exact_file(repository_root: Path, path: PurePosixPath, expected: str) -> bool:
    try:
        root = repository_root.resolve(strict=True)
        candidate = repository_root / Path(path.as_posix())
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError):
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
