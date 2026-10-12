"""Independent source-tree copies with checked bytes and confined paths."""

import shutil
from pathlib import Path
from typing import Any, cast

from mining_pipeline.core.datasets.fingerprints import sha256_file as sha256_of
from mining_pipeline.strict_json import load_json


def contained(root: Path, relative: str | Path) -> Path:
    root = root.resolve()
    relative = Path(relative)
    path = (root / relative).resolve()
    if relative.is_absolute() or not path.is_relative_to(root) or path == root:
        raise ValueError(f"delivery path must be inside its root: {relative}")
    return path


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


def clone_delivery(base: Path, output: Path, *, exclude: tuple[str, ...] = ()) -> list[dict]:
    """Copy a delivery after checking it against its manifest; return the copied records.

    ``exclude`` names top-level folders that are verified but not copied, such as numerical
    checkpoints a report rebuild does not read.
    """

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
    records = [row for row in records if row["path"].split("/", 1)[0] not in exclude]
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
