# qa_triage

Triage the failed jobs of a Ceph [teuthology](https://github.com/ceph/teuthology) QA
run: find the ones that are already-known problems, and hand the rest to a person
with the evidence gathered and a draft tracker comment ready.

Most failures in a QA run are problems someone has already seen and filed. Matching
them to their trackers by hand takes reviewers hours, and asking an AI agent to
read every log is slow and expensive. This tool does most of the matching with plain
log checks that use no AI at all, and uses an agent only for the failures the checks
cannot place, one call per distinct failure. Each time it runs with an agent, it also
learns: it changes its records so that the log checks place those failures by
themselves from then on, so every run needs less AI than the one before.

```
$ qa_triage run https://pulpito.ceph.com/<run>/ --judge claude:haiku
21 jobs: 11 duplicate, 10 new
Report: triage/<run>/report.md
Drafts: triage/<run>/drafts/
```

Nothing is ever posted: the output is a report and draft comments for a person to
check and post. Nothing is committed either: what the records learn is left in the
working tree, for a person to review with `git diff` and commit.

## How it works

Each known problem is a YAML record in [problems/](problems/), named after its
tracker. A record says which jobs it can apply to, which log lines identify it, and
which PR fixes it. See [CONTRIBUTING.md](CONTRIBUTING.md).

Every failed or dead job of the run goes through this decision graph:

```mermaid
flowchart TD
    A[prefilter: records whose match keys fit the job] -->|none| J
    A --> B[confirm: run each record's log checks]
    B -->|no record passes| J
    B -->|several pass| AMB[ambiguous]
    B -->|one passes| F[fix-check: is the record's fix in this build, or under test?]
    F -->|yes| SAF[seen-after-fix]
    F -->|no or unknown| DUP[duplicate]
    J[group by failure reason; the judge sees one job per group] -->|no judge| NEW[new]
    J --> Q[verify-quotes: is every line the judge quoted in the evidence?]
    Q -->|judge says new or unsure, or a quote is missing| NEW
    Q -->|yes| F2[fix-check] --> PROB[probable-duplicate]
```

- **Log checks first, no AI.** The prefilter uses only the job's description and
  failure reason from pulpito. The confirm checks are regexes over the job's archived
  files, such as `teuthology.log`, daemon logs or the journal, searched where the
  archive is (see [Where the job files are](#where-the-job-files-are)). A record's
  checks look for the cause, not the symptom: for example the line in an OSD log that
  shows why a read was bounced, not just the test's assertion.
- **Fix check.** If a record lists its fix with the merge's `git describe` (the
  tracker's "Fixed In" field), a match in a build that already contains the fix is
  escalated as `seen-after-fix`: the fix did not work, or the problem came back.
  For a test problem (`kind: test`), whose fix is in `qa/`, it is the commit of the
  qa suite the job ran that must contain the fix; it differs from the build's when
  a run tests a suite branch. The same happens when the fix is one of the PRs the
  run tests. The tool finds the
  run's QA tracker on tracker.ceph.com by its branch, and reads the PRs it lists.
- **Judges for the rest.** Jobs that no record matched are grouped by failure reason
  with hosts, numbers and hashes masked, so twenty jobs with the same failure cost
  one call. The judge, an AI agent, gets compacted evidence: the error lines of
  `teuthology.log`, one per template, its last lines, the results of the candidate
  records' checks, and the candidate records. It answers `duplicate` of a known
  problem with quoted log lines, `new` with a summary of what failed and where, or
  `unsure`.
- **Quotes are verified.** A `duplicate` verdict counts only if every line the judge
  quoted is in the evidence; otherwise the job is escalated. Even then the verdict
  is `probable-duplicate`, kept apart from the checked duplicates in the report.
- **The records learn.** Each group of jobs the log checks could not place, and each
  ambiguous job, is then looked at in depth, and the records are changed so that the
  checks place jobs like them by themselves; see below. For the new failures that are
  left, the tool writes draft records for a person to finish once they have filed a
  tracker.

## Where the job files are

By default the tool reads a job's files where they are: over ssh, on a sepia host
that has the teuthology archive, which needs the sepia VPN. The `archive` setting
names the host, as your ssh config names it, and the directory the runs are in
there: `trial200:/a` unless you set another. The tool runs a small program there,
[archive_host.py](qa_triage/archive_host.py), with the host's own `python3`; it lists
a job's files, searches them in place, several at a time, and sends back only the
lines it finds. Only `teuthology.log`, which the evidence copies, and files that an
analyst asks for whole cross the network. Searching the four OSD logs of one job,
505 MB compressed, took 14 seconds this way.

To download the files from qa-proxy instead, ask for it with `--archive https`, or
set `archive: https`. Files are then fetched only when a check needs them, kept in
the cache (`$QA_TRIAGE_CACHE`, by default `~/.cache/qa_triage`) up to 64 MB, and
bigger ones streamed again for every search. If the host cannot be reached, the
tool stops and says so: it never falls back to downloading by itself.

## Learning from every run

When a run has a judge, the tool learns from the jobs the log checks could not place,
after judging them. For each such group of jobs, the analyst, an agent that can read
the evidence and the whole archive, gets one job of the group and what the judge
said about it:

- if the judge placed it as a known problem, the analyst checks that, and changes
  that problem's record so that its log checks place the job;
- if the judge called it new, the tool first searches tracker.ceph.com with the
  searches the judge suggested. If they find nothing, there is nothing to learn yet:
  the group is left for a person to file, and the analyst is not asked. Otherwise the
  analyst reads the issues found, searches more if it needs to, and writes a record
  if one of them describes the failure;
- if the checks of several records matched, it decides which is right, and makes
  their checks tell the jobs apart.

Its changes are kept only if they pass the checks described below, which use no AI:
in particular, they must not change the answer for any job settled before, and must
not make a record claim any job, in this run or earlier ones, that failed in a
different way. Then the run is triaged again with the changed records, so the report
shows what the log checks now place by themselves, and the report lists what was
learned.

The analyst is set in the config file or with `--analyst` (see
[Agents and config](#agents-and-config)); without one, the last of the judge's agents
analyses, reading the files itself. `--analyst none` learns nothing. `--learn-max`
limits how many groups one run learns from (5 by default); the rest are left for
later runs. A run with no judge uses no AI, and learns nothing. Learning from one
group costs about as much as a few dozen judge calls, but only once: later runs
place those jobs for nothing.

## Questioning a result

Anyone, a person or an agent, can say that a result is in doubt:

```
$ qa_triage doubt <run>/<job> --says 81136 --why "the reviewer says 81136"
```

The analyst, an AI agent (see [Agents and config](#agents-and-config)), finds out
what made the job fail, decides whether the result was right, and if it was wrong,
changes the records to get it right. It gets the evidence a judge gets, every
record, and the list of files in the job's archive; it can ask the tool to search
any of those files, such as the daemon logs, to copy small ones, and to search
tracker.ceph.com and read issues. It can also read the source the job ran (see
[The source a job ran](#the-source-a-job-ran)). `--says` is optional, and the
analyst can disagree with it.

The tool then checks the analyst's answer, without any AI:

- every line the analyst quotes must be in the evidence;
- with the changed records, the doubted job must get the analyst's answer;
- every example of a record, and every job settled before, that a changed record
  could apply to must still get its own answer;
- every other job triaged before (the `results.json` of earlier runs, see
  `--corpus`) whose result the change would alter must have failed the same way as
  the doubted job or one of the record's examples: the same failure reason, with
  hosts, numbers and ids masked. This keeps a record from quietly claiming jobs that
  failed for other reasons, which no settled job may cover yet;
- a new record's tracker must be a problem, not a QA batch, a backport or an issue
  closed as a duplicate;
- a new record must name its tracker's fix with the version it was merged in, if
  the tracker gives one, so that the fix check can escalate later sightings.

If a check fails, the analyst is told which and asked again, up to three times.
Once the checks pass, the changed records are written to `problems/` and the job is
settled: its answer is added to `labels/`, so that every later change to the
records is checked against it too. That is how the records learn. Nothing is
committed: the changes are left in the working tree for a person to review.

If the analyst's answer differs from the one `--says` expected, nothing is written,
and a person needs to decide. With `--interactive`, a person sees each answer, the
diff of the records and the results of the checks, and can tell the analyst what is
wrong before accepting it; the analyst continues the same session. `--dry-run`
writes nothing. The evidence, the analyst's answers and the checks' results are in
`triage/<run>/doubt-<job>/`.

## The source a job ran

qa_triage lives in a ceph clone, and checks out from it the source a job ran: a git
worktree at the commit in the job's config (`sha1`), and another at the qa suite's
commit (`suite_sha1`) if that differs. A commit the clone does not have, such as one
on a wip branch in ceph-ci, is fetched by its id from the repository the config
names, without adding a branch or a tag. Each commit gets one worktree, which every
job that ran it shares, in `~/.cache/qa_triage/worktrees/<sha1>` (the `worktrees`
setting); remove one with `git worktree remove` when you no longer need it.

```
$ qa_triage checkout <run>/<job>
source: ~/.cache/qa_triage/worktrees/7d00fbae1783542d04759ef48371951d26d878f1
```

The analyst gets the worktrees as `source/` (and `suite/`) in its evidence, so that
it can read the code the logs point at, such as a qa task or the function that
asserted. The `git` setting names another clone, or `none` for no checkouts; the
fix check uses the same clone.

## Output

In `triage/<run>/`:

- `report.md`: every job's verdict, the path it took through the graph, each check
  with the lines it found, and the judge's verdict, summary and quotes.
- `drafts/qa-tracker-comment.md`: a comment for the batch's QA tracker, listing the
  known problems with their jobs and the jobs that need investigating.
- `drafts/sighting-<id>.md`: one comment per known problem, listing the new
  occurrences (`/a/<run>/<job>`) for its tracker.
- `drafts/records/<job>.yaml`: draft problem records for the new failures.
- `results.json`: the same verdicts, for other tools.
- `judge/<job>/`: the evidence and prompts each judge was given, and its raw output.
- `learn/<job>/`: the analyst's evidence, answers and `analysis.md`, for each group
  the run learned from.

## Agents and config

AI agents have two jobs here, which suit different models:

- The **judge** looks at the jobs the log checks could not place, once per group, on
  every run. A cheap model does: it answers from compacted evidence in its prompt,
  and its quotes are checked. Several agents can be given, each asked only when the
  one before is unsure, so the cheapest goes first.
- The **analyst** learns from those jobs and answers doubts. It reads the evidence
  and the archive itself, and writes records that the gates must accept, so it
  should be a strong model; it runs only once per problem.

### Providers

| Provider | What runs | Spec |
|---|---|---|
| `claude` | Claude Code, `claude -p` | `claude`, `claude:haiku` |
| `goose` | [goose](https://github.com/block/goose), `goose run`, with any of its providers: Anthropic, OpenAI, Google, Ollama, OpenRouter and more | `goose:anthropic/claude-sonnet-4-5` |
| `ollama` | a model served by [Ollama](https://ollama.com), such as Gemma, Llama or Qwen | `ollama:gemma4:26b` |
| `openai` | any OpenAI-compatible chat API: OpenAI, vLLM, llama.cpp's server, LM Studio, LiteLLM, OpenRouter | `openai:gpt-5`, `openai:<model>@http://host:8000/v1` |
| `cmd` | any command that reads the prompt on stdin and prints the answer's JSON | `cmd:my-agent --json` |

An agent judges in one turn with no tools. One that reads the files (the analyst
always does; for a judge, add `+files` to its spec or `files: true` to its config)
can read the whole `teuthology.log` and anything else the tool has fetched. Claude
Code uses its own read tools; for the others qa_triage provides its
own (`list_files`, `read_file` and `grep` over the evidence directory): it runs them
itself for `ollama` and `openai`, and serves them to goose over MCP
(`qa_triage mcp <directory>`). For an `ollama` agent, qa_triage keeps each tool
result to a tenth of its `context`, and drops earlier ones (repeated calls first,
then the biggest) when the conversation nears it; a model that can think, such as
Gemma 4, is told not to unless its config sets `think`, because thinking fills the
same context. Agents that resume sessions (Claude Code and the chat
providers) continue one conversation over a doubt's turns; for the others, the
conversation so far is repeated in each prompt.

### Config files

Settings are read from `~/.config/qa_triage/config.yaml` (yours) and then
`./qa_triage.yaml` (a project's), or only from the files given with `--config` (or
`$QA_TRIAGE_CONFIG`). Options override them, and `--set key=value` overrides any
setting, so a script or an agent can do everything from the command line. Paths are
relative to the file they are in.

```yaml
judge: [gemma, haiku]     # a free local model first, then a cheap hosted one
analyst: claude           # a strong model, run once per problem
learn_max: 5
corpus: [triage/*/results.json]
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

[examples/](examples/) has a file for each provider, and
[examples/config.yaml](examples/config.yaml) lists every setting.
`qa_triage config` shows the settings in force, the files they came from, and the
judge and analyst they give, and `--judge` and `--analyst` take an agent's name from
the config or a spec, such as `--judge ollama:gemma4:26b,claude:haiku`.

No config holds a password or an API key: the agents take their credentials from
the environment, and qa_triage never reads them. Claude Code needs to be
logged in, or `ANTHROPIC_API_KEY` set; goose uses its own configuration (`goose
configure`); an `openai` agent reads its key from the variable its `api_key_env`
names (`OPENAI_API_KEY` by default, or none). The report lists the cost each agent
reported: dollars for Claude Code, and for an `openai` agent given a `price`.

### Safety

Teuthology logs are text written by other people and programs, so the agents are
told to treat them as data, and are limited in what they can do:

- Judges that do not read files get no tools; Claude Code is run with `--tools ""`.
- Agents that read files can only read: Claude Code gets `Read`, `Grep` and `Glob`.
  goose gets none of its own
  extensions, and the chat providers no tools of their own: both get only
  qa_triage's, which cannot read outside the evidence directory.
- The agents never reach the network: when the analyst needs more of the archive or
  a tracker search, it asks, and qa_triage fetches it.
- The tool itself never posts anything. pulpito, qa-proxy and tracker.ceph.com are
  read anonymously; the archive host is reached with your own ssh access, and the
  only program run there, archive_host.py, reads and never writes.

## Usage

Needs Python 3.9 or later and PyYAML. `qa_triage` below means `python3 -m qa_triage`
in this directory, or `python3 <this directory>` from anywhere; `pip install -e .`
installs it as a `qa_triage` command.

```
qa_triage run <run name or pulpito URL> [--judge ...] [--analyst ...]
                         [--jobs 631086,631204]
qa_triage doubt <run>/<job> [--says <id>|new] [--why ...] [--interactive]
qa_triage checkout <run>/<job>        # check out the source the job ran
qa_triage verify [<problem id> ...]   # check records against their examples
                                                # and the settled jobs
qa_triage lint                        # validate the records
qa_triage config                      # show the settings in force
python3 -m unittest discover -s tests -t tests  # offline tests
```

Every command takes `--config <file>` and `--set <key>=<value>` before its name,
e.g. `qa_triage --config examples/claude.yaml run <run>`.

- `--deep` also runs the records' expensive checks, which read big daemon logs.
- `--archive https` downloads the job files from qa-proxy instead of reading them
  over ssh where they are.
- The fix check uses `git merge-base` in the ceph clone qa_triage is in, or the one
  `--git` names, when the version numbers cannot decide.
- `--qa-tracker <number>` names the run's QA tracker, if looking it up by branch
  fails; `--qa-tracker none` skips it.
- Files downloaded with `--archive https` are cached in `$QA_TRIAGE_CACHE` (default
  `~/.cache/qa_triage`).

## Status and ideas

This is an experiment. The first records come from a RADOS QA run of October 2026,
where they placed 11 of its 21 failures with log checks alone. Checked against the
summaries that QA reviewers wrote on the RADOS QA wiki for 19 batches (22 runs,
September and October 2026), they placed 119 of the 120 jobs that the reviewers had
labelled with one of their trackers, and gave none the wrong tracker. Most of the
other failures are known problems that have no record yet. In a first test of
`doubt`, the analyst was given one job that the reviewers had labelled with a
tracker that had no record. The record it wrote placed all 18 failed jobs of those
22 runs that failed in the same test with the same error, among them the 10 other
jobs the reviewers gave that tracker.

Prior art this follows:
- OpenStack's elastic-recheck, with one query file per known bug, matched against CI logs.
- Chromium's LUCI Analysis, which clusters failures by normalised failure reason and
  links clusters to bugs through rules.
- Log template miners such as Drain, which mask a line's variables.
- Recent work on LLM triage that clusters failures first and asks the model about one
  representative of each cluster.

Next steps:
- Add records for the known problems that reviewers see most often and that have
  no record yet.
- Compare a failed job's logs with those of passing jobs of the same test, so that the
  judge sees only the lines that differ.
- Use a small local embedding model to choose the candidate records for the judge.
