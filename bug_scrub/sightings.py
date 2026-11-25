"""Where an issue was seen in teuthology: the jobs of QA runs that qa_triage's library
settled in it (its labels/, which people and qa_triage's analyst write), with when
each run was scheduled.

bug_scrub reads the library's files, and imports nothing of qa_triage. A snapshot
copies what was known of its issue when it was taken (seen/qa_triage.txt), as the
library goes on learning.
"""

import collections
import os
import re

import yaml

# A run's name says when it was scheduled: <who>-2026-11-05_15:04:03-<suite>-...
RUN_DATE = re.compile(r'-(\d{4}-\d\d-\d\d)_(\d\d:\d\d:\d\d)-')


def index(library):
    """{issue number: [(when the run was scheduled, '<run>/<job>', who settled it)]}
    from the labels of qa_triage's library at library; {} if there is none."""
    labels = os.path.join(library or '', 'labels')
    found = collections.defaultdict(list)
    if not library or not os.path.isdir(labels):
        return found
    for name in sorted(os.listdir(labels)):
        if not name.endswith('.yaml'):
            continue
        with open(os.path.join(labels, name)) as f:
            data = yaml.safe_load(f) or {}
        run = str(data.get('run', ''))
        m = RUN_DATE.search(run)
        when = f'{m.group(1)}T{m.group(2)}Z' if m else ''
        for job, label in (data.get('jobs') or {}).items():
            problem = str((label or {}).get('problem') or '')
            if problem.isdigit():
                found[int(problem)].append((when, f'{run}/{job}', str(label.get('by', ''))))
    for seen in found.values():
        seen.sort()
    return found
