"""Typed intake and deliverable catalog with deterministic Markdown rendering."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from mining_pipeline.config import InputRecord, PathsConfig, ProjectConfig
from mining_pipeline.engine.phase_registry import PHASE_SPECS

_IDENTIFIER = re.compile(r"^[0-9]{2}\.[a-z0-9][a-z0-9-]*$")


class CatalogError(ValueError):
    """The workflow catalog is incomplete or contradicts executable contracts."""


class ProductDisposition(StrEnum):
    KEEP = "KEEP"
    CONSOLIDATE = "CONSOLIDATE"
    CONDITIONAL = "CONDITIONAL"
    MOVED = "MOVED"
    ADDED = "ADDED"


class ProductRole(StrEnum):
    CONTROL = "CONTROL"
    SUPPORT = "SUPPORT"
    DECISION = "DECISION"
    EXECUTION = "EXECUTION"
    HANDOVER = "HANDOVER"
    ARCHIVE = "ARCHIVE"


@dataclass(frozen=True, slots=True)
class LegacyReference:
    phase_id: str
    numbers: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class PhaseProductSpec:
    product_id: str
    phase_id: str
    name: str
    disposition: ProductDisposition
    role: ProductRole
    applicability: str
    legacy_references: tuple[LegacyReference, ...] = ()
    required_labels: tuple[str, ...] = ()
    declared_formats: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not _IDENTIFIER.fullmatch(self.product_id):
            raise CatalogError(f"invalid product id: {self.product_id}")
        if self.product_id[:2] != self.phase_id:
            raise CatalogError(f"product id/phase mismatch: {self.product_id}")
        if not self.name.strip() or not self.applicability.strip():
            raise CatalogError(f"product description is blank: {self.product_id}")


@dataclass(frozen=True, slots=True)
class ExternalInputSpec:
    source_id: str
    phase_id: str
    config_key: str
    accepted_inputs: str
    purpose: str
    applicability: str = "Conditional on a configured acquisition source."


@dataclass(frozen=True, slots=True)
class LegacyDeliverable:
    phase_id: str
    number: int
    name: str
    formats: str
    purpose: str


def _legacy(phase_id: str, *numbers: int) -> LegacyReference:
    return LegacyReference(phase_id=phase_id, numbers=tuple(numbers))


def _range(first: int, last: int) -> tuple[int, ...]:
    return tuple(range(first, last + 1))


def _product(
    product_id: str,
    name: str,
    disposition: ProductDisposition,
    role: ProductRole,
    applicability: str,
    *,
    legacy: tuple[LegacyReference, ...] = (),
    required: tuple[str, ...] = (),
    formats: tuple[str, ...] = (),
) -> PhaseProductSpec:
    return PhaseProductSpec(
        product_id=product_id,
        phase_id=product_id[:2],
        name=name,
        disposition=disposition,
        role=role,
        applicability=applicability,
        legacy_references=legacy,
        required_labels=required,
        declared_formats=formats,
    )


EXTERNAL_INPUT_SPECS: tuple[ExternalInputSpec, ...] = (
    ExternalInputSpec(
        "phase05_campaign",
        "05",
        "paths.phase05_source",
        "Every campaign file except operating-system metadata.",
        "Drone/LiDAR/photogrammetry acquisition and block inventory.",
    ),
    ExternalInputSpec(
        "phase06_capture",
        "06",
        "paths.phase06_capture_source",
        "QField ZIP capture archives.",
        "Recon observations, structures, samples, routes, and attachments.",
    ),
    ExternalInputSpec(
        "phase06_pxrf",
        "06",
        "paths.phase06_pxrf_sources",
        "Non-temporary pXRF XLSX exports, excluding summaries and templates.",
        "Portable-XRF readings and supported control data.",
    ),
    ExternalInputSpec(
        "phase07_journal",
        "07",
        "paths.phase07_journal_source",
        "Exact configured sampling journal workbook.",
        "Rock/channel/float/verification sample identity and field metadata.",
    ),
    ExternalInputSpec(
        "phase07_geochemistry",
        "07",
        "paths.phase07_geochem_source",
        "Laboratory-submission XLSX files and UB-prefixed certificate CSV files.",
        "Submission, reconciliation, and assay intake.",
    ),
    ExternalInputSpec(
        "phase07_photos",
        "07",
        "paths.phase07_photo_source",
        "JPEG/HEIC sampling photographs and QField attachment archives.",
        "Sample-photo linkage and archive delivery.",
    ),
    ExternalInputSpec(
        "phase07_lab",
        "07",
        "paths.phase07_lab_sources",
        "UB-prefixed laboratory certificate CSV files from every configured root.",
        "Complete certificate reconciliation, including differing revisions.",
    ),
    ExternalInputSpec(
        "phase08_journal",
        "08",
        "paths.phase08_journal_source",
        "Exact configured orientation journal workbook.",
        "Orientation sample geometry and field method observations.",
    ),
    ExternalInputSpec(
        "phase08_geochemistry",
        "08",
        "paths.phase08_geochem_source",
        "Every applicable UB-prefixed certificate CSV plus executed stream catalogue and assay "
        "workbooks.",
        "Orientation laboratory results, stream evidence and control-sample assessment.",
    ),
    ExternalInputSpec(
        "phase08_pxrf",
        "08",
        "paths.phase08_pxrf_source",
        "Exact configured pXRF workbook.",
        "pXRF-to-laboratory orientation comparison.",
    ),
    ExternalInputSpec(
        "phase09_journal",
        "09",
        "paths.phase09_journal_source",
        "Exact configured systematic-sampling journal workbook.",
        "Executed grid, samples, regolith, and QA/QC insert identities.",
    ),
    ExternalInputSpec(
        "phase09_lab",
        "09",
        "paths.phase09_lab_source",
        "UB-prefixed certificate CSV files and the soil laboratory QA/QC workbook.",
        "Systematic soil assays, CRM, duplicate, blank, and repeat evaluation.",
    ),
    ExternalInputSpec(
        "phase09_geochemistry",
        "09",
        "paths.phase09_geochem_source",
        "Soil submission, Au dispatch, and pXRF-versus-SGS comparison workbooks.",
        "Submission/custody reconciliation and analytical comparison.",
    ),
    ExternalInputSpec(
        "phase10_magnetics",
        "10",
        "paths.phase10_magnetic_source",
        "Native MAGDATA files; regenerable exports are not selected.",
        "Provisional magnetic trial and target-coverage assessment.",
    ),
    ExternalInputSpec(
        "phase11_magnetics",
        "11",
        "paths.phase11_magnetic_source",
        "Native survey, base, navigation, compensation, and non-cache tabular files.",
        "Production/provisional magnetic correction, interpretation, and inversion.",
    ),
)


PHASE_PRODUCT_SPECS: tuple[PhaseProductSpec, ...] = (
    _product(
        "00.intake-control-package",
        "Immutable source inventory and integrity package",
        ProductDisposition.ADDED,
        ProductRole.CONTROL,
        "Always required for a real registered-archive run.",
        required=(
            "Raw input inventory",
            "Raw data integrity log",
            "SHA-256 checksum register",
            "Source-data readme",
            "Geospatial toolchain inventory",
        ),
        formats=("XLSX", "CSV", "DOCX", "JSON"),
    ),
    _product(
        "01.master-gis-foundation",
        "Licence, buffers, coverage indices, master GIS, and QGIS foundation",
        ProductDisposition.CONSOLIDATE,
        ProductRole.CONTROL,
        "Always required after Phase 00; source evidence may remain indexed rather than duplicated.",
        legacy=(_legacy("01", *_range(1, 4), *_range(9, 14)),),
        required=("Master GIS database", "Portable master QGIS project"),
    ),
    _product(
        "01.audit-registers",
        "File, metadata, CRS, confidence, and data-gap audit registers",
        ProductDisposition.CONSOLIDATE,
        ProductRole.CONTROL,
        "Always required; unknown source facts remain explicit gaps.",
        legacy=(_legacy("01", *_range(15, 20)),),
        required=("CRS and georeference QA/QC log", "Data confidence ranking"),
    ),
    _product(
        "01.handover-package",
        "Index map, desktop summary, styles, and Phase 02/03 ready-data handoff",
        ProductDisposition.CONSOLIDATE,
        ProductRole.HANDOVER,
        "Always required; standalone styles are optional when fully embedded in the portable QGIS project.",
        legacy=(_legacy("01", *_range(21, 24)),),
        required=("Master GIS index map", "Desktop-study handover"),
    ),
    _product(
        "02.sentinel-package",
        "Sentinel-2 corrected imagery, composites, indices, and masks",
        ProductDisposition.CONDITIONAL,
        ProductRole.SUPPORT,
        "Required when applicable Sentinel source bands or a complete SAFE acquisition resolve.",
        legacy=(_legacy("02", *_range(1, 7)),),
        required=("Processed remote-sensing raster",),
    ),
    _product(
        "02.aster-alteration-package",
        "ASTER mineral, alteration-score, class, and support-mask products",
        ProductDisposition.CONDITIONAL,
        ProductRole.SUPPORT,
        "Required when ASTER spectral inputs resolve; decision use requires separate qualification.",
        legacy=(_legacy("02", *_range(8, 12)),),
        required=("Processed remote-sensing raster", "Integrated remote-sensing anomalies"),
    ),
    _product(
        "02.kompsat-package",
        "KOMPSAT imagery, composites, indices, and mapped surface features",
        ProductDisposition.CONDITIONAL,
        ProductRole.SUPPORT,
        "Required when a usable KOMPSAT bundle resolves.",
        legacy=(_legacy("02", *_range(13, 20)),),
        required=("Processed remote-sensing raster", "Integrated remote-sensing anomalies"),
    ),
    _product(
        "02.terrain-hydrology-package",
        "DEM, terrain derivatives, contours, drainage, catchments, and basemap",
        ProductDisposition.CONDITIONAL,
        ProductRole.SUPPORT,
        "Required for each resolved terrain/basemap source that supports the project extent.",
        legacy=(_legacy("02", *_range(21, 30)),),
        required=("Processed remote-sensing raster",),
    ),
    _product(
        "02.qaqc-handoff",
        "Remote-sensing QA/QC, portable QGIS, and Phase 03 handoff",
        ProductDisposition.CONSOLIDATE,
        ProductRole.HANDOVER,
        "Required when any Phase 02 scientific product is accepted.",
        legacy=(_legacy("02", 31, 32),),
        required=("Remote-sensing QGIS project", "Remote-sensing QA/QC report"),
    ),
    _product(
        "03.georeferenced-historical-maps",
        "Georeferenced detailed, occurrence, regional-geology, and metallogenic source maps",
        ProductDisposition.MOVED,
        ProductRole.SUPPORT,
        "Produced only where defensible control points, residuals, scale, and source CRS are available; ownership moves from legacy Phase 01 to Phase 03.",
        legacy=(_legacy("01", *_range(5, 8)),),
        required=("Geological evidence database",),
    ),
    _product(
        "03.regional-context",
        "Tectonic, terrane, regional metallogenic, and regional geology synthesis",
        ProductDisposition.CONSOLIDATE,
        ProductRole.SUPPORT,
        "Required from usable historical regional sources.",
        legacy=(_legacy("03", *_range(1, 9)),),
        required=("Geological evidence database",),
    ),
    _product(
        "03.detailed-geology-structure",
        "Detailed geology, faults, contacts, dykes, and veins",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Required where local geological sources can be georeferenced or otherwise spatially qualified.",
        legacy=(_legacy("03", *_range(10, 14)),),
        required=("Geological evidence database",),
    ),
    _product(
        "03.occurrence-source-material",
        "Occurrences, prospects, observations, routes, trenches, and coordinate reconciliation",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Required for every resolved occurrence or source-material record; invalid coordinates remain rejected records.",
        legacy=(_legacy("03", *_range(15, 22)),),
        required=("Geological evidence database", "Source traceability register"),
    ),
    _product(
        "03.cmcs-context",
        "CMCS/MRPAM occurrence register and context map",
        ProductDisposition.CONDITIONAL,
        ProductRole.SUPPORT,
        "Required from a reproducible snapshot when the regional service/data source is acquired.",
        legacy=(_legacy("03", 23, 24),),
    ),
    _product(
        "03.geological-evidence-database",
        "Master geological evidence GeoPackage",
        ProductDisposition.KEEP,
        ProductRole.DECISION,
        "Required; layers are populated only from accepted or explicitly qualified evidence.",
        legacy=(_legacy("03", 25),),
        required=("Geological evidence database",),
    ),
    _product(
        "03.deposit-model",
        "Preliminary deposit model, evidence table, and score matrix",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Required as a hypothesis with uncertainty, alternatives, and source evidence.",
        legacy=(_legacy("03", *_range(26, 28)),),
        required=("Preliminary deposit model",),
    ),
    _product(
        "03.qaqc-gap-handoff",
        "Phase 03 QA/QC, gaps, synthesis maps, QGIS, traceability, and Phase 04 handoff",
        ProductDisposition.CONSOLIDATE,
        ProductRole.HANDOVER,
        "Required; all resolved evidence is consumed or explicitly rejected with reason.",
        legacy=(_legacy("03", *_range(29, 32)),),
        required=("Geological synthesis QGIS project", "Source traceability register"),
    ),
    _product(
        "04.prospect-geometry",
        "Evidence candidates, ranked prospect polygons, A/B/C/D priority layer, and the "
        "0-100 score surfaces",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Required when resolved evidence supports non-empty prospect hypotheses.",
        legacy=(_legacy("04", 2, 6, 7),),
        required=(
            "Ranked prospect polygons",
            "Evidence score grid",
            "Prospectivity score heatmap",
        ),
    ),
    _product(
        "04.desktop-score-decision",
        "Preliminary ranking table and desktop decision matrix",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Required; uses the Phase 04 schema and is not carried arithmetically into Phase 10.",
        legacy=(_legacy("04", 3, 4),),
        required=("Prospect ranking table",),
    ),
    _product(
        "04.confidence-gap-context",
        "Confidence, data-gap, deposit-model, and access/safety registers",
        ProductDisposition.CONSOLIDATE,
        ProductRole.CONTROL,
        "Required per prospect; missing coverage is a gap rather than negative evidence.",
        legacy=(_legacy("04", 8, 9, 11, 12),),
    ),
    _product(
        "04.next-action-handoff",
        "Next-action register and Phase 05 field-task handoff",
        ProductDisposition.CONSOLIDATE,
        ProductRole.EXECUTION,
        "Required for advancing prospects; recommendations remain planned work.",
        legacy=(_legacy("04", 10, 15),),
    ),
    _product(
        "04.maps-evidence-sheets",
        "Prospect ranking and field-priority maps with prospect evidence sheets",
        ProductDisposition.CONSOLIDATE,
        ProductRole.HANDOVER,
        "Required for accepted prospect geometry.",
        legacy=(_legacy("04", 1, 13, 14),),
        required=("Field-priority map", "Prospect evidence sheets"),
    ),
    _product(
        "04.review-project",
        "Evidence-overlay and prospect-ranking QGIS project",
        ProductDisposition.KEEP,
        ProductRole.HANDOVER,
        "Required and portable.",
        legacy=(_legacy("04", 5),),
        required=("Prospect-ranking QGIS project",),
    ),
    _product(
        "05.orthomosaic-imagery",
        "High-resolution orthomosaic, RGB/DOM, preview, and portable mosaic",
        ProductDisposition.CONDITIONAL,
        ProductRole.SUPPORT,
        "Required when the acquired campaign supplies source imagery or an accepted orthomosaic.",
        legacy=(_legacy("05", 1, 5),),
        required=("orthomosaic preview", "portable orthomosaic VRT"),
    ),
    _product(
        "05.master-point-cloud",
        "Master point cloud in a portable point-cloud format",
        ProductDisposition.CONDITIONAL,
        ProductRole.SUPPORT,
        "Required when LiDAR/point-cloud acquisition exists; may be referenced without raw duplication only when the handover includes verified access and hash lineage.",
        legacy=(_legacy("05", 2),),
        formats=("LAS", "LAZ", "COPC"),
    ),
    _product(
        "05.terrain-products",
        "DTM, DSM, hillshade, terrain metrics, and surface morphology",
        ProductDisposition.CONDITIONAL,
        ProductRole.SUPPORT,
        "Required when point-cloud or photogrammetric surface products exist.",
        legacy=(_legacy("05", 3, 4, *_range(6, 8)),),
        required=("campaign DTM", "campaign DSM"),
    ),
    _product(
        "05.coverage-inventory",
        "Campaign asset register and block coverage",
        ProductDisposition.ADDED,
        ProductRole.CONTROL,
        "Required for every acquired campaign.",
        required=("block asset register", "block coverage"),
        formats=("XLSX", "GPKG", "JSON"),
    ),
    _product(
        "05.surface-interpretation",
        "Drainage, lineaments, fractures, structural domains, targets, and field checks",
        ProductDisposition.CONSOLIDATE,
        ProductRole.SUPPORT,
        "Required where the acquired coverage and resolution support interpretation.",
        legacy=(_legacy("05", *_range(9, 14)),),
        required=("interpretation package",),
    ),
    _product(
        "05.three-dimensional-geology",
        "3D outcrop models, structural measurements, stereonets, and rose diagrams",
        ProductDisposition.CONDITIONAL,
        ProductRole.SUPPORT,
        "Required only when acquired geometry supports real 3D products; otherwise record a gap without decorative volumes.",
        legacy=(_legacy("05", *_range(15, 17)),),
        formats=("GPKG", "LAZ", "VTK", "PDF"),
    ),
    _product(
        "05.qgis-field-handoff",
        "Portable QGIS/3D project, field package, coverage map, and survey report",
        ProductDisposition.CONSOLIDATE,
        ProductRole.HANDOVER,
        "Required for every accepted campaign.",
        legacy=(_legacy("05", *_range(18, 20)),),
        required=("coverage map", "field QGIS project", "survey handoff report"),
    ),
    _product(
        "06.recon-traverses",
        "Recon traverse, planned route, and planned observation geometry",
        ProductDisposition.KEEP,
        ProductRole.EXECUTION,
        "Required when recon planning or executed traverse data exist.",
        legacy=(_legacy("06", 1),),
        required=("Recon traverse database",),
    ),
    _product(
        "06.field-database",
        "Observations, structures, samples, lithology, alteration, mineralisation, exposure, and access",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Required for every valid capture record; unsupported observation types remain explicit.",
        legacy=(_legacy("06", 2, 10, 11, *_range(15, 20)),),
        required=("Field observation database",),
    ),
    _product(
        "06.field-photo-archive",
        "Field-photo points, index, attachments, and immutable photo archive",
        ProductDisposition.CONDITIONAL,
        ProductRole.DECISION,
        "Required when capture attachments or configured photographs resolve.",
        legacy=(_legacy("06", *_range(12, 14)),),
        formats=("GPKG", "XLSX", "JPEG"),
    ),
    _product(
        "06.pxrf-package",
        "pXRF source exports, cleaned readings, points, controls, QA/QC, and instrument comparison",
        ProductDisposition.CONSOLIDATE,
        ProductRole.SUPPORT,
        "Required when pXRF acquisition resolves; raw bytes remain in the immutable archive and are referenced by hash.",
        legacy=(_legacy("06", *_range(3, 9)),),
        required=("pXRF screening register", "pXRF screening points"),
    ),
    _product(
        "06.screening-interpretation",
        "pXRF element/multi-element maps and target change proposal",
        ProductDisposition.MOVED,
        ProductRole.SUPPORT,
        "Produced when screening coverage supports interpretation; target changes are applied only through Phase 10R.",
        legacy=(_legacy("06", *_range(21, 24)),),
    ),
    _product(
        "06.recon-report-map",
        "Field-validated geology map and recon report",
        ProductDisposition.CONSOLIDATE,
        ProductRole.HANDOVER,
        "Required when field observations are accepted.",
        legacy=(_legacy("06", 25),),
        required=("Field-validated geology map", "Recon mapping report"),
    ),
    _product(
        "06.daily-field-log",
        "Daily field logs",
        ProductDisposition.CONDITIONAL,
        ProductRole.CONTROL,
        "Required when daily logs are supplied by the field campaign.",
        legacy=(_legacy("06", 26),),
    ),
    _product(
        "06.lab-and-next-phase-handoff",
        "Recommended laboratory sample package and next-phase recommendation",
        ProductDisposition.CONDITIONAL,
        ProductRole.EXECUTION,
        "Required when samples are selected for laboratory verification.",
        legacy=(_legacy("06", 27, 28),),
    ),
    _product(
        "06.qgis-project",
        "Phase 06 QGIS/QField review project",
        ProductDisposition.ADDED,
        ProductRole.HANDOVER,
        "Required and portable.",
        required=("Phase 06 QGIS project",),
        formats=("QGZ",),
    ),
    _product(
        "07.sampling-targets",
        "Sampling target map and planned target points",
        ProductDisposition.CONSOLIDATE,
        ProductRole.EXECUTION,
        "Required when a sampling campaign is designed or executed.",
        legacy=(_legacy("07", 1, 2, 19),),
        required=("Sampling location map",),
    ),
    _product(
        "07.sample-database",
        "Rock, channel, float, verification, interval, description, and photo registers",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Each sample type is conditional on acquisition; no empty layer claims absence on the ground.",
        legacy=(_legacy("07", *_range(3, 10)),),
        required=("Master sample register", "Sampling database"),
    ),
    _product(
        "07.qaqc-insertion",
        "QA/QC insertion plan, register, and sampling QA/QC report",
        ProductDisposition.CONSOLIDATE,
        ProductRole.CONTROL,
        "Required for the executed sample batch.",
        legacy=(_legacy("07", 11, 12, 20),),
        required=("QA/QC insertion log",),
    ),
    _product(
        "07.custody-submission",
        "Custody, batch, submission, assay request, and laboratory receipt reconciliation",
        ProductDisposition.CONSOLIDATE,
        ProductRole.CONTROL,
        "Required where samples were dispatched; missing signed custody remains a gap.",
        legacy=(_legacy("07", *_range(13, 17)),),
        required=("Chain-of-custody register", "Laboratory submission register"),
    ),
    _product(
        "07.assay-import",
        "Assay import, certificate reconciliation, revision conflicts, and ingest failures",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Required for every supplied certificate; differing duplicates are reconciled or rejected.",
        legacy=(_legacy("07", 18),),
        required=("Assay import",),
    ),
    _product(
        "07.verification-handoff",
        "Verification-status map and Phase 08 assay-ready handoff",
        ProductDisposition.CONDITIONAL,
        ProductRole.HANDOVER,
        "Required when verified locations or accepted assays exist.",
        legacy=(_legacy("07", 21, 22),),
    ),
    _product(
        "07.qgis-project",
        "Sampling QGIS project",
        ProductDisposition.ADDED,
        ProductRole.HANDOVER,
        "Required and portable.",
        required=("Sampling QGIS project",),
        formats=("QGZ",),
    ),
    _product(
        "08.orientation-design-data",
        "Orientation plan, sample points, profiles, and register",
        ProductDisposition.CONSOLIDATE,
        ProductRole.EXECUTION,
        "Required when orientation acquisition exists.",
        legacy=(_legacy("08", *_range(1, 4)),),
        required=(
            "Orientation soil survey plan",
            "Orientation soil register",
            "Orientation soil database",
        ),
    ),
    _product(
        "08.method-tests",
        "Depth, horizon, regolith, and mesh-size comparisons",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Each comparison is conditional on sufficient tested observations.",
        legacy=(_legacy("08", *_range(5, 8)),),
        required=("Depth, horizon and mesh tests",),
    ),
    _product(
        "08.pxrf-lab-thresholds",
        "pXRF/laboratory comparison, QA/QC, thresholds, and orientation anomaly maps",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Required where overlapping pXRF and laboratory samples or usable analytical results exist.",
        legacy=(_legacy("08", *_range(9, 12)),),
        required=("pXRF-laboratory comparison",),
    ),
    _product(
        "08.stream-sediment-followup",
        "Stream-sediment plan, points, and catchment analysis",
        ProductDisposition.CONDITIONAL,
        ProductRole.EXECUTION,
        "Required only where drainage evidence supports and the campaign acquires or plans this medium.",
        legacy=(_legacy("08", *_range(13, 15)),),
    ),
    _product(
        "08.heavy-mineral-followup",
        "Heavy-mineral plan, points, and target ranking",
        ProductDisposition.CONDITIONAL,
        ProductRole.EXECUTION,
        "Required only where heavy-mineral evidence supports and the campaign acquires or plans this medium.",
        legacy=(_legacy("08", *_range(16, 18)),),
    ),
    _product(
        "08.systematic-method",
        "Recommended systematic soil method and grid spacing",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Required; untested parameters remain explicit and cannot become defaults.",
        legacy=(_legacy("08", 19, 20),),
        required=("Recommended systematic method",),
    ),
    _product(
        "08.qaqc-handoff",
        "Phase 08 QA/QC, QGIS project, and Phase 09 handoff",
        ProductDisposition.CONSOLIDATE,
        ProductRole.HANDOVER,
        "Required for accepted orientation products.",
        legacy=(_legacy("08", 21, 22),),
        required=("Orientation QGIS project",),
    ),
    _product(
        "09.grid-field-package",
        "Systematic grid, planned/executed points, field attributes, and sample register",
        ProductDisposition.CONSOLIDATE,
        ProductRole.EXECUTION,
        "Required when a systematic campaign is designed or field data resolve; laboratory absence does not suppress it.",
        legacy=(_legacy("09", *_range(1, 6)),),
        required=(
            "Systematic soil grid plan",
            "Soil sample points GeoPackage",
            "Soil sample register",
        ),
    ),
    _product(
        "09.sample-photo-archive",
        "Systematic soil sample photo archive and index",
        ProductDisposition.CONDITIONAL,
        ProductRole.DECISION,
        "Required when sample photographs resolve.",
        legacy=(_legacy("09", 7),),
        formats=("JPEG", "XLSX"),
    ),
    _product(
        "09.pxrf-screening",
        "Systematic pXRF screening and QA/QC",
        ProductDisposition.CONDITIONAL,
        ProductRole.SUPPORT,
        "Required when systematic pXRF readings resolve.",
        legacy=(_legacy("09", 8, 9),),
    ),
    _product(
        "09.laboratory-qaqc",
        "Submission, custody, controls, raw/validated assays, and soil QA/QC",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Required for every supplied laboratory batch; adverse verdicts propagate to dependent products.",
        legacy=(_legacy("09", *_range(10, 15)),),
        required=("Soil QA/QC report", "Validated soil assay results"),
    ),
    _product(
        "09.anomaly-package",
        "Element, multi-element, integrated anomaly, corridor, and open-direction products",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Required only from usable routine assays over valid coverage.",
        legacy=(_legacy("09", *_range(16, 20)),),
        required=("Soil anomaly database", "Integrated soil anomaly map"),
    ),
    _product(
        "09.target-next-actions",
        "Updated ranking, infill recommendations, and trench/geophysics/drilling candidates",
        ProductDisposition.MOVED,
        ProductRole.EXECUTION,
        "Intermediate Phase 09 recommendations are retained; authoritative target decisions are recomputed in Phase 10R.",
        legacy=(_legacy("09", *_range(21, 23)),),
    ),
    _product(
        "09.qgis-handoff",
        "Soil-geochemistry QGIS project and Phase 10 handoff",
        ProductDisposition.CONSOLIDATE,
        ProductRole.HANDOVER,
        "Required for accepted Phase 09 products.",
        legacy=(_legacy("09", 24),),
        required=("Soil geochemistry QGIS project",),
    ),
    _product(
        "10.integrated-evidence",
        "Integrated evidence database, source register, and portable QGIS project",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Required; contains every accepted target-relevant predecessor or a target-specific exclusion reason.",
        legacy=(_legacy("10", 10, 11, 16),),
        required=("Final integrated QGIS project",),
        formats=("GPKG", "XLSX", "QGZ"),
    ),
    _product(
        "10.target-decision-package",
        "Licence-clipped targets, ranking, sheets, score matrix, decision log, risks, and work zones",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Required; uses one score-schema version and provenance-aware independent evidence.",
        legacy=(_legacy("10", *_range(3, 6), *_range(12, 14)),),
        required=(
            "Final target polygons",
            "Final target ranking table",
            "Target description sheets",
        ),
    ),
    _product(
        "10.analytical-context",
        "Assay QA/QC, pXRF/laboratory correlation, and CMCS snapshot/register",
        ProductDisposition.CONSOLIDATE,
        ProductRole.CONTROL,
        "Each component is conditional on its accepted source; contextual CMCS data does not count as ground confirmation.",
        legacy=(_legacy("10", *_range(7, 9)),),
    ),
    _product(
        "10.report-map-handoff",
        "Integrated report, geology-geochemistry-alteration map, map package, and next-stage handoff",
        ProductDisposition.CONSOLIDATE,
        ProductRole.HANDOVER,
        "Required for accepted final targets.",
        legacy=(_legacy("10", 1, 2, 17, 18),),
        required=("Integrated interpretation report", "Integrated geology-geochemistry map"),
    ),
    _product(
        "10.three-dimensional-target-review",
        "Target-specific 3D review scenes",
        ProductDisposition.CONDITIONAL,
        ProductRole.SUPPORT,
        "Required where real terrain, geometry, or inversion products support 3D review.",
        legacy=(_legacy("10", 15),),
        formats=("QGIS 3D", "VTU", "GPKG", "GeoTIFF"),
    ),
    _product(
        "10.magnetic-trial",
        "Provisional magnetic coverage, QA/QC, interpretation rasters, report, and QGIS project",
        ProductDisposition.ADDED,
        ProductRole.SUPPORT,
        "Produced when a Phase 10 magnetic source resolves; remains non-scoring unless the production contract passes.",
        formats=("GPKG", "GeoTIFF", "XLSX", "DOCX", "PDF", "QGZ"),
    ),
    _product(
        "11.followup-work-plan",
        "Target-specific follow-up work plan and map",
        ProductDisposition.KEEP,
        ProductRole.EXECUTION,
        "Required from the latest Phase 10/10R decisions.",
        legacy=(_legacy("11", 1),),
        required=("Follow-up work plan",),
    ),
    _product(
        "11.trench-planning",
        "Proposed trenches, register, and execution sheets",
        ProductDisposition.CONDITIONAL,
        ProductRole.EXECUTION,
        "Required only where corridor/exposure evidence or an explicit target rationale exists.",
        legacy=(_legacy("11", 2, 3),),
        required=("Proposed trench locations",),
    ),
    _product(
        "11.geophysics-planning",
        "IP/resistivity and magnetic lines/blocks with planning register",
        ProductDisposition.CONDITIONAL,
        ProductRole.EXECUTION,
        "Required for targets whose latest decision calls for the method.",
        legacy=(_legacy("11", *_range(4, 6)),),
        required=("Proposed geophysics lines",),
    ),
    _product(
        "11.infill-soil-planning",
        "Infill grid, planned points, and field register",
        ProductDisposition.CONDITIONAL,
        ProductRole.EXECUTION,
        "Required where an accepted anomaly remains open or under-covered.",
        legacy=(_legacy("11", 7, 8),),
    ),
    _product(
        "11.scout-drill-design",
        "Proposal, collars, traces, sections, and target-specific drill rationale",
        ProductDisposition.CONSOLIDATE,
        ProductRole.EXECUTION,
        "Preliminary after 11A; final only after 11B and 10R satisfy readiness prerequisites.",
        legacy=(_legacy("11", *_range(9, 14)),),
        required=("Scout drilling proposal", "Drill collar table"),
    ),
    _product(
        "11.hse-access-environment",
        "HSE, access, rehabilitation, environment, roads, pads, budget, permit, and schedule",
        ProductDisposition.CONSOLIDATE,
        ProductRole.EXECUTION,
        "Required or explicitly not applicable for every proposed execution target.",
        legacy=(_legacy("11", *_range(15, 18)),),
    ),
    _product(
        "11.qaqc-field-map",
        "Phase 11 QA/QC and field-verification map",
        ProductDisposition.CONSOLIDATE,
        ProductRole.CONTROL,
        "Required for the work-plan package.",
        legacy=(_legacy("11", 19, 20),),
    ),
    _product(
        "11.readiness-decision",
        "Drill-readiness matrix and final drilling decision package",
        ProductDisposition.CONSOLIDATE,
        ProductRole.DECISION,
        "Required; no target becomes drill-ready while an unwaived prerequisite remains pending.",
        legacy=(_legacy("11", 21, 22),),
    ),
    _product(
        "11.qgis-project",
        "Execution-planning QGIS project",
        ProductDisposition.ADDED,
        ProductRole.HANDOVER,
        "Required and portable.",
        required=("Execution-planning QGIS project",),
        formats=("QGZ",),
    ),
    _product(
        "11.magnetic-campaign-data",
        "Corrected observations, lines, ties, crossovers, coverage, gaps, and provenance",
        ProductDisposition.ADDED,
        ProductRole.DECISION,
        "Produced when a Phase 11 magnetic campaign resolves; scoring requires PRODUCTION status.",
        formats=("GPKG", "Parquet", "JSON"),
    ),
    _product(
        "11.magnetic-interpretation",
        "Residual field, derivatives, continuations, uncertainty, QA/QC, map, and QGIS project",
        ProductDisposition.ADDED,
        ProductRole.DECISION,
        "Produced for usable magnetic observations; provisional outputs are barred from scoring.",
        formats=("GeoTIFF", "XLSX", "DOCX", "PDF", "QGZ"),
    ),
    _product(
        "11.magnetic-inversion",
        "Regional/target scalar and vector inversion, residuals, voxels, slices, and metadata",
        ProductDisposition.ADDED,
        ProductRole.DECISION,
        "Conditional on terrain-referenced observations and inversion prerequisites; uncertainty and non-uniqueness remain explicit.",
        formats=("VTU", "GPKG", "GeoTIFF", "Parquet", "JSON"),
    ),
    _product(
        "99.technical-management-reports",
        "Final technical report package and executive summary",
        ProductDisposition.KEEP,
        ProductRole.HANDOVER,
        "Required for the final handover.",
        legacy=(_legacy("99", 1, 2),),
        required=("Executive summary",),
    ),
    _product(
        "99.portable-gis",
        "Final GeoPackage, QGIS/QField project, styles, and layouts",
        ProductDisposition.CONSOLIDATE,
        ProductRole.HANDOVER,
        "Required and self-contained; no layer may reference an external run or machine path.",
        legacy=(_legacy("99", *_range(3, 6)),),
        required=(
            "Final master GeoPackage",
            "Final master QGIS project",
            "QField continuation package",
        ),
    ),
    _product(
        "99.maps-remote-drone-three-dimensional",
        "Geological maps, remote sensing, drone/LiDAR, and 3D products",
        ProductDisposition.CONDITIONAL,
        ProductRole.HANDOVER,
        "Collect every accepted applicable predecessor product; do not require an unacquired branch.",
        legacy=(_legacy("99", *_range(7, 10)),),
    ),
    _product(
        "99.field-sample-assay-registers",
        "Field, structure, pXRF, sample, and laboratory registers",
        ProductDisposition.CONDITIONAL,
        ProductRole.HANDOVER,
        "Collect every accepted applicable predecessor product.",
        legacy=(_legacy("99", *_range(11, 15)),),
    ),
    _product(
        "99.qaqc-target-followup",
        "Final QA/QC, target decisions/sheets, follow-up, trench, geophysics, and drill plans",
        ProductDisposition.CONSOLIDATE,
        ProductRole.HANDOVER,
        "Collect accepted products and preserve their source-run gate/provisional states.",
        legacy=(_legacy("99", *_range(16, 21)),),
    ),
    _product(
        "99.metadata-integrity-controls",
        "Metadata, complete payload inventory, final QA/QC, and payload checksums",
        ProductDisposition.CONSOLIDATE,
        ProductRole.CONTROL,
        "Required with explicit non-self-referential scopes.",
        legacy=(_legacy("99", *_range(22, 25)),),
        required=("Metadata register", "File inventory", "Checksum register", "Final QA/QC log"),
    ),
    _product(
        "99.archive-and-navigation",
        "ZIP64 archive, archive checksum, README, and acceptance checklist",
        ProductDisposition.CONSOLIDATE,
        ProductRole.ARCHIVE,
        "Required; archive is a sibling of its immutable payload and has its own checksum.",
        legacy=(_legacy("99", *_range(26, 28)),),
        required=("Final ZIP64 archive", "Package README", "Acceptance checklist"),
    ),
)


LEGACY_DELIVERABLE_PATHS: dict[str, str] = {
    phase_id: f"docs/methodology/buduunkhad/phase_{phase_id}_deliverables.md"
    for phase_id in ("01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "11", "99")
}


PHASE_CONSUMERS: dict[str, tuple[str, ...]] = {
    "00": ("01", "02", "03", "04"),
    "01": ("02", "03", "04", "99"),
    "02": ("03", "04", "10", "99"),
    "03": ("04", "10", "11", "99"),
    "04": ("05", "06", "07", "08", "09", "10", "99"),
    "05": ("06", "10", "99"),
    "06": ("07", "10", "99"),
    "07": ("10", "99"),
    "08": ("09", "10", "99"),
    "09": ("10", "11", "99"),
    "10": ("11", "99"),
    "11": ("10R", "99"),
    "99": (),
}


def load_legacy_deliverables(repository_root: Path) -> tuple[LegacyDeliverable, ...]:
    rows: list[LegacyDeliverable] = []
    for phase_id, relative in LEGACY_DELIVERABLE_PATHS.items():
        path = repository_root / relative
        lines = path.read_text(encoding="utf-8").splitlines()
        start = next(
            (index for index, line in enumerate(lines) if "Expected outputs" in line), None
        )
        if start is None:
            raise CatalogError(f"legacy deliverable table is missing: {relative}")
        found_table = False
        for line in lines[start + 1 :]:
            if not line.startswith("|"):
                if found_table and rows and rows[-1].phase_id == phase_id:
                    break
                continue
            found_table = True
            cells = [_plain(cell) for cell in line.strip("|").split("|")]
            if not cells or not cells[0].isdigit():
                continue
            if len(cells) < 4:
                raise CatalogError(f"legacy deliverable row is malformed: {relative}: {line}")
            rows.append(
                LegacyDeliverable(
                    phase_id=phase_id,
                    number=int(cells[0]),
                    name=cells[1],
                    formats=cells[2],
                    purpose=cells[3],
                )
            )
    return tuple(rows)


def validate_catalog(repository_root: Path) -> tuple[LegacyDeliverable, ...]:
    legacy = load_legacy_deliverables(repository_root)
    phase_ids = {spec.id for spec in PHASE_SPECS}
    product_ids = [spec.product_id for spec in PHASE_PRODUCT_SPECS]
    if len(product_ids) != len(set(product_ids)):
        raise CatalogError("workflow product ids are not unique")
    invalid_phases = {spec.phase_id for spec in PHASE_PRODUCT_SPECS} - phase_ids
    if invalid_phases:
        raise CatalogError(f"product catalog has unknown phases: {sorted(invalid_phases)}")
    if set(PHASE_CONSUMERS) != phase_ids:
        raise CatalogError("phase-consumer catalog does not match the phase registry")
    direct_consumers = {
        predecessor: {
            phase.id
            for phase in PHASE_SPECS
            if predecessor in phase.required_predecessors | phase.optional_predecessors
        }
        for predecessor in phase_ids
    }
    missing_consumers = {
        phase_id: sorted(consumers - set(PHASE_CONSUMERS[phase_id]))
        for phase_id, consumers in direct_consumers.items()
        if consumers - set(PHASE_CONSUMERS[phase_id])
    }
    if missing_consumers:
        raise CatalogError(f"phase-consumer links are incomplete: {missing_consumers}")

    expected_legacy = {(item.phase_id, item.number) for item in legacy}
    mapped_legacy = [
        (reference.phase_id, number)
        for spec in PHASE_PRODUCT_SPECS
        for reference in spec.legacy_references
        for number in reference.numbers
    ]
    duplicates = sorted({item for item in mapped_legacy if mapped_legacy.count(item) > 1})
    if duplicates:
        raise CatalogError(f"legacy deliverables map more than once: {duplicates}")
    missing_legacy = sorted(expected_legacy - set(mapped_legacy))
    unknown_legacy = sorted(set(mapped_legacy) - expected_legacy)
    if missing_legacy or unknown_legacy:
        raise CatalogError(
            f"legacy deliverable coverage mismatch; missing={missing_legacy}, unknown={unknown_legacy}"
        )

    required = {
        (spec.id, requirement.label)
        for spec in PHASE_SPECS
        for requirement in spec.load_class().required_products
    }
    mapped_required = {
        (spec.phase_id, label) for spec in PHASE_PRODUCT_SPECS for label in spec.required_labels
    }
    if required != mapped_required:
        raise CatalogError(
            "required-product coverage mismatch; "
            f"missing={sorted(required - mapped_required)}, "
            f"unknown={sorted(mapped_required - required)}"
        )

    external = {
        (phase.id, source_id) for phase in PHASE_SPECS for source_id in phase.external_sources
    }
    mapped_external = {(spec.phase_id, spec.source_id) for spec in EXTERNAL_INPUT_SPECS}
    if external != mapped_external:
        raise CatalogError(
            "external-input coverage mismatch; "
            f"missing={sorted(external - mapped_external)}, "
            f"unknown={sorted(mapped_external - external)}"
        )
    invalid_config_keys = sorted(
        spec.config_key
        for spec in EXTERNAL_INPUT_SPECS
        if not spec.config_key.startswith("paths.")
        or spec.config_key.removeprefix("paths.") not in PathsConfig.model_fields
    )
    if invalid_config_keys:
        raise CatalogError(f"external-input config keys do not exist: {invalid_config_keys}")
    return legacy


def render_catalog(
    config: ProjectConfig,
    register: list[InputRecord],
    *,
    repository_root: Path,
    config_reference: str,
) -> str:
    legacy = validate_catalog(repository_root)
    legacy_index = {(item.phase_id, item.number): item for item in legacy}
    required_index = {
        spec.id: {item.label: item for item in spec.load_class().required_products}
        for spec in PHASE_SPECS
    }
    consumers = _registered_input_consumers(config, register)
    unbound = [record.no for record in register if not consumers[record.no]]
    if unbound:
        raise CatalogError(f"registered inputs have no executable consumer: {unbound}")
    configured_external = sum(
        _external_is_configured(config, spec) for spec in EXTERNAL_INPUT_SPECS
    )
    lines = [
        "# Workflow Intake and Product Catalog",
        "",
        "Generated deterministically from the phase registry, phase product contracts, project "
        "configuration, input register, and byte-pinned legacy deliverable tables. Do not edit "
        "this file directly.",
        "",
        f"Project: **{_cell(config.project.name)}**",
        f"Project code: `{_cell(config.project.project_code)}`",
        f"Configuration: `{_cell(config_reference)}`",
        f"Target CRS: `{_cell(config.crs.target_authority)}`",
        "",
        "## Coverage",
        "",
        f"- Registered historical source assets: **{len(register)}**",
        f"- Supported external acquisition source types: **{len(EXTERNAL_INPUT_SPECS)}**",
        f"- External acquisition sources configured for this project: **{configured_external}**",
        f"- Typed phase product families: **{len(PHASE_PRODUCT_SPECS)}**",
        f"- Legacy deliverable rows mapped exactly once: **{len(legacy)}**",
        f"- Current gate-required product groups mapped: **{sum(len(value) for value in required_index.values())}**",
        "",
        "Paths remain in area configuration and are intentionally not copied into this catalog.",
        "",
        "## External acquisition intake",
        "",
        "| Source ID | Phase | Configured | Configuration key | Selected inputs | Purpose | Applicability |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for spec in EXTERNAL_INPUT_SPECS:
        lines.append(
            "| "
            + " | ".join(
                (
                    f"`{_cell(spec.source_id)}`",
                    spec.phase_id,
                    "yes" if _external_is_configured(config, spec) else "no",
                    f"`{_cell(spec.config_key)}`",
                    _cell(spec.accepted_inputs),
                    _cell(spec.purpose),
                    _cell(spec.applicability),
                )
            )
            + " |"
        )

    lines.extend(
        (
            "",
            "## Registered historical intake",
            "",
            "Every row remains an immutable source asset. `Consumers` is derived from the "
            "configured executable phase binding, not copied from prose.",
            "",
            "| No. | Source asset ID | Primary phase | Consumers | Type | Sidecar / parent | Filename |",
            "| ---: | --- | --- | --- | --- | --- | --- |",
        )
    )
    for record in sorted(register, key=lambda item: item.no):
        sidecar = f"yes / `{_cell(record.parent_file)}`" if record.is_sidecar else "no"
        lines.append(
            "| "
            + " | ".join(
                (
                    str(record.no),
                    f"`raw:{record.no:03d}`",
                    record.primary_phase,
                    ", ".join(consumers[record.no]),
                    f"`{_cell(record.file_type)}`",
                    sidecar,
                    f"`{_cell(record.filename)}`",
                )
            )
            + " |"
        )

    lines.extend(("", "## Phase dependencies", ""))
    lines.extend(
        (
            "| Phase | Required predecessors | Optional predecessors | External acquisitions | Downstream consumers |",
            "| --- | --- | --- | --- | --- |",
        )
    )
    for phase in PHASE_SPECS:
        lines.append(
            "| "
            + " | ".join(
                (
                    f"**{phase.id} — {_cell(phase.name)}**",
                    _csv_or_dash(sorted(phase.required_predecessors)),
                    _csv_or_dash(sorted(phase.optional_predecessors)),
                    _csv_or_dash(phase.external_sources, code=True),
                    _csv_or_dash(PHASE_CONSUMERS[phase.id]),
                )
            )
            + " |"
        )

    lines.extend(("", "## Product catalog", ""))
    for phase in PHASE_SPECS:
        products = [item for item in PHASE_PRODUCT_SPECS if item.phase_id == phase.id]
        lines.extend(
            (
                f"### Phase {phase.id} — {_cell(phase.name)}",
                "",
                "| Product ID | Product family and preserved components | Disposition | Role | Formats | Applicability | Current gate enforcement |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            )
        )
        for spec in products:
            components = [
                legacy_index[(reference.phase_id, number)]
                for reference in spec.legacy_references
                for number in reference.numbers
            ]
            component_text = "<br>".join(
                f"P{item.phase_id} #{item.number}: {_cell(item.name)}" for item in components
            )
            if component_text:
                family = f"**{_cell(spec.name)}**<br>{component_text}"
            else:
                family = f"**{_cell(spec.name)}**<br>New v2/current executable product."
            formats = sorted(
                {_normalise_format(item.formats) for item in components if item.formats.strip()}
                | set(spec.declared_formats)
            )
            enforcement = []
            for label in spec.required_labels:
                requirement = required_index[phase.id][label]
                enforcement.append(f"`{_cell(label)}` → `{_cell(requirement.relative_glob)}`")
            lines.append(
                "| "
                + " | ".join(
                    (
                        f"`{spec.product_id}`",
                        family,
                        spec.disposition.value,
                        spec.role.value,
                        _csv_or_dash(formats),
                        _cell(spec.applicability),
                        "<br>".join(enforcement)
                        if enforcement
                        else "Declared; not gate-enforced yet",
                    )
                )
                + " |"
            )
        lines.extend(("", f"Downstream consumers: {_csv_or_dash(PHASE_CONSUMERS[phase.id])}.", ""))

    lines.extend(
        (
            "## Interpretation",
            "",
            "- `KEEP` preserves a standalone product family.",
            "- `CONSOLIDATE` preserves all listed components inside fewer files, layers, sheets, or packages.",
            "- `CONDITIONAL` is required only when its acquisition or scientific prerequisite applies.",
            "- `MOVED` preserves the component under a corrected phase owner or reranking loop.",
            "- `ADDED` is a functional product introduced by the current implementation or v2 workflow.",
            "- `Declared; not gate-enforced yet` identifies a real contract migration item; it is not permission to omit an applicable product.",
            "",
        )
    )
    return "\n".join(lines)


def _registered_input_consumers(
    config: ProjectConfig, register: list[InputRecord]
) -> dict[int, tuple[str, ...]]:
    bindings: dict[str, set[int]] = {}
    for phase in PHASE_SPECS:
        input_numbers = phase.load_class().input_numbers
        if input_numbers and config.input_register.phase_binding == "pinned":
            bindings[phase.id] = set(input_numbers)
        else:
            bindings[phase.id] = {
                record.no for record in register if record.primary_phase == phase.id
            }
    return {
        record.no: tuple(
            phase_id
            for phase_id in (item.id for item in PHASE_SPECS)
            if record.no in bindings.get(phase_id, set())
        )
        for record in register
    }


def _external_is_configured(config: ProjectConfig, spec: ExternalInputSpec) -> bool:
    value = getattr(config.paths, spec.config_key.removeprefix("paths."))
    return bool(value)


def _plain(value: str) -> str:
    return re.sub(r"[*`]", "", value).strip()


def _cell(value: str) -> str:
    return (
        str(value).replace("\ufffd", "–").replace("|", "\\|").replace("\r", " ").replace("\n", " ")
    )


def _normalise_format(value: str) -> str:
    return _plain(value).replace(".", "").strip()


def _csv_or_dash(values, *, code: bool = False) -> str:
    items = [str(value) for value in values]
    if not items:
        return "—"
    if code:
        return ", ".join(f"`{_cell(value)}`" for value in items)
    return ", ".join(_cell(value) for value in items)
