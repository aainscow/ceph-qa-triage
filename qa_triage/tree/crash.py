"""A daemon or a client crashed: which, and how? An assert says where; a generic
one, such as BlueStore's "unexpected error", needs more from the daemon's log
before it tells one problem from another."""

import re

from .common import at, daemon, failure, first_crash, short
from .core import done, go, judge, node, unknown
from .failures import command_name

# Frames of the crash handler and the C library, which say nothing about where
# a daemon crashed.
HANDLER_FRAMES = re.compile(r'BackTrace|handle_fatal_signal|__restore_rt|^/lib|libc\.so|'
                            r'pthread_kill|^raise|^abort|gsignal|__ceph_abort|'
                            r'__ceph_assert_fail|ceph::__ceph_assert|__GI_|^\s*$')
TOP_FRAMES = 3
# A program, in a command teuthology ran.
PROGRAM = re.compile(r'\b(ceph_test_\w+|ceph_\w+|ceph-\w+|rados|rbd|ceph)\b')


def _of(ctx, name, who):
    return [h for h in ctx.hits(name) if daemon(h)[0] == who]


def frames(ctx, who, after_line):
    """The first frames of who's backtrace after after_line, without the crash
    handler's."""
    return list(frame_lines(ctx, who, after_line))


def frame_lines(ctx, who, after_line):
    """{function: its line} of the first frames of who's backtrace after
    after_line, without the crash handler's."""
    found = {}
    for hit in _of(ctx, 'frame', who):
        if hit.line < after_line:
            continue
        function = ctx.match('frame', hit).group(4)
        if function in found:
            break
        if not HANDLER_FRAMES.search(function):
            found[function] = hit
        if len(found) == TOP_FRAMES:
            break
    return found


def assert_line(ctx):
    """The line of the assert or abort that the crash node found."""
    found = _of(ctx, 'failed_assert', ctx.facts.get('daemon'))
    return found[0] if found else None


@node('crash', 'Which process crashed, and how?')
def crash(ctx):
    first = first_crash(ctx)
    if not first:
        return go('client', 'no daemon logged a crash, so it was a client or a test '
                            'program', ctx.first('coredump') or failure(ctx))
    who, host = daemon(first)
    kind = who.split('.')[0]
    asserts = _of(ctx, 'failed_assert', who)
    where = _of(ctx, 'in_function', who)
    function = ctx.match('in_function', where[0]).group(4) if where else ''
    facts = {'daemon': who, 'daemon_type': kind, 'host': host}
    if asserts:
        hit = asserts[0]
        _, _, source, line, message = ctx.match('failed_assert', hit).groups()
        source = re.sub(r'^.*?/src/', '', source)
        branch = 'assert' if message.startswith('FAILED') else 'abort'
        in_function = f' in {function}' if function else ''
        # With the top of its backtrace, which says where it was called from.
        return go(branch, f'{who} on {host}{at(hit)}: {message} at {source}:{line}'
                          f'{in_function}', where[0] if where else None, hit,
                  *frame_lines(ctx, who, hit.line).values(),
                  key=f'{kind} {source} {message}{in_function}', source=source,
                  line=line, message=message, function=function, **facts)
    signals = _of(ctx, 'signal', who)
    signal = ctx.match('signal', signals[0]).group(3) if signals else 'a signal'
    top = frames(ctx, who, first.line)
    return go('signal', f'{who} on {host} got {signal}{at(first)}' +
                        (f', in {" < ".join(top)}' if top else ''), first,
              key=f'{kind} {signal} in {" < ".join(top) or "?"}', signal=signal,
              frames=' < '.join(top), **facts)


@node('crash/assert', 'Is the assert one that tells problems apart by itself?')
def crash_assert(ctx):
    return done('specific', f'"{ctx.facts["message"]}" in {ctx.facts["source"]} names the '
                            'check that failed', assert_line(ctx))


GENERIC_ABORTS = {
    # message (a regex) and source: the branch that gathers what tells them apart
    'bluestore-error': (r'unexpected error', r'os/bluestore/BlueStore\.cc'),
}


@node('crash/abort', 'Is the abort a generic one, which needs more evidence?')
def crash_abort(ctx):
    for branch, (message, source) in GENERIC_ABORTS.items():
        if re.search(message, ctx.facts['message']) and re.search(source, ctx.facts['source']):
            return go(branch, f'"{ctx.facts["message"]}" is aborted on for many errors: '
                              'what went wrong is in the lines before it', assert_line(ctx))
    return done('specific', f'"{ctx.facts["message"]}" in {ctx.facts["source"]} names '
                            'what went wrong', assert_line(ctx))


# ObjectStore::Transaction's op codes (src/os/Transaction.h), which are on disk
# and do not change.
OPS = {0: 'OP_NOP', 7: 'OP_CREATE', 8: 'OP_COLL_MOVE', 9: 'OP_TOUCH', 10: 'OP_WRITE',
       11: 'OP_ZERO', 12: 'OP_TRUNCATE', 13: 'OP_REMOVE', 14: 'OP_SETATTR',
       15: 'OP_SETATTRS', 16: 'OP_RMATTR', 17: 'OP_CLONE', 18: 'OP_CLONERANGE',
       20: 'OP_MKCOLL', 21: 'OP_RMCOLL', 22: 'OP_COLL_ADD', 23: 'OP_COLL_REMOVE',
       24: 'OP_COLL_SETATTR', 25: 'OP_COLL_RMATTR', 26: 'OP_COLL_SETATTRS', 28: 'OP_RMATTRS',
       29: 'OP_COLL_RENAME', 31: 'OP_OMAP_CLEAR', 32: 'OP_OMAP_SETKEYS',
       33: 'OP_OMAP_RMKEYS', 34: 'OP_OMAP_SETHEADER', 35: 'OP_SPLIT_COLLECTION',
       37: 'OP_OMAP_RMKEYRANGE', 38: 'OP_COLL_MOVE_RENAME', 39: 'OP_SETALLOCHINT',
       40: 'OP_COLL_HINT', 41: 'OP_TRY_RENAME', 42: 'OP_COLL_SET_BITS',
       43: 'OP_MERGE_COLLECTION', 44: 'OP_TOUCH_TEMP'}


@node('crash/abort/bluestore-error',
      'Which error did BlueStore not handle, in which operation, from where?')
def bluestore_error(ctx):
    who = ctx.facts['daemon']
    log = f'remote/*/log/ceph-{who}.log.gz'
    found = ctx.search(log, r'_txc_add_transaction (error \((-?\d+)\) .* not handled on '
                            r'operation (\d+)|op (\d+) got \S+ on (\S+))',
                       '_txc_add_transaction ', max_hits=4) or \
        ctx.search('teuthology.log', r'_txc_add_transaction (error|op \d+ got)',
                   '_txc_add_transaction ', max_hits=4)
    if not found:
        return judge('Which error did BlueStore not handle?', f'{who}\'s log does not say '
                     'which error it was', assert_line(ctx), branch='unexplained',
                     key='no error found')
    error = re.search(r'error \((-?\d+)\) (.*?) not handled on operation (\d+)',
                      ' '.join(h.text for h in found))
    obj = re.search(r'op \d+ got \S+ on (\S+)', ' '.join(h.text for h in found))
    top = frames(ctx, who, 0)
    caller = next((f for f in top if 'BlueStore' not in f and 'ObjectStore' not in f), '')
    if not error:
        return judge('Which error did BlueStore not handle?', 'the log names an operation '
                     'but not the error', *found, branch='unexplained', key='no error found')
    code, text, op = error.groups()
    op = OPS.get(int(op), f'op {op}')
    return done(f'error-{code.lstrip("-")}',
                f'BlueStore did not handle error {code} ({text}) in {op}' +
                (f' of {obj.group(1)}' if obj else '') +
                (f', from {caller}' if caller else ''), *found[:2],
                key=f'error {code} in {op}' + (f' from {caller}' if caller else ''),
                error=code, op=op, caller=caller, object=obj.group(1) if obj else '')


@node('crash/signal', 'Do the frames say where it crashed?')
def crash_signal(ctx):
    who = ctx.facts['daemon']
    signal = next(iter(_of(ctx, 'signal', who)), None)
    if not ctx.facts.get('frames'):
        return judge('Where did it crash?', 'its backtrace is not in teuthology.log', signal,
                     branch='no-backtrace', key='no backtrace')
    lines = frame_lines(ctx, who, signal.line if signal else 0)
    return done('backtrace', f'it crashed in {ctx.facts["frames"]}', signal, *lines.values())


@node('crash/client', 'Which program crashed, and what did it say last?')
def crash_client(ctx):
    reason, fail = ctx.job.reason, failure(ctx)
    program = PROGRAM.search(command_name(reason.split(':', 1)[-1]))
    if not program or not fail:
        return unknown('the failure reason does not name the program', fail,
                       branch='unnamed')
    name = program.group(1)
    said = [h for h in ctx.between(max(1, fail.line - 200), fail.line)
            if re.search(r'\.std(err|out):.*\b(error|Error|ERROR|failed|FAILED|abort|'
                         r'assert|Assertion)', h.text) and 'orchestra.run' not in h.text]
    if not said:
        return judge(f'Why did {name} fail?', f'{name} failed, and said nothing that looks '
                     'like an error in the lines before', fail, branch='unexplained', key=name,
                     program=name)
    last = said[-1]
    message = re.sub(r'^.*?\.std(err|out):', '', last.text)
    return done(name, f'{name} failed; the last error it printed: {short(message)}',
                last, key=f'{name}: {message}', program=name, error=short(message))
