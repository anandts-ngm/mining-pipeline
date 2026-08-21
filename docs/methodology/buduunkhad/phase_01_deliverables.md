For **Phase 1 — Data Audit and Master GIS Preparation**, the deliverables should be framed differently from Phase 05. Phase 1 is fundamentally the **data foundation / GIS control phase**: it audits the 78 source files, standardizes the spatial framework to EPSG:32647, georeferences legacy maps, assigns confidence, and creates the Master GIS environment that the geologists will use in later interpretation phases.

## A. Expected outputs from Phase 1

The methodology already defines the main objective as creating the Master GIS Database and Master QGIS Project, together with CRS/georeferencing QA/QC and data-confidence ranking.

| #  | Expected output                                   | Format         | Purpose                                             |
| -- | ------------------------------------------------- | -------------- | --------------------------------------------------- |
| 1  | **Master GIS Database**                           | `.gpkg`        | Central standardized GIS database                   |
| 2  | **Master QGIS Project**                           | `.qgz`         | Main geologist working project                      |
| 3  | **License boundary**                              | GPKG           | Authoritative project boundary                      |
| 4  | **500 m / 1 / 5 / 10 / 20 km buffers**            | GPKG           | Remote sensing, geological and metallogenic context |
| 5  | **Detailed geology 1:50,000 georeferenced map**   | GeoTIFF        | Detailed geological interpretation base             |
| 6  | **Mineral occurrence 1:50,000 georeferenced map** | GeoTIFF        | Mineral occurrence / prospect context               |
| 7  | **Regional geology 1:200,000 map**                | GeoTIFF        | Regional lithology / structural context             |
| 8  | **Regional metallogenic 1:500,000 map**           | GeoTIFF        | Metallogenic context                                |
| 9  | **DEM extent/index and terrain source register**  | GPKG           | Terrain data availability                           |
| 10 | **Satellite imagery / scene extent index**        | GPKG           | KOMPSAT/Sentinel/ASTER coverage                     |
| 11 | **Mineral occurrence point database**             | GPKG           | Known occurrence locations                          |
| 12 | **Geochemical / heavy-mineral information**       | GPKG / GeoTIFF | Exploration evidence                                |
| 13 | **Historical prospectivity polygons**             | GPKG           | Existing target/prospect information                |
| 14 | **Field observation and route layers**            | GPKG           | Existing field evidence                             |
| 15 | **File inventory**                                | XLSX           | Audit of all 78 files                               |
| 16 | **Metadata register**                             | XLSX           | Source, CRS, spatial type, metadata                 |
| 17 | **CRS / georeference QA/QC register**             | XLSX           | Spatial quality control                             |
| 18 | **Georeference GCP/residual tables**              | XLSX / report  | Accuracy evidence for scans                         |
| 19 | **Data Confidence Ranking**                       | XLSX           | High / Medium / Low / Verify                        |
| 20 | **Data Gap Register**                             | XLSX           | Missing or unreliable information                   |
| 21 | **Master GIS Index Map**                          | PDF            | Overview of available datasets                      |
| 22 | **Desktop Study Summary**                         | DOCX/PDF       | Geological/data summary                             |
| 23 | **Styles / symbology library**                    | `.qml`         | Standardized geological visualization               |
| 24 | **Phase 2 / Phase 3 ready-data list**             | XLSX/README    | Controlled handover                                 |

The formal Phase 1 deliverable list in the methodology specifically requires the Master GeoPackage, Master QGIS Project, inventory, CRS/georeference QA/QC log, confidence ranking, gap register, Master GIS Index Map and Desktop Study Summary.

---

# B. What should be delivered specifically to the geologists?

For geologists, I would not hand over Phase 1 simply as eight administrative files.

The useful geological handover should be a **ready-to-interpret geological GIS workspace**.

## 1. Master Geological QGIS Project — mandatory

Recommended deliverable:

**`XV-023222_Buduunkhad_Phase1_Geology_Master.qgz`**

It should contain organized groups such as:

```text
00_PROJECT_CONTROL
    License Boundary
    500 m Buffer
    1 km Buffer
    5 km Buffer
    10 km Buffer
    20 km Buffer

01_BASEMAP

02_DEM_TERRAIN

03_SATELLITE_IMAGERY
    KOMPSAT
    Sentinel-2
    ASTER

04_DETAILED_GEOLOGY_50K

05_REGIONAL_GEOLOGY_200K

06_METALLOGENY_500K

07_TECTONICS_TERRANES

08_MINERAL_OCCURRENCES

09_GEOCHEM_HEAVY_MINERAL

10_HISTORICAL_PROSPECTIVITY

11_FIELD_OBSERVATIONS

12_QAQC_CONFIDENCE

13_DATA_GAPS

14_PHASE2_PHASE3_READY
```

The methodology already requires the QGIS project to use EPSG:32647 with meters as the distance unit and GeoPackage as the primary database.

---

# 2. Master Geological GeoPackage

Rather than only providing:

`XV-023222_Buduunkhad_Master_GIS_Database.gpkg`

I would require the database to contain **geologist-ready thematic layers**.

### Project control

* `License_Boundary`
* `License_Buffer_500m`
* `License_Buffer_1km`
* `License_Buffer_5km`
* `License_Buffer_10km`
* `License_Buffer_20km`

The different buffers already have explicit purposes, from remote-sensing clipping at 500 m through regional metallogenic context at 20 km.

### Geological base

* `Detailed_Geology_50K_Index`
* `Regional_Geology_200K_Index`
* `Regional_Metallogeny_500K_Index`
* `Tectonic_Terrane`
* `Historical_Prospects`

### Exploration evidence

* `Mineral_Occurrences`
* `Stream_Sediment_Anomalies`
* `Heavy_Mineral_Anomalies`
* `Field_Observations`
* `Historical_Routes`
* `Historical_Sample_Locations`

### Remote sensing support

* `KOMPSAT_Scene_Index`
* `Sentinel_Scene_Index`
* `ASTER_Scene_Index`
* `DEM_Extent_Index`

### Data quality

* `Low_Confidence_Data`
* `Data_Gaps`
* `Spatial_QAQC_Issues`

---

# 3. Georeferenced Geological Map Package

This is one of the most important **actual geological outputs** of Phase 1.

At minimum, geologists should receive:

### Detailed scale

**1:50,000 Detailed Geological Map**

* georeferenced GeoTIFF
* GCP table
* residual/RMSE report
* source metadata
* confidence classification

### Mineral occurrences

**1:50,000 Mineral Occurrence / Source Materials Map**

* georeferenced GeoTIFF
* occurrence locations digitized where possible

### Regional scale

**1:200,000 Geological Map**

* regional lithology
* faults/structures
* geological units

### Metallogenic context

**1:500,000 Metallogenic Map**

* regional mineral belts
* metallogenic domains
* deposits/prospects

These four map groups are explicitly identified as the georeferencing priorities in Phase 1.

---

# 4. Geology digitization starter layers

I would make this an explicit **geologist deliverable**, because the current document only partly states it.

The methodology says that by completion:

* Detailed 1:50,000 geology should have **lithology/fault/contact digitization started**
* mineral occurrences should exist as GIS points
* stream/heavy-mineral maps should have anomaly polygons started
* historical prospects should exist as polygons
* field observations/routes should exist as GIS layers.

Therefore create:

```text
Geological_Units.gpkg
Geological_Contacts.gpkg
Interpreted_Faults.gpkg
Mineral_Occurrences.gpkg
Historical_Prospects.gpkg
Stream_Sediment_Anomalies.gpkg
Heavy_Mineral_Anomalies.gpkg
Field_Observations.gpkg
Field_Routes.gpkg
```

Or, preferably, put them all into the main Master Geological GeoPackage.

---

# 5. Minimum attribute requirements

For geology layers, Phase 1 should establish the database schema before Phase 3 begins.

### Geological Units

| Field          | Purpose             |
| -------------- | ------------------- |
| `unit_id`      | Unique unit         |
| `map_code`     | Original map code   |
| `lithology`    | Lithology           |
| `age`          | Geological age      |
| `formation`    | Formation/unit name |
| `source_map`   | 50K/200K source     |
| `source_scale` | Map scale           |
| `confidence`   | High/Medium/Low     |
| `note`         | Comments            |

### Geological Contacts

| Field          | Purpose                        |
| -------------- | ------------------------------ |
| `contact_id`   | Unique ID                      |
| `contact_type` | certain / inferred / concealed |
| `unit_left`    | Geological unit                |
| `unit_right`   | Geological unit                |
| `source_scale` | 50K/200K                       |
| `confidence`   | Interpretation confidence      |

### Faults

| Field          | Purpose                 |
| -------------- | ----------------------- |
| `fault_id`     | Unique ID               |
| `fault_type`   | fault/shear/thrust/etc. |
| `certainty`    | observed/inferred       |
| `azimuth`      | Structural trend        |
| `source`       | Map/source              |
| `source_scale` | Scale                   |
| `confidence`   | Confidence              |
| `note`         | Geological comment      |

---

# 6. Mineral occurrence database

Geologists should receive known deposits, occurrences and prospects as actual GIS points, not merely a scanned map.

Recommended fields:

```text
occurrence_id
name
occurrence_type
commodity
main_mineral
host_lithology
alteration
mineralization
source
source_scale
x
y
confidence
verification_status
reference
note
```

This becomes critical later when Phase 2 remote-sensing anomalies and Phase 3 geological synthesis are compared with known mineralization.

The methodology explicitly requires the occurrence table to be cleaned and the mineral-occurrence information converted into GIS layers.

---

# 7. Geological Evidence Confidence Map

This should be an actual geologist-facing map, not only an Excel sheet.

For example:

### HIGH

* authoritative vector
* native CRS
* accurate georeferencing
* complete metadata

### MEDIUM

* usable but some uncertainty

### LOW

* legacy scan
* high residual
* uncertain transformation

### NEEDS VERIFICATION

* unknown source
* unknown CRS
* cannot be spatially confirmed

This classification already exists formally in Phase 1.

I would therefore create:

**`Phase1_Data_Confidence_Map.pdf`**

and a GIS layer:

**`Data_Confidence_Index.gpkg`**

That way, when a geologist sees a fault from a low-confidence 1:500,000 scan versus one from the 1:50,000 detailed map, the difference is immediately visible.

---

# 8. Data Gap Map

Similarly, don't leave the Data Gap Register only in Excel.

Create a spatial layer:

**`Phase1_Data_Gaps.gpkg`**

Examples:

* no detailed geology
* missing satellite coverage
* uncertain georeferencing
* poor DEM
* no mineral-occurrence data
* missing structural data
* no field verification
* no geochemistry
* source map unreadable
* map outside project extent

This becomes a very useful planning layer for later phases.

---

# 9. Geological source/provenance information

Every geological object should preserve where it came from.

At minimum:

```text
source_file
source_map
source_scale
source_year
source_organization
original_crs
final_crs
georef_method
georef_rmse
confidence
digitized_by
digitized_date
version
```

This is particularly important because Phase 1 combines material ranging from 1:50,000 detailed mapping to 1:500,000 metallogenic mapping.

A fault digitized from a 1:500,000 map should **not appear equivalent in authority or accuracy** to one digitized from a 1:50,000 map.

---

# 10. Master GIS Index Map

The existing methodology requires:

**`XV-023222_Buduunkhad_Phase1_Master_GIS_Index_Map.pdf`**

I would make that map geological rather than merely administrative.

It should show:

* license
* 5/10/20 km context
* detailed geology coverage
* regional geology coverage
* satellite imagery coverage
* DEM coverage
* known mineral occurrences
* stream/heavy-mineral coverage
* regional metallogenic coverage
* missing-data areas

That gives the chief geologist a single-page answer to:

> **“What data do we actually have, where is it, at what scale, and how much can we trust it?”**

---

# 11. Geological Desktop Study Summary

The current methodology requires the Desktop Study Summary.

For the geology team, it should summarize:

### Data availability

* what geological data exists
* scales
* source
* spatial coverage

### Geological context

* regional geology
* major lithologies
* tectonic/terrane context
* major structural trends

### Mineralization context

* known mineral occurrences
* commodities
* mineralization styles
* metallogenic setting

### Geochemistry / heavy mineral

* available evidence
* anomaly coverage
* limitations

### Data confidence

* strongest evidence
* lowest-confidence evidence

### Data gaps

* information that needs to be acquired

### Phase 2 implications

* which satellite datasets are appropriate

### Phase 3 implications

* which geological evidence should be synthesized first

---

# C. Should Phase 1 include 3D QGIS?

**Yes, but only as a supporting visualization — not as the primary geological 3D interpretation deliverable.**

This is an important distinction from Phase 05.

Phase 1 currently contains:

* DEM
* hillshade
* slope
* geological maps
* occurrences
* basemaps

but does **not yet contain the high-resolution UAV point clouds or 3D outcrop geometry needed for serious structural 3D mapping**.

So I would add:

### `Phase1_Regional_3D_Context`

QGIS 3D Map View with:

* DEM terrain
* georeferenced geological map draped over DEM
* hillshade
* satellite imagery
* geological contacts
* major faults
* occurrence points
* license boundary

This is useful for regional geological understanding and checking georeferencing.

But I would **not** require things such as:

* 3D fracture-plane fitting
* 3D strike/dip extraction
* outcrop meshes
* structural facet analysis

in Phase 1.

Those properly belong to Phase 05.

---

# D. Recommended geologist handover structure

```text
PHASE_01_GEOLOGIST_DELIVERABLES/
│
├── 01_QGIS_MASTER/
│   ├── XV-023222_Buduunkhad_Phase1_Geology_Master.qgz
│   └── Styles_QML/
│
├── 02_MASTER_DATABASE/
│   └── XV-023222_Buduunkhad_Master_GIS_Database.gpkg
│
├── 03_PROJECT_CONTROL/
│   ├── License_Boundary/
│   └── Buffers_500m_1km_5km_10km_20km/
│
├── 04_GEOLOGY/
│   ├── Detailed_Geology_50K/
│   ├── Regional_Geology_200K/
│   ├── Geological_Units/
│   ├── Contacts/
│   └── Faults/
│
├── 05_METALLOGENY/
│   ├── Regional_Metallogenic_500K/
│   ├── Mineral_Occurrences/
│   └── Historical_Prospects/
│
├── 06_GEOCHEMISTRY/
│   ├── Stream_Sediment/
│   └── Heavy_Mineral/
│
├── 07_REMOTE_SENSING_INDEX/
│   ├── KOMPSAT/
│   ├── Sentinel/
│   ├── ASTER/
│   └── Scene_Extent_Index/
│
├── 08_TERRAIN/
│   ├── DEM/
│   ├── Hillshade/
│   └── Slope/
│
├── 09_3D_CONTEXT/
│   └── Regional_QGIS_3D_Scene/
│
├── 10_CONFIDENCE_QAQC/
│   ├── Data_Confidence_Ranking.xlsx
│   ├── CRS_Georeference_QAQC.xlsx
│   └── Georeference_Residuals/
│
├── 11_DATA_GAPS/
│   ├── Data_Gap_Register.xlsx
│   └── Data_Gaps.gpkg
│
└── 12_REPORTS/
    ├── Phase1_Master_GIS_Index_Map.pdf
    ├── Phase1_Data_Confidence_Map.pdf
    └── Phase1_Desktop_Study_Summary.pdf
```

## The Phase 1 geologist deliverable requirement I would use

> **“Phase 1 shall deliver a standardized, QA/QC-controlled Master Geological GIS environment in EPSG:32647, comprising the project/license framework, georeferenced detailed and regional geological maps, metallogenic maps, tectonic/terrane information, known mineral occurrences, geochemical and heavy-mineral evidence, DEM and imagery indexes, data-confidence and data-gap information, together with a fully functional 2D and regional 3D QGIS project for subsequent remote-sensing and geological synthesis.”**

The **key outcome of Phase 1 is therefore not interpretation yet**. It is that a geologist can open one QGIS project and immediately know **what geological evidence exists, where it is, what scale/source it comes from, whether it aligns spatially, and how much confidence to place in it** before Phase 2 and Phase 3 begin. The methodology's decision gate similarly requires the Master GIS to be fully integrated in EPSG:32647, every dataset to have a confidence classification, and the QA/QC log to be ready before progression.
