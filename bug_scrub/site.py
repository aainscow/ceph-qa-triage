"""The site bug_scrub scrubs, as the DB in use says it (see triage_core.database): which
tracker it is (a Redmine, or a Jira), where it is, the lists of issues a scrub can be of,
the releases they are of, what the site calls the statuses and priorities, who scrubs, the
fields a scrub reads, and where a scrub is shared. Whatever the DB leaves out is the core's
default, which is Ceph's tracker, and what a Redmine's scrub is.

What a status means is known only to those who scrub the issues: a meaning left out of
the statuses is a status the scrub never proposes, so a Jira's scrub proposes no status
change until they are said (bug_scrub check lists the site's statuses).
"""

import hashlib
import re

from triage_core import database, places

from . import profile

# The lists of issues a scrub of Ceph's tracker can be of, by name.
_RADOS = ('https://tracker.ceph.com/projects/rados/issues?set_filter=1'
          '&f%5B%5D=tracker_id&op%5Btracker_id%5D=%3D&v%5Btracker_id%5D%5B%5D=1'
          '&v%5Btracker_id%5D%5B%5D=7&v%5Btracker_id%5D%5B%5D=2&v%5Btracker_id%5D%5B%5D=4'
          '&f%5B%5D=status_id&op%5Bstatus_id%5D=%3D&v%5Bstatus_id%5D%5B%5D=1'
          '&v%5Bstatus_id%5D%5B%5D=18&v%5Bstatus_id%5D%5B%5D=11&v%5Bstatus_id%5D%5B%5D=2'
          '&v%5Bstatus_id%5D%5B%5D=13&f%5B%5D=cf_1&op%5Bcf_1%5D=%21'
          '&v%5Bcf_1%5D%5B%5D=Telemetry')
QUERIES = {
    # Every open issue of RADOS's: its bugs, enhancements, features and cleanups that
    # are New, Triaged, Need More Info, In Progress or Fix Under Review, not reported
    # by telemetry; those updated in the last three weeks first.
    'rados': _RADOS + '&sort=updated_on%3Adesc%2Cid%3Adesc',
    # Those of them updated in the last three weeks: the RADOS bug scrub's list
    # (https://pad.ceph.com/p/bug_scrub_brainstorm).
    'rados-recent': _RADOS + '&sort=priority%3Adesc%2Cupdated_on%3Adesc%2Cid%3Adesc'
                             '&f%5B%5D=updated_on&op%5Bupdated_on%5D=%3Et-'
                             '&v%5Bupdated_on%5D%5B%5D=21',
}
# The snapshot line that says the release a list is of, for the tree's release node.
RELEASE_LINE = 'release of the list'
# Where scrubs are shared, if the DB says nothing.
SHARED = 'none'
BRANCH = 'scrubs'


def value(key, default=None):
    """The DB's value of the scrub: key, else default."""
    found = database.current().get(f'scrub.{key}') if database.current() else None
    return default if found is None else found


def kind():
    """redmine or jira."""
    return places.tracker_kind()


def is_jira():
    return kind() == 'jira'


def lists():
    """{name: query} of the lists a scrub can be of: the DB's, else Ceph's."""
    return dict(value('lists') or ({} if is_jira() else QUERIES))


def default_list():
    """The list a scrub is of when none is named."""
    chosen = value('default')
    found = lists()
    return chosen or ('rados' if 'rados' in found else next(iter(found), ''))


def releases():
    """{list: the release it is of}."""
    return dict(value('releases') or {})


def release_line():
    return value('release_line') or RELEASE_LINE


def fields():
    """The fields a scrub reads, which check says the site has."""
    return tuple(value('fields') or ())


def keep():
    """The fields a snapshot keeps, besides those every issue has; None for all that have a
    value."""
    chosen = value('keep')
    return None if chosen is None else tuple(chosen)


def match_authors():
    """True if a PR's author is matched to the site's people: a Redmine's, whose members
    give the name they have on GitHub; a Jira's account says nothing of who it is there."""
    chosen = value('match_authors')
    return (not is_jira()) if chosen is None else bool(chosen)


def list_of(arg):
    """(name, query) of the list arg names: one of the site's lists, or, for a Redmine, the
    URL of a list as the tracker's page shows it; for a Jira, a search's URL or JQL."""
    found = lists()
    if arg in found:
        return arg, found[arg]
    if not is_jira() and not re.match(r'https?://', arg):
        raise ValueError(f'{arg} is not a list of issues: give its URL, or one of '
                         f'{", ".join(found)}')
    return 'list-' + hashlib.sha256(arg.encode()).hexdigest()[:8], arg


def about(args):
    """What the list args names says of each of its issues, for their snapshots: the
    release it is of, as --release or the DB's releases give it, if either does."""
    chosen = getattr(args, 'release', None) or releases().get(getattr(args, 'list', None) or '')
    return {release_line(): chosen} if chosen else {}


def profile_of(priorities=None):
    """The profile (see profile) the site's issues are scrubbed with: the DB's statuses,
    priorities, urgent priority and people, where it says them. For a Jira, priorities,
    [{'id', 'name'}] as the site lists them, narrow the DB's to those it has; what the DB
    leaves out of a Jira's is no status the scrub proposes, no priority it can rank, and
    no people; a Redmine's are Ceph's."""
    base = profile.Profile()
    if is_jira():
        base = profile.Profile(statuses={}, priorities=(), urgent='', quiet_tags=False)
    chosen = tuple(value('priorities') or base.priorities)
    if priorities is not None:
        have = {p['name'] for p in priorities}
        chosen = tuple(p for p in chosen if p in have)
    urgent = value('urgent')
    urgent = base.urgent if urgent is None else urgent
    return profile.Profile(
        priorities=chosen, urgent=urgent if urgent in chosen else '',
        statuses=dict(value('statuses') or base.statuses),
        people=dict(value('people')) if value('people') else None,
        quiet_tags=base.quiet_tags, tags_field='' if is_jira() else profile.TAGS_FIELD)


def shared_default(db=None, git=None):
    """Where a scrub is shared unless the person's settings say: the DB's scrub.shared as
    it is, a URL#branch or none; or, for db, the scrubs branch of the DB's own repository,
    as its clone names it (its origin), or none for a DB that has no remote."""
    chosen = str(value('shared') or SHARED)
    if chosen != 'db':
        return chosen
    db = db or database.current()
    url = git(db.root) if db is not None and db.root else None
    return f'{url}#{BRANCH}' if url else 'none'
