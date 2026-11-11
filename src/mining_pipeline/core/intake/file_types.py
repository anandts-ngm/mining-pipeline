"""Which received files are text and numbers, and which files travel together as one dataset.

The repository takes text and numeric files only: spreadsheets, CSV and text exports,
instrument files, GIS vector layers and numeric rasters. PDFs, photographs, scans, drawings and
other images are not filed, because they are made from the numbers. That rule holds
for every licence, so it lives here; a pull's mapping can exclude more but cannot take these.
"""

from __future__ import annotations

import zipfile
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path, PurePosixPath

#: Google Drive's own documents appear on the mount as small stubs holding only their Drive id.
GOOGLE_NATIVE = ".gdoc .gsheet .gslides .gform .gdraw .gmap .gsite .gjam .gtable .gscript"

_KINDS: dict[str, str] = {
    "PDF": ".pdf",
    "image": ".jpg .jpeg .png .gif .bmp .heic .heif .webp .svg .ico .psd .cr2 .cr3 .dng .nef "
    ".arw .raf .emf .wmf",
    "video or audio": ".mp4 .mov .avi .mkv .wmv .lrf .mp3 .wav .m4a",
    "word-processor document": ".doc .docx .docm .rtf .odt .pages",
    "presentation": ".ppt .pptx .pptm .odp .key",
    "web page": ".htm .html .mht .mhtml",
    "CAD drawing": ".dwg",
    "Google-native stub (export the document itself; the stub holds only its Drive id)": (
        GOOGLE_NATIVE
    ),
    "GIS project or symbology file (made from the data, not data)": ".mxd .mxt .aprx .lyr .lyrx "
    ".mpk .mpkx .ppkx .wor .qgs .qgz .qlr .qml .sld .style .stylx",
    "program, installer or desktop link": ".exe .dll .msi .bat .cmd .ps1 .lnk .url",
    "lock or temporary file": ".lock .tmp .partial .part .crdownload .bak",
}


def _suffixes(text: str) -> tuple[str, ...]:
    return tuple(text.split())


EXCLUDED_SUFFIXES: dict[str, str] = {
    suffix: kind for kind, suffixes in _KINDS.items() for suffix in _suffixes(suffixes)
}
GOOGLE_NATIVE_SUFFIXES = _suffixes(GOOGLE_NATIVE)
_SYSTEM_NAMES = {"desktop.ini", "thumbs.db", ".ds_store", "icon\r"}
#: A Drive-native shortcut appears on the mount as an empty file with this suffix.
SHORTCUT_SUFFIX = ".lnk"
#: Rasters whose header says whether they hold numbers or a picture.
RASTER_SUFFIXES = _suffixes(".tif .tiff .jp2 .img .ecw .sid")
ARCHIVE_SUFFIXES = (".zip",)
UNLISTABLE_ARCHIVES = _suffixes(".rar .7z .tar .gz .tgz .bz2")

# Files that make up one dataset with the file whose suffix is in _PRIMARY. A sidecar takes its
# primary's disposition, and a dataset is held only when every one of its files is held, so a
# shapefile is never filed without its .dbf because an unrelated .cpg ("UTF-8") matched.
_PRIMARY = (".shp", ".tab", ".gpkg", ".sqlite", *RASTER_SUFFIXES)
_SIDECARS = _suffixes(
    ".gpkg-wal .gpkg-shm .sqlite-wal .sqlite-shm "
    ".shp.xml .shx .dbf .prj .cpg .sbn .sbx .qix .fbn .fbx .ain .aih .atx .ixs .mxs .qmd "
    ".map .dat .id .ind "
    ".tif.aux.xml .tiff.aux.xml .img.aux.xml .jp2.aux.xml .aux.xml .tif.ovr .tif.msk .tif.xml "
    ".ovr .rrd .msk .tfw .tifw .wld .jgw .j2w"
)
_SUFFIXES = sorted({*_PRIMARY, *_SIDECARS}, key=len, reverse=True)


def compound_suffix(name: str) -> str:
    """The longest suffix this module knows (``.tif.aux.xml`` before ``.xml``), else the last."""

    lower = name.casefold()
    known = next((suffix for suffix in _SUFFIXES if lower.endswith(suffix)), None)
    return known or PurePosixPath(lower).suffix


def excluded_kind(name: str) -> str | None:
    """Why a file is outside the intake rule by its name alone, or None."""

    lower = name.casefold()
    if lower in _SYSTEM_NAMES or lower.startswith("~$") or lower.startswith(".~lock"):
        return "system or office lock file, not data"
    return EXCLUDED_SUFFIXES.get(PurePosixPath(lower).suffix)


def is_shortcut(name: str, size: int) -> bool:
    return size == 0 and name.casefold().endswith(SHORTCUT_SUFFIX)


def dataset_groups(paths: Iterable[PurePosixPath]) -> dict[PurePosixPath, PurePosixPath]:
    """Each sidecar mapped to its primary file; files outside a dataset are not listed.

    Members of a file geodatabase (a folder ending in ``.gdb``) all map to the folder.
    """

    members: dict[PurePosixPath, PurePosixPath] = {}
    stems: dict[tuple[PurePosixPath, str], list[PurePosixPath]] = defaultdict(list)
    for path in paths:
        geodatabase = next(
            (
                index
                for index, part in enumerate(path.parts[:-1])
                if part.casefold().endswith(".gdb")
            ),
            None,
        )
        if geodatabase is not None:
            members[path] = PurePosixPath(*path.parts[: geodatabase + 1])
            continue
        suffix = compound_suffix(path.name)
        if suffix in _PRIMARY or suffix in _SIDECARS:
            stems[(path.parent, path.name[: len(path.name) - len(suffix)].casefold())].append(path)
    for group in stems.values():
        primaries = [path for path in group if compound_suffix(path.name) in _PRIMARY]
        # Two primaries of one stem (x.shp beside x.tif) leave their shared .prj unassigned
        # rather than guessing which one it describes.
        if len(primaries) != 1:
            continue
        for path in group:
            if path != primaries[0] and compound_suffix(path.name) in _SIDECARS:
                members[path] = primaries[0]
    return members


def raster_picture(path: Path) -> tuple[bool | None, str]:
    """Whether a raster file is a picture (a scan, a map export, RGB imagery) with the evidence.

    A numeric raster (a DEM, a grid, a satellite band) holds measured or modelled values in its
    cells. A picture stores colours: an RGB or YCbCr photometric interpretation, a palette, or
    three or four 8-bit bands read as red, green, blue (and alpha). None when it cannot be read.
    """

    import rasterio
    from rasterio.enums import ColorInterp

    try:
        with rasterio.open(path) as dataset:
            interpretation = list(dataset.colorinterp)
            photometric = (dataset.tags(ns="IMAGE_STRUCTURE").get("PHOTOMETRIC") or "").upper()
            dtypes = set(dataset.dtypes)
            count = dataset.count
            palette = ColorInterp.palette in interpretation
    except Exception as error:  # noqa: BLE001 - any reader failure means "cannot tell"
        return None, f"raster header unreadable ({type(error).__name__})"
    colours = {ColorInterp.red, ColorInterp.green, ColorInterp.blue}
    described = f"{count} band(s) {'/'.join(sorted(dtypes))}"
    if palette:
        return True, f"paletted image ({described})"
    if photometric in {"RGB", "YCBCR"}:
        return True, f"{photometric} photometric image ({described})"
    if count in (3, 4) and dtypes == {"uint8"} and colours <= set(interpretation):
        return True, f"RGB colour image ({described})"
    return False, f"numeric raster ({described})"


def archive_members(path: Path, name: str) -> tuple[bool | None, str]:
    """Whether an archive holds only excluded kinds of file, with what it holds.

    None when its members cannot be listed (a damaged zip, or a format the standard library
    does not read).
    """

    if name.casefold().endswith(UNLISTABLE_ARCHIVES):
        return None, "archive format whose members cannot be listed here"
    try:
        with zipfile.ZipFile(path) as archive:
            names = [item for item in archive.namelist() if not item.endswith("/")]
    except (zipfile.BadZipFile, OSError) as error:
        return None, f"zip unreadable ({type(error).__name__})"
    kinds: dict[str, int] = defaultdict(int)
    data = 0
    for member in names:
        kind = excluded_kind(PurePosixPath(member).name)
        if kind is None:
            data += 1
        else:
            kinds[kind.split(" (")[0]] += 1
    held = ", ".join(f"{count} {kind}" for kind, count in sorted(kinds.items()))
    if not names:
        return True, "empty zip"
    if data == 0:
        return True, f"zip holding only {held}"
    extra = f" and {held}" if held else ""
    return False, f"zip holding {data} data file(s){extra}"
