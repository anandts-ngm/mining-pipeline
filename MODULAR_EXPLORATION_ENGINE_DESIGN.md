# Modular exploration engine design

Recorded: 2026-10-08.

Status: proposed design and migration plan. This document does not establish that the proposed capabilities have been implemented or scientifically validated. It does not authorize restarting stopped production processing. AGENTS.md remains the repository's execution authority.

Implementation update, 2026-10-12: ASTER, Sentinel-2 and Landsat now publish shared spectral processing declarations inside the canonical scientific contract. Their native analytical consumers require source-bound calibration, quantity, quality and spatial support; untyped legacy products are no longer promoted through those handoffs. Other satellite adapters listed below remain proposed. See [architecture.md](architecture.md) for the implemented interfaces and their limits.

## Objective

Build a general-purpose exploration engine that retains the current numbered phase structure, supported by eight cohesive scientific modules, one shared canonical scientific data layer, and one execution engine. Preserve existing appropriate physics solvers, including magnetic vector inversion (MVI), while simplifying the orchestration around them.

Reduce the codebase to its essentials and keep it modular for maintainability. Retain the scientific capabilities and shared infrastructure needed to ingest, process, validate and deliver supported exploration workflows. Consolidate duplicate implementations and retire obsolete code and unused dependencies through tested migrations. Keep modules cohesive, with clear responsibilities and explicit interfaces, so changes can be understood, tested and maintained within the relevant module.

Design decision, 2026-10-08: retain the phase-based exploration programme. Historical georeferencing and satellite remote sensing establish the evidence for prospect zones and their ranking. Select prospect areas for advancement, then focus drone acquisition, geochemistry, geophysics, and drilling/trenching on those areas.

The scientific objective is to infer plausible underground mineralization, quantify what supports each interpretation, and choose drilling that tests it effectively. Calling material economic ore additionally requires grades, recoverability and economic assumptions.

General-purpose means supporting different mineral systems and measurements through the same framework. Methods remain appropriate to each measurement; no universal inversion or classifier is assumed to detect every ore type.

## Scientific modules supporting the phases

| Module | Essential responsibilities |
|---|---|
| Georef | Coordinates, CRS, vertical datum, survey geometry, georeferencing, spatial alignment, terrain and spatial support. |
| Geochem | Sample identity, laboratory/pXRF adapters, detection limits, censoring, calibration, QA/QC, background populations and anomaly analysis. |
| Geophysics | Acquisition corrections, error models, forward modelling and inversion. Scalar magnetics, MVI and DC/IP remain core capabilities. Add Medusa gamma-radiometric processing and spectral footprint inversion as specified below. Gravity, EM and seismic may be added through validated implementations. |
| Remote sensing | Sensor-specific radiometry, masks, optical/hyperspectral/thermal analysis and qualified surface lithology and alteration evidence from the satellite layers defined below. |
| Geology | Observed lithology, structures, alteration, drill logs, chronostratigraphic age references, petrophysics and alternative geological models. |
| Inference | Combine qualified observations and physical models into competing mineralization hypotheses, with explicit assumptions and uncertainty. |
| Planning | Select drill/trench geometry and programmes against stated objectives, budgets, terrain, access and rig constraints. |
| Products | Render the same scientific results into PyVista/VTK, browser views, QGIS, tables and reports, using the shared scientific colour scheme below. |

These modules supply reusable capabilities to the existing phases. The numbered phases remain the main exploration workflow and retain their identities. Reuse cohesive domain code and existing execution mechanisms; introducing these boundaries does not require eight additional wrapper layers or a separate orchestration framework.

## Retained exploration phase flow

```mermaid
flowchart TD
    A[Immutable source snapshots and canonical contracts] --> B[Georeferencing and historical geology]
    A --> C[Satellite remote sensing]
    B --> D[Prospect zones and ranking]
    C --> D
    D --> E[Versioned selection of prospect areas]
    E --> F[Drone and LiDAR surveys over selected prospect areas]
    F --> G[Geochemistry in selected prospect areas]
    G --> H[Geophysics in selected prospect areas]
    H --> I[Integrated interpretation and target ranking]
    I --> J[Drilling and trenching design in selected prospect areas]
    J --> K[Frozen predictions and shared products]
    K --> L[Drilling and trenching observations and assays]
    L --> M[Versioned updates to evidence and prospect selection]
```

This is the default exploration programme. The execution engine resolves the artifact dependencies and physical prerequisites within these stages. Existing data can be ingested and supported domain operations can run independently when their inputs are available; they retain the selected prospect scope for focused downstream work. Missing observations remain explicit gaps and do not block unrelated supported processing. New observations produce a new model version; they do not overwrite the frozen prediction used to evaluate the previous drill decision.

| Exploration stage | Existing phase placement | Essential handoff |
|---|---|---|
| Source preservation | 00 | Immutable inputs, inventory, source identity and provenance. |
| Historical georeferencing and geology | 01 and 03 | Located historical observations, declared coordinate support, geological context and uncertainty. |
| Satellite remote sensing | 02, feeding 03/04 | Sensor-qualified surface evidence aligned with the historical/geological context. |
| Prospect delineation, ranking and selection | 04 | Ranked prospect polygons and a versioned set of areas selected for advancement. |
| Drone and LiDAR acquisition and processing | 05 | Survey plans, coverage, terrain, imagery, qualified point clouds and detailed outcrop/trench surface models for selected prospect areas. |
| Geochemistry and field observations | 06-09 | Located samples, field geology, pXRF screening, laboratory results, QA/QC and qualified anomalies within the selected areas. |
| Geophysics and integrated interpretation | Existing geophysics workflows serving 10/11 | Corrected observations, scalar/MVI and DC/IP results where supported, qualified gamma-radiometric products, body geometry, model support and updated target ranking. |
| Drilling and trenching | 11 | Prospect-scoped trajectories, trench geometry, predicted intersections, assumptions and frozen prediction records. |
| Verified delivery | 99 | Consistent scientific artifacts and shared products from the retained phases. |

Geophysics processing and interpretation must supply the evidence before final drilling/trenching geometry is issued. Keep existing geophysics workflows and phase identifiers while making that artifact dependency explicit; this table does not claim that current consumers already enforce the proposed sequence or prospect restriction.

Design decision, 2026-10-13: Phase 11 currently calculates drill holes only, through the `drilling.calculate` operation. The earlier trench, collar and follow-up programme planning (the Phase 11 phase implementation and `magnetics.followup`) is retired; trench design will be rebuilt from the ground up on the drill calculation's evidence model. IP survey line planning (`ip.plan`) and the trench, infill-soil and geophysical-survey candidates and recommended next work of Phases 09 and 10 are retired with it, to be rebuilt the same way; Phases 09 and 10 keep their soil-grid statistics, anomaly classes and corridors, target scores and qualifications. Phase 11 remains the owning phase id of the geophysics and drilling operations.

### Prospect areas define the downstream scope

Phase 04 produces prospect zones from historical/georeferenced geology and satellite evidence, ranks them with explicit assumptions and support, and records which ranked areas advance. A ranked zone is an exploration priority; its polygon does not establish an ore-body boundary. Selection can follow recorded automated ranking, budget or coverage rules, or an explicitly recorded operator choice. Provisional labels do not require an invented human approval or prevent supported work.

The prospect selection is a shared, versioned artifact reused by Phase 05 and the subsequent geochemistry, geophysics and drilling/trenching consumers. It contains stable prospect IDs, polygon geometry and CRS, source ranking/run identity, selection rule and parameters, and the decision basis. Bind downstream caches and outputs to its content hash so a changed selection invalidates the affected descendants.

- Plan drone flights over the selected prospect areas. Subsequent sampling, geophysical acquisition and drill/trench design use the same selected areas, with coverage and gaps reported per prospect.
- Retain all resolved source observations in the canonical layer, including observations outside the selected areas. Record how each observation relates to a prospect, supporting context or an exclusion from focused analysis; do not delete source records to enforce the scope.
- Keep the selected prospect polygons separate from acquisition and numerical support footprints. Flight turns, terrain context, magnetic regional corrections, inversion padding and other physically necessary support may extend beyond a polygon. Record the purpose and extent of that support; it does not automatically create another selected prospect area.
- Use configured, method-appropriate support footprints. Avoid clipping measurements or physical models at prospect boundaries when doing so would bias corrections, inversion or trajectory evaluation. Focus target proposals and interpretation products on the selected areas while retaining the provenance of supporting context.
- If the selected prospect set is absent or empty, report that condition. Earlier stages and supported diagnostics can continue; focused downstream acquisition/design must not silently substitute the entire licence as its scope.
- Later evidence may refine rankings or justify a changed prospect selection. Publish a new selection version and preserve the earlier selection, models and frozen predictions for comparison.
- Report uninvestigated areas and survey coverage explicitly. Validation based on selected prospects supports conclusions about that sampled scope; preserve the selection history when assessing wider predictive performance.

## Remote sensing for lithology and alteration

Design decision, 2026-10-08: use **Sentinel-2, historical ASTER and ASTER GED, Landsat, EnMAP, PRISMA, EMIT and ECOSTRESS** as the satellite source set for lithology and alteration analysis, with terrain support from the default elevation products below. Their adapters follow immutable source snapshot → conversion → canonical payload and scientific contract → sensor-appropriate processing → qualified evidence. Phase 02 supplies regional evidence to geology and prospect ranking in Phases 03/04; subsequent focused analyses use the versioned selected prospect areas and recorded support footprints.

| Layer | Source | Purpose |
|---|---|---|
| Regional VNIR/SWIR | Sentinel-2 L2A | Consistent, repeatable nationwide mosaics. |
| VNIR/SWIR/TIR historical baseline | Landsat Collection 2 | Historical and current multispectral comparison. |
| Detailed alteration mineralogy | EnMAP, PRISMA | Targeted hyperspectral analysis. |
| Mineral identification reference | EMIT L2A/L2B | Spectral mineral signatures where acquisitions exist. |
| Thermal lithology | ASTER GED + archived ASTER TIR | Multispectral emissivity. |
| Current thermal coverage | ECOSTRESS | Complementary TIR observations where available. |
| Topographic correction | Copernicus DEM (GLO-30) / GEDTM30 | Slope, aspect and illumination correction. |

Nationwide mosaics are a reproducible processing objective within the configured study area. Pin the acquisition window, season, quality thresholds, compositing method and output grid, and publish contributing scene identities and valid-observation coverage. A mosaic does not imply complete cloud-free coverage or a single acquisition date. Historical and current comparisons must retain sensor and acquisition differences.

The layer roles above are qualified by the actual product capabilities:

| Source | Intended analysis | Product and capability requirements |
|---|---|---|
| Sentinel-2 | Exposed lithological contrasts, ferric-iron and broad alteration proxies, with vegetation/exposure screening. | Prefer qualified Level-2A surface reflectance. Preserve the [MSI band definitions and native 10/20/60 m sampling](https://sentiwiki.copernicus.eu/web/s2-mission) and [processing baseline](https://sentiwiki.copernicus.eu/web/s2-processing); the SWIR bands are sampled at 20 m. Resampling them to 10 m does not create measured 10 m SWIR detail. |
| Historical ASTER | Archived VNIR/SWIR alteration evidence and, where supported by appropriate emissivity processing, TIR lithological contrasts. | Preserve separate [15 m VNIR, 30 m SWIR and 90 m TIR products](https://asterweb.jpl.nasa.gov/data_products.asp). Use only qualified historical SWIR acquisitions before April 2008; reject unusable later SWIR and screen earlier detector anomalies, including affected 2007 acquisitions, against the [NASA/JPL advisory](https://asterweb.jpl.nasa.gov/swir-alert.asp). ASTER GDEM is an elevation product, not spectral alteration evidence. |
| Landsat | Regional lithological contrasts and broad alteration proxies, with historical imagery providing additional acquisition dates and exposure conditions. | Prefer [Collection 2 Level-2 surface reflectance](https://www.usgs.gov/landsat-missions/landsat-collection-2) from Landsat 8/9 and qualified historical TM/ETM+ scenes. Use separately qualified thermal/surface-temperature products for TIR comparisons. Keep mission-specific bands, QA, gaps, native support and [scale factors/offsets](https://www.usgs.gov/faqs/how-do-i-use-a-scale-factor-landsat-level-2-science-products). Surface temperature alone is not mineral-specific emissivity evidence. |
| EnMAP | Hyperspectral analysis of exposed mineral absorption features and mineral assemblages to refine lithology and alteration interpretations. | Prefer qualified [Level-2A land surface reflectance](https://www.enmap.org/data_access/), retaining [VNIR/SWIR wavelengths and nominal 30 m sampling](https://www.enmap.org/mission/), band widths and quality flags. Its [surface-mineral mapping capability](https://www.enmap.org/science/applications/geology_soils/) depends on exposure, spectral quality and spatial support; verify actual scene availability for each area. |
| PRISMA | Targeted VNIR/SWIR hyperspectral analysis of exposed lithology and alteration assemblages, complementing EnMAP where scenes exist. | Prefer qualified [Level-2D bottom-of-atmosphere spectral reflectance](https://www.asi.it/wp-content/uploads/2025/06/Sacco_ASI_PRISMA.pdf). Preserve [native 30 m hyperspectral support](https://www.asi.it/en/earth-science/prisma/), sensor-specific spectral response, bad-band flags and acquisition geometry. The separate 5 m panchromatic channel does not establish measured 5 m mineral spectra. |
| EMIT L2A/L2B | Surface spectral signatures and contextual mineral-identification reference where acquisitions exist. | Use L2A reflectance with uncertainty/masks and the specific L2B mineral-identification/band-depth products. [NASA's mineralogy guidance](https://nasa.github.io/LPDAAC-Data-Resources/external/Working_with_EMIT_L2B_Mineralogy.html) documents derived estimates, uncertainties and geolocation handling; its mineral classes require qualification for resource exploration. L2B derives from L2A and is not independent validation of the same spectra. Preserve source pixel identity through orthorectification. |
| ASTER GED and archived ASTER TIR | Multispectral emissivity contrasts supporting surface lithology interpretation. | [ASTER GED v3](https://lpdaac.usgs.gov/documents/120/ASTERGED_User_Guide_V3.pdf) is the Global Emissivity Dataset: a static historical baseline derived from 2000-2008 clear-sky observations, with a nominal 100 m product. Keep its compositing period and uncertainty distinct from dated archived 90 m ASTER TIR acquisitions and their emissivity retrievals. GED and contributing scenes can share observations; record dependencies before combining their evidence. |
| ECOSTRESS | Complementary TIR observations and emissivity context where suitable acquisitions exist. | Use qualified [L2 land surface temperature and emissivity products](https://ecostress.jpl.nasa.gov/data/atbds-summary-table), with product version, acquisition time, active bands, cloud/QA flags, uncertainties and nominal 70 m grid support retained. Verify dates and coverage for each area. Analyse temperature and emissivity separately; diurnal heating, moisture and vegetation can affect thermal contrasts. |

For topographic correction, derive slope, aspect and illumination geometry from the qualified Copernicus GLO-30 or GEDTM30 surface, using the acquisition's solar/view geometry and a validated correction appropriate to the measurement. Record the chosen surface, vertical reference, alignment, resampling and terrain uncertainty. GEDTM30 is the Global Ensemble Digital Terrain Model; its terrain role is separate from ASTER GED emissivity. Retain AW3D30 and qualified local terrain according to the default-terrain rules below.

Use only bands and products the acquisition actually provides. Adapters preserve acquisition dates, band identity, wavelength/spectral response, radiometric units, scale/offset, processing version, CRS, native spatial support, QA/QC, uncertainty, hashes and access/use terms. Apply appropriate atmospheric and terrain/illumination treatment, and mask clouds, shadows, snow, water, vegetation and defective or unusable bands as required by the method. Keep reflectance, radiance, temperature and emissivity distinct.

Evaluate spectral libraries through each sensor's response functions; do not transfer a band ratio or mineral classifier unchanged between instruments. Qualify broad multispectral proxies separately from supported hyperspectral mineral interpretations, and validate classifications with independent geological mapping, field spectra or samples where available. Carry mixed-pixel ambiguity, exposure, coverage and uncertainty into prospect ranking. These are surface observations and interpretations; they do not establish buried-body geometry, ore grade or discovery probability. Missing suitable scenes remain explicit gaps while other supported sources continue.

**Remove and do not use ALOS PALSAR in this design.** Exclude PALSAR imagery, backscatter and PALSAR-derived products from acquisition, processing, terrain inputs and ranking evidence. Preserve immutable historical source snapshots and earlier result provenance. Implementation update, 2026-10-12: explicitly identified PALSAR inputs are retired in active routing, shared elevation readers, magnetic terrain readers and terrain product selection. Nergui Undur now registers the default terrain sources separately; dependent historical models still require terrain and vertical-reference reconciliation before reuse in a new drill proposal.

**ALOS World 3D - 30m (AW3D30) remains a terrain default.** It is the separately identified optical-stereo elevation product described below. Verify product identity in metadata so the PALSAR exclusion does not remove AW3D30 or misclassify a PALSAR-labelled input as AW3D30.

## Default terrain sources

Design decision, 2026-10-08: use the following three products as the default global elevation/terrain source set for any configured area. Source adapters prepare them through the shared canonical layer for the consuming phase. These are design defaults; this entry does not claim that download adapters or runtime configuration have already been implemented.

Implementation update, 2026-10-12: local source adapters, canonical elevation/derivative contracts and explicit processing profiles are implemented for all three products. Nergui Undur has acquired GLO-30 and qualified GEDTM30 v1.1 for active processing; GEDTM30 v1.2 remains retained for a provider scaling conflict. AW3D30 v3.2 is retained separately pending confirmation of its applicable commercial-use notification condition. Other areas require their own resolved source coverage; the profiles do not imply that global data have been downloaded everywhere.

| Purpose | Recommended data |
|---|---|
| Regional topographic base | Copernicus GLO-30. |
| Bare-earth terrain and geomorphology | GEDTM30, retaining its status as a derived ground-terrain estimate. |
| Independent elevation comparison, where source lineage permits | ALOS AW3D30; check shared inputs and filled areas before treating agreement as independent validation. |
| Slope, aspect, hillshade, curvature | Derive separately from Copernicus GLO-30 and GEDTM30. |
| Detailed outcrop or trench modelling | Phase 05 UAV LiDAR, with UAV photogrammetry where appropriate; prefer centimetre-scale imagery GSD and specify LiDAR sampling and accuracy for the required detail. |

Source meaning and qualification:

| Default source | Surface meaning | Intended role |
|---|---|---|
| [Copernicus GLO-30 Digital Elevation Model](https://dataspace.copernicus.eu/explore-data/data-collections/copernicus-contributing-missions/collections-description/COP-DEM) | Approximately 30 m global digital surface model (DSM), including vegetation and structures; EGM2008 vertical reference. | Regional elevation context, initial terrain reference and comparison surface for early georeferencing and remote sensing. |
| [Global Ensemble Digital Terrain Model (GEDTM30)](https://pmc.ncbi.nlm.nih.gov/articles/PMC12296579/) | Approximately 30 m model-derived estimate of ground terrain, using multiple inputs and object-height corrections; the published method uses EGM2008 as its vertical reference. | Default ground-terrain candidate for terrain analysis and modelling where qualified local ground data are unavailable. Preserve its status as a derived terrain estimate. |
| [ALOS World 3D - 30m (AW3D30)](https://www.eorc.jaxa.jp/ALOS/en/dataset/aw3d30/aw3d30_e.htm) | Approximately 30 m optical-stereo DSM with supplementary sources in filled areas; EGM96 heights are documented in the [JAXA product description](https://www.eorc.jaxa.jp/ALOS/en/dataset/aw3d30/data/aw3d30v4.1_product_e_1.0.pdf). | Alternative elevation reference, discrepancy checks and a recorded fallback where its coverage and quality support the consuming method. |

Select the operational surface by measurement meaning, coverage, quality and the method's requirements, with the choice recorded in configuration and output provenance. Preserve the three source products separately. The [GEDTM30 method](https://pmc.ncbi.nlm.nih.gov/articles/PMC12296579/) uses Copernicus and ALOS inputs, and the [AW3D30 product description](https://www.eorc.jaxa.jp/ALOS/en/dataset/aw3d30/data/aw3d30v4.1_product_e_1.0.pdf) documents supplementary elevation sources, so agreement among them does not constitute three independent measurements. Avoid an unvalidated average or uncertainty estimate based only on their agreement.

Record product/tile version, source hashes, access/use terms, elevation units, horizontal CRS, vertical datum, native grid spacing, nodata, quality/fill masks and surface type. Verify the actual delivered metadata, reconcile vertical references before comparison or substitution, and record reprojection and resampling. A finer output grid does not create finer measured terrain detail.

Use these global sources for licence-wide context before prospect selection and for recorded supporting context around selected prospects afterward. Qualified drone/LiDAR ground terrain or surveyed elevations take precedence within their validated coverage when they meet the consuming method's accuracy and datum requirements; preserve the global sources for comparison and documented fallback. Drone DSMs retain their surface semantics. Precise collar elevations, flight-clearance decisions and detailed trench geometry require appropriate local support and explicit terrain uncertainty.

Derive slope, aspect, hillshade and curvature from each qualified surface separately. Reconcile horizontal distance and elevation units, use a configured analysis CRS or a method that handles geographic grid spacing correctly, and record the derivative algorithm, neighbourhood scale, units, masks and source hash. Record illumination azimuth/elevation for hillshade. Preserve the surface meaning and native support in each derivative; regional 30 m terrain products support regional geomorphology, while fine outcrop and trench geometry uses the qualified local surveys below.

### Detailed outcrop and trench modelling in Phase 05

Superseded in part, 2026-10-15: this pipeline no longer processes drone data. The drone photogrammetry pipeline produces the drone terrain, imagery and their drafts, and Phase 05 adopts its verified terrain delivery unchanged. The quality requirements below now apply to that producer's products.

Design decision: **detailed outcrop and trench surface modelling belongs to the existing Phase 05 LiDAR/drone capability**, focused on the selected prospect areas. Use qualified UAV LiDAR as the local 3D source, with UAV photogrammetry where appropriate for surface reconstruction, orthomosaics and texture. Keep classified ground terrain, exposed outcrop/trench surfaces and vegetation/structure returns distinguishable in the canonical products.

Prefer centimetre-scale imagery ground sample distance (GSD) when the acquisition and required detail support it. GSD is an imagery sampling specification; verify geometric accuracy separately using suitable surveyed control and independent checkpoints, as described in [USGS UAS calibration guidance](https://pubs.usgs.gov/publication/ofr20231033/full). For LiDAR, record point/pulse density and spacing, classification, occlusion/coverage and independently assessed horizontal/vertical accuracy; these are distinct quality quantities in the [USGS Lidar Base Specification](https://www.usgs.gov/ngp-standards-and-specifications/lidar-base-specification-online). Choose mesh/grid spacing from actual observation support and the task's accuracy requirements.

Phase 05 supplies these qualified local surfaces to later geological interpretation and Phase 11 drill/trench design through shared contracts. A proposed trench surface remains design geometry until surveyed after excavation. Later trench-wall acquisitions can reuse the Phase 05 processing capability, with new source snapshots and surface versions retained alongside the earlier planning baseline.

## Gamma radiometrics: Medusa spectral footprint inversion

Design decision: **add and implement Medusa spectral footprint inversion in the Geophysics module**, with reusable source adapters, calibrated spectral processing, forward-response modelling and qualified spatial inversion. Connect it through the existing geophysics workflows serving Phases 10/11 and shared products. Drone acquisition may use Phase 05 survey capabilities; gamma-radiometric calculations belong in Geophysics. Keep project paths, detector configuration and inversion parameters in configuration so the capability serves any configured area.

Use the [Artsat Medusa MS-700 reference data](<C:/MINING_PIPELINE_INPUTS/artsat/1. Geological Data Acquisition/5. Geophysics/5.3 Gamma Radiometrics/5.3.1 Medusa MS-700>) as the initial real-data implementation and validation case. This is a reference dataset, not a hardcoded input path for the general-purpose engine.

Read-only inspection, 2026-10-08: the folder contains instrument JSON streams, concentration CSV exports, tracker workbooks and DJI flight records. A sampled JSON stream contains batched event records, raw `Spectrum` values, `Realtime`/`Livetime`, instrument configuration and an embedded `mcf_name`/`encrypted_mcf_string` calibration entry. A sampled concentration export declares radioelement activities and uncertainties in Bq/kg; its initial row has zero longitude/latitude. These observations establish available file/schema examples, not complete calibration, positioning or survey qualification. Resolve the embedded calibration through a supported access mechanism, validate the full streams and qualify geolocation before inversion; preserve the original records and exports.

Method basis: [Medusa's calibration documentation](https://docs.medusa-radiometrics.com/technical-info/Calibration-procedure.html) describes detector-specific standard spectra and full-spectrum analysis (FSA). [Van der Veeke et al.](https://www.sciencedirect.com/science/article/pii/S0265931X21000175) establish height-dependent spectral response and footprint modelling for UAV gamma spectrometry, while [published airborne gamma inversion](https://www.sciencedirect.com/science/article/pii/S0265931X1730084X) addresses overlapping spatial responses. In this design, spectral footprint inversion means fitting the measured spectral data with calibrated, spatially distributed ground-response kernels. Record the actual formulation and solver; FSA alone does not establish that spatial footprint inversion has been performed. A vendor software integration must identify its supported method/version and applicable access/use terms.

- **Canonical inputs:** retain original stream/event locators, timestamps and synchronization uncertainty, detector identity, channel/energy calibration, raw counts, live/real times, gain/stabilization history, calibration identity/hash, measurement uncertainties and QA/QC. Keep exported concentrations as attributed derived results rather than counting them as additional independent observations.
- **Geometry and corrections:** reconcile detector positions, sensor/antenna offsets and flight records; establish detector height above the local ground with declared horizontal/vertical references and uncertainty. Do not use altitude above sea level, takeoff-relative height or an unqualified `Height` field as ground clearance. Use qualified Phase 05 terrain where available and the default terrain sources as recorded alternatives. Evaluate air attenuation, topographic geometry, detector/platform response, background/cosmic/radon contributions and moisture/cover effects as supported by the acquisition and method.
- **Spectral and spatial inversion:** use a validated counting-noise model and detector-specific response spectra, with appropriate activity constraints, regularization and model support. Account for energy-dependent footprints, overlapping observations, acquisition motion/integration and response changes with height. Preserve uncertainty/covariance when using spectral fitting followed by spatial inversion. Retain ordinary calibrated FSA as a comparison baseline and justify any additional resolved detail with recovery tests.
- **Qualified outputs:** publish supported K/U/Th-chain activities, uncertainties, spectral fits/residuals, response/coverage diagnostics and spatial radioelement maps; include other nuclides only where the data and calibration support them. Distinguish activity in Bq/kg from elemental K concentration and equivalent eU/eTh estimates. Record conversion factors and decay-chain equilibrium assumptions; ratios require qualified denominators and detection-limit handling. A fine output grid does not establish finer measured resolution.
- **Scientific scope and validation:** gamma maps constrain near-surface radioelement distributions under the declared source/cover model. They can contribute lithological and alteration evidence, including qualified potassium patterns, while competing host-rock, weathering and barren-alteration explanations remain explicit. They do not establish a deep ore body, true thickness or mineral grade. Test uniform-source responses and synthetic patches/edges with varying heights, noise, terrain and missing coverage; compare against independent response/transport calculations, calibrated reference measurements and supported vendor outputs, with their shared dependencies identified. Inspect the actual Artsat maps, geometry, units, fits and delivery through the public workflow before claiming adoption.

Implementation remains required. The repository search did not identify a dedicated Medusa/gamma spectral-footprint path, and this documentation change does not implement a solver or certify the supplied survey. Record missing prerequisites truthfully and continue supported diagnostics and independent work.

## Inference responsibilities

The largest scientific change belongs in inference, rather than in renaming phases. Distinguish three questions:

1. What physical properties explain the measurements? Recover magnetization, conductivity, chargeability and other supported properties.
2. Which geological explanations fit those properties and observations? Include competing explanations such as mineralized sulphides, barren sulphides, graphite and magnetic host rock where relevant.
3. Which mineralization outcomes are supported, and where should they be tested? Define an observable outcome: a particular mineral assemblage, an assay-defined interval or another explicit target.

A future probability product should describe a precise event, for example:

```text
P(specified mineralization in volume V |
  observations, geological hypotheses, assumptions)
```

Expose the likelihood, priors, excluded explanations, model discrepancy and spatial support. Conditional Bayesian probabilities may be calculated before field calibration, but their reliability in exploration must be evaluated independently. Existing heuristic scores and fixed sensitivity scenarios must retain those labels; they are not calibrated discovery probabilities or posterior samples.

MVI is an essential supported capability, not a compulsory step for every prediction. It addresses vector magnetization, including cases affected by remanence. Retain scalar inversion as a competing physical explanation and benchmark. The existing Cartesian-to-spherical approach has an established formulation in the [SimPEG 0.25.2 MVI example](https://docs.simpeg.xyz/v0.25.2/content/user-guide/examples/03-magnetics/plot_inv_mag_MVI_Sparse_TreeMesh.html).

Preserve the conditional dependence of IP recovery on the recovered electrical background. Neither magnetization nor finite-gate chargeability directly measures commodity, grade or recoverability.

Geological or petrophysical joint inversion is conditional on defensible relationships. Permit overlapping property distributions, barren confounders and locally invalid coupling. Shared-looking anomalies do not establish a common geological boundary. Benchmark coupled methods against standalone inversions. [Astic et al.'s multi-physics formulation](https://arxiv.org/abs/2002.09515) provides a concrete development path.

### Mapping evidence for possible porphyry systems

Design decision: support mapping and ranking areas where a **porphyry-style magmatic-hydrothermal system may have operated**, using the qualified satellite, terrain and historical/geological layers above, then refining the hypotheses with Phase 05 LiDAR, field geology, geochemistry, geophysics and drilling. This is a configurable mineral-system profile within the existing modules. It does not require a new phase or a universal porphyry classifier for every mineral system.

Remote sensing can map exposed alteration patterns consistent with porphyry systems. [USGS regional alteration mapping](https://pubs.usgs.gov/sir/2010/5090/o/index.html) uses ASTER-derived phyllic/argillic patterns and geological context to identify potential porphyry sites. [USGS integrated assessment work](https://eros.usgs.gov/doi-remote-sensing-activities/2016/usgs/integration-remote-sensing-alteration-mapping-new-geospatial-statistical-quantitative) combines alteration polygons with lithology, geochemistry and geophysics. These are precedents for calculating spatial support for an exploration hypothesis; satellite imagery alone does not establish the occurrence, timing, depth, grade or economic value of a porphyry deposit.

| Evidence | Proposed use | Qualification |
|---|---|---|
| Sentinel-2, Landsat and qualified historical ASTER VNIR/SWIR | Map exposed alteration proxies and their spatial relationships to permissive lithology. | Broad-band proxies can have several mineralogical explanations. Treat absent or obscured surface evidence as a coverage limitation. |
| EnMAP, PRISMA and available EMIT spectra/mineral products | Refine supported surface mineral assemblages and candidate alteration facies. | Identify only spectrally supported minerals; retain mixtures, competing matches and uncertainty. A mineral occurrence alone does not identify its formation process. |
| ASTER GED, archived ASTER TIR and available ECOSTRESS emissivity | Evaluate thermal spectral contrasts as additional lithological context. | Respect spectral support, retrieval dependencies and historical compositing. Temperature contrasts alone do not identify hydrothermal mineralogy. |
| Copernicus GLO-30, GEDTM30, AW3D30 and Phase 05 LiDAR | Describe geomorphology, outcrop geometry and candidate structural relationships. | Lineaments, circular landforms and drainage patterns require geological checks; they are not unique indicators of an intrusive or hydrothermal system. |
| Historical geology, age evidence and later field/geochemistry/geophysics | Test intrusive/structural context, alteration observations, elemental associations and compatible physical-property models. | Compare competing explanations, including barren alteration, weathering and other mineral systems. Magnetic or IP anomalies do not directly establish porphyry mineralization. |
| Qualified Medusa gamma-radiometric maps | Evaluate near-surface radioelement patterns and supported potassium/alteration relationships in their geological context. | Account for host lithology, cover, weathering, footprint resolution and decay-chain assumptions; elevated potassium alone does not identify a porphyry system. |

Calculate candidate footprint polygons, alteration assemblage/proxy maps and a traceable relative ranking, with prospect IDs, CRS, contributing evidence, coverage, uncertainty and alternative explanations. Evaluate spatial associations at scales supported by the sensors and geological setting; avoid fixed universal buffer distances, weights or compulsory concentric alteration rings. Retain unknown areas separately from low-support areas. Use probability labels only under the inference and calibration requirements above.

Pass supported candidates to Phase 04 prospect selection, then use the retained focused phases to test them. Record field mineralogy, mapped contacts/veins and later assay or drilling outcomes against frozen predictions. Subsurface centres and depths require appropriate geological/geophysical constraints and explicit uncertainty; an alteration footprint is not a measured underground body boundary. Preserve the distinction between evidence for hydrothermal activity and evidence for a mineralized deposit.

## Shared scientific colour scheme

Design decision: use one consistent scientific colour scheme across projects and delivery formats, following published scientific palettes and international geological-age colours. The shared implementation records its version for reproducibility; palette names and attribution remain those of the published references. Geological-map symbols and unit colours have established standards and conventions, including the [USGS/FGDC geological symbol standard](https://ngmdb.usgs.gov/fgdc_gds/geolsymstd.php). Continuous geophysical raster palettes follow the [published Matplotlib guidance](https://matplotlib.org/stable/users/explain/colors/colormaps.html) for the meaning of each quantity; JORC does not prescribe a universal TMI, RTP or IP colour ramp. [Geoscience Australia](https://www.ga.gov.au/scientific-topics/minerals/mineral-exploration) describes warm colours for higher geophysical values and cool colours for lower values as a common convention.

For signed magnetic anomalies, use **negative/low = blue → background/zero = light neutral → positive/high = red**. Use [Moreland's coolwarm](https://www.kennethmoreland.com/color-maps/) through the shared palette table. Its lightness range is narrower than the sequential palette, so retain numerical legends and labels. Avoid rainbow/jet ramps and unvalidated hand-built interpolations; [Crameri, Shephard and Heron](https://www.nature.com/articles/s41467-020-19160-7) explain how uneven colour gradients can introduce visual artifacts and how palette choice should follow the quantity's meaning. Preserve the palette/version and normalization in output provenance.

The shared palette assignments are:

| Quantity meaning | Published palette / reference |
|---|---|
| Magnitudes, concentrations, scores and elevation | **cividis**, dark blue to yellow |
| Signed anomalies, residuals and vector components | **coolwarm**, blue through light neutral at zero to red |
| Directions and aspect | **twilight**, cyclic with matching colours at 0 and 360 degrees |
| Hillshade | **gray**, black to white |
| Geological age | **CGMW/ICS RGB colour codes**, preserving the chart hierarchy |

These are published scientific palettes selected by data meaning, not a claim of one formally mandated international ramp for all quantities. Geological-age colours follow the [CGMW/ICS RGB workbook](https://stratigraphy.org/ICSchart/CGMW_ICS_colour_codes.xlsx), modified 2022-02-09 and pinned in `chronostratigraphy.py` by SHA-256 `d44337cd068c518288a939038201dae4b76d00ea7d02c8f9e42753a02b76bb20`. Use its explicit RGB codes rather than sampling a PDF or converting print CMYK colours. The numerical age boundaries remain pinned to ICS v2023/09. Regional subdivisions without an exact chart equivalent retain their parent colour and explicit age label.

### Three visual grammars

| Data meaning | Examples | Visual rules |
|---|---|---|
| Geological categories | Lithology, stratigraphy, alteration type, structural class, mineralization style | Distinct categorical colours, patterns and standard geological symbols. Use the pinned International Chronostratigraphic Chart for age tracks/legends and a versioned lithology/alteration codebook for other categories. Preserve observed, inferred and concealed contact/fault distinctions and strike/dip symbols. |
| Continuous physical quantities | Magnetic fields/derivatives, MVI, IP, resistivity, terrain | Diverging palettes for quantities with a meaningful signed centre; sequential palettes for magnitudes and positive quantities; cyclic palettes for periodic orientation; grayscale for hillshade. Preserve units, axis/sign conventions and scientific qualification. |
| Exploration interpretation | Prospectivity rankings, selected areas and final targets | A simple sequential score scale with its definition and support displayed. Show target IDs on polygons/points and explicit qualification/confidence classes where justified; retain coverage/uncertainty separately from the score. |

Geological unit colours follow the adopted map/codebook conventions rather than magnetic-value colours. Granite pink/red families or mafic green families may be used where the adopted convention supports them; record the legend instead of assuming the colours have universal meaning. [Geoscience Australia's reference standards](https://www.ga.gov.au/data-pubs/datastandards/referencestandards) explain the historical BMR scheme and the limitations of one rigid scheme for complex geological maps. Age, lithology and alteration remain distinct attributes.

### Continuous product palettes

| Product | Recommended colour type | Centre / scale rule | Interpretation |
|---|---|---|---|
| Raw total magnetic intensity (TMI) | Sequential | Declared field-value range | Lower to higher total field; positive values do not imply a zero-centred anomaly. |
| TMI anomaly | Blue–neutral–red diverging | 0 nT after the declared reference/background removal | Negative to positive anomaly. |
| RTP anomaly | Blue–neutral–red diverging | 0 nT for the referenced anomaly | Negative to positive transformed anomaly; retain RTP assumptions and qualification. |
| Residual magnetic field | Blue–neutral–red diverging | 0 nT | Negative to positive residual. |
| First vertical derivative (1VD) | Diverging | 0 in declared derivative units | Negative to positive derivative; label the vertical-axis/sign convention. |
| Horizontal derivative magnitude | Sequential | 0 or a declared lower display bound | Weak to strong edge response. |
| Analytic signal amplitude | Sequential | 0 or a declared lower display bound | Low to high amplitude. |
| Tilt derivative | Diverging | 0 rad, or 0 degrees if explicitly converted | Negative to positive tilt. |
| Magnetic susceptibility | Sequential for nonnegative models | 0 or a declared lower display bound | Low to high susceptibility in declared units. |
| MVI amplitude | Sequential | 0 or a declared lower display bound | Weak to strong recovered magnitude in declared model units. |
| MVI vector components X/Y/Z | Diverging | 0 in declared model units | Negative to positive component; label the physical coordinate axes. |
| IP chargeability | Sequential for nonnegative recovered parameters | 0 or a declared lower display bound | Low to high chargeability with the gate/integration definition retained. |
| Resistivity | Sequential, preferably logarithmic | Positive valid range; no diverging centre | Conductive to resistive. |
| Conductivity | Sequential, preferably logarithmic | Positive valid range; no diverging centre | Resistive to conductive. |
| Gamma-radioelement activity / concentration | Sequential for nonnegative physical estimates | Declared valid activity/concentration range | Low to high radioelement response; label Bq/kg, K concentration or equivalent eU/eTh units and assumptions explicitly. |
| Radiometric ratios | Sequential, or diverging for a declared signed departure from background | Qualified denominator and declared ratio/reference definition | Relative radioelement relationships with detection limits and uncertainty retained. |
| DEM / DTM / DSM | Terrain/elevation sequential | Declared elevation range and vertical datum | Low to high elevation with surface meaning preserved. |
| Terrain slope | Sequential | Declared angle range | Gentle to steep slope in stated degrees or radians. |
| Terrain aspect | Cyclic | 0 and 360 degrees represent the same direction | Orientation with a declared north reference; undefined aspect on flat terrain remains masked. |
| Terrain curvature | Diverging | 0 in declared curvature units | Negative to positive curvature under the stated algorithm/sign convention. |
| Hillshade | Grayscale | Declared intensity range | Illumination for the stated azimuth/elevation. |
| Alteration intensity | Sequential | Declared proxy/index range | Weak to strong supported alteration evidence; retain the index definition. |
| Prospectivity score | Sequential | Declared score range | Low to high relative priority; keep heuristic scores distinct from model-based or calibrated probabilities. |

Raw TMI and a referenced anomaly retain separate product identities. For an anomaly, record `T_anomaly = T_measured - T_reference` and the actual reference/background method; do not invent a physical centre from the image's midpoint. Susceptibility, IP or other products with scientifically valid signed values require an explicitly configured signed palette and sign definition. Retain negative values and QA/QC rather than clipping them to fit a default ramp. Apply logarithmic normalization only to valid positive values, with zero/negative values and nodata handled explicitly.

### Map metadata and comparison rules

Every quantitative raster map carries the dataset/product name, colour bar, numerical display limits and units, processing method, CRS, scale bar, north arrow with its north reference, survey/data source and processing/version date. Also record source data range, acquisition dates, nodata/quality masks, vertical datum where relevant, palette/version and normalization, clipping/saturation and any interpolation or resampling. Units come from the canonical quantity definition, including distinctions between nT, nT/m, mV/V, time-integrated chargeability, Ω·m and declared inversion-model units. Unknown declarations remain visible.

Compare like quantities with **shared colour limits and normalization** by default, including regional/prospect maps, alternative inversions and before/after views. Use a meaningful common centre for signed quantities and symmetric limits when comparing signed magnitudes. If independent autoscaling or asymmetric limits are necessary, disclose them on every affected panel and in metadata. A ±100 nT map and a ±2,000 nT map must not appear equally anomalous through undisclosed autoscaling. Keep nodata distinct from physical zero and low scores; show model support, coverage and uncertainty without using colour alone. Sections and profiles use labelled distance/depth/elevation axes and orientation appropriate to their geometry.

Encode quantity-to-style rules, geological codebooks, masks, limits and legend metadata once in versioned configuration consumed by the shared QGIS, PyVista/VTK, browser and report renderers. Reuse existing product mechanisms; renderers must not independently recalculate rankings or physical quantities. Validate palette direction, signed centres, nodata treatment, units, comparison limits and legend agreement across delivery formats. A style change can regenerate delivery using valid unchanged numerical results.

### Reporting-code context

Reference check, 2026-10-08: the [JORC website](https://jorc.org/) identifies the 2012 edition as the operative Code, while the [Code update page](https://jorc.org/code-update/) describes the replacement review process. Pin the applicable reporting edition and reassess changes when formally adopted. The [JORC Code 2012](https://www.jorc.org/docs/JORC_code_2012.pdf) addresses transparent reporting, appropriate maps/sections and sufficient context; it does not specify that magnetic highs must be red or prescribe a particular raster palette. This shared colour scheme supports clear reporting, while JORC reporting also depends on the applicable scientific, disclosure and Competent Person requirements. A consistent palette alone does not establish JORC compliance.

## Keep the architecture small

- Use one canonical scientific contract with suitable typed representations. Tables, surface pixels, sample intervals and inversion cells retain their distinct spatial support. Do not turn surface anomalies into underground observations by extruding them into a common cube.
- Preserve immutable source snapshots, original record locators, hashes, units, CRS, vertical datum, uncertainty, detection limits, censoring, calibration and QA/QC. Separate observations, derived results, model predictions, interpretations and design assumptions.
- Reuse [normalized data](src/mining_pipeline/core/datasets/normalized_data.py), [scientific contracts](src/mining_pipeline/core/datasets/scientific_contract.py), input snapshots and existing execution registry mechanisms. Canonical adoption is currently staged; declarations alone do not prove public consumers have migrated.
- Expose named operations with typed artifact dependencies and prerequisites. Examples of proposed operation names are `magnetics.correct`, `magnetics.invert_vector`, `ip.invert_3d`, `inference.update` and `planning.drill`; these names are not claims of implemented CLI commands.
- Separate mineral-system profiles from processing mechanics. Versioned profiles declare relevant geological explanations, elements, physical contrasts and observable target outcomes. Do not embed universal scoring weights or geographic assumptions in domain algorithms.
- Keep optional tasks optional. Hydrology, core-photo vision, commercial imagery, acquisition-specific drone processing and elaborate report packs run when needed. Preserve scientific prerequisite and quality checks.
- Keep products downstream of calculations. A legend or viewer change may regenerate delivery artifacts while reusing unchanged, valid numerical results.
- Use one authoritative execution registry. Extend the existing engine rather than introducing a parallel orchestration framework, generic plugin system or microservice stack.
- Bind computation caches to consumed artifact hashes, scientific declarations, parameters, relevant algorithm code and software versions. Separate numerical producer identity from delivery identity. Publish consistent delivery generations atomically.

## Codebase reduction priorities

Reduce the number of implementations and maintenance paths while retaining scientific capability and the current phase structure. The 2026-10-08 checkout inspection found approximately 142,000 lines of production Python across 325 tracked files, including comments and blank lines. Product code accounts for roughly 29,000 lines, numbered phases for 20,000, and the main CLI for 3,300. These are a dated inventory, not a deletion quota. Generated data and caches were already outside Git.

1. Keep source adapters, scientific calculations, inference/planning, product rendering and phase orchestration in cohesive modules with explicit contracts. Reuse shared utilities and keep project-specific choices in configuration.
2. Consolidate duplicate paths and remove obsolete implementations after migrating active consumers and checking public workflows, dynamic loading and supported historical inputs. Avoid adding redundant wrappers or a second execution framework.
3. Verify each reduction against focused tests and representative outputs. Preserve essential scientific behaviour, provenance, uncertainty, inspection products and the retained phase sequence throughout migration.

| Priority | Candidate | Proposed change and retirement condition |
|---|---|---|
| 1 | Separate magnetic trial and campaign workflows | Done 2026-10-13: the Phase 10 trial/diagnostic mode is retired. `magnetics.process` is the only magnetic processing workflow; Phase 10 binds its finished campaign or delivered processed TMI and otherwise records magnetics as a data gap. |
| 2 | Extensive report and atlas machinery | Consolidate shared layouts, legends, sections, tables and report assembly around canonical results. Make elaborate report packs optional while retaining numerical diagnostics and their scientific meaning. |
| 3 | Scientific processing embedded in numbered phases and the CLI | Move reusable calculations into cohesive domain modules and keep phase/CLI adapters thin. Retain the phase identities and exploration sequence; remove superseded implementations after migrating their consumers. |
| 4 | Area-specific scoring and completed migration machinery | Move geographic assumptions, mineral-system rules and scoring parameters into versioned profiles. Retire completed migration branches while preserving historical-result readers, provenance and the distinction between heuristic scores and calibrated probabilities. |
| 5 | Compatibility aliases and obsolete configuration paths | Migrate active callers to current APIs, then retire redundant aliases, including old IP import surfaces where no supported consumer still needs them. Remove historical schema readers only when their supported data have been migrated or an explicit retention decision permits it. |
| 6 | Heavy capabilities installed by default | Move dependencies for narrowly used geological modelling, magnetic processing and report generation into suitable capability extras with lazy imports and clear availability checks. Update metadata, lockfile and CI together. Making a capability optional reduces the default install; removing or consolidating its implementation is needed to reduce repository code. |

Separate scientific calculations from rendering and delivery. Existing examples of mixed responsibilities include magnetic body code importing scene products and spatial I/O importing QGIS styling. Domain code should return canonical scientific results; shared products should render those results. Preserve distinct sensor adapters and physical methods when their measurement semantics differ.

Essential retained capabilities are source normalization, units/CRS/vertical datum, QA/QC, provenance, appropriate scalar/MVI and DC/IP solvers, uncertainty and model-support diagnostics, geochemistry, geology, remote sensing, terrain, shared body geometry and overlap, drill/trench intersections, reproducible caches, frozen predictions and verified delivery. Preserve data tables, GIS, PyVista/VTK and browser inspection, and a concise scientific report through the shared products layer. Body and intersection contracts retain the requirements recorded in [Scientific methods and drill planning](SCIENTIFIC_METHODS_AND_DRILL_PLANNING.md).

Keep analytical physics tests, independent numerical checks, synthetic recovery, coordinate invariants and real regressions. Retire tests belonging exclusively to removed interfaces and consolidate redundant checks. An initial import scan is insufficient evidence for deletion: modules load dynamically, some imports are relative, and rarely used adapters may serve supported inputs.

Magnetic trial/campaign consolidation is complete; continue with shared report rendering. Establish reference outputs before each retirement and compare scientific values, support, lineage and geometry. Avoid a speculative reduction percentage until consumer migration and representative runs establish what can be removed.

## Drill and trench decisions

Evaluate complete trajectories through each coherent geological/model scenario. Averaging alternative bodies before evaluating trajectories can manufacture intersections that occur in none of the alternatives. Preserve physical-property intersections, interpreted geological intervals and assay-supported mineralization as distinct outputs. Flag intervals outside qualified model support.

| Objective | What the planner should favour |
|---|---|
| Discovery | Supported tests of a defined mineralization outcome. |
| Hypothesis discrimination | Holes whose possible results distinguish competing explanations. |
| Delineation | Better constraints on boundaries, continuity and assay-supported mineralization. |

Initially retain transparent relative utility and scenario robustness. Add expected-information planning once predictive uncertainty and target outcomes are validated. Select programmes with diminishing information returns between holes and realistic acquisition costs. Metres are a cost proxy; also consider mobilization, access and rig changes. Allow twins and repeats when they serve validation.

Expected economic value requires credible economic inputs. Information-based exploration planning without monetary rewards has an established methodological basis in [Caers et al., Efficacy of Information in Mineral Exploration Drilling](https://link.springer.com/article/10.1007/s11053-022-10030-1).

### International Chronostratigraphic Chart for drillholes

Design decision, 2026-10-08: use the [International Chronostratigraphic Chart](https://stratigraphy.org/chart/), maintained by the International Commission on Stratigraphy (ICS), as the standard geological-age reference for historical and new drillhole logs, correlated sections, geological models and drillhole reports. Normalize supported age terms to the chart's hierarchy and identifiers, preserve numerical age ranges in Ma where supported, and use its published age colours for chronostratigraphic tracks and legends. Keep lithology, alteration and mineralization as separate logged attributes.

The initial target reference is v2026/06, identified in the [ICS current-chart information](https://stratigraphy.org/supplementary) and [release notice](https://stratigraphy.org/news/156). Pin the adopted chart/vocabulary edition, source URL, retrieval date and content hash in configuration and output provenance. Process runs against that frozen reference; evaluate later chart updates explicitly and preserve earlier output identities.

- Retain each interval's hole ID, measured-depth bounds and units, original age wording, mapped chronostratigraphic unit, age range/uncertainty when supplied, and the evidence for the assignment, such as dating, fossils or a documented geological correlation.
- Assign an age only where observations or an attributed interpretation support it. Unknown or conflicting ages remain explicit. A chart boundary is a reference value; it does not measure the age of a particular core interval. Depth, lithology or an anomaly alone does not establish geological age.
- Keep measured-depth intervals distinct from geological time. Correlations must accommodate intrusions, faults, folding, unconformities and repeated or overturned sequences without forcing every deeper interval to be older.
- Render the same canonical age assignments and qualifications in drill logs, sections, QGIS, PyVista/VTK, browser views and reports; preserve original descriptions and uncertainty through each product.

Reuse [the existing chronostratigraphy module](src/mining_pipeline/core/geology/chronostratigraphy.py). It currently declares ICS v2023/09; adopting the target edition and extending drillhole consumers requires a tested update of reference data, mappings and affected caches. This design entry records that requirement without changing the numerical boundaries in the current implementation.

## Migration sequence

1. Define essential scientific outputs and capture representative reference runs for Nergui Undur and another configured area. Record input hashes, parameters, software versions, coverage, model support and output geometry.
2. Establish shared operation, artifact and prospect-selection contracts, reusing current scientific contracts, snapshots and registry mechanisms. Retain the existing numbered phases and their historical result identities.
3. Make the selected ranked prospect areas an explicit handoff from Phase 04 to Phase 05 and all subsequent focused consumers. Validate spatial scope, support footprints, per-prospect coverage and selection-driven cache invalidation.
4. Consolidate shared product rendering against the reference outputs (magnetic processing is already consolidated in `magnetics.process`), including the versioned visualization rules, comparison scales and scientific legend metadata. Move reusable calculations from phases/CLI into domain modules while keeping the retained phase adapters and sequence.
5. Complete canonical adoption at critical boundaries, prioritizing observations to inversion to inference to drilling. Implement the Medusa adapter, calibration/geometry qualification and spectral footprint inversion through Geophysics, validating the public path against the Artsat reference dataset. Demonstrate public consumers, original-record lineage and physical invariants.
6. Migrate configuration and active consumers, then retire superseded implementations, compatibility paths and completed migration branches. Update affected tests, dependency metadata, lockfile and CI; inspect representative real outputs and run the AGENTS.md verification checks.
7. Introduce explicit geological hypotheses and shared body/intersection contracts. Preserve unresolved geometry and uncertainty; do not label apparent model extents as geological true thickness without support.
8. Develop statistical inference and sequential planning against independent benchmarks. Keep existing solvers and rankings as comparison baselines until replacements demonstrate better predictions or decisions.

The first implementation milestone is a retained-phase workflow that carries a versioned ranked prospect selection from Phase 04 into focused Phase 05 and subsequent work, runs qualified MVI/DC-IP where inputs support them, and produces a reproducible drill/trench proposal through shared contracts. Demonstrate the selection handoffs and consolidated processing before expanding probabilistic inference.

## Validation and adoption

Validation is part of the foundation:

- Software correctness: units, coordinate conventions, original-record lineage, cache invalidation, public execution paths and deliverable consistency. Include prospect selection handoffs, scope changes, overlapping prospect polygons, outside-area support observations, and absent/empty selections that do not silently expand to the licence. Verify shared palettes/limits, physical zero versus nodata, signed axes and units, and consistent legends across renderers.
- Numerical correctness: analytical physics checks, independent forward calculations, mesh/padding convergence and approximation checks. For Medusa, include calibrated uniform-source and height-response checks, synthetic footprint recovery and independent response benchmarks; quantify the additional resolution supported beyond ordinary spectral fitting.
- Scientific validity: realistic synthetic recovery including barren confounders, competing hypotheses and geological/model sensitivity. Evaluate porphyry hypotheses against independent field mineralogy/geology and appropriate held-out outcomes, including barren alteration and other mineral systems; do not validate a spectral interpretation only against a derivative of the same spectra.
- Data validity: source identity, QA/QC, calibration, censoring, spatial support and uncertainty.
- Predictive validity: held-out complete survey lines, holes or spatial blocks appropriate to deployment, followed by prospective drilling outcomes against frozen predictions. Record both hits and misses, the selected prospect population and unsurveyed coverage; qualify conclusions affected by selection bias.
- Probability validity: conditional assumptions, posterior predictive checks, calibration, interval coverage and proper predictive scoring. [Brier and logarithmic scores](https://sites.stat.washington.edu/people/raftery/Research/PDF/Gneiting2007jasa.pdf) are established evaluation tools; they do not substitute for representative independent observations.

Passing software tests, low inversion misfit and plausible rendering do not independently establish geological uniqueness, mineral grade or economic viability. Follow AGENTS.md's Windows/Python 3.14 verification and real-output inspection requirements when implementing this design.
