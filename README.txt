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
pointcloud, magnetics, inversion, ip, ip-fast, or core-photos.

For development, install the locked dependencies for all extras into the workspace
.venv, as CI does. Reuse that environment until dependency metadata or the lockfile
changes:

    uv sync --locked --all-extras

Select .venv/Scripts/python.exe in the Windows editor.
The dev extra alone does not install optional processing libraries such as SimPEG and
PyVista. Use the same .venv for command-line and editor checks. When maintaining
an existing local environment with additional tools, add --inexact to uv sync to
preserve packages outside the lockfile.

Development verification
------------------------
During edits, run lint and formatting on changed Python files and run the affected
tests, including public consumers and scientific invariants. For example, a change
to source-code provenance needs both its direct tests and pipeline/resume coverage:

    uv run --no-sync ruff check src/mining_pipeline/core/datasets/code_identity.py tests/test_code_identity.py
    uv run --no-sync ruff format --check src/mining_pipeline/core/datasets/code_identity.py tests/test_code_identity.py
    uv run --no-sync ty check
    uv run --no-sync pytest -q -n 8 tests/test_code_identity.py tests/test_execution_provenance.py tests/test_pipeline.py

Choose targets from the changed behavior and its consumers; filename matching alone
does not establish coverage. Keep independent numerical benchmarks, source mutation,
uncertainty and deliverable checks when their contracts are affected.

Combine related reviewed patches into a stable integration candidate, then run one
complete gate after the final edit. Substantial changes still require every check
below. Shared foundations, dependencies, lockfile, build/CI changes or uncertain
impact need the complete gate. A later edit invalidates affected verification; source
or packaged-resource changes also require a new wheel and its smoke test.

    uv run --no-sync ruff check .
    uv run --no-sync ruff format --check .
    uv run --no-sync ty check
    uv run --no-sync pytest -q -n 8 -ra --durations=20
    uv run --no-sync python -m build --wheel --no-isolation
    git diff --check

Build and smoke-test the exact wheel once per candidate. The following PowerShell
commands replace the build command above, use a fresh output directory, and bind the
existing smoke test to the wheel's hash. The test installs it outside the checkout:

    $batchWheelDir = Join-Path $env:TEMP ("mining-pipeline-wheel-" + [guid]::NewGuid())
    uv run --no-sync python -m build --wheel --no-isolation --outdir $batchWheelDir
    if ($LASTEXITCODE -ne 0) { throw "Wheel build failed" }
    $batchWheels = @(Get-ChildItem -LiteralPath $batchWheelDir -Filter *.whl)
    if ($batchWheels.Count -ne 1) { throw "Expected exactly one wheel" }
    $env:MINING_PIPELINE_TEST_WHEEL = $batchWheels[0].FullName
    $env:MINING_PIPELINE_TEST_WHEEL_SHA256 = (Get-FileHash -LiteralPath $env:MINING_PIPELINE_TEST_WHEEL -Algorithm SHA256).Hash.ToLowerInvariant()
    try {
        uv run --no-sync pytest -q tests/test_wheel_prompts.py
        if ($LASTEXITCODE -ne 0) { throw "Wheel smoke test failed" }
    } finally {
        Remove-Item Env:MINING_PIPELINE_TEST_WHEEL, Env:MINING_PIPELINE_TEST_WHEEL_SHA256
    }

Review skips and compare representative functional outputs before integration. CI
retains all exercised extras, numerical/browser checks and exact-wheel validation;
the focused development loop does not replace that gate. Use --junitxml with a path
outside Git when retaining timing evidence across batches.

CI currently validates pushes to main, the weekly schedule and manual runs of main.
Pull-request execution is disabled while the runner shares the production desktop
account. Restore it only on an isolated Windows runner with no production data or
user credentials accessible; main-only execution is an interim risk reduction.

Command-line entry points
-------------------------
There are six public commands:

    mining-pipeline list
    mining-pipeline validate --config config/areas/<area>.json
    mining-pipeline normalize --help
    mining-pipeline run --config config/areas/<area>.json --only 00,01,02 --run-id survey-01
    mining-pipeline inspect survey-01 --config config/areas/<area>.json
    mining-pipeline export survey-01 --config config/areas/<area>.json --destination D:/deliveries/survey-01

list returns the numbered phase registry and registered scientific operations,
including their accepted input path keys and native source_spec requirements. All
standalone operations use the same input inventory, run manifest, QA/QC and sealing:

    mining-pipeline run --config config/areas/<area>.json --workflow pxrf.process --spec pxrf-run.json

An invocation contains inputs (named source paths), parameters (method options), and,
when the scientific method has a native JSON specification, source_spec. Paths are
relative to the invocation file. For example, pxrf-run.json may contain:

    {"source_spec": "campaign.json"}

The native campaign specification retains its own source schema and relative paths.
The sealed run records both specifications, resolved sources, hashes and parameters.
Use list to find operation IDs and COMMAND --help for lifecycle options.
Inputs that name an earlier result (campaign, previous, previous_delivery and
ip_delivery) point at the native phase directory: phases/NN/scientific in a run, or
data/NN/scientific inside a portable export.

Run a later phase against exact predecessors with repeated PHASE=RUN_ID selectors:

    mining-pipeline run --config config/areas/<area>.json --only 03 --input-run 00=survey-01 --input-run 01=survey-01 --input-run 02=survey-01

Missing scientific prerequisites are recorded for the affected phase. Independent
selected phases continue. Pending review remains an explicit qualification; failed
physical checks block the affected method. --dry-run inventories inputs and records
a plan, without generating scientific products. --resume reuses verified completed
phases only when source, configuration, method, software and input identities match.

inspect verifies a named run. Inspect existing viewers with --artifact and
--viewer browser or --viewer native. Add --snapshot D:/views/scene.png to native
artifact inspection to save an image; snapshots must remain outside raw and run
storage. Verify a moved package with inspect --delivery.
export copies verified scientific payloads to a new local directory, rebases native
references and writes one shared report.pdf with manifest.json and exact producing
records. Source runs remain immutable. Numbered Phase 99 uses the same exporter.
Add --profile profile.json to export a selected QGIS project alongside the complete
native data. The specification uses {"project":"phases/11/project.qgz","profile":
{"title":"Selected evidence","layers":[{"source":"observations.gpkg|layername=points",
"name":"Measured locations","group":"Coverage","visible":true}]}}. Layer sources
must match the delivered project's datasources. The package records the exact
specification, its hash and the existing profile writer's metadata in manifest.json.

Where things live
-----------------
- AGENTS.md defines repository execution and workspace requirements.
- src/mining_pipeline/ contains workflows, domain algorithms and shared renderers.
- config/methodology/ contains numerical and execution contracts.
- tests/ verifies scientific behavior, source handling and delivery integrity.
- Raw geological data and generated outputs live outside Git.
- Sealed run products live under the configured runs_root in phases/<phase-id>.
- Config schema 3 retains scientific settings. Schema 2 documents migrate in memory.
- Run manifests 2.x and 3 remain readable; new executions and resume use schema 4.

Reports, domain commands and automatic delivery/mirroring workflows have been
consolidated into these six commands. Generated DOCX, separate report/atlas documents,
current/latest views, uploads, raw backups and storage maintenance are retired.
Scientific figures, native GIS products, source qualifications and unique browser
and native inspection remain supported. Delivery itself invokes no AI provider or
external upload.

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
