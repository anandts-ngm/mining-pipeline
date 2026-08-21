For **Phase 8 — Orientation Soil, Stream Sediment and Heavy Mineral Check**, the deliverables should be framed as **method-validation and geochemical-survey design outputs**, not yet as a full systematic soil survey.

The core purpose is to determine **how the next systematic geochemical program should be executed**: which horizon, depth, mesh size and spacing work best; whether residual or transported material is reliable; whether pXRF tracks laboratory results; and which drainage/heavy-mineral anomalies deserve upstream follow-up.

The document explicitly says Phase 8 should validate the sampling method **before launching a systematic grid survey**.

# A. Expected outputs from Phase 8

| #  | Expected output                        | Format             | Main purpose                                               |
| -- | -------------------------------------- | ------------------ | ---------------------------------------------------------- |
| 1  | **Orientation Soil Survey Plan**       | PDF                | Defines trial lines, spacing, depths, horizons, mesh tests |
| 2  | **Orientation Soil Sample Points**     | GPKG               | Spatial sampling design                                    |
| 3  | Orientation lines / profiles           | GPKG               | Cross anomaly–background–geology                           |
| 4  | **Soil Sample Register**               | XLSX/GPKG          | Complete field/sample database                             |
| 5  | Depth comparison table                 | XLSX               | 20/40/60/80 cm comparison                                  |
| 6  | Horizon comparison table               | XLSX               | A/B/C horizon response                                     |
| 7  | Residual / transported classification  | GPKG/XLSX          | Regolith reliability                                       |
| 8  | Mesh-size comparison                   | XLSX               | -80/-120/-180 mesh testing                                 |
| 9  | **pXRF vs Laboratory Comparison**      | XLSX               | Determine pXRF screening reliability                       |
| 10 | pXRF QA/QC register                    | XLSX               | CRM/blank/duplicate controls                               |
| 11 | Element statistics / thresholds        | XLSX               | Background and anomaly definition                          |
| 12 | Soil anomaly maps                      | PDF/GPKG           | Element response by method                                 |
| 13 | **Stream Sediment Follow-Up Plan**     | PDF                | Upstream tracing strategy                                  |
| 14 | Stream sediment follow-up points       | GPKG               | Planned drainage samples                                   |
| 15 | Catchment analysis                     | GPKG               | Source-area interpretation                                 |
| 16 | **Heavy Mineral Follow-Up Plan**       | PDF                | Source tracing                                             |
| 17 | Heavy mineral follow-up points         | GPKG               | Planned sample locations                                   |
| 18 | Heavy mineral target ranking           | XLSX               | Priority follow-up areas                                   |
| 19 | **Recommended Systematic Soil Method** | PDF                | Approved Phase 9 methodology                               |
| 20 | Recommended soil grid spacing          | XLSX/GPKG          | Systematic grid design                                     |
| 21 | Phase 8 QA/QC Log                      | XLSX               | Process control                                            |
| 22 | Phase 9 handover package               | QGIS/GPKG/XLSX/PDF | Systematic survey implementation                           |

The source formally requires five primary outputs: the Orientation Soil Survey Plan, Soil Sample Register, pXRF–Lab Comparison, Stream Sediment Follow-Up Plan and Heavy Mineral Follow-Up Plan.

It additionally recommends the QA/QC log, systematic soil methodology, grid-spacing table, stream-sediment catchment GeoPackage and heavy-mineral target ranking.

---

# B. Main geologist deliverable: Phase 8 Geochemical Orientation QGIS Project

I would make the principal GIS deliverable:

**`XV023222_Buduunkhad_Phase8_Geochemical_Orientation_Master.qgz`**

Recommended organization:

```text
00_PROJECT_CONTROL
    License Boundary

01_GEOLOGY
    Lithology
    Contacts
    Intrusives
    Faults / Structures
    Alteration

02_PREVIOUS_TARGETS
    Phase 4 Prospects
    Phase 6 Field Validation
    Phase 7 Samples

03_TERRAIN_DRAINAGE
    DEM
    Hillshade
    Drainage Network
    Catchments

04_HISTORICAL_GEOCHEMISTRY
    Stream Sediment
    Heavy Mineral
    Occurrences

05_ORIENTATION_SOIL
    Orientation Lines
    Soil Sample Points
    Depth Tests
    Horizon Tests
    Mesh Tests

06_SOIL_REGOLITH
    Residual Soil
    Transported Soil
    Alluvium / Colluvium
    Regolith Flags

07_pXRF_LAB
    pXRF Results
    Lab Results
    Comparison

08_STREAM_SEDIMENT
    Historical Anomalies
    Catchments
    Follow-Up Points

09_HEAVY_MINERAL
    Historical Anomalies
    Mineral Assemblages
    Follow-Up Points

10_RECOMMENDED_SYSTEMATIC_GRID

11_QAQC

12_PHASE9_HANDOVER
```

The source already requires geology, drainage, DEM, stream-sediment, heavy-mineral, occurrence, field observations and prospectivity layers to be reviewed together in QGIS.

---

# C. Orientation Soil Survey Package

This should be the central Phase 8 geological/geochemical deliverable.

The orientation lines must **not be randomly located**. They should cross:

* anomaly centers
* anomaly margins
* background areas
* geological contacts
* faults
* alteration zones
* residual soil
* transported cover
* drainage-influenced ground.

Recommended deliverables:

**`Orientation_Lines.gpkg`**

**`Orientation_Soil_Sample_Points.gpkg`**

**`Orientation_Soil_Survey_Plan.pdf`**

---

# D. Recommended orientation spacing test

The source suggests:

| Purpose                   |       Spacing |
| ------------------------- | ------------: |
| Detailed profile          |      **25 m** |
| Standard orientation line |      **50 m** |
| Broad test                |     **100 m** |
| Background control        | **100–200 m** |



The geology team should not automatically use 50 m for the full project.

Phase 8 should determine whether the actual systematic grid should later be:

* 25 m
* 50 m
* 100 m
* or another justified spacing.

---

# E. Soil depth and horizon test package

This is one of the most important Phase 8 outputs.

The source recommends comparing approximately:

* 0–20 cm
* 20–40 cm
* 40–60 cm
* 60–80 cm

and distinguishing A, B and C horizons.

Recommended database:

**`Phase8_Soil_Depth_Horizon_Test.xlsx`**

with fields such as:

```text
site_id
sample_id

depth_from_cm
depth_to_cm

horizon
soil_colour
grain_size
clay_content
carbonate
organic_content
moisture

residual_transported

Cu
Pb
Zn
As
Mo
Sb
Au_lab

pxrf_result
lab_result

response_ratio
preferred_method_flag
```

---

# F. Residual vs Transported Regolith Map

I would make this an explicit geologist deliverable.

Recommended:

**`Phase8_Regolith_Classification.gpkg`**

Classes:

```text
Residual
Colluvial
Alluvial
Slope_Wash
Transported_Unknown
Thin_Soil_Weathered_Bedrock
Rock_Outcrop
```

The source emphasizes that residual soil is generally preferable for systematic soil surveys, while transported material must be flagged because it may not represent the underlying bedrock.

This layer may become just as important as the soil anomaly map itself.

---

# G. Mesh-size test package

The source proposes comparing:

* **-80 mesh**
* **-120 mesh**
* **-180 mesh**

to identify which fraction gives the clearest anomaly/background contrast for elements such as Cu, Au, Ag, Pb, Zn, As, Sb and Mo.

Recommended output:

**`Phase8_Mesh_Response_Comparison.xlsx`**

Example:

| Element |      -80 |   -120 |        -180 | Recommended |
| ------- | -------: | -----: | ----------: | ----------- |
| Cu      | moderate | strong |      strong | -120        |
| As      |     weak | strong | very strong | -180        |
| Zn      |   strong | strong |    moderate | -80/-120    |

The final choice should come from the actual Phase 8 results.

---

# H. pXRF vs laboratory comparison

This is a major Phase 8 decision point.

The document clearly states that pXRF is a **screening tool**, not a replacement for laboratory assay.

The comparison should evaluate:

* trend consistency
* absolute-value difference
* detection limits
* moisture effects
* matrix effects
* duplicate precision
* analytical method compatibility.

Recommended output:

**`XV023222_Buduunkhad_Phase8_pXRF_vs_Lab_Comparison.xlsx`**

plus correlation plots for individual elements where sufficient data exist.

The final Phase 8 decision should state for each element:

```text
Cu  → pXRF suitable for field screening
Pb  → suitable
Zn  → suitable
As  → conditional
Mo  → conditional
Au  → laboratory only
```

Only if the actual Phase 8 results support those conclusions.

---

# I. Soil geochemical anomaly package

After laboratory results are available, produce maps by element.

Potential geology-facing outputs:

```text
Soil_Cu_Anomaly
Soil_Pb_Anomaly
Soil_Zn_Anomaly
Soil_As_Anomaly
Soil_Mo_Anomaly
Soil_Sb_Anomaly
Soil_Au_Anomaly
```

and selected multi-element combinations.

But Phase 8 should primarily compare:

**method response**, not yet create the definitive prospectivity map.

For example:

* B horizon vs C horizon
* 40 cm vs 60 cm
* -80 vs -120 mesh
* residual vs transported soil

The source specifically requires deriving statistics, background, thresholds and anomaly values and comparing depth/horizon/mesh response.

---

# J. Stream Sediment Follow-Up Package

This is the second major geologist deliverable.

The aim is to move **upstream from an anomalous sample toward the possible source**.

Recommended outputs:

**`StreamSediment_FollowUp_Points.gpkg`**

**`StreamSediment_Catchments.gpkg`**

**`StreamSediment_FollowUp_Plan.pdf`**

The follow-up points should include:

* upstream of the original anomaly
* confluences
* individual tributary branches
* fault/drainage intersections
* drains leaving alteration zones
* downstream of occurrences
* background drainages.

---

# K. Catchment Source Interpretation Layer

I strongly recommend adding:

**`Phase8_Drainage_Source_Interpretation.gpkg`**

Fields:

```text
catchment_id
anomaly_sample_id

anomaly_elements

main_upstream_branch
secondary_branch

upstream_lithology
fault_support
contact_support
alteration_support
occurrence_support

source_area_confidence

recommended_followup
soil_grid_candidate

geologist_comment
```

That converts stream-sediment data from simple sample points into a geological source model.

---

# L. Heavy Mineral Follow-Up Package

The source specifically identifies heavy-mineral indicators including:

* magnetite
* ilmenite
* chromite
* scheelite
* cassiterite
* garnet
* zircon
* monazite
* gold
* sulfides
* oxide minerals.

Recommended outputs:

**`HeavyMineral_FollowUp_Points.gpkg`**

**`HeavyMineral_Target_Ranking.xlsx`**

**`HeavyMineral_FollowUp_Plan.pdf`**

Also record:

* trap type
* sample mass
* concentrate mass
* magnetic fraction
* visible minerals
* upstream geology.

---

# M. Heavy-mineral source interpretation

A useful geologist-facing layer would be:

**`HeavyMineral_Source_Candidates.gpkg`**

For example:

| Mineral association     | Geological implication from source                  |
| ----------------------- | --------------------------------------------------- |
| Scheelite               | W-skarn / greisen possibility                       |
| Cassiterite             | Sn-related granite system                           |
| Visible gold / sulfides | Au-bearing vein / epithermal / orogenic possibility |
| Chromite                | Ultramafic source                                   |
| Zircon / monazite       | Felsic/background source                            |

The source provides these interpretation checks explicitly.

These should remain **exploration hypotheses**, not deposit confirmation.

---

# N. Recommended Systematic Soil Survey Method — the most important final deliverable

This is arguably the real product of Phase 8.

Recommended:

**`XV023222_Buduunkhad_Recommended_Systematic_Soil_Method.pdf`**

It should state explicitly:

### Soil horizon

Example:

> B horizon

### Sampling depth

Example:

> 40–60 cm

### Mesh

Example:

> -120 mesh

### Grid spacing

Example:

> 50 × 100 m

### Detailed infill

Example:

> 25 × 50 m over strong anomalies

### Regolith rule

Example:

> Residual soil accepted; transported soil separately flagged.

### pXRF use

Example:

> Cu/Pb/Zn field screening permitted; official interpretation based on laboratory assays.

### Laboratory package

* selected elements
* analytical method
* detection limits
* QA/QC requirements

The exact values should come from the Phase 8 results, not be predetermined.

---

# O. Recommended Systematic Soil Grid GIS layer

I would also deliver:

**`Phase9_Recommended_Soil_Grid.gpkg`**

with:

```text
grid_id
sample_id_planned
easting
northing

line_spacing
sample_spacing

priority
regolith_expected
target_id
prospect_id

orientation_basis
```

This means the next phase can start directly from a validated geochemical design.

---

# P. Phase 8 Decision Matrix

I recommend creating:

**`Phase8_Method_Decision_Matrix.xlsx`**

with a simple structure:

| Parameter | Tested alternatives  | Selected       | Reason                       |
| --------- | -------------------- | -------------- | ---------------------------- |
| Horizon   | A/B/C                | B              | strongest contrast           |
| Depth     | 20/40/60/80 cm       | 40–60          | stable response              |
| Mesh      | -80/-120/-180        | -120           | strongest anomaly/background |
| Spacing   | 25/50/100 m          | 50 m           | anomaly resolved             |
| Regolith  | residual/transported | residual       | source-related               |
| pXRF      | field/lab comparison | screening only | moderate correlation         |

Again, values here are illustrative.

The actual Phase 8 decision gate explicitly requires decisions on horizon, depth, mesh, spacing, residual/transported handling, pXRF use and laboratory methods.

---

# Q. Should Phase 8 include 3D QGIS?

**Only lightly.**

3D QGIS can be useful for **drainage/catchment and terrain interpretation**, especially to understand:

* upstream/downstream relationships
* catchment divides
* anomaly source direction
* slope transport
* colluvial dispersion
* soil vs outcrop position.

Recommended scene:

### `Phase8_Geochemical_Terrain_3D`

Use:

* DEM terrain
* drainage
* catchments
* stream-sediment points
* heavy-mineral points
* soil orientation lines
* geology
* faults
* occurrences
* prospect polygons.

Unlike Phase 5–7, 3D is **not a core Phase 8 deliverable**. Here the important issue is geochemical methodology and landscape-process interpretation.

---

# R. Recommended Phase 8 geologist handover structure

```text
PHASE_08_GEOLOGIST_DELIVERABLES/
│
├── 01_QGIS_MASTER/
│   ├── Phase8_Geochemical_Orientation_Master.qgz
│   └── Styles_QML/
│
├── 02_ORIENTATION_SOIL/
│   ├── Orientation_Lines.gpkg
│   ├── Orientation_Soil_Points.gpkg
│   ├── Orientation_Soil_Survey_Plan.pdf
│   └── Soil_Sample_Register.xlsx
│
├── 03_DEPTH_HORIZON/
│   ├── Depth_Test.xlsx
│   ├── Horizon_Test.xlsx
│   └── Depth_Horizon_Response_Maps/
│
├── 04_REGOLITH/
│   └── Regolith_Classification.gpkg
│
├── 05_MESH_TEST/
│   └── Mesh_Response_Comparison.xlsx
│
├── 06_pXRF_LAB_COMPARISON/
│   ├── pXRF_Readings.xlsx
│   ├── Lab_Results.xlsx
│   ├── pXRF_vs_Lab_Comparison.xlsx
│   └── Correlation_Plots/
│
├── 07_SOIL_ANOMALY/
│   └── Element_Maps/
│
├── 08_STREAM_SEDIMENT/
│   ├── Catchment_Analysis.gpkg
│   ├── FollowUp_Points.gpkg
│   ├── Source_Interpretation.gpkg
│   └── StreamSediment_FollowUp_Plan.pdf
│
├── 09_HEAVY_MINERAL/
│   ├── FollowUp_Points.gpkg
│   ├── Source_Candidates.gpkg
│   ├── Target_Ranking.xlsx
│   └── HeavyMineral_FollowUp_Plan.pdf
│
├── 10_3D_TERRAIN_CONTEXT/
│   └── QGIS_3D_Geochemical_Terrain/
│
├── 11_QAQC/
│   └── Phase8_QAQC_Log.xlsx
│
├── 12_RECOMMENDED_METHOD/
│   ├── Recommended_Systematic_Soil_Method.pdf
│   ├── Recommended_Grid_Spacing.xlsx
│   ├── Method_Decision_Matrix.xlsx
│   └── Phase9_Recommended_Soil_Grid.gpkg
│
└── 13_PHASE9_HANDOVER/
```

# Recommended Phase 8 deliverable statement

> **“Phase 8 shall deliver a validated geochemical orientation and survey-design package defining the optimum soil sampling horizon, depth, size fraction, sampling spacing, residual/transported regolith criteria, pXRF screening applicability and laboratory analytical method, together with stream-sediment catchment/source analysis, heavy-mineral source interpretation and prioritized follow-up locations. The outputs shall be integrated in QGIS and converted into a recommended systematic soil-grid and follow-up program for the subsequent exploration phase.”**

The cleanest way to distinguish Phase 8 is:

**Phase 7:** *Do laboratory-quality rock/channel samples confirm the mineralized geological target?*
**Phase 8:** *What surface-geochemical method will reliably detect and trace that target across areas with poorer exposure?*

The phase is successfully completed when the project can state, with evidence, **which horizon, depth, mesh and spacing to use; how to treat transported material; whether pXRF is suitable for screening; which stream anomalies should be followed upstream; and which heavy-mineral anomalies deserve source-area follow-up**.
