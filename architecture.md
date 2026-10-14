# Architecture

This repository is a general-purpose exploration engine. This document defines the design constraints for implementing and extending it; [AGENTS.md](AGENTS.md) defines how to work in the repository. The [modular exploration design](MODULAR_EXPLORATION_ENGINE_DESIGN.md) contains the broader scientific design and migration proposals. Implemented behavior is established by code, contracts and tests, not by a design proposal alone.

## General-purpose solutions

- Implement capabilities that work across configured projects and supported source types. Keep project paths, parameters, mappings and mineral-system choices in configuration instead of embedding project names or geographic assumptions in algorithms.
- Add a special case only when a source format, physical method or explicit requirement makes it necessary. Explain its basis, isolate it in the appropriate adapter, strategy or configuration, and test the behavior. Preserve meaningful sensor and method differences.
- Build the reusable capability needed by the task. Avoid speculative frameworks, redundant wrappers and parallel implementations of existing mechanisms.

## Canonical data flow

```mermaid
flowchart LR
    A[Immutable source snapshot] --> B[Source adapter]
    B --> C[Canonical payload and scientific contract]
    C --> D[Domain processing]
    D --> E[Qualified results]
    E --> F[Shared products]
```

All supported inputs must cross the canonical boundary before scientific processing. A source adapter combines format parsing with domain normalization; low-level readers only decode source records. Downstream calculations consume the established contract instead of independently interpreting original spreadsheets, instrument exports or source-specific column names.

Uniformity means **one consistent scientific contract and shared internal conventions**, with typed payloads suited to the measurement. Tables, vectors, rasters, images, point clouds and meshes retain their geometry, resolution and spatial or interval support. A single file extension or flat table cannot preserve all of these meanings. Preserve original source bytes and convert or reference their payloads without discarding information.

- Reuse [normalized_data.py](src/mining_pipeline/core/datasets/normalized_data.py) for versioned observation tables and Parquet transport. Scientific table schemas belong to their domain adapters, not to the transport layer.
- Reuse [scientific_contract.py](src/mining_pipeline/core/datasets/scientific_contract.py) for quantities, units, spatial declarations, quality, uncertainty and provenance. Extend these shared mechanisms when a supported representation is missing instead of creating a competing normalization layer.
- Preserve source IDs, original record locators, hashes, units, coordinates, CRS and axes, vertical datum, detection limits, censoring, QA/QC and uncertainty. Preserve band identity and radiometric processing for imagery. Keep unknown declarations explicit.
- Keep observations, derived results, predictions and interpretations distinguishable. A normalized file or valid contract does not establish scientific validity; consuming methods enforce their physical prerequisites.
- Bind cached results to source content, adapter and algorithm code, parameters, contracts and software versions. Reuse valid unchanged results and invalidate affected descendants when dependencies change.

Canonical adoption is staged. For a changed consumer, establish and test its public path through this boundary; do not claim repository-wide adoption from the presence of shared classes alone. Source inspection and intake diagnostics may read original files without treating them as processing-ready observations.

## Satellite processing

ASTER, Sentinel-2 and Landsat adapters use the shared [spectral contract](src/mining_pipeline/core/remote_sensing/spectral_contract.py) inside `ScientificDatasetContract.provenance.parameters`. This extends the existing canonical contract without creating a second raster store or a competing source identity. The declaration records original bands, VNIR/SWIR/TIR region, radiometric quantity, attributed wavelengths where known, nominal sensor sampling, supplied raster spacing, and the state and basis of each processing stage.

The common sequence is source identification, sensor-specific calibration, quality screening, spatial alignment, supported analysis, and qualified evidence publication. Atmospheric correction, terrain/illumination correction and emissivity retrieval have explicit states; missing processing remains unrecorded or not applied. Sharing the sequence does not make those corrections interchangeable across instruments.

- Optical methods distinguish top-of-atmosphere and surface reflectance. Thermal methods distinguish radiance, temperature and emissivity; a temperature raster cannot satisfy an emissivity prerequisite. Sensor-specific band ratios retain their own formulas and references.
- Consumers request physical quantity, spectral region, calibration, masks and spatial support through `require_spectral_processing`. Qualification for an analytical method does not establish a mineral identity or independently validate a drill target.
- Preserve native telescope support and any coarser supplied raster spacing separately from the output grid. Resampling does not improve measured spatial resolution. Geographic source spacing requires established metric support before a method that needs it can proceed.
- Native anomaly assembly requires verified producer bindings. Legacy untyped processing records and received raster tags cannot substitute for current scientific contracts; regenerate analytical products from their sources. Preserve earlier generations and received images as historical/context artifacts.
- Adaptive execution reuses the same numerical methods. Small optical workloads use CPU; supported larger workloads can use bounded CUDA tiles. Record actual backend, memory policy and fallback. Runtime free-memory readings do not define geological evidence or invalidate an otherwise unchanged numerical cache.

The registered `remote-sensing.process` operation routes Sentinel-2 L2A and Landsat 8/9 Collection 2 through their existing adapters, and EnMAP L2A, PRISMA L2D, EMIT L2A/L2B, ASTER GED, archived AST05 and ECOSTRESS through the same canonical publication boundary. Native readers preserve provider wavelengths, calibration, masks, GLT/grid geometry, uncertainties and product versions. Windowed and spectrum-batched processing limits memory; per-area pixel QA establishes usable coverage independently of scene-wide cloud statistics. Unsupported product variants remain explicit errors, not successful placeholder adapters. See [SATELLITE_TERRAIN_WORKFLOWS.md](SATELLITE_TERRAIN_WORKFLOWS.md) for specifications, supported variants and prerequisites.

`Satellite_Evidence.json` binds portable products and their contracts. Declared same-product mosaics preserve native support, masks and acquisition priority; they replace representations without adding evidence votes. Optional physically qualified screening rules bind thresholds, units, rationale, uncertainty criteria and mineral-system hypotheses to exact raster/contract hashes, polygon outputs and three-state coverage masks. Sealed support polygons enter the existing Phase 03/04 evidence mechanism. Phase 10 consumes verified support matching the target's declared mineral system under `target-merit-v2.1`, with the strongest declared fraction capped by the one remote-sensing-family weight. Missing hypotheses abstain, legacy untyped support classes cannot score, and heuristic points do not become posterior probabilities. Provider mineral libraries may contain vegetation and artificial materials; nonzero class codes alone are not geological support.

Campaign processing defaults to `profile: "essentials"`: requested evidence and downstream screening/mosaic dependencies select products and contributing bands before processing. Full calibrated hyperspectral cubes, unrelated optical/thermal products and inspection rasters are opt-in through explicit scene `products` or `profile: "all"`. A hyperspectral acquisition without requested analysis supplies a small physical visible-wavelength context; a feature request retains only the calibrated band and uncertainty subsets necessary to reproduce it. Required masks, uncertainty and provenance remain dependencies even when they are not catalogue or map layers. Existing direct adapter calls without a selection retain their full-product compatibility behavior.

The campaign boundary is passed to every adapter for native-grid windowing and polygon masking. Project display CRS does not imply resampling every measurement to that CRS; native support and original pixel locators remain explicit. Multiple licence geometries can be reported separately using `area_id_column`. Legitimate non-overlap and fully masked acquisitions produce `unavailable` scene records, without publishing partial rasters or discarding valid scenes. Metadata, calibration and integrity errors remain fatal. Screening selects by `scene_id` plus `product_name`; multi-scene dependency planning requires an explicit acquisition selector. Verified reuse within an owned output directory binds input content, AOI, selections, processing code and software; changed dependencies require a new result directory.

QGIS presentation reuses the shared project-profile mechanism. The essentials project contains the selected optical context, qualified geological/support layers and explicit layer requests, while a separate inventory project provides diagnostic access without duplicating scientific payloads. Exact provider classes use categorical renderers. All quantitative layers consume the shared scientific colour scheme and common physical limits for comparable products.

## Terrain and computing resources

The shared terrain adapter binds elevation and derivatives to their original source, declared product, scale/offset, masks, surface meaning and vertical datum. Default profiles cover Copernicus GLO-30 DSM (EGM2008), GEDTM30 modelled ground (EGM2008), and optical-stereo AW3D30 DSM (EGM96). Use explicit product/profile identities; do not infer a sensor from an input register number. Keep the products separate, and resolve vertical references before numerical comparison or substitution.

PALSAR imagery, terrain and derivatives are retired from active processing and terrain selection. Preserve immutable sources and historical results. A source calibration conflict or unresolved declared use condition prevents analytical promotion while its source can still be archived. Phase00 snapshots include the elevation declaration and its named ancillary assets. Downstream terrain and map consumers select verified elevation products and derivatives from the same parent rather than relying on legacy filenames.

`terrain.process` standardises separate GLO30 regional DSM, GEDTM30 modelled ground, AW3D30 independent comparison and qualified drone DTM/DSM roles. It derives slope, aspect, hillshade, curvature and neighbourhood terrain measures from calibrated metres and original masks, preserving each source's native support. Licence polygon masking is explicit. Cross-datum comparisons require a hashed verification record covering the comparison's CRS and extent; a DSM–DTM difference is not an inferred datum correction or independent accuracy estimate. Drone preference requires finer effective support and independently measured checkpoint accuracy within declared limits. Local illumination is computable from declared solar geometry without claiming a reflectance correction or cast-shadow model.

Terrain essentials retain each separately declared elevation surface and derive only slope and hillshade on the preferred qualified ground surface or explicitly identified topographic fallback. Global/per-source `derivatives` select additional calculations. Comparisons and hydrology are opt-in; `profile: "all"` preserves full inspection processing. Selecting a DSM fallback never relabels it as bare-earth terrain.

Resource admission precedes large sensitivity allocations. Magnetic kernels can spill from RAM to an owned disk store at unchanged float32 precision when live memory is insufficient; the established stable numerical budget still determines whether the configured calculation uses float64 on-demand kernels. Three-dimensional DC/IP selects the existing float64 dense or bounded sensitivity implementation against available memory and storage, recording the resolved mode in dependencies. These limits cover the stated sensitivity workspaces, not sparse-factorisation fill-in or the entire process. Runtime measurements must name the data scope, mesh, stopping status and uncertainty assumptions; subset timings do not establish full-survey runtimes.

## Magnetic processing

`magnetics.process` ([engine/workflows/magnetics.py](src/mining_pipeline/engine/workflows/magnetics.py)) is the only magnetic processing workflow: conversion, normalization, corrections, QA/QC, gridding and inversion. A campaign given `ip_delivery` reuses that `ip.process` run's 2.5-D sections; otherwise it inverts the IP lines itself. Either way the section settings start from the project's `ip_survey.inversion_settings`, the same declaration `ip.process` starts from, so neither path falls back to bare defaults. A run may refine them for its own lines (`settings` or `section_settings` on `ip.process`, `ip_section_settings` on `magnetics.process`), and every section records the settings it used. Phase 10 integration never processes acquisitions. It binds the finished campaign named by `paths.phase11_magnetic_deliverables`, or delivered processed TMI found under `paths.phase10_magnetic_source`, and otherwise records magnetics as a data gap. Either kind of support is displayed but does not score.

## Inversion performance decisions

These were measured on the Zuun (Nergui Undur) surveys in October 2026. They change how fast an inversion runs, not what it estimates; keep them unless a new measurement says otherwise.

**Magnetic inversions are tiled when the dense kernel will not fit in memory** (`core/magnetics/tiling.py`, settings `inversion_tile_size_m` and `inversion_tile_buffer_m`). A prism sensitivity kernel is readings × cells (× 3 for MVI). Past the memory budget SimPEG recomputes it for every product (`forward_only`), and a vector inversion that needs about 800 products then takes hours. Tiling splits the readings into square tiles. Each tile gets a local octree with the global mesh's origin and base cell, refined like the global mesh under the tile and a buffer around it, and elsewhere following the ground with cells at most four base cells wide. Wide cells straddling the ground would otherwise average magnetisation with air and lift the source towards the readings.
- Every local cell is a union of global cells, so the projection (SimPEG `TileMap`) is exact volume averaging, and each global cell lands in exactly one local cell per tile. That keeps the sensitivity diagonal exact: per-tile Cartesian Grams are summed on the global cells.
- The global model map (identity, or spherical for MVI) is applied once before the projection, because only Cartesian magnetisation can be averaged between cells.
- Zuun regional scope (10,179 block-averaged readings, 392,002 active cells, 1 km tiles, 250 m buffer, 21 tiles):
  - MVI kernel: 44.6 → 6.6 GiB.
  - One product: 36 → 0.41 s.
  - Full MVI (Cartesian plus spherical with sparse IRLS): about 8 h → 7 min.
  - The tiled prediction of the untiled model differed by 0.5 nT RMS (99th percentile 2.1 nT, one reading 11.5 nT) against a 2 nT noise floor.
  - The tiled MVI's amplitude correlated 0.999 with the untiled model, and their strongest-decile cells overlapped 98%.
- Not adopted:
  - Reusing kernels across ensemble members: a tiled kernel builds in seconds.
  - Warm-starting ensemble members from the base model: it would pull them towards it and understate the spread the ensemble exists to show.
  - A GPU kernel: after tiling the CPU is no longer the limit, and single-precision prism kernels need their own accuracy proof.

**MagArrow flights convert in parallel** (`acquisition.CONVERTER_WORKERS`, four at a time). Each flight runs the external converter into its own content-addressed cache folder, so concurrent conversions cannot collide.

**2.5-D DC/IP lines solve with single-threaded SuperLU.** `linear_solver="auto"` selects SuperLU on 2-D meshes and MKL Pardiso on 3-D (`core/ip/linear_solver.py`). A line system has a few thousand nodes, and Pardiso's thread start-up then costs more than the solve. On ZN-L7 one DC/IP inversion took 41.8 s with Pardiso on all threads, 32.6 s on four threads, and 25.5 s with SuperLU. Several lines, each running a 32-thread Pardiso beside the magnetics, also oversubscribed the cores.

**IP sensitivity-ensemble members run in parallel processes** (`ensemble_workers`). The members are independent fits: parallel and serial runs give identical models (tested). Each worker is held to one thread. A script that launches the pipeline must guard its entry point with `if __name__ == "__main__":`, because Windows starts worker processes by re-importing the launching script; the installed `mining-pipeline` command already does. ZN-L7 with depth of investigation and the full ensemble: about 15 min (Pardiso, nine lines at once), 3.8 min (SuperLU, serial members), 2.5 min (eight workers). The magnetics were running on the same machine throughout.

## Shared scientific colours

[color_ramps.py](src/mining_pipeline/products/color_ramps.py) implements the shared scientific colour scheme (serialization version 2.0.0), using published reference palettes consistently across projects. Quantitative renderers reuse its palettes, physical limits and normalization: cividis for sequential quantities and elevation, Moreland's coolwarm for signed quantities with light neutral at physical zero, twilight for directions, and gray for hillshade. The historical `spectral` palette identifier resolves to cividis; its former rainbow implementation is retired. Geological categories and chronostratigraphic colours remain separate categorical legends. Age colours use the published CGMW/ICS RGB codes in [chronostratigraphy.py](src/mining_pipeline/core/geology/chronostratigraphy.py), with the reference workbook pinned by SHA-256. Formal subdivisions use their own chart colours; regional subdivisions without a matching chart unit retain the parent colour and explicit age label.

`ColorScale` records the quantity, units, exact Matplotlib palette version, limits, centre, source range, saturation and masking rules. Comparable acquisitions/models use pooled or explicit common limits. Resistivity and conductivity may use logarithmic display normalization; nonpositive values are excluded from that display while the scientific values remain unchanged. NoData is transparent and distinct from physical zero. QGIS, browser textures/legends, native views and reports consume the same scale where that quantitative handoff is implemented; pre-coloured historical images retain their source qualification rather than acquiring invented numerical legends.

## Evidence combination and drill calculation

Drill designs are calculated (`drilling.calculate`) from an ensemble of plausible models rather than read from one weighted map. It is the only producer of drill holes, and nothing else in the engine plans trenches or surveys: trench, collar and follow-up programme planning (the former Phase 11 phase and `magnetics.followup`), IP survey line planning (the former `ip.plan`) and the trench, infill-soil and survey candidates and recommended next work of Phases 09 and 10 are retired until trench and survey design are rebuilt on this calculation. Each independent source contributes belief masses for target, against target and uncommitted (`core/interpretation/volume_stack.py`); ground a source cannot see is uncommitted, never scored as absent. Products of one survey (several inversions, several lines of one campaign) are pooled into one source before Dempster's rule combines independent sources, so a survey cannot corroborate itself.

- A realisation (`core/interpretation/target_model.py`) draws one option per source: a geological model, one accepted member of each geophysical ensemble with each competing reading, one threshold bracket. Persistence across realisations defines target volumes. It is a frequency over the stated plausible models, not a probability of mineralisation.
- Geological models are conditioned on the contacts logged in holes: each logged change between two modelled units is a point on the younger unit's surface (`geological_model.assign_logged_contacts`). Competing structural explanations, such as an intrusion built as a gently dipping sheet, are sampled jointly with the other assumptions. Weighting the models by drill-log likelihood (`core/geology/scenario_weighting.py`) is applied only when it predicts held-out holes better than equal weights. At Zuun it did not (held-out Brier score 0.88 weighted against 0.68 equal), so the models count equally there.
- A source's reliability is a measured property where the data allow. At Zuun the logged host rock did not discriminate mineralisation (8-9% of composites at follow-up grade in either intrusive), so the host-rock source is neutral. Drilled intervals speak for the ground around them under competing continuity options rather than one assumed range.
- Positions of logged and sampled intervals carry their collar and trajectory uncertainty (`core/drilling/positions.py`); digitised collars are corrected by field-located control points, never treated as surveyed.
- Complete trajectories are searched jointly (`core/drilling/planning.py`) and ranked over a sweep of trade-offs between expected true-width target metres, expected information gain about the competing interpretations (`core/drilling/information.py`) and metres drilled. Interval forecasts include declared drilling deviation.
- Laboratory assays, historical analyses and field screening enter as separate sources with their own reliabilities; unanalysed elements are absent from the evidence, not zero.
- Predictions used for hold-out checks are written before the withheld observations are read.

## Module responsibilities

Raw-reading operations use their complete resolved source snapshots, including native-specification dependencies, to bind the existing sealed Phase 00 archive baseline. A registered source changed before an operation is rejected unless the established exact scoped transition authorises it; mutation during execution and resume identity remain separately checked. Derived-only operations do not become consumers of unrelated raw archives, and a new project cannot invent a prior checksum baseline.

Portable delivery retains producing-phase and bound-predecessor input ancestry, with original raw paths, hashes and Drive identities from preserved sealed registers. This phase input scope may be broader than the actual contributors to an individual output and is labelled accordingly; archive membership alone does not establish contribution. Delivery format 1.2 additionally records canonical declared inputs where a delivered scientific contract binds the artifact's exact path and bytes within its producer phase. Missing or ambiguous raw-register matches remain explicit, and outputs without such contracts retain the broader phase scope. Verification recomputes both scopes from frozen snapshots, contracts and records; formats 1.0 and 1.1 remain readable. Original bytes, processing dependencies and scientific validity remain separate claims.

| Location | Responsibility |
|---|---|
| `core/datasets/` | Shared dataset identities, contracts, normalization transport and provenance. |
| Domain modules under `core/` | Source readers and adapters, scientific transforms, interpretation and planning. |
| `engine/` | Input discovery and snapshots, execution registration, run storage and publication coordination. |
| `phases/` and `cli.py` | Thin entry points that resolve configuration and coordinate existing capabilities. |
| `products/` | Shared rendering of supplied scientific results into maps, viewers, tables and reports. |
| `config/` | Project inputs, parameters, profiles and declared methodology choices. |

These locations are under `src/mining_pipeline/`, except the repository-level `config/` directory.

- Keep scientific calculations in cohesive domain modules. Core code must not depend on orchestration or product rendering; product code must not depend on run contexts or phases.
- Keep low-level acquisition readers independent of normalization storage and workflows. The domain adapter connects readers to canonical normalization and scientific declarations.
- Reuse [phase_registry.py](src/mining_pipeline/engine/phase_registry.py) and the existing workflow execution mechanisms. Add capabilities through the established registry rather than a separate execution framework.
- A phase id can own registered operations without a phase implementation (`PhaseImplementation.OPERATIONS`). Phase 11 is such an id: it keeps the run storage, execution policy, `--input-run` selection and delivery position of the geophysics and drilling operations registered under it (`magnetics.normalize`, `magnetics.process` with its inversions and bodies, `magnetics.coverage`, `ip.process`, `ip.report` and the `drilling.*` operations), but phase selections skip it and `--only 11` is refused in favour of `--workflow`.
- Render the same qualified results through shared products. Presentation code must not recalculate scientific quantities differently for each output format.

## Extending a module

1. Find the existing capability and its callers, contracts and tests before adding code.
2. Reuse its public interface when it already meets the need. If a capability is missing, extend the responsible module with a focused function, type or explicit parameter that other callers can reuse.
3. Keep interfaces explicit and preserve existing callers, or migrate them deliberately with coverage. Create a new cohesive module when the responsibility is genuinely distinct; do not turn a shared module into a collection of unrelated helpers.
4. Wire the capability through existing adapters, configuration, workflows and products. Consolidate duplicate implementations as their callers migrate.
5. Verify public behavior, scientific invariants and representative inputs. Use the existing [architecture tests](tests/test_architecture.py), [scientific contract tests](tests/test_scientific_contract.py) and relevant domain tests; extend coverage when behavior or boundaries change.

For example, supporting another drill-log workbook layout should extend the drilling reader/adapter and normalize to the existing drillhole contract. The downstream processing and rendering should continue using the same interfaces. A new physical method belongs in its domain module and declares its own prerequisites.
