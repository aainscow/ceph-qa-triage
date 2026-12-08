---
title: 'A green projection: which fixes make how many runs clean'
tool: bug_scrub
by: Alex Ainscow
date: '2026-12-08'
status: proposed
---
Getting RADOS main QA batches to pass cleanly needs to know what blocks each batch. In October this was done
by hand: scripts that read the wiki, mapped duplicates to their originals, and counted the batches left clean
if a set of fixes merged. On the 16 batches to 2026-12-08:
- 0 were clean as run;
- 0 with every open fix PR merged, though the unrelated issues per batch fell from 11.4 to 3.8.

What it must do: `bug_scrub green [--since] [--branch]`
- For each batch, the issues that kept it from being clean.
- Clean batches, and unrelated issues per batch, under these steps: as run; plus the fixes merged since; plus
  the open fix PRs; plus any issues named with --fix.
- The smallest set of issues whose fixes would make N% of the batches clean.
- Infra issues are counted apart, as those no code fix removes.
