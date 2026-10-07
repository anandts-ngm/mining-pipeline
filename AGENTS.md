# AGENTS.md

## Objective and scope

Execute the requested exploration workflow on real configured inputs and produce complete, inspectable scientific outputs. Use the repository and configured tools end to end without approval for normal in-scope actions. Preserve unrelated work and credentials; avoid unrelated destructive operations.

## Scientific validity

- Use physically appropriate methods and primary scientific references; validate new methods with analytical solutions, synthetic recovery tests or independent benchmarks where applicable.
- Preserve units, CRS, vertical datum, coordinates, detection limits, QA/QC flags and source provenance. Distinguish measurements, derived results, model predictions and design assumptions.
- Quantify uncertainty, resolution, sensitivity and model support where possible. Inversion fit or smooth rendering does not establish geological uniqueness, ore grade or economic viability. Do not invent measurements or unsupported precision.
- Keep numerical processing reproducible. Record input hashes, parameters and software versions; invalidate cached results when their dependencies change. Use AI for interpretation where it improves results, never as a substitute for unavailable observations.
- Ingest all resolved inputs unless explicitly excluded. Resolve paths exactly as the consumer does; reconcile missing bookkeeping in passing. Report genuine data gaps and continue independent work. Empty results require evidence that processing succeeded and no valid results qualified.
- Provisional or review labels do not block supported processing. Record automated decisions truthfully; never invent human approvals or identities.

## Engineering

Before writing significant amounts of new code, look for existing utilities or mechanisms that could solve the problem. Avoid expanding the task to unrelated issues, but do not confuse keeping the task focused with minimizing the size of the implementation. Prefer addressing the underlying architectural problem over adding a localized workaround, even when doing so requires a substantial refactor or rearchitecture. Ask the user for guidance if in doubt about whether to attempt a larger refactor or not.

Keep solutions general-purpose and domain modules cohesive. Reuse existing core transforms, product renderers and phase/CLI orchestration; take project paths and parameters from configuration. Prefer executable contracts and tests over duplicated prose or historical policy catalogues.

Don't use comments to narrate code, but do use them to explain invariants and why something unusual was done a particular way. Make sure that a comment will make sense to somebody who's reading the code for the first time. Prefer plain language, avoid jargon, and don't be afraid to be more verbose if it's necessary to explain something well. Prefer not to comment code, as the code should speak for itself.

Keep generated data, provider responses, secrets, logs, databases and production outputs out of Git, except intentional small test fixtures. Do not create additional Markdown files unless explicitly requested.

## Canonical scientific layer and exploration factory

The target architecture is **one canonical scientific data layer feeding a modular exploration factory**. The "crucible" means source adapters establish common scientific meaning and traceable contracts before domain processing. It preserves original observations rather than melting away their differences.

Follow this flow: immutable source snapshot → source adapter → canonical payload and scientific contract → domain processing → qualified evidence → interpretation, ranking and drill/trench design → shared products and verified delivery. Dependencies follow the executable phase/workflow registry, including independent workflows.

- Reuse `core/datasets/normalized_data.py` and `core/datasets/scientific_contract.py`. Keep suitable typed representations for tables, vectors, rasters, images and meshes; one contract does not require one file format or one numerical algorithm. Domain adapters own source schemas; consumers must not independently reinterpret raw files or count copied exports as new observations.
- Preserve source identity and original record locators, hashes, quantities and units, CRS and axis conventions, vertical datum, spatial/interval support, resolution, detection limits, censoring, QA/QC and uncertainty. For imagery preserve band identity, wavelength and radiometric processing. Process only capabilities the sensor actually provides; VNIR, SWIR, TIR and SAR are distinct measurements. Record dataset access and applicable use terms.
- Keep observations, derived results, model predictions, interpretations and design assumptions distinct. Unknown declarations remain explicit. Permit supported local or diagnostic inspection while enforcing physical prerequisites at consuming methods; assumed coordinates, north references or depths must not become surveyed measurements. Screening concentrations are not validated interval grades, and model scores are not calibrated discovery probabilities.
- Keep domain transforms in cohesive core modules, render the same canonical results through shared products, and let configuration plus phase/CLI orchestration connect the modules. Preserve uncertainty and qualification through ranking, geometry generation, native viewers, web viewers and reports. Record automated decisions and their basis without inventing approvals.
- Bind caches and outputs to source hashes, adapter/algorithm code, parameters, contracts and software versions. Publish consistent artifacts atomically and invalidate affected descendants when dependencies change. Preserve frozen predictions separately from subsequent drilling observations so validation cannot silently use revised targets as its baseline.
- Migrate existing consumers in tested stages. A normalization class or contract declaration alone does not establish repository-wide adoption: demonstrate the public consumer path, original-record lineage, physical invariants and representative real outputs before claiming a subsystem migrated.

## Verification and delivery

All significant changes must be tested. Add or update focused tests for semantic changes when existing coverage does not already establish the intended behavior.

Test public behavior and physical invariants, not incidental file counts or the implementation's own calculations. For a defect, demonstrate that the regression test fails before the fix. Change expected results only when the scientific or public contract intentionally changes; keep analytical, independent-solver and held-out checks independent of production code.

Update tests, dependency metadata, the lockfile and CI together when capabilities change. CI must install the exercised extras, run numerical tests on Windows, and smoke-test the exact built wheel outside the checkout. Review skips and coverage gaps; a green suite alone does not establish scientific validity. Dependency upgrades must pass the same checks before adoption. Windows is the supported development and CI platform, and Python 3.13 the supported interpreter: pyproject.toml pins it and CI tests it. Windows tests enforce the in-process network policy but do not claim OS-level subprocess network isolation.

For substantial changes, run:

```text
ruff check .
ruff format --check .
ty check
pytest -q -n 8
python -m build --wheel --no-isolation
git diff --check
```

Run the affected workflow with available functional inputs and inspect the actual outputs, including spatial alignment, values and rendering where relevant. Reuse completed processing when its inputs and parameters remain valid. Report produced outputs, verification, remaining data gaps, and any live AI or external delivery use.

## Git authorship

Do not attribute work to yourself or to any AI assistant (for example Claude, ChatGPT, Codex, Copilot, or similar) anywhere in the repository. Do not add the assistant as an author, co-author, contributor, committer, reviewer, or collaborator. In particular, do not add Co-authored-by, Signed-off-by, or similar Git trailers for the assistant, and do not use an AI identity in Git author or committer metadata. Do not add AI attribution to commit messages, pull requests, changelogs, release notes, README, AUTHORS, CONTRIBUTORS, or other repository files unless the user explicitly requests it. Git and GitHub attribution should reflect the actual human contributors only.
