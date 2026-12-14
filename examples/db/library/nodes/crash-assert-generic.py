"""A generic assert: one of a return code, of nothing, or of an unexpected error, which
many failures reach. What tells them apart is in the lines before it, in the daemon's
own log: until a node here knows the failure they show, the judge is asked, with them."""

from qa_triage.tree.common import generic_crash
from qa_triage.tree.core import node

# Jobs it was written or checked for, with the path each takes.
EXAMPLES = {
    'lflores-2026-08-06_20:16:33-rados:singleton-nomsgr-main-distro-default-trial/438132': 'crash/assert/generic/error',
}


@node('crash/assert/generic', 'What went wrong before the assert?')
def crash_assert_generic(ctx):
    return generic_crash(ctx, 'assert')
