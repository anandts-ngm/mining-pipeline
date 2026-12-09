"""The 2.5-D DC/IP sections and joint 3-D models of finished ``ip.process`` runs, read for the
IP package.

The package draws what each run wrote and recalculates nothing: the model cells, the fitted
readings, the run's DOI indices and threshold, its chargeable threshold, its inversion bounds and
its records of the line, the fits and the readings set aside; for a joint 3-D model, its model
cells, its depth slices, the footprints of its shells and its records of the fit. Every file is
read as it lies in the run. A GeoPackage in a run is opened immutable, because opening one
otherwise can create files beside it; the stations the package needs are in each section's
metadata.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .contracts import (
    IP3D_CLASS_SCOPE,
    IP3D_CONDUCTOR_SCOPE,
    IP3D_RESISTOR_SCOPE,
    IP3D_SCOPE,
    chargeability_views,
)

__all__ = [
    "PackageLine",
    "PackageVolume",
    "line_order",
    "line_reciprocity",
    "read_footprints",
    "read_runs",
    "read_volumes",
    "sample_volume",
]


@dataclass
class PackageLine:
    """One inverted line of one run, with what the run recorded about it.

    ``cells`` are the model's core cells; ``stations`` the line's located stations in the
    package's CRS (``station_m``, ``easting``, ``northing``, ``elevation_m``), sorted along the
    line; ``electrode_from`` and ``electrode_to`` the first and last electrode of the readings
    the chargeability fit used; ``bounds`` the inversion bounds the fits recorded
    (``model_support.member_bounds``), or ``None``; ``reciprocity`` the line's own readings with
    a measured DC reciprocal (:func:`line_reciprocity`), empty where the run kept no per-reading
    table.
    """

    line_id: str
    run_id: str
    run: Path
    metadata: dict[str, Any]
    cells: pd.DataFrame
    readings: pd.DataFrame
    stations: pd.DataFrame
    electrode_from: float
    electrode_to: float
    bounds: Any
    doi_threshold: float
    chargeable_mv_v: float
    support: dict[str, Any]
    repeats: list[dict[str, Any]]
    reciprocity: dict[str, Any]
    files: list[Path] = field(default_factory=list)

    @property
    def trace(self):
        from shapely.geometry import LineString

        return LineString(np.c_[self.stations.easting, self.stations.northing])

    @property
    def length_m(self) -> float:
        return float(self.trace.length)

    def admitted(self, quantity: str) -> np.ndarray:
        """Cells inside the run's own DOI for ``quantity`` (``ip`` or ``dc``): its judged index at
        or below the run's threshold, the rule the run's class section applies."""

        from mining_pipeline.core.ip.section_products import doi_constrained

        return doi_constrained(self.cells, self.doi_threshold, quantities=(quantity,))


def read_runs(runs, epsg: int) -> list[PackageLine]:
    """Every inverted line of the sealed ``ip.process`` runs in ``runs`` (their scientific
    folders), run by run in the order given and each run's lines in the order of their numbers
    (Line-2 before Line-10). A line inverted by two of the runs is refused: the package would
    not know which model to draw."""

    lines: list[PackageLine] = []
    for run in runs:
        lines += read_run(Path(run), epsg)
    seen: dict[str, str] = {}
    for line in lines:
        if line.line_id in seen:
            raise ValueError(
                f"line {line.line_id} is inverted by both {seen[line.line_id]} and {line.run_id}"
            )
        seen[line.line_id] = line.run_id
    return lines


def line_order(line_id: str) -> tuple[Any, ...]:
    """A line id's sort key with its numbers read as numbers, so Line-2 comes before Line-10.
    Splitting on the digits alternates text and number, so two keys compare like with like."""

    return tuple(
        int(part) if index % 2 else part.casefold()
        for index, part in enumerate(re.split(r"(\d+)", line_id))
    )


def read_run(run: Path, epsg: int) -> list[PackageLine]:
    """The inverted lines of one run, read from its verified 2.5-D collection."""

    from mining_pipeline.core.ip.model_support import (
        chargeability_electrode_span,
        member_bounds,
        recorded_doi_threshold,
    )
    from mining_pipeline.core.ip.storage import MANIFEST, verify_collection

    scope = run / "inversion" / "IP_2D"
    if not (scope / MANIFEST).is_file():
        raise ValueError(f"{run} holds no 2.5-D IP sections ({MANIFEST})")
    collection = verify_collection(scope)
    prefix = str(collection["prefix"])
    wanted = {str(line_id) for line_id in collection["line_ids"]}
    support_path = run / f"{prefix}_Phase11_IP_Line_Support_v01.json"
    support = _json(support_path) if support_path.is_file() else {}
    records = {str(item["line_id"]): item for item in support.get("lines", [])}
    readings_path = run / f"{prefix}_IP_Observations_QC.csv"
    reciprocity = line_reciprocity(readings_path) if readings_path.is_file() else {}
    parts = run.parts
    run_id = parts[parts.index("runs") + 1] if "runs" in parts[:-1] else run.name
    lines = []
    for name in sorted(collection["files"]):
        if not name.endswith("_Metadata_v01.json"):
            continue
        metadata_path = scope / name
        metadata = _json(metadata_path)
        line_id = str(metadata.get("line_id", ""))
        if line_id not in wanted:
            continue
        stem = str(metadata_path).removesuffix("_Metadata_v01.json")
        model_path, data_path = Path(f"{stem}_Model_v01.parquet"), Path(f"{stem}_Data_v01.parquet")
        cells = pd.read_parquet(model_path)
        cells = cells[cells.in_core.astype(bool)].reset_index(drop=True)
        readings = pd.read_parquet(data_path)
        threshold = recorded_doi_threshold(metadata)
        if threshold is None:
            raise ValueError(f"{line_id} in {run_id} records no DOI threshold")
        classes = metadata.get("class_section") or {}
        chargeable = classes.get("chargeable_threshold_mv_v")
        if chargeable is None:
            chargeable = (metadata.get("chargeable_zones") or {}).get("threshold_mv_v")
        span = chargeability_electrode_span(readings)
        lines.append(
            PackageLine(
                line_id=line_id,
                run_id=run_id,
                run=run,
                metadata=metadata,
                cells=cells,
                readings=readings,
                stations=_stations(metadata, epsg, run_id),
                electrode_from=span[0],
                electrode_to=span[1],
                bounds=member_bounds({"dc_fit": metadata.get("dc"), "ip_fit": metadata.get("ip")}),
                doi_threshold=threshold,
                chargeable_mv_v=float(chargeable) if chargeable is not None else float("nan"),
                support=records.get(line_id, {}),
                repeats=[r for r in support.get("repeats", []) if str(r.get("line_id")) == line_id],
                reciprocity=reciprocity.get(line_id, {}),
                files=[
                    path
                    for path in (
                        scope / MANIFEST,
                        metadata_path,
                        model_path,
                        data_path,
                        support_path,
                        readings_path,
                    )
                    if path.is_file()
                ],
            )
        )
    found = {line.line_id for line in lines}
    if found != wanted:
        raise ValueError(f"{run_id}: no section metadata for {sorted(wanted - found)}")
    return sorted(lines, key=lambda line: line_order(line.line_id))


def _stations(metadata: dict[str, Any], epsg: int, run_id: str) -> pd.DataFrame:
    """The line's located stations in ``epsg``; stations in a CRS the section does not declare
    are refused rather than placed by assumption."""

    from pyproj import CRS, Transformer

    frame = pd.DataFrame(metadata.get("stations") or [])
    if not len(frame):
        raise ValueError(f"{metadata.get('line_id')} in {run_id} records no located stations")
    crs = metadata.get("station_crs")
    if not crs:
        raise ValueError(f"{metadata.get('line_id')} in {run_id} declares no station CRS")
    easting, northing = frame.easting.to_numpy(float), frame.northing.to_numpy(float)
    source, target = CRS.from_user_input(crs), CRS.from_epsg(epsg)
    if source != target:
        easting, northing = Transformer.from_crs(source, target, always_xy=True).transform(
            easting, northing
        )
    return (
        pd.DataFrame(
            {
                "station_m": frame.station_m.to_numpy(float),
                "easting": np.asarray(easting, float),
                "northing": np.asarray(northing, float),
                "elevation_m": frame.elevation_m.to_numpy(float),
            }
        )
        .sort_values("station_m")
        .reset_index(drop=True)
    )


def _json(path: Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def line_reciprocity(path: Path) -> dict[str, dict[str, Any]]:
    """Per line, its readings with a measured DC reciprocal and their relative errors, from a
    run's per-reading QC table (``products.ip`` writes it with ``reciprocity.reciprocal_diagnostics``
    columns). The run's ``IP_Reciprocity.json`` counts every line of the run together, so it
    cannot stand beside one line."""

    columns = ("line_id", "has_dc_reciprocal", "dc_reciprocal_relative_error")
    frame = pd.read_csv(path, usecols=lambda name: name in columns)
    if set(columns) - set(frame.columns):
        return {}
    found: dict[str, dict[str, Any]] = {}
    for line_id, group in frame.groupby(frame["line_id"].astype(str), sort=False):
        paired = group["has_dc_reciprocal"].astype(str).str.casefold().eq("true").to_numpy()
        errors = group["dc_reciprocal_relative_error"].to_numpy(float)[paired]
        errors = errors[np.isfinite(errors)]
        found[str(line_id)] = {
            "paired_observations": int(paired.sum()),
            "observations": len(group),
            "median_relative_error": float(np.median(errors)) if errors.size else None,
            "p95_relative_error": float(np.percentile(errors, 95)) if errors.size else None,
        }
    return found


#: The 3-D model's quantities a package and the model check draw and read, each read under the
#: first name its model holds: chargeability and resistivity, and the DOI index each is judged
#: by. The judged index (``doi_ip_index``, ``doi_dc_index``: the reference pair where a usable
#: pair exists, otherwise the sensitivity DOI) comes first, as the view's solids, the body
#: inventory and the depth slices read it, so a section and a slice of one model draw one DOI;
#: the sensitivity index is read only from a model that records no judged one.
VOLUME_FIELDS = {
    "chargeability": ("chargeability_mv_v",),
    "resistivity": ("resistivity_ohm_m",),
    "doi_ip": ("doi_ip_index", "sensitivity_doi_ip_index"),
    "doi_dc": ("doi_dc_index", "sensitivity_doi_dc_index"),
}
#: The depth-slice rasters a 3-D run writes, by the quantity they hold.
VOLUME_SLICES = {
    "Chargeability": "chargeability",
    "Resistivity": "resistivity",
    "DOI_IP": "doi_ip",
    "DOI_DC": "doi_dc",
}
#: The GeoPackage a 3-D run writes of each of its body sets' shell outlines in plan, one per
#: connected body, by the set's scope: its chargeability shells, and beside them its conductor
#: shells (runs since 6 November 2026), its resistor shells (since 9 November 2026) and its
#: chargeable ground split by the resistivity (since 11 November 2026). A model with more than
#: one chargeability fit writes each fit's chargeability shells under the fit's own scope; a
#: package volume holds them under ``IP3D_SCOPE``.
FOOTPRINTS = {
    scope: f"{scope}_Inversion_Body_Footprints_v01.gpkg"
    for scope in (IP3D_SCOPE, IP3D_CONDUCTOR_SCOPE, IP3D_RESISTOR_SCOPE, IP3D_CLASS_SCOPE)
}


@dataclass
class PackageVolume:
    """One chargeability fit of a joint 3-D DC/IP model of several lines (the ``IP_3D`` scope
    of an ``ip.process`` run), with the model's one resistivity.

    ``model`` is its cell model, ``slices`` its depth slices (depth below ground in metres to the
    raster of each quantity: the fit's chargeability and IP DOI, the model's resistivity and DC
    DOI), ``chargeable_mv_v`` the fit's threshold, ``weak_mv_v`` its weakly chargeable threshold
    (NaN for a run written before 20 November 2026, which recorded none) and ``doi_threshold``
    the DOI index level it judges by; ``metadata`` is the fit's record (``contracts.chargeability_views``).
    ``footprints`` holds the GeoPackage of each body set's shell outlines in plan by the set's
    scope (``FOOTPRINTS``), where the run wrote one: the fit's own chargeability shells, and,
    with the first fit only, the resistivity's sets and the class shells, so each is drawn once.
    ``resistivity_only`` are the lines whose chargeability this fit does not hold, and
    ``unfitted`` those the run inverted for resistivity alone. A model of one fit is one volume,
    as before; ``fit`` numbers the fit, ``fits`` counts them and ``scope`` names its shells.
    """

    run_id: str
    run: Path
    metadata: dict[str, Any]
    model: Path
    lines: tuple[str, ...]
    chargeable_mv_v: float
    doi_threshold: float
    slices: dict[float, dict[str, Path]]
    files: list[Path] = field(default_factory=list)
    footprints: dict[str, Path] = field(default_factory=dict)
    resistivity_only: tuple[str, ...] = ()
    unfitted: tuple[str, ...] = ()
    fit: int = 1
    fits: int = 1
    scope: str = IP3D_SCOPE
    weak_mv_v: float = float("nan")

    @property
    def chargeability_lines(self) -> tuple[str, ...]:
        """The lines whose chargeability this fit was fitted to."""

        return tuple(line for line in self.lines if line not in self.resistivity_only)

    @property
    def key(self) -> str:
        """What tells volumes apart: the run, with the scope of any fit after its first."""

        return self.run_id if self.scope == IP3D_SCOPE else f"{self.run_id} {self.scope}"

    def owns(self, line_id: str) -> bool:
        """Whether the line's 3-D model is drawn with this fit: a line whose chargeability it
        holds, and with the first fit a line no fit holds."""

        return line_id in self.chargeability_lines or (self.fit == 1 and line_id in self.unfitted)

    def chargeability_of(self, line_id: str) -> str:
        """How the line's receiver defines its chargeability, as the run recorded it."""

        return next(
            (
                str(record.get("chargeability") or "")
                for record in self.metadata.get("lines") or ()
                if str(record.get("line_id")) == line_id
            ),
            "",
        )


def read_volumes(run: Path) -> list[PackageVolume]:
    """The joint 3-D model of one run, one volume per chargeability fit, read from its verified
    3-D collection."""

    import re

    from mining_pipeline.core.ip.storage import MANIFEST, verify_collection

    run = Path(run)
    scope = run / "inversion" / "IP_3D"
    if not (scope / MANIFEST).is_file():
        raise ValueError(f"{run} holds no joint 3-D IP model ({MANIFEST})")
    collection = verify_collection(scope)
    metadata = _json(scope / "IP_3D_Inversion_Metadata_v01.json")
    model = scope / "IP_3D_Chargeability_Model_v01.vtu"
    by_scope: dict[str, dict[float, dict[str, Path]]] = {}
    for name in collection["files"]:
        found = re.fullmatch(r"(IP_3D(?:_\d+)?)_([A-Za-z_]+?)_Depth_(\d+)m_v01\.tif", name)
        if found and found.group(2) in VOLUME_SLICES:
            depth = float(found.group(3))
            held = by_scope.setdefault(found.group(1), {}).setdefault(depth, {})
            held[VOLUME_SLICES[found.group(2)]] = scope / name
    doi = (metadata.get("depth_of_investigation") or {}).get("threshold")
    if doi is None:
        raise ValueError(f"{run} records no DOI threshold for its 3-D model")
    parts = run.parts
    run_id = parts[parts.index("runs") + 1] if "runs" in parts[:-1] else run.name
    lines = tuple(str(line_id) for line_id in collection["line_ids"])
    views = chargeability_views(metadata)
    shared = by_scope.get(IP3D_SCOPE, {})
    volumes = []
    for view in views:
        own_scope = str(view["chargeability_scope"])
        number = int(view["chargeability_group"])
        own = by_scope.get(own_scope, {})
        slices = {
            depth: {
                **{
                    k: v for k, v in shared.get(depth, {}).items() if k in ("resistivity", "doi_dc")
                },
                **{k: v for k, v in own.get(depth, {}).items() if k in ("chargeability", "doi_ip")},
            }
            for depth in sorted(set(shared) | set(own))
        }
        names = {IP3D_SCOPE: f"{own_scope}_Inversion_Body_Footprints_v01.gpkg"}
        if number == 1:
            names.update({key: name for key, name in FOOTPRINTS.items() if key != IP3D_SCOPE})
        footprints = {
            body_set: scope / name
            for body_set, name in names.items()
            if name in collection["files"]
        }
        unfitted = tuple(str(line) for line in metadata.get("resistivity_only_lines") or ())
        # A record without its lines' records inverted every line's chargeability but those it
        # names as resistivity only.
        records = view.get("lines") or ()
        inverted = (
            {
                str(line["line_id"])
                for line in records
                if line.get("chargeability_inverted") is not False
            }
            if records
            else set(lines) - set(unfitted)
        )
        threshold = view.get("chargeable_threshold_mv_v")
        weak = view.get("weakly_chargeable_threshold_mv_v")
        volumes.append(
            PackageVolume(
                run_id=run_id,
                run=run,
                metadata=view,
                model=model,
                lines=lines,
                chargeable_mv_v=float(threshold) if threshold is not None else float("nan"),
                doi_threshold=float(doi),
                slices=slices,
                files=[
                    scope / MANIFEST,
                    scope / "IP_3D_Inversion_Metadata_v01.json",
                    model,
                    *footprints.values(),
                ],
                footprints=footprints,
                resistivity_only=tuple(line for line in lines if line not in inverted),
                unfitted=unfitted,
                fit=number,
                fits=len(views),
                scope=own_scope,
                weak_mv_v=float(weak) if weak is not None else float("nan"),
            )
        )
    return volumes


def read_footprints(volume: PackageVolume, epsg: int, *, scope: str = IP3D_SCOPE):
    """The outlines in plan of the shells of one body set the 3-D run drew, in ``epsg``, as the
    run wrote them: by ``scope``, its chargeability shells, its conductor shells or its resistor
    shells; ``None`` where it wrote none. A layer that declares no CRS is refused, and the sealed
    run's GeoPackage is opened immutable (``vector_io.read_layer_in``).
    """

    from mining_pipeline.core.spatial.vector_io import read_layer_in

    path = volume.footprints.get(scope)
    if path is None:
        return None
    return read_layer_in(path, None, epsg)


def sample_volume(
    volume: PackageVolume, points: np.ndarray, *, cells: bool = False
) -> dict[str, Any]:
    """Each of ``VOLUME_FIELDS`` at ``points`` (easting, northing, elevation): the value of the
    model cell holding each point, NaN where no cell does. Cells are read as inverted, not
    interpolated. With ``cells``, also the number of the cell holding each point (``cell``, -1
    where none does) and the model's cells around the points with each field's value (``around``,
    the model's ``core.spatial.model_cells.CellsAround`` under 0, as ``package_models.sample_cells``
    gives a model's), which a drawing that interpolates between the cells' centres in three
    dimensions needs."""

    import pyvista as pv

    from mining_pipeline.core.spatial.model_cells import cells_around

    mesh = pv.read(volume.model)
    points = np.asarray(points, float).reshape(-1, 3)
    ids = np.asarray(mesh.find_containing_cell(points)) if len(points) else np.zeros(0, int)
    held = ids >= 0
    out: dict[str, Any] = {}
    columns = {}
    for name, candidates in VOLUME_FIELDS.items():
        found = next((key for key in candidates if key in mesh.cell_data), None)
        columns[name] = (
            np.asarray(mesh.cell_data[found], float) if found else np.full(mesh.n_cells, np.nan)
        )
        values = np.full(len(points), np.nan)
        values[held] = columns[name][ids[held]]
        out[name] = values
    if cells:
        out["cell"] = ids.astype(int)
        out["around"] = {0: cells_around(mesh, columns, points[held])}
    return out
