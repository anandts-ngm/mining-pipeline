"""Located samples, labelled with the elements that are actually anomalous in them.

A certificate says what is in a sample; a map says where. Neither alone tells a geologist where
to put the next hammer. This joins the two and screens each element against the population's own
background, so a point on the map carries the elements that stand above that background rather
than the elements that happen to have been measured.

Three decisions carry the geology:

**Which value, when the lab reports an element twice.** The repository's one assay-selection
rule (:func:`core.geochemistry.assay_lab.assay_selection`) decides. Two methods are different
digestions or measurements, not interchangeable readings of one concentration, so without a
declared method preference the element stays unresolved for that sample; the laboratory's own
replicates are QA/QC evidence and never become the value.

**Which threshold.** Background comes from :func:`core.geochem.element_thresholds`, a Tukey fence
on logs, because a percentile promotes a fixed share of any population and would find anomalies
in barren ground. Elements that cannot support a fence are reported as not screened, never as
not anomalous.

**Which elements are worth naming.** A Tukey fence fires on aluminium and calcium as readily as
on copper, and a map labelled with rock-forming majors is unreadable and untrue to the purpose.
Labels are therefore drawn from a pathfinder suite; the full screen is still written out, so
nothing is hidden, but the label names what a geologist would walk towards.

Nothing here re-implements statistics or certificate parsing: values come from
:mod:`core.assay_lab` and thresholds from :mod:`core.geochem`, so the one reader and the one
fence in this project stay the only ones.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - import cost only matters at runtime
    import pandas as pd

__all__ = [
    "PATHFINDER_SUITE",
    "ROCK_FORMING",
    "ElementPoints",
    "element_points",
    "read_sample_locations",
    "resolve_methods",
    "write_element_points",
]

#: Elements worth naming on a target map: ore metals and the pathfinders that trail them.
PATHFINDER_SUITE: tuple[str, ...] = (
    "Au", "Ag", "Cu", "Pb", "Zn", "Mo", "W", "Sn", "Bi", "As", "Sb", "Te", "Se",
    "Co", "Ni", "Cd", "In", "Li", "Be", "Ta", "Nb", "Rb", "Cs", "U", "Th",
    "La", "Ce", "Nd", "Y", "Zr", "Hf", "Ba", "Sr", "Mn", "Cr", "V",
)  # fmt: skip

#: Rock-forming majors. They are screened like everything else and written out, but naming them
#: on a target map says only that one rock differs from another, which the geology map does better.
ROCK_FORMING: frozenset[str] = frozenset({"Si", "Al", "Fe", "Ca", "Mg", "Na", "K", "Ti", "P", "S"})

#: UTM labels the compiled assay workbooks use, mapped to the EPSG code they mean.
_COORDSYS_EPSG: dict[str, int] = {f"UTM_{zone}N": 32600 + zone for zone in range(1, 61)}


@dataclass(frozen=True)
class ElementPoints:
    """Located samples with their anomalous elements, and the screen that produced them."""

    #: One row per located sample: coordinates, per-element ppm, flags, label and scores.
    table: pd.DataFrame
    #: Per element: fence, detections, and why an element could not be screened.
    thresholds: pd.DataFrame
    #: Assayed samples that no location source could place, which are reported, not dropped.
    unlocated: tuple[str, ...]
    #: Located samples that carry no assay at all.
    unassayed: tuple[str, ...]


def resolve_methods(results: pd.DataFrame, *, method_by_element=None) -> pd.DataFrame:
    """One value per sample per element, by the repository's single assay-selection rule.

    See :func:`core.geochemistry.assay_lab.assay_selection`: several methods without a declared
    preference leave the element unresolved for that sample, and replicates never become the
    value.
    """

    from mining_pipeline.core.geochemistry import assay_lab

    chosen = assay_lab.selected_assays(results, method_by_element=method_by_element)
    chosen["value_ppm"] = chosen["value_ppm"].astype(float)
    return chosen


def read_sample_locations(paths, *, target_epsg: int) -> pd.DataFrame:
    """Sample coordinates from the sources that hold them, as one frame.

    Two shapes are read: a sampling database written by the phases, whose point layer carries the
    geometry, and the contractor's compiled assay workbooks, which carry ``EASTING``/``NORTHING``
    beside a ``COORDSYS`` label. The workbooks are read for their coordinates only - the values
    come from the laboratory's own certificates, never from a compilation of them.

    A workbook whose ``COORDSYS`` is not the project's own is refused rather than assumed, since
    a silent zone mismatch puts samples hundreds of kilometres from where they were taken.
    """

    import geopandas as gpd
    import pandas as pd

    rows: list[pd.DataFrame] = []
    for path in [Path(p) for p in paths]:
        if not path.is_file():
            continue
        if path.suffix.casefold() == ".gpkg":
            from mining_pipeline.core.spatial import vector_io

            for layer in vector_io.layer_names(path):
                frame = gpd.read_file(path, layer=layer)
                if frame.empty or "sample_id" not in frame.columns:
                    continue
                if frame.crs is not None and frame.crs.to_epsg() != target_epsg:
                    frame = frame.to_crs(epsg=target_epsg)
                points = frame.geometry.representative_point()
                rows.append(
                    pd.DataFrame(
                        {
                            "sample_id": frame["sample_id"].astype(str).str.strip(),
                            "easting": points.x.to_numpy(float),
                            "northing": points.y.to_numpy(float),
                            "elevation_m": pd.to_numeric(
                                frame.get("elevation", pd.Series(index=frame.index, dtype=float)),
                                errors="coerce",
                            ).to_numpy(float),
                            "sample_type": frame.get("mode", "rock chip"),
                            "lithology": frame.get("lithology"),
                            "location_source": path.name,
                        }
                    )
                )
            continue
        if path.suffix.casefold() not in {".xlsx", ".xls"}:
            continue
        sheet = pd.read_excel(path)
        columns = {str(c).strip().upper(): c for c in sheet.columns}
        if not {"SAMPLE_ID", "EASTING", "NORTHING"} <= set(columns):
            continue
        declared = {
            str(v).strip().upper()
            for v in sheet.get(columns.get("COORDSYS", ""), [])
            if str(v).strip()
        }
        for label in declared:
            epsg = _COORDSYS_EPSG.get(label)
            if epsg is None or epsg != target_epsg:
                raise ValueError(
                    f"{path.name} declares coordinates as {label}, which is not the project's "
                    f"EPSG:{target_epsg}; convert them before joining rather than assuming"
                )
        rows.append(
            pd.DataFrame(
                {
                    "sample_id": sheet[columns["SAMPLE_ID"]].astype(str).str.strip(),
                    "easting": pd.to_numeric(sheet[columns["EASTING"]], errors="coerce"),
                    "northing": pd.to_numeric(sheet[columns["NORTHING"]], errors="coerce"),
                    "elevation_m": pd.to_numeric(
                        sheet.get(columns.get("HEIGHT", ""), pd.Series(dtype=float)),
                        errors="coerce",
                    ),
                    "sample_type": sheet.get(columns.get("SAMPLE_TYPE", ""), "unknown"),
                    "lithology": sheet.get(columns.get("ROCK_TYPE", "")),
                    "location_source": path.name,
                }
            )
        )
    if not rows:
        return pd.DataFrame(
            columns=[
                "sample_id",
                "easting",
                "northing",
                "elevation_m",
                "sample_type",
                "lithology",
                "location_source",
            ]  # fmt: skip
        )
    located = pd.concat(rows, ignore_index=True)
    located = located.dropna(subset=["easting", "northing"])
    # A sample placed by two sources keeps the first; the phases' own database is passed first.
    return located.drop_duplicates("sample_id", keep="first").reset_index(drop=True)


def _format_ppm(value: float) -> str:
    if value >= 1000:
        return f"{value:,.0f}"
    if value >= 10:
        return f"{value:.0f}"
    if value >= 1:
        return f"{value:.1f}"
    return f"{value:.3f}"


def element_points(
    results: pd.DataFrame,
    located: pd.DataFrame,
    *,
    suite: tuple[str, ...] = PATHFINDER_SUITE,
    label_limit: int = 4,
) -> ElementPoints:
    """Screen every element, label each located sample with the ones that stand above background.

    ``enrichment`` is the value divided by its element's fence, so it compares across elements
    that differ by orders of magnitude - gold at 0.1 ppm and copper at 7,450 ppm are both three
    times their own background, and a target map has to be able to say so.

    ``anomaly_strength`` sums the log enrichments rather than averaging them, so that breadth
    counts. A mean ranks a lone strong element above a sample carrying gold, copper, cadmium and
    uranium together, which inverts what makes a target worth walking to: one element above its
    fence can be a single odd grain, while several elements of one association above theirs is a
    system. Summing still rewards a single very strong hit, because a hundredfold element
    contributes as much as five threefold ones.
    """

    import numpy as np
    import pandas as pd

    from mining_pipeline.core.geochemistry import geochem

    chosen = resolve_methods(results)
    thresholds = geochem.element_thresholds(chosen)
    fences = {row.element: row.fence_ppm for row in thresholds.itertuples() if row.usable}

    values = chosen.pivot(index="sample_id", columns="element", values="value_ppm")
    censored = (
        chosen.pivot(index="sample_id", columns="element", values="censored")
        .fillna(True)
        .astype(bool)
    )
    wide = values.add_suffix("_ppm")
    wide = geochem.flag_anomalies(wide, thresholds)

    # Enrichment over the fence, for the suite only, and only where the value is a measurement.
    named = [e for e in suite if e in fences and e not in ROCK_FORMING]
    enrichment = pd.DataFrame(index=values.index, dtype=float)
    for element in named:
        fence = float(fences[element])
        if not np.isfinite(fence) or fence <= 0.0:
            continue
        column = values[element].astype(float)
        ratio = column / fence
        enrichment[element] = ratio.where(~censored[element] & column.notna() & (ratio > 1.0))

    labels: list[str] = []
    counts: list[int] = []
    tops: list[str | None] = []
    top_values: list[float | None] = []
    strength: list[float] = []
    for sample in values.index:
        row = enrichment.loc[sample].dropna().sort_values(ascending=False)
        counts.append(int(len(row)))
        if len(row):
            parts = [
                f"{element} {_format_ppm(float(values.loc[sample, element]))}"
                for element in row.index[:label_limit]
            ]
            extra = len(row) - label_limit
            labels.append(", ".join(parts) + (f" +{extra}" if extra > 0 else ""))
            tops.append(str(row.index[0]))
            top_values.append(float(values.loc[sample, row.index[0]]))
            strength.append(float(np.log10(row.to_numpy(float)).sum()))
        else:
            labels.append("")
            tops.append(None)
            top_values.append(None)
            strength.append(0.0)

    summary = pd.DataFrame(
        {
            "sample_id": values.index,
            "elements_found": labels,
            "anomalous_count": counts,
            "top_element": tops,
            "top_element_ppm": top_values,
            "anomaly_strength": strength,
        }
    ).set_index("sample_id")
    wide = summary.join(wide)

    located = located.copy()
    located["sample_id"] = located["sample_id"].astype(str).str.strip()
    table = located.merge(wide.reset_index(), on="sample_id", how="inner")
    assayed = set(wide.index.astype(str))
    placed = set(located["sample_id"])
    return ElementPoints(
        table=table,
        thresholds=thresholds,
        unlocated=tuple(sorted(assayed - placed)),
        unassayed=tuple(sorted(placed - assayed)),
    )


def write_element_points(
    lab_root: Path,
    output_dir: Path,
    *,
    data_prefix: str,
    location_sources,
    target_epsg: int,
    suite: tuple[str, ...] = PATHFINDER_SUITE,
) -> tuple[ElementPoints, tuple[Path, ...]]:
    """Screen every certificate under ``lab_root`` and write the located, labelled points.

    Writes the point layer, the per-sample table, the threshold table that produced the flags,
    and a summary naming what could not be placed. The certificates are never modified: the
    methodology requires the laboratory's bytes as delivered, and this writes a derived view.
    """

    import json

    import geopandas as gpd
    import pandas as pd

    from mining_pipeline.core.geochemistry import assay_lab

    harvest = assay_lab.read_certificates_under(lab_root)
    if not harvest.certificates:
        raise ValueError(f"no SGS certificate found under {lab_root}")
    # Jobs may disagree on an analytical contract for an element this screen never reads, so the
    # tidy rows are concatenated rather than merged through combine_certificates.
    results = pd.concat([c.results for c in harvest.certificates], ignore_index=True)
    located = read_sample_locations(location_sources, target_epsg=target_epsg)
    points = element_points(results, located, suite=suite)

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{data_prefix}_Sample_Elements"
    written: list[Path] = []

    table_path = output_dir / f"{stem}.csv"
    points.table.to_csv(table_path, index=False)
    written.append(table_path)

    thresholds_path = output_dir / f"{stem}_Thresholds.csv"
    points.thresholds.to_csv(thresholds_path, index=False)
    written.append(thresholds_path)

    if len(points.table):
        frame = gpd.GeoDataFrame(  # ty: ignore[no-matching-overload]
            points.table,
            geometry=gpd.points_from_xy(points.table["easting"], points.table["northing"]),
            crs=f"EPSG:{target_epsg}",
        )
        package = output_dir / f"{stem}.gpkg"
        if package.exists():
            package.unlink()
        frame.to_file(package, layer="sample_element_point", driver="GPKG")
        written.append(package)

    screened = points.thresholds[points.thresholds["usable"]]
    document = output_dir / f"{stem}.json"
    document.write_text(
        json.dumps(
            {
                "lab_root": str(lab_root),
                "certificates": [c.source.name for c in harvest.certificates],
                "location_sources": [Path(p).name for p in location_sources],
                "target_epsg": target_epsg,
                "samples_located": int(len(points.table)),
                "samples_anomalous": int((points.table["anomalous_count"] > 0).sum())
                if len(points.table)
                else 0,
                "elements_screened": int(len(screened)),
                "elements_not_screened": {
                    str(row.element): str(row.reason)
                    for row in points.thresholds.itertuples()
                    if not row.usable
                },
                "assayed_but_not_located": list(points.unlocated),
                "located_but_not_assayed": list(points.unassayed),
                "threshold_basis": (
                    "Tukey upper fence on log concentrations, per element, from this campaign's "
                    "own detections; censored readings are excluded from the fence and never "
                    "labelled as found"
                ),
                "label_suite": list(suite),
            },
            indent=2,
            default=str,
        )
        + "\n",
        encoding="utf-8",
    )
    written.append(document)
    return points, tuple(written)
