---
name: qa-triage-run
description: Triage the failed and dead jobs of a Ceph teuthology run with qa_triage, and tell a person what failed and what to do about it. Use when someone asks what failed in a teuthology or pulpito run, or to triage, review or summarise a QA run.
---

# Triage a run

`qa_triage` is `src/script/qa_triage/qa_triage.sh` in a ceph clone, or `./qa_triage.sh`
in a clone of the qa-triage repository. Read its `AGENTS.md` once.

## Rules

- No AI unless the person asked for it: pass `--set judge=none` before the command
  name. Each call of the judge or the analyst costs the person money or quota.
- Post nothing, approve nothing, settle nothing, print no key. Drafts are for the
  person to post.

## Steps

1. Run `qa_triage --set judge=none run <run> -q`. Name the run by its pulpito URL,
   its name, its branch, or a tracker issue that links to it. It takes minutes. The
   job files are read over ssh on the archive's host, which needs the Sepia VPN:
   if the tool says the host does not answer, ask the person to connect it.
2. It prints a summary and where it wrote the run's output:
   `~/.cache/qa_triage/runs/<run>/`. `results.json` has one object per job (see
   AGENTS.md for its fields).
3. Check each result you pass on against the logs it cites (the
   qa-triage-check-result skill).
4. Tell the person, briefly, starting with what needs them:
   - new problems, which need a tracker issue (`verdict` `new`);
   - jobs a PR under test may have caused (`suspects`, `blamed`);
   - `ambiguous` and `seen-after-fix` results;
   - then the known problems, one line each: the tracker issue as a link, its title,
     and the jobs.
5. Point them at the drafts, which already have the links, rather than pasting
   them: `drafts/qa-tracker-comment.md` (for the run's QA tracker issue),
   `drafts/wiki.textile` (the RADOS wiki), `drafts/sighting-<id>.md` (a comment for
   each known problem's issue) and `drafts/records/` (new problems).

Do not paste `report.md`: it is the full account, for checking a result, and too
long for anyone to review.

## What the verdicts mean

`duplicate`: a record's log checks placed it. `probable-duplicate`: the judge or the
memory of people's answers placed it. `seen-after-fix`: a known problem whose fix is
in the build. `ambiguous`: several records matched. `new`: no known problem matched,
which does not mean no tracker issue exists.
