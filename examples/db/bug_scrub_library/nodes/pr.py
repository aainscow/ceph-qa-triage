import re

from bug_scrub.tree.common import fixes, linked, pr, pr_error, prs, the_pr, value
from bug_scrub.tree.core import done, node, unknown

# 80327 is the pad's example: PR 72259 in a QA batch that waits for approval.
EXAMPLES = {'81958/20261130205125-3a155800': 'pr/qa-testing'}

# What the status of a QA batch's QA Run issue says of a PR in it: where it is, and
# the comment the scrub leaves on its issue, as it says it.
QA = {'QA Building': ('qa-testing', 'PR is in QA testing.'),
      'QA Testing': ('qa-testing', 'PR is in QA testing.'),
      'QA Needs Approval': ('qa-approval', 'PR is waiting for QA approval.'),
      'QA Needs Rerun/Rebuilt': ('qa-rerun', 'PR\'s QA batch needs a rerun.'),
      'QA Approved': ('qa-approved', 'PR passed QA, and is ready to merge.'),
      'QA Closed': ('qa-closed', 'PR\'s QA batch was closed: it needs another QA run.')}
# The label that says a PR is ready for QA, and those of a QA batch's branch.
READY = 'needs-qa'
BATCH = re.compile(r'\bwip-[\w.-]+-testing\b')


@node('pr', 'Where is its PR?')
def pr_state(ctx):
    named = prs(ctx)
    # A PR a comment links to is its fix only if the PR says so: a comment may link to
    # the PR that broke it, or one like it.
    numbers = named or [n for n in linked(ctx) if fixes(ctx, n)]
    if not numbers:
        return unknown('it names no PR, and its comments link to none that says it fixes it')
    n = the_pr(ctx, numbers)
    if n is None:
        # Why, as GitHub said it: with no sign-in, it allows only 60 requests an hour.
        why = pr_error(ctx, numbers[-1])
        return unknown(f'PR {numbers[-1]} could not be read' + (f': {why.text}' if why else ''),
                       why)
    found = pr(ctx, n)
    state, labels = found.get('state'), found.get('labels')
    which = f'PR {n}' + ('' if named else ' (linked in a comment, not named in its fields)')

    def say(where, why, comment, *evidence):
        return done(where, f'{which} {why}: the scrub notes "{comment}"', state, *evidence,
                    action='note-pr', comment=comment, pr=n)
    # A PR merged or closed needs no note: what the issue's status should be then is the
    # first question's.
    if value(state) == 'merged':
        return done('merged', f'{which} merged on {value(found.get("merged"))[:10]}', state,
                    found.get('merged'), action='leave', pr=n)
    if value(state) == 'closed':
        return done('closed', f'{which} was closed without merging', state, found.get('closed'),
                    action='leave', pr=n)
    if value(found.get('draft')) == 'yes':
        return say('draft', 'is open, as a draft', 'PR is still a draft.', found.get('draft'))
    if value(found.get('mergeable')) == 'dirty':
        return say('conflicts', 'has merge conflicts', 'PR needs a rebase: it has merge '
                   'conflicts.', found.get('mergeable'))
    approved = found.get('rados approved')
    if approved:
        if re.search(r'\bDNM\b', value(labels)):
            return say('rados-approved', f'is RADOS approved ({value(approved)[:10]}), but '
                       'labelled DNM', 'PR is RADOS approved, but marked DNM (do not merge).',
                       approved, labels)
        return say('rados-approved', f'is RADOS approved ({value(approved)[:10]})',
                   'PR is RADOS approved, and ready to merge.', approved)
    batch = found.get('qa batch')
    if batch and value(batch) != 'none':
        status = re.search(r'\(([^,)]+)', value(batch))
        where, comment = QA.get(status.group(1) if status else '',
                                ('in-qa', f'PR is in QA batch {value(batch).split(",")[0]}.'))
        return say(where, f'is in QA batch {value(batch)}', comment, batch)
    if BATCH.search(value(labels)) and not batch:
        return say('in-qa', f'is labelled {BATCH.search(value(labels)).group(0)}, a QA '
                   'batch\'s branch', 'PR is in a QA batch.', labels)
    if READY in value(labels).split(', '):
        return say('needs-qa', 'is labelled needs-qa, and is in no QA batch yet',
                   'PR is waiting to be added to a QA batch.', labels,
                   *([batch] if batch else []))
    reviews = found.get('reviews')
    said = value(reviews)
    if 'changes requested by' in said:
        who = re.findall(r'changes requested by (\S+)', said)
        return say('changes-requested', f'has changes requested by {", ".join(who)}',
                   'PR has changes requested.', reviews)
    if 'approved by' in said:
        who = re.findall(r'approved by (\S+)', said)
        return say('approved', f'is approved by {", ".join(who)}, but not labelled needs-qa',
                   'PR is approved, and needs the needs-qa label to be tested.', reviews, labels)
    return say('in-review', f'is open, and no review approves it or asks for changes yet'
               + ('' if reviews else ' (its reviews were not read)'),
               'PR is waiting for review.', *([reviews] if reviews else [labels]))
