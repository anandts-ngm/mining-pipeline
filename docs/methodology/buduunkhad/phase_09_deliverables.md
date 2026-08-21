For **Phase 9 — Systematic Soil Grid and Laboratory QA/QC**, the deliverables should now move from Phase 8’s *method testing* to a **full, laboratory-validated systematic geochemical dataset that can materially change target ranking and support trenching, geophysics, and drilling decisions**.

The document defines the purpose as systematically sampling selected priority areas, confirming soil geochemical anomalies by laboratory analysis, and producing the technical basis for the next exploration stage.

# A. Expected outputs from Phase 9

| #  | Expected output                                | Format             | Main purpose                             |
| -- | ---------------------------------------------- | ------------------ | ---------------------------------------- |
| 1  | **Systematic Soil Grid Plan**                  | PDF                | Approved grid design and sampling layout |
| 2  | **Soil Grid Lines**                            | GPKG               | Traverse/grid geometry                   |
| 3  | **Planned Soil Sample Points**                 | GPKG               | Sampling locations                       |
| 4  | **Completed Soil Sample Points**               | GPKG               | Actual field locations                   |
| 5  | **Soil Sample Register**                       | XLSX               | Master field/sample database             |
| 6  | Field observations / soil-regolith attributes  | GPKG/XLSX          | Horizon, depth, soil type, terrain       |
| 7  | Sample photos                                  | JPG + register     | Field traceability                       |
| 8  | **pXRF Screening Register**                    | XLSX/GPKG          | Preliminary field geochemistry           |
| 9  | pXRF QA/QC                                     | XLSX               | Standards, blanks, duplicates            |
| 10 | **Laboratory Submission Register**             | XLSX               | Assay request                            |
| 11 | **Chain-of-Custody**                           | PDF/XLSX           | Laboratory sample control                |
| 12 | **CRM / blank / duplicate register**           | XLSX               | Laboratory QA/QC                         |
| 13 | Raw laboratory assay results                   | XLSX/CSV           | Original lab data                        |
| 14 | Validated assay database                       | XLSX/GPKG          | QA/QC-approved geochemistry              |
| 15 | **Soil QA/QC Report**                          | DOCX/PDF           | Analytical reliability                   |
| 16 | Single-element anomaly maps                    | PDF/GPKG           | Cu, Au, Ag, Pb, Zn, etc.                 |
| 17 | **Multi-element anomaly map**                  | PDF/GPKG           | Deposit-model targeting                  |
| 18 | **Integrated Soil Anomaly Map**                | PDF                | Main geological interpretation           |
| 19 | Anomaly polygons / corridors                   | GPKG               | Spatial target definition                |
| 20 | Open-ended anomaly directions                  | GPKG               | Follow-up planning                       |
| 21 | Infill-grid recommendations                    | GPKG/XLSX          | Resolve anomalous zones                  |
| 22 | **Updated Target Ranking**                     | XLSX/GPKG          | Upgrade/hold/downgrade                   |
| 23 | Trench / geophysics / drilling candidate areas | GPKG               | Next-phase design                        |
| 24 | Phase 10 / next-stage handover                 | QGIS/GPKG/PDF/XLSX | Decision package                         |

The six mandatory outputs explicitly named in the source are the Systematic Soil Grid Plan, Soil Sample Points GeoPackage, Soil Sample Register, Soil QA/QC Report, Soil Assay Results and Soil Anomaly Map.

The guide also identifies Cu, Au, Pb-Zn-Ag and multi-element maps, together with the QA/QC log, laboratory submission form and chain-of-custody, as useful additional outputs.

---

# B. Main geologist deliverable: Phase 9 Soil Geochemistry Master QGIS Project

I would require:

**`XV023222_Buduunkhad_Phase9_Soil_Geochemistry_Master.qgz`**

Recommended layer structure:

```text
00_PROJECT_CONTROL
    License Boundary

01_PHASE4_6_TARGETS
    Prospect Polygons
    Field Validation

02_PHASE5_DRONE
    Orthophoto
    Structures
    Outcrops

03_PHASE7_ROCK_CHANNEL
    Rock Samples
    Channel Samples
    Verified Mineralization

04_PHASE8_ORIENTATION
    Orientation Lines
    Recommended Method
    Regolith Classification

05_SYSTEMATIC_GRID
    Grid Extent
    Grid Lines
    Planned Sample Points
    Actual Sample Points

06_SOIL_FIELD_DATA
    Horizon
    Depth
    Regolith
    Landform
    Contamination

07_pXRF

08_LAB_ASSAY

09_QAQC
    CRM
    Blank
    Duplicate
    Failed / Flagged

10_ELEMENT_ANOMALIES
    Cu
    Au
    Ag
    Pb
    Zn
    Mo
    As
    Sb
    Bi
    W

11_MULTI_ELEMENT_ANOMALIES

12_ANOMALY_POLYGONS

13_TARGET_RANKING

14_NEXT_PHASE
    Infill
    Trench
    Geophysics
    Drill Candidates
```

---

# C. Systematic Soil Grid GIS package

Phase 9 must preserve the actual grid design, not just the sample points.

Recommended spatial deliverables:

**`Soil_Grid_Extent.gpkg`**
**`Soil_Grid_Lines.gpkg`**
**`Soil_Sample_Points_Planned.gpkg`**
**`Soil_Sample_Points_Actual.gpkg`**

The source specifies four grid types:

| Grid        |        Spacing | Use                            |
| ----------- | -------------: | ------------------------------ |
| Recon       | **200 × 50 m** | Broad structural corridor      |
| Target      | **100 × 25 m** | Confirmed multi-evidence area  |
| Infill      |  **50 × 25 m** | Resolve strong anomalies       |
| Vein detail |  **25 × 10 m** | Narrow vein/epithermal targets |



The important rule is that **Phase 8 orientation results determine which grid is used**, rather than applying one spacing everywhere.

---

# D. Grid orientation deliverable

I would explicitly store:

**`Grid_Orientation_and_Rationale.xlsx`**

or fields inside the grid layer:

```text
grid_id
target_id
grid_type
line_spacing_m
sample_spacing_m
grid_azimuth
geological_strike
orientation_reason
phase8_method_reference
reviewer
```

The source requires sample lines to be generally **perpendicular to mineralization/structural strike**, so the grid can properly intersect the anomaly width.

This should be auditable.

---

# E. Soil Sample Master Database

I would make the geologist-facing master table:

**`XV023222_Buduunkhad_Phase9_Soil_Sample_Database.gpkg`**

with fields such as:

```text
sample_id
target_id
grid_id
line_id
station_id

planned_easting
planned_northing
actual_easting
actual_northing

offset_m
offset_reason

elevation
soil_horizon
soil_type
regolith_type
depth_cm
soil_colour
texture
moisture

slope
landform
vegetation
rock_fragment
nearby_outcrop

alteration_evidence
mineralization_evidence
contamination_flag

pxrf_id
lab_id
qaqc_type
photo_id

collector
date
status
comment
```

The source already specifies the basic QGIS sample-point schema, including sample ID, grid type, line/station, coordinates, spacing, target, soil type, slope, landform, depth, weight, pXRF/lab IDs and QA/QC type.

---

# F. Planned vs actual sample locations

This should be an explicit QC layer.

Create:

**`Soil_Sample_Offsets.gpkg`**

Useful fields:

```text
sample_id
planned_x
planned_y
actual_x
actual_y
offset_m
offset_direction
offset_reason
accepted
```

The methodology already allows relocating a point when it cannot be sampled, but the reason must be recorded.

This is important because a systematic grid should remain spatially defensible.

---

# G. pXRF screening package

As in earlier phases, pXRF is a **screening tool**, not the official assay dataset.

The source specifically says it should be used to quickly assess trends in:

* Cu
* Zn
* Pb
* As
* Mo
* Mn
* Fe
* K
* Ca
* Ti
* Ni
* Cr

while Au should primarily rely on laboratory fire assay or appropriate laboratory methods.

Recommended outputs:

**`Phase9_pXRF_Screening.xlsx`**
**`Phase9_pXRF_Points.gpkg`**
**`Phase9_pXRF_QAQC.xlsx`**

---

# H. Laboratory assay package

This becomes the principal analytical dataset.

Recommended master output:

**`XV023222_Buduunkhad_Soil_Assay_Validated.xlsx`**

plus spatial version:

**`Soil_Assay_Validated.gpkg`**

It should preserve both:

### Raw value

what the lab returned

and

### Validated value

the value after unit/detection-limit checks.

Useful fields:

```text
sample_id
batch_id

Au_ppb
Au_ppm
Ag_ppm
Cu_ppm
Pb_ppm
Zn_ppm
Mo_ppm
As_ppm
Sb_ppm
Bi_ppm
W_ppm

analysis_method
detection_limit
original_unit
standardized_unit

overlimit_flag
reassay_flag
qaqc_status
validation_status
```

The guide specifically requires the raw laboratory file to be preserved unchanged and a separate working-validation file to be used.

That separation is important.

---

# I. QA/QC package — mandatory

For Phase 9 this becomes **laboratory-grade QA/QC**, not merely field QA/QC.

The source requires approximately:

* 1 field duplicate / 20 samples
* 1 blank / 20 samples
* 1 CRM / 20–30 samples
* 1 pulp duplicate or lab repeat / 50 samples
* overall QA/QC **minimum 10–15%**.

Recommended structure:

```text
09_QAQC/
├── CRM_Register.xlsx
├── Blank_Register.xlsx
├── Field_Duplicate_Register.xlsx
├── Pulp_Duplicate_Register.xlsx
├── Lab_Repeat_Register.xlsx
├── QAQC_Key_Confidential.xlsx
├── Failed_QAQC_List.xlsx
├── Reassay_Register.xlsx
└── Soil_QAQC_Report.pdf
```

---

# J. CRM performance outputs

The source defines:

* within ±2 SD → **Acceptable**
* ±2–3 SD → **Warning**
* outside ±3 SD → **Failure**

I would create a summary table:

| CRM    | Element | Certified | Lab | Z/SD status | Result |
| ------ | ------- | --------: | --: | ----------- | ------ |
| CRM-01 | Cu      |       ... | ... | <2 SD       | Pass   |
| CRM-02 | Au      |       ... | ... | >3 SD       | Fail   |

Also include simple control charts in the QA/QC report.

---

# K. Duplicate performance

The guide specifies RPD:

**RPD = |Original − Duplicate| / ((Original + Duplicate) / 2) × 100**

and gives a general interpretation:

* <20–30% at anomalous concentrations → good
* 30–50% → warning
* > 50% → investigate.

I recommend storing:

```text
original_id
duplicate_id
element
original_value
duplicate_value
rpd_percent
concentration_class
status
action
```

---

# L. Validated anomaly database

Once assays pass QA/QC, the geologist should receive:

**`Phase9_Validated_Soil_Anomalies.gpkg`**

with separate layers or fields for:

```text
Cu
Au
Ag
Pb
Zn
Mo
As
Sb
Bi
W
```

The source says anomaly thresholds should not rely on one arbitrary cutoff, but should consider statistics, percentiles, background, geological domain, soil/regolith and drainage effects.

The provided general classes are:

| Class       | General percentile |
| ----------- | -----------------: |
| Background  |              <75th |
| Weak        |            75–90th |
| Moderate    |            90–95th |
| Strong      |            95–98th |
| Very strong |              >98th |

These should be treated as guidance and reviewed against geological domains.

---

# M. Single-element anomaly maps

The source explicitly calls for maps for:

* Cu
* Au
* Ag
* Pb
* Zn
* Mo
* As
* Sb
* Bi
* W.

I would deliver at least the main pathfinder maps as both:

* **PDF**
* **GeoPackage / styled QGIS layer**

not just PDF.

---

# N. Multi-element geological target maps

This is one of the most useful geology deliverables.

The source gives the following associations:

| Deposit model               | Multi-element association       |
| --------------------------- | ------------------------------- |
| Porphyry Cu-Au              | Cu + Au + Mo + Ag ± Bi ± Te     |
| High-sulfidation epithermal | Au + Ag + As + Sb + Hg ± Cu     |
| Low-sulfidation epithermal  | Au + Ag + Pb + Zn + As ± Sb     |
| Polymetallic vein           | Pb + Zn + Ag + Cu + Au + As     |
| Skarn                       | Cu + Au + Fe + W + Mo + Bi ± Zn |



Recommended spatial outputs:

```text
Porphyry_CuAu_Soil_Index
Epithermal_HS_Index
Epithermal_LS_Index
Polymetallic_Vein_Index
Skarn_Index
```

They should be treated as **interpretive geochemical indices**, not direct proof of a deposit type.

---

# O. Anomaly continuity and open-direction layer

This is an important deliverable I would add explicitly.

The guide says a meaningful anomaly should ideally:

* occur in multiple adjacent samples
* relate to structure
* relate to alteration
* agree with rock-chip/pXRF evidence
* agree with drainage evidence
* have a geological trend
* potentially remain open-ended.

Create:

**`Phase9_Anomaly_Corridors.gpkg`**

with:

```text
anomaly_id
target_id
element_suite
anomaly_class
length_m
width_m
orientation
sample_count

structure_support
alteration_support
rockchip_support
pxrf_support
drainage_support

open_north
open_south
open_east
open_west

confidence
followup_action
```

---

# P. Infill Grid Recommendations

Not every anomaly should jump directly to trenching or drilling.

Recommended:

**`Phase9_Infill_Grid_Recommendations.gpkg`**

Use when:

* anomaly is open-ended
* sample spacing is too broad
* anomaly is based on only a few adjacent samples
* QA/QC is acceptable but geometry is unresolved
* geology suggests the anomaly should continue.

Possible recommendation:

```text
Current grid: 100 x 25 m
Recommended infill: 50 x 25 m
```

or

```text
Current grid: 50 x 25 m
Vein detail follow-up: 25 x 10 m
```

This follows the staged grid logic in the source.

---

# Q. Updated Prospect / Target Ranking

This is a **major Phase 9 geologist deliverable**.

The previous target ranking should now be updated using **laboratory-validated soil geochemistry**.

Recommended:

**`Phase9_Updated_Target_Ranking.gpkg`**

Fields:

```text
target_id

previous_rank
previous_score

soil_geochem_score
anomaly_strength
anomaly_continuity
multi_element_support

geological_support
structural_support
rockchip_support
field_support
drone_support

qaqc_confidence

updated_score
updated_rank

decision
next_action
```

Possible decisions:

* **Upgrade**
* Maintain
* Infill
* Hold
* Downgrade

---

# R. Next-action decision layer

I would explicitly deliver:

**`Phase9_Next_Phase_Targets.gpkg`**

with categories:

```text
INFILL_SOIL
TRENCH
DETAILED_MAPPING
IP_RESISTIVITY
MAGNETICS
DRILL_TARGET_REVIEW
HOLD
DOWNGRADE
```

Because the source says the systematic soil program is intended to provide the technical basis for **trenching, geophysics and drilling-target decisions**.

---

# S. Trench Candidate Map

I would make this a geologist-facing deliverable:

**`Phase9_Trench_Candidate_Map.pdf`**

Show:

* validated soil anomaly
* anomaly axis
* geological contact
* fault/shear
* rock samples
* field observations
* drone structures
* topography
* proposed trench orientation.

A proposed trench should generally be designed to **cross the interpreted geological/anomaly trend**, rather than simply follow the highest sample values.

Detailed trench design belongs in the next stage, but Phase 9 should identify candidate corridors.

---

# T. Geophysics Candidate Map

Similarly:

**`Phase9_Geophysics_Candidate_Areas.gpkg`**

Possible categories:

* IP/resistivity
* magnetics
* other geophysical follow-up

linked to:

* deposit model
* target geometry
* alteration
* sulfide evidence
* anomaly extent
* terrain/access.

This is a recommended geology handover derived from the source's stated next-stage purpose.

---

# U. Should Phase 9 include QGIS 3D?

**Yes, but as an integrated target-review scene, not as a primary geochemistry deliverable.**

Recommended:

### `Phase9_Soil_Anomaly_3D_Context`

Use:

* Phase 5 DTM / orthophoto
* geology
* faults
* soil sample points
* anomaly classes
* rock-chip samples
* pXRF observations
* drainage
* prospect polygons
* proposed trench corridors.

It can help understand:

* anomaly versus slope
* downslope dispersion
* anomaly versus contact/fault
* anomaly width
* open directions
* terrain practicality.

But statistical/geological interpretation remains more important than the 3D visualization itself.

---

# V. Recommended Phase 9 geologist handover structure

```text
PHASE_09_GEOLOGIST_DELIVERABLES/
│
├── 01_QGIS_MASTER/
│   ├── Phase9_Soil_Geochemistry_Master.qgz
│   └── Styles_QML/
│
├── 02_GRID_DESIGN/
│   ├── Soil_Grid_Extent.gpkg
│   ├── Soil_Grid_Lines.gpkg
│   ├── Planned_Sample_Points.gpkg
│   └── Systematic_Soil_Grid_Plan.pdf
│
├── 03_FIELD_COLLECTION/
│   ├── Actual_Sample_Points.gpkg
│   ├── Soil_Sample_Register.xlsx
│   ├── Sample_Offsets.gpkg
│   └── Photos/
│
├── 04_pXRF/
│   ├── Raw/
│   ├── Screening_Register.xlsx
│   └── pXRF_QAQC.xlsx
│
├── 05_LAB_SUBMISSION/
│   ├── Submission_Form.xlsx
│   ├── Chain_of_Custody.pdf
│   └── Batch_Register.xlsx
│
├── 06_LAB_ASSAYS/
│   ├── Raw_Lab_Results/
│   ├── Validation_Working/
│   └── Validated_Soil_Assay.xlsx
│
├── 07_QAQC/
│   ├── CRM/
│   ├── Blank/
│   ├── Duplicate/
│   ├── Pulp_Duplicate/
│   ├── Reassays/
│   └── Soil_QAQC_Report.pdf
│
├── 08_ELEMENT_ANOMALIES/
│   ├── Cu/
│   ├── Au/
│   ├── Ag/
│   ├── Pb_Zn/
│   ├── Mo/
│   ├── As_Sb/
│   └── Other/
│
├── 09_MULTI_ELEMENT/
│   ├── Porphyry_CuAu/
│   ├── Epithermal/
│   ├── Polymetallic/
│   └── Skarn/
│
├── 10_ANOMALY_INTERPRETATION/
│   ├── Validated_Anomalies.gpkg
│   ├── Anomaly_Corridors.gpkg
│   └── Open_Directions.gpkg
│
├── 11_TARGET_RANKING/
│   ├── Updated_Target_Ranking.gpkg
│   └── Updated_Target_Ranking.xlsx
│
├── 12_NEXT_ACTION/
│   ├── Infill_Grid.gpkg
│   ├── Trench_Candidates.gpkg
│   ├── Geophysics_Candidates.gpkg
│   └── Drill_Target_Review.gpkg
│
├── 13_3D_CONTEXT/
│   └── QGIS_3D_Soil_Anomaly_Context/
│
└── 14_MAPS_REPORTS/
    ├── Soil_Anomaly_Map.pdf
    ├── Multi_Element_Target_Map.pdf
    ├── Trench_Candidate_Map.pdf
    └── Soil_QAQC_Report.pdf
```

# Recommended Phase 9 deliverable statement

> **“Phase 9 shall deliver a systematic, laboratory-validated soil geochemical dataset over prioritized target areas using grid spacing and orientation established by Phase 8. The deliverables shall include planned and actual soil sampling grids, complete field and laboratory databases, full CRM/blank/duplicate QA/QC validation, single- and multi-element anomaly maps, interpreted anomaly corridors and open directions, updated prospect ranking, and spatial recommendations for infill soil sampling, trenching, geophysics and drilling-target review within an integrated QGIS environment.”**

The progression is now very clear:

**Phase 8:** *What soil-geochemical method works here?*
**Phase 9:** *Using that validated method, where is the laboratory-confirmed geochemical anomaly, how coherent is it, and what should we test next?*

The phase should only support advancement when the anomaly is **multi-sample, geologically coherent, QA/QC acceptable, consistent with structure and previous rock/pXRF/field evidence, and sufficiently strong to upgrade the target ranking**.

The file concludes that the final Phase 9 package should contain validated soil anomalies, QA/QC, laboratory-validated results, the sample-point database and the updated target ranking, providing the technical basis for trench, geophysical and drilling-target selection.
