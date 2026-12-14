import re

from bug_scrub.tree.common import value
from bug_scrub.tree.core import done, node, unknown

EXAMPLES = {'83365/20261127103508-1d835808': 'owner/code'}

CODE = 'code/history.txt'
# How many of the team who wrote the code are offered, the most commits first.
MOST = 5


@node('owner', 'Who could own it?')
def owner(ctx):
    assigned = ctx.first('assigned')
    if value(assigned) not in ('', 'nobody'):
        return unknown(f'it is assigned to {value(assigned)}', assigned)
    named = ctx.search(CODE, r'^named: ', 'named: ', max_hits=10)
    if not named:
        return unknown('the scrub looked up no code of ceph\'s that it names')
    since = ctx.search(CODE, r'^since: ', 'since: ', max_hits=1)
    wrote = ctx.search(CODE, r'^authors: ', 'authors: ', max_hits=10)
    commits, cited = {}, []
    for hit in wrote:
        said = hit.text[len("authors: "):].partition(": ")[2]
        mine = False
        for m in re.finditer(r'(\S+) (\d+) = ([^;]+)', said):
            name = m.group(3).strip()
            commits[name] = commits.get(name, 0) + int(m.group(2))
            mine = True
        if mine:
            cited.append(hit)
    paths = ', '.join(h.text[len('named: '):].split(',')[0] for h in named)
    day = value(since[0]) if since else '?'
    if not commits:
        return unknown(f'no one on the team committed to {paths} since {day}', *named, *wrote)
    ranked = sorted(commits.items(), key=lambda c: (-c[1], c[0]))[:MOST]
    who = ', '.join(f'{name} ({n})' for name, n in ranked)
    return done('code', f'Nobody owns it. It came from teuthology, and names {paths}; of the '
                f'team, those who committed most to it since {day}: {who}', assigned, *named,
                *cited, action='assign', candidates=dict(ranked))
