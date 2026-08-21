For **Phase 11 — Follow-up Trench, Geophysics and Scout Drill Planning**, the deliverables should now become **execution-ready work packages**, not just interpretation products.

This phase takes the Phase 10 **final A/B targets** and converts them into practical plans for **trenching, IP/resistivity, magnetic surveys, infill soil, scout-drill collars, HSE/environment, permits, budget and schedule**. The final decision is whether each target is ready to proceed to scout drilling.

# A. Expected outputs from Phase 11

| #  | Expected output                             | Format             | Main purpose                           |
| -- | ------------------------------------------- | ------------------ | -------------------------------------- |
| 1  | **Follow-up Work Plan**                     | PDF                | Overall execution plan                 |
| 2  | **Proposed Trench Locations**               | GPKG               | Trench geometry and priorities         |
| 3  | Trench register                             | XLSX/GPKG          | Length, azimuth, rationale, HSE        |
| 4  | **Proposed IP/Resistivity Lines**           | GPKG               | Geophysical survey design              |
| 5  | **Proposed Magnetic Survey Lines/Blocks**   | GPKG               | Magnetic survey planning               |
| 6  | Geophysics planning register                | XLSX               | Line spacing, depth, method, rationale |
| 7  | **Infill Soil Sampling Grid**               | GPKG               | Close open-ended anomalies             |
| 8  | Infill sample-point register                | XLSX/GPKG          | Planned field sampling                 |
| 9  | **Scout Drilling Proposal**                 | DOCX/PDF           | Technical drilling justification       |
| 10 | **Drill Collar Table**                      | XLSX               | Collar, azimuth, dip, depth            |
| 11 | Preliminary drill collar points             | GPKG               | Spatial drill design                   |
| 12 | Drill traces                                | GPKG / 3D          | Planned hole trajectories              |
| 13 | **Drill Section Maps**                      | PDF                | Target geometry and planned intercept  |
| 14 | Target-by-target drill rationale            | DOCX/XLSX          | Why each hole exists                   |
| 15 | **HSE / Access / Rehabilitation Checklist** | XLSX               | Execution risk control                 |
| 16 | Environmental constraints map               | GPKG/PDF           | Avoid sensitive/restricted ground      |
| 17 | Access-road / drill-pad planning            | GPKG               | Logistics                              |
| 18 | **Budget / Permit / Schedule**              | XLSX               | Cost and readiness                     |
| 19 | Phase 11 QA/QC log                          | XLSX               | Technical review                       |
| 20 | Field Verification Map                      | PDF                | Ground readiness                       |
| 21 | Scout-drilling readiness matrix             | XLSX               | Go / conditional / hold                |
| 22 | Final drilling decision package             | QGIS/GPKG/PDF/XLSX | Management approval                    |

The formal expected outputs in the source are the Follow-up Work Plan, Proposed Trench Locations, Proposed IP/Magnetic Lines, Scout Drilling Proposal and Drill Collar Table.

The guide also recommends the Phase 11 QA/QC Log, HSE/Access/Rehabilitation Checklist, Budget-Permit-Schedule workbook, Drill Section Map and Field Verification Map.

---

# B. Main geologist deliverable: Phase 11 Execution Planning QGIS Project

I would make the authoritative planning project:

**`XV023222_Buduunkhad_Phase11_FollowUp_Execution_Planning.qgz`**

Recommended groups:

```text
00_PROJECT_CONTROL
    License Boundary
    Permit Boundaries
    Restricted Areas

01_FINAL_TARGETS
    A Targets
    B Targets

02_GEOLOGY
    Lithology
    Contacts
    Intrusives
    Alteration

03_STRUCTURE
    Faults
    Shears
    Veins
    Lineaments
    Structural Measurements

04_GEOCHEMISTRY_ASSAY
    Soil Anomalies
    Rock Assays
    Channel Assays
    pXRF
    Stream Sediment

05_DRONE_LIDAR
    Orthophoto
    DTM
    Slope
    3D Outcrops

06_TRENCH_PLANNING
    Proposed Trenches
    Channel Sampling

07_IP_RESISTIVITY
    Proposed Lines
    Survey Blocks

08_MAGNETICS
    Proposed Lines
    Survey Blocks
    Base Stations

09_INFILL_SOIL

10_SCOUT_DRILLING
    Drill Collars
    Drill Traces
    Section Lines
    Target Intercepts

11_ACCESS_HSE
    Roads
    Pads
    Water
    Hazard Areas

12_ENVIRONMENT_REHABILITATION

13_BUDGET_PERMIT_SCHEDULE

14_FINAL_EXECUTION_PRIORITY
```

The source explicitly requires target, geology, structure, alteration, geochemistry, mineralized points, DEM/slope/hillshade, satellite, access, drainage and restricted-risk layers to be integrated in QGIS.

---

# C. Proposed Trench Package

This should be one of the most important Phase 11 geologist deliverables.

Formal output:

**`XV-023222_Buduunkhad_Proposed_Trench_Locations.gpkg`**

The source states trenches should be planned where:

* surface mineralization is present
* assay/XRF anomaly exists
* access is possible
* slope is acceptable
* structure/contact/vein can be crossed
* target geometry needs clarification
* trenching is physically feasible
* environmental risk is acceptable.

Recommended attributes:

```text
trench_id
target_id

start_easting
start_northing
end_easting
end_northing

length_m
azimuth

target_type
reason_for_trench

expected_geology
expected_mineralization
target_structure

access_condition
slope_class
hse_risk
environment_risk

rehabilitation_method

priority
approval_status
reviewer
decision
```

These closely follow the source-required trench attributes.

---

# D. Trench orientation rule

This should be a formal acceptance criterion:

> **A trench should generally cross the interpreted mineralized/structural trend, not run parallel to it.**

The source explicitly requires the trench to cut across the target trend and to record the start/end coordinates.

This is important because a poorly oriented trench can produce a misleading apparent width.

---

# E. Trench execution sheet

For every proposed trench I would create a one-page geology planning sheet:

### TR-01

**Target:** T-A1
**Purpose:** Test NE fault-controlled Cu-Au anomaly
**Length:** 120 m
**Azimuth:** 135°
**Target geology:** intrusive/contact zone
**Expected mineralization:** quartz-sulfide stockwork
**Evidence:**

* soil Cu-Mo anomaly
* rock assay
* field malachite
* structural intersection

**Sampling plan**

* continuous geological logging
* channel samples
* structure measurements

**HSE**

* moderate slope
* vehicle access
* no stream crossing

**Rehabilitation**

* topsoil stripped separately
* trench backfilled after logging/sampling

This is a recommended packaging improvement rather than a specifically named source file.

---

# F. IP / Resistivity Planning Package

Formal spatial deliverable:

**`Proposed_IP_Resistivity_Lines.gpkg`**

IP is recommended where the target may contain sulfides, requires chargeability testing, has geological/structural control, is partly covered, or requires subsurface definition before drilling.

Recommended attributes:

```text
line_id
target_id
start_x
start_y
end_x
end_y

length_m
azimuth
line_spacing_m

array_type
planned_depth_of_investigation

target_structure
expected_sulfide_target
reason_for_ip

access
hse_risk
priority

reviewer
decision
```

The source requires essentially these fields.

---

# G. Geophysics line orientation

As with trenching, the geophysical lines need geological justification.

The source states IP lines should generally **cross the target trend**, with one to three lines potentially planned for a target depending on target size, access and budget.

I would therefore add:

```text
target_trend_azimuth
survey_line_azimuth
crossing_angle
orientation_justification
```

A poorly oriented line should fail QA/QC review.

---

# H. Magnetic Survey Package

Recommended outputs:

**`Proposed_Magnetic_Survey_Blocks.gpkg`**

**`Proposed_Magnetic_Lines.gpkg`**

The source identifies magnetic surveying for:

* intrusive-body definition
* mafic units
* contact zones
* faults/structures
* skarn/magnetite-bearing alteration
* mafic-ultramafic targets
* reducing geological uncertainty.

Recommended fields:

```text
survey_block_id
target_id
line_id

line_spacing
reading_interval

expected_geological_target
base_station_location

access_condition
hse_risk
priority

reviewer
decision
```

This directly reflects the source table.

---

# I. Infill Soil Package

This should remain available where Phase 9 anomalies are still unresolved.

The source says infill soil is warranted where:

* anomaly is open-ended
* boundaries are unclear
* existing spacing is too wide
* transported cover may affect interpretation
* confidence is low
* trench/drill planning needs better anomaly definition.

Recommended:

**`Phase11_Infill_Soil_Points.gpkg`**

Fields:

```text
sample_id
target_id
grid_line
spacing

reason_for_infill
expected_anomaly
open_direction

access
field_status

qaqc_type
reviewer
```

---

# J. Scout Drill Collar Package — core Phase 11 product

This becomes the major transition from geological targeting into drilling planning.

Formal output:

**`XV-023222_Buduunkhad_Drill_Collar_Table.xlsx`**

and I would additionally require:

**`Proposed_Scout_Drill_Collars.gpkg`**

The source states that scout drilling should not be approved until all minimum conditions are satisfied:

* surface mineralization confirmed
* assay/XRF support
* structure confirmed
* favorable geology/contact
* target geometry sufficiently understood
* access possible
* drill pad feasible
* HSE acceptable
* trench/geophysics completed or planned where needed
* permit/budget/schedule feasible.

---

# K. Drill Collar Table

The source requires:

```text
drill_hole_id
target_id
easting
northing
RL

azimuth
dip
planned_depth

target_type
target_rationale
expected_geology
expected_mineralization

section_line

access_condition
drill_pad_condition
water_source
hse_risk

permit_status
rehabilitation_plan
estimated_cost

priority
reviewer
decision
```



I would preserve these as the minimum fields.

---

# L. Drill trajectory GeoPackage

In addition to collar points, I strongly recommend:

**`Proposed_Drill_Traces.gpkg`**

so geologists can see the actual 3D trajectory rather than only collar coordinates.

Fields:

```text
hole_id
target_id
collar_e
collar_n
collar_rl
azimuth
dip
planned_depth

end_e
end_n
end_rl

target_intercept_from_m
target_intercept_to_m

target_structure
target_lithology

confidence
```

This is a recommended geologist-facing enhancement.

---

# M. Drill Section Maps — should be mandatory

The file explicitly says each scout hole should have a section showing:

* geology
* structure
* mineralization
* trench
* geophysics anomaly
* target intercept estimate
* planned drill trace
* uncertainty.

So I would deliver:

```text
Drill_Sections/
    T-A1_SC-01_Section.pdf
    T-A1_SC-02_Section.pdf
    T-A2_SC-03_Section.pdf
```

These are far more useful to a drilling geologist than a collar spreadsheet alone.

---

# N. 3D QGIS is now a core deliverable

For Phase 11, **3D QGIS should no longer be optional**.

This is where 3D becomes an operational planning tool.

Recommended project scenes:

### `TARGET_A1_DRILL_DESIGN_3D`

### `TARGET_A2_DRILL_DESIGN_3D`

Display:

* DTM
* drone orthophoto
* LiDAR point cloud
* geology
* faults/shears
* veins
* structural measurements
* soil anomaly
* rock/channel assays
* trench lines
* IP lines / anomaly volumes when available
* magnetic interpretation
* drill collars
* drill traces
* target intercept volume/zone

The goal is to answer:

> **Does the proposed drill trajectory actually intersect the intended geological target at the correct angle and depth?**

---

# O. Important limitation on 3D target volumes

A Phase 11 3D model may show a **conceptual target volume**, but that should not be presented as a known orebody.

Use explicit classes such as:

```text
Interpreted_Target_Envelope
Conceptual_Target_Volume
High_Uncertainty_Target_Extent
```

Avoid calling it:

`Orebody`

unless drilling has actually demonstrated that geometry.

---

# P. Drill design rationale sheet

For each planned hole I recommend one concise sheet.

Example:

### SC-01

**Target:** T-A1
**Priority:** 1
**Collar:** E / N / RL
**Azimuth:** 135°
**Dip:** -60°
**Planned depth:** 180 m

**Target**

* NE fault/contact intersection
* Cu-Mo soil anomaly
* chargeability anomaly
* mineralized trench

**Expected geology**

* altered intrusive
* contact breccia
* quartz-sulfide veinlets

**Expected intercept**

* 80–125 m downhole

**Why this azimuth**

* crosses interpreted structure close to perpendicular

**Pre-drill requirements**

* IP completed
* access pad checked
* permit approved

This is a recommended packaging improvement.

---

# Q. HSE / Access / Environment package

This should be treated as a genuine technical deliverable.

The source requires checking:

### Access

* vehicle access
* new-road requirement
* steep slopes
* rivers/marsh/cliffs
* weather/season
* equipment access

### HSE

* slopes
* cliffs
* water
* settlements/herders
* old workings
* communications
* emergency access
* first aid

### Environment

* vegetation
* watercourses
* cultural heritage
* protected areas
* pasture
* soil disturbance
* rehabilitation.

Recommended spatial outputs:

```text
Access_Routes.gpkg
Drill_Pads.gpkg
HSE_Hazards.gpkg
Environmental_Constraints.gpkg
Rehabilitation_Zones.gpkg
```

---

# R. Rehabilitation Plan

The source explicitly requires planning for:

* trench backfilling
* topsoil management
* drill-pad cleanup
* minimizing new access
* waste removal
* before/after photo documentation.

I would require rehabilitation attributes directly in trench and drill-pad layers, not only in a separate report.

---

# S. Budget / Permit / Schedule Package

Formal recommended output:

**`XV023222_Buduunkhad_Budget_Permit_Schedule.xlsx`**

It should cover:

* trench excavation
* channel sampling
* IP/resistivity
* magnetics
* infill soil
* scout drilling
* assays
* camp
* vehicles/fuel
* HSE
* rehabilitation
* permits
* contingency.

For each work item I would add:

```text
target_id
work_type
quantity
unit
unit_cost
estimated_cost
contingency
permit_status
planned_start
planned_finish
dependency
approval_status
```

---

# T. Execution sequence

The source gives a logical implementation sequence:

**Office review → field verification → trench/geophysics/infill approval → permits/HSE → trench → geophysics → assays/data processing → final scout-drill decision → pad preparation → drilling.**

I would preserve this as the formal dependency logic in the schedule.

This matters because a drill collar should not move to “approved for execution” merely because it exists in QGIS.

---

# U. Scout Drilling Readiness Matrix

One additional deliverable I strongly recommend is:

**`Phase11_Scout_Drill_Readiness.xlsx`**

| Criterion              | T-A1     | T-A2     |
| ---------------------- | -------- | -------- |
| Surface mineralization | Pass     | Pass     |
| Lab assay support      | Pass     | Pass     |
| Geological control     | Pass     | Pass     |
| Structure defined      | Pass     | Warning  |
| Target geometry        | Pass     | Warning  |
| Trench complete        | Pass     | Pending  |
| IP/geophysics          | Pass     | Pending  |
| Access                 | Pass     | Pass     |
| HSE                    | Pass     | Pass     |
| Permit                 | Approved | Pending  |
| Budget                 | Approved | Approved |
| **Drill readiness**    | **GO**   | **HOLD** |

This mirrors the source decision gate very closely.

---

# V. Final drilling decision classes

I would use four operational statuses:

### **DRILL READY**

All minimum criteria met.

### **CONDITIONAL DRILL**

Geology strong, but one prerequisite such as geophysics/trench/permit remains.

### **HOLD**

Target remains valid, but geometry/evidence is insufficient.

### **DO NOT DRILL**

Current evidence does not justify drilling.

This is a recommendation; the source's hard rule is that scout drilling proceeds only when all stated minimum conditions are fulfilled.

---

# W. Recommended Phase 11 geologist handover structure

```text
PHASE_11_GEOLOGIST_DELIVERABLES/
│
├── 01_QGIS_MASTER/
│   ├── Phase11_FollowUp_Execution_Planning.qgz
│   └── Styles_QML/
│
├── 02_FINAL_TARGET_INPUT/
│   ├── A_Targets.gpkg
│   └── B_Targets.gpkg
│
├── 03_TRENCH_PLANNING/
│   ├── Proposed_Trenches.gpkg
│   ├── Trench_Register.xlsx
│   └── Trench_Planning_Sheets/
│
├── 04_IP_RESISTIVITY/
│   ├── Proposed_IP_Lines.gpkg
│   ├── IP_Planning_Register.xlsx
│   └── IP_Line_Maps/
│
├── 05_MAGNETICS/
│   ├── Magnetic_Survey_Blocks.gpkg
│   ├── Magnetic_Lines.gpkg
│   └── Magnetic_Planning_Register.xlsx
│
├── 06_INFILL_SOIL/
│   ├── Infill_Grid.gpkg
│   └── Infill_Sample_Points.gpkg
│
├── 07_SCOUT_DRILLING/
│   ├── Proposed_Drill_Collars.gpkg
│   ├── Proposed_Drill_Traces.gpkg
│   ├── Drill_Collar_Table.xlsx
│   └── Drill_Rationale_Sheets/
│
├── 08_DRILL_SECTIONS/
│   ├── SC01_Section.pdf
│   ├── SC02_Section.pdf
│   └── ...
│
├── 09_3D_DRILL_DESIGN/
│   ├── TARGET_A1_3D/
│   ├── TARGET_A2_3D/
│   └── Target_Envelopes.gpkg
│
├── 10_ACCESS_HSE/
│   ├── Access_Routes.gpkg
│   ├── Drill_Pads.gpkg
│   ├── HSE_Hazards.gpkg
│   └── HSE_Checklist.xlsx
│
├── 11_ENVIRONMENT_REHABILITATION/
│   ├── Environmental_Constraints.gpkg
│   ├── Rehabilitation_Plan.xlsx
│   └── Before_After_Photo_Plan/
│
├── 12_BUDGET_PERMIT_SCHEDULE/
│   └── Budget_Permit_Schedule.xlsx
│
├── 13_READINESS_DECISION/
│   ├── Scout_Drill_Readiness.xlsx
│   └── Final_Drilling_Decision_Log.xlsx
│
├── 14_MAPS/
│   ├── FollowUp_Work_Plan.pdf
│   ├── Field_Verification_Map.pdf
│   ├── Trench_Geophysics_Map.pdf
│   └── Scout_Drill_Proposal_Map.pdf
│
└── 15_QAQC/
    └── Phase11_QAQC_Log.xlsx
```

# Recommended Phase 11 deliverable statement

> **“Phase 11 shall deliver an execution-ready follow-up exploration package for final A/B targets, comprising geologically justified trench locations, IP/resistivity and magnetic survey lines, infill soil grids, scout-drill collar and trace designs, target-specific drill sections and 3D QGIS review scenes, together with access, drill-pad, HSE, environmental rehabilitation, permit, budget and schedule requirements. Scout drilling shall proceed only where geological, geochemical, structural and assay evidence adequately defines the target geometry and all operational, HSE, permit and budget prerequisites have been reviewed and approved.”**

The progression is now:

**Phase 10:** *Which targets justify significant expenditure?*
**Phase 11:** *Exactly where and how do we trench, survey and drill those targets safely and defensibly?*

And the source is explicit on the key control: **a drill location cannot be selected simply because it “looks interesting.”** Geological rationale, geochemical confirmation, geophysical support, surface mineralization, structural control, access/HSE, permits and budget must be considered together.
