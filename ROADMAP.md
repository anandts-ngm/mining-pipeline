# Roadmap

The work in hand, week by week, in the owner's order. Each line names its status and points to its item in [BACKLOG.md](BACKLOG.md), which holds the detail: this file says what is being done and when, the backlog says what is open and why. A line leaves when its item is resolved; at the start of each week the finished week moves to Done and the new week is written.

## This week: 14 to 20 December 2026

### 1. The external audit's checkpoint 01, all 187 findings

*In progress.* BACKLOG: Open items, External audit.

Each finding is verified against current main and resolved in its own worktree, with a finding-by-finding register (`C:\MINING_PIPELINE_WORK\design\audit_13cc647d_resolution\tracking.csv`). Corrections and exact optimisations are merged after their tests. Numerical and scientific alternatives stay behind settings that are off by default until the owner approves each comparison.

| Group | Findings | Status |
|---|---|---|
| Retention and run safety (REP) | 17 | merged: 14 corrected and 2 exact optimisations (retention fails closed, record checks, no deletion through links, checkpoints bound to their request, caches computed once and handed out as copies, datasets bound to their tables, declarations read once, inherited qualifications recorded, `runs impact`); REP-17 waits on the owner |
| Field release, trench siting, GIS and the view (REL, TRN, GIS, VIEW) | 15 | merged: 14 corrected (the release check refuses a set mixing designs), TRN-02 needs surveyed ground |
| Data, chemistry and terrain (CFG, INT, CHEM, DEM) | 24 | merged: 21 corrected (assay acceptances bound to their jobs, results resting on an accepted failure counted, collar heights against the drawn ground; the licence configs updated to match, no value changed); CHEM-02 and CHEM-04 built behind settings that are off, awaiting the owner; CHEM-01 needs the geologist's sample reconciliation |
| Geophysics (IP, MAG, RAD) | 26 | merged: 20 corrected (IP-01 first; electrode heights, class names, trade-off acceptance at the iteration cap, magnetic records and declaration scopes, radiometric bins); MAG-05 and RAD-03 built behind settings that are off; IP-03, MAG-01, MAG-03 and RAD-04 described for the owner; no inversion needs refitting |
| Satellite and structure (SAT, STR) | 29 | merged: 24 corrected (STR-09 field risk first; structural readings, unit descriptions by mapped area, satellite records and legends; a drill specification listing an unmapped assemblage is refused before a run exists); SAT-03 to SAT-06 built behind settings that are off; STR-07 waits on the owner |
| Numerics, geometry, statistics, performance and documents (NUM, GEO, STAT, PER, DOC) | 22 | merged: 15 corrected and DOC-02 already resolved (shell and section geometry, body brackets, plane attitudes, one line-direction average, diagnostics named as such; the catalogue's size and nearness wording); NUM-01, GEO-01 and GEO-06 built behind settings that are off (the exact nearness changes no delivered level); GEO-04's per-hole record needs a new data flow, the owner's choice; PER-01 and PER-02 wait on the owner |
| Evidence and drilling (HYP, MAP, DRL, ML, RNK) | 31 | 11 corrected and merged (conflict, halo, host-rock, hole spacing, grade statements, map leads, tie and prior records, ranking flags, log majorities); ML-03 and the rest in progress |
| Validation and economics (VAL, ECO) | 23 | in progress |

When every group is merged and the full suite passes, the code is committed, pushed and published to GitHub and GitLab (the owner's word of 14 December 2026).

### 2. BT-1's field release made unambiguous

*In progress; nothing of BT-1 goes to the field meanwhile.* BACKLOG: Open items, BT-1 is held from field use.

- A check that refuses to record or publish a set whose products come from different designs: built on the release group's branch, merging with the group.
- Hole and trench names that stay unique across designs, with a crosswalk to the withdrawn ones: the crosswalk is made and two ways of naming are proposed; the choice is the owner's.
- Then the owner's decision on recording BT-1's products of 14 December 2026.

### 3. Recording and publishing the rebuilds of 14 December 2026

*Built and checked; waiting on the owner's word.* BACKLOG: Open items, the rebuilds of 14 December 2026.

These rebuilds carry the source-map geology colours and Nudengiin Khar's final geology declaration: the three views, the licence projects and the area ranking. The views passed their Chrome check on 14 December 2026, with no page errors and an opening time of 1.3 to 2.6 s.

### 4. The incomplete sealed run `nu-scene-fixes-20261212-r1`

*Waiting on the owner's choice.* BACKLOG: Open items.

The choices are to leave it marked incomplete, to delete it as superseded, or to restore byte-identical copies.

### 5. A glossary of terms

*Stage 1 merged (43133ef1: 64 draft terms, loader and coverage test); stage 2 merged: the view's hover meanings, label links and Glossary panel, and each package's "Terms used" page. Each view and package shows it from its next build, the owner's operation.* The owner's decision of 14 December 2026.

One source, in English and Mongolian, covers the terms the 3-D view and the packages show: for each, what it is, why it matters and what it does not mean.
- Stage 1: the content, its loader and a test that keeps the glossary in step with the screen.
- Stage 2: the view's hover meanings and its Glossary panel, and each package's "Terms used" page. It follows once the audit's release group has merged its changes to the view.
- A company geologist reviews the drafted wording before it is published.

### 6. Decisions waiting on the owner from earlier work

*Waiting on the owner.* Each has its item in BACKLOG.

- The one-reading-per-place rule and the other external-review settings.
- The reasons recorded for Nudengiin Khar's unscored magnetic models.
- pXRF control gating.
- Trench and survey prices.
- The "evidence score" naming.
- Crossings by type.
- Terrain-aware reduction to the pole.
- The faint colours on the deposit maps' page 04.
- The naming of cut pieces.
- Coincidence volumes.

## Done

Finished weeks move here, one line per item, with the commit or run that closed it.
