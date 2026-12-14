from bug_scrub.tree.common import pr, pr_error, prs, value
from bug_scrub.tree.core import done, node, unknown

EXAMPLES = {'66407/20261119204448-8ebe19d2': 'in-progress/pr-open'}


def fix(ctx):
    status, named = ctx.first('status'), ctx.first('prs')
    numbers = prs(ctx)
    if not numbers:
        return done('no-pr', f'It is {value(status)}, and names no PR yet', status, named,
                    action='leave')
    n = numbers[-1]
    found = pr(ctx, n)
    if not found:
        return unknown(f'PR {n} could not be read', pr_error(ctx, n))
    state = value(found.get('state'))
    if state == 'open':
        return done('pr-open', f'PR {n} is open: the issue could be Fix Under Review', status,
                    found.get('state'), action='set-status')
    if state == 'merged':
        return done('pr-merged', f'PR {n} merged on {value(found.get("merged"))[:10]}: the '
                    'issue could be Pending Backport or Resolved', status, found.get('state'),
                    found.get('merged'), action='check-upkeep')
    return done('pr-closed', f'PR {n} was closed without merging', status, found.get('state'),
                action='leave')


@node('in-progress', 'Is there a fix for it yet?')
def in_progress(ctx):
    return fix(ctx)


@node('triaged', 'Is there a fix for it yet?')
def triaged(ctx):
    return fix(ctx)
