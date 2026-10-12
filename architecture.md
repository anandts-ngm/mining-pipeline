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

New EnMAP, PRISMA, EMIT, ASTER GED and ECOSTRESS adapters must adopt this boundary before their products enter analytical consumers. Their presence in the design document does not establish implemented source support.

## Terrain and computing resources

The shared terrain adapter binds elevation and derivatives to their original source, declared product, scale/offset, masks, surface meaning and vertical datum. Default profiles cover Copernicus GLO-30 DSM (EGM2008), GEDTM30 modelled ground (EGM2008), and optical-stereo AW3D30 DSM (EGM96). Use explicit product/profile identities; do not infer a sensor from an input register number. Keep the products separate, and resolve vertical references before numerical comparison or substitution.

PALSAR imagery, terrain and derivatives are retired from active processing and terrain selection. Preserve immutable sources and historical results. A source calibration conflict or unresolved declared use condition prevents analytical promotion while its source can still be archived. Phase00 snapshots include the elevation declaration and its named ancillary assets. Downstream terrain and map consumers select verified elevation products and derivatives from the same parent rather than relying on legacy filenames.

Resource admission precedes large sensitivity allocations. Magnetic kernels can spill from RAM to an owned disk store at unchanged float32 precision when live memory is insufficient; the established stable numerical budget still determines whether the configured calculation uses float64 on-demand kernels. Three-dimensional DC/IP selects the existing float64 dense or bounded sensitivity implementation against available memory and storage, recording the resolved mode in dependencies. These limits cover the stated sensitivity workspaces, not sparse-factorisation fill-in or the entire process. Runtime measurements must name the data scope, mesh, stopping status and uncertainty assumptions; subset timings do not establish full-survey runtimes.

## Shared scientific colours

[color_ramps.py](src/mining_pipeline/products/color_ramps.py) defines NETGROUP colour policy version 2.0.0. Quantitative renderers reuse its palettes, physical limits and normalization: cividis for sequential quantities and elevation, Moreland's coolwarm for signed quantities with light neutral at physical zero, twilight for directions, and gray for hillshade. The historical `spectral` palette identifier resolves to cividis; its former rainbow implementation is retired. Geological categories and chronostratigraphic colours remain separate categorical legends.

`ColorScale` records the quantity, units, exact Matplotlib palette version, limits, centre, source range, saturation and masking rules. Comparable acquisitions/models use pooled or explicit common limits. Resistivity and conductivity may use logarithmic display normalization; nonpositive values are excluded from that display while the scientific values remain unchanged. NoData is transparent and distinct from physical zero. QGIS, browser textures/legends, native views and reports consume the same scale where that quantitative handoff is implemented; pre-coloured historical images retain their source qualification rather than acquiring invented numerical legends.

## Module responsibilities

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
- Render the same qualified results through shared products. Presentation code must not recalculate scientific quantities differently for each output format.

## Extending a module

1. Find the existing capability and its callers, contracts and tests before adding code.
2. Reuse its public interface when it already meets the need. If a capability is missing, extend the responsible module with a focused function, type or explicit parameter that other callers can reuse.
3. Keep interfaces explicit and preserve existing callers, or migrate them deliberately with coverage. Create a new cohesive module when the responsibility is genuinely distinct; do not turn a shared module into a collection of unrelated helpers.
4. Wire the capability through existing adapters, configuration, workflows and products. Consolidate duplicate implementations as their callers migrate.
5. Verify public behavior, scientific invariants and representative inputs. Use the existing [architecture tests](tests/test_architecture.py), [scientific contract tests](tests/test_scientific_contract.py) and relevant domain tests; extend coverage when behavior or boundaries change.

For example, supporting another drill-log workbook layout should extend the drilling reader/adapter and normalize to the existing drillhole contract. The downstream processing and rendering should continue using the same interfaces. A new physical method belongs in its domain module and declares its own prerequisites.
