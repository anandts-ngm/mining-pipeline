# Phase Contracts

This page is the compact phase specification. Shared evidence, QA/QC, CRS, naming, and packaging
rules are defined once in the other v2 documents.

## Contract shape

A phase contract declares:

- source assets and accepted predecessor products;
- product groups and their applicability conditions;
- deterministic or AI-assisted processing;
- acceptance checks and evidence role;
- explicit gaps and the next consumer.

The implementation may add useful derived products. It may not omit a declared applicable product,
seal an unreadable product, or treat a generated placeholder as an acquisition.

## Foundation and preliminary targeting

| Phase | Consumes | Core products | Acceptance and handoff |
| --- | --- | --- | --- |
| **00 Raw archive** | Every resolved source asset and register row | Source inventory, SHA-256 register, integrity log, source readme, toolchain inventory | Every resolved file has identity, size, hash, readable/missing state, and immutable source path. Unregistered files found in configured roots are registered in passing. |
| **01 Data audit and master GIS** | Phase 00 inventory, licence boundary, source metadata | Master GeoPackage, portable QGIS project, boundary/CRS audit, georeference work register, confidence register, index map | Licence geometry and target CRS are valid; QGIS sources resolve. Phase 01 identifies georeference work but does not invent control points or claim unperformed georeferencing. |
| **02 Remote sensing** | Phase 00/01, available DEM and satellite sources | Valid COGs, terrain/remote-sensing support layers, anomaly candidates, QGIS project, QA/QC report | Rasters open, share declared CRS/nodata semantics, cover their recorded area, and retain source-scene lineage. Preprocessed or interpreted support is not automatically a validated alteration anomaly. |
| **03 Geology, metallogeny, and 03A** | Phase 00/01; Phase 02 support when available; historical maps, reports, occurrences, CMCS snapshots | Georeferenced/digitised geological evidence, structures, occurrences, source traceability, deposit model, synthesis report, QGIS review project | Every used feature names its source asset and confidence. Georeferencing residuals and scale are recorded. AI-derived features retain prompt/model/review lineage. Correlated map derivatives are not double-counted. |
| **04 Preliminary prospects** | Accepted Phase 01/03 products; Phase 02 support | Candidate cells/polygons, preliminary score table, evidence sheets, priority map, QGIS project | Resolved evidence is actually consumed. Prospects are real non-empty geometries when evidence supports them, and each score component identifies its source. A zero-prospect result is accepted only after proving there was no usable prospect evidence. |

Phase 04 is a desktop hypothesis stage. Its score is not carried forward as final evidence; Phase 10
recomputes target merit from the accepted campaign evidence.

## Field and survey enrichment

| Phase | Consumes | Core products | Acceptance and handoff |
| --- | --- | --- | --- |
| **05 Drone/LiDAR/photogrammetry** | Acquired survey campaign; Phase 04 priorities when available | Asset/block register, coverage, DTM/DSM, orthomosaic or portable mosaic, point-cloud QA, structural/outcrop interpretation, QGIS/3D project, handoff report | Acquired blocks are reconciled and spatial products open in the project CRS. Coverage and gaps are explicit. Products outside the licence may remain context, but execution targets are clipped to the licence. |
| **06 Recon mapping and pXRF** | QField/capture exports, pXRF readings, available Phase 04/05 targeting | Traverses, field observations, photographs/attachments register, pXRF screening points/register, updated field geology, QGIS project, recon report | Coordinates, identifiers, observation types, and supported instrument controls pass. pXRF is screening evidence and is never labelled laboratory assay. |
| **07 Rock/channel verification** | Sampling journal, photographs, custody/submission records, all resolved certificates | Sample register/database, QA/QC insertion log, custody and submission reconciliation, assay table, location map, QGIS project | Sample identifiers are unique and reconciled through dispatch and certificate. Differing duplicate certificates are compared by content and job metadata, never discarded by basename. Missing channel samples or certificates remain gaps. |
| **08 Orientation geochemistry** | Orientation samples, field metadata, laboratory results, pXRF overlap where available | Orientation database, depth/horizon/mesh and medium comparisons, pXRF-lab comparison, recommended systematic method | Every evaluated parameter cites observations and uncertainty; untested parameters say `DATA_GAP`. The method decision is the preferred Phase 09 design input. |
| **09 Systematic soil geochemistry** | Phase 08 method or documented design override, systematic field register, submission/custody records, laboratory certificates | Grid design, sample points/register, validated assay table, control-sample QA/QC, anomaly classes/polygons, maps and QGIS project | Grid/field products can seal without a lab. Assay/anomaly products require supplied certificates to reconcile and adverse CRM/duplicate/repeat verdicts to propagate into their product state. Percentiles use routine usable samples only. |

## Integration, execution, and delivery

| Phase | Consumes | Core products | Acceptance and handoff |
| --- | --- | --- | --- |
| **10 Integration / 10R** | Phase 04 hypotheses plus every accepted applicable enrichment product | Licence-clipped final targets, versioned merit table, target evidence sheets, decision log, risk/gap register, recommended work, integrated maps and QGIS project | Each target has target-specific sources, independent-family count, confidence and decision. Missing criteria are gaps, not implied negative geology. Support-only evidence cannot independently qualify GO. |
| **11A Follow-up design** | Latest Phase 10/10R decisions, target geometry, geology, terrain/access, applicable corridors | Target-specific trench, geophysics, infill, access/HSE and preliminary collar designs | Every geometry intersects its target rationale, stays within the licence, states assumptions, and names the evidence and expected decision value. A design is `PLANNED`, not acquired evidence. |
| **11B Acquisition/processing** | Acquired trench, geophysical, infill, access, and HSE evidence | Corrected observations, QA/QC, models, interpretations, executed-coverage register | Each campaign meets its method-specific contract. Accepted products return to Phase 10R; missing work remains `DATA_GAP`, not “completed or planned.” |
| **11C Readiness** | Latest 10R result plus executed prerequisites, permits and budget state | Final collar table/proposal, readiness matrix, work plan and QGIS project | `DRILL_READY` is possible only under the readiness rules in [Evidence and decisions](evidence-decisions.md). Preliminary collars remain clearly preliminary. |
| **99 Final delivery** | Declared accepted products from exact sealed predecessor runs | Portable GIS/QGIS/QField payload, reports/maps/tables, metadata, inventory, payload hashes, archive and archive checksum | Every payload file is inventoried and opens; QGIS has no external sources; CRS and lineage pass; archive scope is non-recursive; absent applicable products are named. Phase 99 derives no new scientific conclusion. |

## Conditional product rules

| Product | Applicable when | If the condition is unmet |
| --- | --- | --- |
| Remote-sensing alteration anomaly | A validated interpretation with source coverage exists | Retain processed imagery as support; do not score an alteration anomaly |
| Drone DTM/DSM/orthomosaic | The acquired campaign contains the required source geometry/images/point cloud | Deliver available block coverage and record the missing product |
| pXRF interpretation | Instrument readings and supported controls exist | Preserve field observations; record pXRF as a gap |
| Rock/channel assay interpretation | Sample-to-certificate reconciliation succeeds | Preserve sampling products; reject or gap only analytical products |
| Phase 09 anomalies | Routine assays and laboratory QA/QC are usable | Preserve grid/field products; no empty anomaly layer |
| Trench proposal | An exposure corridor or explicit target-specific rationale exists | Omit trench product as `NOT_APPLICABLE`; retain other follow-up designs |
| Magnetic production interpretation | Production acceptance in [Magnetics](magnetics.md) passes | Deliver provisional diagnostics, barred from scoring |
| 3D inversion | Terrain-referenced observations and inversion prerequisites pass | Record the precise blocker; do not substitute a decorative volume |
| Drill-ready collar | 10R and every required readiness item pass or is formally waived | Keep collar preliminary and readiness `PENDING` |

## Required handoff record

Every consumed phase product carries:

| Field | Purpose |
| --- | --- |
| `product_id` and `product_version` | Stable derived-product identity |
| `source_run_id` and `source_phase_id` | Exact immutable owner |
| `source_asset_ids` | Transitive raw-source lineage |
| `campaign_ids` | Acquisition-family identity |
| `evidence_role` | Decision, support, context, or control |
| `product_state` | Accepted, provisional, data gap, rejected, or not applicable |
| `crs` and vertical reference | Spatial interpretation |
| `qaqc_summary` | Applicable checks and outcome |
| `software_identity` | Tool/version needed for reproducibility |
| `created_at` | Generation timestamp, not human approval |

Consumers bind products by these records and declared product type, not by whichever similarly
named file happens to appear in a folder.
