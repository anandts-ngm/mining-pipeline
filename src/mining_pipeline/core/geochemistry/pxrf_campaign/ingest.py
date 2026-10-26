"""Resolve configured readings, coordinate crosswalks and reference materials."""

import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from pyproj import Transformer

from mining_pipeline.core.datasets.fingerprints import sha256_file as sha256_of
from mining_pipeline.core.geochemistry import pxrf, qc_controls
from mining_pipeline.core.geochemistry.pxrf_campaign.contracts import (
    CampaignSpec,
    Population,
    Source,
    TableSource,
)
from mining_pipeline.core.geochemistry.pxrf_readers import ControlKind, VantaExport


@dataclass
class PopulationReadings:
    spec: Population
    primary: VantaExport
    qa: VantaExport
    sources: list[dict]


def resolve(spec: CampaignSpec, path: Path) -> Path:
    path = path.expanduser()
    return path.resolve() if path.is_absolute() else (spec.input_root / path).resolve()


def campaign_source_paths(spec: CampaignSpec, population_ids) -> list[Path]:
    """Every file the named populations read, with the campaign's certificates.

    A consumer of a few populations binds exactly these, not the whole campaign's sources.
    """

    wanted = set(population_ids)
    unknown = wanted - {population.id for population in spec.populations}
    if unknown:
        raise ValueError(f"the pXRF campaign has no population(s) {sorted(unknown)}")
    found = []
    for population in spec.populations:
        if population.id not in wanted:
            continue
        found.extend(resolve(spec, source.path) for source in population.sources)
        for declared in (population.control_register, population.reference_samples):
            if declared is not None:
                found.append(resolve(spec, declared.path))
    if spec.certificates is not None:
        found.append(resolve(spec, spec.certificates.path))
    return found


def table(spec: CampaignSpec, source: TableSource) -> pd.DataFrame:
    path = resolve(spec, source.path)
    frame = (
        pd.read_csv(path, header=source.header, encoding="utf-8-sig")
        if path.suffix.lower() == ".csv"
        else pd.read_excel(path, sheet_name=source.sheet, header=source.header)
    )
    missing = set(source.columns.values()) - set(frame.columns)
    if missing:
        raise ValueError(f"{path.name}: missing configured columns {sorted(missing)}")
    return frame.rename(columns={v: k for k, v in source.columns.items()})


def source_record(path: Path, **metadata) -> dict:
    return dict(path=str(path), sha256=sha256_of(path), bytes=path.stat().st_size, **metadata)


def _bound(row, name, factor):
    return float(row[name]) * factor if pd.notna(row.get(name)) else None


def certificates(spec: CampaignSpec) -> tuple[qc_controls.CertifiedValue, ...]:
    from mining_pipeline.core.geochemistry.units import ppm_per_unit

    if spec.certificates is None:
        return ()
    frame = table(spec, spec.certificates)
    records = []
    for row in frame.to_dict("records"):
        code = str(row["code"]).removeprefix(spec.certificate_code_prefix).strip().casefold()
        factor = ppm_per_unit(str(row["unit"]).strip(), accepted={"ppm", "ppb", "%", "wt.%"})
        if factor is None:
            raise ValueError(f"unsupported certificate unit for {code}: {row['unit']!r}")
        value = float(row["value"]) * factor
        bound_flag = str(row.get("bounded", False)).strip().casefold()
        if bound_flag not in {"true", "false", "0", "1", "0.0", "1.0"}:
            raise ValueError(f"invalid certificate bound flag for {code}: {bound_flag}")
        bounded = bound_flag in {"true", "1", "1.0"}
        records.append(
            qc_controls.CertifiedValue(
                code=code,
                element=str(row["element"]),
                value_ppm=None if bounded else value,
                upper_limit_ppm=value if bounded else None,
                low_2sd_ppm=None if bounded else _bound(row, "low", factor),
                high_2sd_ppm=None if bounded else _bound(row, "high", factor),
                certificate=str(row.get("certificate", "")),
            )
        )
    keys = [(r.code, r.element) for r in records]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate certificate element definitions")
    return tuple(records)


def _codes(spec: CampaignSpec, pop: Population) -> dict[str, str]:
    codes = {k.casefold(): v.value for k, v in pop.control_codes.items()}
    if pop.control_register:
        for row in table(spec, pop.control_register).to_dict("records"):
            kind = pop.control_kind_values.get(str(row["kind"]).strip())
            if kind is None or pd.isna(row["code"]):
                continue
            code = str(row["code"]).removeprefix(pop.control_code_prefix).strip().casefold()
            if code in codes and codes[code] != kind.value:
                raise ValueError(f"conflicting control classification for {code}")
            codes[code] = kind.value
    return codes


def _read(spec: CampaignSpec, pop: Population, source: Source, codes: dict[str, str]):
    path = resolve(spec, source.path)
    if source.sheet is not None:
        export = pxrf.read_native_element_table(
            path,
            projected_epsg=source.projected_epsg or spec.epsg,
            native_unit=source.native_unit,
            sheet_name=source.sheet,
            metadata_columns=source.metadata_columns,
            measurement_sheet=source.measurement_sheet,
            blank_below_detection=source.blank_below_detection,
            unmatched_readings=source.unmatched_readings,
        )
    else:
        export = pxrf.read_pxrf(
            path, projected_epsg=source.projected_epsg or spec.epsg, native_unit=source.native_unit
        )
    readings, results = export.readings.copy(), export.results.copy()
    readings["population"] = pop.id
    readings["source_id"] = source.id
    readings["role"] = source.role
    for frame in (readings, results):
        frame["reading_key"] = pop.id + ":" + source.id + ":" + frame.reading_key
    if source.instrument:
        readings["instrument"] = source.instrument
    else:
        readings["instrument"] = readings.instrument_serial.fillna("Unknown").astype(str)
    readings["canonical_sample_id"] = readings.sample_code
    readings["duplicate_of"] = None
    if source.crosswalk_column:
        from mining_pipeline.core.geochemistry.pxrf_readers import without_repeated_headers

        raw = pd.read_excel(path) if path.suffix.lower() != ".csv" else pd.read_csv(path)
        # The readings were read without restated header rows; the crosswalk must drop the
        # same rows or every later sample is matched to its neighbour's identity.
        raw = without_repeated_headers(raw).reset_index(drop=True)
        if len(raw) != len(readings):
            raise ValueError(f"crosswalk row count differs from readings: {path}")
        ids = raw[source.crosswalk_column]
        duplicate = (
            raw[source.crosswalk_status_column] == source.duplicate_status
            if source.crosswalk_status_column
            else pd.Series(False, index=raw.index)
        )
        readings.loc[ids.notna() & ~duplicate, "canonical_sample_id"] = ids[
            ids.notna() & ~duplicate
        ]
        readings.loc[duplicate, "duplicate_of"] = ids[duplicate]
        readings.loc[duplicate, "control_kind"] = ControlKind.FIELD_DUPLICATE.value
    readings["code"] = readings.sample_code.map(
        lambda value: pop.control_aliases.get(
            str(value).strip().casefold(), str(value).strip().casefold()
        )
    )
    mapped = readings.code.map(codes)
    readings.loc[mapped.notna(), "control_kind"] = mapped[mapped.notna()]
    if pop.duplicate_parent_pattern:
        duplicate = readings.control_kind == ControlKind.FIELD_DUPLICATE.value
        for index, name in readings.loc[duplicate, "sample_code"].items():
            if re.search(pop.duplicate_parent_pattern, str(name)):
                readings.loc[index, "duplicate_of"] = re.sub(
                    pop.duplicate_parent_pattern, pop.duplicate_parent_replacement, str(name)
                )
    unlabelled = readings.canonical_sample_id.isna()
    readings.loc[unlabelled, "canonical_sample_id"] = readings.loc[unlabelled, "reading_key"]
    readings["sample_id_recorded"] = ~unlabelled
    geographic = readings.coordinate_source == "latitude_longitude"
    projected = readings.coordinate_source == "easting_northing"
    if source.projected_epsg and source.projected_epsg != spec.epsg and projected.any():
        transform = Transformer.from_crs(source.projected_epsg, spec.epsg, always_xy=True)
        e, n = transform.transform(
            readings.loc[projected, "easting"], readings.loc[projected, "northing"]
        )
        readings.loc[projected, "easting"] = e
        readings.loc[projected, "northing"] = n
    if geographic.any():
        transform = Transformer.from_crs(4326, spec.epsg, always_xy=True)
        e, n = transform.transform(
            readings.loc[geographic, "longitude"], readings.loc[geographic, "latitude"]
        )
        readings.loc[geographic, "easting"] = e
        readings.loc[geographic, "northing"] = n
    readings["identity"] = readings.apply(
        lambda row: pxrf.acquisition_identity(
            row, fallback=str(row.reading_key).removeprefix(f"{pop.id}:{source.id}:")
        ),
        axis=1,
    )
    return VantaExport(path, readings, results)


def _select(spec: CampaignSpec, source: Source, export: VantaExport) -> tuple[VantaExport, dict]:
    """The readings a source selects, and the record of those it leaves out.

    A reading left out must be taken by a sibling source selecting on the same field of the
    same table, or be declared with its reason: otherwise it would silently belong to no
    population.
    """

    if not source.select:
        return export, {}
    ((field, values),) = source.select.items()
    readings = export.readings
    if field not in readings.columns:
        raise ValueError(f"source {source.id} selects on {field!r}, which its readings lack")
    siblings = {
        value
        for population in spec.populations
        for other in population.sources
        if other.selection_group() == source.selection_group()
        for value in other.select[field]
    }
    text = readings[field].astype("string").str.strip()
    chosen = text.isin(values).fillna(False).astype(bool)
    elsewhere = text.isin(siblings).fillna(False).astype(bool) & ~chosen
    orphan = ~chosen & ~elsewhere
    samples = readings["sample_code"].astype("string").fillna("<no sample id>")
    declared = samples.isin(list(source.unselected_readings))
    if (orphan & ~declared).any():
        named = sorted(set(samples[orphan & ~declared]))
        raise ValueError(
            f"source {source.id}: {int((orphan & ~declared).sum())} reading(s) whose {field} no "
            f"source selects ({named[:5]}); select them or declare each with its reason"
        )
    stale = sorted(set(source.unselected_readings) - set(samples[orphan]))
    if stale:
        raise ValueError(f"source {source.id} declares as unselected readings it does not: {stale}")
    if not chosen.any():
        raise ValueError(f"source {source.id} selects none of its readings")
    kept = readings[chosen].reset_index(drop=True)
    record = {
        "selected_readings": int(chosen.sum()),
        "left_to_other_sources": text[elsewhere].value_counts().sort_index().to_dict(),
        "declared_unselected": sorted(samples[orphan]),
    }
    results = export.results[export.results.reading_key.isin(kept.reading_key)]
    return VantaExport(export.source, kept, results.reset_index(drop=True)), record


def _same_values(left, right) -> bool:
    columns = ["concentration_ppm", "error_1s_ppm", "detection_limit_ppm", "censored", "missing"]
    columns.extend(
        c
        for c in ("reported_value", "reported_below_detection")
        if c in left.columns and c in right.columns
    )
    a, b = left.set_index("element").sort_index(), right.set_index("element").sort_index()
    return (
        a.index.is_unique
        and b.index.is_unique
        and a.index.equals(b.index)
        and bool(
            np.isclose(
                a[columns].to_numpy(dtype=float),
                b[columns].to_numpy(dtype=float),
                equal_nan=True,
                rtol=1e-12,
                atol=1e-12,
            ).all()
        )
    )


def _combine(exports: list[VantaExport]) -> VantaExport:
    readings = pd.concat([e.readings for e in exports], ignore_index=True)
    results = pd.concat([e.results for e in exports], ignore_index=True)
    keep = []
    for _, group in readings.groupby("identity", sort=False):
        first = group.iloc[0]
        values = results[results.reading_key == first.reading_key]
        for row in group.iloc[1:].itertuples():
            if not _same_values(values, results[results.reading_key == row.reading_key]):
                raise ValueError(f"conflicting re-export of reading {row.identity}")
            if (
                first.canonical_sample_id != row.canonical_sample_id
                or first.control_kind != row.control_kind
            ):
                raise ValueError(f"conflicting re-export identity: {row.identity}")
        located = group[group.coordinate_source != "none"]
        if len(located) > 1 and not np.allclose(
            located[["easting", "northing"]],
            located[["easting", "northing"]].iloc[0],
            rtol=0,
            atol=0.01,
        ):
            raise ValueError(f"conflicting re-export coordinates: {first.identity}")
        keep.append((located.iloc[0] if len(located) else first).reading_key)
    return VantaExport(
        exports[0].source,
        readings[readings.reading_key.isin(keep)].reset_index(drop=True),
        results[results.reading_key.isin(keep)].reset_index(drop=True),
    )


def read_population(spec: CampaignSpec, pop: Population) -> PopulationReadings:
    codes = _codes(spec, pop)
    read = {s.id: _read(spec, pop, s, codes) for s in pop.sources}
    selections = {s.id: _select(spec, s, read[s.id]) for s in pop.sources}
    exports = {sid: selected for sid, (selected, _) in selections.items()}
    primary = _combine([exports[s.id] for s in pop.sources if s.role == "primary"])
    qa_sources = [exports[s.id] for s in pop.sources if s.role == "qa"]
    qa = _combine(qa_sources) if qa_sources else primary
    records = []
    for source in pop.sources:
        export = exports[source.id]
        record = source_record(
            resolve(spec, source.path),
            id=source.id,
            population=pop.id,
            role=source.role,
            readings=len(export.readings),
            sheet=source.sheet,
            native_unit=source.native_unit,
            unit_basis=source.unit_basis,
        )
        if source.measurement_sheet:
            completed = read[source.id].readings["measurement_records"]
            record["measurement"] = {
                "sheet": source.measurement_sheet,
                "matched_results": int(completed.notna().sum()),
                "declared_unmatched": dict(source.unmatched_readings),
            }
        if source.blank_below_detection:
            record["blank_below_detection"] = {
                "elements": list(source.blank_below_detection),
                "basis": source.blank_basis,
            }
        if source.select:
            record["selection"] = {
                "select": {field: list(values) for field, values in source.select.items()},
                "basis": source.select_basis,
                **selections[source.id][1],
            }
        if source.role == "subset":
            target = primary.readings.set_index("identity")
            for row in export.readings.itertuples():
                if row.identity not in target.index:
                    raise ValueError(
                        f"subset contains an additional reading: {source.id} {row.identity}"
                    )
                key = target.loc[str(row.identity), "reading_key"]
                if not _same_values(
                    export.results[export.results.reading_key == row.reading_key],
                    primary.results[primary.results.reading_key == key],
                ):
                    raise ValueError(f"subset values differ: {source.id} {row.identity}")
            record["values_verified_against_primary"] = True
        records.append(record)
    if pop.control_register:
        records.append(
            source_record(
                resolve(spec, pop.control_register.path), role="control_register", population=pop.id
            )
        )
    return PopulationReadings(pop, primary, qa, records)
