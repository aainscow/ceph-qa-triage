from bug_scrub.tree.common import (PR_LINK, fixes, linked, owner, person, pr, prs, the_pr,
                                   value)
from bug_scrub.tree.core import done, node, unknown

EXAMPLES = {'82288/20261123144134-fd10bd6c': 'fields/pr-unlinked'}

# The statuses of an issue that has a fix, which its Backport field should say where
# to take.
FIXED = ('Fix Under Review', 'Pending Backport', 'Resolved')
# The states of a PR whose author is the one to see the issue through.
LIVE = ('open', 'merged')


@node('fields', 'Are its fields and its PRs in order?')
def fields(ctx):
    number = value(ctx.first('issue'))
    status, kind, assigned = ctx.first('status'), ctx.first('tracker'), ctx.first('assigned')
    numbers = prs(ctx)
    wrong, facts = [], {}
    # A PR the issue names should name the issue too, as "Fixes:" its URL.
    for n in numbers:
        found = pr(ctx, n)
        if found and not fixes(ctx, n):
            wrong.append(('pr-unlinked', f'the description of PR {n} does not link to this issue',
                          found.get('state')))
    # A PR a comment links to that says it fixes this issue, where the field names
    # another: a fix proposed since, maybe. A person decides, so the field is left as it
    # is, and whoever owns the issue is asked to look (see bug_scrub's update.along).
    if numbers:
        proposed = [n for n in linked(ctx) if n not in numbers and fixes(ctx, n) and
                    value(pr(ctx, n).get('state')) in LIVE]
        if proposed:
            n = proposed[0]
            found = pr(ctx, n)
            wrong.append(('pr-proposed', f'a comment links to PR {n} ({value(found.get("state"))}'
                          f', by {value(found.get("author"))}), whose description says it fixes '
                          f'this issue, but its Pull request ID field names PR '
                          f'{", ".join(str(m) for m in numbers)}: whoever owns it should review '
                          f'PR {n}, and name it in the field if it is the fix',
                          found.get('named'), fixes(ctx, n)))
            facts['proposed'] = n
    # A PR the comments link to, where the Pull request ID field names none: the one
    # whose description says it fixes this issue, open or merged, is its fix. Another is
    # only for a person to look at: a comment may link to the PR that broke it.
    if not numbers:
        links = linked(ctx)
        fixing = [n for n in links if fixes(ctx, n) and value(pr(ctx, n).get('state')) in LIVE]
        if fixing:
            n = fixing[0]
            found = pr(ctx, n)
            wrong.append(('pr-not-named', f'a comment links to PR {n} ({value(found.get("state"))}'
                          f', by {value(found.get("author"))}), whose description links to this '
                          'issue, but its Pull request ID field names no PR: it should name it',
                          found.get('named'), fixes(ctx, n)))
            facts['pr'] = n
            numbers = [n]
        elif links:
            n = links[0]
            found = pr(ctx, n)
            wrong.append(('pr-not-named', f'a comment links to PR {n} ({value(found.get("state"))}'
                          f', by {value(found.get("author"))}), but its Pull request ID field '
                          'names no PR: if that PR fixes it, the field should name it',
                          found.get('named')))
        else:
            said = ctx.search('description.md', PR_LINK, 'github.com/ceph/ceph/pull/', max_hits=3)
            said += ctx.search('journal/*.md', PR_LINK, 'github.com/ceph/ceph/pull/', max_hits=3)
            if said:
                wrong.append(('pr-not-named', 'it links to a PR, but its Pull request ID field '
                              'names none: if the PR fixes it, the field should say so', said[-1]))
    # A bug with a fix should say which releases need it, or that none do.
    if value(kind) == 'Bug' and value(status) in FIXED and prs(ctx) and \
            not value(ctx.first('backport')):
        wrong.append(('no-backport', 'it is a bug with a fix, but its Backport field is empty: '
                      'it should name the releases that need the fix, or say none do',
                      ctx.first('backport')))
    # Whoever wrote its fix should own it, as the scrub assigns it to them.
    n = the_pr(ctx, numbers)
    author = person(ctx, n) if n is not None else None
    if author and value(pr(ctx, n).get('state')) in LIVE and value(author) != value(assigned):
        wrong.append(('wrong-owner', f'{value(assigned) or "nobody"} is assigned to it, but '
                      f'{value(author)} wrote PR {n}, which fixes it: they should own it',
                      assigned, author))
        facts['owner'], facts['owner_pr'] = value(author), n
    elif numbers and value(assigned) in ('', 'nobody'):
        wrong.append(('unowned-fix', f'PR {numbers[0]} fixes it, but nobody is assigned to it',
                      assigned))
    if not wrong:
        return unknown('its fields and its PRs are in order, as far as this node knows')
    who, why, said = (facts['owner'], f'they wrote PR {n}', author) if 'owner' in facts \
        else owner(ctx)
    sentence = '; '.join(w[1] for w in wrong)
    return done(wrong[0][0], f'{sentence[0].upper()}{sentence[1:]}. Who should fix it: {who}, '
                f'as {why}', *[e for w in wrong for e in w[2:]], said, status,
                action='fix-fields', **dict(facts, owner=who, problems=[w[0] for w in wrong]))
