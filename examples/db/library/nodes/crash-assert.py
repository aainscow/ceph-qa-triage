from qa_triage.tree.common import assert_line, generic_assert
from qa_triage.tree.core import done, go, node

# Jobs it was written or checked for, with the path each takes.
EXAMPLES = {
    'skanta-2026-03-25_22:46:45-rados-wip-bharath8-testing-2026-03-25-1848-distro-default-trial/122186': 'crash/assert/specific',
    'skanta-2026-04-09_03:57:47-rados-wip-bharath16-testing-2026-04-08-1405-distro-default-trial/141122': 'crash/assert/specific',
}


@node('crash/assert', 'Is the assert one that tells problems apart by itself?')
def crash_assert(ctx):
    message = ctx.facts['message']
    if generic_assert(message):
        # Of a return code, or of nothing: many failures reach it, and what went wrong
        # is in the lines before it.
        return go('generic', f'"{message}" is checked for many errors: what went wrong is '
                             'in the lines before it', assert_line(ctx))
    return done('specific', f'"{message}" in {ctx.facts["source"]} names the check that '
                            'failed', assert_line(ctx))
