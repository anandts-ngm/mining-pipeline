"""Feature identity for a geological evidence package: reconcile first, then mint IDs, then attributes.

Phase 03 assembles one package from many sources - registered layers, field deliveries,
manifest-selected human layers - and these steps used to happen in the wrong order. IDs were
minted for a whole source before its repeats were dropped, and the next source's counter started
from the number of features kept, not past the IDs already used, so it handed out IDs already
written. Attributes were recorded under the Buduunkhad-prefixed ID and the ID renamed for the
area afterwards, so outside Buduunkhad no attribute row joined a feature. Seven layers had no
prefix, so their features had no ID at all.

Here a feature is first checked against the geometry already in its layer; only a new one gets
an ID, with the area's prefix and past the highest number already used in the layer. Every
source's attributes are then recorded once, under the ID of the feature they describe - the
retained copy when the geometry repeats - with the source's own identity, so a repeat that
disagrees about the rock is kept beside the first instead of dropped with it. Attribute rows
join on (evidence_layer, feature_id), because two layers may share an ID token.
"""

from __future__ import annotations

import re
from pathlib import Path

from mining_pipeline.core.spatial import vector_io

#: Columns of an attribute row that say which feature and which source it came from.
ATTRIBUTE_KEYS = (
    "feature_id",
    "evidence_layer",
    "source_raw_input_no",
    "source_raw_filename",
    "source_group",
)


def source_attributes(gdf, schema_columns, bookkeeping) -> list[dict[str, str]]:
    """Row for row, what a fixed evidence schema is about to drop.

    The shared evidence schema cannot widen without changing every layer built on it, so a
    geology polygon's ``unit_code``, ``Lithology`` and ``age`` are projected away. Discarding
    them outright loses the only record of what rock a feature is, so they are relocated: the
    geometry layer keeps its schema and the attributes travel beside it. Everything the source
    declared is kept except the authoring GIS's own ``bookkeeping`` columns; the module cannot
    know which field a geologist will need, and guessing is how ``Lithology`` was once lost.
    """

    schema = {str(name).casefold() for name in schema_columns}
    extras = [
        column
        for column in gdf.columns
        if column != "geometry"
        and str(column).casefold() not in schema
        and str(column).casefold() not in bookkeeping
    ]
    reserved = {key.casefold() for key in ATTRIBUTE_KEYS}
    rows = []
    for row in gdf[extras].to_dict("records") if extras else [{} for _ in range(len(gdf))]:
        values = {}
        for key, value in row.items():
            name = str(key).casefold()
            text = "" if value is None or value != value else str(value).strip()
            values[f"source_{name}" if name in reserved else name] = text
        rows.append(values)
    return rows


class EvidenceLedger:
    """IDs, reconciliation and attribute rows for one run's evidence packages.

    ``tokens`` names each layer's ID token; an ID reads ``<area>-<token>-0001``, with ``BUD``
    as the area when ``area_code`` is None (Buduunkhad, whose IDs predate the other areas).
    """

    def __init__(self, area_code: str | None, tokens: dict[str, str]) -> None:
        self.area_code = area_code
        self.tokens = tokens
        self._next: dict[tuple[str, str], int] = {}
        self._geometry: dict[tuple[str, str], dict[bytes, str]] = {}
        self._records: dict[tuple, dict[str, str]] = {}

    @property
    def attributes(self) -> list[dict[str, str]]:
        return list(self._records.values())

    def attributes_for(self, package: Path) -> list[dict[str, str]]:
        return [row for key, row in self._records.items() if key[0] == str(package)]

    def prefix(self, layer: str) -> str:
        return f"{self.area_code or 'BUD'}-{self.tokens[layer]}"

    def forget(self, package: Path, layer: str) -> None:
        """The layer is about to be rewritten from nothing: number it from 1 again."""

        key = (str(package), layer)
        self._geometry[key] = {}
        self._next[key] = 1
        self._records = {
            signature: row for signature, row in self._records.items() if signature[:2] != key
        }

    def _load(self, package: Path, layer: str) -> tuple[str, str]:
        key = (str(package), layer)
        if key in self._geometry:
            return key
        ids: list[str] = []
        geometry: dict[bytes, str] = {}
        if package.is_file() and layer in vector_io.list_gpkg_layers(package):
            existing = vector_io.read_layer(package, layer)
            if "feature_id" in existing:
                ids = existing["feature_id"].fillna("").astype(str).tolist()
                geometry = dict(zip(existing.geometry.to_wkb(), ids, strict=True))
        pattern = re.compile(re.escape(self.prefix(layer)) + r"-(\d+)$")
        numbers = [int(match.group(1)) for fid in ids if (match := pattern.match(fid))]
        self._next[key] = max(numbers, default=0) + 1
        self._geometry[key] = geometry
        return key

    def admit(self, package: Path, layer: str, features, attributes, *, dedupe: bool = True):
        """``(fresh, repeated)``: the features new to the layer, with IDs, and how many repeated.

        With ``dedupe`` a feature whose geometry is already in the layer is not written again;
        its attributes still join the copy that is. Without it every feature is new (a register
        whose rows are each an occurrence, whatever their coordinates).
        """

        key = self._load(Path(package), layer)
        known = self._geometry[key]
        keep: list[int] = []
        ids: list[str] = []
        for position, signature in enumerate(features.geometry.to_wkb()):
            if dedupe and signature in known:
                fid = known[signature]
            else:
                fid = f"{self.prefix(layer)}-{self._next[key]:04d}"
                self._next[key] += 1
                known.setdefault(signature, fid)
                keep.append(position)
            ids.append(fid)
            self._record(key[0], layer, fid, attributes[position], features.iloc[position])
        fresh = features.iloc[keep].copy()
        fresh["feature_id"] = [ids[position] for position in keep]
        return fresh, len(features) - len(keep)

    def _record(self, package: str, layer: str, fid: str, values: dict[str, str], feature) -> None:
        identity = {key: str(feature.get(key, "") or "") for key in ATTRIBUTE_KEYS[2:]}
        if not any(values.values()) and not any(identity.values()):
            return
        signature = (
            package,
            layer,
            fid,
            tuple(sorted(identity.items())),
            tuple(sorted(values.items())),
        )
        self._records.setdefault(
            signature, {"feature_id": fid, "evidence_layer": layer, **identity, **values}
        )

    @staticmethod
    def validate(package: Path, layers) -> None:
        """Every feature in every layer carries an ID no other feature of its layer carries."""

        problems = []
        for layer in layers:
            ids = vector_io.read_layer(package, layer)["feature_id"].fillna("").astype(str)
            blank = int((ids.str.strip() == "").sum())
            if blank:
                problems.append(f"{layer}: {blank} feature(s) without an ID")
            if ids.duplicated().any():
                problems.append(f"{layer}: repeated ID(s) {sorted(set(ids[ids.duplicated()]))[:5]}")
        if problems:
            raise ValueError("evidence feature IDs are not unique: " + "; ".join(problems))

    def write_attributes(self, package: Path, table: str) -> str | None:
        """Write the attribute rows as an aspatial table joined on (evidence_layer, feature_id),
        refusing a row that would join no feature."""

        attributes = self.attributes_for(package)
        if not attributes:
            return None
        import pandas as pd

        frame = pd.DataFrame(attributes).fillna("")
        written = {
            layer: set(vector_io.read_layer(package, layer)["feature_id"].astype(str))
            for layer in sorted(set(frame["evidence_layer"]))
        }
        orphans = [
            (layer, fid)
            for layer, fid in zip(frame["evidence_layer"], frame["feature_id"], strict=True)
            if fid not in written[layer]
        ]
        if orphans:
            raise ValueError(f"source attribute rows join no evidence feature: {orphans[:5]}")
        leading = list(ATTRIBUTE_KEYS)
        ordered = leading + sorted(name for name in frame.columns if name not in leading)
        vector_io.write_attribute_table(frame[ordered], package, table)
        return table
