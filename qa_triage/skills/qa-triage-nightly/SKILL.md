---
name: qa-triage-nightly
description: Find the failures that recent rados runs of main, or of another branch, have in common, with qa_triage watch, using no AI. Use when asked about the health of main or the nightly runs, or which failures keep coming back.
---

# The failures recent runs have in common

`qa_triage` is `src/script/qa_triage/qa_triage.sh` in a ceph clone, or `./qa_triage.sh`
in a clone of the qa-triage repository.

1. Run `qa_triage watch --plain`. It takes the rados runs of main and of the QA
   batches for main from the last week, triages each with the tree and the records
   (no AI), and prints the failures they have in common, the commonest first.
   - Other days: `--since 2026-11-01 --until 2026-11-14`, or `--days 14`.
   - Another branch or suite: `--base umbrella`, `--suite rbd`.
   - Given runs instead: `qa_triage watch --plain <run> <run> ...`.
2. It reads the job files over ssh (the Sepia VPN) and can take a long time for many
   runs; the runs triaged before are read from the cache.
3. Tell the person the few commonest failures: each known problem as a link to its
   tracker issue, with how many runs and jobs it failed, and the failures no known
   problem matched, which may need an issue filed. The full report is where the
   command says it wrote it.
