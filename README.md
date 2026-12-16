<img src="docs/images/mining-engine-logo.png" width="128" alt="mining-pipeline">

# mining-pipeline

The exploration data pipeline for the company's mineral licences. It takes field and survey
data (magnetics, IP, radiometrics, satellite scenes, terrain, pXRF, assays, drill holes,
geology), processes each kind with a registered scientific operation, and builds the
products the geologists and management use: packages with QGIS projects and PDFs, drill
calculations with ranked holes, deposit hypotheses and their value, and a 3-D view of each
licence published to the company site.

One engine serves every licence; what sets a licence apart (its data, areas, surveys and
settings) is in its configuration.

## Requirements

- Windows 11 (the laptop, the workstation and CI all run Windows; most of the code also runs
  elsewhere, but only Windows is tested end to end).
- Python 3.14, managed with [uv](https://docs.astral.sh/uv/).
- Node.js, only to compile the 3-D viewer's TypeScript.

## Setup

```text
uv sync --locked --all-extras
npm ci --ignore-scripts
```

`uv sync` installs the package and its pinned dependencies into `.venv` and puts the
`mining-pipeline` command there. The extras add the inversions (SimPEG), the 3-D rendering
(PyVista/VTK), the satellite readers and an optional GPU path; `--all-extras` is what CI uses.

## How it works

**Operations.** Each kind of processing is a registered operation named `domain.operation`,
filed under the exploration phase it belongs to. `mining-pipeline list` prints them all. They
include:

| Area | Operations |
|---|---|
| Remote sensing and terrain | `terrain.process`, `remote-sensing.process`, `remote-sensing.package`, `interpretation.mineral-systems`, `interpretation.mineral-systems-package`, `interpretation.geological-mapping` |
| Geophysics | `magnetics.process`, `magnetics.package`, `ip.process`, `ip.package`, `ip.volume-package`, `radiometrics.process` |
| Geochemistry and geology | `pxrf.process`, `assays.process`, `geochemistry.package`, `geology.package`, `interpretation.geochemical-zonation` |
| Drilling | `drilling.database`, `drilling.database-package`, `drilling.calculate`, `drilling.hole-value`, `drilling.package`, `drilling.trench-package`, `drilling.model-check`, `drilling.deposit-check` |
| Interpretation and value | `interpretation.deposit-hypotheses`, `interpretation.deposit-value`, `interpretation.deposit-maps`, `interpretation.area-ranking`, `interpretation.body-inventory` |
| Deliverables | `interpretation.scene` (the 3-D view), `interpretation.licence-project` (the licence's QGIS project) |

**Sealed runs.** Every operation runs as a run with its own id. A run records the hash of
every input it read; a digest of the code that made it (the sources of every module the
operation imports, and the files they load), with its software environment; hashes of its
resolved configuration, input register and methodology files; and its products. Once it
finishes it is sealed and never changed. A later run that reads it binds it by id and hash, so
a result can be checked against the data and code a given source holds. The manifest names no
commit: the code digest shows whether two runs ran the same code, not which commit it was, and
the configuration and register are kept as hashes, not copies. A run made by a chain at a
commit has that commit in the chain's state file (`<chain>.state.json`). A run folder holds:

```text
<work root>/<licence>/work/runs/<run id>/
    run_manifest.json        inputs, code identity, settings, status
    phases/<phase>/scientific/   the products
    logs/                    what the run said while it ran
    consumers/               notes from later runs that read this one (see below)
```

A run leaves a note in each run it binds as a run folder (since 4 November 2026) and in each
run it reads a file of by path alone (since 14 December 2026). Older readers, and any made
outside the pipeline's run lifecycle, left none, so the notes are not a complete list of who
reads a run. `runs prune` and `runs impact` find readers from the readers' own manifests and
operation records instead: they read every run under the roots given, the configured work root
(`MINING_PIPELINE_WORK_ROOT`) and `--readers` for what it read. A reader in no folder they read
that nothing names (a run on another machine, say) is not found; `runs prune` deletes nothing
while the records reach a runs root outside those folders. To check who reads an older result,
run `mining-pipeline runs impact <work root> --run <run id>` rather than reading its notes.

**Chains.** A chain is a JSON list of runs to make one after another, each step naming the
runs or earlier steps it reads. `mining-pipeline chain run` freezes the code at a commit into
a snapshot, waits for enough free memory before each step, records every step's state, and
can be started detached to run overnight. A step not selected with `--only` stands for its
latest successful run, so a chain can be resumed or partly rerun. A licence's run graph
(`config/pipelines/<licence>.json`, written by `mining-pipeline pipeline capture`) holds each
step of its processing once with its last sealed run; `mining-pipeline update` writes from it
the chain that reruns everything a change reaches, and once that chain has run, points the
licence's deliverables and graph at the new runs.

**The processing standard.** `config/methodology/processing_standard.json` holds the default
of every scientific setting, each with its published basis, or labelled as a judgement where
no published value exists. A licence's specification may change a setting only to a value of
its own, never restate the standard's, so the standard stays the one place a default lives.

## Configuration

Only `config/methodology/` is tracked: the processing standard, the deposit and
grade-tonnage models, mine economics and the other shared tables. Each licence's own
configuration (`config/areas/`, `config/drilling/`, `config/geophysics/` and the rest, with
paths to its data) is kept on the machines that process it and is never committed. A fresh
clone therefore runs the tests and the shared code but no licence; tests that need a
licence's configuration skip and say why.

A licence configuration finds its folders from its own settings or from these environment
variables:

| Variable | Meaning |
|---|---|
| `MINING_PIPELINE_WORK_ROOT` | Root under which each licence keeps its runs and caches |
| `MINING_PIPELINE_RAW_ROOT` | The licence's raw data archive |
| `MINING_PIPELINE_OUTPUT_ROOT` | Where current outputs are written |
| `MINING_PIPELINE_LOCAL_CONFIG` | A local overlay merged over the area configuration |

**Data intake** takes text and numeric files only: spreadsheets, CSV and text exports,
instrument files, GIS vector layers and numeric rasters. PDFs, photographs, scans and drawings
are not processed, because they are made from the numbers.

## Common commands

```text
mining-pipeline list                                      operations and phases
mining-pipeline validate --config config/areas/<licence>.json
mining-pipeline run --config <area config> --workflow <domain.operation> --spec <spec> --dry-run
mining-pipeline run --config <area config> --workflow <domain.operation> --spec <spec>
mining-pipeline inspect <run id> --config <area config>
mining-pipeline chain run <chain.json> [--only "drill-*,scene"] [--dry-run] [--detach]
mining-pipeline pipeline capture <chain.json>... --licence <licence>   a licence's run graph
mining-pipeline update <licence> --tag <tag> --changed <step or run> [--run]
mining-pipeline update <licence> --tag <tag> --record-deliverables   once its chain has run
mining-pipeline runs prune <work roots>                    list; delete only with --delete
mining-pipeline runs locks <work roots>
mining-pipeline runs compare <new run> <old run>          outputs value by value; exit 1 if they differ
mining-pipeline site publish <run folder>                 a 3-D view to the site
mining-pipeline site documents <licence, e.g. nudengiin-khar>   its QGIS project and PDFs
mining-pipeline site status
mining-pipeline intake ...                                received files into a raw archive
mining-pipeline satellite ...                             find and register satellite scenes
```

Each command has `--help`.

A licence's final deliverables (its licence project, 3-D view, packages and the study runs
they draw on) are listed in `config/deliverables/<licence>.json`; `runs prune` keeps them.
Every licence with an area configuration (`config/areas/<licence>.json`) needs that register,
and a licence that has delivered nothing says so in it (`"deliverables": []` with
`"none_delivered": "<why>"`); otherwise `runs prune` deletes nothing.

## The 3-D viewer

Each licence's 3-D view is one offline HTML page that fetches nothing: three.js draws it, and
its surfaces travel in meshoptimizer's compressed form, decoded in the page. The viewer is
TypeScript in `src/mining_pipeline/products/viewer/`. Edit only the `.ts` files, then compile
and commit the `.js` beside each one:

```text
npm run typecheck
npm run build
```

CI fails when a `.js` does not match its `.ts`. The libraries the page carries are bundled
from the versions `package.json` pins: `npm run vendor` writes `vendor_three.js` (three.js and
three-mesh-bvh) and meshoptimizer's WebAssembly encoder and decoder
(`core/spatial/meshopt_*.wasm`), and CI fails when they differ from a fresh build. The view
opens in Mongolian for a reader who has not chosen a language, and every word it shows has a
Mongolian entry: the page's own words in `scene_i18n.ts` and a licence's names in its scene
configuration's `translations`.

## Checks

```text
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync ty check
uv run --no-sync python -m pytest -n 8
```

On a machine that is running a long inversion, use at most `-n 2` and one suite at a time,
so the tests do not take the memory the inversion needs.

CI runs on GitLab only, from `.gitlab-ci.yml` on the workstation's own runner: every push gets
the quick checks (lock, dependency audit, lint, format, types and the viewer), and the full
suite, the wheel and the dependency floor run nightly or when started by hand. GitHub runs no
checks; its Actions are disabled since 10 December 2026.

## Repository layout

```text
src/mining_pipeline/
    cli.py, cli_*.py     the mining-pipeline command
    config.py            area configuration and its folders
    core/                the science: magnetics, ip, radiometrics, remote_sensing, terrain,
                         geochemistry, geology, drilling, interpretation, economics, ...
    engine/              operations, the sealed-run lifecycle, chains, storage, publishing
    products/            packages, figures, QGIS projects, the 3-D scene and viewer
config/methodology/      the processing standard and shared scientific tables
tests/                   the test suite
tools/git-publish        the publishing script (below)
tools/git-local-docs     carries the local-only documents into agent worktrees and back
BACKLOG.md               planned work, open items and known gaps, by area
ROADMAP.md               the week's work in hand, pointing to its backlog items
```

## Publishing

The repository has two remotes that do not share commits. GitLab
(`net-mining-group/mining-engine`) is where the work is shared; each publish adds one
snapshot commit made from `main`, so GitLab's hashes never match local ones. GitHub holds the
full history; every publish goes to both, with `git publish --github`.

```text
git publish --dry-run     show what would be published
git publish               committed main to GitLab
git publish --github      GitHub, then GitLab
```

`git publish` is `tools/git-publish`, installed on the path. It refuses to publish a
local-only file. Never push to the GitLab remote directly, and never force-push either
remote.

## Open work

`BACKLOG.md` lists the planned work, the open items and the known gaps of each area. An item
is added when it is found and removed in the change that resolves it.

`ROADMAP.md` lists the work in hand this week, in the owner's order, each line with its status
and a pointer to its backlog item; a finished week moves to its Done section.
