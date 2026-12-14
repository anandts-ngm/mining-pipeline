"""Choose satellite scenes over an area, list their files, and file downloads into the archive.

The plan starts from the public scene search (``catalogue.search_scenes``). Each scene is
screened for clear cover of the area: from the catalogue's footprint and scene-wide cloud cover
(``estimated_clear``), and for EMIT from the scene's own cloud mask over the area when it has
been fetched (``mask_clear``). The best scenes per product are selected, or exactly the scenes
named. The files of each selected scene, with the size and checksum the catalogue publishes,
come from NASA CMR's UMM-G record or the Copernicus Data Space OData catalogue, which need no
login. Each file's place in the raw archive comes from a declared filing layout.

Filing adds a downloaded, verified file to its archive folder with a provenance record beside
it (``<file>.provenance.json``: url, bytes, SHA-256, what it was verified against). An existing
file with other bytes stops the filing before anything is written; one with the same bytes is
left as it is. A file the archive already holds is downloaded again unless its bytes pass the
catalogue's checks and agree with its filing record (``archive_holding``).
"""

from __future__ import annotations

import csv
import io
import json
import urllib.parse
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, fields
from datetime import UTC, date, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

from mining_pipeline.core.datasets.fingerprints import sha256_and_size
from mining_pipeline.core.intake.add_only import (
    AddOnlyError,
    os_path,
    place,
    write_new_text,
)
from mining_pipeline.core.intake.mapping import portable
from mining_pipeline.core.remote_sensing import catalogue, provider_names
from mining_pipeline.core.remote_sensing.catalogue import (
    CatalogueError,
    SceneCandidate,
    SceneSearch,
    Transport,
)
from mining_pipeline.core.remote_sensing.downloads import Fetched, verify_file
from mining_pipeline.strict_json import StrictJSONError, load_json

CMR_UMM_URL = "https://cmr.earthdata.nasa.gov/search/granules.umm_json"
CDSE_ODATA_URL = "https://catalogue.dataspace.copernicus.eu/odata/v1/Products"
CDSE_DOWNLOAD_URL = "https://download.dataspace.copernicus.eu/odata/v1/Products({id})/$value"
PLAN_FILES = ("Acquisition_Plan.json", "Acquisition_Plan.csv")
#: The ASTER GED composite is tiled by whole degrees: every tile over the area is needed, so
#: tiles are complements, not alternatives to choose between.
_COMPLEMENTARY = {"AG100"}
#: Products never ranked on their own: each comes with the selected scene of another product
#: that shares its acquisition (AST_07XT surface reflectance with its L1B, whose thermal bands
#: and geometry the geological mapping still reads).
_COMPANIONS = {"AST_07XT": "AST_L1B"}


class FilingLayout(BaseModel):
    """Archive folders per product, relative to the archive root.

    A folder may use ``{granule}``, ``{collection}``, ``{year}`` (the acquisition's year) and
    ``{filed}`` (the filing date, YYYY-MM-DD).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    format_version: Literal["1.0.0"]
    description: str = ""
    folders: dict[str, str]

    @model_validator(mode="after")
    def _templates(self) -> FilingLayout:
        for product, template in self.folders.items():
            try:
                portable(template.format(granule="g", collection="c", year="2000", filed="d"))
            except (KeyError, IndexError, ValueError) as error:
                raise ValueError(f"filing folder of {product} is not usable: {error}") from error
        return self

    def folder(
        self, product: str, *, granule: str, collection: str, year: str, filed: date
    ) -> PurePosixPath:
        if product not in self.folders:
            raise ValueError(f"the filing layout declares no folder for {product}")
        text = self.folders[product].format(
            granule=granule, collection=collection, year=year, filed=filed.isoformat()
        )
        return portable(text)


def load_layout(path: Path) -> FilingLayout:
    return FilingLayout.model_validate(load_json(Path(path), label=f"filing layout {path}"))


@dataclass(frozen=True)
class Screened:
    scene: SceneCandidate
    #: Footprint share of the area times the clear share of the scene, from the catalogue.
    estimated_clear: float | None
    #: Clear share of the area measured on the scene's own cloud mask (EMIT).
    mask_clear: float | None
    eligible: bool
    selected: bool
    reason: str


def acquisition_key(scene: SceneCandidate) -> tuple[str, ...] | None:
    """EMIT L2A and L2B of one acquisition share the time, orbit and scene numbers."""

    parsed = provider_names.parse(scene.id)
    if parsed is None:
        return None
    return parsed.acquisition[1:] if scene.sensor == "EMIT" else parsed.acquisition


def _estimated(scene: SceneCandidate) -> float | None:
    if scene.area_coverage is None:
        return None
    clear = 1.0 if scene.cloud_cover is None else max(0.0, 1.0 - scene.cloud_cover / 100.0)
    return round(scene.area_coverage * clear, 4)


def _ineligible(
    scene: SceneCandidate, *, max_cloud: float | None, min_coverage: float
) -> str | None:
    if scene.superseded_by:
        return f"a newer processing of this acquisition is listed: {scene.superseded_by}"
    if scene.product not in _COMPLEMENTARY and (
        scene.area_coverage is None or scene.area_coverage < min_coverage
    ):
        return f"covers {scene.area_coverage} of the area, below the minimum {min_coverage}"
    if max_cloud is not None and scene.cloud_cover is not None and scene.cloud_cover > max_cloud:
        return f"scene cloud {scene.cloud_cover:g}% above the maximum {max_cloud:g}%"
    return None


def screen_scenes(
    search: SceneSearch,
    *,
    scene_ids: Sequence[str] = (),
    per_product: int = 1,
    max_cloud: float | None = None,
    min_coverage: float = 0.0,
    mask_clear: Mapping[tuple[str, ...], float] | None = None,
) -> list[Screened]:
    """Every scene of the search with its clear cover, and the ones selected for download.

    Named scenes are selected as named. Otherwise the ``per_product`` eligible scenes with the
    largest clear share of the area are selected per product (measured on the mask where there
    is one), then the least cloudy and newest; every GED tile over the area is selected. An
    EMIT L2B scene brings the L2A granule of its acquisition, whose MASK is its pixel quality,
    and an ASTER L1B scene its AST_07XT surface reflectance.
    """

    if per_product < 1:
        raise ValueError("per_product must be at least 1")
    known = {scene.id for scene in search.scenes}
    missing = [name for name in scene_ids if name not in known]
    if missing:
        raise ValueError(f"scenes not found by the search: {missing}")
    masks = mask_clear or {}
    facts = {}
    for scene in search.scenes:
        key = acquisition_key(scene)
        measured = masks.get(key) if key is not None and scene.sensor == "EMIT" else None
        facts[scene.id] = (
            _estimated(scene),
            measured,
            _ineligible(scene, max_cloud=max_cloud, min_coverage=min_coverage),
        )

    def rank(scene: SceneCandidate):
        estimated, measured, _ = facts[scene.id]
        clear = measured if measured is not None else estimated
        moment = catalogue.acquired_time(scene.acquired)
        return (
            -(clear if clear is not None else -1.0),
            scene.swir_usable is False,
            scene.cloud_cover if scene.cloud_cover is not None else 101.0,
            -(moment.timestamp() if moment else 0.0),
            scene.id,
        )

    selected: dict[str, str] = {}
    if scene_ids:
        selected = dict.fromkeys(scene_ids, "named for download")
    else:
        by_product: dict[str, list[SceneCandidate]] = defaultdict(list)
        for scene in search.scenes:
            if facts[scene.id][2] is None and scene.product not in _COMPANIONS:
                by_product[scene.product].append(scene)
        for product, scenes in by_product.items():
            ranked = sorted(scenes, key=rank)
            chosen = ranked if product in _COMPLEMENTARY else ranked[:per_product]
            for scene in chosen:
                selected[scene.id] = (
                    "a GED tile over the area"
                    if product in _COMPLEMENTARY
                    else f"largest clear share of the area among {len(ranked)} eligible scene(s)"
                )
    for scene in search.scenes:
        if scene.id in selected and scene.product == "EMIT_L2B":
            twin = next(
                (
                    other
                    for other in search.scenes
                    if other.product == "EMIT_L2A"
                    and acquisition_key(other) == acquisition_key(scene)
                    and not other.superseded_by
                ),
                None,
            )
            if twin is not None and twin.id not in selected:
                selected[twin.id] = (
                    f"the L2A granule of {scene.id}: its MASK file is the L2B pixel quality"
                )
    for scene in search.scenes:
        companion = _COMPANIONS.get(scene.product)
        if companion is None or scene.id in selected or scene.superseded_by:
            continue
        parsed = provider_names.parse(scene.id)
        partner = next(
            (
                other.id
                for other in search.scenes
                if other.id in selected
                and other.product == companion
                and parsed is not None
                and (found := provider_names.parse(other.id)) is not None
                and found.acquisition[1:] == parsed.acquisition[1:]
            ),
            None,
        )
        if partner is not None:
            selected[scene.id] = f"the surface reflectance of {partner}, read in its place"
    screened = []
    for scene in search.scenes:
        estimated, measured, why_not = facts[scene.id]
        if scene.id in selected:
            reason = selected[scene.id]
        elif why_not is not None:
            reason = why_not
        elif scene.product in _COMPANIONS:
            reason = f"taken only with the selected {_COMPANIONS[scene.product]} of its acquisition"
        else:
            reason = "ranked below the selected scene(s)" if not scene_ids else "not named"
        screened.append(
            Screened(scene, estimated, measured, why_not is None, scene.id in selected, reason)
        )
    return screened


def emit_mask_candidates(screened: Sequence[Screened], limit: int) -> list[SceneCandidate]:
    """The eligible EMIT L2A scenes whose masks are worth fetching, best by the catalogue first."""

    eligible = [item for item in screened if item.eligible and item.scene.product == "EMIT_L2A"]
    eligible.sort(key=lambda item: -(item.estimated_clear or 0.0))
    return [item.scene for item in eligible[:limit]]


@dataclass(frozen=True)
class PlannedFile:
    scene: str
    product: str
    version: str | None
    collection: str
    catalogue: str
    granule: str
    name: str
    url: str
    size: int | None
    checksum_algorithm: str | None
    checksum: str | None
    #: earthdata or copernicus: the login the archive asks for.
    login: str
    #: Archive-relative folder the file is filed into.
    destination: str
    #: The catalogue request the size and checksum come from.
    catalogue_query: str


@dataclass(frozen=True)
class CatalogueRecord:
    """A granule's UMM-G record, filed as ``<granule>.cmr.json`` beside its files."""

    granule: str
    destination: str
    query: str
    record: dict[str, Any]


def _year(scene: SceneCandidate) -> str:
    moment = catalogue.acquired_time(scene.acquired)
    return str(moment.year) if moment else "undated"


def _cmr_files(
    scene: SceneCandidate, layout: FilingLayout, filed: date, transport: Transport | None
) -> tuple[list[PlannedFile], CatalogueRecord]:
    query = f"{CMR_UMM_URL}?" + urllib.parse.urlencode(
        {
            "short_name": scene.collection,
            "version": scene.version or "",
            "readable_granule_name": scene.id,
        }
    )
    items = catalogue.get_json(query, transport).get("items")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise CatalogueError(f"{scene.id}: CMR returned no single UMM-G record")
    umm = items[0].get("umm")
    if not isinstance(umm, dict):
        raise CatalogueError(f"{scene.id}: the CMR record has no UMM-G body")
    granule = str(umm.get("GranuleUR") or scene.id)
    destination = layout.folder(
        scene.product, granule=granule, collection=scene.collection, year=_year(scene), filed=filed
    ).as_posix()
    archive_info = (umm.get("DataGranule") or {}).get("ArchiveAndDistributionInformation") or []
    published = {
        str(item.get("Name")): item
        for item in archive_info
        if isinstance(item, dict) and item.get("Name")
    }
    urls = [
        str(link.get("URL"))
        for link in umm.get("RelatedUrls") or ()
        if isinstance(link, dict)
        and link.get("Type") == "GET DATA"
        and str(link.get("URL", "")).startswith("https://")
    ]
    files = []
    for url in dict.fromkeys(urls):
        name = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
        info = published.get(name, {})
        size = info.get("SizeInBytes")
        checksum = info.get("Checksum") if isinstance(info.get("Checksum"), dict) else {}
        files.append(
            PlannedFile(
                scene=scene.id,
                product=scene.product,
                version=scene.version,
                collection=scene.collection,
                catalogue="NASA CMR",
                granule=granule,
                name=name,
                url=url,
                size=size if isinstance(size, int) and not isinstance(size, bool) else None,
                checksum_algorithm=checksum.get("Algorithm") or None,
                checksum=checksum.get("Value") or None,
                login="earthdata",
                destination=destination,
                catalogue_query=query,
            )
        )
    if not files:
        raise CatalogueError(f"{scene.id}: the CMR record lists no download link")
    return files, CatalogueRecord(granule, destination, query, umm)


def _cdse_file(
    scene: SceneCandidate, layout: FilingLayout, filed: date, transport: Transport | None
) -> PlannedFile:
    product_name = f"{scene.id}.SAFE"
    query = f"{CDSE_ODATA_URL}?" + urllib.parse.urlencode({"$filter": f"Name eq '{product_name}'"})
    found = catalogue.get_json(query, transport).get("value")
    if not isinstance(found, list) or len(found) != 1 or not isinstance(found[0], dict):
        raise CatalogueError(f"{scene.id}: the CDSE catalogue has no single product of that name")
    item = found[0]
    checksums = {
        str(entry.get("Algorithm", "")).upper(): entry.get("Value")
        for entry in item.get("Checksum") or ()
        if isinstance(entry, dict)
    }
    size = item.get("ContentLength")
    return PlannedFile(
        scene=scene.id,
        product=scene.product,
        version=scene.version,
        collection=scene.collection,
        catalogue="CDSE OData",
        granule=scene.id,
        name=f"{scene.id}.SAFE.zip",
        url=CDSE_DOWNLOAD_URL.format(id=item["Id"]),
        size=size if isinstance(size, int) and not isinstance(size, bool) else None,
        checksum_algorithm="MD5" if checksums.get("MD5") else None,
        checksum=checksums.get("MD5") or None,
        login="copernicus",
        destination=layout.folder(
            scene.product,
            granule=scene.id,
            collection=scene.collection,
            year=_year(scene),
            filed=filed,
        ).as_posix(),
        catalogue_query=query,
    )


def scene_files(
    scenes: Sequence[SceneCandidate],
    layout: FilingLayout,
    *,
    filed: date,
    transport: Transport | None = None,
) -> tuple[list[PlannedFile], list[CatalogueRecord], list[dict[str, str]]]:
    """The files of each scene from its catalogue; a scene that cannot be resolved is an error."""

    files: list[PlannedFile] = []
    records: list[CatalogueRecord] = []
    errors: list[dict[str, str]] = []
    for scene in scenes:
        try:
            if scene.catalogue == "NASA CMR":
                found, record = _cmr_files(scene, layout, filed, transport)
                files.extend(found)
                records.append(record)
            else:
                files.append(_cdse_file(scene, layout, filed, transport))
        except (CatalogueError, ValueError, KeyError, TypeError) as error:
            errors.append({"scene": scene.id, "error": str(error)})
    return files, records, errors


@dataclass(frozen=True)
class AcquisitionPlan:
    search: SceneSearch
    screened: tuple[Screened, ...]
    files: tuple[PlannedFile, ...]
    records: tuple[CatalogueRecord, ...]
    errors: tuple[dict[str, str], ...]
    filed: date
    settings: dict[str, Any]


def plan_acquisition(
    search: SceneSearch,
    screened: Sequence[Screened],
    layout: FilingLayout,
    *,
    filed: date,
    settings: Mapping[str, Any],
    transport: Transport | None = None,
) -> AcquisitionPlan:
    chosen = [item.scene for item in screened if item.selected]
    files, records, errors = scene_files(chosen, layout, filed=filed, transport=transport)
    return AcquisitionPlan(
        search, tuple(screened), tuple(files), tuple(records), tuple(errors), filed, dict(settings)
    )


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def write_plan(plan: AcquisitionPlan, output: Path) -> dict[str, Path]:
    """The plan as JSON (scenes with their screening, files with their destinations) and CSV."""

    output.mkdir(parents=True, exist_ok=True)
    paths = {name: output / name for name in PLAN_FILES}
    document = {
        "format_version": "1.0.0",
        "planned_at": _stamp(datetime.now(UTC)),
        "area": str(plan.search.area.path),
        "dates": {
            "start": plan.search.start.isoformat() if plan.search.start else None,
            "end": plan.search.end.isoformat() if plan.search.end else None,
        },
        "settings": plan.settings,
        "scenes": [
            {
                "id": item.scene.id,
                "product": item.scene.product,
                "acquired": item.scene.acquired,
                "area_coverage": item.scene.area_coverage,
                "cloud_cover": item.scene.cloud_cover,
                "estimated_clear": item.estimated_clear,
                "mask_clear": item.mask_clear,
                "eligible": item.eligible,
                "selected": item.selected,
                "reason": item.reason,
                "notes": list(item.scene.notes),
            }
            for item in plan.screened
        ],
        "files": [asdict(item) for item in plan.files],
        "errors": [*plan.search.errors, *plan.errors],
    }
    paths["Acquisition_Plan.json"].write_text(
        json.dumps(document, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf8"
    )
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=[item.name for item in fields(PlannedFile)])
    writer.writeheader()
    writer.writerows(asdict(item) for item in plan.files)
    paths["Acquisition_Plan.csv"].write_text(buffer.getvalue(), encoding="utf8", newline="")
    return paths


class FilingError(RuntimeError):
    """A download cannot be filed without touching a file the archive already holds."""


def filed_copy(item: PlannedFile, archive_root: Path) -> Path:
    return archive_root.joinpath(*portable(item.destination).parts, item.name)


def _filing_record(path: Path) -> Mapping[Any, Any] | None:
    if not os_path(path).is_file():
        return None
    try:
        record = load_json(os_path(path), label="filing record")
    except StrictJSONError:
        return {}
    return record if isinstance(record, dict) else {}


def archive_holding(item: PlannedFile, archive_root: Path) -> str | None:
    """How the archive's copy of this file is shown to be the catalogue's file, or None.

    A file of the right name and size is not yet the catalogue's file: its bytes must pass the
    check a fresh download passes, and where the archive recorded the file's SHA-256 and granule
    when it filed it, they must still agree. A catalogue checksum is the provider's own evidence
    of identity; without one, only the archive's filing record is, so a copy with neither is not
    held. A copy that is not held is downloaded again, and filing then compares the two byte for
    byte and stops on any difference without touching the archive's copy.
    """

    target = filed_copy(item, archive_root)
    if not os_path(target).is_file():
        return None
    ok, sha256, how = verify_file(os_path(target), item)
    if not ok:
        return None
    record = _filing_record(target.with_name(target.name + ".provenance.json"))
    if record is None:
        return how if item.checksum else None
    if record.get("sha256") != sha256 or record.get("granule") != item.granule:
        return None
    if not item.checksum:
        how = how.split(";", 1)[0]
    return f"{how}; SHA-256 equals the archive's filing record"


def _provenance(item: PlannedFile, target: Path, fetched: Fetched, filed_at: str) -> str:
    record = {
        "collection": item.collection,
        "product": item.product,
        "version": item.version,
        "granule": item.granule,
        "catalogue": item.catalogue,
        "catalogue_query": item.catalogue_query,
        "url": item.url,
        "path": str(target),
        "status": "downloaded",
        "bytes": fetched.size,
        "sha256": fetched.sha256,
        "catalogue_size_bytes": item.size,
        "catalogue_checksum": (
            {"algorithm": item.checksum_algorithm, "value": item.checksum}
            if item.checksum
            else None
        ),
        "verified": fetched.verification,
        "filed_at": filed_at,
    }
    return json.dumps(record, indent=2, ensure_ascii=False) + "\n"


def file_downloads(
    files: Sequence[PlannedFile],
    fetched: Mapping[str, Fetched],
    archive_root: Path,
    records: Sequence[CatalogueRecord] = (),
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """File each verified download with its provenance record; nothing existing is replaced."""

    filed_at = _stamp(now or datetime.now(UTC))
    work = []
    conflicts = []
    for item in files:
        got = fetched[item.name]
        target = filed_copy(item, archive_root)
        provenance = target.with_name(target.name + ".provenance.json")
        if os_path(target).exists():
            if sha256_and_size(target, resolve=False) == (got.sha256, got.size):
                work.append((item, got, target, None))
            else:
                conflicts.append(str(target))
        elif os_path(provenance).exists():
            conflicts.append(str(provenance))
        else:
            work.append((item, got, target, provenance))
    if conflicts:
        raise FilingError(
            "the archive already holds different files at "
            + "; ".join(conflicts[:5])
            + ": nothing was filed"
        )
    results = []
    for item, got, target, provenance in work:
        if provenance is None:
            results.append({"file": str(target), "status": "already filed with the same bytes"})
            continue
        try:
            place(got.path, target, sha256=got.sha256, size=got.size, mtime=None)
            write_new_text(provenance, _provenance(item, target, got, filed_at))
        except AddOnlyError as error:
            raise FilingError(str(error)) from error
        results.append({"file": str(target), "status": "filed", "sha256": got.sha256})
    for record in records:
        folder = archive_root.joinpath(*portable(record.destination).parts)
        target = folder / f"{record.granule}.cmr.json"
        # A granule record the archive already holds (often LP DAAC's own .cmr.json) is kept.
        if os_path(target).exists():
            continue
        text = json.dumps(record.record, ensure_ascii=False)
        write_new_text(target, text)
        digest, size = sha256_and_size(target, resolve=False)
        write_new_text(
            target.with_name(target.name + ".provenance.json"),
            json.dumps(
                {
                    "granule": record.granule,
                    "url": record.query,
                    "path": str(target),
                    "status": "catalogue record",
                    "bytes": size,
                    "sha256": digest,
                    "verified": "written from the catalogue's answer",
                    "filed_at": filed_at,
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
        )
        results.append({"file": str(target), "status": "filed", "sha256": digest})
    return results
