"""The decision tree that explains a failed job: see core.py. marks registers the
landmarks, and common has what nodes share; the nodes themselves are the files
of the library's nodes/, which learned (triage_core's, by its old name here too)
loads."""

import sys

from triage_core import learned

sys.modules[f'{__name__}.learned'] = learned

from .core import LANDMARKS, NODES, Finding, code, explain  # noqa: F401,E402
from . import marks, common  # noqa: F401,E402
