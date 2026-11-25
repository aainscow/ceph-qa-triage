"""What tells an issue's failure apart, from its subject and description: the assert
that failed, the message an abort gave, the test that failed, or the function it
failed in. Two issues that name the same may be one problem filed twice.

The snapshot searches the tracker for the most telling of them when it is taken
(see snapshot.take), and the tree's duplicate node compares what the search found.
"""

import re

ASSERT = re.compile(r'\bceph_assert(?:_always)?\(')
# What each other kind of signature looks like, the most telling first.
KINDS = (
    ('abort', re.compile(r'\bceph_abort_msg\(\s*"([^"]{4,120})"\s*\)')),
    ('test', re.compile(r'\b(TEST_\w{4,})')),
    ('script', re.compile(r'\b((?:qa/)?(?:standalone|workunits)/[\w./-]+\.sh)\b')),
    ('function', re.compile(r'\b((?:[A-Za-z_]\w*::)+~?[A-Za-z_]\w{2,})\b')),
)
# Functions too common to tell one failure from another.
COMMON = re.compile(r'^(?:std|boost|ceph::buffer|ceph)::|^(?:PrimaryLogPG::do_op|'
                    r'OSD::ms_dispatch)$')
# A signature with less than this many letters and digits says too little alone, as
# "!empty()": the search adds the next one to it.
TELLING = 12


def _asserts(text):
    """The expressions of the asserts in text, each to its matching parenthesis."""
    found = []
    for m in ASSERT.finditer(text or ''):
        depth, start = 1, m.end()
        for n in range(start, min(len(text), start + 300)):
            depth += {'(': 1, ')': -1}.get(text[n], 0)
            if depth == 0:
                found.append(text[start:n].strip())
                break
    return found


def signatures(*texts):
    """[(kind, what)] the texts name, the most telling first, each once."""
    found = []
    for text in texts:
        found += [('assert', what) for what in _asserts(text) if ('assert', what) not in found]
    for kind, regex in KINDS:
        for text in texts:
            for m in regex.finditer(text or ''):
                what = m.group(1).strip()
                if (kind, what) not in found and not (kind == 'function' and COMMON.search(what)):
                    found.append((kind, what))
    return found


def telling(what):
    """True if what has letters and digits enough to tell one failure from another."""
    return len(re.sub(r'[^A-Za-z0-9]', '', what)) >= TELLING


def query(found):
    """The words to search the tracker with: those of the most telling signature, and
    of the next too if it says too little alone; '' for none."""
    words = []
    for kind, what in found:
        words += [w for w in re.split(r'[\s"\']+', what) if len(w) >= 3 and w not in words]
        # An abort's message, as "unexpected error", is shared by many: the function
        # it is in says which.
        if telling(' '.join(words)) and kind != 'abort':
            break
    return ' '.join(words[:5])
