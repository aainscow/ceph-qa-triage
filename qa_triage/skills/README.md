# Skills

A skill is a task recipe for an AI agent that uses qa_triage for a person: when to
use it, the commands, what to read in the output, and what to hand the person. Each
is `<name>/SKILL.md`, with a name and a description in its front matter, as agents
that load skills from a folder read them.

`qa_triage skills` lists them, `qa_triage skills <name>` prints one, and
`qa_triage skills --install <folder>` copies them into the folder an agent loads
skills from.
