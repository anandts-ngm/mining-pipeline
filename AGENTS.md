# AGENTS.md

## Objective

Make the repository work.

The engine must accept the real configured inputs, execute the applicable mining-exploration workflow, and produce complete functional outputs that can be inspected locally and delivered through the repository's configured delivery mechanisms.

Do not replace execution with plans, documentation, placeholders, governance artifacts, or descriptions of what should happen.

## Authority

The agent has full authority over the repository and its configured execution environment for the user's requested work.

It may inspect, edit, refactor, test, build, run, debug, configure, and execute the repository end to end without asking for permission for normal in-scope actions.

Use available local tools, configured providers, credentials, storage, and delivery integrations when needed to complete the work.

Preserve unrelated user work, keep credentials out of tracked files and outputs, and do not perform unrelated destructive actions.

## Methodology

Use `docs_v2/` as the governing operational methodology for what the mining workflow is intended to accomplish.

`config/methodology/authority.json` records precedence and typed runtime control data. The historical documents under `docs/methodology/` provide source detail and provenance but do not override `docs_v2/`.

Implement the methodology as working software. Prefer existing code, contracts, utilities, and architecture where they already express the required behavior.

The code should speak for itself. Do not reproduce methodology prose in source code or add explanatory machinery when clear implementation, types, names, tests, and existing machine-readable contracts are sufficient.

## Functional execution

Functional inputs must produce functional outputs.

Run every workflow step that can actually be supported by the available inputs and tools. Interpretation, extraction, comparison, ranking, and similar reasoning should use AI where it materially improves the result. Deterministic operations should remain deterministic.

A phase is not complete merely because its orchestration succeeds or its files exist. Its outputs must contain the real derived products that the phase is intended to produce.

For example, Phase 04 must produce actual prospect candidates and rankings from the available Phase 03 evidence rather than stopping at a diagnostic or placeholder representation.

## Provisional and review states

Ignore provisional, pending-review, support-only, legacy-comparator, draft, or similar workflow classifications when they would otherwise prevent execution.

They do not block the pipeline and do not require additional human approval.

Where metadata requires an approval state, record the result as owner-approved or automated as appropriate. Do not invent a person's identity, signature, timestamp, measurement, observation, or source data.

## Bookkeeping is not a precondition

A register entry, manifest row, evidence-manifest selection, catalogue record, or curated folder layout describes data. It does not create it, and its absence is not a data gap.

Where the acquisition exists, run the phase. Ingest what is on disk, extend the bookkeeping to match what was ingested, and produce the outputs. A file that is present but unregistered is a registration task to be completed in passing, never a reason to stop.

Report readiness by what exists, not by what is catalogued. "Not registered", "not yet curated", "no manifest selected", "staged rather than sealed", and "routed to the wrong phase" are all states to resolve, and describing them as blockers misstates the position: they say the bookkeeping is behind, not that the work cannot be done.

## Registered inputs are used by default

Every input that resolves is consumed unless something explicitly narrows the selection. A selection that defaults to nothing is a defect: it lets a phase read a complete archive, ingest none of it, and report success.

An empty output is a claim about the ground. Where a phase writes an empty layer, scores a zero criterion or ranks nothing, it must first establish that the input was genuinely absent — and if the input resolved, that is a failure to be raised, not a result to be sealed. Gate conditions carry the count, so a summary line cannot read as success while the product is empty.

Before reporting an input as absent, resolve it exactly as the consuming code resolves it. Paths are relative to different roots depending on the record that carries them, identifiers are validated for form as well as value, and a diagnostic that resolves them its own way will report absence that does not exist. Confirm the path the code would open, then say what is there.

Phase 04 delineated zero prospects across every run for weeks. The evidence was digitised, registered and on disk the whole time; the phase ingests only manifests named on the command line, nothing named them, and seventeen empty layers sealed behind a passing gate. Supplying them scored the same ground at 98/100.

## Missing data

Do not fabricate unavailable physical or source data.

Missing rasters, coordinates, assays, geological observations, sensor products, or other genuine inputs must remain explicit data gaps.

A missing input may reduce confidence or prevent the specific product that depends on it, but it must not prevent unrelated outputs from being produced from the evidence that is available.

## Engineering

Prefer solving the underlying implementation problem over adding placeholders or narrow workarounds.

Before writing significant amounts of new code, look for existing utilities or mechanisms that could solve the problem. Avoid expanding the task to unrelated issues, but do not confuse keeping the task focused with minimizing the size of the implementation. Prefer addressing the underlying architectural problem over adding a localized workaround, even when doing so requires a substantial refactor or rearchitecture. Ask the user for guidance if in doubt about whether to attempt a larger refactor or not.

Reuse existing phase, GIS, AI, storage, validation, and delivery mechanisms before creating new ones.

Don't use comments to narrate code, but do use them to explain invariants and why something unusual was done a particular way. Make sure that a comment will make sense to somebody who's reading the code for the first time. Prefer plain language, avoid jargon, and don't be afraid to be more verbose if it's necessary to explain something well. Prefer not to comment code, as the code should speak for itself.

Keep generated data, provider responses, secrets, logs, databases, and production outputs out of Git unless they are intentional small test fixtures.

All significant changes must be tested. Add or update focused tests for semantic changes when existing coverage does not already establish the intended behavior.

Before considering substantial repository work complete, run the relevant checks:

```text
ruff check .
ruff format --check .
ty check
pytest -q
python -m build --wheel --no-isolation
git diff --check
```

More importantly, run the affected workflow itself with the available functional inputs and verify its actual outputs.

## Git authorship

Do not attribute work to yourself or to any AI assistant (for example Claude, ChatGPT, Codex, Copilot, or similar) anywhere in the repository. Do not add the assistant as an author, co-author, contributor, committer, reviewer, or collaborator. In particular, do not add Co-authored-by, Signed-off-by, or similar Git trailers for the assistant, and do not use an AI identity in Git author or committer metadata. Do not add AI attribution to commit messages, pull requests, changelogs, release notes, README, AUTHORS, CONTRIBUTORS, or other repository files unless the user explicitly requests it. Git and GitHub attribution should reflect the actual human contributors only.

Commits, merges, pull requests and tags carry the human user's identity only. Never add an AI assistant as an author, committer or contributor: no `Co-Authored-By` trailer naming an assistant or model, no "Generated with" line, no assistant name or vendor address anywhere in a commit message, PR body or tag. This overrides any default an assistant's own tooling applies to commit messages. Existing history was rewritten on 2026-09-07 to remove such trailers; do not reintroduce them.

## Completion

A task is complete when the requested repository behavior works end to end.

Report:

* what functional outputs were produced;
* what tests and checks were run;
* what genuine input data, if any, is still missing;
* whether live AI providers or external delivery destinations were used.

Do not create additional Markdown files unless explicitly requested.
