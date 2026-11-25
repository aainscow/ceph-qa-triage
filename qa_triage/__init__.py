"""qa_triage: the known problems among the failed jobs of a Ceph teuthology QA run.

It is built on triage_core, the framework it shares with other tools. The modules
that moved there keep their names here too, as the same modules, not copies: so
that `from qa_triage import agents`, `from .agents import ...` and a test's
patch of qa_triage.agents all reach the one module, and its state, such as which
agents cannot answer, is not kept twice.
"""

import os
import sys

from triage_core import agents, chat, mcp, panes, scope, tools

for _module in (agents, chat, mcp, panes, scope, tools):
    _name = _module.__name__.rpartition('.')[2]
    sys.modules[f'{__name__}.{_name}'] = _module
    globals()[_name] = _module
del _module, _name

# The judge's and the analyst's prompts and answer schemas are qa_triage's own.
agents.PROMPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'prompts')
