"""The site's values, as the DB in use says them (see database): where its tracker and its
runs are, where its pull requests are, the words of its approvals and its wiki. Each is
read when asked, never when a module is imported, so that a tool that starts with a DB
sees that DB's; what the DB leaves out is Ceph upstream's.
"""

import re
import urllib.parse

from .database import site


def tracker():
    """The tracker's address, without a closing slash."""
    return str(site('tracker.url')).rstrip('/')


def tracker_host():
    """The tracker's host, as a person says where they post: tracker.ceph.com."""
    return urllib.parse.urlsplit(tracker()).netloc or tracker()


def tracker_kind():
    return site('tracker.kind')


def tracker_project():
    """The project of the tracker that issues are filed in, unless the person's settings
    say another."""
    return str(site('tracker.project'))


def tracker_about():
    """The words the agents' prompts use for the tracker."""
    return site('tracker.about')


def issues():
    """The tracker's issues' address, to a number's: https://tracker.ceph.com/issues/."""
    return f'{tracker()}/issues/'


def issue_url(number):
    return f'{issues()}{number}'


def pulpito():
    """The address of the page of the runs, without a closing slash."""
    return str(site('runs.pulpito')).rstrip('/')


def archive():
    """The address the runs' job files are served at over https, without a closing slash."""
    return str(site('runs.archive')).rstrip('/')


def qa_project():
    """The tracker project whose issues are a QA batch each."""
    value = site('runs.qa_project')
    return int(value) if str(value).isdigit() else value


def github():
    """The repository whose pull requests the runs test: owner/name."""
    return site('runs.github')


def pulls():
    """The address of the repository's pull requests, to a number's, without a slash."""
    return f'https://github.com/{github()}/pull'


def pull_url(number):
    return f'{pulls()}/{number}'


def pull_link():
    """A regex, which finds a link to a pull request of the repository in text, with its
    number as the group."""
    return re.compile(rf'github\.com/{re.escape(github())}/pull/(\d+)')


def bare(url):
    """url without its scheme: pulpito.ceph.com."""
    return re.sub(r'^https?://', '', url)


def issue_link():
    """A regex that matches a link to a tracker issue at the start of a text, with its
    number as the group."""
    return re.compile(rf'^https?://{re.escape(bare(tracker()))}/issues/(\d+)\b')


def branch_link():
    """A regex that finds, in text, the page of the runs of a branch, with its name as the
    group."""
    return re.compile(rf'{re.escape(bare(pulpito()))}/\?branch=([\w.+-]+)')


def run_link(tail=r'([\w.+-]+-\d{4}-\d{2}-\d{2}_\d{2}:\d{2}:\d{2}-[^\s/?#"<>|)\]]+)'):
    """The source of a regex that finds a link to a run, or to one of its jobs, in text, on
    the page of the runs or the archive, with the run's name as the group."""
    return (rf'(?:{re.escape(bare(pulpito()))}|{re.escape(bare(archive()))})/{tail}')


def wiki():
    """The address of the wiki of reviewed runs, without a closing slash."""
    return str(site('runs.wiki.url')).rstrip('/')


def wiki_page(base):
    """The wiki's page for the base branch base (main, tentacle): the page the DB names for
    it, else its name in capitals."""
    pages = site('runs.wiki.pages') or {}
    return str(pages.get(base) or pages.get(str(base).upper()) or str(base).upper())


def wiki_anchor(qa):
    """The anchor of the section of the wiki's page that is headed by the address of the
    QA issue qa, as the wiki makes it from the heading: its letters and digits."""
    return re.sub(r'[^a-z0-9]', '', issue_url(qa).lower())


def approved():
    """The words of a PR's approval, as people post it: Rados approved."""
    return site('runs.wiki.approved')


# The most bytes of a new-issue link (measured on tracker.ceph.com, 2026-12-16): one of
# 2,555 bytes works, 2,795 gives a person who is not signed in a 502, as the sign-in
# page repeats the address; past about 8 KB it is refused.
LINK_MOST = 2400
LINK_CUT = ('(qa_triage: the rest of this description is on your clipboard: '
            'paste it here)')


def new_issue_link(subject, description, project):
    """(link, description, cut): a link that opens the tracker's new-issue form for
    project filled in, as a Bug with subject and description, and creates nothing until
    the person presses Create there; the description the form gets; and whether that
    is less than the whole description. A description too long for a link (LINK_MOST
    bytes in all) is cut at a line and ends with a line that says the person has the rest
    on the clipboard. The link is None for a tracker that is not Redmine."""
    if tracker_kind() != 'redmine':
        return None, description, False
    base = (f'{tracker()}/projects/{urllib.parse.quote(str(project), safe="")}/issues/new'
            '?issue[tracker_id]=1&issue[subject]=')

    def link(subject, text):
        return (f'{base}{urllib.parse.quote(subject, safe="")}'
                f'&issue[description]={urllib.parse.quote(text, safe="")}')
    subject = ' '.join(str(subject).split())
    if len(link(subject, description).encode()) <= LINK_MOST:
        return link(subject, description), description, False
    # The subject too is cut, at the last, if it alone would not leave room for the note.
    while subject and len(link(subject, LINK_CUT).encode()) > LINK_MOST:
        subject = subject[:max(0, len(subject) - max(1, len(subject) // 10))]
    room = LINK_MOST - len(link(subject, '\n' + LINK_CUT).encode())
    kept = []
    for line in description.split('\n'):
        room -= len(urllib.parse.quote(line + '\n', safe='').encode())
        if room < 0:
            break
        kept.append(line)
    text = '\n'.join(kept).rstrip('\n') + ('\n\n' if kept else '') + LINK_CUT
    return link(subject, text), text, True
