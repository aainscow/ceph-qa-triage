"""A process crashed, or dumped core: which, and how? A daemon's crash is in its
output in teuthology.log; where it is not, as a standalone test's daemons write none
there, teuthology's look at the core file names the program, and a daemon's crash is
then in its own log. How it crashed (an assert, an abort or a signal) is the next
question: an assert or abort names where, and a generic one, or any signal, needs more
from the daemon's log before it tells one problem from another.

Besides the crash itself, each daemon's crash has the facts of its stack (top, the bare
names of its first frames; function_name and caller, for an assert or abort) and, from
the daemon's own log, wherever the crash was found, its file (log), the name of the
thread that crashed (thread_name), and the last line of that thread before the crash
that says something went wrong (before)."""

import re

from qa_triage.tree.common import (at, cores, crash_in_log, daemon, daemon_hits, failure,
                                   first_crash, frame_lines, frames, log_facts, logged_crash,
                                   stack, stack_facts)
from qa_triage.tree.core import go, node

# Jobs it was written or checked for, with the path each takes.
EXAMPLES = {
    'lflores-2026-07-17_23:28:16-rados-wip-lflores-testing-3-2026-07-17-1417-distro-default-trial/374634': 'crash/abort',
    'skanta-2026-03-25_22:46:45-rados-wip-bharath8-testing-2026-03-25-1848-distro-default-trial/122164': 'crash/client',
    'skanta-2026-03-25_22:46:45-rados-wip-bharath8-testing-2026-03-25-1848-distro-default-trial/122186': 'crash/assert',
    'skanta-2026-03-31_12:00:11-rados-wip-bharath12-testing-2026-03-30-1431-distro-default-trial/127709': 'crash/client',
    'skanta-2026-04-09_03:57:47-rados-wip-bharath16-testing-2026-04-08-1405-distro-default-trial/141122': 'crash/assert',
    'skanta-2026-06-02_04:58:02-rados-wip-bharath3-testing-2026-06-02-0837-distro-default-trial/253356': 'crash/abort',
}


def own_log(ctx, who, message='', signal=''):
    """The facts that who's own log gives about a crash that teuthology.log has, by its
    assert's or abort's message, or else its signal."""
    crashed = crash_in_log(ctx, who, message, signal)
    return log_facts(ctx, crashed) if crashed else {}


@node('crash', 'Which process crashed, and how?')
def crash(ctx):
    first = first_crash(ctx)
    if not first:
        return core_dump(ctx)
    who, host = daemon(first)
    kind = who.split('.')[0]
    asserts = daemon_hits(ctx, 'failed_assert', who)
    where = daemon_hits(ctx, 'in_function', who)
    function = ctx.match('in_function', where[0]).group(4) if where else ''
    facts = {'daemon': who, 'daemon_type': kind, 'host': host}
    if asserts:
        hit = asserts[0]
        source, line, message = ctx.match('failed_assert', hit).groups()[2:]
        source = re.sub(r'^.*?/src/', '', source)
        branch = 'assert' if message.startswith('FAILED') else 'abort'
        in_function = f' in {function}' if function else ''
        top = frame_lines(ctx, who, hit.line)
        # With the top of its backtrace, which says where it was called from.
        return go(branch, f'{who} on {host}{at(hit)}: {message} at {source}:{line}'
                          f'{in_function}', where[0] if where else None, hit,
                  *top.values(),
                  key=f'{kind} {source} {message}{in_function}', source=source,
                  line=line, message=message, function=function,
                  frames=' < '.join(top), **facts,
                  **stack_facts(stack(ctx, who, hit.line), function),
                  **own_log(ctx, who, message=message))
    signals = daemon_hits(ctx, 'signal', who)
    signal = ctx.match('signal', signals[0]).group(3) if signals else 'a signal'
    top = frames(ctx, who, first.line)
    return go('signal', f'{who} on {host} got {signal}{at(first)}' +
                        (f', in {" < ".join(top)}' if top else ''), first,
              key=f'{kind} {signal} in {" < ".join(top) or "?"}', signal=signal,
              frames=' < '.join(top), **facts, **stack_facts(stack(ctx, who, first.line)),
              **own_log(ctx, who, signal=signal if signals else ''))


def core_dump(ctx):
    """No daemon's crash is in teuthology.log: a core file says which program it was.
    A daemon's, as a standalone test's are, has its crash in its own log; any other
    program's is a client's."""
    found = cores(ctx)
    daemons = [(program, who, hit) for program, who, hit in found if who]
    for program, who, hit in daemons:
        crashed = logged_crash(ctx, who)
        if not crashed:
            continue
        kind = who.split('.')[0]
        facts = {'daemon': who, 'daemon_type': kind, 'host': '', 'core': program}
        top = ' < '.join(crashed['frames'])
        # Its log, which it gives as log already, and what the log says around the crash.
        more = log_facts(ctx, crashed['hit'], crashed['thread'], crashed['window'])
        more.pop('log')
        if crashed['message']:
            message, source = crashed['message'], crashed['source']
            function = crashed['function']
            in_function = f' in {function}' if function else ''
            return go('assert' if message.startswith('FAILED') else 'abort',
                      f'{who} dumped core{at(hit)}; its log says: {message} at '
                      f'{source}:{crashed["line"]}{in_function}', hit, *crashed['lines'],
                      key=f'{kind} {source} {message}{in_function}', source=source,
                      line=crashed['line'], message=message, function=function,
                      frames=top, log=crashed['file'], thread=crashed['thread'], **facts,
                      **stack_facts(crashed['stack'], function), **more)
        signal = crashed['signal'] or 'a signal'
        return go('signal', f'{who} dumped core{at(hit)}; its log says it got {signal}' +
                            (f', in {top}' if top else ''), hit, *crashed['lines'],
                  key=f'{kind} {signal} in {top or "?"}', signal=signal, frames=top,
                  log=crashed['file'], thread=crashed['thread'], **facts,
                  **stack_facts(crashed['stack']), **more)
    if daemons:
        program, who, hit = daemons[0]
        return go('signal', f'{who} dumped core{at(hit)}, and its log has no crash in it',
                  hit, key=f'{who.split(".")[0]} core, no crash logged', signal='a core dump',
                  frames='', daemon=who, daemon_type=who.split('.')[0], host='', core=program)
    others = [found_one[0] for found_one in found]
    return go('client', 'no daemon logged a crash, so it was a client or a test program' +
                        (f': the core is {others[0]}\'s' if others else ''),
              found[0][2] if found else ctx.first('coredump') or failure(ctx),
              **({'core': others[0]} if others else {}))
