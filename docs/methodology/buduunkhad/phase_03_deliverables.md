For **Phase 3 — Geological, Metallogenic and CMCS Synthesis**, the deliverables should be much more **geologist-centered** than Phase 1–2. This phase is where the project moves from “prepared datasets” into an integrated **geological evidence base, structural framework, metallogenic context, occurrence database, prospectivity framework, and preliminary deposit models** for Phase 4 ranking.

## A. Expected outputs from Phase 3

| #  | Expected output                               | Format        | Geological purpose                 |
| -- | --------------------------------------------- | ------------- | ---------------------------------- |
| 1  | **Tectonic / terrane context register**       | XLSX          | Regional tectonic setting          |
| 2  | **Regional metallogenic map 1:500k**          | GeoTIFF/PDF   | Metallogenic belts, ore formations |
| 3  | Metallogenic zone polygons                    | GPKG          | Ore district/node context          |
| 4  | Regional metallogenic evidence register       | XLSX          | Source and confidence tracking     |
| 5  | **Regional geology 1:200k georeferenced map** | GeoTIFF       | Regional lithology/structure       |
| 6  | Geology units 1:200k                          | GPKG          | Lithological polygons              |
| 7  | Faults/structures 1:200k                      | GPKG          | Regional structural framework      |
| 8  | Regional mineral occurrence points            | GPKG          | Known mineralization context       |
| 9  | Regional mineralized zones                    | GPKG          | Regional target support            |
| 10 | **Detailed geology 1:50k georeferenced map**  | GeoTIFF       | Main local geological base         |
| 11 | Geology units 1:50k                           | GPKG          | Local lithology                    |
| 12 | Faults/structures 1:50k                       | GPKG          | Local structural framework         |
| 13 | Intrusive contacts                            | GPKG          | Intrusion-related targeting        |
| 14 | Dyke / vein lines                             | GPKG          | Vein/contact targeting             |
| 15 | Mineral occurrence database                   | GPKG/XLSX     | Historical occurrences             |
| 16 | Prospectivity target zones                    | GPKG          | Existing historical prospects      |
| 17 | Observation points                            | GPKG          | Source-material evidence           |
| 18 | Routes                                        | GPKG          | Historical field coverage          |
| 19 | Trench / pit points                           | GPKG          | Historical workings                |
| 20 | **Validated historical occurrence points**    | GPKG          | QA/QC-controlled occurrence base   |
| 21 | Occurrence cross-reference                    | XLSX          | Map/table/text reconciliation      |
| 22 | Occurrence coordinate QA/QC                   | XLSX          | Coordinate validation              |
| 23 | **CMCS/MRPAM nearby deposits / occurrences**  | GPKG/XLSX     | Regional exploration context       |
| 24 | CMCS context map                              | PDF           | Nearby deposits and occurrences    |
| 25 | **Master Geological Evidence GeoPackage**     | GPKG          | Main Phase 3 GIS database          |
| 26 | **Preliminary Deposit Model report**          | DOCX/PDF      | Candidate deposit models           |
| 27 | Deposit model evidence table                  | XLSX          | Supporting/missing evidence        |
| 28 | Deposit model score matrix                    | XLSX          | 100-point preliminary ranking      |
| 29 | Phase 3 QA/QC log                             | XLSX          | Traceability                       |
| 30 | Data gap / validation-priority register       | XLSX          | Phase 4 / field planning           |
| 31 | Geological synthesis maps                     | PDF           | Geologist-facing interpretation    |
| 32 | Phase 4 handover package                      | GPKG/XLSX/PDF | Prospect ranking input             |

The source makes the Phase 3 purpose explicit: integrate geology, structures, intrusive/contact relationships, occurrences, mineralized points, prospectivity, metallogeny and CMCS/MRPAM context into one **geological evidence base** for Phase 4 and later final target ranking.

---

# B. The main deliverable for the geologists

The most important product should be:

## **Phase 3 Master Geological Synthesis QGIS Project**

Recommended name:

**`XV023222_Buduunkhad_Phase3_Geological_Synthesis_Master.qgz`**

It should bring together:

```text
00_PROJECT_CONTROL
    License Boundary
    5 km / 10 km / 20 km buffers

01_TECTONIC_TERRANE
    Terrane domains
    Tectonic zones

02_REGIONAL_METALLOGENY
    Metallogenic belts
    Ore districts
    Ore nodes
    Ore formation context

03_REGIONAL_GEOLOGY_200K
    Geological units
    Faults
    Structures
    Intrusives
    Mineral occurrences

04_LOCAL_GEOLOGY_50K
    Lithology
    Contacts
    Faults
    Shears
    Intrusive contacts
    Dykes
    Veins
    Alteration

05_MINERAL_OCCURRENCES
    Historical occurrences
    Mineralized points
    Commodity information

06_HISTORICAL_PROSPECTIVITY
    Historical target polygons
    Source-material observations
    Routes
    Trenches
    Pits

07_CMCS_MRPAM_CONTEXT
    Nearby deposits
    Nearby occurrences
    5/10/20 km context

08_PHASE2_SUPPORT
    ASTER alteration
    Sentinel geology
    KOMPSAT lineaments
    DEM / terrain

09_DEPOSIT_MODELS
    Candidate model layers
    Evidence domains

10_DATA_GAPS_VALIDATION

11_PHASE4_HANDOVER
```

The source already requires the Phase 3 vectors to be consolidated into a single master GeoPackage.

---

# C. Master Geological Evidence GeoPackage

This should be the **core editable database for the geology team**.

Formal output from the guide:

**`XV023222_Buduunkhad_Geological_Evidence_Layers_v01.gpkg`**

It should contain, at minimum:

* `license_boundary`
* `buffer_5km_10km_20km`
* `tectonic_terrane_context_polygon`
* `metallogenic_zones_polygon`
* `ore_district_node_context_polygon`
* `geology_units_200k_polygon`
* `geology_units_50k_polygon`
* `faults_structures_line`
* `intrusive_contacts_line`
* `dyke_vein_line`
* `mineral_occurrences_point`
* `mineralized_points_point`
* `prospectivity_target_zones_polygon`
* `source_material_observation_point`
* `source_material_route_line`
* `source_material_trench_pit_point`
* `cmcs_nearest_occurrences_point`

Every feature should also retain:

* source file
* source scale
* evidence type
* validation status
* confidence
* limitations
* processing version
* reviewer/date.

That provenance is especially important because Phase 3 mixes **1:50k, 1:200k and 1:500k evidence**.

---

# D. Local 1:50,000 geology package — highest-value geologist output

The source states that the 1:50k inputs are the most important local-scale evidence in this phase.

The geologists should receive:

### Geological polygons

* lithology
* stratigraphic units
* intrusive bodies
* alteration polygons if mapped

### Structural lines

* faults
* shears
* contacts
* intrusive contacts
* dykes
* veins

### Mineralization

* Au-Cu occurrences
* Cu
* Mo
* As
* Zn
* other commodities represented in the source

### Historical exploration

* prospectivity polygons
* observation points
* route lines
* trench/pit locations

The formal outputs are already listed in the guide.

---

# E. Structural Geological Framework

I would make a **Structural Framework Map** an explicit geology deliverable.

It should integrate:

* 1:50k faults
* 1:200k faults
* intrusive contacts
* dykes
* veins
* lineaments from Phase 2
* terrane boundaries
* mineral occurrences
* alteration-support layers

Recommended output:

**`XV023222_Buduunkhad_Phase3_Structural_Framework_Map.pdf`**

and corresponding editable GPKG layers.

This is not explicitly named in the source as one map, but it follows directly from the required Phase 3 structural datasets.

---

# F. Mineral occurrence database

This is another major geologist deliverable.

The source requires occurrence data from maps, text, PDF registers and XLSX tables to be cross-checked and converted into one validated historical occurrence layer.

Recommended fields:

```text
occurrence_id
name
commodity
commodity_group
occurrence_type
mineralization_style
host_lithology
structure_control
alteration
grade_text
coordinate_source
coordinate_accuracy
source_map
source_scale
historical_source
confidence
validation_status
note
```

The key rule from the source should remain:

**`validation_status = Historical only`**

until field or laboratory validation is available.

---

# G. CMCS / MRPAM context package

This should be easy for geologists to use visually.

Required:

* 5 km buffer
* 10 km buffer
* 20 km buffer
* nearby deposits
* nearby occurrences
* commodity
* deposit type
* distance
* direction

Outputs:

* **CMCS/MRPAM context GPKG**
* **Nearest Deposit Register**
* **CMCS Context Map PDF**

But it must clearly state:

> **Context only — not proof of mineralization inside the license.**

That limitation is explicitly required.

---

# H. Preliminary Deposit Model Package — one of the most important outputs

This is where Phase 3 starts becoming **decision-support geology**.

The source defines six candidate models:

1. **Au-Cu hydrothermal vein**
2. **Intrusion-related Cu-Au-Mo**
3. **Skarn/contact metasomatic**
4. **Polymetallic vein**
5. **VMS possibility**
6. **Heavy mineral / placer indicator**

For each model the geologist should receive:

* supporting evidence
* missing evidence
* validation work
* preliminary confidence

Formal deliverables:

**`XV023222_Buduunkhad_Preliminary_Deposit_Model_v01.docx`**

**`preliminary_deposit_model_evidence_table_v01.xlsx`**

**`deposit_model_candidate_score_matrix_v01.xlsx`**

---

# I. Deposit-model scoring

The guide already provides a 100-point scheme:

| Factor                                    |  Weight |
| ----------------------------------------- | ------: |
| Favorable geology / host lithology        |      20 |
| Intrusive/contact/structure control       |      15 |
| Known mineral occurrence                  |      15 |
| Historical geochemistry / stream sediment |      15 |
| Metallogenic context                      |      10 |
| ASTER/Sentinel alteration support         |      10 |
| Field mapping / pXRF support              |      10 |
| Access / workability                      |       5 |
| **Total**                                 | **100** |

The priority classes are:

* **≥70** — High priority
* **50–69** — Moderate
* **30–49** — Low/conceptual
* **<30** — Insufficient evidence

For geologists, I would additionally create a spatial layer:

**`Deposit_Model_Domains.gpkg`**

with fields such as:

```text
model_id
deposit_model
score
priority_class
supporting_evidence
missing_evidence
validation_priority
confidence
```

That spatial layer is a recommended addition; the scoring table itself is source-required.

---

# J. Geological evidence / target-support maps

I would require the geology team to receive at least:

1. **Regional Geological Context Map**
2. **Regional Metallogenic Context Map**
3. **Detailed 1:50k Geology Map**
4. **Structural Framework Map**
5. **Mineral Occurrence Map**
6. **Historical Prospectivity Map**
7. **CMCS/MRPAM Context Map**
8. **Integrated Geological Evidence Map**
9. **Deposit Model Comparison Map**
10. **Data Gap / Validation Priority Map**

The source directly requires the Regional Metallogenic Context Map and CMCS Context Map; the integrated map set above is my recommended geologist-facing packaging.

---

# K. Data Gap and Validation Priority Package

Phase 3 should clearly tell the geologist **what is still missing**.

Examples:

* uncertain occurrence coordinates
* unverified fault interpretation
* missing alteration field check
* unknown vein width
* no assay confirmation
* no lithology confirmation
* no structural measurements
* no geophysics
* no ground truth for ASTER/Sentinel anomaly
* unresolved deposit model

Formal handover already includes:

**`XV023222_Buduunkhad_Phase3_DataGap_and_Validation_Priority_v01.xlsx`**

I would also add a GIS layer:

**`Phase3_Validation_Priority.gpkg`**

so the gaps can be viewed spatially.

---

# L. Should Phase 3 include 3D QGIS?

**Yes — this is the first phase where a meaningful geological 3D context scene becomes useful.**

But it should still be called a **3D geological context/model-view**, not a detailed 3D structural model.

Recommended scene:

### `Phase3_Geological_3D_Context`

Use:

* DEM as terrain
* 1:50k geological map draped over terrain
* geological units
* faults
* intrusive contacts
* dykes/veins
* mineral occurrences
* ASTER alteration support
* Sentinel geological composite
* KOMPSAT imagery
* historical target polygons
* CMCS nearby occurrences

This lets geologists visually inspect:

* structure vs topography
* contact vs mineral occurrence
* intrusive margin vs Cu-Au-Mo occurrences
* faults vs veins
* alteration support vs geology
* prospect zones vs terrain/access

But **do not create implied subsurface geology** in Phase 3 unless cross sections or validated geometry exist.

Detailed 3D structural planes, strike/dip extraction and outcrop meshes still belong in Phase 05.

---

# M. Recommended Phase 3 geology handover structure

```text
PHASE_03_GEOLOGIST_DELIVERABLES/
│
├── 01_QGIS_MASTER/
│   ├── Phase3_Geological_Synthesis_Master.qgz
│   └── Styles_QML/
│
├── 02_MASTER_GEOLOGICAL_DATABASE/
│   └── Geological_Evidence_Layers_v01.gpkg
│
├── 03_TECTONIC_TERRANE/
│
├── 04_REGIONAL_METALLOGENY/
│   ├── Metallogenic_Map_500K/
│   ├── Metallogenic_Zones.gpkg
│   └── Metallogenic_Context_Map.pdf
│
├── 05_REGIONAL_GEOLOGY_200K/
│   ├── Geology_Units/
│   ├── Faults/
│   └── Mineral_Occurrences/
│
├── 06_LOCAL_GEOLOGY_50K/
│   ├── Geological_Units/
│   ├── Faults_Structures/
│   ├── Intrusive_Contacts/
│   ├── Dykes_Veins/
│   └── Alteration/
│
├── 07_OCCURRENCES/
│   ├── Validated_Historical_Occurrences.gpkg
│   ├── Occurrence_Register.xlsx
│   └── Coordinate_QAQC.xlsx
│
├── 08_HISTORICAL_PROSPECTIVITY/
│   ├── Prospectivity_Zones/
│   ├── Observations/
│   ├── Routes/
│   └── Trench_Pits/
│
├── 09_CMCS_MRPAM/
│   ├── CMCS_Context.gpkg
│   ├── Nearest_Deposit_Register.xlsx
│   └── CMCS_Context_Map.pdf
│
├── 10_DEPOSIT_MODELS/
│   ├── Preliminary_Deposit_Model.pdf
│   ├── Evidence_Table.xlsx
│   ├── Score_Matrix.xlsx
│   └── Deposit_Model_Domains.gpkg
│
├── 11_3D_GEOLOGICAL_CONTEXT/
│   └── Phase3_3D_QGIS_Context/
│
├── 12_DATA_GAPS_VALIDATION/
│   ├── DataGap_Register.xlsx
│   └── Validation_Priority.gpkg
│
├── 13_MAPS/
│   ├── Structural_Framework_Map.pdf
│   ├── Integrated_Geological_Evidence_Map.pdf
│   ├── Mineral_Occurrence_Map.pdf
│   ├── Deposit_Model_Map.pdf
│   └── Validation_Priority_Map.pdf
│
└── 14_QAQC_HANDOVER/
    ├── Phase3_QAQC_Log.xlsx
    └── Phase4_Handover/
```

## Recommended Phase 3 deliverable statement

> **“Phase 3 shall deliver an integrated, QA/QC-controlled geological and metallogenic synthesis in EPSG:32647, comprising regional and local geology, structural framework, intrusive/contact and dyke/vein interpretation, validated historical mineral occurrences, prospectivity and source-material evidence, CMCS/MRPAM regional context, preliminary deposit models, evidence-weight scoring, data gaps and validation priorities, together with a geologist-ready 2D/3D QGIS project and Master Geological Evidence GeoPackage for Phase 4 prospect ranking.”**

The key Phase 3 outcome is therefore:

**not just “maps prepared,” but a structured geological argument for which deposit models and prospect areas are currently best supported, what evidence supports them, what is missing, and what needs to be validated next.**

The source’s completion gate reflects exactly that: all geological/structural/occurrence/prospectivity/metallogenic evidence must be in the Master GIS, occurrence coordinates must be QA/QC’d, CMCS context must be prepared, deposit models and scoring must be complete, and the package must be ready for Phase 4 A/B/C ranking.
