"""A generic abort: one of a return code, of nothing, or of an unexpected error, which
many failures reach. What tells them apart is in the lines before it, in the daemon's
own log: until a node here knows the failure they show, the judge is asked, with them."""

from qa_triage.tree.common import generic_crash
from qa_triage.tree.core import node

# Jobs it was written or checked for, with the path each takes.
EXAMPLES = {
    'skanta-2026-09-18_23:45:18-rados-wip-bharath3-testing-20260918.154843-main-distro-default-trial/568120': 'crash/abort/generic/error',
}


@node('crash/abort/generic', 'What went wrong before the abort?')
def crash_abort_generic(ctx):
    return generic_crash(ctx, 'abort')
