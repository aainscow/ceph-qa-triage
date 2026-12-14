from bug_scrub.tree.common import comments_after, date, days, said, who
from bug_scrub.tree.core import done, node, unknown

EXAMPLES = {'79893/20260923195200-212bab97': 'need-more-info/no-answer'}

# Days with no answer after which someone should ask again, or close the issue.
WAIT = 30


@node('need-more-info', 'Did anyone answer what was asked?')
def need_more_info(ctx):
    asked = said(ctx, r'^status: .* -> Need More Info$')
    if not asked:
        return unknown('its history does not say when it was set to Need More Info')
    asked = asked[-1]
    since = comments_after(ctx, asked)
    if since:
        return done('answered', f'{who(since[-1])} commented on {date(since[-1])[:10]}, after '
                    f'{who(asked)} asked for more information on {date(asked)[:10]}: someone '
                    'should read the answer', asked, since[-1], action='review-answer')
    waited = days(ctx, date(asked))
    if waited is not None and waited >= WAIT:
        return done('no-answer', f'No one else has commented in the {waited} days since '
                    f'{who(asked)} asked for more information', asked, action='ping-or-close')
    return done('waiting', f'{who(asked)} asked for more information {waited} days ago',
                asked, action='leave')
