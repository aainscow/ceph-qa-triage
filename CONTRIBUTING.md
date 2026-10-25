# Adding and changing problem records

Anyone can add a record: a person, or an AI agent working for one. Every record is
checked the same way, against real jobs, before it is merged.

## A record

One YAML file per known problem in `problems/`, named `<tracker>-<short-name>.yaml`:

```yaml
id: "80986"                       # the tracker number
tracker: https://tracker.ceph.com/issues/80986
title: "LibRadosIoECPP test failure: Perf counter 'objecter.op_reply' has incorrect value after operate()"
kind: test                        # what needs fixing: product, test or infra
fixes:                            # optional
  - pr: https://github.com/ceph/ceph/pull/72234
    branch: main                  # also matches QA branches ending in -main
    fixed_in: v21.3.0-4449-g05a7656731   # the tracker's "Fixed In"; leave out while unmerged
match:                            # regexes over the job's pulpito data; all must match
  reason: 'workunit test rados/test\.sh'     # the failure reason
  # description: 'rados/singleton/.*all/test-crash'   # the job description
confirm:                          # all must find a line, in this order
  - file: teuthology.log          # path in the job's archive; * matches within a path part
    pattern: "Perf counter 'objecter\\.op_reply' has incorrect value"
deep:                             # optional; only with --deep (big daemon logs)
  - file: remote/*/log/ceph-osd.*.log.gz
    pattern: 'unstable write on shard, bouncing to primary'
exclude:                          # optional; any line found rules the record out
  - file: teuthology.log
    pattern: 'some line that means it is a different problem'
notes: |
  The cause, in a few sentences: what goes wrong, and how the logs show it.
examples:                         # jobs known to have this problem: run/job
  - skanta-2026-10-12_23:32:34-rados-wip-bharath20-testing-20261012.132505-main-distro-default-trial/631086
```

Patterns are Python regexes, searched one line at a time. Files ending in `.gz` are
decompressed.

## What makes a good record

- **The confirm checks show the cause, not the symptom.** "timeout expired in
  wait_for_all_osds_up" has many causes. 59079's record also needs the admin socket
  timeout that shows the deadlock. If the cause is only visible in a big daemon log,
  put a cheap check of `teuthology.log` in `confirm` and the daemon log check in `deep`.
- **The match keys are loose and the confirm checks are strict.** The match keys only
  decide which records to check, so a record should not miss jobs because a host or a
  number differs.
- **The notes explain the cause.** Judges read them to decide whether a job they
  are looking at has the same cause, and people read them to decide whether a match
  is right.
- **Every record has examples,** and `verify` must pass on all of them.

## Checking a record

```
qa_triage lint
qa_triage verify 80986
```

`verify` runs each example job through the decision graph with only that record,
and shows which match key or check failed. Archives on qa-proxy are deleted after a
while; when an example's archive is gone, replace it with a newer one.

## From a triage run

For each group of jobs the judge called new, `qa_triage run` writes a draft record to
`triage/<run>/drafts/records/`, with a match regex made from the failure reason and
any checks the judge suggested. To turn one into a record:

1. Find the cause in the logs, and find or file its tracker.
2. Fill in the TODOs, and replace the suggested checks if they show the symptom
   rather than the cause.
3. Move the file into `problems/` and run `verify`.

An AI agent can do steps 1 and 2 when asked. A person should read the checks before
the record is merged.

## From a doubted result

`qa_triage doubt` (see the README) has an agent change the records when a result
was wrong, and checks the change against every record's examples and every settled
job. A person still reviews the change before it is merged, like any other.

A settled job is kept in `labels/<run>.yaml`, with the colons of the run's name
changed to underscores:

```yaml
run: skanta-2026-10-12_23:32:34-rados-wip-bharath20-testing-20261012.132505-main-distro-default-trial
jobs:
  "631199":
    problem: "81136"     # the record it must match; null: no record may match it
    by: aainscow         # who doubted the result
    why: the reviewer says 81136
    summary: the analyst's one-line summary
    status: fail         # the job's pulpito data, so that it can be checked offline
    description: rados/singleton/{...}
    reason: Command failed (workunit test mon/mon-stretch-mode-5-mons-8-osds.sh) ...
```

`verify` checks the settled jobs as well as the examples. Unlike an example, a
settled job can say that no record may match it, which keeps a record from
creeping back onto a job with a different cause.
