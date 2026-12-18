"""What several nodes need to know about a job: the helpers every node may use."""

import heapq
import re

from triage_core.evidence import Hit

from .core import REASON, judge, when
from .marks import DAEMON

# Tests that crash daemons on purpose: a crash in one is not a failure by itself.
INTENDED_CRASHES = re.compile(r'all/test-crash\b|rados/test_crash\.sh')
# A kill point a test set: a daemon asserts that an option such as mds_kill_import_at
# is not the point it reached, so that the test kills it there. Such a crash is the
# test's doing, not a failure by itself.
KILL_POINT = re.compile(r'ceph_assert\(\s*!?\s*(?:g_conf\(\)\s*->\s*|g_conf\(\)\.get_val<\w+>\(")?'
                        r'(\w+_kill_\w+)')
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


def daemon_hits(ctx, name, who):
    """The lines of the landmark name that the daemon who logged."""
    return [h for h in ctx.hits(name) if daemon(h)[0] == who]


# Frames of the crash handler and the C library, which say nothing about where
# a daemon crashed.
HANDLER_FRAMES = re.compile(r'BackTrace|handle_fatal_signal|__restore_rt|^/lib|libc\.so|'
                            r'pthread_kill|^raise|^abort|gsignal|__ceph_abort|'
                            r'__ceph_assert_fail|ceph::__ceph_assert|__GI_|^\s*$')
TOP_FRAMES = 3


def frames(ctx, who, after_line):
    """The first frames of who's backtrace after after_line, without the crash
    handler's."""
    return list(frame_lines(ctx, who, after_line))


def frame_lines(ctx, who, after_line):
    """{function: its line} of the first frames of who's backtrace after
    after_line, without the crash handler's."""
    found = {}
    for hit in daemon_hits(ctx, 'frame', who):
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


# How many frames of a backtrace are read for the facts of its stack.
STACK = 12


def stack(ctx, who, after_line):
    """The functions of who's backtrace after after_line, in order, without the crash
    handler's: at most STACK, and none after one that repeats, which starts the next
    backtrace."""
    found = []
    for hit in daemon_hits(ctx, 'frame', who):
        if hit.line < after_line:
            continue
        function = ctx.match('frame', hit).group(4)
        if function in found:
            break
        if not HANDLER_FRAMES.search(function):
            found.append(function)
        if len(found) == STACK:
            break
    return found


# How many frames the fact top names.
TOP = 5
# Frames of the allocator, of the C++ runtime and the C library, by their bare names:
# they say nothing about which of ceph's functions crashed, or called the one that did.
RUNTIME_FRAMES = re.compile(
    r'^(tcmalloc::|tc_\w+$|operator (new|delete)\b|std::_|__cxa|__cxxabiv1::|__gnu_cxx::|'
    r'std::terminate$|(__libc_)?(malloc|free|calloc|realloc|cfree|posix_memalign|memalign)$|'
    r'_int_(malloc|free)$|malloc_printerr$|(\(anonymous namespace\)::)?do_(malloc|free|calloc|'
    r'realloc|memalign)\w*$|start_thread$|__?clone3?$)')
# Symbols that are not functions, which a frame names where it has no better one.
NOT_FUNCTION = re.compile(r'^(vtable|typeinfo|typeinfo name|VTT|construction vtable|'
                          r'guard variable) for ')
# An operator's name, which has the brackets that templates and arguments have too.
OPERATOR = re.compile(r'\boperator\s*(new\[\]|delete\[\]|<<=|>>=|<=>|<<|>>|<=|>=|->\*|->|'
                      r'\(\)|\[\]|&&|\|\||\+\+|--|[-+*/%^&|~!=<>,]=?|\s[\w:]+)')


def frame_name(function):
    """A function, as a frame or an "In function" line names it, by its bare name:
    without its return type, template arguments, arguments and qualifiers, such as
    PrimaryLogPG::on_local_recover; '' if it names none."""
    text = re.sub(r'^(non-)?virtual thunk to ', '', (function or '').strip())
    text = re.sub(r'\s*\[(with|clone)\b[^\]]*\]', '', text)
    text = text.replace('(anonymous namespace)', '{anonymous}')
    operators = []

    def keep(found):
        operators.append(found.group(0))
        return f'\0{len(operators) - 1}\0'

    text = OPERATOR.sub(keep, text)
    while True:
        shorter = re.sub(r'<[^<>]*>', '', text)
        if shorter == text:
            break
        text = shorter
    # Its arguments start at the first bracket outside a lambda's {lambda(int)#1}.
    depth = 0
    for i, c in enumerate(text):
        depth += (c == '{') - (c == '}')
        if c == '(' and depth == 0:
            text = text[:i]
            break
    words = text.split()
    name = words[-1].lstrip('*&') if words else ''
    name = re.sub(r'\0(\d+)\0', lambda m: operators[int(m.group(1))], name)
    return name.replace('{anonymous}', '(anonymous namespace)')


def stack_facts(functions, function=''):
    """The facts of a crash's stack, functions its frames' functions in order, and
    function the one that asserted or aborted, if it did: top, the bare names of its
    first frames, without the allocator's, the C++ runtime's and what is not a
    function; function_name, function's bare name; and caller, the first frame that
    is not function, which called it. Each only if found."""
    names = [frame_name(f) for f in functions if not NOT_FUNCTION.match(f)]
    names = [n for n in names if n and not RUNTIME_FRAMES.search(n)]
    facts = {'top': ' < '.join(names[:TOP])} if names else {}
    name = frame_name(function)
    if name:
        facts['function_name'] = name
        caller = next((n for n in names if n != name), '')
        if caller:
            facts['caller'] = caller
    return facts


def assert_line(ctx):
    """The line of the assert or abort that the crash node found."""
    found = daemon_hits(ctx, 'failed_assert', ctx.facts.get('daemon'))
    return found[0] if found else None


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

# The parts of a command line that every command teuthology runs has.
NOISE = re.compile(r"(sudo |adjust-ulimits |ceph-coverage \S+ |timeout \d+ |daemon-helper \w+ |"
                   r"CEPH_CLIENT_ID=\d+ |TESTDIR=\S+ |--cluster ceph |bash -c |/bin/sh -c |"
                   r"/home/ubuntu/cephtest/)")


def command_name(command):
    """The command without the noise around it, and only its first words."""
    words = re.sub(r'[\\\'"]', '', NOISE.sub('', command))
    # Temporary names, which differ every time.
    words = re.sub(r'\btmp\.[\w.]+', 'tmp.*', words).split()
    return ' '.join(w for w in words[:8] if not w.startswith('--format'))


def at(hit):
    """When hit was logged, for a sentence."""
    time = when(hit)
    return f' at {time:%H:%M:%S}' if time else ''


def before(hits, line):
    return [h for h in hits if h.line < line]


def after(hits, line):
    return [h for h in hits if h.line > line]


# Core dumps and crashes.
#
# Which process crashed is told by the daemon's own output, as the ceph task copies it
# into teuthology.log; or, where it does not, by teuthology's look at each core file,
# "core looks like: ... from '<command line>'", which names the program; a daemon's
# crash is then in its own log. A crash is told apart from others by its stack (the
# frames under the crash handler's), by an assert's expression and the function it is
# in, never by a line number, which moves with the source; and some asserts, and every
# signal, are reached by many failures, so that what tells them apart is in the lines
# before them.

# teuthology's look at a core file, with the program's command line.
CORE = re.compile(r"core looks like: .*? from '([^']+)'")
# A daemon's command line: ceph-osd -i 1, ceph-mgr --id x, ceph-mon -f --cluster ceph -i a.
CORE_DAEMON = re.compile(r"\bceph-(mon|mgr|osd|mds)\b.*?(?:--id|-i)[ =]?(\w+)")
# A crash, as a daemon logs it in its own log: an assert or abort, the function it is
# in, a fatal signal, and the frames of the backtrace.
LOG_ASSERT = re.compile(r'/src/(\S+): (\d+): (FAILED ceph_assert\(.*\)|ceph_abort_msg\(.*\))')
LOG_FUNCTION = re.compile(r"/src/(\S+): In function '(.+?)' thread (\w+)")
LOG_SIGNAL = re.compile(r'\*\*\* Caught signal \(([^)]+)\)')
LOG_FRAME = re.compile(r'^\s*(\d+): \((.+?)\+0x[0-9a-f]+\) \[0x')
LOG_THREAD = re.compile(r' in thread (\w+)')


def cores(ctx):
    """[(program, daemon or '', line)] of the core files teuthology found: the program
    each is of, by its command line, and the daemon, such as mgr.x, if it is one."""
    if 'cores' not in ctx.found:
        found = []
        for hit in ctx.search('teuthology.log', CORE.pattern, 'core looks like: ', max_hits=20):
            command = CORE.search(hit.text).group(1)
            program = command.split()[0].rsplit('/', 1)[-1]
            daemon = CORE_DAEMON.search(command)
            found.append((program, f'{daemon.group(1)}.{daemon.group(2)}' if daemon else '',
                          hit))
        ctx.found['cores'] = found
    return ctx.found['cores']


def daemon_logs(who):
    """The globs of a daemon's own log: the ceph task's, cephadm's under its fsid, and a
    standalone test's."""
    return (f'remote/*/log/*{who}.log*', f'remote/*/log/*/*{who}.log*')


def logged_crash(ctx, who):
    """The crash of who, a daemon such as osd.1, as its own log has it: {file, lines,
    source, line, message, function, thread, signal, frames, stack, hit, window}, lines
    the hits that show it, stack the functions of its backtrace, hit the line of its
    assert or else of its signal, and window the lines of its log around it (see
    log_facts); or None if its log has no crash."""
    for log in daemon_logs(who):
        asserted = ctx.search(log, LOG_ASSERT.pattern, 'FAILED ceph_assert(',
                              'ceph_abort_msg(', max_hits=1)
        signalled = ctx.search(log, LOG_SIGNAL.pattern, 'Caught signal (', max_hits=1)
        first = min(asserted + signalled, key=lambda h: h.line, default=None)
        if not first:
            continue
        found = {'file': first.file, 'lines': [first], 'source': '', 'line': '', 'message': '',
                 'function': '', 'thread': '', 'signal': '', 'frames': [], 'stack': [],
                 'hit': asserted[0] if asserted else first}
        found['window'] = ctx.between(max(1, first.line - BACK), first.line + DUMP, first.file)
        near = [h for h in found['window'] if first.line - 5 <= h.line <= first.line + 60]
        if asserted:
            source, line, message = LOG_ASSERT.search(asserted[0].text).groups()
            found.update(source=source, line=line, message=message)
            found['lines'] = [asserted[0]]
        for hit in near:
            function = LOG_FUNCTION.search(hit.text)
            if function and not found['function']:
                found['function'], found['thread'] = function.group(2), function.group(3)
                found['lines'].insert(0, hit)
            signal = LOG_SIGNAL.search(hit.text)
            if signal and not found['signal']:
                found['signal'] = signal.group(1)
                thread = LOG_THREAD.search(hit.text)
                found['thread'] = found['thread'] or (thread.group(1) if thread else '')
            frame = LOG_FRAME.search(hit.text)
            if frame and hit.line > first.line and frame.group(2) not in found['stack'] and \
                    not HANDLER_FRAMES.search(frame.group(2)) and len(found['stack']) < STACK:
                found['stack'].append(frame.group(2))
                if len(found['frames']) < TOP_FRAMES:
                    found['frames'].append(frame.group(2))
                    found['lines'].append(hit)
        return found
    return None


def short_function(function):
    """A function as a frame or "In function" names it, without its return type,
    arguments and qualifiers: such as OSDMap::calc_deviations."""
    name = re.sub(r'\(.*$', '', function or '').split()
    return name[-1].lstrip('*&') if name else ''


# Asserts and aborts that many failures reach: of a return code (r == 0, ret >= 0,
# osd_cmd.r == 0, !r), of nothing (0, false), or of an unexpected error. What tells
# one such failure from another is in the lines before it.
GENERIC_ASSERT = re.compile(
    r'ceph_assert\(\s*(0|false)\s*\)'
    r'|ceph_assert\(\s*!?\s*\(?\s*(\w+(\.|->))?(r|ret|rc|err|error|res|result|retval|rval|'
    r'status|code)\s*\)?\s*((==|>=|<=|!=|<|>)\s*-?0)?\s*\)'
    r'|ceph_assert\(\s*0\s*==\s*"unexpected error"\s*\)'
    r'|ceph_abort_msg\("(abort\(\) called|unexpected error)"\)'
    r'|\bunexpected error\b')


def generic_assert(message):
    """True if an assert or abort is one that many failures reach, which says by itself
    only that something failed."""
    return bool(GENERIC_ASSERT.search(message or ''))


# A line that says something went wrong: an error, an error code, a refusal.
ERROR_LINE = re.compile(r'\b(error|failed|failure|unable|cannot|can\'t|denied|refused|invalid|'
                        r'corrupt|not found|timed out|out of space|no space|failsafe)\b|'
                        r'\br=-\d+|\(-?\d+\) [A-Z][a-z]|'
                        r'\b(E[A-Z]{2,})\b', re.I)
# What changes between runs in a line: its time, threads and addresses, numbers.
VARYING = re.compile(r'^\S+\s+\S+\s+(-?\d+\s+)?|0x[0-9a-f]+|\b[0-9a-f]{8,}\b|\b\d{3,}\b')


def normalized(text, limit=120):
    """A line of a log, for a key: without its time, thread and level, addresses and
    long numbers, which differ between runs."""
    return short(VARYING.sub('', text), limit)


# A crash's dump of recent events. A daemon that crashes logs, after the crash and its
# backtraces, the entries of its log that it kept in memory, between these two lines:
# each numbered back from the crash ("   -2> " and the entry), and the crash itself
# again at their end. They are from before the crash, and have the entries of the
# levels it kept but did not log as it ran, so that the line that says what went wrong
# is often there only, on the thread that crashed: the error a call returned, say,
# which a generic assert after it says only was not 0. So the error before a crash is
# looked for in its dump too.
DUMP_BEGIN, DUMP_END = '--- begin dump of recent events ---', '--- end dump of recent events ---'
DUMP_ENTRY = re.compile(r'^\s*-?\d+> ')
# When an entry of a daemon's log was logged, at its start, in a form that sorts as the
# times do: 2026-10-12T17:09:58.123+0000, or, from older daemons, 2026-10-12
# 17:09:58.123456.
LOG_TIME = re.compile(r'^\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(\.\d+)?')


def logged_at(lines):
    """(when, hit) for each of lines, of a daemon's log, in order: when its entry was
    logged; a line of an entry after its first has the entry's, and one before any line
    that has a time ''."""
    time = ''
    for hit in lines:
        found = LOG_TIME.match(hit.text)
        time = found.group(0) if found else time
        yield time, hit


def dumped(lines, crashed):
    """The entries of the dump of recent events after crashed, the line of a crash, in
    lines, of its log after it: those before the dump's own copy of the crash, or else
    its end, each as the line it is, without the dump's number; [] if lines have no dump
    after it."""
    found, dumping = [], False
    for hit in lines:
        if hit.line <= crashed.line:
            continue
        if not dumping:
            dumping = DUMP_BEGIN in hit.text
            continue
        text = DUMP_ENTRY.sub('', hit.text, count=1)
        if text == crashed.text or DUMP_END in hit.text:
            break
        found.append(Hit(hit.file, hit.line, text))
    return found


def errors_before(lines, start, line, thread=''):
    """The lines that say something went wrong before the crash at line of a daemon's
    log, of thread if given, that lines (of the log from start, and after the crash) have:
    those from start to the crash, and the entries of the crash's dump of recent events
    after it, if it has one, in the order they were logged. An entry that both have is
    the line logged, once, where the dump has it."""
    def wrong(hit):
        return (not thread or thread in hit.text) and ERROR_LINE.search(hit.text)

    logged, crashed, crash_time = [], None, ''
    for time, hit in logged_at(h for h in lines if start <= h.line <= line):
        if hit.line == line:
            crashed, crash_time = hit, time
        elif wrong(hit):
            logged.append((time, hit))
    found = [hit for _, hit in logged]
    if not crashed:
        return found
    same = {}
    for i, (_, hit) in enumerate(logged):
        same.setdefault(hit.text, []).append(i)
    dump, both = [], set()
    for time, hit in logged_at(dumped(lines, crashed)):
        # An entry logged after the crash is of another crash's dump, after the daemon
        # restarted, where this crash has none.
        if not wrong(hit) or (crash_time and time > crash_time):
            continue
        if same.get(hit.text):
            i = same[hit.text].pop(0)
            both.add(i)
            dump.append(logged[i])
        else:
            dump.append((time, hit))
    if len(both) == len(dump):
        return found
    # The dump has the order of its entries; the lines logged that it has not, older
    # than it, go by their time.
    rest = [one for i, one in enumerate(logged) if i not in both]
    return [hit for _, hit in heapq.merge(rest, dump, key=lambda one: one[0])]


def cause_before(ctx, file, line, thread='', back=400, most=2):
    """The last lines, at most most, before line of file that say something went wrong,
    of thread, if given: what a generic assert or abort caught. They are of the back
    lines before it, and of the dump of recent events that the crash at line logged
    after it, if it did (see errors_before)."""
    start = max(1, line - back)
    return errors_before(read_between(ctx, file, start, line, more=DUMP), start, line,
                         thread)[-most:]


def read_between(ctx, file, start, end, more=0):
    """The lines of file numbered start to end, as ctx.between gives them, and up to more
    lines after end: from the lines around a crash that log_facts read already, where
    they have all of start to end (and of those after end, the ones they have), as a
    daemon's log is big and slow to read up to a line."""
    window = ctx.found.get('crash window')
    if window and window[0].file == file and window[0].line <= start and \
            window[-1].line >= end:
        return [h for h in window if start <= h.line <= end + more]
    return ctx.between(start, end + more, file)


# How many lines of a daemon's own log before its crash are read for the error that led
# to it (as cause_before reads), and after it for the name of its thread, which the
# crash handler logs after the assert's backtrace.
BACK, AFTER = 400, 200
# How many lines after a crash are read, for its dump of recent events as well as the
# name of its thread: a daemon keeps its last 10000 entries by default
# (log_max_recent), some of several lines, and dumps them after the crash handler's
# backtraces. 12000 lines hold all of most dumps, and are all that is read of a log
# that goes on long after its crash, as a daemon that restarted logs on: some MB at
# most. A longer dump is read as far as they go.
DUMP = 12000
# The crash handler's line after a fatal signal's: " in thread 7f3c2a1f6640
# thread_name:tp_osd_tp".
LOG_THREAD_NAME = re.compile(r'\bin thread (\w+) thread_name:(\S+)')
# The most bytes of a daemon's own log, as the archive keeps it (gzipped), that are read
# for the facts of a crash alone: reading one up to a crash near its end takes about a
# minute a GB, and some logs are 20 GB.
FACTS_LOG_MOST = 2 << 30


def crash_in_log(ctx, who, message='', signal=''):
    """The line of who's own log with its crash: its assert's or abort's message, or else
    its fatal signal; None if its log does not have it, or is too big to read for it."""
    if message:
        pattern, literal = re.escape(message), message
    else:
        pattern = r'\*\*\* Caught signal \(' + (re.escape(signal) + r'\)' if signal else '')
        literal = 'Caught signal ('
    for log in daemon_logs(who):
        if any(size > FACTS_LOG_MOST for _, size in ctx.glob(log)):
            return None
        found = ctx.search(log, pattern, literal, max_hits=1)
        if found:
            return found[0]
    return None


def log_facts(ctx, crashed, thread='', window=None):
    """What a daemon's own log says around its crash, crashed the line of it there (an
    assert's or a fatal signal's): log, the file; thread_name, the name of the thread
    that crashed; and before, the last line of that thread before the crash that says
    something went wrong, in the log or in the crash's dump of recent events, without
    what changes between runs, as generic_crash reads it. thread is the thread's id, if
    known; window the lines around crashed, if read already. Each but log only if
    found."""
    if not window or window[0].file != crashed.file or \
            window[0].line > max(1, crashed.line - BACK) or window[-1].line < crashed.line:
        window = ctx.between(max(1, crashed.line - BACK), crashed.line + DUMP, crashed.file)
    ctx.found['crash window'] = window
    if not thread:
        # An assert's "In function ... thread" line is just before it.
        named = [LOG_FUNCTION.search(h.text) for h in window
                 if crashed.line - 4 <= h.line <= crashed.line]
        thread = next((m.group(3) for m in named if m), '')
    # The crash handler names the thread after an assert's backtrace; and just after a
    # signal's line, where it says which thread it is.
    names = [LOG_THREAD_NAME.search(h.text) for h in window
             if crashed.line <= h.line <= crashed.line + (AFTER if thread else 3)]
    name = next((m for m in names if m and (not thread or m.group(1) == thread)), None)
    thread = thread or (name.group(1) if name else '')
    before = errors_before(window, crashed.line - BACK, crashed.line, thread)
    facts = {'log': crashed.file}
    if name:
        facts['thread_name'] = name.group(2)
    if before:
        facts['before'] = normalized(before[-1].text)
    return facts


# The last thing a client printed that says only that it failed, not why.
GENERIC_CLIENT_ERROR = re.compile(r'Failure due to cores found|Traceback \(most recent call '
                                  r'last\)|returned non-zero exit status|exit status \d+|'
                                  r'^\s*(error|failed|failure)\s*:?\s*$', re.I)


def generic_crash(ctx, what):
    """A generic assert's or abort's (what) question for the judge, with the lines
    before it, in the daemon's own log (or its crash's dump of recent events) and of
    its thread, that say what went wrong: many failures reach it, so it does not tell
    one by itself. A node at its path can learn to tell the ones it knows apart, by
    those lines."""
    who, message = ctx.facts.get('daemon', ''), ctx.facts.get('message', '')
    function = short_function(ctx.facts.get('function', ''))
    thread = ctx.facts.get('thread', '')
    logs = [ctx.facts['log']] if ctx.facts.get('log') else list(daemon_logs(who))
    crashed, before = None, []
    for log in logs:
        hits = ctx.search(log, re.escape(message), message, max_hits=1)
        if not hits:
            continue
        crashed = hits[0]
        if not thread:
            # Its "In function ... thread" line, just before it, names its thread.
            near = read_between(ctx, crashed.file, max(1, crashed.line - 4), crashed.line)
            named = [LOG_FUNCTION.search(h.text) for h in near]
            thread = next((m.group(3) for m in named if m), '')
        before = cause_before(ctx, crashed.file, crashed.line, thread)
        break
    where = f' in {function}' if function else ''
    if not before:
        return judge(f'What made {who} {what} {message}{where}?',
                     f'{who}\'s {what}, {message}{where}, is one many errors reach, and the '
                     'lines before it in its log say nothing that tells which',
                     crashed or None, branch='unexplained',
                     key=f'{who.split(".")[0]} {what} {message}{where}: no error before it')
    error = normalized(before[-1].text)
    return judge(f'What made {who} {what} {message}{where}?',
                 f'{who}\'s {what}, {message}{where}, is one many errors reach; the line '
                 f'before it that says what went wrong{at(before[-1])}: {error}',
                 *before, crashed, branch='error',
                 key=f'{who.split(".")[0]} {what} {message}{where} after: {error}',
                 error=error)
