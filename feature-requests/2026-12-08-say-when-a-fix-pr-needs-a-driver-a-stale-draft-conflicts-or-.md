---
title: 'Say when a fix PR needs a driver: a stale draft, conflicts, or changes asked
  and no answer'
tool: bug_scrub
by: Alex Ainscow
date: '2026-12-08'
status: proposed
---
Fix Under Review is taken as being dealt with, but many such PRs have stalled. On 2026-12-08, 13 draft PRs
fixing recurring teuthology failures were open, some for 7 weeks. The one for the commonest failure (72742,
80756, cited in 16 of 16 batches) has conflicts and a review that asked for changes, with no answer since
October.

What it must do:
- For each PR of an issue, read from GitHub: draft or not, mergeable, the review decision, the days since
  its last push or comment, and whether CI passed.
- Put an issue in a section "Its fix needs a driver" when the issue is seen often (see the hitters request)
  and its PR is a draft with no push for 14 days, conflicts, or has CHANGES_REQUESTED with no push since.
- Say who could drive it: the PR's author or assignees, and if none of them has acted for weeks, say so.
