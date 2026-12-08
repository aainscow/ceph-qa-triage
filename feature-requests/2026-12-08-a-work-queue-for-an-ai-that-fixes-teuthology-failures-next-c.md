---
title: 'A work queue for an AI that fixes teuthology failures: next, claim, verify-fix'
tool: bug_scrub
by: Alex Ainscow
date: '2026-12-08'
status: proposed
---
An agent asked to fix the failures that keep teuthology runs red has to rebuild, by itself:
- which failures matter most;
- what their signature is, and where the logs are;
- how to reproduce them;
- what fixes exist;
- whether someone else is on them already.
bug_scrub and qa_triage know most of this.

What it must do:
- `bug_scrub next --for-ai [--area mon|osd|ec|qa|cephadm] [--n 5]` prints JSON for the top hitters that have
  no merged fix and no one driving a fix. For each:
  - the tracker, with status, owner and priority;
  - the qa_triage record's signature (regex, log file, tree path);
  - 3 example jobs, as /a/ paths and qa-proxy URLs;
  - the job descriptions and a `teuthology-suite --filter '<description>' --seed <seed>` line that reruns them;
  - the first and last runs seen, with their shas, and the last run that passed the same description;
  - the open and closed PRs, with their review comments;
  - a done criterion: the record no longer matches in a rerun of those jobs.
- `bug_scrub claim <issue> --by <agent or person>` and `unclaim`: kept in the library, so that two agents never
  take the same issue. A claim shows in the review and expires after 7 days without a push to a linked PR.
- `bug_scrub verify-fix <issue> <run>`: says, with qa_triage's records, whether the issue's signature is gone
  from that run's jobs of the same descriptions.
- A skill, beside qa_triage's, that walks an agent through next, claim, reproduce, fix and verify-fix. It does
  not post anything; the person posts.
