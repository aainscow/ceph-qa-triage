---
name: qa-triage-pr-runs
description: Find out whether a pull request's teuthology runs failed because of it, with qa_triage watch --prs, using no AI. Use when asked whether a PR broke anything in its QA or test runs.
---

# Did the PR break its runs

`qa_triage` is `src/script/qa_triage/qa_triage.sh` in a ceph clone, or `./qa_triage.sh`
in a clone of the qa-triage repository.

1. Run `qa_triage watch --plain --prs <number>[,<number>]`, or `--prs mine` for the
   PRs the person opened (this needs `gh` signed in). A PR's runs are those of the
   QA batches whose QA tracker lists it, and the person's own runs of a build that
   has its commits. `--user <name>` names the teuthology users whose runs are theirs.
2. For each failure, what to look at:
   - The base branch failed the same test the same way: the PR did not cause it.
   - A known problem that people see on the base branch: likely not the PR's.
   - `suspects`: the PR changes a file the job ran. It may be the PR's: a person
     should look.
   - A failure no known problem matched, that the base branch does not have: look at
     it first.
3. Tell the person, for each PR, the failures that may be its, with the jobs' links,
   and in one line the ones that are not. To look closer at one, see the
   qa-triage-check-result skill.
