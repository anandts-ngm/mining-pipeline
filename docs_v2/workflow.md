# Workflow

## Chain

The workflow has a required decision spine and conditional enrichment branches. “Conditional”
means dependent on acquisition, not unimportant.

```text
00 Archive -> 01 Foundation -> 03 Geological synthesis -> 04 Preliminary prospects
                      |                 ^                         |
                      +-> 02 Remote ----+                         |
                                                                v
       +--------------------- enrichment fan-out -----------------------------+
       | 05 Drone/LiDAR -> 06 Recon/pXRF -> 07 Rock/channel laboratory        |
       | 08 Orientation ----------------> 09 Systematic soil laboratory         |
       | MAG Raw -> QA -> correction -> interpretation -> 3D inversion         |
       +-------------------------------+----------------------------------------+
                                       v
                              10 Integrate and rank
                                       |
                              11A Design follow-up
                                       |
                              11B Acquire and process
                                       |
                              10R Reintegrate and rerank
                                       |
                              11C Execution readiness
                                       |
                              99 Deliver immutable package
```

Phase identifiers stay 00-11 and 99. `10R` and `11A/B/C` are lifecycle stages within the existing
Phase 10 and 11 implementations, not new top-level phase numbers.

## Spine and enrichment

| Component | Role | Required for |
| --- | --- | --- |
| 00, 01 | Immutable intake, licence boundary, CRS, master GIS | Every traceable project run |
| 03, 04 | Geological model and preliminary prospect hypotheses | Any target-directed campaign |
| 10/10R | Target-specific synthesis and decisions | Follow-up selection and every rerank |
| 11A/11C | Work design and execution readiness | Field execution and drill recommendation |
| 99 | Delivery only | Handover of accepted products |
| 02 | Remote sensing and terrain context | Broad screening and interpretation support |
| 05 | Drone, LiDAR, photogrammetry | Local terrain, exposure, structure, access, and imagery |
| 06-07 | Field verification and laboratory rock/channel evidence | Ground confirmation |
| 08-09 | Orientation and systematic surface geochemistry | Defensible anomaly definition |
| Magnetics | Corrected field, derivatives, source geometry, susceptibility/magnetisation models | Structural and subsurface enrichment where applicable |

An enrichment branch is applicable when its acquisition exists or a target decision calls for it.
Phase 99 does not fail because an inapplicable campaign was never flown; it records the branch as
`NOT_APPLICABLE`. If a required acquisition was planned but not obtained, its state is `DATA_GAP`.

## Product-level dependencies

Dependencies attach to products rather than disabling an entire phase:

- Phase 09 can preserve a grid design and field register without laboratory results. Laboratory
  QA/QC, anomaly classes, and target updates require valid assay certificates.
- Phase 11 can produce geophysical plans without a Phase 09 trench corridor. Trench products are
  applicable only where a corridor or equivalent target-specific exposure rationale exists.
- Magnetic QA and provisional visualisation can run without a base station. Production residuals,
  scoring, and qualified inversion require the acceptance conditions in
  [Magnetics](magnetics.md).
- Phase 10 may rank with partial coverage, but every missing criterion is target-specific and the
  decision is constrained by evidence confidence.
- Phase 99 collects every accepted product declared by each bound phase. It does not infer
  completeness from filename extensions or a fixed folder list.

## State model

Every potentially deliverable product has one state:

| State | Meaning |
| --- | --- |
| `ACCEPTED` | Product exists, opens, passes applicable QA/QC, and may be consumed in its declared role |
| `PROVISIONAL` | Useful for review or planning but barred from production scoring |
| `DATA_GAP` | The required physical/source input is genuinely absent |
| `REJECTED` | Supplied input or derived product is malformed, contradictory, or fails QA/QC |
| `NOT_APPLICABLE` | The branch is outside the target/campaign scope |

These are not synonyms for phase gate status. A phase may seal accepted independent products while
also reporting a laboratory-dependent product as `DATA_GAP`.

## Reintegrate on change

Phase 10 is an event-driven integration point, not a one-time end stage. Rerun it when any of these
change materially:

- accepted field observations or mapping;
- laboratory certificates or corrected assay reconciliation;
- systematic soil anomalies;
- drone/LiDAR interpretation;
- production magnetic or other geophysical results;
- trench mapping or channel assays;
- target geometry, licence boundary, or geological model.

Every rerank records the predecessor run IDs, score-schema version, changed evidence assets, prior
decision, new decision, and reason for the change.

## Drill loop

`GO` means “advance to the specified follow-up,” not “drill now.” Phase 11 uses four steps:

1. **11A — Design:** target-specific trench, IP/resistivity, magnetic, infill, access, and HSE plans.
2. **11B — Execute:** acquire, correct, QA/QC, model, and interpret the selected work.
3. **10R — Reintegrate:** attach results to affected targets and recompute merit and confidence.
4. **11C — Decide readiness:** produce final collars only for targets whose executed evidence,
   access, HSE, permits, budget, and geometry meet the readiness contract.

A documented technical waiver may mark one requirement `WAIVED`, with scope and rationale. A plan,
blank reviewer field, or automated timestamp is never a waiver.
