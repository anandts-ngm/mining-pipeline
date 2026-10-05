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

Installation
------------
Python 3.13, the one version pyproject.toml supports. From the repository root:

    pip install -e .

Install the relevant optional extras for specialist processing: dem, documents,
pointcloud, magnetics, inversion, ip, ip-fast, core-photos, or core-vision.

For development and repository-wide checks, install the locked dependencies for all
extras into the workspace .venv, as CI does:

    uv sync --locked --all-extras
    uv run --no-sync ruff check .
    uv run --no-sync ruff format --check .
    uv run --no-sync ty check
    uv run --no-sync pytest -q -n 8

Select .venv/Scripts/python.exe in the Windows editor.
The dev extra alone does not install optional processing libraries such as Torch and
Transformers. Use the same .venv for command-line and editor checks. When maintaining
an existing local environment with additional tools, add --inexact to uv sync to
preserve packages outside the lockfile.

CI currently validates pushes to main, the weekly schedule and manual runs of main.
Pull-request execution is disabled while the runner shares the production desktop
account. Restore it only on an isolated Windows runner with no production data or
user credentials accessible; main-only execution is an interim risk reduction.

Command-line entry points
-------------------------
    mining-pipeline list
    mining-pipeline info --config config/areas/<area>.json
    mining-pipeline validate --config config/areas/<area>.json
    mining-pipeline workflow-catalog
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
- src/mining_pipeline/ contains executable workflows, domain algorithms and renderers.
- config/methodology/ contains active numerical and execution contracts.
- tests/ verifies scientific behavior, data handling and deliverable integrity.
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
