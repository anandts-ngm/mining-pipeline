"""What the columns of a contractor's processed magnetic table hold, declared or recognised.

Both the area configuration (``magnetic_survey.delivered_table_columns``) and the campaign
settings check a declaration here; it imports nothing from the project so the configuration can
use it without depending on the magnetic campaign. ``delivered_diurnal`` reads the tables.
"""

from __future__ import annotations

import re

#: What a declared or recognised column of a delivered table can hold.
ROLES = ("easting", "northing", "longitude", "latitude", "raw", "corrected", "date", "time", "line")

#: Column names taken for each role without a declaration, compared by ``normalised``. A column is
#: the corrected field only by a name that says the diurnal (or base) correction was applied,
#: because a contractor's "corrected" or "final" field may also be levelled or have the main field
#: removed. ``TMI_diurnal_coreected`` is listed as it was delivered, in Nudengiin Khar's
#: NGM_XV-022904_Magnetic_TMI.txt: listing a spelling keeps a column from being taken loosely for
#: something its name does not say. A bare ``time`` is a time of day and is used only beside a
#: ``date`` column.
RECOGNISED_COLUMNS: dict[str, tuple[str, ...]] = {
    "easting": ("x", "easting", "east", "utme", "utmeasting", "xutm", "eastingm"),
    "northing": ("y", "northing", "north", "utmn", "utmnorthing", "yutm", "northingm"),
    "longitude": ("lon", "long", "longitude"),
    "latitude": ("lat", "latitude"),
    "raw": (
        "tmiraw",
        "rawtmi",
        "magraw",
        "rawmag",
        "rawfield",
        "rawtotalfield",
        "totalfieldraw",
        "tmiuncorrected",
        "uncorrectedtmi",
    ),
    "corrected": (
        "tmidiurnalcorrected",
        "tmidiurnalcoreected",
        "diurnalcorrected",
        "diurnalcorrectedtmi",
        "magdiurnalcorrected",
        "tmibasecorrected",
        "basecorrected",
        "basecorrectedtmi",
    ),
    "date": ("date", "dateutc"),
    "time": ("timestamputc", "timestamp", "datetime", "datetimeutc", "timeutc", "time"),
    "line": ("line", "lineid", "lineno", "linenumber", "linename", "flightline"),
}


def normalised(name: str) -> str:
    """A column name without case and without any character other than a letter or digit."""

    return re.sub(r"[^0-9a-z]", "", str(name).casefold())


def checked_table_columns(columns) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """A declaration of what a delivered table's columns hold, as sorted (role, names) pairs.

    Each role (one of ``ROLES``) names one column or a list of alternatives, of which the first a
    table holds is taken, since a licence's tables need not share a spelling. ValueError for an
    unknown role or an empty name.
    """

    pairs = []
    for role, names in dict(columns).items():
        if role not in ROLES:
            raise ValueError(
                f"delivered_table_columns names an unknown role {role!r}; the roles are "
                + ", ".join(ROLES)
            )
        listed = (names,) if isinstance(names, str) else tuple(names)
        if not listed or not all(isinstance(name, str) and name.strip() for name in listed):
            raise ValueError(f"delivered_table_columns gives {role} no column name")
        pairs.append((str(role), tuple(str(name) for name in listed)))
    return tuple(sorted(pairs))
