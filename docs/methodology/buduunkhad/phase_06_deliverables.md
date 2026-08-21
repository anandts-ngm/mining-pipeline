For **Phase 6 — Recon Mapping and Portable XRF Field Screening**, the deliverables should be much more **field-geology and validation focused** than Phases 1–5.

This phase is where the project starts replacing desktop/support evidence with **direct field observations**: lithology, alteration, mineralization, veins, structures, outcrop condition, pXRF multi-element response, samples, photographs and target upgrade/downgrade decisions.

# A. Expected outputs from Phase 6

| #  | Expected output                             | Format    | Main geological purpose                          |
| -- | ------------------------------------------- | --------- | ------------------------------------------------ |
| 1  | **Recon traverse lines**                    | GPKG      | Record actual geological traverses               |
| 2  | **Field observation points**                | GPKG      | Lithology, alteration, mineralization, structure |
| 3  | **Structural measurement database**         | GPKG      | Strike/dip, faults, veins, joints, contacts      |
| 4  | **pXRF field reading points**               | GPKG      | Spatial elemental screening                      |
| 5  | **pXRF screening register**                 | XLSX      | Complete analytical register                     |
| 6  | pXRF raw exports                            | CSV/XLSX  | Original instrument data                         |
| 7  | pXRF cleaned dataset                        | XLSX/CSV  | QA/QC-controlled working data                    |
| 8  | **pXRF QA/QC report**                       | DOCX/PDF  | CRM, blanks, duplicates, instrument checks       |
| 9  | CRM / blank / duplicate register            | XLSX      | Analytical QA/QC                                 |
| 10 | Vanta vs Titan comparison                   | XLSX/PDF  | Instrument bias/reproducibility                  |
| 11 | **Rock sample points**                      | GPKG      | Laboratory follow-up                             |
| 12 | Rock sample register                        | XLSX      | Sample tracking                                  |
| 13 | **Field photo points/index**                | GPKG/XLSX | Visual evidence                                  |
| 14 | Field photo archive                         | JPG       | Geological record                                |
| 15 | **Lithology observations**                  | GPKG      | Ground-truth geology                             |
| 16 | **Alteration observations**                 | GPKG      | Silicic/sericitic/skarn/etc.                     |
| 17 | **Mineralization observations**             | GPKG      | Sulphide/oxide evidence                          |
| 18 | **Vein / breccia / stockwork observations** | GPKG      | Target validation                                |
| 19 | Outcrop quality / exposure layer            | GPKG      | Confidence / future mapping                      |
| 20 | Access / safety observations                | GPKG      | Field practicality                               |
| 21 | **pXRF single-element anomaly maps**        | PDF/GPKG  | Cu, Pb, Zn, As, Mo, etc.                         |
| 22 | **Multi-element anomaly maps**              | PDF/GPKG  | Deposit-model vectoring                          |
| 23 | **Target upgrade/downgrade map**            | PDF/GPKG  | Ranking update                                   |
| 24 | **Updated target ranking**                  | XLSX/GPKG | Phase decision                                   |
| 25 | **Recon Mapping Report**                    | DOCX/PDF  | Geological field report                          |
| 26 | Daily field logs                            | XLSX/DOCX | Audit trail                                      |
| 27 | Recommended laboratory sample package       | XLSX      | Assay handover                                   |
| 28 | Next-phase recommendation                   | DOCX/XLSX | Trenching/geophysics/drilling decision           |

The document's formal expected outputs are the Recon Traverse Lines, Field Observation Points, pXRF Field Screening Register, pXRF QA/QC Report and Recon Mapping Report, with additional target, anomaly, photo, sample and daily-log products.

---

# B. Main geologist deliverable: Phase 6 Field Geological Database

For Phase 6, I would make the main geologist-facing spatial product:

**`XV023222_Buduunkhad_Phase6_Field_Geology.gpkg`**

It should contain all field observations in one relational database rather than scattered shapefiles.

Recommended structure:

```text
Phase6_Field_Geology.gpkg

01_Recon_Traverse
02_Field_Observation
03_Lithology
04_Alteration
05_Mineralization
06_Structural_Measurements
07_Veins_Breccia_Stockwork
08_pXRF_Field_Readings
09_pXRF_QAQC
10_Rock_Samples
11_Photo_Points
12_Outcrop_Exposure
13_Access_Safety
14_Target_Field_Status
```

This goes somewhat beyond the named source outputs, but it consolidates the field data that the methodology explicitly requires collecting.

---

# C. QGIS + QField geological field project

This is one of the most important deliverables.

Recommended:

**`XV023222_Buduunkhad_Phase6_Field_Geology_Master.qgz`**

plus a synchronized QField project.

The methodology explicitly requires QField to contain background layers such as:

* license boundary
* target polygons
* drone orthophoto
* hillshade/DEM
* geological map
* structural interpretation
* occurrences
* roads/access
* planned traverses

and editable field layers for:

* recon traverse
* observation points
* pXRF points
* samples
* photos
* QA/QC.

I would organize the desktop project like:

```text
00_PROJECT_CONTROL

01_PHASE4_TARGETS

02_PHASE5_DRONE
    Orthophoto
    DEM
    Hillshade
    Slope
    Lineaments
    Outcrops

03_EXISTING_GEOLOGY

04_PLANNED_TRAVERSES

05_ACTUAL_TRAVERSES

06_FIELD_OBSERVATIONS

07_STRUCTURE

08_ALTERATION

09_MINERALIZATION

10_VEINS_BRECCIA_STOCKWORK

11_pXRF
    Cu
    Pb
    Zn
    As
    Mo
    W
    Sn
    Mn
    Fe
    S

12_SAMPLES

13_PHOTOS

14_QAQC

15_TARGET_UPGRADE_DOWNGRADE

16_NEXT_PHASE
```

---

# D. Field Observation Database

This should be one of the central geologist deliverables.

The source already defines a very good QField observation schema, including:

* observation ID
* date
* geologist
* target ID
* coordinates/elevation
* lithology
* alteration
* mineralization
* vein type
* vein width
* structural type
* strike
* dip
* oxidation/weathering
* outcrop quality
* sample information
* photo information
* comments.

I would preserve this structure and add only a few relational fields:

```text
obs_id
target_id
traverse_id
lithology_code
alteration_code
mineralization_code
structure_id
sample_id
xrf_id
photo_id
confidence
validation_status
review_status
```

---

# E. Structural Geology Package

Phase 6 should explicitly produce a **field-verified structural geology dataset**.

The field methodology already requires observations of:

* quartz veins
* carbonate veins
* sulfide veins
* stockwork
* breccia
* faults
* shear zones
* joint sets
* folds
* strike/dip
* vein density
* vein width
* vein orientation.

So I recommend a dedicated:

**`Phase6_Structural_Measurements.gpkg`**

Fields could include:

```text
struct_id
obs_id
target_id
feature_type

strike_deg
dip_deg
dip_direction

vein_width_cm
vein_density
orientation_set

fault_type
shear_intensity
brecciation

mineralization_relation

measurement_method
confidence
photo_id
sample_id
note
```

This is particularly important because Phase 5 drone structures can now be **verified on the ground**.

---

# F. Drone-to-field structural validation

I would make this a specific deliverable because Phase 6 consumes the Phase 5 structural interpretation.

Create:

**`Phase5_Phase6_Structural_Validation.gpkg`**

Example fields:

| Field               | Meaning                      |
| ------------------- | ---------------------------- |
| `feature_id`        | Drone interpretation ID      |
| `field_obs_id`      | Field verification           |
| `feature_type`      | fault/vein/contact/lineament |
| `drone_orientation` | interpreted                  |
| `field_orientation` | measured                     |
| `match_status`      | confirmed/modified/rejected  |
| `difference_deg`    | orientation difference       |
| `field_confidence`  | High/Medium/Low              |
| `note`              | explanation                  |

This is a recommended addition, but it directly supports the stated Phase 6 objective of checking Phase 4–5 targets in the field.

---

# G. pXRF Geological Screening Package

This should be treated as a **field vectoring database**, not simply an Excel table.

The methodology requires pXRF metadata including:

* instrument brand/model/serial number
* method
* reading time
* surface and moisture condition
* Cu
* Pb
* Zn
* As
* Mo
* W
* Sn
* Mn
* Fe
* S
* QA/QC type
* reliability
* decision notes.

Recommended master table:

**`XV023222_Buduunkhad_pXRF_Field_Screening_Register.xlsx`**

with a spatial copy:

**`Phase6_pXRF_Readings.gpkg`**

---

# H. pXRF QA/QC package

This is mandatory and should be delivered separately from geology interpretation.

Include:

```text
pXRF_QAQC/
├── CRM_Readings.xlsx
├── Blank_Readings.xlsx
├── Duplicate_Readings.xlsx
├── Vanta_Titan_Comparison.xlsx
├── Calibration_Check.xlsx
├── Failed_Flagged_Readings.xlsx
├── Daily_QAQC_Log.xlsx
└── pXRF_QAQC_Report.pdf
```

The methodology requires daily calibration checks, CRM, blanks, duplicates, raw export and anomaly summaries, and it specifies that failed CRM performance should flag the day's field readings.

---

# I. Very important: Au handling

For geologists, this should be printed prominently in the Phase 6 procedures and report:

> **Do not treat field pXRF Au as decision-grade Au evidence.**

The source explicitly says Au should not be treated as decision-grade by portable XRF because of low concentrations, nugget effect, detection limits and matrix effects. Laboratory assay is required.

For Au systems, the field team should instead pay particular attention to pathfinder associations such as:

* As
* Sb
* Bi
* Te
* Cu
* Pb
* Zn
* Mn
* Fe
* S

depending on the deposit model.

---

# J. Element anomaly map package

The source explicitly calls for anomaly maps for:

* Cu
* Pb
* Zn
* As
* Mo
* W
* Sn
* Mn
* Fe
* S.

For the geology team, I would organize them into two groups.

### Single-element maps

```text
pXRF_Cu_Anomaly_Map
pXRF_Pb_Anomaly_Map
pXRF_Zn_Anomaly_Map
pXRF_As_Anomaly_Map
pXRF_Mo_Anomaly_Map
pXRF_W_Anomaly_Map
pXRF_Sn_Anomaly_Map
```

### Deposit-model multi-element maps

**Porphyry Cu-Au**

* Cu
* Mo
* As
* Fe
* S

**Epithermal Au-Ag**

* As
* Sb
* Pb
* Zn
* Mn
* Fe
* Ag where reliable

**Skarn**

* Cu
* Zn
* W
* Mo
* Sn
* Fe
* Mn

**Polymetallic vein**

* Pb
* Zn
* Cu
* As
* Sb
* Mn
* Fe

These model-specific combinations are specified in the methodology.

---

# K. Field-validated geology map

I strongly recommend adding:

**`XV023222_Buduunkhad_Phase6_Field_Validated_Geology_Map.pdf`**

It should combine:

* Phase 5 orthophoto
* Phase 3 geology
* actual traverses
* field lithology
* contacts
* faults/shears
* measured structures
* alteration observations
* mineralization
* samples
* pXRF anomalies
* verified/rejected drone interpretations

This is more useful to the geologist than having only separate observation-point maps.

---

# L. Target Upgrade / Downgrade Database

This is one of the most important Phase 6 outputs.

The source explicitly requires target ranking to be updated using:

* previous rank
* field evidence
* pXRF evidence
* QA/QC reliability
* sampling recommendation
* upgrade/downgrade decision
* next-phase recommendation.

Recommended spatial layer:

**`Phase6_Target_Field_Validation.gpkg`**

Fields:

```text
target_id
phase4_class
phase5_drone_status

field_geology_score
alteration_support
mineralization_support
structure_support
pxrf_support
sample_support

qaqc_reliability

field_confidence

decision
    Upgrade
    Maintain
    Hold
    Downgrade

new_priority

lab_assay_required
detailed_mapping_required
trenching_required
geophysics_required
drilling_candidate

decision_reason
geologist
reviewer
date
```

---

# M. Target-by-target geologist summary

Each A/B target should have a concise field validation sheet.

Example structure:

### PR-01 — Field Validation

**Previous rank:** A
**Deposit model:** Porphyry Cu-Au

**Field geology**

* intrusive contact confirmed
* quartz stockwork present
* sericite alteration observed

**Structure**

* NE fault confirmed
* cross-fault intersection identified
* vein set 040/70SE

**pXRF**

* elevated Cu
* elevated Mo
* elevated As
* repeat readings consistent

**Samples**

* RK-001
* RK-002
* RK-003

**Drone validation**

* lineament confirmed as fault
* ASTER alteration field-supported

**QA/QC**

* CRM pass
* blank pass
* duplicates acceptable

**Decision**

* Upgrade / maintain A

**Next**

* lab assay
* detailed mapping
* trench consideration

This is consistent with the report's required target-by-target reporting structure.

---

# N. Rock sample package

The geology team should receive:

**`Rock_Sample_Points.gpkg`**

**`Rock_Sample_Register.xlsx`**

with:

* sample ID
* target ID
* observation ID
* date
* coordinates
* lithology
* alteration
* mineralization
* sample type
* channel length
* vein width
* structural orientation
* photo ID
* pXRF ID
* reason for sampling
* recommended lab package.

That last field — **reason for sampling** — is especially important for later assay interpretation.

---

# O. Photo geology database

Instead of simply putting images in a folder, create:

**`Field_Photo_Index.gpkg`**

Suggested fields:

```text
photo_id
obs_id
sample_id
target_id
date
geologist
direction
subject
lithology
alteration
mineralization
structure
scale_present
filename
caption
```

This is a recommendation, supported by the methodology's requirement to record photo IDs and maintain a field photo register.

---

# P. Phase 6 Recon Mapping Report

The source defines a solid report structure:

1. Cover
2. Executive summary
3. Methodology
4. Target-by-target results
5. QA/QC results
6. Maps
7. Conclusions / next phase.

For geologists, the report should answer three questions for every target:

### 1. Was the geological concept confirmed?

* lithology?
* structure?
* alteration?
* mineralization?

### 2. Is there a coherent geochemical vector?

* pXRF anomaly?
* multi-element association?
* repeatable?
* QA/QC reliable?

### 3. What happens next?

* lab assay
* more mapping
* sampling
* trenching
* geophysics
* drilling
* downgrade

---

# Q. Should Phase 6 include QGIS 3D?

**Yes — now 3D QGIS becomes very useful for field validation.**

I would include:

### `Phase6_Field_Validated_3D_Geology`

Combine:

* Phase 5 drone DTM/DEM
* orthophoto drape
* L2/L3 point cloud where available
* outcrops
* Phase 5 lineaments
* field-verified faults
* measured strike/dip
* veins
* sample points
* pXRF anomalies
* photos
* traverses

The purpose is **not to invent subsurface geology**.

It is to compare:

**remote/drone interpretation → actual field geology**

and show the spatial relationship among:

* structure
* alteration
* mineralization
* samples
* elemental anomalies
* topography.

---

# R. Recommended Phase 6 geologist handover structure

```text
PHASE_06_GEOLOGIST_DELIVERABLES/
│
├── 01_QGIS_QFIELD_MASTER/
│   ├── Phase6_Field_Geology_Master.qgz
│   ├── QField_Project/
│   └── Styles_QML/
│
├── 02_TRAVERSES/
│   └── Recon_Traverse_Lines.gpkg
│
├── 03_FIELD_OBSERVATIONS/
│   ├── Field_Observation_Points.gpkg
│   ├── Lithology.gpkg
│   ├── Alteration.gpkg
│   └── Mineralization.gpkg
│
├── 04_STRUCTURAL_GEOLOGY/
│   ├── Structural_Measurements.gpkg
│   ├── Veins_Breccia_Stockwork.gpkg
│   └── Phase5_Phase6_Structural_Validation.gpkg
│
├── 05_pXRF/
│   ├── Raw/
│   ├── Cleaned/
│   ├── pXRF_Readings.gpkg
│   └── pXRF_Field_Screening_Register.xlsx
│
├── 06_pXRF_QAQC/
│   ├── CRM/
│   ├── Blank/
│   ├── Duplicate/
│   ├── Vanta_vs_Titan/
│   ├── Flagged_Readings/
│   └── pXRF_QAQC_Report.pdf
│
├── 07_SAMPLES/
│   ├── Rock_Sample_Points.gpkg
│   ├── Rock_Sample_Register.xlsx
│   └── Lab_Assay_Submission_Package.xlsx
│
├── 08_PHOTOS/
│   ├── Photo_Index.gpkg
│   ├── Photo_Register.xlsx
│   └── Photos/
│
├── 09_ANOMALY_MAPS/
│   ├── Cu/
│   ├── Pb_Zn/
│   ├── As/
│   ├── Mo/
│   └── Multi_Element/
│
├── 10_TARGET_VALIDATION/
│   ├── Target_Field_Validation.gpkg
│   ├── Upgrade_Downgrade_Map.pdf
│   └── Target_Summary_Sheets/
│
├── 11_3D_FIELD_GEOLOGY/
│   └── QGIS_3D_Field_Validated_Context/
│
├── 12_MAPS/
│   ├── Traverse_Map.pdf
│   ├── Field_Geology_Map.pdf
│   ├── Structural_Map.pdf
│   ├── pXRF_Anomaly_Map.pdf
│   ├── Sample_Location_Map.pdf
│   └── Target_Upgrade_Downgrade_Map.pdf
│
└── 13_REPORTS_NEXT_PHASE/
    ├── Recon_Mapping_Report.pdf
    ├── pXRF_QAQC_Report.pdf
    ├── Daily_Field_Logs/
    └── Next_Phase_Recommendation.xlsx
```

# Recommended Phase 6 deliverable statement

> **“Phase 6 shall deliver a field-validated geological and geochemical screening package integrating reconnaissance traverses, lithology, alteration, mineralization, structural measurements, veins and outcrops, portable-XRF multi-element screening with full QA/QC, rock-sample and photo registers, Phase 5 drone-to-field validation, updated target ranking and explicit upgrade/hold/downgrade recommendations. All field observations shall be maintained in an integrated QGIS/QField geological database with traceable Target–Observation–Structure–pXRF–Sample–Photo relationships.”**

The most important conceptual change is:

**Phase 4 = where should we investigate?**
**Phase 5 = what does high-resolution drone/LiDAR reveal?**
**Phase 6 = does the geology on the ground actually confirm the target?**

And the Phase 6 decision must not be based on a single pXRF number. The document explicitly says the decision should combine **geological setting + alteration/structure + field mineralization evidence + pXRF multi-element response**.
