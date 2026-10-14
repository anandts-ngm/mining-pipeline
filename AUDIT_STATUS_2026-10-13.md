# Acceptance audit status — 2026-10-13

**Historical review snapshot.** Subsequent implementation is recorded in
[ACCEPTANCE_AND_SATELLITE_2026-10-14.md](ACCEPTANCE_AND_SATELLITE_2026-10-14.md).
The main working folder now contains those repairs and the new
satellite/terrain workflows; the statuses below describe the earlier reviewed
commit rather than the present working files.

Overall: **partially satisfied, not fully closed**. Many acceptance regressions
have been repaired. Some capabilities were deliberately retired, and several
scientific, provenance and integration-test gaps remain.

## Scope and repository state

- Reviewed committed `main` at `ad466243e0455ead451455617cf100aebd8d1d5f`, using
  the clean checkout `C:\Users\anand.ts\Downloads\mp-cuts`.
- The working checkout `mining-pipeline` remains on
  `refactor/essentials-20261012` at `5466651`. This document describes the newer
  committed tree, not the older source currently visible in that checkout.
- The uncommitted structural-evidence work in `mp-structure` is separate from
  this acceptance audit and has not received a full acceptance gate here.
- The drill-targeting findings were deferred at the owner's request and added
  to [BACKLOG.txt](BACKLOG.txt), including the top-eight search cutoff, apparent
  thickness, structural thresholds, validation, whole-area coverage and modularity.
- This review did not change scientific code, merge branches, delete files,
  commit, push or rerun the scientific processing campaigns.

Code and test references below are relative to the reviewed checkout.

## 1. Acceptance issues

| Item | Status | Verified state and remaining limits |
| --- | --- | --- |
| Raw archive versus sealed Phase 00 baseline | **Partial** | `pipeline.py:286` restores checksum comparisons and exact scoped change authorization. Baseline selection at `pipeline.py:1055` depends on Phase 00 being selected. `engine/workflows/operations.py:389` declares operations do not consume the raw archive, so operations including `drilling.calculate` bypass that baseline comparison. Current-input snapshots detect changes during a run, not earlier divergence from the sealed archive. |
| Magnetic depth-limit and 10x threshold inseparability caveats | **Fixed and tested through PDF** | `core/interpretation/target_geometry.py:58,83` supplies the qualifications; `products/scientific_report.py:255,298` renders them. `test_scientific_report.py:498` uses real computed threshold-sensitive bodies and checks extracted PDF text. |
| IP 3D between-line regularisation caveat | **Implemented; integration coverage partial** | `core/interpretation/target_table.py:539` records the line relation and warning; `products/scientific_report.py:244` renders it. Separate tests cover actual model-to-table qualification and qualifier-to-PDF rendering. No single test was found spanning the actual model-produced warning through the final PDF. |
| Merged-field interpolated/not-measured mask | **Fixed** | Campaign writes support rasters; `products/magnetics.py:516` overlays the mask in QGIS. Tests check mask pixels, the layer and actual operation caveats in generated PDF text. |
| Anomaly-pick caveat | **Fixed and tested through PDF** | `test_mag_qualifications.py:231,251` checks computed picks/target facts reach the generated PDF with the caveat. |
| Diagnostic non-scoring qualification | **Fixed for retained generic results; old mode retired** | `products/scientific_report.py:224` renders diagnostic-only/not-a-drill-target or unassessed qualification. PDF text is tested. The old Phase 10 trial/diagnostic implementation was retired. |
| Inversion QC and body figures lack callers | **Fixed** | `engine/workflows/magnetics.py:784,1346` calls campaign figure generation. IP products generate an inversion bundle. Body figures are called by `products/inversion_figures.py`. Publication classifies the bundles and `products/scientific_report.py:488` appends them. Synthetic model-to-body-figure-to-PDF tests pass. |
| Missing entry points | **Mostly restored; some retired** | Scene/QGIS interpretation, IP report, airborne normalization, evidence registration and QGIS profile selection have entry points and tests. `pxrf.refresh` was retired; `pxrf.process` remains. Mongolian display translation was retired. See section 3. |
| Phase 09 executed-grid statistics | **Restored** | `phases/phase09_soil_grid.py:196` records executed counts, spacing, azimuth and grid type in canonical facts. Generic PDF facts render these; no dedicated Phase 09-to-PDF regression was identified. |
| Phase 04 method parameters | **Restored** | `phases/phase04_prospect_ranking.py:318` records parameters in facts; a focused phase test checks them. |
| GCP residuals | **Restored** | `phases/phase01_data_audit.py:109,254` records GCP count, RMSE and maximum residual, checks that the record binds the map bytes, and includes qualified rows in facts. Phase tests cover valid and stale records. No direct Phase 01-to-PDF regression was identified. |
| Phase 10 per-target supporting sources | **Restored in data; PDF incomplete** | `phases/phase10_integration.py:771` calculates per-target sources and exports them to GPKG/XLSX. Its report facts at lines 161–199 contain aggregate/global sources, not the per-target mapping. |
| Delivery lineage to raw path/SHA/Drive ID | **Partial** | `engine/publication/deliverables.py:327` restores original raw identity for byte-identical copies and includes transitive producer manifests/input snapshots. Derived products intentionally leave single-origin fields empty. They still lack an explicit artifact-level list of all contributing raw files and Drive IDs. A multi-input product needs multiple origins, not a fabricated single origin. |
| CI references deleted tests | **Fixed** | Current workflow targets exist, and `test_repository_policy.py::test_ci_test_targets_still_exist` passes. |
| Tests/imports still use removed IP shims | **Fixed in inspected paths** | No old `core.ip_inversion` or `core.ip_survey` references were found in source, tests, workflow or architecture documentation. Focused reader, geometry, QC, schema and operation-binding tests exercise canonical `core.ip.*` modules. This is not a coverage proof for every moved function. |
| Direct predecessor hashes change during processing | **Protection verified** | Sealed directly consumed predecessor files are checked; required and optional predecessor mutation tests reject dependent sealing. Ancestor manifest identities are validated, but reading a manifest does not recursively rehash every historical ancestor artifact. |
| Forged execution-policy bindings accepted | **Protection verified** | `engine/storage/run_manifest.py:477` validates bindings against repository-controlled policy. Seven forged-manifest variants passed rejection tests. |

## 2. Pre-existing defects

| Item | Status |
| --- | --- |
| Phase 10 remote-sensing merit is zero | **Still unavailable/deferred.** The code explicitly reports missing qualified ASTER support rather than inventing evidence. Operational restoration of that support product has not occurred. Satellite targeting evidence remains deferred under the recorded owner direction. |
| Magnetics overwrites terrain-corrected IP sections | **Fixed in reviewed path.** Existing compatible sections are reused and terrain-aware settings are shared. `test_mag_ip_support.py` passes. |
| Invented diagnostic readiness rows and survey-specific wording | **Removed with the retired Phase 10 trial/diagnostic mode.** No old `_inversion_readiness` or hard-coded 199 m centreline implementation remains. Generic diagnostic output still carries non-scoring caveats. |
| Sample-elements and fractionation choose assay methods differently | **Fixed.** Both call `assay_lab.selected_assays`; `test_ph_assay_selection.py` compares their choices. |
| Two body measurements use different DOI rules | **Partial.** Missing-support/denominator behaviour has been aligned, but negative DOI is still handled differently: `bodies.constrained_fraction` counts finite negative values as constrained, while `target_geometry._measure` excludes them. A 2x2x2 body with DOI -0.1 gives constrained fraction 1.0 versus 0.0. Generated magnetic DOI is clipped to [0,1], so this demonstrates an input-validation inconsistency, not proven damage to valid saved runs. |
| Phases 07/08/09 have inconsistent certificate/CRM rules | **Shared policy implemented and tested.** They use `survey_certificates`, `laboratory_crm_assessment` and `crm_decision`. Primary/repeat differences remain explicit domain choices, rather than separate certificate parsers. |

## 3. Retirements and consolidation

The older audit offered choices, not permission to equate every deletion with a
completed fix. Retained QC, provenance and evidence-registration capabilities
must be assessed by their live entry points and delivered results.

- Inversion and body figures were retained and wired into delivery.
- Scene/QGIS interpretation, normalization, local-layer/run-layer registration,
  georeference records and QGIS profile selection remain available.
- Result-rebuild/refresh operations and the old Phase 10 trial mode were retired.
- Core-photo AI prediction was retired; this is distinct from retaining ordinary
  core-photo handling.
- Mongolian display translation was retired; QGIS profile selection was restored.
- Some consolidation remains incomplete: Phase 04 default weights are still
  repeated in `phase04_prospect_ranking.py`, `prospect_scoring.py`, `methodology.py`
  and `config/methodology/phase04_migration.json`.

| Other proposed removal/consolidation | Current disposition |
| --- | --- |
| Old standalone handoffs, workflow-catalog remnant, publication manifest, point-cloud, filled-band and QGIS-process modules | Removed as those old modules; this does not mean every similarly named capability was removed. |
| Georeference, evidence intake and ASTER readiness | Retained with live callers. Phase 02 calls ASTER readiness; readiness is distinct from a qualified Phase 10 scoring product. |
| Shared record base | `core/datasets/sealed_records.py` is used by georeference, readiness, deposit-model, prospect-scoring, boundary-validation and intake records. |
| Shared display stretch | `products/color_ramps.py:313` supplies maps, IP, inversion figures, QGIS, body figures and target projects. |
| Config migration on every load | The call remains, but current-schema inputs return immediately. Old-schema migration is deliberately retained. |
| `target_project` | Retained behind `interpretation.qgis`. |
| Old standalone `raster_render` / `render` | Retired; current product renderers remain. |
| KOMPSAT adapter | Retired. Registered KOMPSAT imagery is explicitly reported unsupported; it is not silently treated as processed. |
| Satellite catalog | Retired. |
| Old campaign rebuild operations | Retired, including `magnetics.inversions`, `magnetics.bodies` and `pxrf.refresh`. Normal processing and report operations remain. |
| Unreachable human-review chain | Trimmed; explicit actor/reason and sealed-artifact binding remain in evidence registration. |
| `drape_terrain` | Retained with callers and acceptance/rejection tests. It supports qualified flight-drape recovery where DEM coverage is partial; it still requires reference DEM overlap. |
| Area-specific essentials QGIS presets | Retired. Generic `export --profile` selection remains, rather than the old presets. |
| Phase 06 legacy pXRF path | Retired; the campaign/`pxrf.process` path remains. |

Shared test helpers now cover raster writers, browser/Node harnesses, runs, IP,
magnetics, geochemistry, Phase 02, terrain and scenes. This review did not audit
every deleted test or prove retention of every independent-solver scenario.

Current physical Python line counts at the reviewed commit:

| Tree | Files | Lines |
| --- | ---: | ---: |
| `src` | 273 | 109,096 |
| `tests` | 325 | 74,781 |

These counts use all `*.py` files returned by `rg --files` within each tree,
including blank/comment lines. They establish the present size, not equivalence
of retained functionality or completion of every proposed consolidation.

## 4. Verification performed

The pinned development environment was reused without synchronization:
`C:\Users\anand.ts\Downloads\mining-pipeline\.venv`. The reviewed source was
selected with `PYTHONPATH=C:\Users\anand.ts\Downloads\mp-cuts\src` and working
directory `mp-cuts`; static checks used `UV_PROJECT_ENVIRONMENT` pointing to that
same environment.

- `uv run --no-sync ruff check .`: passed.
- `uv run --no-sync ruff format --check .`: passed, 598 files.
- `uv run --no-sync ty check`: passed.
- **148 focused tests passed** across the groups below.

| Group | Passed | Coverage |
| --- | ---: | --- |
| Raw baseline, execution policy, predecessor mutation, CI targets | 25 | `test_lifecycle_raw_gate.py`, `test_execution_policy.py`, three predecessor/forgery tests in `test_pipeline.py`, CI-target test in `test_repository_policy.py` |
| Moved IP responsibilities and source binding | 17 | `test_ip_survey.py`, selected reader/grouping/error/decay tests in `test_ip_inversion.py`, geometry/Huber tests in `test_ip_modular.py`, `test_ip_survey_numeric_schema.py`, operation context binding |
| Scientific reports, body figures, caveats and lineage | 58 | `test_scientific_report.py`, `test_delivery_source_lineage.py`, `test_mag_qualifications.py`, `test_mag_body_figures.py`, `test_target_report_campaign_qualification.py` |
| Entry points, evidence registration, IP reuse and shared policies | 48 | `test_ops_restored.py`, `test_ops_evidence.py`, `test_mag_ip_support.py`, `test_ph_assay_selection.py`, `test_ph_lab_certificates.py`, `test_qgis_profile.py`, `test_geo_qualifications.py` |

The report checks construct outputs and inspect extracted PDF text; they are not
merely searches for wording in source code. Expected warnings in the sampled IP
checks concerned PROJ conversion and zero-resistivity logarithms.

This review did **not** rerun the full suite, installed-wheel checks, hosted CI,
the vulnerability audit or numerical recovery campaigns. Passing these focused
checks must not be described as a newly completed full acceptance gate.

## 5. Remaining closure work

1. Apply the sealed raw-baseline comparison to operations that consume raw inputs,
   while preserving explicit scoped change authorization.
2. Deliver multi-input artifact-to-raw lineage for derived outputs.
3. Add the missing actual IP3D-model-to-final-PDF qualification regression; decide
   and test the required per-target Phase 10 PDF presentation.
4. Unify DOI validity handling, including invalid negative values.
5. Keep deferred satellite support visibly unavailable until qualified evidence
   is restored; do not count the current zero contribution as a completed fix.
6. Finish worthwhile consolidation through behavioural checks, not a line-count
   target, and run the full gate on the final integration tree.

The older note about 10.5 GB in `tmp/` and 37 July runs was not remeasured here.
No scratch files or saved runs were removed.
