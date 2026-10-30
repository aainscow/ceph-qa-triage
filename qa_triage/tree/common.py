"""What several nodes need to know about a job."""

import re

from .core import REASON, when
from .marks import DAEMON

# Tests that crash daemons on purpose: a crash in one is not a failure by itself.
INTENDED_CRASHES = re.compile(r'all/test-crash\b|rados/test_crash\.sh')
LIMIT = 200


def short(text, limit=LIMIT):
    text = ' '.join(text.split())
    return text if len(text) <= limit else text[:limit] + '...'


def failure(ctx):
    """The line where teuthology saw the job fail: the first that gives the
    failure reason, or else the first task failure; None if there is neither."""
    return ctx.first('reason') or ctx.first('task_failed')


# The cluster log's file, of the ceph task and of cephadm.
CLUSTER_LOGS = ('remote/*/log/ceph.log*', 'remote/*/log/*/ceph.log*')


def logged(ctx):
    """The line of the cluster log that the job's failure reason quotes: where the
    check of the cluster log found it, in teuthology.log, or else in the cluster
    log itself; None if neither has it."""
    if 'logged' not in ctx.found:
        found = ctx.first('cluster_line')
        quoted = re.match(r'"([^\n]+?)" in cluster log', ctx.job.reason.strip())
        words = quoted.group(1)[:REASON].split() if quoted and not found else []
        for log in CLUSTER_LOGS if words else ():
            hits = ctx.search(log, r'\s+'.join(map(re.escape, words)), words[0], max_hits=1)
            if hits:
                found = hits[0]
                break
        ctx.found['logged'] = found
    return ctx.found['logged']


def task_at(ctx, line):
    """The task that was running at line: the last one started before it."""
    started = [h for h in ctx.hits('task') if h.line < line]
    found = ctx.match('task', started[-1]) if started else None
    return found.group(1) if found else ''


def first_crash(ctx):
    """The first line that shows a daemon crash: a failed assert or a fatal signal."""
    found = [h for name in ('failed_assert', 'signal') for h in ctx.hits(name)]
    return min(found, key=lambda h: h.line, default=None)


def daemon(hit):
    """(daemon, host) whose output hit is, or ('', '')."""
    found = re.search(DAEMON, hit.text) if hit else None
    return found.groups() if found else ('', '')


def at(hit):
    """When hit was logged, for a sentence."""
    time = when(hit)
    return f' at {time:%H:%M:%S}' if time else ''


def before(hits, line):
    return [h for h in hits if h.line < line]


def after(hits, line):
    return [h for h in hits if h.line > line]
