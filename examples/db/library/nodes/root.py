"""The root: what went wrong first? A daemon that crashed before the job failed
explains the failure, whatever teuthology then reported, so crashes come
before everything but the test infrastructure. A core that teuthology found
only says when it was dumped by its name (the core pattern teuthology sets is
%t.%p.core): one dumped after a command had already failed did not make it
fail, and the command's failure is then what went wrong first."""

import re

from qa_triage.tree.common import (INTENDED_CRASHES, KILL_POINT, at, daemon, failure,
                                   first_crash, logged, short, task_at)
from qa_triage.tree.core import go, node, unknown, when

# Jobs it was written or checked for, with the path each takes.
EXAMPLES = {
    'lflores-2026-07-17_23:28:16-rados-wip-lflores-testing-3-2026-07-17-1417-distro-default-trial/374619': 'workunit',
    'lflores-2026-07-17_23:28:16-rados-wip-lflores-testing-3-2026-07-17-1417-distro-default-trial/374634': 'crash',
    'lflores-2026-07-17_23:28:16-rados-wip-lflores-testing-3-2026-07-17-1417-distro-default-trial/374644': 'infra',
    'lflores-2026-07-17_23:28:16-rados-wip-lflores-testing-3-2026-07-17-1417-distro-default-trial/374651': 'test',
    'lflores-2026-07-17_23:28:16-rados-wip-lflores-testing-3-2026-07-17-1417-distro-default-trial/374705': 'hung',
    'lflores-2026-07-17_23:28:16-rados-wip-lflores-testing-3-2026-07-17-1417-distro-default-trial/374853': 'timeout',
    'skanta-2026-03-25_22:46:45-rados-wip-bharath8-testing-2026-03-25-1848-distro-default-trial/122160': 'test',
    'skanta-2026-03-25_22:46:45-rados-wip-bharath8-testing-2026-03-25-1848-distro-default-trial/122161': 'infra',
    'skanta-2026-03-25_22:46:45-rados-wip-bharath8-testing-2026-03-25-1848-distro-default-trial/122162': 'cluster-log',
    'skanta-2026-03-25_22:46:45-rados-wip-bharath8-testing-2026-03-25-1848-distro-default-trial/122164': 'crash',
    'skanta-2026-03-25_22:46:45-rados-wip-bharath8-testing-2026-03-25-1848-distro-default-trial/122165': 'workunit',
    'skanta-2026-03-25_22:46:45-rados-wip-bharath8-testing-2026-03-25-1848-distro-default-trial/122168': 'valgrind',
    'skanta-2026-03-25_22:46:45-rados-wip-bharath8-testing-2026-03-25-1848-distro-default-trial/122169': 'command',
    'skanta-2026-03-25_22:46:45-rados-wip-bharath8-testing-2026-03-25-1848-distro-default-trial/122172': 'hung',
    'skanta-2026-03-31_12:00:11-rados-wip-bharath12-testing-2026-03-30-1431-distro-default-trial/127713': 'valgrind',
    'skanta-2026-03-31_12:00:11-rados-wip-bharath12-testing-2026-03-30-1431-distro-default-trial/127714': 'command',
    'skanta-2026-03-31_12:00:11-rados-wip-bharath12-testing-2026-03-30-1431-distro-default-trial/127723': 'cluster-log',
    'skanta-2026-03-31_12:00:11-rados-wip-bharath12-testing-2026-03-30-1431-distro-default-trial/127742': 'timeout',
    'skanta-2026-06-04_15:14:33-rados-wip-bharath7-testing-2026-06-04-1630-distro-default-trial/265651': 'other',
    'skanta-2026-06-14_23:24:50-rados-wip-bharath11-testing-2026-06-12-0509-distro-default-trial/293728': 'other',
    # The mon refused the EC pool create at 06:41:21; osd.8's core is from 06:41:45.
    'yuriw-2026-12-12_01:25:15-rados-wip-yuri6-testing-20261211.211742-main-distro-default-trial/845046': 'command',
    # Checked with the late-core rule: each still takes the branch it took before it.
    'skanta-2026-07-12_15:01:05-rados-wip-bharath4-testing-2026-07-09-1342-distro-default-trial/358458': 'cluster-log',
    'skanta-2026-09-18_23:45:18-rados-wip-bharath3-testing-20260918.154843-main-distro-default-trial/568120': 'crash',
    'skanta-2026-06-02_04:58:02-rados-wip-bharath3-testing-2026-06-02-0837-distro-default-trial/253356': 'crash',
    'lflores-2026-08-06_20:16:33-rados:singleton-nomsgr-main-distro-default-trial/438132': 'crash',
    'mattywilliams-2026-09-16_14:35:09-rbd-main-distro-default-trial/560984': 'crash',
    'lflores-2026-01-26_23:21:06-rados-wip-yuri12-testing-2026-01-22-2045-distro-default-trial/19099': 'crash',
    'skanta-2026-01-26_08:54:40-rados-wip-bharath4-testing-2026-01-26-1300-distro-default-trial/17788': 'crash',
    'lflores-2026-06-25_15:37:19-rados-wip-lflores-testing-4-2026-06-24-1644-umbrella-distro-default-trial/317066': 'other',
    # mds.b crashed at the kill point mds_kill_import_at that the test set.
    'vshankar-2026-12-13_14:18:27-fs-wip-vshankar-testing-20261213.094633-distro-default-trial/847951': 'test',
}


# Tasks that set up the test machines, before any of ceph runs.
INFRA_TASKS = re.compile(r'internal\.\w+|kernel|ansible\.\w+|pcp|selinux|clock|console_log|'
                         r'install(\.\w+)?|nvme_loop|pexec')


# Failures of the test infrastructure, whichever task they were in.
INFRA_REASONS = re.compile(
    r'Failed to fetch package version|VersionNotFoundError|_ansible_|AnsibleFailed|'
    r"'sudo (yum|dnf|apt-get|apt) |cephadm --image \S+ pull'|Error reimaging|"
    r'SSH connection to \S+ was lost|Could not reconnect|ConnectionLostError|'
    r'Failed to power|machine \S+ is locked')


WORKUNIT = re.compile(r'Command failed \(workunit test (\S+)\)')


TIMEOUT = re.compile(r'timeout expired|before timeout|reached maximum tries|timed out|'
                     r'[Tt]imeout \d+s? expired')


# A command teuthology ran that failed (not a workunit, whose reason names it).
COMMAND_FAILED = re.compile(r'Command failed on \S+ with status \d+: ')


# teuthology's look at a core file, by its name: the core pattern teuthology sets on each
# test machine, %t.%p.core, puts in it the time the core was dumped, in seconds since 1970
# (UTC); and the archive's path names the host.
CORE_FILE = re.compile(r'core looks like: \S*/remote/([\w-]+)/coredump/(\d{9,11})\.\d+\.core')
# How many seconds after the job failed a core must have been dumped to be one the failure
# did not come from: the clocks of the test machines and of teuthology may differ a little.
LATE = 10


def seconds(time):
    """A time teuthology logged (in UTC), as seconds since 1970."""
    return ((time.toordinal() - 719163) * 86400 + time.hour * 3600 + time.minute * 60 +
            time.second)


def clock(stamp):
    """Seconds since 1970 as the time of day, for a sentence."""
    day = stamp % 86400
    return f'{day // 3600:02d}:{day % 3600 // 60:02d}:{day % 60:02d}'


def logged_at(ctx, hit):
    """When teuthology logged hit: its own time, or for a traceback's line, which has none,
    the time of the last line before it that has one."""
    if when(hit):
        return when(hit)
    for line in reversed(list(ctx.between(max(1, hit.line - 200), hit.line))):
        if when(line):
            return when(line)
    return None


def late_cores(ctx, fail):
    """teuthology's lines that name the core files it found, if every one of them was
    dumped after the job had failed at fail; [] if one was not, or if its lines do not say
    when each host's cores were dumped. Each must also be older than teuthology's finding
    them: else teuthology's clock is not in UTC, and the times cannot be compared."""
    failed = logged_at(ctx, fail) if fail else None
    found = ctx.hits('coredump')
    if not failed or not found or not when(found[0]):
        return []
    files = ctx.search('teuthology.log', CORE_FILE.pattern, 'core looks like: ', max_hits=20)
    hosts = {ctx.match('coredump', hit).group(1).split('.')[0] for hit in found}
    dumped = {CORE_FILE.search(hit.text).group(1) for hit in files}
    if not files or not hosts <= dumped:
        return []
    start, end = seconds(failed) + LATE, seconds(when(found[0])) + 60
    for hit in files:
        stamp = int(CORE_FILE.search(hit.text).group(2))
        if not start < stamp <= end:
            return []
    return files


@node('', 'What went wrong first?')
def root(ctx):
    if not ctx.marks:
        return unknown('the job has no teuthology.log')
    job, reason = ctx.job, ctx.job.reason
    fail = failure(ctx)
    task = task_at(ctx, fail.line) if fail else ''
    in_task = f' in the {task} task' if task else ''

    if INFRA_REASONS.search(reason) or (task and INFRA_TASKS.fullmatch(task)):
        return go('infra', f'the job failed{in_task}, setting up the test machines or '
                           f'installing ceph: {short(reason)}', fail, task=task)

    crash = first_crash(ctx)
    if crash and (not fail or crash.line < fail.line):
        who = daemon(crash)[0]
        killed = KILL_POINT.search(crash.text)
        if INTENDED_CRASHES.search(job.description + ' ' + reason) or killed:
            ctx.facts['intended_crash'] = who
            if killed:
                ctx.facts['kill_point'] = killed.group(1)
        else:
            return go('crash', f'{who} crashed{at(crash)}, before the job failed', crash,
                      fail, task=task)
    if reason.startswith('Command crashed:'):
        return go('crash', f'a command was killed by a signal: {short(reason)}', fail,
                  task=task)
    late = []
    if ctx.count('coredump') and not crash:
        # A core dumped after a command had already failed did not make it fail.
        late = late_cores(ctx, fail) if COMMAND_FAILED.match(reason) else []
        if not late:
            dumped = ctx.first('coredump')
            return go('crash', 'a process dumped core, and no daemon logged a crash: '
                               'a client or a test program crashed', dumped, fail, task=task)

    if reason.startswith('valgrind error'):
        return go('valgrind', f'valgrind found an error: {short(reason)}',
                  ctx.first('valgrind') or fail, task=task)
    if reason.endswith('in cluster log'):
        return go('cluster-log', f'the cluster log has an error or warning that the job '
                                 f'does not ignore: {short(reason)}',
                  logged(ctx) or fail, task=task)
    if job.status == 'dead' or ctx.count('killed') or 'max job timeout' in reason:
        # Without the signal that killed it, the log's last line shows where it stopped.
        last = ctx.last('killed') or fail or next(iter(ctx.tail(count=1)), None)
        return go('hung', f'the job did not finish, and was killed{at(ctx.last("killed"))}'
                          f': {short(reason) or job.status}', last, task=task)
    found = WORKUNIT.search(reason)
    if found:
        return go('workunit', f'the workunit {found.group(1)} failed', fail,
                  workunit=found.group(1), task=task)
    if reason.startswith('Test failure:') or ctx.count('unittest'):
        return go('test', f'a test failed{in_task}: {short(reason)}', fail, task=task)
    if TIMEOUT.search(reason) or 'WatchDog barked' in reason:
        return go('timeout', f'something the job waited for did not happen{in_task}: '
                             f'{short(reason)}', fail, task=task)
    if reason.startswith('Command failed'):
        if late:
            first = min(int(CORE_FILE.search(hit.text).group(2)) for hit in late)
            return go('command', f'a command failed{in_task}: {short(reason)}; the cores '
                                 f'teuthology found were all dumped after it (the first at '
                                 f'{clock(first)} UTC, by its file name), so they did not '
                                 'make it fail', fail, *late, task=task)
        return go('command', f'a command failed{in_task}: {short(reason)}', fail, task=task)
    return unknown(f'the failure reason is not one the tree knows: '
                   f'{short(reason) or "(none)"}', fail, branch='other')
# learned: 2026-12-13 opus, from yuriw-2026-12-12_01:25:15-rados-wip-yuri6-testing-20261211.211742-main-distro-default-trial/845046, as Claude Code for aainscow, as the reviewer said
