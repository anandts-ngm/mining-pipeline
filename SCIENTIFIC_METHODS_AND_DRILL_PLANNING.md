# Scientific methods and drill planning: findings and discussion

Recorded: 2026-10-08.

Scope: the scientific-method discussion, the source-code findings that prompted it, and the proposed general-purpose architecture for exploration and drill planning across different areas. This file records requirements and recommendations; it does not establish that the proposed capabilities have been implemented or validated.

Source checkout when this record was prepared: `73c3649c3aa3c346ec8e1b655f57c3c39e4ac20f`.

## 1. Conversation record

This is a condensed record of the relevant conversation. Questions and the requested geometry list are preserved below; responses are summarized rather than presented as a verbatim transcript.

### Question: "can u check in the codebase if we are using baysian inference and baysian optimization"

The source inspection found deterministic regularized magnetic and DC/IP inversion, fixed sensitivity scenarios, grid-based parameter selection, enumerated drill candidates, and expert-weight sensitivity analysis. It found no explicit Bayesian posterior inference or Bayesian optimization implementation in the inspected source and dependencies.

The distinction matters: regularized inversion can have a Bayesian maximum a posteriori interpretation under specified likelihood and prior assumptions. Producing one regularized solution does not establish posterior uncertainty estimation. Randomly perturbing ranking weights does not establish Bayesian inference, and searching a fixed parameter grid does not establish Bayesian optimization.

### Question: "are those current approaches scientifically superior?"

The response was that the current methods are scientifically defensible for particular tasks, but no project-specific comparison establishes their superiority over Bayesian alternatives. Deterministic physics solvers remain useful baselines. The nine fixed inversion scenarios measure selected sensitivities, and ranking stability measures sensitivity to expert weights; neither establishes calibrated geological probabilities.

### Question: "what would be the most superior methods for us"

The recommendation for the current exploration setting was to prioritize trustworthy observations, geological and petrophysical constraints, validated Bayesian uncertainty, and sequential drill planning. Bayesian optimization was recommended for expensive numerical parameter searches where it demonstrably improves efficiency. These are candidates to benchmark against the existing methods, with adoption determined by independent prediction and decision performance.

### Question: "okay how about in gengeral purpose terms (general purpose solution) which is mining pipeline is designed for, for any A to Z area, using the most modern and accurate scientifically rigorous methods for geophysics and making the best predictions for drillhole planning"

The recommendation broadened to an adaptive, physics-based exploration factory. One scientific data layer should feed a validated method library, geological models with uncertainty, trajectory predictions, and exploration decisions. Method selection should depend on the area's observations, geological hypotheses, measurement quality and objective. New methods should be promoted through analytical, synthetic, independent and prospective field validation. The architecture should accommodate different areas without embedding area-specific scientific assumptions in general-purpose code.

### Request: "please add these findings and conversation to a markdown file in the repo root"

The request also proposed the following inversion outputs:

> By estimation from 3D MVI and 3D IP inversion, you can get:
>
> - **Target coordinates** — X, Y, Z
> - **Depth to top** — from ground surface to where the interpreted body starts
> - **Depth to bottom**
> - **Length**
> - **Width**
> - **Thickness**
> - **Dip / slope angle**
> - **Strike / orientation**
> - **Approximate 3D volume**
> - **Target centroid** — center point of the anomaly/body
> - **Overlap between MVI and IP anomalies**
>
> In 2D, you can estimate depth, apparent width/thickness, and dip along a section, but not reliable full 3D volume or strike.

These outputs are included in the proposed scientific contract in section 5. They describe interpreted model bodies, subject to data support and uncertainty. A 3D inversion does not automatically resolve every geometric parameter.

## 2. Source-code findings

The following findings concern the inspected checkout. They should be checked again when implementing changes.

| Function | Observed approach | Scientific meaning and limitation |
|---|---|---|
| Magnetic inversion | Regularized numerical optimization with bounded models and scalar/vector formulations | Produces a fitted physical-property model under stated assumptions; no explicit posterior sampling was found. |
| DC/IP inversion | Regularized numerical optimization with L2 or configured robust data misfit | IP results depend on the recovered electrical background as well as IP data and modelling assumptions. |
| Inversion sensitivity | Nine deterministic combinations of error scale and regularization length when enabled | Scenario ranges with fixed mesh and forward assumptions; not credible intervals or calibrated probabilities. |
| Magnetic equivalent-source tuning | Enumerated candidate parameters with separate tuning and assessment lines when configured | Useful predictive validation; not an adaptive surrogate/acquisition optimization loop. |
| Drill design | Complete trajectories (collar, azimuth, dip, depth) searched against an ensemble of realisations: geology weighted by drill-log likelihood, every accepted geophysical member, competing magnetic readings, threshold brackets. Ranked over swept trade-offs between expected true-width target metres, expected information gain and metres drilled; programme chosen greedily on joint information | Weighted shares of plausible realisations and information gain under declared priors and reliabilities; not calibrated probabilities of discovery. Hold-out checks (blind hole, withheld historical intercepts) test the predictions. |
| Ranking sensitivity | Expert weights perturbed in 500 seeded draws, plus ablations | Ranking sensitivity; the module explicitly states that weights lack independent outcome calibration. |
| Body geometry | Magnetic body extraction and part metrics, including volume, top depth, extents, orientation fields and centroids | Existing foundations to reuse. Presence of fields does not establish the complete shared geometry contract proposed below. |

Relevant implementation locations:

- [Magnetic solvers](src/mining_pipeline/core/magnetics/solvers.py), [sensitivity scenarios](src/mining_pipeline/core/magnetics/ensemble.py), [parameter selection](src/mining_pipeline/core/magnetics/interpretation.py).
- [DC/IP solvers](src/mining_pipeline/core/ip/solvers.py), [sensitivity scenarios](src/mining_pipeline/core/ip/ensemble.py), [depth-of-investigation diagnostic](src/mining_pipeline/core/ip/depth_of_investigation.py).
- [Ranking sensitivity](src/mining_pipeline/core/interpretation/score_stability.py), [trajectory search over model realisations](src/mining_pipeline/core/drilling/planning.py), [drill-hole calculation workflow](src/mining_pipeline/engine/workflows/drill_targeting.py).
- [Magnetic body geometry](src/mining_pipeline/core/magnetics/bodies.py).

Some current centroid fields use averages of sampled surface points. The proposed volume centroid below is a different definition and must not be claimed solely because a field is named `centroid`. Likewise, horizontal strike length, across-strike width and vertical extent do not automatically provide geological strike, dip and true thickness.

## 3. Scientific assessment

No algorithm family is established here as the most accurate for every area. A scientifically stronger pipeline selects methods appropriate to the measurements, explicitly represents assumptions and uncertainty, and demonstrates prediction quality on independent evidence.

Regularized physics inversion should remain a benchmark. Bayesian inference can quantify a distribution of plausible models conditional on the likelihood, priors and parameterization; it cannot recover observations that were never acquired. Approximate uncertainty methods require validation of their approximations. The connection between regularization, posterior modes and uncertainty is developed in [Blatter et al. (2022), Part I](https://doi.org/10.1093/gji/ggac241).

Joint inversion can add useful constraints when datasets have defensible relationships. The relationship may be petrophysical, structural, domain-specific or absent. Invalid coupling can introduce systematic artefacts. [Astic et al. (2021)](https://doi.org/10.1093/gji/ggaa378) develops multi-physics petrophysically guided inversion; [Söding et al. (2026)](https://doi.org/10.1093/gji/ggaf531) demonstrates partial petrophysical coupling in a synthetic ERT/seismic setting. Transfer to mineral exploration requires its own benchmarks.

Bayesian optimization is a candidate tool for reducing expensive objective evaluations. Geological validity still depends on the objective, data and validation. See [Snoek et al. (2012)](https://arxiv.org/abs/1206.2944).

## 4. Proposed general-purpose architecture

```mermaid
flowchart LR
    A[Traceable observations] --> B[Scientific contracts and qualification]
    B --> C[Appropriate physics and inversion]
    C --> D[Geological models and uncertainty]
    D --> E[Trajectory predictions and exploration planning]
    E --> F[New surveys, drilling and assays]
    F --> A
```

### 4.1 Canonical observations and scientific contracts

Reuse [normalized data](src/mining_pipeline/core/datasets/normalized_data.py) and [scientific contracts](src/mining_pipeline/core/datasets/scientific_contract.py). Preserve immutable source snapshots, original-record lineage, units, CRS, axis conventions, vertical datum, acquisition geometry, spatial/interval support, detection limits, censoring, QA/QC and uncertainty.

Separate observations, derived products, predictions, interpretations and assumptions. Derivatives of the same source are dependent evidence. Missing declarations remain explicit. Unknown units, geometry or time windows must not be filled with fabricated measurements to enable an inversion.

### 4.2 Validated method library and selection

Each method should declare its prerequisites, supported quantities, dimensionality, physics assumptions, error treatment, applicable benchmarks, numerical tolerances, computational requirements and software version. Selection must record its basis. Area-specific parameters belong in configuration.

| Data family | Candidate capability | Selection considerations |
|---|---|---|
| Magnetics | Scalar susceptibility, magnetization-vector and appropriate parametric inversion | Induced/remanent magnetization, measured rock properties, regional field, survey corrections, altitude and acquisition geometry. |
| Gravity/gradiometry | Density inversion and geological constraints | Terrain/regional corrections, density observations, observation components and scale. |
| DC resistivity/IP | Appropriate 2D/3D electrical modelling; decay or spectral modelling when supported | Electrode geometry, electrical background, current, voltage, instrument definitions, waveform/time gates and measurement uncertainty. |
| Electromagnetics | Time/frequency-domain modelling and inversion | Transmitter/receiver geometry, waveform, timing, orientation, altitude and relevant coupling effects. |
| Seismic | Traveltime tomography and appropriate waveform inversion | Coverage, bandwidth, wave physics, initial model and demonstrated convergence. |

Select model complexity and mesh resolution through data sensitivity, numerical convergence and predictive validation. A three-dimensional display is not evidence of three-dimensional resolution. SimPEG supplies reusable mechanisms for multiple geophysical families: [official tutorial library](https://github.com/simpeg/user-tutorials/blob/main/index.md). Waveform inversion needs explicit starting-model and convergence assessment: [Modrak and Tromp (2016)](https://doi.org/10.1093/gji/ggw202).

### 4.3 Geological integration and uncertainty

Represent competing structural interpretations and physical-property distributions. Treat mapped contacts, structural orientations, core measurements and laboratory results according to their uncertainties and spatial support. Use petrophysical coupling where supported, structural coupling where justified, and separate models elsewhere. Permit coupling to vary by geological domain.

Evaluate Bayesian inference over meaningful geological and physical parameters. Use MCMC or other suitable sampling as reference methods for tractable problems. Evaluate scalable approximations for large models, documenting convergence, approximation error, prior sensitivity and predictive coverage. Modern examples include [HMC for complex-resistivity inversion (2025)](https://doi.org/10.1093/gji/ggae389) and [randomized inversion for EM uncertainty, Blatter et al. (2022)](https://doi.org/10.1093/gji/ggac241).

Include measurement errors, parameter uncertainty, geological alternatives and forward-model inadequacy where estimable. Do not replace these with arbitrary perturbations carrying probabilistic labels. Neural surrogates may accelerate repeated forward calculations only after their error and domain of validity are established; see [Rammay et al. (2022)](https://arxiv.org/abs/2205.12684).

### 4.4 Prediction and sequential decisions

Configure the exploration objective: discovery, discrimination between geological hypotheses, delineation or resource definition. Predict distributions of geological intersections and physical properties along complete candidate trajectories, incorporating geological uncertainty and trajectory deviation where supported. Produce mineralization/grade predictions only with suitable assays and validated relationships.

Compare additional surveys, sampling, trenches and drilling as possible next actions. Optimize expected information gain or efficacy of information under drilling metres, budget, terrain, access, boundary and rig constraints. Account for redundancy within a multi-hole programme. Use monetary value of information when credible economic inputs exist. Update after new observations and retain the pre-acquisition prediction for validation. See [Caers et al. (2022)](https://doi.org/10.1007/s11053-022-10030-1).

Maintain alternative hypotheses and mechanisms to detect when observations contradict the proposed model family. [Mern et al. (2024), a research preprint](https://arxiv.org/abs/2410.10610), addresses exploration planning under multiple geological hypotheses and incorrect priors; its performance does not establish universal superiority.

## 5. Proposed interpreted-body geometry contract

### 5.1 Scope and extraction basis

MVI means magnetization-vector inversion. IP means induced polarization. These inversions recover physical-property fields. Body coordinates, dimensions and orientations are derived by interpreting and segmenting those fields; they are not direct measurements of an orebody.

Use a shared geometry mechanism for qualified three-dimensional magnetic and IP results. Record the source quantity, declared units, segmentation threshold/rule, connected-component definition, mesh, support mask, extraction method and geological interpretation. The bodies may have different physical causes and need not have the same boundaries. MVI non-uniqueness is discussed in [Magnetization Vector Inversion Based on Amplitude and Gradient Constraints (2022)](https://doi.org/10.3390/rs14215497).

Extract and describe each connected body or part separately before aggregation. Retain both the supported portion and evidence of truncation by mesh boundaries, inadequate sensitivity or qualification masks. Report unavailable quantities as null with an explanatory status, rather than inventing a value or substituting zero.

### 5.2 Required 3D metrics

| Requested metric | Proposed definition and reporting requirement |
|---|---|
| Target coordinates: X, Y, Z | A declared representative location identifying the interpreted body. Specify whether it is a centroid, peak location or another anchor. Preserve horizontal CRS, coordinate order, elevation sign and vertical datum. Proposed drill collars are separate design objects. |
| Depth to top | Vertical distance from the local ground surface to the interpreted top. Preserve top-surface coordinates/elevations and compute depths against co-registered terrain. Distinguish a body-wide minimum from depths at a specified column or anchor. |
| Depth to bottom | Vertical distance from local ground surface to the interpreted base, with the same conventions. Report an unresolved or truncated base explicitly. A model's lower boundary is not a demonstrated geological bottom. |
| Length | Extent along a declared major body axis or geological strike, with the method and endpoints recorded. A generic principal axis must be labelled as geometric orientation unless geological strike is supported. |
| Width | Extent along a declared secondary axis. State whether it is horizontal across-strike width, an oriented bounding-box extent or another geometric measure. |
| Thickness | Separation normal to a supported tabular body or its local boundary surfaces. Record whether the result is true interpreted thickness, apparent thickness or a geometric minor-axis extent. Irregular bodies may require local distributions rather than one number. |
| Dip / slope angle | Dip of a fitted geological plane or local body surface measured from horizontal, together with dip direction and fit/support diagnostics. Terrain slope and drill inclination are different quantities. |
| Strike / orientation | Geological strike where a planar interpretation is supported; otherwise report the estimated body-axis orientation. Declare azimuth reference, angle convention and ambiguity. A north reference must not be assumed to be surveyed. |
| Approximate 3D volume | Volume of the explicitly segmented, qualified body in m³, using actual cell volumes or a validated closed-surface calculation. Record threshold sensitivity, clipping, watertightness and volume basis. |
| Target centroid | Prefer the volume-weighted geometric centroid of the extracted body. Record weighting and computation basis. A property-weighted centroid and a surface-vertex mean are different summaries and need distinct labels. |
| MVI/IP overlap | Geometric intersection of qualified interpreted bodies in a common spatial frame, with absolute volume, each body's overlap fraction, common evaluated domain and extraction rules. Preserve uncertainty and registration sensitivity. |

### 5.3 Geometry conventions and safeguards

- For elevation-positive-up coordinates, local vertical depth at a body point is `terrain_elevation(x, y) - body_elevation(x, y)`. Both surfaces must share the vertical reference. Invalid terrain coverage or datum mismatch makes that depth unavailable.
- Report top and bottom elevations and their terrain-relative depths. Body-wide extrema can occur at different horizontal locations; subtracting those depths does not establish true thickness.
- Preserve multiple intervals when a vertical column or drill trajectory crosses separate body parts. Along-hole interval length is a measured-depth quantity and must not be labelled true thickness.
- For planar bodies, report strike, dip and dip direction with a documented convention. An axial geometric orientation may have a 180-degree ambiguity. Near-horizontal planes have poorly defined strike; near-spherical bodies have poorly defined principal-axis orientation.
- Magnetization direction is a physical-property direction, not geological strike or dip. MVI vector direction must remain separate from body geometry and from drill azimuth/inclination.
- Principal-component fitting may provide a geometric summary. Quantify shape and fit stability before interpreting its axes as a geological plane. Curved, branching and disconnected bodies require local descriptions or explicit qualification.
- Use volume-weighted centroids for variable-sized cells. A centroid may lie outside a concave body and is not automatically a suitable drill target or collar.
- Prefer summed segmented cell volumes or validated watertight surfaces. `length × width × thickness` is a bounding-prism estimate only when that design assumption is explicitly intended; it is not the general body-volume calculation.
- Report sensitivity to threshold, mesh resolution, regularization and geological alternatives. Where valid posterior samples exist, derive distributions by repeating extraction and matching corresponding bodies; document split/merge or missing-body cases. Deterministic sensitivity ranges retain their scenario label.
- Tie quoted precision to resolution and uncertainty. A fine mesh does not justify equally fine geological coordinates or dimensions.

### 5.4 MVI/IP overlap

Co-register models using known horizontal and vertical references. Evaluate actual geometric intersections or a documented common-grid approximation. Do not compare raw cell indices across different meshes. Record resampling resolution and numerical error; neither model should acquire unsupported detail from the other.

For segmented magnetic body `M`, segmented IP body `I`, and a declared common evaluable domain `D`, a reproducible comparison can report:

```text
evaluated_magnetic_volume = V(M ∩ D)
evaluated_ip_volume       = V(I ∩ D)
intersection_volume      = V(M ∩ I ∩ D)
magnetic_overlap_fraction = V(M ∩ I ∩ D) / V(M ∩ D)
ip_overlap_fraction       = V(M ∩ I ∩ D) / V(I ∩ D)
intersection_over_union   = V(M ∩ I ∩ D) / V((M ∪ I) ∩ D)
```

Define `D` from common spatial coverage and scientific qualification. Report how much of each full extracted body lies outside `D`. Zero denominators or absent common support yield an unavailable result; lack of coverage is not evidence of no overlap. Zero intersection is meaningful only after valid overlapping coverage and successful comparison are established.

Overlap is co-location of interpreted physical-property anomalies. It does not establish mineralization, grade, economic viability or independent confirmation when the models share data or enforced coupling. Keep standalone and coupled-model overlap distinguishable. Evaluate threshold, registration, geological and inversion uncertainty when reporting overlap stability.

### 5.5 2D limitations

A qualified two-dimensional section can support model-dependent depth estimates, in-section extents, apparent width/thickness and apparent dip along that section. Report section origin, azimuth, coordinate transformation, terrain, dimensional assumptions and data support.

A single 2D section does not independently resolve full 3D volume, along-strike extent, geological strike or true dip. An out-of-plane extrusion length is an assumption. Multiple sections or independent geological observations may provide additional constraints, but that information must be recorded separately. A 3D forward solver used with a 2D parameterization does not by itself establish 3D geometry.

Three-dimensional structures outside the section can distort a 2D interpretation. Qualification should examine whether the dimensional assumption is adequate for the survey and target. Do not report a synthetic extrusion as a recovered three-dimensional body.

## 6. Prediction products for drill planning

For every interpreted target, deliver its geometry, source observations/models, model-support status, extraction basis, uncertainty and unresolved extents through shared machine-readable products, maps, sections, three-dimensional viewers and reports.

For every proposed hole, record collar coordinates and datum, azimuth/north convention, inclination convention, trajectory, rig/core-size constraints and planned length. Predict entry/exit coordinates and measured-depth intervals for each supported body, retaining separate intersections and identifying which predictions concern physical properties, geological interpretations or assay-supported mineralization.

Where validated uncertainty supports probability statements, provide conditional intersection probabilities and interval distributions with the conditioning assumptions. Otherwise provide qualified deterministic predictions and sensitivity ranges. Ranking scores, robustness fractions and overlap fractions must retain their own meanings.

The planning objective and trade-offs must be explicit. Information gain concerns the stated geological or decision question; maximizing uncertainty reduction in an irrelevant property is not a useful exploration objective. Compare candidate actions against configured budget and feasibility, and account for correlations and redundancy across proposed holes.

## 7. Validation and staged implementation

Use existing utilities, contracts, renderers and phase/workflow orchestration before introducing new mechanisms. A proposed build order is:

1. Establish canonical observations, acquisition qualification and reproducible provenance on representative real inputs.
2. Validate existing physical solvers and their numerical convergence, then add justified geological constraints and coupling candidates.
3. Standardize the shared 3D/2D body-geometry contract, preserving existing outputs during migration and testing the actual consuming paths.
4. Add and benchmark uncertainty inference, including geometry distributions and forward-model inadequacy where estimable.
5. Add trajectory prediction and sequential exploration planning, retaining current deterministic methods as benchmarks.
6. Expand the method library and validate transfer across different geological areas and acquisition types.

Acceptance evidence should include:

- Analytical physical solutions, independent forward/solver benchmarks, numerical convergence and noisy synthetic recovery with realistic acquisition coverage.
- Geometry fixtures independent of production extraction: rotated tabular bodies, variable-sized cells, non-planar/disconnected bodies, terrain variation, truncated bodies and degenerate orientations.
- Overlap checks for unequal meshes, known translations, known intersections, no common support and coupled-model dependence.
- Withheld complete survey lines, holes and appropriately separated spatial regions. Use folds reflecting the intended prediction setting and keep tuning separate from assessment. See [Roberts et al. (2017)](https://doi.org/10.1111/ecog.02881).
- Prospective drilling validation against frozen pre-drilling predictions, including both intercepts and misses, with declared outcome definitions and sampling limitations.
- Prediction error, uncertainty interval coverage/calibration, geological recovery, relevant decision performance and computational cost. A better data fit alone does not establish a better geological prediction.

Significant implementation changes must follow the repository's tests, dependency/lockfile/CI requirements, Windows/Python support, built-wheel checks and real-output inspection described in [AGENTS.md](AGENTS.md). This document itself records the discussion and proposed requirements; implementing and validating them remains separate work.
