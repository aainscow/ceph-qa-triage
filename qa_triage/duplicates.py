"""qa_triage duplicates: records whose tracker issue was closed as a duplicate of an
issue that has a record, from what the tracker says.

A job its checks match is then placed in the original's record, and a job settled in
the duplicate counts as right there (db.original_of). The record names the original in
duplicate_of, and the day this was found in duplicate_since. The analyst used to keep
two records of one failure apart by copying a confirm check into the duplicate's
exclude, so that it never matched; with duplicate_of those excludes are not needed,
and are dropped.
"""

import datetime
import re
import urllib.error

import yaml

from .learn import original


def plan(problems, tracker):
    """[(record, the id of the record it duplicates)] of the records, not yet marked,
    whose tracker issue was closed as a duplicate of an issue that has a record, and
    [(record, the issue number)] of those whose original has no record. Records of a
    pull request, and issues the tracker cannot be asked about, are left out."""
    have = {p.id for p in problems}
    found, lonely = [], []
    for p in problems:
        if p.duplicate_of or not p.id.isdigit():
            continue
        try:
            said = original(tracker(p.id))
        except (urllib.error.URLError, OSError, KeyError, ValueError):
            continue
        if not said or said[0] != 'a duplicate' or not said[1]:
            continue
        target = str(said[1])
        (found if target in have else lonely).append((p, target))
    return found, lonely


def copied(p, target):
    """The record's exclude checks that copy one of its own confirm checks, or one of the
    original's: they only kept two records of one failure apart."""
    mine = {(c.file, c.pattern.pattern) for c in p.confirm + (target.confirm if target else [])}
    return [c for c in p.exclude if (c.file, c.pattern.pattern) in mine]


def rewritten(text, original_id, today, drop):
    """The record's file text with duplicate_of and duplicate_since after its kind, and,
    if drop is every one of its exclude checks, without its exclude: the rest of the
    file as it was. None if its excludes are only partly copied (drop is a part), for
    the caller to write the record again."""
    lines = text.splitlines(keepends=True)
    out, skipping = [], False
    for line in lines:
        if skipping:
            if line[:1] in (' ', '\t', '-') or not line.strip():
                continue
            skipping = False
        if drop and re.match(r'exclude:', line):
            skipping = True
            continue
        out.append(line)
        if re.match(r'kind:', line):
            out.append(f"duplicate_of: '{original_id}'\n")
            out.append(f"duplicate_since: '{today}'\n")
    return ''.join(out)


def apply(p, target, today=None):
    """Write p's record file as the duplicate of target (a Problem): duplicate_of and
    duplicate_since, and without the exclude checks that copy a confirm. The rest of the
    file is as it was, unless some excludes are not copies, which stay."""
    today = today or datetime.date.today().isoformat()
    with open(p.source) as f:
        text = f.read()
    data = yaml.safe_load(text)
    dropped = copied(p, target)
    if not dropped or len(dropped) == len(p.exclude):
        new = rewritten(text, target.id, today, bool(dropped))
    else:
        keep = [e for e in data['exclude']
                if not any(e['file'] == c.file and e['pattern'] == c.pattern.pattern
                           for c in dropped)]
        new = rewritten(text, target.id, today, False)
        data = yaml.safe_load(new)
        data['exclude'] = keep
        from .approve import _Dumper
        new = yaml.dump(data, Dumper=_Dumper, sort_keys=False, width=100, allow_unicode=True)
    with open(p.source, 'w') as f:
        f.write(new)
    return len(dropped)
