---
name: qa-triage-check-result
description: Check a qa_triage result against the job's logs before relying on it, and question one that is wrong. Use before passing a qa_triage verdict on, or when a person doubts one.
---

# Check a result

`qa_triage` is `src/script/qa_triage/qa_triage.sh` in a ceph clone, or `./qa_triage.sh`
in a clone of the qa-triage repository.

Every result cites the log lines it was decided by, as `file:line` in the job's
archive: in `results.json` (`tree`, the judge's `evidence`) and in `report.md`.
Checking costs nothing.

## Look at the logs

- List the job's files: `qa_triage files <run>/<job> [glob]`.
- Show a job's result, and search its logs, without a full screen: pipe commands to
  the review, which reads them from stdin and stops at their end:

  ```
  printf 'show 2\ngrep 2 "FAILED assert" remote/*/log/ceph-osd.*.log.gz\n' |
      qa_triage --set judge=none review <run> --plain
  ```

  `N` is the job's number in the review's list (`summary` prints it); `help` lists
  the commands. `show`, `files`, `grep` and `prs` are free.

## A wrong result

1. Tell the person why, with the log lines that show it.
2. Only with their agreement, as it costs: `qa_triage doubt <run>/<job> --says
   <id>|new --why "<why>" --by "<you> for <them>"`. The analyst finds the cause and
   corrects the records or the tree; the change is checked against every job triaged
   before, and waits for the person's approval (`qa_triage pending`). Approve
   nothing yourself.
3. To say what a job is, as a person would: `qa_triage settle <run>/<job> <id>
   --why "<why>" --by "<you> for <them>" --unconfirmed`, so that a person confirms it.
