"""The tags bug_scrub keeps on the tracker, in its Tags, for everyone to see and filter
the lists by:

    teuthology-top-10   the ten open issues teuthology saw in the most QA runs in the
                        last four weeks: bug_scrub adds it to those and takes it off
                        any other, so that exactly ten have it
    many-duplicates     an issue that MANY or more issues are related to as duplicates
    data-integrity      a bug that reports data corruption or loss
    new-reporter        a new issue whose reporter has reported few before

The last three bug_scrub only adds: a person may have tagged an issue so, and it never
takes off a tag it did not put on for a reason that has gone, but the hit list's.

A scrub plans the changes: [Change] of the issues whose tags it would change, from what
their snapshots say they are tagged with. They are sent together, once a person has
seen them all and said yes, each as an update that only tags (no one is mailed of
it), from the issue's tags as its page has them then.
"""

from dataclasses import dataclass, field

from . import profile

HIT_LIST = 'teuthology-top-10'
MANY_DUPLICATES = 'many-duplicates'
DATA_INTEGRITY = 'data-integrity'
NEW_REPORTER = 'new-reporter'
KEPT = (HIT_LIST, MANY_DUPLICATES, DATA_INTEGRITY, NEW_REPORTER)
TOP = 10
# How many duplicates are many.
MANY = 3
# A reporter of at most this many issues is new.
NEW_AT_MOST = 2


@dataclass
class Change:
    issue: int
    add: list = field(default_factory=list)
    remove: list = field(default_factory=list)
    why: list = field(default_factory=list)

    def line(self):
        said = [f'+{t}' for t in self.add] + [f'-{t}' for t in self.remove]
        return f'#{self.issue}: {", ".join(said)}: {"; ".join(self.why)}'


def hit_list(facts):
    """[Facts] of the issues teuthology saw most in the last four weeks, the most seen
    first, at most TOP of them; an issue must have been seen in two runs or more."""
    seen = [f for f in facts if f.window >= 2]
    seen.sort(key=lambda f: (-f.window, -f.week, tuple(-ord(c) for c in f.last_seen), f.issue))
    return seen[:TOP]


def wanted(facts):
    """{tag: {issue: why}} of the issues each tag bug_scrub keeps should be on."""
    out = {tag: {} for tag in KEPT}
    for rank, f in enumerate(hit_list(facts), 1):
        out[HIT_LIST][f.issue] = f'number {rank}: {f.seen()}'
    for f in facts:
        if len(f.duplicated_by) >= MANY:
            out[MANY_DUPLICATES][f.issue] = f'{len(f.duplicated_by)} issues duplicate it'
        if f.corruption:
            out[DATA_INTEGRITY][f.issue] = f'it reports "{f.corruption}"'
        if f.new and f.reported is not None and f.reported <= NEW_AT_MOST:
            out[NEW_REPORTER][f.issue] = (f'{f.reporter} has reported {f.reported} '
                                          f'issue{"" if f.reported == 1 else "s"}')
    return out


def plan(facts, held=None):
    """[Change] of the tags bug_scrub would change: each tag it keeps added to the issues
    that should have it and do not, as facts says they are tagged, and the hit list's
    taken off those that should not, of facts or among held, {tag: [issue]}, the
    issues the tracker said have it (as those the scrub did not look at, closed since)."""
    want = wanted(facts)
    has = {f.issue: set(f.tags) for f in facts}
    for tag, issues in (held or {}).items():
        for n in issues:
            has.setdefault(n, set()).add(tag)
    changes = {}

    def change(n):
        return changes.setdefault(n, Change(n))
    for tag in KEPT:
        for n, why in sorted(want[tag].items()):
            if tag not in has.get(n, set()):
                change(n).add.append(tag)
                change(n).why.append(why)
    for n, tags in sorted(has.items()):
        if HIT_LIST in tags and n not in want[HIT_LIST]:
            change(n).remove.append(HIT_LIST)
            change(n).why.append('no longer among the ten teuthology saw most')
    return [changes[n] for n in sorted(changes)]


def held(tracker, project):
    """{tag: [issue]} of the open issues of project the tracker says have each tag
    bug_scrub keeps."""
    name = profile.current.tags_field
    return {tag: tracker.tagged(tag, project, field=name) if name else tracker.tagged(tag, project)
            for tag in KEPT}
