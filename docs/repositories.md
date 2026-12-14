# The tool, and the databases it runs with

qa_triage and bug_scrub are one public tool (the core), run with a database (a DB):
a git repository that holds a configuration file, which says whose tool it is (their
tracker, runs, lists, people and AI defaults), and what the tool has learned (the
decision trees and the records). The core holds no site's data; a DB holds no code but
its tree's nodes.

| | Repository | Visibility | Who pushes |
|---|---|---|---|
| Core | `aainscow/ceph-qa-triage`, later `ceph/qa-triage` | public | reviewed PRs from anyone |
| Upstream DB | `aainscow/qa-triage` after the swap, later `ceph/qa-triage-db` | private for now | the pool (lessons), people's answers |
| A downstream DB | anyone's own, on their own host | as its owner chooses | its own people |

Anyone can make a downstream DB (`docs/db.md` says how). A feature a downstream DB
needs is made in the core, in public, configured by the DB: no DB carries code of its
own. What a DB holds stays in it: the core's code, tests and docs name no downstream
site, issue, person or query.

## The core

- `triage_core/`, `qa_triage/`, `bug_scrub/`, `qa_triage.sh`, `bug_scrub.sh`,
  `tests/`, `docs/`, `examples/`, `feature-requests/`.
- `examples/db/`: a small DB for the tests and the docs: a config, a few nodes,
  records, labels and snapshots, all from Ceph's public tracker and runs.
- What a downstream scrub of a Jira needs goes into `bug_scrub`, for any Jira a DB names:
  the site and its lists (JQL), releases, statuses, priorities, people and fields;
  `check`, `extract`, `verify`, `setup`; the AI defaults; and sharing a scrub only
  where the DB allows. A downstream scrub is then `bug_scrub --db <its DB>`, with no
  code of its own.
- CI: the tests and lint, against `examples/db`.
- The history: the code's own, from `aainscow/qa-triage` (`git filter-repo` keeping the
  code's paths), so every author's commits stay theirs; the pool's lessons, which touch
  only the library, are not in it.

## A DB

```
qa-triage-db.yaml        the configuration (below)
library/                 qa_triage's tree (nodes/), records (problems/), labels/,
                         memory/, paths/, scripts/, precision.yaml, tree-stats.yaml
bug_scrub_library/       bug_scrub's tree (nodes/) and the snapshots its nodes cite
qa_triage.sh, bug_scrub.sh   launchers: fetch the core, run it with this DB
.github/workflows/       check (the core's lint and verify over this DB), automerge
```

A DB may leave out either library: one that only scrubs issues has only
`bug_scrub_library/`.

### qa-triage-db.yaml

Every key is optional but `name`; what a DB leaves out is the core's default, which is
Ceph upstream's (the core is Ceph's tool). A person's own settings
(`~/.config/qa_triage/config.yaml`, `~/.config/bug_scrub/...`) override the DB's, but
not `private` and `share_only`.

```yaml
name: ceph                        # the cache keeps each DB apart by it
about: Ceph's teuthology runs, and its issues on tracker.ceph.com
core:                             # the core this DB runs with
  repo: https://github.com/aainscow/ceph-qa-triage.git
  branch: main
  needs: v1.261214123456          # the core it needs: this major, this time or later
private: false                    # true: nothing of this DB's is sent anywhere
share_only: []                    #   but these hosts (shared scrubs, lessons, PRs)
agents:                           # the defaults for whoever runs with this DB
  judge: none
  analyst: none
  summariser: none
publish:                          # where lessons and answers go
  branch: main
  data_only: push                 # push: straight to it; pr: even data is a PR
tracker:                          # issues: redmine or jira
  kind: redmine
  url: https://tracker.ceph.com
  project: rados
runs:                             # qa_triage
  kind: teuthology
  pulpito: https://pulpito.ceph.com
  archive: https://qa-proxy.ceph.com/teuthology
  github: ceph/ceph               # the PRs under test
  qa_project: ...                 # the QA tracker issues of runs
  wiki: {url: ..., pages: {...}, approved: Rados approved}
scrub:                            # bug_scrub
  lists: {rados: <a tracker query or JQL>}
  default: rados
  releases: {}                    # {list: the release it is of}
  statuses: {}                    # {meaning: the site's name}, as bug_scrub.profile
  priorities: []
  urgent: ''
  people: {}                      # {account: name}
  fields: []                      # the fields a scrub reads, for check
  shared: none                    # where the scrub is shared: a git URL#branch
```

A downstream DB names its own tracker (a Jira, say), lists, releases, statuses,
priorities and people, the AI agents its people use by default, and, if its data is
its owner's alone, `private: true` with `share_only` its own git host.

## Where the build differs from this plan

[db.md](db.md) says what is built; where the two differ it wins. The differences:

- The DB whose launcher started the core is not a separate step: the launcher sets
  `QA_TRIAGE_DB` and `BUG_SCRUB_DB`, which come after `--db` and before the setting.
- `publish.data_only` defaults to `push`, as lessons are shared today; `pr` makes even
  data a pull request. `publish.branch` is enforced only when a DB says it.
- `scrub.agents` is the agents bug_scrub uses by default, so that one DB can keep
  qa_triage's judge at none and bug_scrub's at an agent; it falls back to `agents`.
- `paths.library` and `paths.scrub_library` say where the libraries are, and
  `runs.wiki.pages` is `{base: Page}`, overriding the base's name in capitals.
- `scrub.shared` may be `db`: the `scrubs` branch of the DB's own repository.
- `qa_triage db check [DIR]` is what a DB's CI runs: schema, lint and bug_scrub verify.
- Site values are read through `triage_core/places.py` and `bug_scrub/site.py`, when
  they are used, never as constants made at import, which would be read before the DB
  is chosen.

## How the core finds its DB

`--db`, else `QA_TRIAGE_DB` (or `BUG_SCRUB_DB`), else the person's `db` setting, else
the DB whose launcher started it, else the core's default (the upstream DB). A DB is a
directory or a git URL; a URL is cloned into `<cache>/dbs/<name>` and pulled before each
run, as the library is now. A directory with no `qa-triage-db.yaml` but `problems/`,
`nodes/` and `labels/` is read as a library alone, as the `db` setting is today.

### Versions

The core's version is `v<major>.<YYMMDDHHMMSS>`, such as `v1.261214123456`: its major
version, then the time (UTC) of the commit it runs, HEAD's committer date. Every commit
has a version of its own, and a later one is larger. As a Python package version it is
`1.261214123456`, which PEP 440 takes as it is; outside a git checkout, the version is
stamped when the package is built.

The major is set by hand (`triage_core/version.py`) and changes only when a new core
cannot read a DB written for the old one: the configuration's meaning, a DB's layout or
the nodes' API changed. Nodes keep importing `qa_triage.tree.*` and `bug_scrub.tree.*`,
which, within a major, the core keeps working.

A DB says the core it needs, as `core.needs`. A core runs it if it has the same major
and a time no earlier; otherwise it refuses before reading anything, and says what to do:
update the core, or, for a core of a newer major, move the DB to it. A commit's time can
go back (a clock, a rebase), so the core's CI fails a change to main whose version is
not later than its parent's.

## The move: prepared aside, then one quick swap

Until the swap, nothing anyone uses changes: `aainscow/qa-triage`, ceph/ceph
[#73070](https://github.com/ceph/ceph/pull/73070) and any downstream DB stay as they are,
and the pool keeps pushing lessons to `aainscow/qa-triage`. Everything new is local, or
in public repositories nobody uses yet, which anyone can read and comment on:

- `aainscow/ceph-qa-triage`: the core (public; its README says it is not in use yet).
- `aainscow/ceph-qa-triage-db`: a preview of the upstream DB, as the swap will make
  it: the config, the launchers, the workflows and a copy of today's library (the
  library has been public in `aainscow/qa-triage-public` since November).
- Local only: the upstream DB's swap commit, the wrapper's change for #73070, and the
  first downstream DB (a downstream DB's data stays on its owner's host).

The core already runs with today's `aainscow/qa-triage` before the swap: the `db`
setting `git@github.com:aainscow/qa-triage.git#main:library` names its library in the
old layout, so anyone can try the core against the live library early.

### Preparing (no one is affected)

1. **The core repository** (done): the code's history from `aainscow/qa-triage`
   (`git filter-repo` keeping the code's paths, every author kept), scanned (keys,
   downstream names), pushed private; public once its commit emails are settled.
2. **The core's work** (from a spec, reviewed): the DB loader and the config; the site
   values read from it (about 30 places in 25 files); a Jira scrub's site, lists and
   sharing in `bug_scrub`; the agent defaults; the `share_only` guard; `examples/db` and the 8 test
   files that read the in-repo library; the docs (README, AGENTS.md, CONTRIBUTING,
   this file, `docs/db.md`).
3. **The upstream DB's preview** in `aainscow/ceph-qa-triage-db`, and the swap as a
   script, tried on scratch clones of `aainscow/qa-triage` until it is dull.
4. **#73070's wrapper** (clones the core over https with no key, which clones the DB),
   on a local branch.
5. **The first downstream DB**, in a local clone of its owner's repository: its
   configuration, its tree and snapshots, and a launcher of the core; no code of its own.

### The swap (minutes, on an agreed day)

1. Pause the wiki watch and training; tell the pool.
2. Run the swap script on `aainscow/qa-triage` main: one commit removes the code and
   adds the config, the launchers, the README, CONTRIBUTING (records and tree only) and
   the workflows (the automerge gains its check of the PR author: OWNER, MEMBER or
   COLLABORATOR). An old clone's next `git pull` (the wrapper's self-update) brings the
   launchers, which fetch the core: `./qa_triage.sh` and `./bug_scrub.sh` keep working.
3. Push #73070's wrapper, and the downstream DB to its own host.
4. Point the training scripts, the status script and the PR watch at the new layout;
   restart the watch. Archive the preview repository.
5. **Later**: the transfers to the ceph org (GitHub redirects the old URLs); the
   upstream DB made public; the lab's site of the records.

## What stays where (checks)

- The core: no downstream site's name, address, query, issue or account id, in its
  tree or its history. A test checks for those of the downstream DBs it knows of.
- A downstream DB is never pushed to a host its `share_only` does not list; the core
  refuses before it sends anything.
- The upstream DB's automerge merges only its collaborators' data-only PRs.
