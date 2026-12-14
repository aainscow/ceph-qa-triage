from bug_scrub.tree.common import CLOSED, search_found, signatures, telling
from bug_scrub.tree.core import done, node, unknown

EXAMPLES = {'48896/20261109222209-4b214392': 'duplicate/closed'}

# The kinds of signature that tell one failure from another well enough for two issues
# that share one to be the same problem, perhaps: not a function alone, nor a script,
# which runs many tests, nor an assert as short as "!empty()".
TELLING = ('assert', 'abort', 'test')


@node('duplicate', 'Does another issue report the same failure?')
def duplicate(ctx):
    named = [s for s in signatures(ctx) if s[0] in TELLING and telling(s[1])]
    if not named:
        return unknown('its subject and description name no assert, abort or test telling '
                       'enough to look for in other issues')
    found = search_found(ctx)
    for kind, what, line in named:
        alike = [f for f in found if what in f[2].text or (f[3] and what in f[3].text)]
        if not alike:
            continue
        number, status, hit, excerpt = alike[0]
        others = len(alike) - 1
        also = f', and {others} other issue{"" if others == 1 else "s"} too' if others else ''
        if status in CLOSED:
            return done('closed', f'#{number} ({status}) names the same {kind}, {what}{also}: '
                        'the problem may have come back after its fix, or this may duplicate it',
                        line, hit, excerpt, key=what, action='check-duplicate', duplicate=number)
        return done('open', f'#{number} ({status}) names the same {kind}, {what}{also}: one '
                    'may duplicate the other', line, hit, excerpt, key=what,
                    action='check-duplicate', duplicate=number)
    return unknown(f'no other issue the search found names {named[0][1]}')
