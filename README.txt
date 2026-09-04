Buduunkhad exploration pipeline
===============================

What this is
------------
A config-driven mineral-exploration engine that turns registered real-world inputs
into reproducible GIS, raster, geological-evidence, prospect-ranking, field-program,
and delivery outputs. Spatial transformations, measurements, validation, lineage,
quality gates, packaging, and publication are deterministic and inspectable locally.

Project identity, licence, target CRS, buffers, source locations, and registered raw
inputs are defined by the project JSON and input manifests under config/.

Installation
------------
Python 3.11 or 3.12. From the repository root:

    pip install -e .
    pip install -e .[dev]

Install the relevant optional extras for specialist processing: dem, documents,
pointcloud, magnetics, or inversion.

Command-line entry points
-------------------------
    mining_pipeline list
    mining_pipeline info
    mining_pipeline validate
    mining_pipeline workflow-catalog
    mining_pipeline methodology-status
    mining_pipeline run
    mining_pipeline results --run-id RUN_ID
    mining_pipeline publish --run-id RUN_ID
    mining_pipeline backup-raw
    mining_pipeline storage audit

Run ``mining_pipeline COMMAND --help`` for command-specific options. Dry runs build
the execution structure without requiring raw data. Real runs consume every resolved
registered input unless an explicit selector narrows the phase or evidence set.

Where things live
-----------------
- AGENTS.md defines repository execution and safety requirements.
- docs_v2/ is the governing operational methodology.
- config/methodology/ contains typed runtime methodology controls.
- docs/methodology/ preserves historical source detail and provenance.
- Raw geological data and production outputs live outside Git.
- Sealed run products live under work/runs; current is a compatibility view.
- ``mining_pipeline results`` creates the operator-facing results/latest view from
  the declared outputs of one exact sealed run.
- Optional local and Google Drive delivery roots are selected with the documented
  MINING_PIPELINE_RESULTS_* and MINING_PIPELINE_DRIVE_ROOT environment variables.

Implemented workflow
--------------------
Phases 00-11 and 99 produce functional outputs from available inputs. The workflow
covers archive integrity, GIS baselines, terrain and remote sensing, geology
synthesis, prospect ranking, drone/LiDAR processing, field mapping, portable-XRF
screening, geochemistry, integrated target ranking, follow-up planning, and final
delivery packaging.

Missing physical observations remain explicit data gaps and reduce the affected
product's confidence; they do not prevent unrelated outputs from being produced.
Pipeline conclusions are exploration priorities, not proof of ore, grade, resources,
reserves, or economics.
