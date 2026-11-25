"""The framework that qa_triage is built on, for tools that decide things the same way:
a tree of questions in Python and records of known answers decide what they can,
with no AI; an AI judge is asked about the rest; and an analyst changes the tree and
the records, under checks and a person's approval, so that later runs decide such
cases by themselves.

A tool built on it is a domain: it says what its items are, where their evidence is,
and what its prompts ask. The domain sets what the framework cannot know, such as
agents.PROMPTS, the directory of its prompts, before it asks an agent anything.

Moved here so far: the agents (agents, chat, and the evidence tools they get, tools
and mcp), how far a change to a node reaches (scope), and opening a program beside
the screen (panes).
"""
