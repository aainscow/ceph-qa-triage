"""What a scrub looks up besides each issue and its PRs, once for all of them: the QA
Run issue of each QA batch its PRs are in, who each PR's author is on the tracker,
and, for an issue from teuthology that nobody owns, the code it names and who wrote
it (see code). The snapshots keep what was found, for the nodes to read and cite.

The scrub reads issues several at once, so what is looked up is kept under a lock.
"""

import os
import threading

from . import answers, code, pulls


class Lookups:
    """tracker and github, to look things up in; cache, a directory to keep what lasts
    a week in (the repository's files and their history); project, the tracker
    project whose members issues are assigned to; team, the active developers
    (developers.Developer), who issues nobody owns go to."""

    def __init__(self, tracker, github, cache, project=None, team=()):
        self.tracker, self.github, self.project = tracker, github, project
        self.team = {d.login: d.name for d in team if d.name}
        self.history = code.History(github, os.path.join(cache, 'code'))
        self._runs, self._people, self._members = {}, {}, None
        self._lock = threading.Lock()

    def qa_run(self, number):
        """{'status', 'assigned', 'updated'} of QA Run issue number, read once."""
        with self._lock:
            if number in self._runs:
                return self._runs[number]
        found = pulls.qa_run(self.tracker, number)
        with self._lock:
            self._runs[number] = found
        return found

    def members(self):
        """{plain name: tracker name} of the project's members, read once."""
        with self._lock:
            if self._members is not None:
                return self._members
        found, offset = {}, 0
        if self.project:
            try:
                while True:
                    page = self.tracker.get(f'projects/{self.project}/memberships.json',
                                            limit=100, offset=offset)
                    for m in page.get('memberships', []):
                        if m.get('user'):
                            name = m['user'].get('name', '')
                            found[answers.plain(name)] = name
                    offset += len(page.get('memberships', []))
                    if not page.get('memberships') or offset >= page.get('total_count', 0):
                        break
            except Exception:  # noqa: BLE001 - no one matched, then
                found = {}
        with self._lock:
            self._members = found
        return found

    def person(self, login):
        """The tracker name of GitHub user login: an active developer's, or the project's
        member's whose name is the one they give on GitHub; '' if none is."""
        if not login:
            return ''
        if login in self.team:
            return self.team[login]
        with self._lock:
            if login in self._people:
                return self._people[login]
        try:
            name = self.members().get(answers.plain(self.github.user(login)), '')
        except Exception:  # noqa: BLE001 - not known
            name = ''
        with self._lock:
            self._people[login] = name
        return name

    def code(self, issue):
        """What the snapshot keeps of the code issue names and who wrote it, with who of
        them is on the team, or None; None too if GitHub cannot say."""
        try:
            found = self.history.context(issue.get('subject') or '', issue.get('description') or '')
        except Exception:  # noqa: BLE001 - not known, and the owner is chosen as for others
            return None
        if found:
            logins = {login for authors in found['authors'].values() for login, _ in authors}
            found['team'] = {login: self.team[login] for login in sorted(logins)
                             if login in self.team}
        return found
