import re

from bug_scrub.tree.common import date, prs, said, value, who
from bug_scrub.tree.core import done, node

EXAMPLES = {'68272/20261112162704-f8aa7244': 'new/unassigned'}

# A comment that says the team is waiting, or watching, for the bug to happen again,
# however "occurrence" is spelled in the wild ("occurence", "re-occurence" both seen):
# nothing more can be decided until it does, so the issue needs information, not a
# nudge to move its status along.
WAITING = re.compile(r'(?i)\b(?:wait(?:ing)?|observ\w*)\b[\s\w,()-]{0,40}'
                     r'\b(?:re-?)?occurr?ences?\b')


@node('new', 'Has anyone triaged it?')
def new(ctx):
    status, assigned = ctx.first('status'), ctx.first('assigned')
    numbers = prs(ctx)
    if numbers:
        return done('has-pr', f'It is New, but names PR {numbers[0]}: it is being fixed, and '
                    'its status can say so', status, ctx.first('prs'), action='set-status')
    comments = said(ctx, r'^commented: ')
    if comments and WAITING.search(comments[-1].text):
        return done('waiting-for-recurrence', f'{who(comments[-1])} said on '
                    f'{date(comments[-1])[:10]} that it is waiting to happen again, and nothing '
                    'new has: it needs more information, not a status check', status,
                    comments[-1], action='ask-info')
    if value(assigned) in ('', 'nobody'):
        return done('unassigned', 'It is New, and assigned to nobody: it needs triage, someone '
                    'to own it, and its priority and severity checked', status, assigned,
                    action='triage')
    return done('assigned', f'It is New, and assigned to {value(assigned)}, who can confirm '
                'it as Triaged or In Progress', status, assigned, action='set-status')
