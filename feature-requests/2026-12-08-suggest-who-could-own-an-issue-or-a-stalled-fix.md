---
title: Suggest who could own an issue or a stalled fix
tool: bug_scrub
by: Alex Ainscow
date: '2026-12-08'
status: proposed
---
Finding owners for recurring failures, done by hand on 2026-12-08, came down to matching the failure to people's
recent work:
- the code and tests in the backtrace or the failing workunit;
- the suite facet that triggers it, for example a facet added by a PR merged three days before the first
  sighting;
- the authors of related merged fixes.

What it must do:
- For an issue with no owner, or a fix that needs a driver, suggest up to 3 people. Use git log and blame on
  the files in the signature, the PRs that last changed the failing test or facet (and whether they merged
  just before the first sighting), and the people who fixed issues it duplicates or relates to.
- Show the reason for each suggestion, beside the issue. It is a suggestion only: nothing is assigned without
  the person's `u` and their yes.
