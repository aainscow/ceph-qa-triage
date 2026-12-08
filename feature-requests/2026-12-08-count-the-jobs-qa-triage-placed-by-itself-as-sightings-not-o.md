---
title: Count the jobs qa_triage placed by itself as sightings, not only the jobs it
  was taught
tool: bug_scrub
by: Alex Ainscow
date: '2026-12-08'
status: proposed
---
bug_scrub's sightings (bug_scrub/sightings.py) read only library/labels/. Those hold the jobs a person or the
analyst settled with doubt or settle. A job that the records place deterministically is never written there,
so the commonest failures, which the records already recognise, look rarely seen.

Example, 2026-12-08: 80756 (mon-bind.sh) was cited in 16 of the last 16 batches of the RADOS MAIN wiki, but
bug_scrub found no qa_triage sighting of it, only links in comments. Across the 19 main runs labelled since
11-10, no label names more than 2 jobs.

What it must do:
- `qa_triage run` and `watch`, with or without AI, write a ledger of each run's placements to the library:
  library/sightings/<run>.yaml, with job -> problem, verdict (duplicate, seen-after-fix, probable-duplicate)
  and the job's description. It costs no AI and is pushed like labels.
- sightings.index() reads the ledger as well as the labels, and says which jobs came from which.
- A sighting counts once per run, whatever the reruns.
