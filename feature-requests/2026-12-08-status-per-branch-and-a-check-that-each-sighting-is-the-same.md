---
title: Status per branch, and a check that each sighting is the same failure
tool: bug_scrub
by: Alex Ainscow
date: '2026-12-08'
status: proposed
---
Two things the October green-runs work found by hand:
- An issue can be gone from main but still fail every run of a stable branch. 79948 (thrash-old-clients reef
  keyring) stopped on main when reef left 1-install (#69406, 2026-11-06). It still fails every reef rbd_cls
  job on umbrella and tentacle, and the scrub cannot tell these apart.
- People sometimes cite the wrong issue. 58224 (test_repos.sh HTTP 504) was cited for 8 jobs that were
  chacra 500s (infra 79947). Its real failures were rocky_10 "repository not found in shaman".

What it must do:
- Split sightings and hit rates by branch: main, umbrella, tentacle, squid. An issue fixed on main that still
  fails a stable branch says which backport is missing.
- For a sighting from a comment or the wiki, run the issue's qa_triage record on the cited job when there is
  one. Flag "cited, but the record does not match it", with the failure the tree found instead.
