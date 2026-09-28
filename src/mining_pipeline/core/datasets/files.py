"""Source components required to identify an observation dataset."""

from pathlib import Path


def dataset_files(path: Path) -> list[Path]:
    """Files that determine a vector dataset's coordinates, attributes and CRS."""
    path = Path(path)
    if path.suffix.casefold() != ".shp":
        return [path]
    return [
        p
        for p in sorted(path.parent.glob(path.stem + ".*"))
        if p.suffix.casefold() in {".shp", ".shx", ".dbf", ".prj", ".cpg"}
    ]
