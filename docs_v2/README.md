# Mining Pipeline Documentation v2

Status: governing consolidated workflow specification, adopted 2026-08-27.

This directory is the human-readable operational authority. `config/methodology/authority.json`
records its precedence, while the remaining JSON files under that directory are typed runtime
control data rather than a second prose specification. This directory is intentionally small:
each rule has one home, phase pages do not repeat general QA/QC or folder instructions, and
generated deliverable names remain owned by the code.

## Read this set

1. [Workflow](workflow.md) defines the exploration chain, enrichment loops, and completion states.
2. [Intake and product catalog](catalog.md) maps every configured source, executable product
   gate, and historical deliverable into the consolidated contract.
3. [Phase contracts](phase-contracts.md) states what each phase consumes, produces, and proves.
4. [Evidence and decisions](evidence-decisions.md) defines provenance, independence, scoring,
   target decisions, and drill readiness.
5. [Magnetics](magnetics.md) defines the MagArrow acquisition-to-inversion branch.
6. [Data, QA/QC, and delivery](data-qaqc-delivery.md) defines identifiers, CRS, storage, tools,
   packaging, and handover.

The historical source mirrors under `docs/methodology/` remain the record of the supplied
methodology. Consult them for source detail and provenance, not as a second operational
specification.

## Governing principles

- Use every resolved input unless an explicit selection narrows it.
- Never turn absent physical data into an empty scientific conclusion.
- Missing evidence suppresses or downgrades only the products that depend on it.
- A phase run, a product acceptance, a target decision, and drill readiness are separate states.
- Derived layers from one acquisition are correlated evidence, not independent confirmations.
- Regional context and screening products may improve prioritisation but do not impersonate
  field, laboratory, or production-grade geophysical confirmation.
- Every conclusion must be traceable through generated products to immutable source assets.
- Reintegrate and rerank targets whenever material evidence changes.
- Package immutable payloads; archives, inventories, and checksums have explicit non-recursive
  scopes.

## Intended operating model

```text
immutable sources
      -> deterministic and AI-assisted derivation
      -> product QA/QC and sealed run
      -> target-specific evidence graph
      -> ranking and decision
      -> focused acquisition
      -> reintegration
      -> execution readiness
      -> final delivery
```

AI may extract, interpret, compare, or critique evidence where that improves the result. Geometry,
coordinate transformations, assay calculations, hashes, inventories, and gates remain
deterministic. AI output retains its source/model lineage and never represents a human signature.

## Runtime migration obligations

The following executable differences are implementation obligations against this authority:

| Area | Current state | v2 requirement |
| --- | --- | --- |
| Phase 10 scoring | Competing master and guide matrices | One versioned merit matrix |
| Target decisions | Score 75 and 25-49 are ambiguous in source prose | Exhaustive decision table |
| Evidence count | Counts criterion flags | Counts independent acquisition families |
| Phase contracts | Typed catalog covers 00-11 and 99; phase gates still use filename globs | Make typed product families the runtime output contracts |
| Phase 11 | Planning and acquired work are mixed | 11A design, 11B execution, 10R rerank, 11C readiness |
| Magnetics | Working code exceeds documented methodology | Staged production/provisional contract |
| Provenance | Some guidance assumes legacy inputs 1-78 | Stable asset and campaign lineage; legacy number is an alias |
| Phase 99 | Payload and archive scopes overlap | Payload manifest plus sibling archive checksum |

## Operator entry points

From the repository root:

```text
mining-pipeline toolchain
mining-pipeline validate --config config/areas/<area>.json
mining-pipeline workflow-catalog --check docs_v2/catalog.md
mining-pipeline run --config config/areas/<area>.json
mining-pipeline results --run-id RUN_ID
```

`<area>` is any licence configuration under `config/areas/` (for example `nergui_undur`,
`khetsuu_khutul` or `buduunkhad`); the engine and this methodology are the same for every
area.

Use `mining-pipeline <command> --help` for current flags. A dry run validates orchestration and
creates scaffolding; it is not evidence that scientific products were derived.
