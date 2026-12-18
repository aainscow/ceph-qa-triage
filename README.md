# qa_triage

> This repository is the core of qa_triage and bug_scrub: the code alone, public. Each
> site's configuration, decision trees and records are in a database (a DB) of its own;
> Ceph's upstream DB is [aainscow/qa-triage](https://github.com/aainscow/qa-triage),
> which fetches this core when it runs. [docs/repositories.md](docs/repositories.md)
> says what is where; comments are welcome as issues here.

The original idea for this tool is Gordon's ([hutchig](https://github.com/hutchig)): a
decision tree that explains how each job failed, with records of the known problems
laid out at its leaves.

Triage the failed jobs of a Ceph [teuthology](https://github.com/ceph/teuthology) QA
run: find the ones that are already-known problems, and hand the rest to a person
with the evidence gathered and a draft tracker comment ready.

## Quick start

This repository, the core, is public. The upstream DB it runs with,
[aainscow/qa-triage](https://github.com/aainscow/qa-triage), is private: ask its owner
to add you as a collaborator. The sepia VPN is the fastest way to
get the job files, but you can do without it: `--archive https` (or choosing https on
the setup page) reads them from qa-proxy instead, which is enough for most runs. On a
machine that has the archive mounted, `--archive /a` (or `/a` on the setup page) reads
them in place, with no ssh. In a
ceph clone, run these once:

```
$ git fetch https://github.com/ceph/ceph.git pull/73070/head
$ git restore --source=FETCH_HEAD --worktree -- src/script/qa_triage
$ ln -s $PWD/src/script/qa_triage/qa_triage.sh ~/bin/qa_triage
```

Then:

1. Run `qa_triage https://pulpito.ceph.com/<run>/` to open the run on a full screen.
   The first time, the setup page comes first. Its defaults, which use no AI, are
   fine.
2. The run's failed and dead jobs appear in the list as they are triaged, in groups
   that failed the same way. Use ↑ ↓ to choose a group, and press enter to see what
   was found for it, with the log lines.
3. Press `c` to see the comment for the run's QA tracker, `w` for its section of the
   RADOS wiki, and `y` to copy it. Press `i` to update the tracker about a group; it
   shows you what it will post first. When you are done, press `W` to go through the
   rest step by step. It asks before each post: changes to the library that you kept
   but have not pushed yet (each in turn, to push or drop), new tracker issues (their
   forms are opened, filled in, for you to create), comments on known issues and on the
   PRs that caused failures, the wiki section
   (copied for you to paste), "Rados approved" on the PRs, and the QA tracker. If a
   step needs a key you have not given, it shows how to make one, or lets you do the
   step by hand. If a change you kept could not be pushed, the line above the keys
   says so; press `A` to push it then, without waiting until you are done.
4. `qa_triage watch` shows the week's `rados` runs of main together, with the
   commonest failures first. `qa_triage watch --prs mine` shows the runs of your PRs.
   Press `←` to go to the pane of runs.
5. Press `?` to list every key and `q` to quit. The keys marked "costs AI" ask an
   agent, if you have chosen one. Press `o` to open the setup page again.

The rest of this page and [the guide](docs/guide.md) cover the command line, the AI
agents and what the tool learns.

Most failures in a QA run are problems someone has already seen and filed. The tool
explains each failure with a tree of questions, such as which daemon crashed, on what
assert, and called from where. It then looks the explanation up in its records of
known problems. Neither step uses AI, and every result cites the log lines it was
decided by. An AI judge, if you choose one, is asked only about failures the tree and
the records could not match, once per distinct failure. An AI analyst, if you choose
one, teaches the tree and the records, so that the tool decides such failures by
itself from then on.

It is not tied to any AI agent or company. The judge and the analyst are whatever
agents you choose, from the command line of a coding agent to a local model (see
[Agents and config](docs/guide.md#agents-and-config)), or none at all.

- **This page:** how to start, and the everyday commands.
- **[The user guide](docs/guide.md):** every command, setting and key.
- **[How qa_triage works](docs/design.md):** the tree, the records, the checks,
  how it learns and shares what it learns, and why.
- **[AGENTS.md](AGENTS.md):** for an AI agent that uses or works on the tool;
  `qa_triage skills` gives such an agent recipes for the common tasks.
- **[CONTRIBUTING.md](CONTRIBUTING.md):** adding problem records and tree nodes.
- **[bug_scrub](#bug_scrub-scrubbing-the-tracker):** a second tool, built the same way,
  for the bug scrub of tracker.ceph.com.

## Getting started

You need Python 3.9 or later, git, and ssh access to a host that has the teuthology
archive (`trial200` by default), which needs the sepia VPN. This repository, the core,
is public. The upstream DB it runs with,
[aainscow/qa-triage](https://github.com/aainscow/qa-triage), is private, so ask its
owner to add you as a collaborator.

Until ceph/ceph#73070 is merged, the commands in the [quick start](#quick-start) take
the script from the pull request. They leave your ceph clone's branch as it is, with
the script's files untracked. Then give qa_triage a run:

```
$ qa_triage https://pulpito.ceph.com/<run>/
```

The first time, the script clones the upstream DB into `src/script/qa_triage/qa-triage/`,
and the DB's launcher clones this repository, the core, into `~/.cache/qa_triage/core`.
Then it makes its own Python environment and opens a setup page where you choose the
settings. After that, it brings both up to date each time it starts. You can name a
run by its pulpito URL, its name, its branch, or a tracker issue that points at it.

## Reviewing a run

The review opens straight away. In the background, the tree and the records work
through the run's failed and dead jobs at no cost, and each group of jobs that failed
the same way appears in the list as soon as it is decided. When they finish, the
screen offers to ask the judge about any groups they could not decide.

| Key | What it does | Costs AI |
|---|---|---|
| ↑ ↓, enter | Move between groups; open one to see what was found, and the log lines behind it | |
| `v` | Walk through the group one step at a time, with the log lines each step rests on open beside it. The logs are read on trial200; nothing is downloaded. In the viewer you can search, filter, wrap and jump to a line, open the line in your own viewer (`e`), or start an agent of yours beside the review to argue a step with (`a`, costs AI) | |
| `T` | Show, on the right, the tracker issue the group is placed in, as bug_scrub shows one: its fields, description, history, and its PRs with whether each is merged. tab gives it the keys, to scroll it; `T` hides it again. It needs a terminal at least 120 columns wide | |
| `w` | Show the run's section for the RADOS wiki, ready to paste | |
| `c` | Show the comment for the run's QA tracker | |
| `p` | List the PRs the run tests, and which groups ran code they changed | |
| `s` | Sort the list: by group (as it opens), or a row for each job, by job number or by the test it ran | |
| `i` | Tell people about this group: comment on its tracker issue or on the PR that caused it, or file a new issue. You see exactly what will be posted first | |
| `I` | Comment on every known tracker issue the run hit, listing its jobs as `/a/` paths | |
| `P` | Post "Rados approved" on the PRs the run tests that did not cause a failure | |
| space | Tick the group to show that you agree with its result. The list shows `[✓]`, and the line under the run counts the ticks so you can see how far you have got. The tick is cleared if the group's result changes | |
| `+`, `-` | Show the group's jobs, one row each with its own tick, or hide them. Ticking the group ticks all its jobs. The group shows `[✓]` once every job is ticked, and `[-]` while only some are | |
| `W` | Wrap up the run once every group is ticked. It steps you through filing issues, commenting, the wiki section and approvals, and asks before each post | |
| `j` | Ask the judge about this group | yes |
| `u` | Ask the judge about every group it has not seen yet | yes |
| `l` | Have the analyst teach the tool to recognise this failure by itself | yes |
| `d` | Ask the analyst whether this group's result is right, then accept or discuss its answer | yes |
| `t` | Talk about this group with the analyst | yes |
| `A` | Review the analyst's changes that are waiting for your approval | |
| `o` | Choose the analyst, change the settings, or give the keys of this screen other keys | |
| `x` | Stop the agent that is working | |
| `?`, `q` | List every key; quit | |

You can give any of these other keys, with `o` or the `keys` setting (see the
[guide](docs/guide.md#the-screen)).

Everything the agents said, and what it cost, is saved. If you open the same run
again, you carry on where you left off, without paying for anything twice.

## Approving what the tool learns

When the analyst learns from a group, its change to the records or the tree is kept
only if it passes the tool's checks against every job triaged before, and only with
your approval. As soon as a change is ready, a box asks about it. It shows what
failed, as the analyst found it; what the change does; and a commit where you can
inspect the code:

```
$ git -C <library> show <commit>
```

If you keep it, it is checked again and pushed to the shared library for everyone's
runs. If others changed the library in the meantime, your change is made again on top
of theirs, keeping both: the jobs either side added to a record, and whatever only one
side changed. If it then fails a check, or both sides changed the same thing, the
screen says which, and offers to have the analyst make the change again for the
library as it is now (this costs AI). If you reject it, it is set aside. When the
review opens, it offers to go through any changes that are already waiting. Press `A`
to do this at any time, or run `qa_triage pending` to list them.

## Watching several runs

To see the commonest failures across several runs at once, as whoever watches the QA
runs does, name the runs, or let qa_triage find the `rados` runs of main and of the QA
batches for main between two dates (by default, the last week):

```
$ qa_triage watch <run> <run> <run>            # these runs
$ qa_triage watch                              # the runs it watched last, or the week's
$ qa_triage watch --since 10-20 --until 10-31  # the runs of those days
$ qa_triage watch --prs mine                   # the runs of your PRs, of any suite
```

With `--prs`, the runs are those that test the PRs: the QA batches whose QA tracker
lists them, plus your own runs, or anyone's runs of the PR's branch, whose build
contains the PR (merged in, as its commits, or as commits that name it, as a squash
of a PR does). See [the guide](docs/guide.md#watching-the-runs-of-your-prs).

It opens a screen with a pane down the left. At the top of the pane is a summary of
the runs, followed by each run, newest first, with the progress of its triage. The
summary lists the failures of all the runs together, with those seen in the most runs
first. For each one it says whether it is a known problem, one seen again after its
fix, or new, and whether main has it too. Press `→` to go to a failure in its run,
which is a whole review with all its keys. Under the chosen run, the pane shows the PRs
it tests. The runs share the AI: the judge and the analyst take turns, with a limited
number working at once across all the runs. A group waiting for a turn is marked `…`,
and one that is working turns. Press `←` to go back to the pane, `F` to find the runs
again and `D` to change the dates. Drag the pane's edge, or the line under a list, to
resize them, and press `R` to hide the pane or show it again. Until you ask an agent in
a run, it triages with the tree and the records alone, using no AI. `--plain` prints the
list instead.

To review all the runs of a QA batch at once, give `qa_triage review` its branch or its
QA tracker issue and choose all of them. That opens this screen with the batch's runs of
your suite (`rados`, or `--suite`), and lists the others as left out. `X` ignores a run
that is not valid, and `X` again counts it. `W`, in a run or on the summary, finishes
the runs of the QA tracker together once every run that is not ignored is done, and
until then says which are left. It first names the runs it will finish and those it
leaves out as ignored. Then each update is made once, with the jobs of every run: one
tracker issue for each new failure, one comment on each known issue and on each PR
found to cause a failure, one wiki section, "Rados approved" on each PR, and the
approval on the QA tracker. An ignored run's jobs are in none of it, and nothing
already posted is posted again.

## Without the screen

```
$ qa_triage run <run> --judge <agent>       # triage a run in one go
21 jobs: 11 duplicate, 10 new
Report: ~/.cache/qa_triage/runs/<run>/report.md
Drafts: ~/.cache/qa_triage/runs/<run>/drafts/
$ qa_triage release <run> --judge <agent>   # which failures of a release run may be
                                             # regressions, for a person to review
$ qa_triage open <run>/<job> teuthology.log:1234   # a cited line, in your editor
$ qa_triage doubt <run>/<job> --says 81136 --why "the reviewer says 81136"
$ qa_triage settle <run>/<job> 81136 --why "the OSD log shows it"
$ qa_triage pending                          # the changes that wait for approval, or to be pushed
$ qa_triage setup                            # choose the agents and keys again
```

The verdicts are `duplicate` (a record's checks placed it), `probable-duplicate` (the
judge placed it, with quotes that were found in the logs), `seen-after-fix` (a known
problem whose fix is in the build), `ambiguous` (several records matched) and `new`.
The output of each run (the report, the drafts and `results.json`) is in
`~/.cache/qa_triage/runs/<run>/`. See [Output](docs/guide.md#output).

Nothing is posted anywhere unless you say so. The tool writes a report and drafts for
you to check and post, and files a tracker issue only when you ask it to.

## Choosing AI agents

You don't need one. With no agent, the tree and the records work alone. The setup
page (`qa_triage setup`, or `o` in a review) lists the agents installed here and
keeps their keys in files only you can read.

- The **judge** is asked often, about one job per group, so a quick, cheap one is
  best. You can give several; each is asked only when the one before it is unsure.
- The **analyst** reads the logs itself and writes what every later run uses, so a
  strong one is worth the cost. By default it is the judge's agent.

The providers are the command lines of Bob Shell, Claude Code and goose, a model
served by Ollama, any OpenAI-compatible API, or any command that reads a prompt and
prints an answer. See [Providers](docs/guide.md#providers) and
[Keys](docs/guide.md#keys).

## bug_scrub: scrubbing the tracker

bug_scrub does for a bug scrub of tracker.ceph.com what qa_triage does for a QA run.
It is an assistant for the person who runs the scrub. It walks through the issues
updated since the last scrub, as the RADOS scrub does
([its process](https://pad.ceph.com/p/bug_scrub_brainstorm)). For each issue it
prepares the comment and the field changes, and shows what each rests on so you can
check it, then sends them once you say yes. An issue a person related as a duplicate,
but left open, gets its status moved to Duplicate; one that only looks like another
issue (the same assert, say) is noted for you to look at, and nothing is changed. It
reads every open issue of a project (RADOS's by default). It also keeps a few tags on
them that say what matters most: the issues teuthology sees most, those that report
data corruption, those many others duplicate, and new reports from new people. It is built on the same framework,
`triage_core`, which this repository shares between the two tools. A tree of questions
in Python decides with no AI, an AI summarises or judges an issue only when you ask it,
and an analyst teaches the tree under the same checks and with your approval.

### The scrub's walk

The review opens on the scrub. It lists the issues updated since the last scrub, in
the order the scrub takes them. Those that need a person now come first: a bug that
reports data corruption, or a newly filed Urgent issue (`⚑`). Then come the rest by
priority (Urgent, High, Normal, Low), the last updated first. For each issue, the pane
below the list gives the scrub's steps:

1. **Its latest update**: who said what last, and whether it was at the last scrub
   (for example Radek's "Went into QA.").
2. **Where its PR is**, from GitHub and the QA tracker. A PR can be a draft, waiting
   for review, with changes requested, approved but not labelled `needs-qa`, waiting to
   go into a QA batch, or in a batch (its QA Run issue says whether it is testing,
   waits for approval, needs a rerun or was approved). It can also be RADOS approved,
   or have merge conflicts.
3. **The comment to leave**, in the scrub's words, such as "PR is waiting for QA
   approval."
4. **Its fields**. The status should be Fix Under Review while a PR is open. A PR that
   only a comment links to should be in the Pull request ID field, preferring the PR
   whose description links back to the issue. The assignee should be whoever wrote the
   PR, matched from GitHub to their name on the tracker.

`u` sends all of it at once, after you have seen the whole request, and moves on to the
next issue. Every change is shown with why it is suggested, on the right, where you can
change any field first.

The last scrub's day is found from the issues themselves. It is the last day the
scrub's people (Laura Flores, Kamoltat Sirivadhna and Radoslaw Zarzynski) changed or
commented on five or more of them, or the day issues were last tagged
`scrubbed-<day>`. The headline says which day and why. `D` changes it, and so which
issues the walk goes through, at once; what the scrub says was seen in teuthology or
filed since the last scrub stays as of the day it was scrubbed with, until `r` scrubs
the list again as of yours. `--since` on the command line scrubs the list again as of
the day it gives, however long ago: `--since 2026-11-04` walks through a month of the
default list, `rados` (`rados-recent` holds only three weeks).

An issue from teuthology that nobody owns is given to a developer on the team who knows
the code it failed in. That code is the file of a failed assert, the files of the
functions in its backtrace, or the scripts and workunits it ran. The team is the
authors of the core PRs merged in the last 90 days. bug_scrub reads who committed most
to that code on main in the last year, and spreads such issues among them, so they do
not all go to one person.

### The tags it keeps

bug_scrub keeps these in the tracker's own Tags (the ones its lists filter by), and
plans the changes at each scrub. `T` in the review, or `bug_scrub tags --send`, sends
them all at once, after you have seen them and said yes. Each is an update that only
tags its issue, keeps its other tags, and mails no one.

| Tag | On |
|---|---|
| `teuthology-top-10` | The ten open issues seen in the most QA runs in the last four weeks. It is added to them, and taken off any other issue, so that exactly ten have it |
| `data-integrity` | A bug whose subject or description reports data corruption or loss |
| `many-duplicates` | An issue that three or more issues are related to as duplicates |
| `new-reporter` | A new issue from someone who has reported two issues or fewer |

A QA run counts as a sighting if it is a QA batch's (`wip-<someone>-testing-…`) or a
release branch's, as the nightlies are, and it is linked in a comment or qa_triage settled
a job of it in the issue. Someone's run of their own branch does not count. bug_scrub only
adds the last three tags, as a person may have put them on. It takes off only the hit list's.

### What it says of each issue

The tree answers six questions:

- **What does it need first?** A bug that reports data corruption or loss needs a
  person now, as does a newly filed Urgent issue: one still New, or filed since the last
  scrub. Otherwise it goes by status: a new issue nobody owns needs triage; a fix
  that merged while the issue did not move on, or a fix closed without merging, needs
  a look; an answer to Need More Info needs reading; and so on.
- **Was it seen in teuthology since the last scrub?** Then it needs a "Bump up" comment,
  as the RADOS scrub's people leave, which keeps it on the list of recent issues.
- **Does another issue report the same failure?** It searches the tracker for the
  issue's assert, abort message or `TEST_` function.
- **Are its fields and its PRs in order?** A PR that does not link back to the issue,
  a PR linked in the comments but not in the Pull request ID field, a bug with a fix
  and an empty Backport field, a fix with nobody assigned, or an issue assigned to
  someone other than whoever wrote its PR. It names who should put it right.
- **Where is its PR?** As the scrub's walk says, with the comment that says so.
- **Who could own it?** For an issue from teuthology that nobody owns: those on the
  team who committed most to the code it names.

A new issue (made in the last three weeks) that nobody owns and that has no PR also gets
a suggested owner: one of the active developers in its area, by the PRs they merged, if
the code it names did not say. The issue goes to whoever this scrub has given the
fewest issues so far, then to whoever has the fewest open issues, so new issues are
spread out and do not all go to one person.

An AI summary of an issue, when you ask for one, says what the defect is, which area it
is in, how serious it looks, how often it is seen and whether it looks like a recent
regression. It is shown first in the issue's details. bug_scrub gives the AI its own
counts of sightings and duplicates, so that it does not guess them. Each summary is kept
until the issue changes.

### What fails the most QA batches

The *hitters* are the issues that keep QA runs from going green: those that failed the
most QA batches in the last four weeks, whatever their project. In the review, one row at
the top stands for them, and `+` lists the first ten. `run` prints them after the list,
and `bug_scrub hitters` alone, without a scrub:

```
$ ./bug_scrub.sh hitters                       # the last four weeks' RADOS batches
$ ./bug_scrub.sh hitters --branch umbrella     # only umbrella's
$ ./bug_scrub.sh hitters --since 2026-11-01    # further back
$ ./bug_scrub.sh hitters --again               # those read last, reading nothing
```

For each it says how many of the batches it failed, in all and on each branch, whether that
is more than the fortnight before, how many jobs, when it was first and last seen, its
project, status and owner, and its fix PRs. A batch counts once, whatever its reruns, and
however many of its jobs failed. An issue whose fix is in main, but which still fails a
stable branch, says which backport is missing, or where it is.

The batches are those the RADOS team has reviewed on its
[wiki](https://tracker.ceph.com/projects/rados/wiki/MAIN), which your tracker key reads.
What qa_triage settled, and the jobs that an issue's comments link to, are counted too; a
batch that only those name is said to be *not reviewed yet*, and is not in the rates.
Without a key, those are all there is. As the wiki needs a key, what was read stays in your
own cache, and is not part of a scrub you share.

### Starting it

From a clone of the DB, whose `bug_scrub.sh` fetches the core as its `qa_triage.sh`
does (or from the ceph clone's script directory, in its `qa-triage/`):

```
$ ./bug_scrub.sh                 # review every open RADOS issue
$ ./bug_scrub.sh rados-recent    # only those updated in the last three weeks
$ ./bug_scrub.sh review --since 2026-11-04   # walk through what was updated since then
$ ./bug_scrub.sh <list>          # review another list: its URL on the tracker
$ ln -s $PWD/bug_scrub.sh ~/bin/bug_scrub
```

The first time, it makes its own Python environment. `./bug_scrub.sh` alone, at a
terminal, then opens its settings (the AI agents and your keys; `q` goes on), and asks
before it reads a list it has not read before. Without a terminal it prints its help.
Reading a list reads every issue of it, the PRs they name or link to, and the QA
batches the open PRs are in, which takes several minutes (about 10 for RADOS's 1,300). After that it opens at once on the last
scrub of the list; `r` in the review reads them again. `--since 2026-11-25` gives the
last scrub's day, if the issues do not say it, or to walk through more than the week
since: the list is scrubbed again, as of that day.
A scrub reads again only the issues updated in the last three weeks, and those whose
snapshot is more than a week old, or of another last scrub's day. The list is any list
of issues as the tracker shows it: paste the URL of its page, with its filters.

A scrub with several people can be split among them by issue number. With four people,
each runs `./bug_scrub.sh --shard K/4`, K being 1, 2, 3 or 4, and sees every fourth
issue: those whose number leaves K - 1 when divided by 4. As the number alone decides,
nobody has to read the list at the same moment as the others, and each person sends their
own changes. Each person's tool still reads the whole list, so the teuthology top ten,
and which developer is given each issue nobody owns, come from the whole list for
everyone. `T` sends only the tag changes of your own shard's issues. `K` in the review
changes your shard, reading nothing, and the review keeps it for next time.

### A scrub shared among its people

A bug scrub that lasts several meetings can be read once, at its start, and shared
through git, so that everyone works on the same list as of the same moment. One person
reads the list and pushes it:

```
$ ./bug_scrub.sh extract rados --push
```

It reads the list as `run` does (the tracker with no key, so only what anyone can read
there) and commits `rados/` to the `scrubs` branch of the DB (the `shared` setting, which
the DB's `qa-triage-db.yaml` sets to the DB itself): `scrub.json`, the
snapshot of each issue, all text, and the team that issues nobody owns are spread
among; `--since DAY` gives the last scrub's day for everyone. The tool keeps its own
clone of that branch in its cache, so nobody sets anything up; pushing needs write
access to the repository. Everyone's review then pulls it and opens that scrub at once,
reading nothing from the tracker, and says how old it is. Its shards are equal parts,
give or take one issue, as everyone has the same list: `--shard 2/4` or `K`, and
switching shard reads nothing. `r` pulls the scrub again. What each person agrees,
says and sends stays in their own cache, so a meeting can stop and pick up where it
was.

Until a list has been extracted and pushed, the review reads the tracker, as before;
`--fresh` or `--since` read it for you alone at any time. The setting `shared` (`bug_scrub
setup`, `--shared`, or `BUG_SCRUB_SHARED`) names another repository's `URL#branch`, a
clone you keep yourself, or none.

### The review

The screen lays out the issues as qa_triage lays out jobs. It opens on the scrub's
walk (above), and then the issues not updated since the last scrub, in groups by what
they need. `s` orders them by tags instead: first the teuthology top ten, by rank, then
the data integrity bugs, the issues with many duplicates and the new reporters' issues,
then the issues updated in the last three weeks, then the rest. Each row has flags:

- `⚑`: newly filed as Urgent, for a person to look at now;
- `★7`: in the top ten, seen in 7 QA runs in four weeks;
- `!!`: data integrity;
- `×5`: five issues duplicate it;
- `+new`: a new reporter;
- `S:crit`, `S:high`, `R?`: what an AI summary said of how serious it is, and whether it
  looks like a regression.

`s` sorts the list otherwise. Below the list are the issue's details: the scrub's
steps for it, its AI summary, what is known of it, and what the tree found. On a screen at least 110 columns wide,
the issue itself is on the right, as the tracker shows it. That pane has its fields,
its description, its comments (each open, as on the website), its history (each entry
folded to a line), both newest first, and its PRs. The lines the tree read are marked `▶`. What is to be
sent is marked `⇒` in green: what the tree recommends, at the top and beside each field
it would change. Every field you can change has enter on it: give the keys to the pane
with tab, then press enter on the field, and say what it should be.

| Key | What it does | Costs AI |
|---|---|---|
| ↑ ↓, enter | Move between groups and issues; open a group, or show an issue's details | |
| `+`, `-` | Open a group into its issues, or close it | |
| tab | Give the keys to the details, then to the issue on the right, then back to the list. On the right, enter changes the field it is on, or opens or closes a comment or an entry of the history | |
| `e` | Change a field of what is to be sent, from a list of the issue's fields, as enter on the right does; or go back to what the tree recommends | |
| `u` | Send what is to be sent of the issue: what the tree recommends, as you changed it. You see the whole request before anything is sent. Then the next issue is chosen | |
| `D` | Change the day of the last scrub, and so which issues the walk goes through; `r` then scrubs again as of it | |
| `T` | Send the tag changes the scrub plans, all at once, after you see the list | |
| space | Agree with what the tree says, for the issue or the whole group. The list shows `[✓]` | |
| `d` | Say what the issue needs instead, and why. The list shows `[✗]`, and the tool learns from it | |
| `W` | Tag every issue you agreed with as `scrubbed-<day>`, in one go, after you see the list. No one is mailed about it | |
| `o`, `p` | Open the issue, or its PR, in your browser | |
| `c` | Copy the issue's link and what it needs | |
| `s` | Sort as the scrub walks, by tags, by what the issues need, by owner, by status, or a row an issue | |
| `A` | Approve or reject the changes the analyst made, which wait for you | |
| `r` | Read the list from the tracker again, in the background; of a shared scrub, pull it again | |
| `K` | Your shard, as K/N, or all of the list; nothing is read, and it is kept for the next review | |
| `S` | The settings: which AI agent each key asks, and the rest. A change of an agent is used at once | |
| `v` | Hide or show the issue on the right | |
| `m` | Give the mouse to the terminal, for its own selection, and back | |
| `i` | Ask for an AI summary of the issue, or of each issue of the group | yes |
| `I` | Ask for an AI summary of every recent issue that has none of it as it is now | yes |
| `j` | Ask the judge what the issue, or each issue of the group, needs | yes |
| `J` | Ask the judge about every issue the tree could not decide | yes |
| `l` | Have the analyst teach the tree what you said an issue needs | yes |
| `?`, `q` | List every key; quit | |

With the mouse, the wheel scrolls what it is over, a click chooses a row, and a double
click opens a group. A click on a field on the right changes it. Drag the line under the
list, or the edge of the pane on the right, to resize them. Drag over text to select it
within its pane, and it is copied as shown. PR and issue numbers are links: in iTerm2,
cmd-click one to open it.

The judge's answer counts only if every line it quotes is in the issue. An issue the
tree could not decide then moves to the judge's section, marked `◆`. Nothing asks an
agent unless you press one of the keys that cost AI. Which agent each key asks is a
setting: see [Settings](#settings).

Nothing is sent to the tracker until you have seen it and said yes. `u`, `T` and `W`
use your tracker key, from `REDMINE_API_KEY` or `~/.redmine_key`, as qa_triage does.
Without one, `u` puts the update on the clipboard for you to make by hand. The API does
not give an issue's tags, so they are read from the issue's page just before they are
sent. If the page does not load, nothing is sent. An issue tagged `scrubbed-<day>`
counts as scrubbed that day: the next scrub asks whether it was seen in teuthology since
then.

What you agree with, what you say instead, what you changed and have not sent yet, and
what you sent are kept with the scrub, in
`~/.cache/bug_scrub/scrubs/<list>/review.json`, so a review carries on where you left
it.

### Settings

`./bug_scrub.sh setup` opens a page of bug_scrub's settings, and `S` in the review opens
them over it: which AI agent the judge (`j`, `J`), the analyst (`l`) and the summariser
(`i`, `I`) are, your tracker key and Bob's API key, the list a scrub is of when you name
none, and qa_triage's library. An agent is chosen from those installed here, as
qa_triage names them (`bob+files`, `claude:sonnet+files`), or typed, or none for no AI;
a change in the review is used at once. `c` on the page checks that each agent's program
and key are here, and asks the tracker whose your key is, without asking any agent
anything.

A key is pasted on the page (`e` on it, then "Paste the key"), where it is typed as
dots, or with `./bug_scrub.sh setup --key tracker_key_file` (or `bob_key_file`), which
reads it without showing it. It is kept in a file next to the config file that only
you can read (`~/.config/bug_scrub/tracker_key`), and used at once, in the review too.
Or `e` names a file that already holds it. `REDMINE_API_KEY` and `BOB_API_KEY` are used
instead while they are set. No key is ever shown: only whether there is one.

They are kept in `~/.config/bug_scrub/config.yaml` (or the file `BUG_SCRUB_CONFIG`
names), which names the file that holds a key but never holds one. `BUG_SCRUB_JUDGE`,
`BUG_SCRUB_ANALYST` and `BUG_SCRUB_SUMMARISER` override it, and `--judge`, `--analyst`
and `--summariser` override those. Without a terminal:

```
$ ./bug_scrub.sh setup --show                  # each setting, and where it comes from
$ ./bug_scrub.sh setup --set judge=bob+files   # keep one
$ ./bug_scrub.sh setup --unset judge           # back to its default
$ ./bug_scrub.sh setup --key tracker_key_file  # paste your tracker key; it is not shown
```

### Learning from people

The tree learns from what the people who scrub the tracker do, and from what you say
in the review (`d`):

```
$ ./bug_scrub.sh answers         # what they did to the list's issues, the last 90 days
$ ./bug_scrub.sh score           # how often the tree suggests what they did
$ ./bug_scrub.sh teach 3         # have the analyst teach the tree disagreement 3 (costs AI)
$ ./bug_scrub.sh pending         # the changes that wait for you
$ ./bug_scrub.sh approve 1       # write change 1 to the library, and commit it here
```

`answers` reads the issues of the RADOS project that its scrub's people changed, and
rebuilds each issue as it was just before they changed it. `score` asks the tree about
each of those and lists where it disagrees, the commonest first. A lesson's change is
kept only if it passes the same kind of checks as qa_triage's. Every line it quotes must
be in the issue, and the node files must pass the sandbox's checks. The tree must then
agree with the person, every example of every node must still take its path, and no
answer the tree agreed with before may be lost. Even then, it waits for you.

The tree and its examples are in the DB's `bug_scrub_library/`, apart from the code (see
[docs/db.md](docs/db.md)): one Python file a node, as qa_triage's are, and a snapshot of
each example issue. `./bug_scrub.sh verify` checks every example offline.

### Without the screen

```
$ ./bug_scrub.sh run <list>      # scrub a list, and print what each issue needs
$ ./bug_scrub.sh run --again     # the last scrub again, with the tree as it is now
$ ./bug_scrub.sh tags            # the tag changes the last scrub plans
$ ./bug_scrub.sh tags --send     # send them, once you say yes
$ ./bug_scrub.sh summarise       # an AI summary of each recent issue (costs AI)
$ ./bug_scrub.sh show 48896      # one issue: what it needs, and the lines that show it
$ ./bug_scrub.sh hitters         # the issues that fail the most QA batches
$ ./bug_scrub.sh --plain         # the review, a command at a time
$ ./bug_scrub.sh request "title" # ask for a feature: a file in feature-requests/, pushed
$ ./bug_scrub.sh requests        # those not done yet, and which are here only (--push)
$ ./bug_scrub.sh setup --show    # the settings, and where each comes from
```

A request is committed here and pushed to the main branch of the repository this
clone came from, as a commit of its own made on top of what is there: your branch, its
index and what you have not committed are left as they are, and nothing else is pushed.
`--no-push` keeps it here, and `requests --push` sends it later. A request only asks:
nothing is built until someone who will build it agrees with you what it is.

### A Jira's issues

bug_scrub can scrub a Jira's issues as it scrubs tracker.ceph.com's, from a
repository of the site's own that runs on this one. `triage_core/jira.py` reads and
changes a Jira through its REST API, with the person's key: the token alone in
`~/.jira_api_key` (or `JIRA_API_TOKEN`), as `~/.redmine_key` holds the tracker's,
with the email of their Atlassian account (`JIRA_EMAIL`, or else git's
`user.email`). `bug_scrub/jira.py` gives each issue in the
shape the snapshot, the tree and the review read: its key in place of a number, its
labels as its tags, its changes and comments as its history, and its remote links,
such as to the PRs of its fix. It also sends an update as several Jira requests (its
fields, its owner, its status by a transition, a comment), each shown before any is
sent. What the site's priorities and statuses mean to a scrub is the DB's (`scrub:` in
its `qa-triage-db.yaml`), and the questions it asks are the nodes of its own library.
`./bug_scrub.sh check` says what the site has against what the DB says.

## A DB

The tools run with a DB: a directory or git repository with `qa-triage-db.yaml`,
`library/` and `bug_scrub_library/`. Which one is `--db`, else `QA_TRIAGE_DB` or
`BUG_SCRUB_DB`, else the `db` setting, else the upstream DB. What the DB's config may
say (the site's addresses, lists, statuses, agents, and where it may be sent), the
launcher a DB keeps, and `qa_triage db check` are in [docs/db.md](docs/db.md);
[examples/db](examples/db) is a small one.

## License

As Ceph is: the code, and the library, under the LGPL, version 2.1 or 3
([COPYING-LGPL2.1](COPYING-LGPL2.1), [COPYING-LGPL3](COPYING-LGPL3)), and the
documentation under CC-BY-SA-3.0. [COPYING](COPYING) says which is which.

This repository, the core, is public. The upstream DB, which holds the library, is
private, under the same license.
