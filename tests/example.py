"""Where the example DB is (examples/db), which the tests read in place of a real one."""

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, 'examples', 'db')
LIBRARY = os.path.join(DB, 'library')
NODES = os.path.join(LIBRARY, 'nodes')
SCRUB_LIBRARY = os.path.join(DB, 'bug_scrub_library')
PROBLEMS = os.path.join(LIBRARY, 'problems')
