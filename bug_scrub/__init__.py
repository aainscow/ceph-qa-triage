"""bug_scrub: what each issue of a tracker list needs, for a bug scrub of
tracker.ceph.com, built on triage_core as qa_triage is.

Each issue is snapshotted (snapshot.py) and explained by a tree of questions in
Python, whose nodes are the files of the library's nodes/ (bug_scrub_library/ by
default): what it needs, such as a person now, triage, or a look at why its merged
fix did not move it on, with the lines of the snapshot that show it. Nothing uses
AI yet, and nothing is posted.
"""
