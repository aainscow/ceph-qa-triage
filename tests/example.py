"""Where the example DB is (examples/db), which the tests read in place of a real one."""

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, 'examples', 'db')
LIBRARY = os.path.join(DB, 'library')
NODES = os.path.join(LIBRARY, 'nodes')
SCRUB_LIBRARY = os.path.join(DB, 'bug_scrub_library')
PROBLEMS = os.path.join(LIBRARY, 'problems')

# A test that runs the tools without naming a DB runs with this one, never the upstream's,
# which would be cloned from the network.
os.environ.setdefault('QA_TRIAGE_DB', DB)
os.environ.setdefault('BUG_SCRUB_DB', DB)
# Nor does one stop to say that the checkout it runs in is behind its upstream (cli's
# stale_core), which would wait at a terminal for enter.
os.environ.setdefault('QA_TRIAGE_NO_UPDATE_CHECK', '1')
