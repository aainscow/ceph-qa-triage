---
name: qa-triage-release-review
description: Review a rados run of a Ceph release's own branch, such as umbrella-release, for regressions since the last release, with qa_triage release, and hand the failures that need a person to one. Use when asked whether a release run is clean, has regressions, or is ready for the release.
---

# Review a release run for regressions

`qa_triage` is `src/script/qa_triage/qa_triage.sh` in a ceph clone, or `./qa_triage.sh`
in a clone of the qa-triage repository. Read its `AGENTS.md` once.

## What it does

`qa_triage release <run>` triages the run, then compares each failed job with the
last release's own runs, which it finds by itself from the build (the runs of the
same branch from before that release was tagged); `--since <run>,<run>` names other
runs to compare with. Only rados runs, for now.

Then the AI judge is asked, for each group of jobs that failed the same way, whether
it is a known problem seen in many runs before, and how sure it is. A group needs no
person only if the judge is highly sure, every line it quotes is in the logs, the
tool's own triage placed it in the same problem without the AI, the problem was seen
in at least 3 earlier runs, one of them before the runs compared with, and its fix is
not in the build. Everything else is for a person, with why.

## Rules

- The judge costs the person money or quota, once for each group. Use the judge
  they named, or their config's (`qa_triage config` shows it). If they did not ask
  for AI, ask before running it; with `--judge none`, every failure is left for a
  person.
- Do not clear a failure yourself. You may add what you see in the logs, but only a
  person decides that a failure the tool left for them is not a regression.
- Never say the release is fine: say that the failures found are known problems.
  Tests that did not run, or did not fail, say nothing here.
- Post nothing. The drafts are for the person to post.

## Steps

1. Run `qa_triage release <run> -q`, with `--judge <agent>` if the person named one.
   It takes minutes, reads the job files over ssh (the Sepia VPN), and exits 0 if no
   failure needs a person, 1 if some do, and 2 on an error.
2. Read `~/.cache/qa_triage/runs/<run>/release-review.json`: `verdict`, then
   `groups`, each with `jobs`, `problem` (a tracker issue's number, or PR and a
   number), `new_since` (its jobs whose test the compared runs passed),
   `needs_a_person`, `why`, `seen_in_runs`, `seen_before`, and `ai` (the judge's
   `verdict`, `problem`, `confidence`, `doubts` and `summary`).
3. Tell the person the verdict first, then each group that needs them, the jobs new
   since the last release first: the jobs, the problem as a link
   (https://tracker.ceph.com/issues/<number>) or "new", and why it needs them. Then
   one line for the known problems that need no one.
4. Point them at `drafts/release-review.md`, the same in Markdown with links, for
   the release's QA tracker issue or its thread.

## Limits

- A job is compared with the compared runs by its test and its failure reason. A
  workunit's reason, such as `Command failed (workunit test mon/misc.sh)`, does not
  say which test case failed, so two different failures of one script look alike.
- Sightings are the runs people answered (the RADOS wiki and the tracker) and the
  runs triaged on this computer.
