from bug_scrub.tree.common import branch, corruption, quoted, since, value
from bug_scrub.tree.core import done, go, node, unknown

EXAMPLES = {'68272/20261112162704-f8aa7244': 'new/unassigned'}

# The priorities a newly filed issue is flagged for a person at.
URGENT = ('Urgent', 'Immediate')


@node('', 'What does this issue need first?')
def root(ctx):
    status = ctx.first('status')
    # The bug scrub's first rule: a bug that reports data corruption needs a person
    # now, whatever its status or priority. Features and enhancements name data loss
    # too, as what they would prevent, not as what happened.
    kind = ctx.first('tracker')
    found = corruption(ctx) if value(kind) == 'Bug' else None
    if found:
        return done('escalate', f'It is a bug that reports data corruption or loss '
                    f'("{quoted(found)}"): a person must look at it now, whatever its status',
                    found, kind, status, key='data-corruption', action='escalate')
    if not status:
        return unknown('its snapshot gives no status')
    # A newly filed issue someone made Urgent is for a person to look at, as the scrub
    # does first: whether it is, and who takes it.
    priority, created = ctx.first('priority'), ctx.first('created')
    start, scrubbed = since(ctx)
    if value(priority) in URGENT and (value(status) == 'New' or
                                      (start and value(created) >= start)):
        new = 'still New: nobody has triaged it' if value(status) == 'New' else \
            f'was filed on {value(created)[:10]}, since the last scrub on {start[:10]}'
        return done('urgent-new', f'It is {value(priority)}, and {new}; a person should look '
                    'at it now', priority, status, created,
                    *([scrubbed] if scrubbed else []), key='urgent-new', action='flag')
    return go(branch(value(status)), f'It is {value(status)}, with '
              f'{value(priority).lower() or "no"} priority', status, priority)
