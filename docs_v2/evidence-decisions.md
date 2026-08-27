# Evidence and Decisions

This contract separates three questions that the legacy methodology often mixes:

1. **Merit:** how prospective is the target?
2. **Confidence:** how independent, direct, complete, and reliable is the evidence?
3. **Readiness:** can the proposed work be executed safely and defensibly now?

A high merit score cannot erase low confidence, and access cannot make weak geology prospective.

## Evidence record

Each evidence relationship is target-specific and records:

```text
target_id
criterion_id
product_id
source_asset_id(s)
campaign_id
evidence_family
evidence_role
spatial_relationship and coverage
observation/value and units
qaqc_state
confidence
calculation/version
```

Lineage is transitive: a Phase 10 map points to its Phase 09 anomaly product, which points to assay
rows, certificate files, sample records, and their immutable source assets. Legacy input numbers are
optional aliases and are not the primary identity.

## Evidence roles

| Role | Use |
| --- | --- |
| `DECISION` | May contribute merit and, if independent, confirmation. Examples include qualified geology, field observations, reconciled laboratory assays, systematic geochemistry, and production geophysics. |
| `SUPPORT` | May guide geometry or contribute its limited merit criterion, but cannot by itself satisfy confirmation. Examples include remote sensing, drone terrain, pXRF screening, and provisional magnetics. |
| `CONTEXT` | Regional or operational context. Examples include CMCS occurrences, regional metallogeny, basemaps, and access context. |
| `CONTROL` | QA/QC, provenance, masks, boundaries, manifests, and other non-geological controls. Never scored. |

Roles belong to individual products, not entire phases. A Phase 02 validated alteration
interpretation might become decision evidence after explicit qualification while its source imagery
remains support.

## Independent evidence

Evidence is independent only when it comes from a genuinely separate acquisition or observation
family. Count unique accepted `campaign_id + evidence_family` pairs after applying these rules:

- Several derivatives of one magnetic survey count once.
- Soil anomaly classes for several elements from one campaign count once.
- An alteration and mineralisation attribute on one field observation count once.
- A digitised fault and lithology from the same historical map family count once unless their
  sources and observations are independently established.
- pXRF and laboratory assay on the same sample are linked measurements, not two independent sample
  locations. Laboratory evidence supersedes screening for analytical confirmation.
- Repeated copies or revised versions of one certificate count once; revisions remain in lineage.
- A negative result is evidence when coverage and detection capability were adequate. No coverage
  is a data gap, not negative evidence.

The target sheet lists both criterion count and independent-family count so reviewers can see why
they differ.

## Phase 04 desktop score

Phase 04 retains a separate hypothesis score. It is never arithmetically carried into Phase 10.

| Criterion | Maximum |
| --- | ---: |
| Geology | 20 |
| Mineral occurrence | 15 |
| Historical geochemistry | 20 |
| Remote sensing | 15 |
| Structure | 10 |
| Deposit-model fit | 10 |
| Access | 5 |
| Source confidence | 5 |
| **Total** | **100** |

This score selects where to test. It does not assert that the selected prospect has been verified.

## Phase 10 merit score v2

Schema identifier: `target-merit-v2.0`.

| Criterion | Maximum | Qualifying basis |
| --- | ---: | --- |
| Geology and deposit-model fit | 15 | Qualified lithology, contacts, intrusive relationship, and deposit-model consistency |
| Structure and target geometry | 15 | Mapped or interpreted controls with source scale and uncertainty |
| Alteration | 10 | Field, spectral, petrographic, or other qualified alteration evidence |
| Systematic geochemistry | 15 | QA/QC-accepted soil, stream, or heavy-mineral anomaly over valid coverage |
| Rock/channel laboratory assay | 15 | Reconciled routine samples and accepted laboratory QA/QC |
| Field-verified mineralisation | 10 | Located observations, trench/channel mapping, or equivalent direct evidence |
| Production geophysics | 10 | Accepted magnetic, IP, EM, gravity, resistivity, or other target-relevant result |
| Remote sensing and drone support | 5 | Valid target-specific spectral, terrain, exposure, or structural support |
| Regional metallogenic context | 5 | Qualified regional geology, deposits, or CMCS relation |
| **Total** | **100** | |

Access, HSE, permits, budget, data quality, and reviewer completion do not receive geological merit
points. They constrain confidence or readiness instead.

Each criterion stores a value from 0 to 1, its maximum, points, calculation rule, and supporting
evidence IDs. A missing criterion is `NOT_EVALUATED` and contributes zero points with a named gap;
it is not described as geological background. An observed negative over adequate coverage is
`NEGATIVE` and may validly contribute zero.

Changing weights, thresholds, or criterion calculations creates a new schema version and forces a
rerank. Scores from different schema versions are not compared without migration.

## Classes and target decisions

Classes are descriptive score bands:

| Class | Score |
| --- | ---: |
| A | 75-100 |
| B | 50-74.999... |
| C | 25-49.999... |
| D | 0-24.999... |

The decision is evaluated in this order, making every outcome exhaustive:

1. **DATA_GAP** — minimum evaluation coverage is not met.
2. **GO** — class A, at least three independent `DECISION` families, at least one direct ground
   family, at least one accepted analytical or production-geophysical family, and no critical
   contradiction.
3. **CONDITIONAL_GO** — class B, or class A missing one GO confirmation condition. The condition
   and acquisition needed to close it are mandatory outputs.
4. **HOLD** — class C with adequate evaluation. Retain the target but do not schedule expensive
   follow-up until a named discriminating dataset is justified.
5. **NO_GO** — class D after adequate evaluation, or a documented fatal negative condition.

Minimum evaluation coverage means valid target geometry inside the licence, usable geology and
structure coverage, and at least one target-scale field, analytical, or geophysical test capable of
discriminating the hypothesis. If those are absent, a low numerical score remains `DATA_GAP`.

## Confidence

| Level | Minimum interpretation |
| --- | --- |
| `HIGH` | Three or more independent decision families; critical QA/QC passed; target-scale coverage and geometry are adequate; no material unresolved conflict |
| `MEDIUM` | Two independent decision families or one material uncertainty; sufficient for conditional follow-up |
| `LOW` | One decision family, support/context dominance, poor coverage, or major unresolved uncertainty |
| `NOT_EVALUABLE` | Essential coverage or source validity is absent |

Confidence is reported, not added to the merit score.

## Drill readiness

Drill readiness has no weighted score. Every required row is `PASS`, `PENDING`, `WAIVED`, or
`NOT_APPLICABLE`:

- latest 10R decision is GO;
- target geometry, orientation, and depth rationale are documented;
- field mineralisation and laboratory support are accepted where the target model requires them;
- trenching and production geophysics are executed where 10R/11A identified them as necessary;
- competing interpretations and inversion non-uniqueness are stated;
- collar, azimuth, dip, depth, pad, access, and licence containment pass;
- HSE, environmental, land access, water, permits, schedule, and budget pass;
- source lineage and technical review package are complete.

`WAIVED` requires the requirement, scope, rationale, approver identity, and actual approval date.
Automation may prepare the row but cannot invent those fields. Until every required row is `PASS`
or a valid `WAIVED`, the target remains `PENDING`, regardless of merit score.
