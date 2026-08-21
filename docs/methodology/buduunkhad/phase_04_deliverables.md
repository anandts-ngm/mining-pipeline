For **Phase 4 — Preliminary Prospect Delineation and Ranking**, the deliverables should shift from “geological synthesis” to **decision-ready prospect packages**. This phase takes the Phase 1–3 geology, geochemistry, structures, occurrences, remote sensing, terrain, deposit models and access information, then converts those into **prospect polygons, evidence scores, A/B/C/D priorities and Go/Hold/No-Go decisions**.

The source defines the objective very clearly: delineate potential prospect polygons, link evidence to each prospect, score them out of 100, classify them A/B/C/D, recommend the next exploration action and provide a Go/No-Go basis.

# A. Expected outputs from Phase 4

| #  | Expected output                             | Format             | Main use                      |
| -- | ------------------------------------------- | ------------------ | ----------------------------- |
| 1  | **Preliminary Prospect Ranking Map**        | PDF                | Management/geologist overview |
| 2  | **Prospect Polygon Database**               | GPKG               | Spatial prospect boundaries   |
| 3  | **Prospect Ranking Table**                  | XLSX               | Detailed 100-point scoring    |
| 4  | **Go / No-Go Desktop Decision Matrix**      | XLSX               | Management decision           |
| 5  | Evidence Overlay QGIS Project               | QGZ                | Geological review             |
| 6  | Evidence-overlap / prospect candidate layer | GPKG               | Candidate delineation         |
| 7  | A/B/C/D priority prospect layer             | GPKG               | Field prioritization          |
| 8  | Prospect confidence register                | XLSX/GPKG          | Confidence tracking           |
| 9  | Prospect data-gap register                  | XLSX               | Missing evidence              |
| 10 | Next-action register                        | XLSX/GPKG          | Drone/recon/sampling planning |
| 11 | Deposit-model assignment per prospect       | GPKG/XLSX          | Geological model control      |
| 12 | Access & safety assessment                  | GPKG/XLSX          | Field feasibility             |
| 13 | Field Priority Map                          | PDF                | Phase 5 planning              |
| 14 | Prospect evidence sheets                    | PDF/DOCX           | Geologist review              |
| 15 | Phase 5 handover package                    | QGIS/GPKG/XLSX/PDF | Drone/recon field work        |

The four formal outputs explicitly listed in the source are the **Preliminary Prospect Ranking Map, Prospect Polygons GeoPackage, Prospect Ranking Table and Go/No-Go Desktop Decision Matrix**.

---

# B. Main geologist deliverable: Phase 4 Prospect Ranking QGIS Project

I would make this mandatory:

**`XV023222_Buduunkhad_Phase4_Prospect_Ranking_Master.qgz`**

Suggested layer groups:

```text
00_PROJECT_CONTROL
    License Boundary

01_GEOLOGY
    Lithology
    Contacts
    Intrusives
    Alteration

02_STRUCTURE
    Faults
    Shears
    Lineaments
    Structural intersections

03_MINERAL_OCCURRENCES
    Historical occurrences
    Mineralized points

04_GEOCHEMISTRY
    Stream sediment
    Soil
    Rock
    Heavy mineral anomalies

05_REMOTE_SENSING
    ASTER alteration
    Sentinel geology
    KOMPSAT lineaments/outcrops

06_TERRAIN
    DEM
    Hillshade
    Slope
    Drainage

07_DEPOSIT_MODELS
    Phase 3 model evidence

08_ACCESS_SAFETY

09_PROSPECT_CANDIDATES

10_FINAL_PROSPECTS
    A Priority
    B Priority
    C Priority
    D Priority

11_DATA_GAPS

12_NEXT_ACTION

13_PHASE5_HANDOVER
```

The document already requires an Evidence Overlay QGIS environment containing geology, occurrence, geochemistry, stream/heavy-mineral results, ASTER/Sentinel, KOMPSAT, terrain, CMCS and the license boundary.

---

# C. Prospect Polygon GeoPackage — core geology database

This is arguably the most important Phase 4 spatial deliverable.

Formal output:

**`XV-023222_Buduunkhad_Prospect_Polygons.gpkg`**

Each polygon should carry, at minimum:

* `Prospect_ID`
* `Prospect_Name`
* `Area_ha`
* `License_No`
* `Dominant_Model`
* `Model_Confidence`
* `Geo_Evidence`
* `Geochem_Evidence`
* `Occurrence_Evidence`
* `RS_Evidence`
* `Terrain_Evidence`
* `Access_Score`
* `Safety_Risk`
* `Data_Gap`
* `Next_Action`
* `Total_Score`
* `Class`
* `Reviewer`
* `Decision`

These attributes are already defined in the methodology.

I would additionally recommend adding:

```text
structural_score
deposit_model_score
confidence_score
validation_priority
evidence_count
evidence_summary
phase5_required
drone_priority
field_priority
decision_reason
version
```

Those additions are recommendations to make the database easier to use downstream.

---

# D. Prospect delineation standard

The prospect boundary itself should have geological meaning.

According to the source, it should be based on combinations such as:

* fault/shear trends
* lithological contacts
* alteration
* geochemical anomaly envelopes
* occurrence clusters
* drainage catchments
* remote-sensing lineaments
* terrain expression
* outcrop distribution.

So the geologists should **not** draw broad arbitrary rectangles around “interesting areas.”

Each polygon should answer:

> Why does this prospect begin here and end there?

---

# E. 100-point Prospect Scoring Matrix

This is the central decision tool.

The source defines:

| Evidence group                 | Max score |
| ------------------------------ | --------: |
| Geological setting             |        20 |
| Mineral occurrence evidence    |        15 |
| Geochemical evidence           |        20 |
| Remote sensing evidence        |        15 |
| Structural / lineament control |        10 |
| Deposit model fit              |        10 |
| Access / field practicality    |         5 |
| Confidence / data completeness |         5 |
| **Total**                      |   **100** |



For geology, I would ensure that the spreadsheet is not merely numerical. Each score should have:

**Score → Evidence → Source → Confidence → Reviewer.**

For example:

```text
Prospect: PR-01

Geology: 18/20
Reason:
Favorable intrusive contact + mapped fault + alteration zone

Geochemistry: 17/20
Reason:
Coherent Au-As-Cu anomaly

Structure: 9/10
Reason:
Fault intersection / corridor

Remote sensing: 12/15
Reason:
ASTER alteration + KOMPSAT lineament

Deposit model: 9/10
Reason:
Strong Cu-Au-Mo intrusion-related fit
```

This follows the document’s central principle that a prospect score must be **traceable to evidence**, not subjective appearance.

---

# F. Prospect classification

The formal Phase 4 classes are:

| Class | Score | Meaning                | Next step                  |
| ----- | ----: | ---------------------- | -------------------------- |
| **A** |   ≥75 | High-priority prospect | Drone + recon + sampling   |
| **B** | 55–74 | Moderate-high          | Recon + selective sampling |
| **C** | 35–54 | Significant data gaps  | Additional evidence        |
| **D** |   <35 | Low priority           | No-Go / archive            |



I would display these as four separate QGIS layers or rule-based styles:

```text
A_PRIORITY
B_PRIORITY
C_DATA_GAP
D_LOW_PRIORITY
```

---

# G. Geologist Prospect Evidence Sheet

This is one deliverable I strongly recommend adding.

Each **A and B prospect** should have a 1–2 page geologist summary.

Example:

## PR-01 — Prospect Summary

**Priority:** A
**Score:** 82/100
**Confidence:** High
**Dominant model:** Intrusion-related Cu-Au-Mo

**Geological evidence**

* intrusive contact
* fault intersection
* favorable host lithology

**Geochemistry**

* Au-Cu-As-Mo anomaly

**Occurrences**

* historical Cu/Au occurrence 500 m away

**Remote sensing**

* ASTER alteration support
* Sentinel lithological contrast
* KOMPSAT lineament

**Terrain**

* exposed ridge
* good outcrop visibility

**Data gaps**

* alteration unverified
* no modern rock-chip assay

**Recommended next action**

* Phase 5 drone survey
* reconnaissance mapping
* rock-chip sampling
* structural traverse

This would make Phase 4 far more practical for the exploration geologist.

---

# H. Prospect evidence GeoPackage

I would also recommend creating a separate relational layer:

**`Phase4_Prospect_Evidence.gpkg`**

with fields:

```text
evidence_id
prospect_id
evidence_type
evidence_description
source_layer
source_file
source_phase
confidence
distance_to_prospect
within_prospect
score_contribution
validation_status
reviewer
note
```

This makes the score auditable.

---

# I. Data Gap & Validation Priority Package

Every prospect must have:

### Confidence

* High
* Medium
* Low

### Data gaps

Examples already listed in the source include:

* insufficient geochemical sample density
* no field observations
* alteration not validated
* old occurrence information
* incomplete deposit-model evidence
* uncertain access
* unresolved terrain risk.

Then define the next action:

* drone survey
* reconnaissance mapping
* rock-chip sampling
* stream-sediment infill
* soil sampling
* alteration ground truthing
* structural traverse
* access inspection
* no action.

This is especially valuable because it tells the Phase 5 team **what question the fieldwork needs to answer**.

---

# J. Phase 5 field task package

For every A prospect, the Phase 4 handover should specify:

### Drone task

* survey polygon
* priority
* desired sensor
* structural target
* outcrop target
* alteration target

### Geological mapping task

* traverse route
* structures to check
* contacts to check
* alteration to verify
* outcrops to visit

### Sampling task

* sample target
* expected lithology
* expected alteration
* commodity/model
* desired sampling method

### Structural task

* fault intersection
* shear orientation
* vein orientation
* bedding/foliation
* contact geometry

The source already says A prospects should proceed to drone survey, recon mapping, rock-chip sampling, structural mapping, ground truthing and detailed field photography.

---

# K. Field Priority Map

Formal or recommended output:

**`XV023222_Buduunkhad_Phase4_Field_Priority_Map.pdf`**

It should show:

* A prospects
* B prospects
* C prospects
* license
* roads/tracks
* terrain constraints
* major structures
* mineral occurrences
* key anomalies
* proposed access
* proposed drone blocks
* proposed field traverses

This becomes the practical bridge into Phase 5.

---

# L. Go / No-Go Decision Matrix

The source requires:

**`XV-023222_Buduunkhad_Go_NoGo_Desktop_Decision_Matrix.xlsx`**

with fields such as:

| Prospect | Score | Class | Confidence | Evidence           | Gap         | Next action   | Decision |
| -------- | ----: | ----- | ---------- | ------------------ | ----------- | ------------- | -------- |
| PR-01    |    82 | A     | High       | Geo + geochem + RS | Minor       | Drone + recon | Go       |
| PR-02    |    63 | B     | Medium     | Geo + structure    | Geochem gap | Recon         | Go       |
| PR-03    |    44 | C     | Low        | RS only            | Field gap   | Infill        | Hold     |
| PR-04    |    28 | D     | Low        | Weak               | Major       | None          | No-Go    |

This example is already provided in the methodology.

---

# M. Should Phase 4 include 3D QGIS?

**Yes, and here it becomes more useful than in Phases 1–3.**

I would add:

## `Phase4_Prospect_3D_Review`

For each **A/B prospect**, use QGIS 3D with:

* DEM terrain
* prospect polygon
* geological units
* faults/shears
* contact lines
* remote-sensing evidence
* mineral occurrences
* geochemical points
* drainage
* access route

This can help answer:

* Is the target structurally controlled by a ridge/valley?
* Does the prospect sit along an intrusive margin?
* Does a fault intersection occur at a favorable elevation?
* Is a geochemical anomaly upstream/downstream?
* Is there enough exposed terrain for Phase 5 drone work?
* Is terrain suitable for field access?

### But:

Phase 4 3D should remain **target-planning 3D**.

The detailed:

* 3D outcrop meshes
* fitted geological planes
* strike/dip extraction
* joint/vein sets

still belong to Phase 5.

---

# N. Recommended Phase 4 geologist handover

```text
PHASE_04_GEOLOGIST_DELIVERABLES/
│
├── 01_QGIS_MASTER/
│   ├── Phase4_Prospect_Ranking_Master.qgz
│   └── Styles_QML/
│
├── 02_EVIDENCE_OVERLAY/
│   └── Evidence_Overlay.gpkg
│
├── 03_PROSPECT_POLYGONS/
│   └── Prospect_Polygons.gpkg
│
├── 04_PROSPECT_EVIDENCE/
│   └── Prospect_Evidence.gpkg
│
├── 05_SCORING/
│   ├── Prospect_Ranking_Table.xlsx
│   └── Scoring_QAQC.xlsx
│
├── 06_DEPOSIT_MODELS/
│   └── Prospect_Deposit_Model_Assignment.xlsx
│
├── 07_PRIORITY/
│   ├── A_Priority.gpkg
│   ├── B_Priority.gpkg
│   ├── C_DataGap.gpkg
│   └── D_LowPriority.gpkg
│
├── 08_PROSPECT_SUMMARIES/
│   ├── PR01_Prospect_Summary.pdf
│   ├── PR02_Prospect_Summary.pdf
│   └── ...
│
├── 09_DATA_GAP_VALIDATION/
│   ├── Data_Gap_Register.xlsx
│   └── Validation_Priority.gpkg
│
├── 10_3D_PROSPECT_REVIEW/
│   └── A_B_Prospect_3D_Context/
│
├── 11_MAPS/
│   ├── Preliminary_Prospect_Ranking_Map.pdf
│   ├── Field_Priority_Map.pdf
│   └── Go_NoGo_Map.pdf
│
├── 12_DECISION/
│   └── Go_NoGo_Desktop_Decision_Matrix.xlsx
│
└── 13_PHASE5_HANDOVER/
    ├── Drone_Survey_Priority.gpkg
    ├── Recon_Traversal_Plan.gpkg
    ├── Sampling_Targets.gpkg
    └── Field_Task_Register.xlsx
```

# Recommended Phase 4 deliverable statement

> **“Phase 4 shall deliver an evidence-based preliminary prospect ranking package integrating geology, structure, mineral occurrences, geochemistry, remote sensing, terrain, deposit-model compatibility, accessibility and data confidence into spatial prospect polygons scored on a standardized 100-point matrix and classified A/B/C/D, together with explicit evidence, data gaps, validation priorities, Go/Hold/No-Go decisions and Phase 5 drone/reconnaissance/sampling instructions.”**

## In one sentence

**Phase 3 asks “what geological models are possible?”; Phase 4 asks “where exactly should we spend field/drone resources first?”**

And the source’s final decision gate confirms this: **A/B prospects proceed to drone and reconnaissance work, while C/D prospects are retained for data-gap work or downgraded/no-go.**
