# Acceptance repairs and satellite/terrain implementation

Implementation is based on `ad46624`, developed in the `mp-acceptance` worktree.
The changes were byte-verified into the main `mining-pipeline` working folder on
`main` before publication. The later essentials refinement was
developed in `mp-satellite-essentials` and is also integrated. Its full suite ran
on the frozen integration tree; static and installed-wheel checks ran from main.
The structural targeting work in `mp-structure` is separate. Drill-targeting
findings deferred in `BACKLOG.txt` remain deferred; no proposed drill programme
was recalculated as part of this work.

## Essentials refinement and current validation

Campaigns now default to essential products. Explicit products or `profile: "all"`
enable further analysis. Dependencies are selected before reading/calibrating
pixels, including the required bands for declared spectral features. The full
raw spectral acquisitions remain available; a three-band context alone does not
constitute a mineral analysis. QA, uncertainty and reproducibility dependencies
needed by selected products remain bound to those products.

Shared AOI handling crops all supported scene adapters on their native grids,
including polygon masks and transformed north/south-hemisphere test cases. No
licence-specific coordinates are embedded. EnMAP now honours QA raster validity
masks. Legitimately empty or cloudy scenes are recorded as unavailable while
valid scenes proceed; invalid metadata remains a hard error. Screening selects
an exact scene when product names repeat. Missing evidence is not negative
evidence. Cache reuse verifies source, specification, code and output identities.

The essentials QGIS project excludes unrequested diagnostic layers from its
registry. A separate inventory project references the same scientific rasters.
Terrain retains the declared source elevations and defaults to slope/hillshade
from the preferred qualified source; other derivatives and comparisons are
optional. The shared scientific colour scheme changes were preserved, including
QGIS metadata, cyclic directions and geological-age corrections.

| Real-data check | Result |
| --- | --- |
| Five satellite scenes over Nergui Undur | 26.54 seconds |
| Terrain essentials | 1.63 seconds; 19 previous rasters reduced to 4 |
| Satellite output footprint | 583.94 MB previous full outputs versus 3.12 MB essentials |
| Retained satellite values and masks | 1,743,884 band-pixels identical; no mask mismatches or valid pixels outside the licence |
| QGIS review | 56 previous layers reduced to 10; separate 34-product satellite inventory |

The size reduction combines AOI cropping and product/band selection, not lossless
compression of the same full cubes. No raw inputs or existing outputs were
deleted. No new mineral thresholds or drill-targeting rules were inferred.
EnMAP and PRISMA remain covered by adapter tests rather than real local
acquisitions; their access limitation is unchanged.

The new review project and real-data validation records are:

```text
C:\MINING_PIPELINE_WORK\nergui_undur\essentials_review_20261014\NerguiUndur_Essentials_Review.qgz
C:\MINING_PIPELINE_WORK\nergui_undur\essentials_review_20261014\Satellite_All.qgz
C:\MINING_PIPELINE_WORK\nergui_undur\satellite_essentials_20261014_v01\Essentials_Validation_Verified.json
C:\MINING_PIPELINE_WORK\nergui_undur\terrain_essentials_20261014_v01\Execution_Summary.json
```

Use the verified satellite validation file: the initial validator used boundless
reads on a rotated AST05 grid and produced a false mismatch. Clipped native-window
reads resolved that comparison; the processing code and output values did not
change.

Latest verification: **4,012 tests passed, 7 skipped**, no failures/errors, in
**353.18 seconds**. Both installed-wheel tests passed separately. Ruff, formatting
(623 files), ty and lock validation passed from main. The five other skips reflect
Windows network-isolation/symlink privileges. Warnings remain in the logs.
Artifacts, wheel hash and integration hashes are in
`C:\MINING_PIPELINE_WORK\satellite_essentials_20261014`. The initial acceptance
results below remain as historical validation.

## Acceptance repairs

- Raw-reading operations now bind and check the existing immutable Phase 00
  baseline using their actual resolved dependencies, including native specs.
  Exact scoped change authorizations and resume identity remain enforced.
- Delivery 1.2 includes verifiable phase-input ancestry and finer canonical
  declared-input lineage when a scientific contract binds the output bytes.
  Original raw paths, hashes and registered Drive IDs are retained. Opaque older
  outputs still have phase scope; their exact contributors are not invented.
- The final PDF includes per-target source attribution. Tests now cover actual
  IP3D model qualification through sealed operation/export to PDF, as well as
  Phase 01 GCP residuals and Phase 09 executed-grid facts.
- Both body-measurement paths share DOI validity and denominator rules.
- Phase 04 weights and class bands come from the packaged methodology resource,
  including the reviewed and automated scoring paths.
- Previously repaired predecessor-mutation and forged-policy guards remain in
  the regression suite.

## Satellite and terrain implementation

See [SATELLITE_TERRAIN_WORKFLOWS.md](SATELLITE_TERRAIN_WORKFLOWS.md) for APIs,
specifications and physical limits. New registered operations are
`remote-sensing.process` and `terrain.process`.

Native processing now covers EnMAP, PRISMA, EMIT, ASTER GED, archived AST05 and
ECOSTRESS alongside the existing Sentinel-2 and Landsat adapters. Every product
retains its canonical scientific contract. Pixel QA is evaluated per licence;
scene-wide cloud percentages do not reject clear parts of an acquisition.
Mosaics preserve acquisition priority, valid zero, masks, physical quantities and
native support. Mineral categories require an identical provider taxonomy.

Explicitly configured spectral features and support rules publish source-bound
polygons and unknown/observed/criterion-met masks. The full native-processing →
sealed-output → automatic-registration → Phase 03/04 resolution → portable-export
path is tested. Phase 10 can use verified support matching the target's declared
mineral system, capped at the one five-point remote-sensing family weight.
This is heuristic evidence, not a calibrated mineralisation probability.

Terrain outputs standardise GLO30 regional DSM, GEDTM30 modelled ground, AW3D30
comparison and independently qualified local drone surfaces. Derivatives and
comparisons retain calibration, vertical datum, original masks and sampling.
Local solar incidence is available; optical reflectance terrain correction and
cast-shadow modelling have **not** been claimed or silently applied.

## Downloaded sources

Scope: entire **176.659 km² Nergui Undur licence**, prioritising Zuun.
NASA downloads completed: **20 files, 5,113,470,747 bytes (5.11 GB decimal)**,
excluding small local catalogue/provenance records.

| Collection | Files | Bytes | Acquisition |
| --- | ---: | ---: | --- |
| ASTER GED AG100 | 2 | 44,047,391 | Historical 2000–2008 composite |
| AST05 surface emissivity | 8 | 3,692,584 | 2025-08-03 |
| EMIT L2A reflectance, uncertainty, masks | 4 | 3,748,817,792 | 2026-04-06 |
| EMIT L2B classes, band depth, uncertainty/fit | 3 | 87,041,842 | 2026-04-06 |
| ECOSTRESS L2G LSTE | 3 | 1,229,871,138 | 2026-09-12 and 2026-09-01 |

Sources follow the existing raw-data folders:

- `C:\MINING_PIPELINE_INPUTS\nergui_undur\1. Geological Data Acquisition\2. Remote Sensing\2.1 Satellite Imagery\2.1.1 ASTER\01. Raw Data Collection\Provider Products 2026-10-13`
- `C:\MINING_PIPELINE_INPUTS\nergui_undur\1. Geological Data Acquisition\2. Remote Sensing\2.1 Satellite Imagery\2.1.9 Other Imagery\01. Raw Data Collection\Provider Products 2026-10-13`

Each downloaded file has a SHA-256 provenance record. Catalogue results,
acquisition plans and resumable downloader scripts are under
`C:\MINING_PIPELINE_WORK\nergui_undur\satellite_acquisition_20261013`.
Credentials are excluded from those records and from the repository.

EnMAP data access is pending the **Geoservice download account**, distinct from
the user's working `planning.enmap.org` account. PRISMA acquisitions/account access
are not available. Their processors have native-format fixture tests; no real
EnMAP or PRISMA acquisition has been processed in this run.

## Real-data checks and outputs

| Processing scope | Measured runtime | Result |
| --- | ---: | --- |
| GLO30/GEDTM30 licence comparison, 30 m | 3.77 s | 19 rasters; 196,275 valid licence cells |
| Full supplied AG100 granule | 6.20 s | 13 calibrated/uncertainty/quality products |
| Supplied AST05 scene | 2.14 s | Five emissivity bands and two QA layers |
| EMIT L2A licence bounding-box crop | 61.92 s | Reflectance + uncertainty, 457×288×285 per cube |
| EMIT L2B licence crop | 2.50 s | Eight class, depth, fit and uncertainty layers |
| ECOSTRESS 2026-09-01 licence crop | 4.54 s | 14 products with masked invalid observations |

These are measured scopes on this workstation, not full-country runtime promises.
Original source hashes were unchanged. The EMIT run used about 265 MB working
memory during the observed check; spectra and QA are processed in bounded windows.

EMIT QA retained all globally good bands at 59,923 of 74,166 licence pixel centres
(80.80%); every centre had at least one usable band. An independent check compared
600 raw-HDF band/pixel samples: all 536 valid values matched exactly and 64 masked
values matched the independent QA calculation. A particular absorption feature
still requires its own selected bands to be usable.

EMIT L2B contains no-match, vegetation and artificial-material library classes.
Much of this licence matches dry grass; nonzero IDs must not be presented as
economic-mineral detections. Class selection, fit, uncertainty and geological
relevance need explicit qualification before any targeting rule is adopted.

ECOSTRESS 2026-09-01 usable coverage is 40,948/54,399 licence cells (75.27%) and
1,322/1,507 cells (87.72%) inside the registered 4.924 km² Zuun polygon. The earlier
2026-09-12 granule's bounding rectangle intersected the licence, but those pixels
were provider fill. It was correctly refused and recorded as unavailable.

GEDTM30 minus GLO30 averaged −0.242 m, with RMS difference 0.982 m and range
−6.889 to +6.481 m. This is a product comparison, not independent accuracy against
surveyed ground. AW3D30's unresolved use/datum restrictions and GEDTM v1.2's
calibration conflict remain enforced.

Primary result directories:

```text
C:\MINING_PIPELINE_WORK\nergui_undur\terrain_standard_20261013
C:\MINING_PIPELINE_WORK\nergui_undur\thermal_provider_validation_20261013
C:\MINING_PIPELINE_WORK\nergui_undur\satellite_standard_20261013\EMIT_L2A_20260406_v02
C:\MINING_PIPELINE_WORK\nergui_undur\satellite_standard_20261013\EMIT_L2B_20260406_v02
C:\MINING_PIPELINE_WORK\nergui_undur\satellite_standard_20261013\ECOSTRESS_20260901_v01
```

Real-scene validation outputs are development results, not a newly issued final
drill programme. Registered-operation sealing/export are independently tested.

The unified 56-layer review project is:

```text
C:\MINING_PIPELINE_WORK\nergui_undur\satellite_evidence_view_20261014_v02\NerguiUndur_Satellite_Terrain_Review.qgz
```

Its `View_Provenance.json` binds four verified satellite manifests (44 products)
and the terrain manifest. It includes scalar layers, explicitly chosen EMIT RGB
bands, raw provider-code categories, terrain layers and the licence boundary.
Provider-code categories do not invent mineral names. All referenced paths and
scientific inventories were verified. ASTER's public campaign adds local coverage:
GED 21,724/21,724 usable licence cells; AST05 band 10 15,772/21,813 (72.31%).

## Initial acceptance validation

Final verification completed from the main working folder:

- **3,914 tests passed, 7 skipped**, no failures or errors, in **318.46 seconds**.
- The two installed-wheel tests passed separately against the rebuilt wheel.
- Ruff lint, formatting (618 files), ty, `uv lock --check` and `git diff --check`
  passed.
- Five skips reflect unavailable OS network-isolation/symlink privileges; two
  wheel checks intentionally skip in the general suite and passed in their own
  gate. Test warnings remain recorded in the logs; no global suppression or
  weakening of checks was introduced.

The full gate caught an early-rejection side effect: an invalid operation baseline
selector could create an orphan run directory. Validation now precedes run-storage
initialisation, with real/dry-run and resume regressions. A source-text parameter
test was replaced with checks of the typed domain interface and actual invalid
parameter rejection. The full suite was rerun successfully after those changes.

Logs, JUnit files, wheel hash and `Final_Validation.json` are under
`C:\MINING_PIPELINE_WORK\acceptance_checks_20261013`. Changes were uncommitted
at validation; no push, saved-run deletion or raw-data modification was performed
as part of that gate.
