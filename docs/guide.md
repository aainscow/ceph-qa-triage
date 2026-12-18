# Using qa_triage

This guide covers every command, setting and key. [The README](../README.md) is the
short version, and [How qa_triage works](design.md) explains what the tool does with a
job, and why.

## Getting it

Start in a ceph clone. Until ceph/ceph#73070 is merged, take its script from the
pull request first. This leaves your branch as it is, with the script's files
untracked (remove them before you pull a ceph that has them):

```
$ cd ceph
$ git fetch https://github.com/ceph/ceph.git pull/73070/head
$ git restore --source=FETCH_HEAD --worktree -- src/script/qa_triage
```

Then give it a run's pulpito URL:

```
$ src/script/qa_triage/qa_triage.sh https://pulpito.ceph.com/<run>/
```

The first time, it clones the upstream DB, `aainscow/qa-triage`, into
`src/script/qa_triage/qa-triage/`,
which git ignores, and makes its own Python environment. After that, it brings the
clone up to date each time before it runs.

That repository is private, so ask its owner to add you as a collaborator first. The
DB's launcher fetches this repository, the core, which is public. The script clones
over ssh, with your GitHub key. If that fails (for example, on a host whose ssh
key for GitHub is a deploy key, which no other repository accepts), it clones over
https using the sign-in of [gh](https://cli.github.com), if gh is signed in
(`gh auth login`). It uses gh for its own git commands only. If GitHub accepts no ssh
key from the host and gh is installed but not signed in, the script stops and asks
you to run `gh auth login` first: without either, qa_triage could neither stay up to
date nor share what you teach it. To clone over https from the start, set
`QA_TRIAGE_REPO=https://github.com/aainscow/qa-triage.git`. Over https without gh, git
asks for a password: give it a classic token with the `repo` scope, with a short expiry.
GitHub's fine-grained tokens cannot reach a repository you are a collaborator on, so its
page for making one does not offer this one.

Use the DB itself, not a fork of it. qa_triage brings the DB up to date from the
repository it was cloned from, and shares what you teach it there, so a fork would not
get what others teach it, and nobody else would get what you teach it. To change
qa_triage's code, open a pull request on this repository, the core, from a fork or a
branch: only its owner pushes to it. To change the tree or the records by hand,
collaborators on the DB can push a branch there and open a pull request.

qa_triage uses the ceph clone it is run in for source checkouts, the fix check, and
telling which PRs under test changed what a job ran. If you run it directly from a
clone of this repository instead, it tells you that PR blame is off, unless the git
setting names a ceph clone.

If you link the script from your PATH, for example with
`ln -s $PWD/src/script/qa_triage/qa_triage.sh ~/bin/qa_triage`, you can run it from
anywhere as `qa_triage`, as the rest of this guide does.

Instead of a run's URL, you can give a branch, such as a QA batch's
`wip-...-testing-...-main`, to get its run on pulpito (it asks you to choose if there
are several). You can also give a tracker issue's URL. For a QA batch, that is the run
of the branch its "QA Runs" field names (or, if that branch has no runs yet, of the
branch before it). For any other issue, it is the run the issue links to.

If there are several runs, `qa_triage review` also offers all of them, as one review:
the runs of your suite, side by side, as `watch --review` shows them (see [Reviewing
all the runs of a QA batch](#reviewing-all-the-runs-of-a-qa-batch)). The suite is
`rados`, unless you give `--suite`, or none of the runs is a `rados` run, when it is the
newest run's. The question says which runs that takes, and which it leaves out.

You need Python 3.9 or later, and git. A clone of the DB anywhere else works as well as
the ceph clone's script, through its own `qa_triage.sh`, which fetches the core. So does
a clone of the core, through its `qa_triage.sh`, which runs with the upstream DB unless
`--db`, `$QA_TRIAGE_DB` or the `db` setting names another. The first time, it
makes its own Python environment, with PyYAML, in `~/.cache/qa_triage/venv`
(`$QA_TRIAGE_CACHE/venv`), and then runs the code in its checkout. `QA_TRIAGE_PYTHON`
names the Python to make the environment with. `python3 -m qa_triage` also works, if
PyYAML is installed, and `pip install -e .` installs a `qa_triage` command.

The review screen opens at once and shows the tree and the records triaging the run's
failed and dead jobs, which costs nothing. It then offers to ask the judge about the
groups of jobs the tree and the records could not decide. It asks the analyst only when
you press a key (see [Working through a run](#working-through-a-run)). Its output, and
every answer an agent gave, is kept in `~/.cache/qa_triage/runs/<run>`.

The first time, a setup page helps you choose the agents and the other settings, and
keeps your keys (see [Setup](#setup)). With no agent chosen, the tree and the records
work alone. The analyst is the judge's agent, reading the evidence files, unless you
choose another. If an agent cannot run here, for example because its program is not
installed, qa_triage says so and stops.

## Working through a run

`qa_triage <run URL>`, or `qa_triage review <run>`, opens a full screen at once.

### The screen

The screen shows the run's groups of jobs, as the summary gives them, above what the
tree and the records found for the selected group. The line above the keys shows the
analyst and the judge, and what they have cost so far.

The tree and the records triage the run in the background, with no AI. Each job
appears in the list as soon as it is decided, and the line above the keys shows how
many are done. After that, the judge works (if `judge_on_open` is set), and then the
analyst, as described below. Each group an agent is working on turns in the list. The
lower pane shows which agent it is, which group and job it is working on, and what it
is thinking. For the judge, it shows what the agent writes as it writes it, if the
agent streams its output, as Bob Shell does.

Use the arrow keys to choose a group, and press enter to see everything found for it.
Press tab to move to the lower pane and scroll it, and `?` to list the keys.

Space ticks the selected group to show that you agree with its result as it is now;
press space again to remove the tick. The list marks a ticked group with `[✓]`, and
the line under the run shows how many groups you have ticked, so you can see how far
you have got, in this review or when you open it again. The tick is cleared if the
group's result changes, for example after a retriage. `W`, which wraps the run up,
waits until every group is ticked.

`+` shows a group's jobs, one per row, each with its own tick, and hides them again;
`-` hides them too. Space on a job's row ticks that job; on the group's row it ticks
every job in the group. The group's box is `[✓]` once every job is ticked, and `[-]`
while only some are.

You can give the keys of this screen other keys: press `o`, choose the keys of this
screen, choose an action, and press its new key. If another action has that key, you
are asked whether to swap them. The review uses the new keys at once, and saves them as
the `keys` setting in your config file, where you can also set them by hand, as each
action's name in the key hints and its key:

```yaml
keys:
  walk through: enter
  details: v
```

A key is a letter, a digit or a symbol, or `enter`, `space`, `tab`, `backspace` or
`delete`. Two actions cannot have the same key. The key hints and the help show your
keys. The walkthrough and the other screens keep their own keys.

`s` sorts the list. By default it is sorted by group; you can also show one row per
job, sorted by job number or by the test it ran (its suite and the facets that name
the test). In the per-job views, the lower pane shows the job itself, and the keys act
on the job's whole group, as they do on the group's row.

The lower pane first says in one line what the group failed on (its tracker issue or
PR, or a new issue). It then explains why, step by step, as the analyst or the judge
tells it (or says that `j` will ask the judge for that). The analyst's account appears
once its answer passes the checks, even while its change waits for approval. The pane
says when it is waiting, and shows the account again when the review restarts. Below a
line, it shows where the logs are. Where no agent has explained the group, it then shows
what the tree and the records found. The rest is history, left out at first: what the
agents said before, the discussions, and, where an agent has explained the group, what
the tree and the records found. Press `h` to show it, and `h` again to hide it.

Press `T` to show the tracker issue the group is placed in on the right of the list
and the lower pane, as bug_scrub's review shows an issue: its fields (status, priority,
who it is assigned to, Backport, Pull request ID and the rest), its description, its
history, and the PRs it names, with whether each is merged. Comments, and the last two
entries of the history, are shown whole; an older entry that only changed fields is
folded to a line that says what it changed. A group placed in a PR, or that an analysis
found a PR under test caused, shows the PR. A group placed in nothing shows the record
that nearly fits it, if one does. The pane's title says why it shows what it does, and
its first line names the other issues the group's record names. The issue is read from
the tracker as it is first shown, and kept in the cache: if the tracker cannot be read,
the pane shows what was read before, and says so. tab goes from the list to the lower
pane, then to the tracker pane, whose keys and wheel scroll it; `y` there copies it.
The pane needs a terminal at least 120 columns wide, and the review remembers whether
it is shown. Press `T` again to hide it.

The mouse is on by default (the `mouse` setting), as in Claude Code's full screen. The
wheel scrolls the list, the lower pane or a pager, whichever it is over. A click chooses
a group. A drag selects text and copies it to the clipboard when you let go (with
`pbcopy`, `wl-copy` or `xclip`, or else by asking the terminal, using OSC 52). The text
stays highlighted. Shift and an arrow key move the far end of the selection, and you can
copy it again. A click anywhere, escape or any other key clears it. Press `m` to turn
the mouse off, so you can use the terminal's own selection. Drag the line under the
list to give the list more or fewer rows; the review remembers the size. `y` copies the
lower pane, or a whole pager such as the wiki section. The line above the keys shows
what is being done; the keys themselves stay where they are.

### Walking through a result

Press `v` to walk through the group's result and check for yourself that it is right.
The steps are listed on the left, and on the right is the log each step rests on, open
at its line. The steps are:

- the analyst's or the judge's walkthrough, if one was asked for, each step with the
  lines it quotes;
- the tree's questions, each with the lines its answer was decided by;
- the records' checks, each with its regex and the lines it found, or the file where it
  found nothing.

Choosing a step's line (with the arrows, or a click) opens its file at that line,
highlighted, with whatever its regex finds marked. The step you are on is marked down
its side.

If the result's record names a tracker issue, the issue is shown below the steps: its
status, its description and its comments. `t` hides it or shows it again, and tab moves
between the steps, the tracker and the file. In the tracker, choose a line that names a
job (a pulpito or qa-proxy link, or an `/a/` path) and press enter: that job's
teuthology.log opens on the right, found with the step's regex, so that you can compare
its failure with this job's. Choose a step's line to come back to this job. The
tracker's links open in your browser, as the review's do.

The files are read where they are, on the archive host, over one ssh session and a
screen at a time, even a gzipped log of a gigabyte. Nothing is downloaded. In the file:

- `/` searches for a regex, and `n` and `N` go to the next and previous line it finds;
- `f` shows only the lines it finds (press `f` again to show them all, or enter to go
  to the chosen line);
- `:` goes to a line;
- `w` wraps long lines;
- `o` opens another file of the job, such as a daemon's log;
- `e` opens the line in your own viewer (the `editor` setting, such as lnav);
- `a` starts an agent of yours, such as Claude Code or Bob Shell, so you can argue the
  step with it. It is told the walkthrough and where the job's files are. It is also
  given `focus.md`, which names the step you are on and the line you are looking at,
  and it reads that file again as you move.

Where the terminal has panes, `e` and `a` open in a pane beside the review. This works
in tmux (including with iTerm2's tmux integration), iTerm2 on a Mac, and WezTerm, and
qa_triage detects which one it is running in (the `panes` setting). Elsewhere, they take
over the terminal until you leave them.

### Asking the agents

Once the run is triaged, the screen offers to ask the judge about every group. Press `u`
to do this later, or `j` for one group. With `judge_on_open: true`, it asks at once,
without the question.

The judge works in the background, on several groups at once (`judges_at_once`), so you
can keep using the screen. Each group it works on turns in the list, and the line above
the keys shows how many it has done. Its answers appear in the lower pane as it gives
them, each starting with a plain explanation of the failure for whoever is reviewing the
run. It decides the groups the tree and the records could not, and it checks and
explains the ones they did decide, without changing their result. A group whose result
the judge disagrees with moves to its own section, "The judge disagrees with these:
check them", where each entry says what the judge thinks it is instead.

The list uses colours as follows:

- green: a failure the tool takes to be a known problem;
- red, listed first under "Regressions": a regression, meaning a failure that an
  analysis found a PR under test caused;
- yellow: everything else, meaning failures the tool is not sure of, ones the judge
  disagrees with, and new problems.

The screen then recommends the groups the analyst could learn from: those that needed
the judge, those the judge disagrees about, and new ones whose cause nobody has looked
for. It offers to ask the analyst about them. The judge may also recommend the analyst
for a group: the list marks it `[analyst?]`, and the group's lower pane (the group's
page, in the web review; `show N`, in the terminal review) says why and how to ask,
with `l`, the Learn button or `learn N`. It is only a recommendation: nothing runs, and
asking costs AI. The analyst also works in the background,
so you can look through the list and the other groups meanwhile. The group an agent is
working on turns in the list, and while you have it selected, the lower pane shows what
the agent is doing, and then its answer once it has given one.

The keys that ask an agent (`j`udge, `u`, `l`earn, `d`oubt and `t`alk) are on the bottom
line, after "Costs AI:", apart from the free ones. The judge's keys act when pressed,
because a judge call costs little. The analyst's keys ask first, telling you the most a
lesson may cost (the `learn_budget` setting), and the screen shows how long the agent
has been working.

If you ask for something while an agent is working in the background (except `t`alk,
which is refused), it waits its turn. Its group is marked `…`, its lower pane says what
it is waiting for, and the line above the keys says what comes next.

`x` stops an agent that is working, along with anything waiting for it or the checks of
its answer (escape does the same while the screen is waiting for the analyst). Nothing
it was doing is kept, and what it had cost by then is spent. The status line says it is
stopping until it has stopped. While the run is still being triaged as the review opens,
`x` stops the triage. The jobs triaged by then stay in the review and its report, which
names the ones left out. The next review triages those again, reading the rest from the
cache: the archive's answers over ssh, and the files over https (except big daemon
logs).

A question waits for your answer in a box in the middle of the screen, as the approvals
do. A paste of several lines counts as one answer, and typing y or n and then enter
answers yes or no.

`--plain` gives a prompt where you type the same commands instead of using the full
screen. The commands are listed below, with a group's number written as N. A group
keeps its number for the whole review, as lessons and the judge move it in the list; a
group split off another gets a new number. A job's id works in place of N too.

- `summary`: the groups again, and the costs.
- `show N`: what the tree and the records decided about group N's first job, and
  why: each question the tree asked and the lines it read, each record tried and
  whether its checks found their lines, and the verdict. N can also be a job id.
- `files N [glob]` (the `f` key) and `grep N REGEX [glob]`: list the files in the
  job's archive, and show the lines a regex finds in them (in teuthology.log unless a
  glob says otherwise).
- `comment`: show the draft comment for the QA tracker.
- `retriage` (the `r` key): triage again after you edit a record, or after others
  have taught the library. It works while an agent does, and waits only while a lesson
  checks a change against the earlier runs. Anything the agent says meanwhile is
  given to the groups as they are then.
- `prs` (the `p` key): list the PRs the run tests. These are the PRs its QA tracker
  lists and the PRs git shows merged into its branch in the ceph clone, each with its
  title and state from GitHub, plus the groups whose jobs ran a file the PR changes.
  The line under the screen's title says how many there are.
- `wiki` (the `w` key): show the run's section for the RADOS team's wiki of reviewed
  runs, [MAIN](https://tracker.ceph.com/projects/rados/wiki/MAIN), in Textile, ready
  to paste there. It contains the run's QA tracker; the new problems (those whose
  tracker issues were opened since the run began); the known ones, one line each with
  their jobs; and the jobs still to look into. Jobs that ran a file a PR under test
  changes come first, as possibly caused by that PR. Once you have checked that the PR
  did not cause them, press space on the group (the keys show "not the PR" there). The
  jobs keep their result, and the wiki lists the PR as unrelated to them.
- `update N` (the `i` key, "update records"): show the ways to tell the people who
  need to know about group N's failure, with the recommended one first:
  - a comment on the PR under test that an analyst found caused the failure, which
    explains the failure to the PR's developer step by step, with the log lines that
    show it;
  - a comment on the tracker issue the failure belongs to, saying it was seen again
    and why;
  - for a new failure, a new tracker issue: it opens the tracker's new-issue form, filled
    in, for you to create the issue in.

  `draft N pr|tracker|issue [NUMBER]` shows what one of these says, and `post N
  pr|tracker|issue [NUMBER]` posts it (for `issue`, it gives the link, as `file N`
  does). NUMBER is the PR's or the
  issue's number; by default it is the one `update` names. The `i` key opens a box that
  shows the whole text it would post, and lets you post it, edit it in your editor
  ($VISUAL or $EDITOR), or leave it. If you have already posted one of these, the box
  says when, and does not recommend it again. Anyone can read the tracker and GitHub,
  so what is posted names no agent and has no costs or local paths.

  A new issue (`issue N` drafts it, `file N` gives it) is not created by qa_triage.
  `file N` shows the subject and description, then a link that opens tracker.ceph.com's
  new-issue form, in the project named by the `tracker_project` setting (default
  `rados`), already filled in. Open it, check the text, and press Create there: you need
  to be signed in on the tracker, but qa_triage needs no API key for this. On the full
  screen the `i` key's box offers "Open a new tracker issue" and opens the form in your
  browser (`o`); the web review's Finish panel opens it in a new tab. A link can be
  about 2,400 bytes long at most; if the description is longer, the form gets its first
  lines, ending with a line that says the rest is on your clipboard, and the whole
  description is copied (the terminal review prints it whole). The way is marked "link
  opened", not posted. Once you have created the issue, keep a record for it, so the
  tool places these jobs itself: `track N NUMBER`, or the `i` key's "Keep a record for a
  tracker issue you filed by hand". Where the tracker is not a Redmine, no link can be
  made, and you get the text to copy.

  Commenting on a tracker issue needs your API key, from `$REDMINE_API_KEY`, or the file
  the `tracker_key` setting names (which holds the key, or is a JSON object with it as
  `tracker.ceph.com_token`), or `~/.redmine_key`. To comment on a PR, qa_triage uses
  `gh`, signed in (`gh auth login`), or a GitHub token. The setup page takes both keys
  and shows how to make them.
  `track N TRACKER` (also in the `i` key's box) keeps a record for an issue that was
  filed some other way, with no AI, where the tree explains the failure. Where it does
  not, a record needs the analyst: the `i` key's box offers to ask it to place the group
  in the issue, and `track` says the `doubt N --says TRACKER` command that does.
- `sightings` (the `I` key): once you are happy with the tracker issues the groups are
  placed in, this prepares a comment for each issue the run saw again, apart from any
  that a PR under test was found to cause. The comment lists the issue's jobs as
  `/a/<run>/<job>` paths, and says if the failure was seen again after its fix.
  `sightings post` posts the ones not posted yet. The `I` key shows them all first, so
  you can post them or leave them. A comment posted by `i` or `I` is never posted twice.
- `qa [approve|comment]`: approve the run on its QA tracker, as reviewers do. This
  posts a comment, "Rados approved", with a link to the run's wiki section; sets the
  status to QA Approved; and assigns the issue back to its author, who built the batch.
  `qa comment` posts the comment alone.
- The `W` key, "done": once you have been through the groups, it takes you through the
  rest in turn. It asks about each step first, and skips a step if there is nothing to
  do. The steps are:
  1. the groups still to look into;
  2. the changes that are waiting for approval;
  3. the changes kept here and not pushed yet, each asked about in turn, to push or drop
     (see below);
  4. a tracker issue for each new failure, and a comment on each PR that an analysis
     found caused a failure (each through the `i` key's box);
  5. a comment on each known issue that was seen again (`I`);
  6. the run's wiki section, copied for you to paste in (the tool does not edit the
     wiki);
  7. "Rados approved" on the PRs (`P`);
  8. the run's approval on its QA tracker.

  In a review of all the runs of a QA batch (`watch --review`), `W` does these steps
  once for all the runs of its QA tracker (see [Reviewing all the runs of a QA
  batch](#reviewing-all-the-runs-of-a-qa-batch)).
  A step that posts asks first. If a step needs a key you have not given, it asks you
  once. You can make a key (it shows how, opens the page, takes the key, checks it and
  keeps it, as the setup page does), sign `gh` in, do the steps by hand (it copies each
  text and opens its page), or skip them. At the end it says what was done.
- `push [without COMMIT...]`: push the changes that were kept here and never pushed
  (for example, because a push failed or qa_triage ended first). Any commits named after
  `without`, by the start of their ids, are dropped instead; they are kept for you to
  inspect under `refs/qa-triage/dropped/`. The `A` key, and W's step, ask about each
  change in turn and do this. If any change is dropped, or others have pushed since,
  the remaining ones are put onto the shared library one at a time. Each one that is
  going onto a library it was not made on is checked first, in the same way
  `qa_triage lint` and `verify` check what it changes. A change that does not go on,
  or that fails, is set aside. `unapplied` lists these, and `remake N` asks the
  analyst to make the change again for the library as it is now, without what was
  dropped (this costs AI; on the full screen it is asked at once). The new change is
  checked and approved like any other.

  Sometimes a lesson settles its job but leaves the tool unable to place that job by
  itself. Such a lesson teaches other runs nothing: jobs elsewhere that fail the same
  way are placed as before, called new, or left for the judge. Its approval box, the
  analyst's response, its commit and W's box for it all say so, and why, starting with
  "It settles this job only:". If the job is settled as new, a record for the issue filed
  for it (`file N` opens the form to create it; then `track N ISSUE`) will place those
  jobs. A failure caused by a PR under test teaches the tool nothing, by design.
- `approvals` (the `P` key): post "Rados approved", with a link to the run's section of
  the RADOS wiki (`.../wiki/MAIN#httpstrackercephcomissues<QA tracker>`, as people write
  it), on each PR the run tests. It covers the PRs merged into the build the run tested,
  if the ceph clone shows them, and otherwise those its QA tracker lists. A PR that an
  analysis found caused a failure is left out, and so is a PR the tracker lists that is
  not in the build. `approvals post` posts the comment on each PR not posted yet. Paste
  the wiki section (`wiki`, the `w` key) first, because the link goes to it. A QA
  tracker may list its PRs in its description, its comments, or both; the tool uses the
  latest list, wherever it is.

These ask an agent, and cost:

- `judge N`: the judge's verdict on group N.
- `learn N`: a lesson from group N, as a run with an analyst gives: the analyst
  places it, teaches the tree, or, for a new failure, looks for its cause. If no tracker
  issue fits a new failure, it may suggest one, with a subject and a description for the
  tracker (the lines it quotes are checked against the logs, and a suggestion that fails
  the checks is dropped, with a note). `show N` then says how to raise it: `file N`, or `i`
  and "Open a new tracker issue". The suggestion is used instead of the usual draft.
- `doubt N [--says ID|new] [-i] WHY` (the `d` key): ask the analyst about a doubt you
  have about group N's first job. Use `job:ID` in place of N (or press `d` on a job's own
  row, which `+` shows) to doubt that job alone. With `-i`, you can talk with the analyst
  before anything is kept. The analyst's response waits for you, whether or not it
  agrees with you. On the screen, a box shows it as soon as it is done (press `d` on the
  group to show it again); `response N` shows it here. `accept N` takes it: its change,
  if it made one, is checked again and kept, and if its answer differs from yours, the
  job is settled as the analyst says, in your name. `dismiss N` drops it.

  `talk N response` (in the box, "Discuss it") discusses the response with the analyst
  in its own program, continuing from the doubt's session with all the evidence. The
  analyst is told to discuss rather than start a new analysis. When you leave, it is
  asked once more for its final answer, with any change the discussion called for
  (`digest N` does only that). That answer is checked, and waits for you in the same
  way. For an analyst with no program of its own, the discussion happens in the review.
- `talk N` (the `t` key): talk with the analyst about the job in the analyst's own
  interactive program, on the same terminal, for an agent that has one. When you leave
  it, you return to the review. The analyst starts with the evidence, the same
  instructions a doubt gives it (so it knows how the records and the tree work and how to
  change them), and what was said about the job before. Getting it ready costs one turn,
  done once (`ready N` does only that). Ask it for its proposal, and it writes the
  proposal to `proposal.json`. When you leave, the tool checks the proposal as it would
  check a doubt's answer, without asking the analyst anything, and keeps it only if it
  passes (`back N` does only that). If it does not pass, the results of the checks are
  at the end of the discussion's `analysis.md`; talk again and tell the analyst. The
  program asks you before it writes a file or runs a command, as it always does.
- `discuss N MESSAGE` (the `t` key, for an analyst with no program of its own): have a
  plain-text conversation with the analyst in the review, which starts the same way.
  `propose N [NOTE]` (`/propose` in its chat) asks the analyst, in the same session, for
  the change it came up with. The tool checks the change, and asks the analyst again if
  a check fails. Only a change that passes is kept.
- `analyst [NAME]` (in the `o` key's box, a menu; `t` asks too): show the analyst, or
  switch to another one. You can choose one of the config's agents, each kind of agent
  installed here, or any agent with its model, as `--analyst` takes. The new analyst is
  used from then on, and a new discussion is started with it.
- `judge all` (the `u` key): get the judge's verdict on every group it has not been asked
  about, then show what the analyst could learn from. `learn all` asks the analyst about
  each of those.

`settings` (also in the `o` key's box) opens the [setup page](#setup) over the review, so
you can change the settings in your config file. The review picks up what you save there
at once: the judge, the analyst and their keys, the limits on lessons, approval, the
lines shown, the editor, the tracker and the mouse. The job files, the ceph clone and the
library were used to triage the run, so changes to them apply from the next review, as
does `judge_on_open`. Unlike `analyst`, `settings` changes the analyst for every review
from now on.

In the list, a "new problem the tree explains" is one that the tree's questions explained
conclusively and that no record nearly fits. It is matched as new without the judge, and
it needs a tracker issue filed (`i` files one, or keeps a record for one you filed by
hand). Among the groups for you to look into, "unmatched" means that the judge is needed,
or that the judge was not sure or knew no problem it could be. The judge has the records
and a tracker search, but not every issue people place jobs in, so its "new" is a reason
to look on the tracker, not a verdict. (Of 9 RADOS wiki jobs that Bob's judge called new,
people had placed all 9 in known issues.)

The report, the drafts and results.json are written when the review starts, each time its
results change, and when you quit. results.json makes the run one that later changes to
the records and the tree are checked against. Nothing you paid for is thrown away. What an
agent says is saved in `review.json` in the output directory as soon as it is said, along
with how it got there, its cost and its session. It is shown newest first, with the group
it is about. `judge N` and `learn N` show the answer they gave before, at no cost, unless
you add `again` (`J` and `L` on the full screen). If you start the review again with the
same output directory, it starts from all of this: the answers, the discussions, what was
spent, and the judge's verdicts, which are matched back to the groups by their evidence.

## Watching several runs

`qa_triage watch` triages several runs with the tree and the records, using no AI, and
lists the failures they have in common, with the commonest first: those seen in the most
runs, then those with the most jobs. A job that a record, a kept judge's verdict, or the
memory places in a known problem is counted with that problem. The other jobs are counted
with the jobs the tree found failed the same way. Each failure is labelled as one of
these: a known problem; one seen again after its fix; a new one the tree explains (which
needs a tracker issue filed); or one for you to look into. It also says whether the base
branch's runs have the failure too, so a failure that only the QA batches have may be
caused by one of their PRs. Failures in the test infrastructure are counted separately.

```
$ qa_triage watch <run> <run> ...        # runs, branches or tracker issues, as run takes
$ qa_triage watch                        # the runs watched last, or found between the dates
$ qa_triage watch --since 2026-10-20 --until 10-31
```

If you give no runs, it watches the runs it watched last. The first time, it finds the
`--suite`'s (`rados`) runs of the `--base` branch (`main`), and of the QA batches for it,
scheduled between `--since` and `--until`. Dates can be written as 2026-10-29 or 10-29;
by default the range is the last `--days` (7) days, up to today. The runs are listed
newest first, and at most `--most` (10) are taken. They are runs of the whole suite, not
a developer's few jobs: each has at least `--least` (100) jobs, and all its jobs have
begun. The batches are those whose QA tracker was updated since the first day. The dates
are saved with the runs, in `watch/runs.json` in the cache, until you change them. If a
branch or an issue has several runs, you get the newest run of the suite.

At a terminal, it opens a screen with a pane down the left. The pane shows a summary of
the runs, then each run, newest first, with the progress of its triage and the number of
its jobs that failed. At the bottom of the pane, `F` finds the runs again between the
dates, and `D` changes the dates: a start date or a number of days back, and an end date
or today. Runs that fall outside the dates leave the pane, and new ones come in and are
triaged, three at once.

`←` and `→` move between the pane and the area beside it. In the pane, `↑↓` choose a run,
enter goes to the chosen run, and `x` leaves a run out of the watch. `[` and `]` go to
the previous or next run. Beside the pane, the keys are what is there: in a run, the
arrows move in the part of its screen that tab chose. The summary lists the failures of
all the runs together, with details of the chosen one below: its runs and jobs, and its
first job as the tree and the records found it. Press `→` on a failure to go to it in
its newest run, which is a whole review with all its keys, as `qa_triage review` shows
it. There, `j` and `l` ask the judge and the analyst. Under the chosen run, the pane
shows the PRs it tests, and `p` in the run lists them with their titles.

The runs share the AI. At most `judges_at_once` judge calls and `lessons_at_once` analyst
lessons and doubts run at once across all the runs together, so opening more runs does
not ask for more at once. A group waiting for its turn, or for the groups before it, is
marked `…` in its run's list, where a group an agent is working on turns. The line above
the keys says how many are waiting. In the pane, a run whose agent is working shows
`AI`, or `…` while everything it has is waiting. Drag the pane's edge to make it wider or
narrower, and the line under any list to give it more or fewer rows. The sizes are saved
in `layout.json` in the cache. `R` hides the pane, so that the run beside it has the
whole screen, and shows it again; `layout.json` keeps that too. `[` and `]` still go to
the previous or next run while it is hidden.

With no terminal, or with `--plain`, it prints the `--top` (10) commonest failures
instead. `watch.md`, in `watch/<when>/` in the cache (or in `--out`), has all of them,
each with its runs and jobs linked. Each run's own report is written as `run` writes it,
so `qa_triage review <run>` then starts from it.

### Reviewing all the runs of a QA batch

A QA batch often has several runs: a re-run, and the runs of other suites. If you
choose all of them in `qa_triage review <branch or QA tracker issue>`, it opens as
`qa_triage watch --review`: the runs of your suite, each a whole review, and the
summary of their failures together. The runs of other suites are left out, and the
pane lists them below the runs, with why, as the summary does under its counts.
`qa_triage watch --review <run, branch or issue> ...` does the same; a branch or an
issue stands for all its runs.

A run that is not valid can be ignored: `X` ignores the run shown, in the pane or in
the run, and `X` again counts it again. An ignored run's failures leave the summary,
the pane shows it as `ignored`, and its own screen says so. It is kept in the run's
`review.json`, so it is still ignored the next time.

You finish the runs of a QA tracker together, once for all of them. `W` in any of its
runs, or on the summary when every run counted is of one QA tracker, waits until every
run that is not ignored is done: triaged, and every group agreed with. Until then, it
says which runs are left and what each needs, as the summary does, and the pane marks a
run that is done with `✓`. `qa approve` refuses too. If the runs are of several QA
trackers, `W` on the summary says to press `W` in a run of the tracker to finish. If no
QA tracker is known for the runs, `W` in each run finishes it alone, as in a review of
one run.

Once every run is done, `W` first names the runs it will finish together, and the
ignored runs it leaves out; you finish them, or go back to ignore or count a run with
`X`. Then it takes you through the steps of a run's `W` (see the `W` key above), each
over all the runs:

- the groups still to look into, each named with its run;
- the changes waiting for approval and those not pushed yet, asked about once;
- one tracker issue for each new failure, however many runs it was seen in, matched
  as the summary matches failures, with the jobs of every run, and a comment on each
  PR found to cause a failure, with every run's jobs;
- one comment on each known issue the runs saw again, listing the `/a/` paths of the
  jobs of every run;
- one section of the RADOS wiki, headed by the QA tracker, as a run's own is: each
  failure's list of jobs holds the jobs of every run;
- "Rados approved" on each PR under test, once, leaving out a PR found to cause a
  failure in any run;
- the approval on the QA tracker, once.

A failure is told of even if its job passed in a later run. An ignored run's jobs are
in none of it. Nothing is posted twice: jobs already posted on an issue or a PR, by
the runs' own `W` or by an earlier finish, are left out, a comment with none left is
not posted, and what the finish posts is kept as posted for each run whose jobs it
lists. In the watchers' `watch`, without `--review`, `W` in a run finishes that run
alone.

With `--plain`, `watch --review` names each run it leaves out, and why, before the
failures.

### Watching the runs of your PRs

```
$ qa_triage watch --prs mine                 # the runs of the PRs you opened
$ qa_triage watch --prs 73070,73100          # the runs of these PRs
```

`--prs` applies to that watch only. If you run `qa_triage watch` without it, it takes
the suite's runs again, whatever the previous watch followed.

With `--prs`, the runs found between the dates are the ones that test the PRs, from any
suite and of any size, instead of the suite's runs. `mine` means the PRs you opened,
open or closed since the first day, as GitHub reports them for the login that `gh` (or
`$GITHUB_TOKEN`) is signed in as. A run tests a PR if:

- its QA batch's QA tracker lists the PR;
- its build is the PR's head, exactly; or
- it is one of your own runs, or a run of a branch with the PR's branch name in it, and
  its build contains the PR. The PR can be in the build in any of these ways:
  - merged into it, as ptl-tool, `git pull` or a GitHub merge would do;
  - with the PR's commits, as GitHub links them;
  - with a commit of the same author and title as one of the PR's, as a rebased PR has;
  - with a commit that names the PR (as `#73254`, `PR 73254`, `PRs 72643 + 72644`, a
    PR's URL, or the number followed by a commit id, as a squash of the PR does),
    provided that the commit changes some of the PR's files. This way, a tracker
    issue's number, or a PR named for another reason, is not mistaken for one under
    test. The PRs named by a revert do not count.

Your own runs are those whose user (the name before the date in the run's name) is one of
`--user`'s names. By default these are your GitHub login and your user name here. Their
builds are fetched from ceph-ci into the ceph clone, by their commits alone, as
`checkout` does. What each build tests is saved in `watch/builds.json` in the cache,
since a build does not change, and what GitHub said about each PR is saved in
`watch/prs.json` until the PR is updated. A run with jobs still queued has to wait, and
the newest `--most` runs are taken.

On the screen, `F` finds the runs of the PRs again, and `--user` is remembered for next
time. Under the chosen run, the pane lists the PRs it tests, and `p` in the run shows how
each one was found to be tested. Without the screen, the runs of each PR are printed
before the failures.

## Triaging a run in one go

To triage a run in one go, with no screen:

```
$ qa_triage run https://pulpito.ceph.com/<run>/ --judge <agent>
21 jobs: 11 duplicate, 10 new
Report: ~/.cache/qa_triage/runs/<run>/report.md
Drafts: ~/.cache/qa_triage/runs/<run>/drafts/
```

Nothing is posted unless you say so. The output is a report and draft comments for you
to check and post, and the review files a tracker issue only when you ask it to.
Nothing learned is kept without your approval either: what the tree and the records
learn goes into the shared library only as
[The shared library](design.md#the-shared-library) describes.

For each job, `run` prints what the tree and the records decided, and why: each question
the tree asked and its answer, where it stopped, each record the prefilter chose and
whether its checks found their lines, and the verdict with its reason. `-q` prints only
the summary.

- `--deep` also runs the records' expensive checks, which read big daemon logs.
- `--https` downloads the job files from qa-proxy instead of reading them in place over
  ssh. `--archive` names another host that has the archive, as `host:/directory`; or
  a directory here that has the runs, as `/a` on a machine that has the archive
  mounted, which is read in place with no ssh; or another server's https URL for the
  runs. Either option can come before or after the
  run's URL. Downloading over https is extremely slow, so at a terminal qa_triage says so
  as it starts and offers the VPN instead. If your own config file chose https, choosing
  the VPN there removes that setting; otherwise the VPN is used for that run only.
- When the version numbers cannot decide, the fix check uses `git merge-base` in the ceph
  clone you run qa_triage in (else the one its checkout is in), or the one `--git` names.
- The fix check compares a record's fix with the build the job ran. A record usually
  lists only the fix on `main`. For a run of a release branch (a branch ending in
  `-squid`, `-tentacle` and so on), qa_triage reads the record's tracker issue, finds its
  Backport issue for that release, and checks that backport's pull request and "Fixed In"
  instead. If the backport is not merged yet, it says so. If the tracker cannot be read,
  the check goes on without it. What it reads from the tracker and GitHub is kept under
  `fixcheck/` in the cache; an issue is read again after six hours.
- A fix that is in the build may still not cover the jobs. When every file the fix's pull
  request changes is under `qa/`, and the jobs did not run any of them (their description,
  failure reason, the tree's explanation or `teuthology.log` do not name them), the report
  keeps the failure in the section for known problems seen again after their fix, but says
  the fix is in the build and changes only those files, which the jobs did not run, so the
  jobs need a fix of their own: another tracker issue, or a new one. It does not suggest
  reopening the issue. A fix that changes anything outside `qa/`, or a file the jobs ran,
  is reported as plainly seen again after its fix.
- `--qa-tracker <number>` names the run's QA tracker, if looking it up by branch fails.
  `--qa-tracker none` skips it.
- The output of each run is in `runs/<run>` in `$QA_TRIAGE_CACHE` (default
  `~/.cache/qa_triage`), unless `--out` says otherwise. The archive's answers, and the
  files downloaded with `--https`, are kept there too.

The judge is asked about four groups at once, in a run and in the review's `judge all`.
`--judges-at-once` (or `judges_at_once`: a number, or `all`) sets how many; 1 asks about
them one after the other. A local model may answer only one at a time whatever this says.

## Reviewing a release run

`qa_triage release` reviews a rados run of a release's own branch, such as
`umbrella-release`, for regressions: which failures a person must look at before the
release, and which are known problems seen in many runs before, which need no one.

```
$ qa_triage release https://pulpito.ceph.com/<run>/ --judge <agent>
Release review of <run>, compared with v21.2.0.
3 of 16 groups of failures (3 of 24 jobs) need a person, as they may be regressions.
...
Review: ~/.cache/qa_triage/runs/<run>/drafts/release-review.md
```

The run is triaged as `run` does, and compared with the last release's own runs,
which it finds from the build (see [the base branch](design.md#how-a-job-is-triaged)).
`--since <run>,<run>` names the runs to compare it with instead, as names or pulpito
URLs; a run of another branch needs it. Only rados runs, for now.

Then the judge is asked, for each group of jobs that failed the same way, whether it
is a known problem seen in many runs before this one, and how sure it is. It is given
the run's logs as for any judgement, without what the tree and the records decided,
and two files more: the earlier runs in which each candidate problem was seen (the runs
people answered, in the library's memory, and the runs triaged on this computer), and
how the job's test did in the runs compared with. A judge's word for how sure it is
says little by itself, so a group needs no one only if all of these hold:

- the judge says it is a known problem, and is highly sure;
- every line it quotes is in the job's logs, and a job of the run that passed does not
  log them all too;
- the tree, the records or the memory placed it in the same problem, without the judge;
- where people answered the jobs the tool placed in that problem, it was right at
  least 90% of the time;
- it was seen in at least 3 runs before this one, one of them from before the runs
  compared with ended; or those runs failed its test the same way;
- its fix is not in the build.

Every other group is for a person, with why, those new since the runs compared with
first. With several judges, as `--judge haiku,sonnet`, the next is asked while the
one before is not highly sure. With `--judge none`, every group is left for a person.

The review is printed, and written to `drafts/release-review.md`, in Markdown with
links, to post where you choose, and `release-review.json`, for a program or an
agent; the run's report and drafts are written as `run` writes them. It exits 0 if no
failure needs a person, 1 if some do, 2 on an error.

A job is compared with the runs compared with by its test and its failure reason. A
workunit's reason, such as `Command failed (workunit test mon/misc.sh)`, does not say
which test case failed, so two different failures of one script look alike there.

## Questioning a result

Anyone, a person or an agent, can say that a result is in doubt:

```
$ qa_triage doubt <run>/<job> --says 81136 --why "the reviewer says 81136"
```

The analyst is an AI agent (see [Agents and config](#agents-and-config)). It finds out
what made the job fail and decides whether the result was right. If the result was
wrong, it changes the records, or adds to the tree, to get it right. It gets the
evidence a judge gets, every record, the tree's code and the nodes it learned, and the
list of files in the job's archive. It can ask the tool to search any of those files
(such as the daemon logs), to copy small ones, and to search tracker.ceph.com and read
issues. It can also read the source the job ran (see
[The source a job ran](#the-source-a-job-ran)).

`--says` is optional, and the analyst can disagree with it. The analyst satisfies your
`--says` only with a change that places the job in that issue; a record that lists your
issue under `also`, as a duplicate, does not agree with you. Nor does any later change
move a job you settled (with `--says`, or `settle`) into such a record: the checks hold
it to the issue you named, so two jobs you settled in different issues stay apart, even
where one issue's record lists the other under `also`. When two open issues have
the same cause, the analyst is told to put the jobs in the older one and list the newer
one under `also`. Without `--says`, the job is settled as the analyst answers, and its
label says so rather than naming you. `qa_triage verify` counts as the checks do: a
record's example, and a job an agent settled, are placed rightly in a record that lists
their issue under `also`, and its line says so (`ok (via also: <record>)`); a job you
settled is placed rightly only in the issue you named. The drafts name a record's `also`
issues after its own, as possibly the same problem, for you to choose among. A record
whose issue was closed as a duplicate of another issue that has a record says so with
`duplicate_of` (`qa_triage duplicates` writes it from the tracker): its jobs are placed
in the original's record, and a job you settled in the duplicate is right there.

In a review, the analyst's response waits for you to accept, dismiss or discuss it. See
`doubt` in [Working through a run](#working-through-a-run).

The tool checks the answer, without any AI, before it keeps a change. See
[Checking a change](design.md#checking-a-change). An example or a settled job that was
wrong before the change too, and still is, does not stop it, but it is not listed as `ok`:
a node file's example is marked `stale`, a settled job or a record's example `skip`, and
the results of the checks end with a note that lists them all. They are not the change's doing, and stay
wrong until you mend them: doubt the job, change the node file's `EXAMPLES`, or, if the
tree is meant to stop there without an answer, end the example's path with `?`.

If the analyst's answer differs from what `--says` expected, nothing is written and you
need to decide. With `--interactive`, you see each answer, the diff of the records and
the results of the checks, and you can tell the analyst what is wrong before accepting
it. The analyst continues the same session. `--dry-run` writes nothing. The evidence, the
analyst's answers and the results of the checks are in `runs/<run>/doubt-<job>/` in the
cache.

## Settling a job again

A job a person settled (a label in `labels/`) stays where they put it: no change may
move it. That is too strong for "no record", which often means only that no tracker issue
for the failure existed yet. Every label now says when it was settled (`when`, in UTC);
for older labels, the date of the commit that last changed the job's entry is used.

If a change places a job that a person settled as no record before the issue of the record
it goes in was filed (the tracker's creation date), the checks print a `warn` line instead
of failing, and `qa_triage verify` does the same. The line says who settled it, when, and
that you should approve only if it is the same failure. It appears under "Jobs people
settled earlier" where you approve the change (the terminal, the review's box, the web
page and `qa_triage pending`). If the date of the issue cannot be had, or the job was
settled in a named issue, or after the issue was filed, the check fails as before.

A record can also say which earlier settlements it takes over, with `adopts`:

```
adopts:
- job: <run>/<job>
  why: one sentence: why this job is this record's failure
```

Each entry needs a job that a label settles, in another answer, and a `why`; `qa_triage
lint` checks that. The checks give an `adopt` line for a job the changed record places,
naming who settled it, as what and when; they fail the change if the record's checks do not
place it.

Approving a change with `warn` or `adopt` jobs settles each of them again: the label
gets the record's issue, whoever approved it, the reason and the time, and keeps the old
answer under `superseded` (problem, by, when, why). The record loses its `adopts` key, and
the commit lists the jobs.

To ask for a job that is already settled to be settled differently, from any run in the
labels, doubt it as above, with `--says`. The analyst is told who settled it, as what and
when, and argues for or against your answer from the logs. If it agrees and the checks
pass, approving the change settles the job again as above; if the logs contradict your
answer, the change is refused as for any doubt. The doubt boxes in the terminal UI and the
web page show the current settlement of the job.

## Learning from a run

With an analyst (`--analyst`, or `analyst` in a config file), a run learns from the groups
of jobs the tree and the records could not decide: see
[Learning, when asked](design.md#learning-when-asked).

`--learn-max` limits how many groups one run learns from (5 by default). The rest are
left for later runs.

`--lessons-at-once` (or `lessons_at_once`: a number, or `all`) lets that many lessons
send their questions to their analysts at once, in a run and in the review's `learn
all`, instead of one after the other. Each lesson still checks and keeps its change in
turn, against the library as the earlier lessons left it. If another lesson changed the
records or nodes a lesson depends on in the meantime, the lesson is told so and makes
its change again on them as they now are. With lessons running at once, each line a
lesson prints begins with its job.

`--learn-budget` (or `learn_budget`) limits what one lesson may cost, in the analyst's
own unit. Once a lesson has cost that much, the analyst is not asked again and the lesson
is left for you. A lesson can run away when the answer it is given conflicts with an
answer settled before, for example when two reviewers gave the same failure different
trackers. Learning from one group costs about as much as a few dozen judge calls, but
only once: later runs decide those jobs at no cost.

## Approving what was learned

Every change the analyst makes to the records or the tree must pass the checks, and then
it waits for your approval, unless the `approve` setting says otherwise. On the review's
full screen, a box asks about each change as soon as its lesson is done. It shows what
failed, as the analyst found it; what the change does; and a commit of the change, with
the command to inspect its code (`git -C <library> show <commit>`).

A change to a node file that reaches beyond the job it was made for always waits for you,
whatever `approve` and `approve_edits` say, even in training. The checks record which lines
of the old node ran when the tree walked the job, and the node's examples, and map the
change to them. Lines the job never ran are listed with the branch they are in, such as
"Also changes lines 160-190 of hung-command.py (the host-drain-osd-not-scheduled branch),
which this job never ran". If they repair an example that no longer reached its path, it
says which. The checks also walk again the jobs triaged before whose path goes through the
changed node, and list every job whose path changes. A job that nobody answered, and that
newly reaches a done leaf or moves from one leaf to another, holds the change too. The box,
`qa_triage pending` and the commit message all say the same.

If you keep the change, it is checked again against the library as it is now, and then
pushed to the shared library for everyone. If you reject it, it is set aside. If others
have changed the library since the change was made, keeping it first makes the change
again on top of theirs, keeping both sides' jobs and issues. If the change then fails a
check, or both sides changed the same thing, a box says which, and offers to have the
analyst make the change again for the library as it is now (`revise N` at the review's
prompt; this costs AI). The revision waits for your approval in place of the old change.

When the review opens, it offers to go through any changes that are already waiting, such
as ones from an earlier review. Press `A` to go through every waiting change at any time,
even while an agent is working; the line above the keys shows how many are waiting.
If you keep none of them, `A` then asks about each change kept here and not pushed yet,
as when a push failed: push it or drop it (see `push` above). No one else has those
until they are pushed, and the line above the keys shows how many there are too.
Outside the review, `qa_triage pending` lists both, with their commits. See
[The shared library](design.md#the-shared-library) for how a change is shared, and the
`approve` and `approve_edits` settings.

## Training on what people decided

`answers`, `score`, `remember`, `teach`, `settle`, `stale` and `outcomes` learn from what
people wrote about failures, on the RADOS wiki and the tracker: see
[Learning from what people decided](design.md#learning-from-what-people-decided).
`answers` reads the RADOS team's MAIN page by default. `--page` reads one of its release
pages instead (`SQUID`, `TENTACLE`, `UMBRELLA`), and `--project crimson` the Crimson
team's MAIN page, which has a section for each run reviewed.

## The source a job ran

qa_triage checks out the source a job ran from the ceph clone you run it in or, outside
one, from the clone it lives in (the `git` setting can name another). It makes a git
worktree at the commit in the job's config (`sha1`), and another at the qa suite's
commit (`suite_sha1`) if that differs. If the clone does not have a commit (for example,
one on a wip branch in ceph-ci), it fetches the commit by its id from the repository the
config names, without adding a branch or a tag. Each commit gets one worktree, shared by
every job that ran it, in `~/.cache/qa_triage/worktrees/<sha1>` (the `worktrees`
setting). Remove a worktree with `git worktree remove` when you no longer need it.

```
$ qa_triage checkout <run>/<job>
source: ~/.cache/qa_triage/worktrees/7d00fbae1783542d04759ef48371951d26d878f1
```

The analyst gets the worktrees as `source/` (and `suite/`) in its evidence, so it can read
the code the logs point at, such as a qa task or the function that asserted. The `git`
setting can name another clone, or `none` for no checkouts. The fix check uses the same
clone.

## Cleaning up

qa_triage leaves things on your computer: the job files it downloads, the output of each
run, source checkouts (git worktrees of your ceph clone), the analyst's work folders, saved
lookups, and a chat for each AI call, kept by Claude (in `~/.claude`) and by Bob (in its
database). They add up to many gigabytes. `qa_triage clean` deletes them.

```
qa_triage clean                    # a screen: choose the runs and leftovers to delete
qa_triage clean --older-than 30    # delete what has not been used for 30 days
qa_triage clean --all              # delete everything, as Clean up and exit does
qa_triage clean --all --dry-run    # list what would be deleted, and delete nothing
```

`--older-than` and `--all` list what they will delete, with sizes, and ask `Delete them?
[y/N]` unless you give `--yes`. `--dry-run` lists and deletes nothing.

`--all` keeps what is not shared yet, and says so: commits in the library clone that are not
pushed, changes in it that are not committed, and changes waiting for your approval. Add
`--drop-unshared` to delete those too.

The AI chats that go are those made in qa_triage's own folders: the cache, the source
checkouts, and any folder you give with `--within DIR` (for runs you triaged with `--out`
somewhere else). Chats made in other folders are never touched. Claude's chats are deleted
by removing their files. Bob has no command for deleting a task, so qa_triage deletes
the rows from `~/.bob/db/bob.db` itself, in one transaction, and checks first that the
database looks as it expects. A task that is running stays.

Source checkouts are removed with `git worktree remove` (never `--force`). If git refuses,
for example because you changed a file in one, it is left and the reason is shown.

Only one qa_triage may clean at a time, and not while another is running: every qa_triage
holds a shared lock on `<cache>/.in-use`. If another is using the cache, `clean` stops and
says so.

In the review and in watch, press `o`, then choose:

- **Clean up** opens the same screen. The runs that are open in this process are marked
  `open` and cannot be chosen. It will not start while AI is working in the background.
- **Clean up and exit** shows what would be deleted, with sizes, and what stays (your
  settings and keys, and qa_triage's own code), then asks. When you say yes, qa_triage
  exits, then deletes everything, and prints what it deleted and the space it freed. The
  Python environment goes last, and is made again the next time you start qa_triage.

In the cleanup screen, `↑↓` move, space ticks, `a` ticks everything not used for N days (it
asks N, 30 by default), `s` sorts the runs by date, size, or last use, `d` deletes what is
ticked after showing you the list, `?` shows help and `q` goes back.

## Setup

`qa_triage setup` opens a page of the settings that matter most. It shows what each one
is for and its current value. qa_triage opens the page by itself the first time it runs
with no config file, and in a review, `o` opens it over the run.

On the page, enter changes a setting (from a menu, where there are choices), `c` checks
all of them, `a` sets up what it can automatically, and `s` saves them to your config
file, `~/.config/qa_triage/config.yaml`.

`a` looks at what this machine has: whether the archive host answers over ssh and has
the archive (if not, it tells you to connect to the VPN or choose https), the editors
there or here, a ceph clone (if you did not run qa_triage in one), and a tracker key. It
sets what it found, shows what it found beside each setting, and leaves the rest to you.
It never chooses an AI agent, because that costs money: the judge stays none until you
choose one, and it tells you which agents are installed here. The page does this by
itself the first time, before a config file is saved. `qa_triage setup --auto` does the
same with no page, and saves. The settings are:

- the judge and the analyst: each kind of agent installed here, any agent from your
  config, or any other you type, with its model. The check is whether the agent can run
  here.
- the API keys (see [Keys](#keys)): your tracker.ceph.com key, which is checked by
  asking the tracker whose key it is, and the key of any agent that needs one. A key you
  paste is saved in a file only you can read. The config names that file, and never holds
  the key itself.
- where the job files are read from. The check is whether the archive host answers.
- the ceph clone for checkouts and the fix check, and the limits on lessons.
- how many log lines a result shows for each line the judge quotes; the editor that
  `qa_triage open`, and `e` in the review's walkthrough, use to open a log at a line,
  and where it runs (the check is whether it is there); and where the review opens a
  program beside its screen (`panes`: a pane of tmux, iTerm2 or WezTerm, or here).
- whether a change to the records or the tree is asked about, kept, or held for
  `qa_triage pending` (`approve`); and, on the review's full screen, whether the mouse
  starts on, its keys, and whether the judge is asked about every group as soon as the
  review opens.

Any setting of [Config files](#config-files) can be set there by hand as well.

## Output

In `runs/<run>/` in the cache (`~/.cache/qa_triage`), or in `--out`:

- `report.md`: every job's verdict and whether it matched, the path it took through the
  graph, and why. This includes each answer of the tree and each check of the records,
  with the log lines it was decided by shown in full underneath (what was found is in
  bold, and each line is a `file:line` link to the file in the archive). It also includes
  the judge's explanation, with the log lines that contain what it quotes shown
  underneath.
- `drafts/qa-tracker-comment.md`: a comment for the batch's QA tracker, listing the
  known problems with their jobs and the jobs that need investigating.
- `drafts/wiki.textile`: the run's section for the RADOS wiki of reviewed runs.
- `drafts/sighting-<id>.md`: one comment per known problem, listing the new
  occurrences (`/a/<run>/<job>`) for its tracker.
- `drafts/records/<job>.yaml`: draft problem records for the new failures, placed
  where the tree put them, with regexes made from the facts it found.
- `results.json`: the same verdicts, for other tools.
- `judge/<job>/`: the evidence and prompts each judge was given, and its raw output.
- `learn/<job>/`: the analyst's evidence, answers and `analysis.md`, for each group
  the run learned from.

## Agents and config

The judge and the analyst are AI agents you choose; neither is needed. What each does is in
[The judge and the analyst](design.md#the-judge-and-the-analyst).

### Providers

| Provider | What runs | Spec |
|---|---|---|
| `bob` | IBM Bob Shell 2.0.6 or later, `bob run` (headless) | `bob` |
| `claude` | Claude Code, `claude -p` | `claude`, `claude:haiku` |
| `goose` | [goose](https://github.com/block/goose), `goose run`, with any of its providers: Anthropic, OpenAI, Google, Ollama, OpenRouter and more | `goose:anthropic/claude-sonnet-4-5` |
| `ollama` | a model served by [Ollama](https://ollama.com), such as Gemma, Llama or Qwen | `ollama:gemma4:26b` |
| `openai` | any OpenAI-compatible chat API: OpenAI, vLLM, llama.cpp's server, LM Studio, LiteLLM, OpenRouter | `openai:gpt-5`, `openai:<model>@http://host:8000/v1` |
| `cmd` | any command that reads the prompt on stdin and prints the answer's JSON | `cmd:my-agent --json` |

See [The judge and the analyst](design.md#the-judge-and-the-analyst) for how each reads the
files.

If an agent cannot answer anything until it is set up again, for example because its
license has not been accepted, it does not take its key, or it is too old, qa_triage
says why the first time it fails. It then asks that agent nothing more until you fix it
and start qa_triage again, and the review's status line marks it "CANNOT ANSWER". Run
the agent by itself once (for Bob Shell, `bob`) to see what it needs.

### Config files

Settings are read from `~/.config/qa_triage/config.yaml` (yours) and then
`./qa_triage.yaml` (a project's), or only from the files given with `--config` (or
`$QA_TRIAGE_CONFIG`). Options override them, and `--set key=value` overrides any
setting, so a script or an agent can do everything from the command line. Paths are
relative to the file they are in.

```yaml
judge: [gemma, haiku]     # a free local model first, then a cheap hosted one
analyst: claude           # a strong model, run once per problem; leave it out for none
learn_max: 5
corpus: [~/.cache/qa_triage/runs/*/results.json]
agents:
  gemma:
    provider: ollama
    model: gemma4:26b
    context: 32768        # Ollama cuts prompts longer than its context
  haiku:
    provider: claude
    model: haiku
    budget_usd: 0.5
```

[examples/](../examples/) has a file for each provider, and
[examples/config.yaml](../examples/config.yaml) lists every setting.
`qa_triage config` shows the settings in force, the files they came from, and the
judge and analyst they give, and `--judge` and `--analyst` take an agent's name from
the config or a spec, such as `--judge ollama:gemma4:26b,claude:haiku`.

The report lists the cost each agent reported, in its own unit: Bob Shell's own
unit, dollars for Claude Code, and dollars for an `openai` agent given a `price`.

### Keys

qa_triage needs no key to triage a run: pulpito and qa-proxy are public, the archive
host is reached with your own ssh access, and the tracker and GitHub can be read
anonymously. Keys let it read more, as you, and each AI agent needs its own:

| Key | What it gives | Where qa_triage finds it |
|---|---|---|
| tracker.ceph.com API key (on your account page, "API access key") | the tracker read as you: every issue and search result your account may see, the RADOS wiki of reviewed runs (`answers`), and commenting on issues (`sightings`, `track`) | `$REDMINE_API_KEY`; else the file the `tracker_key` setting names, which holds the key, or a JSON object with it as `tracker.ceph.com_token`; else `~/.redmine_key` |
| GitHub | pull requests, read for what fixed a problem and the PRs a run tests (`outcomes`, lessons, doubts, `watch --prs`), and commented on when you ask (`i`); without a sign-in GitHub allows 60 requests an hour | `gh`, if it is installed and signed in (`gh auth login`); else `$GITHUB_TOKEN`; else the file the `github_key` setting names, which holds the token, or a JSON object with it as `github_token` |
| ssh access to the archive host | the job files, read where they are (the default, `trial200`, needs the Sepia VPN) | your ssh config and agent; `--archive https`, or `--archive /a` where the archive is mounted, needs none |
| push access to the library | `share`: pushing what was learned, and proposing it as a pull request | your git credentials for the `db` repository, and `gh` for the pull request |

The agents' keys, in alphabetical order; this is not a recommendation of one over
another:

| Agent | Key | Where it is read |
|---|---|---|
| Bob Shell (IBM Bob) | an IBM Bob API key, even when you are signed in, because qa_triage runs it headless | `$BOB_API_KEY`, or the file the agent's `key_file` setting names (the setup page keeps a pasted key in such a file) |
| Claude Code | a signed-in `claude`, or an Anthropic API key | Claude Code's own sign-in, or `$ANTHROPIC_API_KEY` |
| goose | the key of the provider it uses | goose's own configuration (`goose configure`) |
| Ollama | none: the model runs here, or on the host the agent's `url` names | |
| OpenAI-compatible API | the service's key, if it needs one | the variable the agent's `api_key_env` names (`OPENAI_API_KEY` by default); none for a local server |
| `cmd` | whatever the command needs | the command's own environment |

The setup page takes both: choose the Tracker key or GitHub token row. Each shows how to
make the smallest key that works, and can open the page that makes it. The tracker has
one kind of key, with all your account's rights. For GitHub, a signed-in `gh` needs no
token. Otherwise, to read only, use a fine-grained token with access to public
repositories and no permissions. To comment on PRs too, use a classic token with the
`public_repo` scope alone or, if the ceph organization allows fine-grained tokens, one
for ceph/ceph with Pull requests: read and write. The page checks a key as soon as you
give it, to see whose it is and, for GitHub, whether it can comment on PRs.

No config file holds a key, only the name of a file that does, which the setup page makes
readable by you alone. qa_triage reads the tracker key to send it to the tracker, and an
agent's `key_file` to put the key in that agent's environment. It reads no other
credential, and sends each key only to the service it is for.

## Broad leaves

The tree explains how a job failed, and the records attached to its leaves say which
known problem it is. Sometimes the tree stops at a symptom that many problems share,
such as an error in the cluster log. Its explanation then looks complete when it is not,
and only the records' regexes can tell the problems apart.

`qa_triage remember` keeps a file, `tree-stats.yaml`, beside the memory. For each path of
the tree it records:

- how many jobs from the answered runs went through the path, how many ended at it, and
  how many of those ended conclusively;
- how many issues people placed the jobs ending there in;
- how many of its signatures (the path, plus what told the job apart there) people placed
  in more than one issue, which the tree cannot tell apart.

A leaf is broad if 4 or more records are attached to it, or 2 or more of its signatures
were placed in more than one issue. `qa_triage tree` lists the broad leaves and the nodes
no job reached.

A lesson or a doubt about a job that ends at a broad leaf asks the analyst to split the
leaf. The analyst is given `leaf.txt`, the leaf's numbers, its records with their checks,
and the jobs people placed there, by issue (from the memory). It may read those jobs'
logs, has more requests per round, and gets twice the lesson budget. The review says so
before asking. Every change is checked like any other. In training, `teach --leaves
broad` gives those lessons to a stronger analyst than the rest.

## The database

The YAML files stay what everyone changes and reviews. `qa_triage sql` makes an SQLite
database of them, and of the runs triaged on this computer, in the cache
(`library.sqlite`), each time it runs, and runs a read-only query on it:

```
qa_triage sql                                  # the records by suite
qa_triage sql --tables                         # its tables and views
qa_triage sql "SELECT label, title, last_seen FROM records WHERE suite = 'fs'
               ORDER BY last_seen DESC"
qa_triage sql "SELECT problem, COUNT(*) FROM results WHERE verdict != 'new'
               GROUP BY problem ORDER BY 2 DESC"   # the problems seen most here
```

Its tables are `records`, `record_suites`, `examples`, `fixes`, `also`, `settled`,
`memory`, `runs`, `results` and `marks`, and the view `suites`; `--tables` prints
their columns. The file is this computer's, and never committed.

## Commands

```
qa_triage watch [<run> ...] [--days N] [--top N]   # the commonest failures of runs
qa_triage watch --prs mine|<PR>,<PR> [--user <names>]   # ... of the runs of PRs
qa_triage watch --review <branch or issue> [--suite S]   # all its runs of a suite, as
                                      # one review
qa_triage run <run name or pulpito URL> [--judge ...] [--analyst ...]
                         [--jobs 631086,631204] [--known <file>] [--check [blind]]
qa_triage review <run> [--judge ...] [--analyst ...]   # work through it, full screen
qa_triage release <run> [--judge ...] [--since <run>,<run>]   # which failures of a
                                      # release run need a person: may be regressions
qa_triage skills [<name>] [--install <folder>]   # task recipes for an AI agent
qa_triage doubt <run>/<job> [--says <id>|new] [--why ...] [--interactive]
qa_triage settle <run>/<job> <id>|new --why ...  # say what a job is, as a person.
                                      # The records (or the analyst's change, kept when
                                      # it disputed the people) must already place it
                                      # there. Scores use it instead of the wiki's and
                                      # the tracker's answers
qa_triage open <run>/<job> [<file>[:<line>]]   # open a job's log in your editor at a
                                      # line a result cites, to check it
qa_triage files <run>/<job> [<glob>]  # the files of a job's archive
qa_triage checkout <run>/<job>        # check out the source the job ran
qa_triage clean [--older-than DAYS | --all] [--dry-run]   # delete what qa_triage
                                      # keeps on this computer
qa_triage verify [<problem id> ...]   # check records and nodes against
                                                # their examples, and the settled jobs
qa_triage lint [--tidy]               # validate the records; each is kept in the
                                      # folder of a suite its examples ran,
                                      # problems/<suite>/, and --tidy moves it there
qa_triage index [--out <dir>]         # a web site of every record: a card for each
                                      # suite (rados, fs, ...), and a page for each
qa_triage serve [--port N] [--open] [--install-launcher]   # the same site on this
                                      # computer, to triage runs and mark their failures
qa_triage sql ["<query>"] [--tables] [--json]   # the library and the runs triaged
                                      # here as an SQLite database, made again in the
                                      # cache: query it, or see the records by suite
qa_triage answers [--tracker]         # people's answers, from the RADOS wiki or the
                                      # tracker's issues, for run --known
qa_triage answers --project crimson   # the Crimson team's page of reviewed runs
qa_triage score --answers <dir>       # how often the runs triaged agree with them
qa_triage remember --answers <dir>    # the library's memory of what people answered,
                                      # and how broad each leaf of the tree is
qa_triage tree                        # how the tree does: how much it explains, its
                                      # broad leaves, and its nodes no job reaches
qa_triage paths                       # keep where the tree takes each job of the library
qa_triage teach --answers <dir>       # teach their commonest mistakes, one lesson each
                [--leaves broad|narrow]  # only those that split a broad leaf, or not
qa_triage outcomes [--learn]          # learn from what people wrote on the trackers
qa_triage share                       # propose what was learned to the library
qa_triage pending                     # the changes that wait for your approval, or to be pushed
qa_triage stale [--days N]            # the records that may be out of date
qa_triage setup [--auto]              # choose the settings and keys; --auto sets up
                                      # what it can from what this machine has
qa_triage config                      # show the settings in force
python3 -m unittest discover -s tests -t tests  # offline tests
```

Every command takes `--config <file>` and `--set <key>=<value>` before its name,
e.g. `qa_triage --config examples/claude.yaml run <run>`.
