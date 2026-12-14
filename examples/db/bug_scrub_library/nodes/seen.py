from bug_scrub.tree.common import (LOW_HANGING, TEUTHOLOGY, links_since, low_hanging, runs,
                                   seen_since, since)
from bug_scrub.tree.core import done, node, unknown

EXAMPLES = {'83356/20261125093556-ddae1cde': 'seen/again'}


@node('seen', 'Was it seen in teuthology since the last scrub?')
def seen(ctx):
    start, scrubbed = since(ctx)
    if not start:
        return unknown('its snapshot does not say when it was taken')
    # Jobs that qa_triage's library settled in it, and comments that link to a QA run,
    # since the last scrub: a problem seen again is more pressing than it was.
    jobs = seen_since(ctx, start)
    links = links_since(ctx, TEUTHOLOGY, start)
    if not jobs and not links:
        return unknown(f'it was not seen in teuthology since {start[:10]}')
    said = []
    if jobs:
        said.append(f'qa_triage settled {len(jobs)} job{"" if len(jobs) == 1 else "s"} in it')
    if links:
        linked = len(runs(links))
        said.append(f'comments link {linked} QA run{"" if linked == 1 else "s"}')
    total = len(runs(jobs + links))
    # Tagged low-hanging-fruit, its priority is as the scrub's people chose it.
    lhf = low_hanging(ctx)
    then = f'it is tagged {LOW_HANGING}, so its priority stays' if lhf else \
        'its priority may need to go up'
    return done('again', f'Seen in {total} QA run{"" if total == 1 else "s"} since the last '
                f'scrub, on {start[:10]} ({", and ".join(said)}): {then}',
                *(jobs[-3:] + links[-3:] + ([lhf] if lhf else [])), scrubbed, key='seen-again',
                action='bump', runs=total)
