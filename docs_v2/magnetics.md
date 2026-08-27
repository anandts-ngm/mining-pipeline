# Magnetics

Magnetics is a conditional enrichment branch shared by Phase 10 and Phase 11. It maps magnetic
field contrasts; it does not directly measure commodity, grade, mineral identity, or ore depth.

## Lifecycle

The campaign advances through explicit stages:

```text
RAW
 -> GEOMETRY_VALID
 -> QA_VALID
 -> COMPENSATED
 -> BASE_CORRECTED
 -> LEVELLED
 -> INTERPRETATION_READY
 -> INVERSION_READY
 -> INTEGRATED
```

Its scientific status is independent of stage:

| Status | Meaning |
| --- | --- |
| `PRODUCTION` | Required correction and terrain checks pass; target-specific products may be used in their declared evidence role |
| `PROVISIONAL_NON_SCORING` | Useful for QA, method development, geometry, and provisional modelling; barred from target points and confirmation counts |
| `DATA_GAP` | No usable survey observations or a required source cannot be recovered |

The existing MagArrow campaign measured without a contemporaneous base station remains
`PROVISIONAL_NON_SCORING`. Its 2D products and 3D inversion are legitimate trial outputs when
labelled with their uncertainty and missing corrections; they do not become production evidence
because the files render successfully.

## Acquisition contract

Archive without modification:

- raw `.MAGDATA` and vendor metadata;
- same-time base-station magnetic data;
- UAV and, where available, RTK/PPK trajectory;
- sensor suspension geometry and offset;
- flight/tie-line design, timestamps, speed, height, heading, and field notes;
- platform compensation/calibration records;
- terrain model and authoritative licence/survey boundary;
- instrument serial numbers, firmware, converter identity, and time reference.

Before production acquisition, perform and record a platform magnetic-signature test. Survey lines
should cross expected geological strike, tie lines should cross survey lines, turns should occur
outside the interpretation block, and the base should occupy a repeatable magnetically quiet site.
Actual altitude, spacing, speed, terrain clearance, and sensor separation are campaign parameters,
not universal constants.

## Processing contract

1. **Archive and export.** Preserve 1000 Hz raw data. Create reproducible 1000 Hz, 100 Hz, and 10 Hz
   working products with source and converter hashes.
2. **Geometry.** Reconcile GPS time, coordinates, line/tie identity, speed, heading, sensor altitude,
   terrain clearance, boundary coverage, and sensor offset.
3. **Sensor/platform QA.** Detect spikes, dropouts, stationary/turn intervals, excessive motion,
   heading effects, motor harmonics, and temperature or navigation anomalies.
4. **Platform compensation.** Apply only a vendor-validated or independently validated
   compensation. An internal harmonic diagnostic is not automatically a correction.
5. **Base/diurnal correction.** Interpolate contemporaneous base readings only across accepted time
   coverage and gaps. Report uncovered airborne observations.
6. **Main-field removal.** Evaluate IGRF at observation coordinates, height, and acquisition time.
7. **Leveling.** Use accepted line/tie intersections, report crossover residuals before and after,
   then apply justified micro-leveling if needed.
8. **Terrain and uncertainty.** Propagate sensor, base, leveling, navigation, and height uncertainty.
9. **Grid and enhance.** Predict onto a declared grid and mask outside valid coverage.
10. **Invert.** Run regional and target-scale models with mesh, active cells, uncertainties,
    regularisation, assumptions, residuals, and sensitivity recorded.
11. **Integrate.** Attach accepted, target-specific magnetic evidence to Phase 10R.

## Production acceptance

The current executable contract requires all of the following before `PRODUCTION`:

- geometry and sensor QA are valid;
- validated platform compensation is applied;
- base coverage spans every retained production observation within allowed interpolation gaps;
- an accepted tie-line leveling solution exists;
- terrain clearance/elevation is complete for retained observations;
- the licence and survey coverage are known;
- outputs retain correction, uncertainty, and source provenance.

Failure of one condition produces provisional products and a precise gap. It does not prevent
unrelated Phase 11 plans or other evidence branches from sealing.

## 2D products

Generate these over valid coverage:

- residual total magnetic intensity;
- first vertical derivative;
- total horizontal gradient;
- analytic signal;
- tilt derivative;
- upward continuations at declared heights;
- reduced-to-pole only when the magnetisation-direction assumption is supported;
- flight lines, tie lines, crossovers, gaps, terrain clearance, and uncertainty layers.

All derivatives from one campaign share one evidence-family identity. A red anomaly, RTP peak, and
analytic-signal high from the same observations are not three independent confirmations.

## 3D inversion

### Scalar susceptibility inversion

Use when induced magnetisation parallel to the current field is a defensible approximation. Report
the assumed field, mesh, bounds, regularisation, uncertainty, predicted data, residuals, sensitivity,
and depth of investigation. The result is one non-unique model compatible with the data, not a
measured susceptibility volume.

### Vector magnetic inversion

Use when remanence or unknown magnetisation direction may be material. Export Cartesian components,
amplitude, predicted data, residuals, sensitivity, and model assumptions. Vector inversion reduces
dependence on an induced-only direction but does not remove non-uniqueness.

### Minimum inversion inputs

- corrected observation field and uncertainty;
- reliable horizontal and terrain-referenced vertical position;
- sufficient survey coverage around the model scope;
- topography and active-cell definition;
- inducing-field parameters;
- justified model depth/cell size and regularisation;
- target geometry for target-scale scopes.

Petrophysical susceptibility/remanence measurements, geological contacts, drill/trench constraints,
and density/other geophysics materially improve interpretation but are not fabricated when absent.
Without them, the model is labelled unconstrained or provisionally constrained.

## Deliverables and viewers

| Product | Format | Primary viewer |
| --- | --- | --- |
| Observations, lines, coverage, gaps, crossovers, provenance | GeoPackage | QGIS |
| Residual and derivative grids; inversion depth slices | COG GeoTIFF | QGIS |
| Compact accepted observations | Parquet | Python/QGIS with support |
| QA/QC and crossover metrics | XLSX | Spreadsheet software |
| Processing report and coverage map | DOCX/PDF | Office/PDF viewer |
| Scalar susceptibility and vector magnetisation volumes | VTU | ParaView or PyVista |
| Filtered inversion voxels | GeoPackage | QGIS 2D/3D |
| Campaign/inversion metadata | JSON | Text or programmatic review |
| Integrated project | QGZ | QGIS |

QGIS does not natively render a VTU volume like ParaView. The QGIS-compatible voxel layer must have
real Z values and a 3D renderer/extrusion configured; depth-slice rasters are the most portable QGIS
view. Use ParaView for interactive volume thresholding, clipping, isosurfaces, sensitivity review,
and scalar/vector comparison. Use PyVista for scripted screenshots, slices, meshes, and repeatable
3D QA.

## Target integration

For each target, record survey coverage, campaign status, anomaly/source relationship, uncertainty,
model sensitivity, depth range, interpretation alternatives, and source product IDs.

- Provisional magnetic products may shape recommended work but score zero and do not count as an
  independent decision family.
- Production magnetic results may contribute the geophysics criterion once per campaign.
- A production scalar and vector inversion from the same survey still count as one family.
- Any material magnetic result triggers Phase 10R before final collars are declared ready.

Harmonica provides equivalent-source gridding and field transformations. SimPEG provides scalar and
vector inversion. Rasterio/Xarray handle grids; GeoPandas/Shapely handle vectors; QGIS handles
integration; ParaView/PyVista handle native 3D volume inspection.
