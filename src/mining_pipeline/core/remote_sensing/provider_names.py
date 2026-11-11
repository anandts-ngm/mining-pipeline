"""What a provider's granule or file name says: product, acquisition, processing and file role.

Catalogue identifiers and downloaded file names follow each provider's own naming convention, so
one parser serves both the scene search (to tell reprocessings of one acquisition apart) and the
specification builder (to group a download folder into acquisitions). A name that matches no
pattern is unknown; nothing is inferred from a partial match.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass(frozen=True)
class ProviderName:
    """One parsed provider name.

    ``acquisition`` is shared by every file and every reprocessing of one acquisition of one
    product. ``processing`` orders the reprocessings of that acquisition: the larger is newer.
    ``part`` is the file's role inside a multi-file granule (``RFL``, ``MASK``, ``B10``,
    ``LST``...), and None for a single-file product or a bare catalogue identifier.
    """

    product: str
    version: str
    acquired: datetime | None
    acquisition: tuple[str, ...]
    processing: tuple[str, ...]
    granule: str
    part: str | None
    suffix: str | None


_SENTINEL2 = re.compile(
    r"(?P<granule>S2[A-D]_MSIL2A_(?P<time>\d{8}T\d{6})_N(?P<baseline>\d{4})_R\d{3}"
    r"_T(?P<tile>\d{2}[A-Z]{3})_(?P<generated>\d{8}T\d{6}))"
    r"(?P<suffix>\.SAFE\.zip|\.zip|\.SAFE)?"
)
_EMIT = re.compile(
    r"(?P<granule>EMIT_(?P<level>L2A|L2B)_(?P<part>RFL|RFLUNCERT|MASK|MIN|MINUNCERT)"
    r"_(?P<version>\d{3})_(?P<time>\d{8}T\d{6})_(?P<orbit>\d{7})_(?P<scene>\d{3}))"
    r"(?P<suffix>\.nc)?"
)
_GED = re.compile(
    r"(?P<granule>AG100\.v(?P<version>\d{3})\.(?P<lat>-?\d{2})\.(?P<lon>-?\d{3})\.(?P<build>\d{4}))"
    r"(?P<suffix>\.h5)?"
)
# ASTER granule identifiers carry the collection version and then the acquisition time as
# MMDDYYYYHHMMSS, followed by the production time.
_AST05 = re.compile(
    r"(?P<granule>AST_05_(?P<version>\d{3})(?P<time>\d{14})(?:_(?P<processed>\d{14}))?)"
    r"(?:_SRE_TIR_(?P<part>B1[0-4]|QA_DataPlane2?)\.tif|(?P<suffix>\.cmr\.json))?"
)
_AST_L1B = re.compile(
    r"(?P<granule>AST_L1B_(?P<version>\d{3})(?P<time>\d{14})_(?P<processed>\d{14}))"
    r"(?P<suffix>\.hdf)?"
)
# AST_07XT version 004 writes one GeoTIFF per band and telescope; its VNIR and SWIR files carry
# production times a second apart (20250211025820 and ...821 for one granule), so a processing
# is known by its production day.
_AST07XT = re.compile(
    r"(?P<granule>AST_07XT_(?P<version>\d{3})(?P<time>\d{14})_(?P<processed>\d{14}))"
    r"(?:_SRF_(?P<part>(?:VNIR|SWIR)_(?:B0[1-9]N?|QA_DataPlane2?))\.tif|(?P<suffix>\.cmr\.json))?"
)
# Version 002 names carry a four-digit build before the iteration; version 003 names omit it.
_ECOSTRESS = re.compile(
    r"(?P<granule>ECOv(?P<version>\d{3})_(?P<level>L2G|L2T)_LSTE_(?P<orbit>\d{5})_(?P<scene>\d{3})"
    r"_(?:(?P<tile>\d{2}[A-Z]{3})_)?(?P<time>\d{8}T\d{6})_(?:(?P<build>\d{4})_)?"
    r"(?P<iteration>\d{2}))"
    r"(?:_(?P<part>LST|LST_err|QC|cloud|EmisWB|Emis[1-5]|Emis[1-5]_err|water|height"
    r"|view_zenith|SST)\.tif|(?P<suffix>\.h5))?"
)


def _time(value: str, layout: str) -> datetime:
    return datetime.strptime(value, layout).replace(tzinfo=UTC)


def parse(name: str) -> ProviderName | None:
    """Parse a catalogue identifier or a downloaded file name; None when no pattern matches."""

    if match := _SENTINEL2.fullmatch(name):
        return ProviderName(
            product="S2_L2A",
            version=match["baseline"],
            acquired=_time(match["time"], "%Y%m%dT%H%M%S"),
            acquisition=("S2_L2A", match["time"], match["tile"]),
            processing=(match["baseline"], match["generated"]),
            granule=match["granule"],
            part=None,
            suffix=match["suffix"],
        )
    if match := _EMIT.fullmatch(name):
        level = match["level"]
        if (level == "L2A") != (match["part"] in {"RFL", "RFLUNCERT", "MASK"}):
            return None
        return ProviderName(
            product=f"EMIT_{level}",
            version=match["version"],
            acquired=_time(match["time"], "%Y%m%dT%H%M%S"),
            acquisition=(f"EMIT_{level}", match["time"], match["orbit"], match["scene"]),
            processing=(match["version"],),
            granule=match["granule"],
            part=match["part"],
            suffix=match["suffix"],
        )
    if match := _GED.fullmatch(name):
        return ProviderName(
            product="AG100",
            version=match["version"],
            acquired=None,
            acquisition=("AG100", match["lat"], match["lon"]),
            processing=(match["version"], match["build"]),
            granule=match["granule"],
            part=None,
            suffix=match["suffix"],
        )
    if match := _AST07XT.fullmatch(name):
        return ProviderName(
            product="AST_07XT",
            version=match["version"],
            acquired=_time(match["time"], "%m%d%Y%H%M%S"),
            acquisition=("AST_07XT", match["time"]),
            processing=(match["version"], match["processed"][:8]),
            granule=match["granule"],
            part=match["part"],
            suffix=match["suffix"],
        )
    for product, pattern in (("AST_05", _AST05), ("AST_L1B", _AST_L1B)):
        if match := pattern.fullmatch(name):
            return ProviderName(
                product=product,
                version=match["version"],
                acquired=_time(match["time"], "%m%d%Y%H%M%S"),
                acquisition=(product, match["time"]),
                processing=(match["version"], match["processed"] or ""),
                granule=match["granule"],
                part=match.groupdict().get("part"),
                suffix=match["suffix"],
            )
    if match := _ECOSTRESS.fullmatch(name):
        product = f"ECO_{match['level']}_LSTE"
        if (match["level"] == "L2T") != (match["tile"] is not None):
            return None
        return ProviderName(
            product=product,
            version=match["version"],
            acquired=_time(match["time"], "%Y%m%dT%H%M%S"),
            acquisition=(
                product,
                match["orbit"],
                match["scene"],
                match["tile"] or "",
                match["time"],
            ),
            processing=(match["version"], match["build"] or "", match["iteration"]),
            granule=match["granule"],
            part=match["part"],
            suffix=match["suffix"],
        )
    return None
