---
title: 'A hitters view: the issues that fail the most runs, across projects and branches'
tool: bug_scrub
by: Alex Ainscow
date: '2026-12-08'
status: proposed
---
The scrub says whether an issue was seen since the last scrub, but not how often, so it cannot say which
failures keep runs from going green. Its list is also one project's (rados: 131 issues). Five of the ten
failures that hit the most RADOS main batches in the four weeks to 2026-12-08 belong to other projects, so
they are invisible to it: 58224 and 83505 (Orchestrator), 70669 (Dashboard), 82976 (bluestore) and 83013 (Ceph).

What it must do: `bug_scrub hitters [--since DATE] [--branch main|umbrella|...] [--suite rados]`
- The issues hit in the runs of those days, whatever their project. It uses the sightings of the
  "count placements" request and the RADOS MAIN wiki's summaries.
- For each: the runs or batches hit out of those run, jobs, first and last seen, the trend (this fortnight
  against the last), the branches, and its status, owner and fix PRs.
- The ones that hit the most runs first. The rate counts, not the number of jobs.
- A section in the review screen for the top ones, and the same in `run`'s output.
