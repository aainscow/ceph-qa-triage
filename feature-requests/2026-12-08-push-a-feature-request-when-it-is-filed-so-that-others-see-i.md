---
title: Push a feature request when it is filed, so that others see it
tool: bug_scrub
by: Alex Ainscow
date: '2026-12-08'
status: proposed
---
`bug_scrub request` writes the request and commits it in the tool's clone, but it never pushes
(triage_core/requests.py: "which the tool commits alone, and never pushes"). Nothing else pushes it either:
`qa_triage share` and approving a lesson push only the library, from its clone in the cache. So a request
stays on the machine of the person who filed it until they find out they have to push by hand. Nobody who
works on the tool sees it.

What it must do:
- `request` pushes the request's commit to the repository the tool was cloned from, as the library's lessons
  are pushed. If someone else pushed first, it rebases the one commit on top and tries again. Requests are
  one new file each, so they never conflict.
- `--no-push` keeps today's behaviour. If the push fails (no network, no rights), it says so, and keeps the
  commit for `requests --push` to send later.
- `requests --push` pushes any request commits not yet pushed. `requests` shows which ones are local only.
- Pushing a request only asks for a feature. It must never start building it: no agent picks it up, and
  nothing changes the code because of it. Its status stays proposed until a person who will build it agrees
  with the one who asked.
