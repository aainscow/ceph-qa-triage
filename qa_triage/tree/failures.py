"""Failures that say what they are: of the test infrastructure, valgrind's,
the cluster log's, a test's, and a command's."""

import re

from .common import before, failure, logged, short
from .core import done, judge, node

INFRA = (
    ('build', r'Failed to fetch package version|VersionNotFoundError',
     'the build was not on shaman for this distro: it had not finished, or it failed'),
    ('container-image', r"cephadm --image \S+ pull'",
     'cephadm could not pull the container image of the build'),
    ('packages', r"'sudo (yum|dnf|apt-get|apt) ", 'installing packages failed'),
    ('ansible', r'_ansible_|AnsibleFailed', 'ansible failed to set up a test machine'),
    ('ssh', r'SSH connection to \S+ was lost|Could not reconnect|ConnectionLostError',
     'teuthology lost its connection to a test machine'),
    ('machines', r'Error reimaging|Failed to power|machine \S+ is locked',
     'a test machine could not be reimaged, powered or locked'),
)


@node('infra', 'Which part of the test infrastructure failed?')
def infra(ctx):
    reason, fail = ctx.job.reason, failure(ctx)
    for branch, pattern, says in INFRA:
        if re.search(pattern, reason):
            return done(branch, says, fail, key=branch)
    task = ctx.facts.get('task') or 'a setup'
    return done('other', f'the {task} task failed: {short(reason)}', fail,
                key=f'{task}: {reason}')


@node('valgrind', 'Which daemon did valgrind find an error in, and what error?')
def valgrind(ctx):
    reason = ctx.job.reason
    found = re.match(r'valgrind error: (\w+) ?(.*)', reason)
    kind, frames = (found.group(1), found.group(2)) if found else ('', '')
    where = [ctx.match('valgrind', h) for h in ctx.hits('valgrind')]
    daemons = sorted({d for m in where if m for d in re.findall(r'valgrind/([a-z]+\.\w+)\.log',
                                                                  m.group(0))})
    return done(kind or 'error', f'valgrind reported {kind or "an error"}' +
                (f' in {frames}' if frames else '') +
                (f', in the log of {", ".join(daemons)}' if daemons else ''),
                ctx.first('valgrind'), key=reason, kind=kind, frames=frames,
                daemons=' '.join(daemons))


CLUSTER_LOG = re.compile(r'"\S+ (\S+) \(\S+\) \d+ : cluster \[(\w+)\] (.*)" in cluster log')
HEALTH = re.compile(r'Health check failed: (.*) \((\w+)\)')


@node('cluster-log', 'What did the cluster log report, and which daemon?')
def cluster_log(ctx):
    reason = ctx.job.reason
    found = CLUSTER_LOG.search(reason)
    line = logged(ctx) or failure(ctx)
    if not found:
        return judge('What did the cluster log report?', 'the failure reason is not in the '
                     'usual form', line, branch='other', key=reason)
    who, level, message = found.groups()
    health = HEALTH.search(message)
    if health:
        return done('health', f'{who} logged [{level}] health check {health.group(2)}: '
                              f'{health.group(1)}', line,
                    key=f'{level} {health.group(2)}', level=level, check=health.group(2),
                    message=message, reporter=who)
    return done('message', f'{who} logged [{level}] {short(message)}', line,
                key=f'{level} {who.split(".")[0]} {message}', level=level, message=message,
                reporter=who)


@node('test', 'Which test failed, and on what?')
def test(ctx):
    fail = failure(ctx)
    failed = ctx.hits('unittest')
    if failed:
        first = failed[0]
        _, name, where = ctx.match('unittest', first).groups()
        # Python 3.11 and later give Class.method in the parentheses.
        test = where if where.endswith('.' + name) else f'{where}.{name}'
        error = [h for h in ctx.between(first.line, first.line + 200)
                 if re.search(r'(^|:)\s*(\w+\.)*\w*(Error|Exception): ', h.text)]
        said = re.sub(r'^.*?:\s*(?=(\w+\.)*\w*(Error|Exception): )', '',
                      error[0].text) if error else ''
        return done('unittest', f'{test} failed' + (f': {short(said)}' if said else ''),
                    first, *(error[:1]), key=f'{test}: {said}', test=test, error=short(said))
    gtests = before(ctx.hits('gtest'), fail.line) if fail else ctx.hits('gtest')
    if gtests:
        name = ctx.match('gtest', gtests[0]).group(1)
        return done('gtest', f'the gtest {name} failed', gtests[0], key=name, test=name)
    return judge('Which test failed?', 'the log does not show which test failed', fail,
                 branch='unexplained', key=ctx.job.reason)


# The parts of a command line that every command teuthology runs has.
NOISE = re.compile(r"(sudo |adjust-ulimits |ceph-coverage \S+ |timeout \d+ |daemon-helper \w+ |"
                   r"CEPH_CLIENT_ID=\d+ |TESTDIR=\S+ |--cluster ceph |bash -c |/bin/sh -c |"
                   r"/home/ubuntu/cephtest/)")
COMMAND = re.compile(r'Command failed on (\S+) with status (\d+): (.*)')


def command_name(command):
    """The command without the noise around it, and only its first words."""
    words = re.sub(r'[\\\'"]', '', NOISE.sub('', command))
    # Temporary names, which differ every time.
    words = re.sub(r'\btmp\.[\w.]+', 'tmp.*', words).split()
    return ' '.join(w for w in words[:8] if not w.startswith('--format'))


@node('command', 'Which command failed, and what did it say?')
def command(ctx):
    fail = failure(ctx)
    found = COMMAND.search(ctx.job.reason)
    if not found or not fail:
        return judge('Which command failed?', 'the failure reason does not name it', fail,
                     branch='unnamed', key=ctx.job.reason)
    host, status, line = found.groups()
    name = command_name(line)
    facts = {'command': name, 'status': status, 'host': host}
    if status == '124':
        return done('timed-out', f'"{name}" did not finish before its timeout (status 124)',
                    fail, key=f'{name}: timed out', **facts)
    if name.startswith('grep ') and status == '1':
        return done('not-found', f'"{name}" found nothing', fail, key=f'{name}: not found',
                    **facts)
    # What anything on the host wrote to stderr after the command started.
    window = ctx.between(max(1, fail.line - 120), fail.line)
    start = f'orchestra.run.{host}:> '
    started = [i for i, h in enumerate(window) if start in h.text and
               line.strip('\'" ')[:40] in h.text] or \
        [i for i, h in enumerate(window) if start in h.text]
    said = [h for h in window[started[-1] + 1 if started else 0:]
            if f'.{host}.stderr:' in h.text and h.text.split('stderr:', 1)[1].strip()]
    errors = [h for h in said if re.search(r'\b(Error|ERROR|error|[Ff]ailed|E[A-Z]{3,}\b)',
                                           h.text)]
    if not errors:
        return judge(f'Why did "{name}" fail?', f'"{name}" failed with status {status}, and '
                     'none of what it wrote to stderr looks like an error', *said[-3:], fail,
                     branch='unexplained', key=f'{name}: {status}', **facts)
    message = errors[-1].text.split('stderr:', 1)[1].strip()
    return done('error', f'"{name}" failed with status {status}: {short(message)}',
                errors[-1], fail, key=f'{name}: {message}', error=short(message), **facts)
