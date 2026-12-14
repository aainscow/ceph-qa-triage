"""What a tracker calls the things a bug scrub sets, and who scrubs its issues: its
priorities, the highest first; the statuses an issue moves through, by what each
means to the scrub; and the people whose changes on a day make it a scrub's (see
scrub.last_scrub).

bug_scrub's are tracker.ceph.com's. A scrub of another tracker's issues (a Jira's,
say) gives its own with use() before it reads them; each module reads the profile in
use when it is asked, not when it is imported.
"""

from dataclasses import dataclass, field

# What the scrub means by each status, and what tracker.ceph.com calls it.
STATUSES = {
    # Reported, and nobody has looked at it yet.
    'new': 'New',
    # Looked at, and its owner, if any, knows of it.
    'triaged': 'Triaged',
    'in-progress': 'In Progress',
    # Its fix is a PR under review.
    'review': 'Fix Under Review',
    # Fixed, and its fix waits to be backported.
    'backport': 'Pending Backport',
    'resolved': 'Resolved',
    # Waits for its reporter to say more.
    'info': 'Need More Info',
    'duplicate': 'Duplicate',
}


@dataclass(frozen=True)
class Profile:
    # The priorities an issue can have, the highest first.
    priorities: tuple = ('Immediate', 'Urgent', 'High', 'Normal', 'Low')
    # The priority an issue that needs a person now is raised to; it and those above it
    # are the pressing ones.
    urgent: str = 'Urgent'
    # {what it means to the scrub (see STATUSES): the tracker's name of it}; a meaning
    # left out is a status the scrub never proposes.
    statuses: dict = field(default_factory=lambda: dict(STATUSES))
    # {user id: name} of the people who scrub the issues; None for answers.PEOPLE.
    people: dict = None
    # True if an update that only tags an issue can mail no one, as a Redmine's can (its
    # suppress_mail); a Jira mails the issue's watchers of any change.
    quiet_tags: bool = True
    # The custom field the scrub's tags are written in, commas between them (a tag may
    # have spaces), as the tracker's people tag the issues they scrub; '' for the
    # tracker's own tags (a Redmine tags plugin's tag_list, a Jira's labels).
    tags_field: str = ''

    def mailed(self):
        """What an update that only tags an issue mails, as a person is told."""
        return 'The tracker mails no one of it.' if self.quiet_tags else \
            'The tracker mails the issue\'s watchers of it, as it does of any change.'

    def status(self, meaning):
        """The tracker's name of the status that means meaning, or ''."""
        return self.statuses.get(meaning, '')

    def rank(self, priority):
        """Where priority is among the priorities, the highest 0; after them all if it
        is none of them."""
        return self.priorities.index(priority) if priority in self.priorities \
            else len(self.priorities)

    def pressing(self, priority):
        """True if priority is urgent, or above it."""
        return priority in self.priorities and self.rank(priority) <= self.rank(self.urgent)

    def unowned(self):
        """The statuses of an issue that nobody may have taken yet: new, or triaged."""
        return tuple(s for s in (self.status('new'), self.status('triaged')) if s)


# tracker.ceph.com's people tag the issues they scrub in "Tags (freeform)"; its tags
# plugin answers an update of tag_list through the API with HTTP 500.
TAGS_FIELD = 'Tags (freeform)'
current = Profile(tags_field=TAGS_FIELD)


def use(profile):
    """Scrub with profile from now on; the profile used until then."""
    global current
    before, current = current, profile
    return before
