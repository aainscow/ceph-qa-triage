# Running the core with a DB

The core is the code: `qa_triage`, `bug_scrub` and `triage_core`. What a site knows is
a DB: its configuration, its decision trees, its records and its snapshots. The core
runs with one DB at a time, and does not read the repository it was cloned from for
a library. [repositories.md](repositories.md) says why the two are apart; this page
says how to use and make a DB. Where this page and repositories.md differ, this page
is the one that is built.

## Which DB

In order, the first that is given:

1. `--db` on the command line.
2. `QA_TRIAGE_DB` (for `qa_triage`) or `BUG_SCRUB_DB` (for `bug_scrub`).
3. The `db` setting of the person's config file.
4. The upstream DB, `https://github.com/aainscow/qa-triage.git`.

`none` for any of them is no DB at all: the core's own defaults, and no library. A DB is

- a directory, used where it is; or
- a git URL, `url`, `url#branch`, or `url#branch:directory`, cloned into
  `<cache>/dbs/<name made from the URL>` the first time and brought up to date before
  each run (a clone with changes not shared yet is left as it is, as a library always
  was).

`qa_triage config` and the setup page say which DB is in use, and where it is.

## Layouts

The core reads a directory as one of three layouts:

| layout     | what it is                                                                   |
|------------|------------------------------------------------------------------------------|
| `db`       | has `qa-triage-db.yaml`; `library/` and `bug_scrub_library/` beside it      |
| `combined` | no config, but `library/` or `bug_scrub_library/`: today's `aainscow/qa-triage` |
| `library`  | `problems/`, `nodes/` and `labels/`: a qa_triage library alone               |

A DB may have only one of the two libraries. A tool that needs the one it lacks says so
and stops. `--library` (bug_scrub) and `--problems`, `--nodes` and `--labels`
(qa_triage) still name a part of their own.

## qa-triage-db.yaml

Every key is optional but `name`. What is left out is the core's default, which is
Ceph upstream's. A key the core does not know, or one of the wrong type, is refused,
with the file and the key named, before the tool does anything else. A person's own
settings override the keys that are defaults for them (`agents`), but never `private`
or `share_only`.

| key | meaning |
|-----|---------|
| `name` | the DB's name |
| `about` | one line of what it is, shown by `config` |
| `core.repo`, `core.branch` | the core this DB runs with; the launcher reads them |
| `core.needs` | the version of the core it needs, as `v1.261214123456`: the same major, this time or later. A core that does not satisfy it refuses to read anything else of the DB |
| `private` | `true`: nothing of the DB is sent to any remote host |
| `share_only` | host names the DB may be sent to, whatever the person's settings say |
| `agents.judge`, `.analyst`, `.summariser` | the AI agents (or a list of them) that qa_triage uses by default; the core's own default is none |
| `publish.branch` | the one branch lessons and answers are pushed to |
| `publish.data_only` | `push` (the default): straight to the branch; `pr`: even data is proposed as a pull request |
| `tracker.kind` | `redmine` (the default) or `jira` |
| `tracker.url`, `tracker.project`, `tracker.about` | the issue tracker's address, the project qa_triage files into, and how it is named to an AI agent |
| `runs.kind` | `teuthology` |
| `runs.pulpito`, `runs.archive` | where runs and their job files are |
| `runs.github` | the repository whose PRs are under test, as `owner/repo` |
| `runs.qa_project` | the tracker project of the runs' QA issues |
| `runs.wiki.url`, `.pages`, `.approved` | where the QA wiki is, the page of each base (`{base: Page}`), and the word its approved section is called |
| `scrub.lists` | `{name: query}` of the lists a scrub can be of: a Redmine list's URL, or JQL |
| `scrub.default` | the list a scrub is of when none is named |
| `scrub.releases` | `{list: release}` the release each list is of |
| `scrub.release_line` | the line of a snapshot that says that release |
| `scrub.statuses` | `{meaning: the site's status}`; a meaning left out is a status the scrub never proposes |
| `scrub.priorities`, `scrub.urgent` | the site's priorities, highest first, and the one an issue that needs a person now is raised to |
| `scrub.people` | `{account: name}` of the people who scrub |
| `scrub.fields` | the fields a scrub reads, which `bug_scrub check` looks for |
| `scrub.keep` | the fields a snapshot keeps; all that have a value if left out |
| `scrub.match_authors` | whether a PR's author is matched to the site's people (default: a Redmine's, yes; a Jira's, no) |
| `scrub.shared` | where a scrub is shared: `none`, a `URL#branch`, or `db` (the `scrubs` branch of the DB's own repository) |
| `scrub.agents` | the AI agents bug_scrub uses by default; if left out, `agents`. A list means the first |
| `paths.library`, `paths.scrub_library` | where the two libraries are, if not the default directories |

### A Jira

```yaml
name: example
core: {repo: https://git.example.com/core.git, branch: main, needs: v1.0}
tracker:
  kind: jira
  url: https://example.atlassian.net
  about: a Jira at example.atlassian.net
scrub:
  lists: {open: project = PROJ AND resolution = Unresolved}
  default: open
  statuses: {new: New, assigned: Assigned}
  priorities: [Blocker, Major, Minor]
  urgent: Blocker
  fields: [Target Version]
```

`bug_scrub check` says what the site has against what the DB says: whether the key
works, which priorities and statuses exist, whether each field is there, how many
issues each list has, and the first of the default list. The token is the person's: it
is pasted in `bug_scrub setup` (setting `jira_key_file`), never kept in a DB.

## Where a DB may be sent

`private: true`, or a `share_only` that names hosts, makes the core refuse any remote
whose host is not listed, before it fetches from it or pushes to it: a library's
remote, a shared scrub's place, a pull request. A path or a `file:` URL is always
allowed. `bug_scrub extract` checks the place first. The person's settings cannot
loosen it.

## The launcher

A DB keeps its own `qa_triage.sh` and `bug_scrub.sh`, each a copy of
[examples/db/launcher.sh](../examples/db/launcher.sh). It reads `core.repo` and
`core.branch` from `qa-triage-db.yaml` without Python (the file says the line format it
reads), clones the core into `${QA_TRIAGE_CORE:-~/.cache/qa_triage/core}` the first
time, pulls it quietly each run (a failed pull is said, and the core as it is runs),
sets `QA_TRIAGE_DB` and `BUG_SCRUB_DB` to the DB's own directory, and runs the core's
script of the same name. The core's own `qa_triage.sh` and `bug_scrub.sh` take `--db`
and the same two variables.

A failed pull is easy to miss, as the review's full screen covers the launcher's line. So
before the screen opens, qa_triage says so again if its checkout lacks commits that its
branch's upstream has (as last fetched: it fetches nothing itself), with how to see why
and update it, and waits for enter. `QA_TRIAGE_NO_UPDATE_CHECK=1` turns that off, for a
checkout kept behind on purpose.

## Checking a DB

```
$ qa_triage db check [DIR]
```

checks the config against the schema, then runs `qa_triage lint` and `bug_scrub verify`
on the DB, and exits non-zero on any problem. A DB's CI runs it against the core at the
branch its config names (the upstream DB's `.github/workflows/check.yml`).

## Versions

`python -m triage_core.version` prints the core's version, `v1.<YYMMDDHHMMSS>`: the
time (UTC) of the commit it runs. `--check-parent` exits non-zero unless HEAD's
version is later than HEAD^'s, which the core's CI asks of each push to main.
Both tools take `--version`.

## The example DB

[examples/db](../examples/db) is a small DB, `name: example`: the few nodes, records
and snapshots the tests need. The tests read it in place of any real library, and CI
runs `qa_triage db check examples/db` on it.
