"""Independent local delivery updates with a manifest sealed after verification."""

import os
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, cast

from mining_pipeline.core.deliverables import sha256_of
from mining_pipeline.strict_json import dump_json, load_json


def contained(root: Path, relative: str | Path) -> Path:
    root = root.resolve()
    relative = Path(relative)
    path = (root / relative).resolve()
    if relative.is_absolute() or not path.is_relative_to(root) or path == root:
        raise ValueError(f"delivery path must be inside its root: {relative}")
    return path


def atomic_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def inventory(root: Path, *, exclude: tuple[str, ...] = ()) -> list[dict]:
    rows = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"delivery symlink is not portable: {path}")
        if path.is_file() and path.relative_to(root).as_posix() not in exclude:
            rows.append(
                {
                    "path": path.relative_to(root).as_posix(),
                    "bytes": path.stat().st_size,
                    "sha256": sha256_of(path),
                }
            )
    return rows


def clone_delivery(base: Path, output: Path) -> list[dict]:
    base, output = base.resolve(strict=True), output.resolve()
    if output.exists() or output.is_relative_to(base) or base.is_relative_to(output):
        raise ValueError("delivery output must be a new directory outside the source tree")
    records = inventory(base)
    manifest = base / "Delivery_Manifest.json"
    if manifest.exists():
        by_path = {r["path"]: r for r in records}
        document = cast(dict[str, Any], load_json(manifest))
        if not isinstance(document, dict) or not isinstance(document.get("files"), list):
            raise ValueError("source delivery manifest has no file inventory")
        for record in document["files"]:
            if (
                record["path"] not in by_path
                or by_path[record["path"]]["sha256"] != record["sha256"]
            ):
                raise ValueError(f"source delivery checksum mismatch: {record['path']}")
    output.mkdir(parents=True)
    for row in records:
        source, target = contained(base, row["path"]), contained(output, row["path"])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        if target.stat().st_size != row["bytes"] or sha256_of(target) != row["sha256"]:
            raise ValueError(f"delivery copy differs from its source: {row['path']}")
    # A failed update must never retain a manifest claiming to describe the finished output.
    (output / "Delivery_Manifest.json").unlink(missing_ok=True)
    return records


def seal_refresh(
    base: Path, output: Path, previous: list[dict], *, changed: set[str], details: dict
) -> dict:
    original = {r["path"]: r for r in previous}
    current = inventory(output, exclude=("Delivery_Manifest.json", "Refresh_Verification.json"))
    lookup = {r["path"]: r for r in current}
    for name, row in original.items():
        if sha256_of(contained(base, name)) != row["sha256"]:
            raise ValueError(f"source delivery was modified: {name}")
        if name not in changed | {"Delivery_Manifest.json", "Refresh_Verification.json"} and (
            name not in lookup or lookup[name]["sha256"] != row["sha256"]
        ):
            raise ValueError(f"unintended delivery change: {name}")
    verification = {
        **details,
        "source_files_verified": len(previous),
        "changed_files": sorted(changed),
        "preserved_files": len(
            original.keys() - changed - {"Delivery_Manifest.json", "Refresh_Verification.json"}
        ),
        "live_ai_provider_used": False,
        "external_delivery_used": False,
    }
    path = output / "Refresh_Verification.json"
    atomic_bytes(path, dump_json(verification).encode("utf8"))
    current.append({"path": path.name, "bytes": path.stat().st_size, "sha256": sha256_of(path)})
    manifest = {
        "files": sorted(current, key=lambda row: row["path"]),
        "total_files": len(current),
        "total_bytes": sum(r["bytes"] for r in current),
    }
    atomic_bytes(output / "Delivery_Manifest.json", dump_json(manifest).encode("utf8"))
    return verification
