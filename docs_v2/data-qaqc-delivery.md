# Data, QA/QC, and Delivery

## Source identity and provenance

Every acquired file or database extract receives a stable `source_asset_id`. Every field, drone,
laboratory, or geophysical acquisition receives a `campaign_id`. Identity is not derived from a
basename, folder position, or the legacy input number.

Minimum source record:

| Field | Requirement |
| --- | --- |
| `source_asset_id` | Stable project-wide ID |
| `campaign_id` | Acquisition/job family, when applicable |
| `legacy_input_no` | Optional alias for the historical 1-79 register |
| `original_name` and `source_uri` | Exact received identity and configured location |
| `sha256` and `size_bytes` | Immutable content identity |
| `acquired_at` and `received_at` | Actual values when known; otherwise blank with a gap |
| `source_crs` and vertical reference | Actual reference or explicit unknown |
| `custodian` | Source organisation/person when recorded in source material |
| `registration_state` | Registered, discovered-in-passing, rejected, or missing |

Different files with the same name are compared by hash and source/job metadata. Different content
is reconciled as a revision or conflict; it is never silently basename-deduplicated.

Derived products additionally record the generating run, phase, product/version, software identity,
processing time, parameters, QA/QC state, evidence role, and complete transitive source-asset list.

## Project and sample identifiers

New Buduunkhad field identifiers use:

```text
XV023222-{TYPE}-{YYYYMMDD}-{NNN}
```

Recommended types are `OBS`, `RK`, `CH`, `FL`, `SO`, `SS`, `HM`, and `XRF`. QA/QC identifiers append
`DUP`, `BLK`, or `CRM` without destroying the parent relationship.

Examples:

```text
XV023222-OBS-20260826-001
XV023222-RK-20260826-001
XV023222-SO-20260826-001
XV023222-SO-20260826-DUP-001
```

Existing `BUD-*`, `BK-*`, laboratory, vendor, and source identifiers remain unchanged in
`source_sample_id` or `lab_sample_id` alias fields. Reconciliation maps aliases to the canonical ID;
it does not rename received source records.

## Spatial references

Buduunkhad’s standard deliverable CRS is WGS 84 / UTM Zone 47N, EPSG:32647. Area configuration, not
generic prose, is the authority for other projects.

- Preserve source geometry in its native reference where possible.
- Record every transformation and its source/target CRS.
- Do not assign a CRS merely because coordinates look plausible.
- Clip execution targets, trenches, survey lines, blocks, infill points, pads, and collars to the
  authoritative licence boundary. Context layers may extend beyond it when labelled.
- Record elevation source, units, vertical datum, sensor offset, and positive-axis convention for
  every 3D product. “WGS84” alone is not a sufficient vertical reference.

## QA/QC vocabulary

Use one set of outcomes everywhere:

| Outcome | Meaning |
| --- | --- |
| `PASS` | Check met with evidence |
| `REVIEW` | Product remains usable in a limited role but needs stated review |
| `FAIL` | Supplied or derived data contradicts a non-negotiable requirement |
| `DATA_GAP` | Required source measurement/acquisition is absent |
| `NOT_APPLICABLE` | Check does not apply to this product/campaign |

Gates carry counts and adverse verdicts. A non-empty QA/QC table is not a pass if its CRM,
duplicate, blank, repeat, crossover, geometry, or readability verdicts say otherwise.

Human sign-off fields remain blank until a person signs. Automation records `generated_at`,
`automation_status`, software identity, and calculation version separately. It never invents a
reviewer, signature, approval date, observation, measurement, or source.

## Storage model

```text
external raw archive (immutable)
        -> run staging
        -> sealed run/phases/PHASE
        -> current compatibility view
        -> operator results view
        -> optional external publication
```

- Raw data, generated outputs, caches, provider responses, secrets, and production databases stay
  out of Git.
- A sealed artifact is immutable. A mutable `current` view must use a copy or copy-on-write
  projection, never a writable hard link to sealed bytes.
- Every predecessor binding records the exact run ID and sealed manifest identity.
- Publication verifies the local payload before replacing any previous external view and retains a
  recoverable previous copy until the replacement verifies.

## Portable GIS

GeoPackage is the default portable vector/table container. A QGIS handover passes only when:

- every layer opens and points inside the payload or to an explicitly embedded resource;
- relative paths remain valid after moving the package;
- all required styles, joins, relations, forms, and attachments resolve;
- raster and vector CRS values are inspectable and appropriate;
- no source points back to staging, a sealed run outside the package, or a developer machine;
- 3D layers have actual Z/height semantics and a configured 3D renderer where claimed.

PostGIS may be the shared operational database when collaboration, permissions, concurrency, or
data volume justify it. The delivery package remains portable and does not require live PostGIS
unless that dependency is explicitly part of the handover contract.

## Phase 99 package

The final package has two scopes:

```text
99_final_deliverables/
    payload/
        accepted phase products
        metadata_register
        payload_inventory
        payload_checksums
        acceptance_log

    project_final.zip
    project_final.zip.sha256
```

`payload_inventory` lists every payload file except itself only if that exclusion is declared in its
header. `payload_checksums` hashes the immutable scientific/control payload under its declared
scope; it does not hash itself. The ZIP is a sibling of `payload`, never a member of the directory it
archives. Its sidecar hash covers the completed ZIP.

Package verification opens formats structurally:

- GeoPackage with a spatial database reader;
- QGIS/Office ZIP containers plus their internal structure;
- GeoTIFF/VRT with GDAL or Rasterio;
- LAS/LAZ with PDAL, including CRS metadata;
- PDF with a PDF reader;
- Parquet with a Parquet reader;
- VTU with VTK/PyVista;
- JSON/CSV/TXT with their declared encoding and schema where applicable.

The metadata register distinguishes source-derived products, derived scientific products, and
generated control products. A control file is not falsely labelled “campaign acquisition.”

## Tool ownership

`mining-pipeline toolchain` is the runtime source of truth for installed capabilities.

| Tool | Role in the chain | Status class |
| --- | --- | --- |
| QGIS | GIS integration, review, maps, QField/QGIS packages | Core |
| GDAL | Raster/vector inspection and transformation | Core |
| GeoPackage | Portable geological vectors and tables | Core |
| Rasterio, Rioxarray, Xarray | Raster automation and analysis | Core |
| GeoPandas, Shapely | Vector automation and geometry validation | Core |
| PDAL | Phase 05 point-cloud processing and CRS QA | Core where LiDAR exists |
| QField | Phase 06+ field acquisition | Core for field campaigns |
| PostGIS | Central multi-user project database | High, conditional |
| CloudCompare | Point-cloud and 3D QA | High, conditional |
| OpenDroneMap | Photogrammetry from raw image campaigns | High, conditional |
| PyVista, VTK | Native 3D inversion/model inspection and repeatable rendering | High for 3D |
| Harmonica | Magnetic gridding, equivalent sources, and field transformations | High for magnetics |
| SimPEG | Magnetic/IP/resistivity inversion | High where acquired data support it |
| PyGMI | Additional geophysical processing and review | High once applicable |
| LoopStructural, GemPy | Conceptual 3D geological modelling | Optional |
| PyGSLIB, GeostatsPy, MiningPy | Resource/geostatistical work outside the current chain | Future |
| Pit optimisation and resource block modelling | Mine evaluation after exploration maturity | Out of scope for 00-11 |

A missing optional executable narrows only the products that need it. It does not convert an
existing acquisition into a data gap or block unrelated outputs.

## Handover contents

The recipient receives:

- the immutable payload and archive checksum;
- portable QGIS/QField project and master GeoPackage;
- accepted maps, tables, reports, rasters, point clouds, and 3D models;
- inventory, metadata, QA/QC, gaps, applicability states, and transitive lineage;
- target score schema, target-specific evidence sheets, decision log, and readiness matrix;
- software/toolchain inventory and instructions limited to what is needed to open the products.

The package never claims ore, grade, resource, economics, or drill readiness beyond the evidence and
states recorded inside it.
