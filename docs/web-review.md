# The review in the browser

`qa_triage serve` (Xiubo's web interface) triages runs and shows them: a home page with
a box to triage a run, a page for each run with its failures sorted by what they are,
marks (a person's answer for a job, kept as labels in a pull request to the library),
and the records of every suite. This is the plan for the rest of what the terminal
review (`qa_triage review`) does, in the same pages, without changing what they are.

## What stays as it is

- The home page, its triage box, the quick look and the triage's progress page.
- The run page (runpage.py): a report of the run, with its charts and its failures by
  what they are, that can be read by anyone and kept. It gains one button, Review.
- Marks, and the Changes page that pushes them and opens a pull request.
- The records' pages (index.py).

## What is added: the run's review

The Review button opens `/review/<run>`: the run's review, as the terminal review has
it, made by the same code (review.py), so that the two are one review seen two ways.

- The same groups, with the same numbers (review.json keeps them), and the same ticks:
  a run can be begun in the browser and finished in the terminal, or the other way.
- A list of the groups on the left: the tick, the number, what it is (known, new, a
  PR's, infrastructure, not placed), its headline, how many jobs, the record or tracker
  issue it is placed in. Filters: all, not agreed yet, to look at. The line above says
  how many groups are agreed, as the terminal's does.
- The group on the right, in tabs:
  - Summary: what the terminal's lower pane says of it (`show N`), its links live.
  - Walk-through: why it has its result, step by step, each step's log lines beside
    it with what the regex matched highlighted (walk.py, viewer.py).
  - Tracker: the issue or PR it is placed in, as the terminal's T pane shows it.
  - Files: the job's archive; History: what the judge and the analyst said before;
    PRs: the PRs under test and what they change.
- The group's actions, under it:
  - Agree (space), and, on a group a PR under test may have caused, Not the PR.
  - Answer: what the person says the group is (Xiubo's mark: known, with its tracker
    issue or PR; new; or a PR's regression), and what that does, said before it is done:
    - it is always kept as their answer, a mark, as now;
    - if the result is already that, the group is agreed too;
    - if the tree explains the failure but places it elsewhere, it can also keep a
      record for that issue now, with no AI (`track`);
    - if the tree does not explain it and an analyst is set, it can ask the analyst to
      place it there (`doubt --says`), which costs AI;
    - otherwise the training learns it from the mark later.
  - Retriage, after the library changed.
- With AI set (a judge, an analyst), and only then: Judge, Judge all, Learn, Doubt,
  Judge again, Learn again; each says what it costs, and asks before it spends. The
  changes the analyst made that wait for approval are listed, with Approve and Reject.
  Without AI, none of these are shown: the header says "AI off", and how to set it.
  Talking with an agent stays in the terminal (t), as it needs one. As in the terminal,
  a first Judge on a group is made on the click (it costs little) and what the judge
  answered before is shown for nothing; the others ask first, in a dialog that says what
  they cost. Where the tree does not explain a failure, Answer can also ask the analyst to
  place the group (a tick, off by default). With AI set, j is Judge, not "down": the
  arrows move, as in the terminal.
- The run's actions, in the header: the RADOS wiki's text, to copy; Retriage; and
  Finish, which goes through what the terminal's W does (approvals, pushes, the new
  failures' tracker issues, comments, sightings, the wiki, the QA tracker), one step at
  a time, each thing to be posted shown whole before a click posts it. As W does, it
  waits until you have agreed with every group: until then it says how many are left
  and chooses the first.
- Keys, for those who want them: up and down, space, enter, v, a for Answer, j and l
  when AI is set, ? for the rest.

## How it is made

- **One review per run, in serve's process.** serve keeps a ReviewHost for each run
  opened for review: `cli.reviewing()` builds the Review as the terminal's does, its
  `load` on a thread (seconds from the cache, minutes for a run not read before).
  A Review is never rebuilt for each click: that would triage the run again each time.
- **One action at a time per run**, on the host's own worker thread, through
  `Review.in_background(line, out)`, as the terminal's background work does (never
  `Model.command`, which changes stdout and stderr for the whole process). The page
  polls the host's status (the action, its output so far, `at_work`, `writing`,
  `waiting_for_ai`), and `review.catch_up()` follows each action. Stop stops them.
- **One owner per run.** review.json, results.json and posted.json are not safe to
  write from two processes. A run's review holds a lock (`<out>/review.lock`, flock)
  for as long as it is open, the terminal's and serve's alike; the second to come shows
  the run read-only and says where it is open. While serve holds a run's review, the
  run's deep triage is its Retriage, not another `qa_triage run` beside it.
- **JSON from the live review.** The page is drawn from the Review's own Results,
  `numbered()` and its state, not from results.json: results.json's groups are the run
  page's, which are made another way, and it leaves out what a walk-through needs.
- **AI is what the review has.** `review.judge` and `review.analyst` say whether a
  judge or an analyst is set (cli.make_judge, cli.make_analyst); the page shows their
  actions only if so. serve triages with the config's judge, as `run` does (its help
  says so).

## Safety

serve listens on 127.0.0.1 only, but any page open in the same browser can send
requests to it. As it can spend AI, write to the library, push and post, it must take
those requests from its own pages only:

- Each serve makes a random token as it starts, puts it in every page it serves, and
  takes no POST without it (header X-QA-Token). A page elsewhere cannot read it.
- Anything that triages, spends AI, writes, pushes or posts is a POST. A link to
  `/triage?run=...` still works: it shows the run and a Start button.
- A request whose Host is not 127.0.0.1 or localhost (on serve's port) is refused,
  which stops another site from reaching serve through DNS rebinding; a POST whose
  Origin is another site's is refused too.

## In steps

Each step is a change of its own, with its tests, that leaves serve working.

0. **Safety**: the token, POST for triage, the Host and Origin checks, the confirming
   page for `/triage?run=` links; serve's help about the judge.
1. **The review page, without AI**: ReviewHost and its lock (taken by the terminal
   too); `/review/<run>` with the groups, their numbers and ticks, Agree and Not the
   PR, Summary, Files, PRs, History, Retriage, the wiki's text; the AI set (or "AI
   off") in its header; the run page's Review button.
2. **Walk-through**: the steps and the log viewer, through viewer.py's Reader.
3. **Answer** and the Tracker tab: the mark, and track or doubt where they fit.
4. **AI**: Judge, Judge all, Learn, Doubt, again; the approval of waiting changes;
   shown only when the review has a judge or an analyst.
5. **Finish**: the terminal's W, a step at a time, in a panel opened by the Finish
   button (or W) once every group is agreed with (`finUnagreed`), as W waits for.
   `ReviewHost.finish()` works the steps out from the review each time
   (what was done drops out), `draft()` gives what a way would post, whole, and each post
   is a POST of its own (`post`, `sightings`, `approvals`, `qa`, `push`), run on the
   worker as an action with `Review.calling`, which does what a command line cannot
   carry: the text of a post as the person edited it. The page posts only on the click of
   the button beside the text shown; without the key a step is done by hand (copy, open
   the page). The steps whose command works out again what it posts or pushes
   (sightings, approvals, the QA tracker, push) give a digest of what they show, which the
   click sends back: if the review changed meanwhile, nothing is posted or pushed. The
   tool never edits the wiki.
6. **Read a command**: `GET /api/review/<run>/read?line=<command line>` answers
   `{line, text}` for the review commands that only look (`webreview.LOOKS`: show,
   summary, files, grep, prs and the like), for a tool that works the review from a chat
   (a chat plugin). Any other command, or a line that does not parse, is a 400
   that names the list and runs nothing.
