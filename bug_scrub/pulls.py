"""Where a PR is on its way into ceph, as the RADOS scrub follows it: in review, then
labelled needs-qa, then put in a QA batch (a wip-<someone>-testing branch, with a QA
Run issue on the tracker that its comments link to), then RADOS approved, when the
batch's runs are reviewed, and merged.

GitHub says the first part: whether the PR is a draft, its reviews, its labels and
whether it merges cleanly. The QA batches a PR is in are what its comments say ("This
PR has been added to [wip-...](https://tracker.ceph.com/issues/83392)", and removed
from), and each batch's state is its QA Run issue's status (QA Building, QA Testing,
QA Needs Approval, QA Needs Rerun/Rebuilt, QA Approved). The comment "RADOS approved:
<link>" says the RADOS team approved the PR's runs.
"""

import re

# A QA batch's comment on a PR: added to, or removed from, the batch, with its QA Run
# issue.
BATCH = re.compile(r'This PR has been (added to|removed from) \[([^\]]+)\]\(\s*'
                   r'https?://tracker\.ceph\.com/issues/(\d+)\s*\)')
# The comment that says the RADOS team approved the PR's QA runs.
APPROVED = re.compile(r'(?i)\brados\s+approved\b')
# The reviews' states that say what a reviewer thinks now.
SAYS = ('APPROVED', 'CHANGES_REQUESTED')


def batches(comments):
    """[{'name', 'tracker', 'added'}] of the QA batches the PR's comments say it is in
    now: added to, and not removed from since."""
    now = {}
    for c in comments:
        for m in BATCH.finditer(c.get('body') or ''):
            if m.group(1) == 'added to':
                now[m.group(2)] = {'name': m.group(2), 'tracker': int(m.group(3)),
                                   'added': c.get('when', '')}
            else:
                now.pop(m.group(2), None)
    return list(now.values())


def approved(comments):
    """{'by', 'when', 'text'} of the last comment that says the PR is RADOS approved, or
    None."""
    found = None
    for c in comments:
        body = ' '.join((c.get('body') or '').split())
        if APPROVED.search(body):
            found = {'by': c.get('user', ''), 'when': c.get('when', ''), 'text': body[:200]}
    return found


def verdicts(reviews):
    """[{'user', 'state', 'when'}] of what each reviewer thinks now: their last review that
    approved or asked for changes, unless a later one was dismissed."""
    last = {}
    for r in reviews:
        if r.get('state') in SAYS:
            last[r['user']] = r
        elif r.get('state') == 'DISMISSED':
            last.pop(r.get('user'), None)
    return sorted(last.values(), key=lambda r: r.get('when', ''))


def read(github, number, qa_run=None):
    """PR number as GitHub has it (see GitHub.pull), and, if it is open, its reviews, the
    QA batches it is in, each with its QA Run issue's status, as qa_run(issue) says it
    ({'status', 'assigned'}), and whether it is RADOS approved."""
    pr = github.pull(number)
    if pr.get('state') != 'open':
        return pr
    pr['reviews'] = verdicts(github.reviews(number))
    comments = github.comments(number)
    pr['qa'] = batches(comments)
    for batch in pr['qa']:
        try:
            batch.update(qa_run(batch['tracker']) if qa_run else {})
        except Exception as e:  # noqa: BLE001 - its state unknown, and said so
            batch['status'] = f'unknown: {type(e).__name__}'
    pr['approved'] = approved(comments)
    return pr


def qa_run(tracker, number):
    """{'status', 'assigned', 'updated'} of the QA Run issue number."""
    issue = tracker.get(f'issues/{number}.json')['issue']
    return {'status': (issue.get('status') or {}).get('name', ''),
            'assigned': (issue.get('assigned_to') or {}).get('name', ''),
            'updated': issue.get('updated_on', '')}


def lines(pr):
    """The lines of pr.txt that say where an open PR is besides what GitHub.pull says:
    its reviews, its QA batches and whether it is RADOS approved."""
    out = []
    if pr.get('requested'):
        out.append(f'review requested: {", ".join(pr["requested"])}')
    if 'reviews' in pr:
        said = [f'{"approved" if r["state"] == "APPROVED" else "changes requested"} by '
                f'{r["user"]} on {r["when"][:10]}' for r in pr['reviews']]
        out.append(f'reviews: {"; ".join(said) or "none that approve or ask for changes"}')
    if 'qa' in pr:
        out.append('qa batch: ' + ('; '.join(
            f'{b["name"]}, tracker {b["tracker"]} ({b.get("status") or "status unknown"}'
            f'{", " + b["assigned"] if b.get("assigned") else ""}), added {b["added"][:10]}'
            for b in pr['qa']) or 'none'))
    if pr.get('approved'):
        a = pr['approved']
        out.append(f'rados approved: {a["when"][:10]} by {a["by"]}: {a["text"]}')
    return out
