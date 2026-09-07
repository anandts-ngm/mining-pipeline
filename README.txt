Mining exploration pipeline
===========================

What this is
------------
A config-driven, general-purpose mineral-exploration engine. One engine serves many
licence areas: it turns each area's registered real-world inputs into reproducible GIS,
raster, geological-evidence, prospect-ranking, geophysics, field-program and delivery
outputs. Spatial transformations, measurements, validation, lineage, quality gates,
packaging and publication are deterministic and inspectable locally.

Nothing in the engine is specific to one licence. Project identity, licence, target CRS,
buffers, source locations and registered raw inputs are defined per area by a project
JSON and input manifests under config/. Adding an area means adding its configuration and
register, not code.

Licence areas
-------------
Each area is a JSON file under config/areas/ with a matching input register. Areas
currently configured:

    artsat, buduunkhad, darkhan_suujiin_khudag, khetsuu_khutul, nergui_undur,
    nergui_undur-sant, nudengiin_khar

The methodology guides under docs/methodology/ were supplied for the first area and are
kept as the byte-pinned historical record; the operational methodology that governs every
area lives in docs_v2/.

Installation
------------
Python 3.11 or 3.12. From the repository root:

    pip install -e .
    pip install -e .[dev]

Install the relevant optional extras for specialist processing: dem, documents,
pointcloud, magnetics, or inversion.

Command-line entry points
-------------------------
    mining-pipeline list
    mining-pipeline info --config config/areas/<area>.json
    mining-pipeline validate --config config/areas/<area>.json
    mining-pipeline workflow-catalog
    mining-pipeline methodology-status
    mining-pipeline run --config config/areas/<area>.json
    mining-pipeline results --run-id RUN_ID
    mining-pipeline publish --run-id RUN_ID
    mining-pipeline backup-raw
    mining-pipeline storage audit
    mining-pipeline magnetics process | atlas | bodies | followup | project

Run ``mining-pipeline COMMAND --help`` for command-specific options. Dry runs build the
execution structure without requiring raw data. Real runs consume every resolved
registered input unless an explicit selector narrows the phase or evidence set. The
``magnetics`` commands process an acquired UAV or walking magnetic campaign on its own,
from raw receiver files to gridded fields, 3-D inversion bodies, an anomaly atlas, a
magnetics-only trench and scout-hole proposal and a QGIS project; delivered IP lines found
beside the magnetics are carried as geophysical support.

Where things live
-----------------
- AGENTS.md defines repository execution and safety requirements.
- docs_v2/ is the governing operational methodology.
- config/methodology/ contains typed runtime methodology controls.
- docs/methodology/ preserves historical source detail and provenance.
- Raw geological data and production outputs live outside Git.
- Sealed run products live under work/runs; current is a compatibility view.
- ``mining-pipeline results`` creates the operator-facing results/latest view from
  the declared outputs of one exact sealed run.
- Optional local and Google Drive delivery roots are selected with the documented
  MINING_PIPELINE_RESULTS_* and MINING_PIPELINE_DRIVE_ROOT environment variables.

Implemented workflow
--------------------
Phases 00-11 and 99 produce functional outputs from available inputs. The workflow
covers archive integrity, GIS baselines, terrain and remote sensing, geology
synthesis, prospect ranking, drone/LiDAR processing, field mapping, portable-XRF
screening, geochemistry, integrated target ranking, geophysics acquisition and
inversion, follow-up trench and drill planning, and final delivery packaging.

Missing physical observations remain explicit data gaps and reduce the affected
product's confidence; they do not prevent unrelated outputs from being produced.
Pipeline conclusions are exploration priorities, not proof of ore, grade, resources,
reserves, or economics.
