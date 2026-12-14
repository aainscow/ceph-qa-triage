from bug_scrub.tree.common import days, pr, pr_error, prs, value
from bug_scrub.tree.core import done, node, unknown

EXAMPLES = {'75062/20261111163600-f4131c58': 'fix-under-review/no-pr'}

# Days without activity after which an open PR has stalled.
STALE = 60
# Days redmine-upkeep may take to move the issue of a PR that merged: it runs every
# twelve hours.
UPKEEP = 1


@node('fix-under-review', 'Where is its fix?')
def fix_under_review(ctx):
    status, named = ctx.first('status'), ctx.first('prs')
    numbers = prs(ctx)
    if not numbers:
        return done('no-pr', 'It is Fix Under Review, but its Pull request ID names no PR',
                    status, named, action='set-pr')
    states = {}
    for number in numbers:
        states[number] = pr(ctx, number)
        if not states[number]:
            return unknown(f'PR {number} could not be read', pr_error(ctx, number))
    waiting = [n for n in numbers if value(states[n].get('state')) == 'open']
    merged = [n for n in numbers if value(states[n].get('state')) == 'merged']
    if waiting:
        n = max(waiting, key=lambda each: value(states[each].get('updated')))
        quiet = days(ctx, value(states[n].get('updated')))
        if quiet is not None and quiet >= STALE:
            return done('stale', f'PR {n} is open, and has had no activity for {quiet} days',
                        states[n].get('state'), states[n].get('updated'), action='ping-pr')
        return done('in-review', f'PR {n} is open, and was last updated {quiet} days ago',
                    states[n].get('state'), states[n].get('updated'), action='leave')
    if merged:
        n = max(merged, key=lambda each: value(states[each].get('merged')))
        since = days(ctx, value(states[n].get('merged')))
        if since is not None and since >= UPKEEP:
            return done('merged', f'PR {n} merged {since} days ago, but the issue is still Fix '
                        'Under Review: redmine-upkeep moves an issue when its PR merges, so it '
                        'may have failed on this one', states[n].get('state'),
                        states[n].get('merged'), status, action='check-upkeep')
        return done('merged-just-now', f'PR {n} merged less than a day ago: redmine-upkeep '
                    'will move the issue', states[n].get('state'), states[n].get('merged'),
                    action='leave')
    n = numbers[-1]
    return done('closed', f'PR {n} was closed without merging: the issue needs another fix, '
                'or another status', states[n].get('state'), states[n].get('closed'), status,
                action='new-fix')
