For **Phase 7 — Rock Chip, Channel and Verification Sampling**, the deliverables should shift from field screening to **laboratory-verifiable geological sampling with full traceability and QA/QC**.

Phase 6 asked whether the target is geologically supported on the ground; **Phase 7 must collect defensible physical samples from those confirmed mineralized/altered/structurally favorable locations and deliver them to the laboratory under controlled QA/QC and chain-of-custody procedures**.

The methodology defines the purpose as confirming mineralization, alteration, veins, gossans, sulfides, intrusive contacts, shear/fault zones and altered lithologies through standardized sampling, while preparing a laboratory-ready sample package.

# A. Expected outputs from Phase 7

| #  | Expected output                  | Format           | Geological purpose                               |
| -- | -------------------------------- | ---------------- | ------------------------------------------------ |
| 1  | **Sampling Target Map**          | PDF/QGIS         | Defines where and why to sample                  |
| 2  | **Sampling Target Points**       | GPKG             | Planned sample locations                         |
| 3  | **Rock Chip Sample Database**    | GPKG/XLSX        | Point samples from mineralized/altered rock      |
| 4  | **Channel Sample Database**      | GPKG/XLSX        | Representative interval sampling                 |
| 5  | **Float Sample Database**        | GPKG/XLSX        | Mineralized float/source-vector evidence         |
| 6  | **Verification Sample Database** | GPKG/XLSX        | Confirmation of Phase 6 anomalies/occurrences    |
| 7  | Master Sample Register           | XLSX             | All geological samples                           |
| 8  | Sample Photo Register            | XLSX/GPKG        | Visual evidence and traceability                 |
| 9  | Channel interval table           | XLSX             | From/to, length, orientation, width              |
| 10 | Geological sample descriptions   | XLSX/GPKG        | Lithology, alteration, mineralization, structure |
| 11 | **QA/QC insertion plan**         | XLSX             | CRM, blank, duplicates                           |
| 12 | QA/QC sample register            | XLSX             | Quality-control tracking                         |
| 13 | **Chain-of-Custody records**     | PDF/XLSX         | Sample custody control                           |
| 14 | Sample batch register            | XLSX             | Field-to-laboratory batches                      |
| 15 | **Laboratory Submission Sheet**  | XLSX/PDF         | Analytical instructions                          |
| 16 | Requested assay package          | XLSX             | Au/Ag/base metals/pathfinders etc.               |
| 17 | Laboratory receipt confirmation  | PDF/email record | Confirms handover                                |
| 18 | **Assay Import Template**        | XLSX             | Ready for incoming laboratory results            |
| 19 | Sample Location Map              | PDF              | Spatial overview                                 |
| 20 | Sampling QA/QC report            | PDF/DOCX         | Sampling integrity                               |
| 21 | Verification status map          | PDF/GPKG         | Confirmed / partial / not confirmed              |
| 22 | Phase 8 assay-ready handover     | Folder/database  | Lab result integration                           |

The formal expected files specified by the document are the Sampling Plan, Rock Chip Sample Register, Rock Chip QA/QC Plan, Laboratory Submission spreadsheet and Assay Import Template.

---

# B. Main geologist deliverable: Phase 7 Sampling QGIS Project

I would require a geologist-ready project:

**`XV023222_Buduunkhad_Phase7_Verification_Sampling_Master.qgz`**

Recommended structure:

```text
00_PROJECT_CONTROL
    License Boundary

01_PHASE4_TARGETS

02_PHASE5_DRONE
    Orthophoto
    DEM
    Structural Interpretation

03_PHASE6_FIELD_VALIDATION
    Traverses
    Observations
    pXRF
    Structures
    Alteration
    Mineralization

04_SAMPLING_TARGETS

05_ROCK_CHIP_SAMPLES

06_CHANNEL_SAMPLES

07_FLOAT_SAMPLES

08_VERIFICATION_SAMPLES

09_QAQC_SAMPLES
    CRM
    Blank
    Field Duplicate

10_SAMPLE_PHOTOS

11_SAMPLE_BATCHES_COC

12_LAB_SUBMISSION

13_VERIFICATION_STATUS

14_ASSAY_IMPORT_READY
```

The document explicitly requires QGIS/QField target layers and field-route maps as part of sample planning.

---

# C. Master Sampling GeoPackage

Rather than maintaining separate disconnected files, I recommend:

**`XV023222_Buduunkhad_Phase7_Sampling_Database.gpkg`**

with relational layers such as:

```text
Sampling_Targets
RockChip_Samples
Channel_Samples
Channel_Intervals
Float_Samples
Verification_Samples
QAQC_Samples
Sample_Photos
Sample_Batches
Sampling_Tracks
Verification_Status
```

The spreadsheet can remain the formal laboratory register, but the GeoPackage becomes the geologist's spatial master.

---

# D. Sampling Target Layer

Before field sampling starts, every proposed sample should have a geological reason.

Recommended fields:

```text
target_sample_id
prospect_id
phase6_obs_id
target_type
recommended_sample_type

geological_reason
lithology_target
alteration_target
mineralization_target
structure_target

pxrf_support
drone_support
historical_support

priority
planned_by
review_status
```

For example:

**BUD-ST-014**

* Target: PR-01
* Sample type: channel
* Reason: sulfide-bearing quartz vein crossing mapped fault
* Phase 6: elevated Cu-As
* Expected model: hydrothermal Au-Cu vein
* Priority: High

The methodology requires Phase 6 observations, pXRF anomalies, veins, gossans, contacts, shear/fault zones and altered lithologies to be overlaid in QGIS when selecting sampling targets.

---

# E. Rock Chip Sampling Package

Rock chip samples should be delivered as both:

**`RockChip_Samples.gpkg`**

and

**`Rock_Chip_Sample_Register.xlsx`**

Each sample should include:

* Sample ID
* coordinates
* date
* collector
* target/prospect
* lithology
* alteration
* mineralization
* structural setting
* sample mass
* pXRF reference
* photo ID
* drone reference
* geological rationale

The methodology specifies approximately **1–3 kg of representative material**, together with coordinates, photos, geological description and sample registration.

---

# F. Channel Sampling Package

Channel sampling is significantly more important than simple rock-chip sampling when the geology allows it because it begins to provide **width-controlled representative information**.

The source requires channels to cut the mineralized object as nearly perpendicular as possible and records interval length, vein width, orientation and start/end positions.

I would deliver:

**`Channel_Samples.gpkg`**

and a related:

**`Channel_Intervals.xlsx`**

Recommended fields:

```text
channel_id
sample_id
target_id

start_x
start_y
end_x
end_y

from_m
to_m
interval_m

channel_azimuth
channel_dip

vein_strike
vein_dip
true_width_estimate

lithology
alteration
mineralization

sample_mass
photo_id
confidence
```

### Important

Keep **sample interval length** separate from **estimated true mineralized width**.

They are not automatically the same thing.

---

# G. Channel line geometry in QGIS

I would add a dedicated spatial deliverable:

**`Phase7_Channel_Lines.gpkg`**

Each channel should be shown as a line across the outcrop/mineralized zone, with interval samples attached.

In QGIS, a geologist should be able to click one channel and immediately see:

```text
CH-001
│
├── BUD-CH-001   0.0–0.5 m
├── BUD-CH-002   0.5–1.0 m
├── BUD-CH-003   1.0–1.5 m
└── BUD-CH-004   1.5–2.0 m
```

This becomes very valuable once assays arrive.

---

# H. Float Sample Package

Float samples must remain clearly separated from in-situ bedrock samples.

The source explicitly requires recording:

* distribution
* shape
* transported character
* coordinates
* photographs
* possible source direction
* a statement that the source is unknown where appropriate.

Recommended fields:

```text
sample_id
float_shape
angularity
transport_distance_estimate
possible_source_direction
possible_source_distance
material_description
mineralization
alteration
confidence
source_status
```

Use:

**`source_status = Unknown / Probable nearby / Field inferred`**

rather than treating float as confirmed bedrock mineralization.

---

# I. Verification Sample Package

This is particularly important for linking Phase 6 to Phase 7.

The source defines the verification status as:

* **confirmed**
* **partially confirmed**
* **not confirmed**

I recommend:

**`Phase7_Verification_Status.gpkg`**

Fields:

```text
verification_id
target_id
phase6_obs_id
phase6_xrf_id

expected_feature
field_result

verification_status

sample_taken
sample_id
sample_type

reason
geologist
date
```

This is one of the cleanest ways to document whether Phase 6 anomalies actually converted into laboratory samples.

---

# J. Sample ID control

Phase 7 has a very important requirement: **every sample must have a unique identifier used consistently across field register, bag, photos, laboratory submission and QA/QC documentation.**

Examples in the guide are:

* `BUD-RC-001`
* `BUD-CH-001`
* `BUD-QC-STD-001`
* `BUD-QC-BLK-001`
* `BUD-QC-DUP-001`

I would standardize the full project system slightly further:

```text
BUD-RC-0001
BUD-CH-0001
BUD-FL-0001
BUD-VF-0001

BUD-QC-STD-0001
BUD-QC-BLK-0001
BUD-QC-DUP-0001
```

The exact naming is a recommendation; the source requirement is uniqueness and consistent use.

---

# K. Mandatory sample metadata

The methodology already defines the essential sample register fields:

* Sample ID
* date
* collector
* coordinates
* coordinate system
* sample type
* lithology
* alteration
* mineralization
* structure
* width / strike / dip
* sample mass
* photo ID
* pXRF reading
* drone tile
* remarks.

For integration with your previous phases, I would also include:

```text
prospect_id
phase6_obs_id
phase6_xrf_id
phase5_feature_id
deposit_model
sampling_reason
verification_status
batch_id
lab_status
```

That creates traceability across the full workflow.

---

# L. Sample photo package

Every sample should be photographically documented.

The source requires, at minimum:

* context
* outcrop
* close-up
* sample-bag photo
* channel start/end/interval photographs where applicable.

I recommend:

**`Sample_Photo_Index.gpkg`**

linked to:

```text
Photos/
    BUD-RC-001_context.jpg
    BUD-RC-001_outcrop.jpg
    BUD-RC-001_closeup.jpg
    BUD-RC-001_samplebag.jpg
```

For channels, also record:

```text
BUD-CH-001_channel_overview.jpg
BUD-CH-001_start.jpg
BUD-CH-001_end.jpg
```

---

# M. QA/QC Sampling Package

This is a mandatory Phase 7 deliverable.

The source identifies:

* CRM / standards
* blanks
* field duplicates
* laboratory duplicates
* pulp duplicates
* coarse duplicates.

The guide suggests either:

**1 QA/QC sample per 20 samples**

or

**5–10% total QA/QC samples.**

Recommended structure:

```text
QAQC/
├── QAQC_Insertion_Plan.xlsx
├── CRM_Register.xlsx
├── Blank_Register.xlsx
├── Field_Duplicate_Register.xlsx
├── Lab_Duplicate_Register.xlsx
├── Pulp_Duplicate_Register.xlsx
├── Coarse_Duplicate_Register.xlsx
└── QAQC_Insertion_Log.xlsx
```

---

# N. QA/QC spatial layer

Although QA/QC is normally managed in the sample register, I recommend creating:

**`Phase7_QAQC_Samples.gpkg`**

This allows geologists to see:

* where duplicates originate
* where high-grade samples precede blanks
* whether QA/QC distribution is representative.

Useful fields:

```text
qaqc_id
qaqc_type
original_sample_id
insertion_position
batch_id
expected_value
accepted_range
status
```

---

# O. Chain-of-Custody Package

This should be treated as a **formal deliverable**, not an administrative side note.

The document defines chain of custody as the official record of who controlled the sample from collection through laboratory receipt.

It should include:

```text
batch_id
sample_id_range
sample_count

collector
packed_by
checked_by
delivered_by
received_by

handover_date_time
seal_number
signature
```

Recommended files:

**`Phase7_Chain_of_Custody_Register.xlsx`**

and signed:

**`Batch_001_Chain_of_Custody.pdf`**

---

# P. Laboratory Submission Package

Formal laboratory submission should contain:

* Sample ID
* Sample type
* Batch ID
* requested method
* elements
* preparation method
* QA/QC type
* remarks.

The guide proposes examples such as:

| Mineralization   | Suggested analytical package       |
| ---------------- | ---------------------------------- |
| Au–Ag epithermal | Fire assay Au + multi-element ICP  |
| Cu–Au porphyry   | Cu, Mo, Au, Ag + multi-element ICP |
| Pb–Zn–Ag vein    | Pb, Zn, Ag, Cu + ICP               |
| Skarn            | Cu, Fe, Zn, Au, Ag, W, Mo + ICP    |
| Polymetallic     | Multi-element ICP                  |



These are methodology recommendations; final analytical selection should be tied to the deposit model and laboratory capability.

---

# Q. Assay Import Template

This is one of the smartest outputs in the Phase 7 methodology.

Create the assay database structure **before** laboratory results arrive.

Recommended columns:

```text
sample_id
batch_id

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
Sn_ppm

analysis_method
detection_limit
overlimit_method

qaqc_type
qaqc_status

lab_certificate
lab_received_date
result_import_date

validation_status
```

The document specifically requires an Assay Import Template for later QGIS/database integration.

---

# R. Sample relationship model

I would structure the relational geology database like this:

```text
PROSPECT
   ↓
FIELD OBSERVATION
   ↓
SAMPLING TARGET
   ↓
SAMPLE
   ├── PHOTO
   ├── pXRF
   ├── STRUCTURE
   ├── QAQC
   ├── BATCH
   └── LAB ASSAY
```

This gives you a completely traceable chain:

> **Why was this sample collected? → where was it collected? → what geology was observed? → what did pXRF show? → which batch was it sent in? → what did the laboratory return?**

That will become extremely valuable in the assay/results phase.

---

# S. Should Phase 7 include 3D QGIS?

**Yes, but specifically for sampling context and channel visualization.**

This is not a new 3D modelling phase.

Use the existing Phase 5 UAV terrain/outcrop data and display:

* drone DTM/mesh
* orthophoto
* outcrop
* faults
* veins
* Phase 6 structural measurements
* rock-chip sample points
* channel lines
* channel intervals
* sample photos

For example, an outcrop scene could show:

```text
3D_OUTCROP_01

Fault plane
      │
      │
Quartz vein
 ═══════════════
 CH-01 ─────────
        CH001
        CH002
        CH003

RC-014 ●
RC-015 ●
```

This makes it possible to understand exactly how a channel relates to structural geometry.

---

# T. One additional deliverable I would require: Sampling Verification Map

**`XV023222_Buduunkhad_Phase7_Sampling_Verification_Map.pdf`**

Show:

* Phase 4 prospect
* Phase 5 drone structures
* Phase 6 observations/pXRF
* Phase 7 sample locations
* rock chip vs channel vs float
* confirmed / partly confirmed / rejected locations
* major geology
* access

This provides a simple management/geologist overview of **what was actually tested**.

---

# U. Target-by-target sampling summary

For every A/B prospect, provide a brief table:

| Target | Phase 6 result |     Sampling | Key geology       | QA/QC    | Lab package       |
| ------ | -------------- | -----------: | ----------------- | -------- | ----------------- |
| PR-01  | Confirmed      | 18 RC + 6 CH | Stockwork/contact | Complete | Au + ICP          |
| PR-02  | Partial        |         8 RC | Pb-Zn vein        | Complete | Multi-element ICP |
| PR-03  | Not confirmed  |            0 | No mineralization | N/A      | None              |

This will make the later assay interpretation much easier.

---

# V. Recommended Phase 7 geology handover structure

```text
PHASE_07_GEOLOGIST_DELIVERABLES/
│
├── 01_QGIS_QFIELD_MASTER/
│   ├── Phase7_Verification_Sampling_Master.qgz
│   └── Styles_QML/
│
├── 02_SAMPLE_PLANNING/
│   ├── Sampling_Targets.gpkg
│   ├── Sampling_Plan.pdf
│   └── Sampling_Route_Map.pdf
│
├── 03_ROCK_CHIP/
│   ├── RockChip_Samples.gpkg
│   └── RockChip_Register.xlsx
│
├── 04_CHANNEL/
│   ├── Channel_Lines.gpkg
│   ├── Channel_Samples.gpkg
│   └── Channel_Intervals.xlsx
│
├── 05_FLOAT/
│   ├── Float_Samples.gpkg
│   └── Float_Register.xlsx
│
├── 06_VERIFICATION/
│   ├── Verification_Samples.gpkg
│   └── Verification_Status.gpkg
│
├── 07_SAMPLE_PHOTOS/
│   ├── Sample_Photo_Index.gpkg
│   ├── Photo_Register.xlsx
│   └── Photos/
│
├── 08_QAQC/
│   ├── QAQC_Plan.xlsx
│   ├── CRM/
│   ├── Blank/
│   ├── Field_Duplicate/
│   └── QAQC_Insertion_Log.xlsx
│
├── 09_CHAIN_OF_CUSTODY/
│   ├── Chain_of_Custody_Register.xlsx
│   └── Signed_Forms/
│
├── 10_LAB_SUBMISSION/
│   ├── Lab_Submission.xlsx
│   ├── Sample_Batch_Register.xlsx
│   └── Lab_Receipt/
│
├── 11_ASSAY_IMPORT_PREPARATION/
│   └── Assay_Import_Template.xlsx
│
├── 12_3D_SAMPLING_CONTEXT/
│   └── QGIS_3D_Channel_Outcrop_Context/
│
├── 13_MAPS/
│   ├── Sampling_Target_Map.pdf
│   ├── Sample_Location_Map.pdf
│   └── Sampling_Verification_Map.pdf
│
└── 14_PHASE8_HANDOVER/
```

# Recommended Phase 7 deliverable statement

> **“Phase 7 shall deliver a fully traceable geological verification-sampling package comprising planned and completed rock-chip, channel, float and verification samples; associated geological descriptions, structural measurements, photographs and Phase 6 references; QA/QC standards, blanks and duplicates; controlled sample IDs and chain-of-custody records; laboratory submission instructions; and a preconfigured assay-import database integrated with the project QGIS environment.”**

The most important difference from Phase 6 is:

**Phase 6:** “Does field geology and pXRF support the target?”
**Phase 7:** “Can we collect representative, traceable, QA/QC-controlled samples that the laboratory can use to confirm or reject that geological target?”

And the Phase 7 decision gate is essentially complete only when the planned targets are sampled, every sample has unique ID/coordinates/photos/geological description, QA/QC has been inserted, custody records are complete, samples have been submitted to the laboratory and the assay-import template is ready.
