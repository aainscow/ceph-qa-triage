"""Jobs that waited: hung until teuthology killed them, or timed out waiting
for the cluster. What they waited for says what failed, but rarely why."""

import re

from .common import at, before, failure, short
from .core import done, judge, node, unknown
from .failures import command_name


def command_text(ctx, ran):
    """The command teuthology logged last in ran, its command lines. A script
    given to bash -c is logged one line at a time: its lines are joined, without
    the ones that only set up the shell."""
    lines = [ran[-1]]
    for hit in reversed(ran[:-1]):
        if hit.line != lines[0].line - 1:
            break
        lines.insert(0, hit)
    if len(lines) == 1:
        return command_name(ctx.match('command', lines[0]).group(2))
    script = [ctx.match('command', h).group(2).strip() for h in lines[1:]]
    script = [s for s in script if s.strip("'") and not re.match(r'set -\w+$|\w+=\S*$', s)]
    return '; '.join(script[-2:])


@node('hung', 'What was the job doing when it was killed?')
def hung(ctx):
    killed = ctx.last('killed')
    end = killed.line if killed else float('inf')
    started = before(ctx.hits('task'), end)
    task = ctx.match('task', started[-1]).group(1) if started else ''
    waiting = before(ctx.hits('waiting_test'), end)
    if waiting:
        test, waited = ctx.match('waiting_test', waiting[-1]).groups()
        return done('test', f'the {task} task was still waiting for the test {test}, after '
                            f'{waited} seconds', waiting[-1], key=f'waiting for {test}',
                    test=test, hung_task=task)
    ran = before(ctx.hits('command'), end)
    if not ran:
        return unknown('the job ran no command before it was killed', killed,
                       branch='no-command')
    host = ctx.match('command', ran[-1]).group(1)
    name = command_text(ctx, ran)
    return judge(f'Why did the {task} task hang?', f'the last command it ran was "{name}" on '
                 f'{host}{at(ran[-1])}', ran[-1], killed, branch='command',
                 key=f'{task}: {name}', hung_task=task, command=name)


WAITS = (
    (r'timeout expired in (\w+)', None),
    (r'(\w+): failed before timeout expired', None),
    (r'expired waiting for healthy cluster', 'wait_until_healthy'),
    (r'snap trimming before timeout', 'snap_trimming'),
    (r'reached maximum tries', 'MaxWhileTries'),
)


@node('timeout', 'What did the job wait for, and what stopped it?')
def timeout(ctx):
    reason, fail = ctx.job.reason, failure(ctx)
    wait = ''
    for pattern, name in WAITS:
        found = re.search(pattern, reason)
        if found:
            wait = name or found.group(1)
            break
    wait = wait or short(reason, 60)
    line = fail.line if fail else float('inf')
    hung = before(ctx.hits('asok_timeout'), line)
    if hung:
        return done('admin-socket', f'{wait} timed out, and before it an admin socket '
                                    f'command timed out{at(hung[0])}: a daemon stopped '
                                    'answering', hung[0], fail,
                    key=f'{wait}: admin socket timed out', wait=wait)
    slow = before(ctx.hits('slow_ops'), line)
    if slow:
        return judge(f'What blocked the ops, so that {wait} timed out?',
                     f'{wait} timed out, and there were slow ops from{at(slow[0])}', slow[0],
                     fail, branch='slow-ops', key=f'{wait}: slow ops', wait=wait)
    return judge(f'Why did {wait} not finish?', f'{wait} timed out, and the log shows no '
                 'admin socket hang and no slow ops before it', fail, branch='unexplained',
                 key=wait, wait=wait)
