# Roadmap

The work in hand, week by week, in the owner's order. Each line names its status and points to its item in [BACKLOG.md](BACKLOG.md), which holds the detail: this file says what is being done and when, the backlog says what is open and why. A line leaves when its item is resolved; at the start of each week the finished week moves to Done and the new week is written.

## This week: 14 to 20 December 2026

### 1. The external audit's checkpoint 01, all 187 findings

*In progress.* BACKLOG: Open items, External audit.

Each finding is verified against current main and resolved in its own worktree, with a finding-by-finding register (`C:\MINING_PIPELINE_WORK\design\audit_13cc647d_resolution\tracking.csv`). Corrections and exact optimisations are merged after their tests. Numerical and scientific alternatives stay behind settings that are off by default until the owner approves each comparison.

| Group | Findings | Status |
|---|---|---|
| Retention and run safety (REP) | 17 | merged: 14 corrected and 2 exact optimisations (retention fails closed, record checks, no deletion through links, checkpoints bound to their request, caches computed once and handed out as copies, datasets bound to their tables, declarations read once, inherited qualifications recorded, `runs impact`); REP-17 left marked incomplete (the owner, 15 December) |
| Field release, trench siting, GIS and the view (REL, TRN, GIS, VIEW) | 15 | merged: 14 corrected (the release check refuses a set mixing designs), TRN-02 needs surveyed ground |
| Data, chemistry and terrain (CFG, INT, CHEM, DEM) | 24 | merged: 21 corrected (assay acceptances bound to their jobs, results resting on an accepted failure counted, collar heights against the drawn ground; the licence configs updated to match, no value changed); CHEM-02 and CHEM-04 built behind settings that are off, awaiting the owner; CHEM-01 needs the geologist's sample reconciliation |
| Geophysics (IP, MAG, RAD) | 26 | merged: 20 corrected (IP-01 first; electrode heights, class names, trade-off acceptance at the iteration cap, magnetic records and declaration scopes, radiometric bins); MAG-05 and RAD-03 built behind settings that are off; IP-03, MAG-01, MAG-03 and RAD-04 described for the owner; no inversion needs refitting |
| Satellite and structure (SAT, STR) | 29 | merged: 24 corrected (STR-09 field risk first; structural readings, unit descriptions by mapped area, satellite records and legends; a drill specification listing an unmapped assemblage is refused before a run exists); SAT-03 to SAT-06 built behind settings that are off; STR-07 waits on the owner |
| Numerics, geometry, statistics, performance and documents (NUM, GEO, STAT, PER, DOC) | 22 | merged: 15 corrected and DOC-02 already resolved (shell and section geometry, body brackets, plane attitudes, one line-direction average, diagnostics named as such; the catalogue's size and nearness wording); NUM-01, GEO-01 and GEO-06 built behind settings that are off (the exact nearness changes no delivered level); GEO-04's per-hole record needs a new data flow, the owner's choice; PER-01 and PER-02 wait on the owner |
| Evidence and drilling (HYP, MAP, DRL, ML, RNK) | 31 | merged: 15 corrected (conflict, halo, host-rock, hole spacing, grade statements, map leads, tie and prior records, ranking flags, log majorities, a logged hole's rock read from its log); ML-01, ML-02, DRL-01, HYP-06, HYP-08, HYP-11 built behind settings that are off; DRL-03, DRL-08, DRL-09 described |
| Validation and economics (VAL, ECO) | 23 | merged: 13 corrected (scorecard guards, out-of-grid draws, spans cut at a hole's end, unjudged holes left open, the surface score on measured stations only, economics records); VAL-01, VAL-07, ECO-03, ECO-04 built behind settings that are off; VAL-13 not started (it needs a review status per log) |

All eight groups are merged into local main.

The owner's decisions of 15 December 2026 on what the groups left open ("on 2, 3 and 4 go with your recommendations, on 5 yes to all"), each with its reason, are in `C:\MINING_PIPELINE_WORK\design\audit_13cc647d_resolution\DECISIONS_20261215.md`:
- Applied: the BT-1 release recorded, the flight declarations scoped, the unmapped satellite variants dropped, the mine-economics status corrected.
- Merged on 16 December 2026 (main 31c3a68f): the approved methods switched on as defaults (the external review's evidence settings as the four-state comparison measured them, the rock-chip tails, the pXRF weight, the exact thickness and nearness, the satellite pixel support and lineage, the stable annuity); "Bayes factor" renamed "weighted support ratio against barren ground"; run-qualified hole and trench identifiers.
- Merged, off by default until the owner decides: STAT-01, STAT-02, GEO-07, NUM-03, STR-01, STR-11, SAT-02, SAT-15, SAT-16, DRL-03, DRL-04, DRL-08; MAG-03 and GEO-04 merged as records; CHEM-13 switched on. Kept off by the owner's decision: CHEM-08, SAT-05, MAG-05, RAD-03.
- Corrected on the way: blocks of isolated points stopped the magnetic and radiometric line steps since GEO-08 (0db00dff).

The full suite passed on the combined branch (8,215 tests on the workstation; its five pixel-reading view tests fail only in the workstation's background session and pass on the laptop), and the code is pushed and published to GitHub and GitLab (the owner's word of 14 December 2026).

### 2. BT-1's field release made unambiguous

*In progress.* BACKLOG: Open items, BT-1 is held from field use.

- The release check refuses to record or publish a set whose products come from different designs: merged.
- BT-1's products of 14 December 2026 recorded and the 3 December view marked historical (the owner, 15 December): the register holds one design and passes the check.
- Run-qualified hole and trench identifiers (`<drill run id>/<name>`), the owner's choice of 15 December: merged (f88fb8c7); the products carry them from the coordinated rebuild.

### 3. Recording and publishing the rebuilds of 14 December 2026

*Recorded on 15 December 2026 for all three licences; published with the coordinated rebuild below.* BACKLOG: Open items, the rebuilds of 14 December 2026.

These rebuilds carry the source-map geology colours and Nudengiin Khar's final geology declaration: the three views, the licence projects and the area ranking. The views passed their Chrome check on 14 December 2026, with no page errors and an opening time of 1.3 to 2.6 s.

### 4. One coordinated rebuild per licence

*Held (16 December 2026) until the review handoff's identity and delivery fixes land (item 7), so the new products carry the run-qualified field IDs and the delivery checks.* The defaults and renames are merged (16 December 2026). The owner's "yes to all" of 15 December 2026.

Every product the audit's corrections and the approved defaults reach, as new sealed runs: deposit hypotheses and maps, the drill calculations (BT-1 and the six of Nudengiin Khar), mineral systems, zonation, every package (each gains its "Terms used" page), the licence projects and the three views; Nergui Undur's database and deposit check, reading the UT-LN2 refit (`urtiin-gol-ip-ut-ln2-ipfix-20261216-r1`, done on the workstation 16 December: all nine ensemble members settle under the corrected trade-off search, so none is dropped); the Zuun geology evaluations on the workstation. No inversion is refitted. Then the views' Chrome check, the deliverables recorded and the site published. Economics is off for now (the owner's decision of 15 December 2026): the processing standard lays the drill calculations' economics off (30c8e1b7), the three graphs run no deposit value, hole value or area ranking and their packages, views and licence projects read none, and the delivered valuations and ranking are kept as historical. Turning it back on restores the graphs and deliverables from `C:\MINING_PIPELINE_WORK\config_backups_20261215\economics_off\` and the standard's default.

### 5. A glossary of terms

*Stage 1 merged (43133ef1: 64 draft terms, loader and coverage test); stage 2 merged: the view's hover meanings, label links and Glossary panel, and each package's "Terms used" page. Each view and package shows it from its next build, the owner's operation.* The owner's decision of 14 December 2026.

One source, in English and Mongolian, covers the terms the 3-D view and the packages show: for each, what it is, why it matters and what it does not mean.
- Stage 1: the content, its loader and a test that keeps the glossary in step with the screen.
- Stage 2: the view's hover meanings and its Glossary panel, and each package's "Terms used" page. It follows once the audit's release group has merged its changes to the view.
- A company geologist reviews the drafted wording before it is published.

### 6. Decisions waiting on the owner from earlier work

*Waiting on the owner.* Each has its item in BACKLOG.

- The reasons recorded for Nudengiin Khar's unscored magnetic models.
- pXRF control gating.
- Trench and survey prices.
- Crossings by type.
- Terrain-aware reduction to the pole.
- The faint colours on the deposit maps' page 04.
- The naming of cut pieces.
- Coincidence volumes.

### 7. The review of 16 December 2026: the 66 remaining findings and 49 delivery checks

*In progress (16 December 2026).* BACKLOG: Open items, External audit.

The follow-up review of checkpoint 01 at `31c3a68f` (`C:\Users\anand.ts\Downloads\mining-pipeline-review-0db00dff`, read-only) found 119 findings addressed, 2 retired and 66 still needing work, and flagged 49 addressed ones for a delivery check. The owner handed them over on 16 December 2026; the receipt and work locations are in `C:\MINING_PIPELINE_WORK\design\audit_13cc647d_resolution\REVIEW_HANDOFF_20261216.md`. Six groups work in their own worktrees: retention (REP-08 first), identity and delivery checks (REL-07), caches, observations and validation, evidence support, and geophysics, remote sensing and statistics. Destructive pruning stays on hold until REP-08 and REP-09 pass with no removal reaching a protected run.

### 8. The 3-D viewer: faster interaction and a truer reading

*In progress (16 December 2026), a separate workstream.* The review's viewer plan: a measured baseline, building only the shown representation when switching to blocks, deferring initially hidden surfaces through the scene assets, one redraw per changed frame, then legibility and subtle, cancellable motion with a reduced-motion preference. Exact changes only until a before/after is approved; the report goes to `C:\MINING_PIPELINE_WORK\design\viewer_workstream_20261216`.

## Done

Finished weeks move here, one line per item, with the commit or run that closed it.

- The incomplete sealed run `nu-scene-fixes-20261212-r1`: deleted as superseded by `nu-scene-views-20261214-r1` with `runs prune` (the owner's instruction of 15 December 2026 to delete what is superseded).
