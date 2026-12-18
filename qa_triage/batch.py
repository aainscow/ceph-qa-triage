"""W in a review of several runs (watch --review): the runs of one QA tracker finished
together.

A QA batch is reviewed run by run, each with its own groups to agree with; but once
every run of its QA tracker that the reviewer did not ignore (X) is done, what is
posted is the batch's, once: a comment on each known tracker issue the runs saw again,
and on each PR an analysis found caused a failure, with the jobs of every run; a new
tracker issue for each new failure, however many runs it failed in, its jobs put
together across the runs as watch's summary puts them (watch.key_of); one section of
the RADOS wiki, headed by the QA tracker; "Rados approved" on each PR under test; and
the QA tracker approved. The jobs of an ignored run go into none of it. A failure is
told of even where its job passed in another run of the batch, as a rerun's would.

Nothing is posted twice. A run whose own W posted something before keeps its jobs out
of the comment on that issue or PR, and a comment left with no jobs is not posted; and
what is posted here is kept as posted in the review of every run whose jobs it covers,
so that a later W, in the batch or in a review of the run alone, does not post it again.

The screen asks the person about each update first (tui.Screen.finish_together); the
review's finish command posts those posted in the background.
"""

import subprocess
import urllib.error
from dataclasses import replace

from triage_core import places

from . import report, watch


def results(parts):
    """The results of parts, [(a run's review, a group's number, its results)], in their
    order."""
    return [r for _, _, rs in parts for r in rs]


def by_failure(parts):
    """parts, [(a run's review, a group's number, its results)], put together by their
    failure, of whichever run, as watch's summary puts together the jobs that failed the
    same way (watch.key_of): [[(review, number, results)]], in the order of each
    failure's first group."""
    found = {}
    for part in parts:
        found.setdefault(watch.key_of(part[2][0]), []).append(part)
    return list(found.values())


class Batch:
    """The runs W finishes together, as lead, the review W was pressed in (or the first
    run's, from the summary), finds them: lead's run and those together gives, which one
    approval on its QA tracker covers. every is all of them, the oldest first, the order
    their jobs are told of in; reviews those not ignored, whose jobs are told of; ignored
    the others. Where W finishes the run alone, every is []: a review of one run, the
    watchers' watch, and runs with no QA tracker known. What is posted is posted through
    lead."""

    def __init__(self, lead):
        self.lead = lead
        every = [lead, *lead.together()] if lead.batch and lead.together else []
        # The review whose QA tracker the runs' is: the wiki's section is headed by it.
        self.qa_review = next((review for review in every if review.qa_tracker()), None)
        self.qa = self.qa_review.qa_tracker() if self.qa_review else None
        self.every = sorted(every, key=lambda review: watch.when(review.session.run)) \
            if self.qa else []
        self.reviews = [review for review in self.every if not review.ignored()]
        self.ignored = [review for review in self.every if review.ignored()]

    def runs(self):
        """The runs whose jobs are told of, the oldest first."""
        return [review.session.run for review in self.reviews]

    def name(self, run):
        """run in a few words, told apart from the batch's others (watch.names)."""
        return watch.names([review.session.run for review in self.every]).get(run) or run

    def waits(self):
        """[(run, why)] of the runs W waits for: of those not ignored, each not done yet
        (Review.qa_waits)."""
        return self.lead.qa_waits()

    def look(self):
        """[(a run's review, a group's number, its results)] of the groups of every run
        still to look into: no record or judge placed them, and no analysis found a PR
        under test caused them. The wiki lists them under "Still to look into"."""
        return [(review, n, rs) for review in self.reviews for n, (_, rs) in review.numbered()
                if not rs[0].problem and not rs[0].sure and not review.blamed_pr(rs[0])]

    def new(self):
        """[[(a run's review, a group's number, its results)]] of the new failures, each
        with its groups of every run (by_failure): those no record or judge placed in a
        tracker issue, and that no analysis found a PR under test caused. A run's group
        whose new issue, or comment on an issue, was posted already is left out."""
        return by_failure([
            (review, n, rs) for review in self.reviews for n, (_, rs) in review.numbered()
            if not rs[0].problem and not review.blamed_pr(rs[0]) and not any(
                w['posted'] for w in review.ways(rs) if w['way'] in ('issue', 'tracker'))])

    def caused(self):
        """{PR number: [(a run's review, a group's number, its results)]} of the groups of
        every run an analysis found a PR under test caused, by the PR; a group whose
        comment on a PR was posted already is left out."""
        found = {}
        for review in self.reviews:
            for n, (_, rs) in review.numbered():
                pr = review.blamed_pr(rs[0])
                if pr and not any(w['posted'] for w in review.ways(rs) if w['way'] == 'pr'):
                    found.setdefault(pr, []).append((review, n, rs))
        return found

    @staticmethod
    def pr_text(number, parts):
        """The comment on PR number about the failures of parts, [(a run's review, a
        group's number, its results)], for its developer: each failure's account, as a
        run's is (Review.pr_text), with its jobs of every run."""
        return '\n\n---\n\n'.join(failure[0][0].pr_text(results(failure), number)
                                  for failure in by_failure(parts))

    def sightings(self):
        """[(tracker issue, [(a run's review, its results)], the comment)] of the known
        tracker issues the runs saw again (Review.sightings): apart from those a PR under
        test was found to cause, and those resolved after a run began, one comment on
        each, with the jobs of every run as /a/ paths, each naming its run. A run whose
        comment on the issue was posted already is left out of it, and an issue with no
        run left is left out."""
        found = {}
        for review in self.reviews:
            for issue, _, groups, _, posted in review.sightings(news=True):
                if not posted:
                    found.setdefault(issue, []).append((review, [r for rs in groups for r in rs]))
        return [(issue, parts, parts[0][0].jobs_text([r for _, rs in parts for r in rs]))
                for issue, parts in found.items()]

    def wiki(self):
        """The runs' one section of the RADOS wiki, as a run's is (report.wiki): headed by
        their QA tracker, with each failure once, and its jobs of every run, put together
        as watch's summary puts them."""
        titles, created, found = {}, {}, []
        for review in self.reviews:
            titles.update(review.tracker_titles())
            created.update({pid: when for pid, when in review._created.items() if when})
            found += report.unsuspected(review.results, review.checked())
        if len(self.reviews) > 1:
            # Those no record or judge placed are put together by what the tree found, as
            # watch's summary has them, not as the judge of each run grouped them.
            found = [replace(r, group='') for r in found]
        runs = self.runs()
        return report.wiki(self.qa_review.session.run, found, self.qa_review.session.header,
                           titles, self.lead.opened(runs, created), runs=runs)

    def approval(self):
        """(the comment, [(PR, why it is approved or not, True if it is)], {PR: (where the
        approval was posted, when)}): "Rados approved", with a link to the runs' section
        of the wiki, for each PR the runs test, once. A PR an analysis found caused a
        failure in any of them is left out; another is approved if a run approves it
        (Review.approval). An approval a run's own W posted, ignored or not, is not posted
        again."""
        text = f'{places.approved()}: {self.qa_review.wiki_link()}'
        caused, rows = {}, {}
        for review in self.reviews:
            for _, rs in report.groups(review.results):
                pr = review.blamed_pr(rs[0])
                if pr and review.session.run not in caused.setdefault(pr, []):
                    caused[pr].append(review.session.run)
            for number, why, ok in review.approval_rows():
                if number not in rows or ok and not rows[number][1]:
                    rows[number] = (why, ok)
        found = []
        for number in sorted(rows, key=int):
            if number in caused:
                found.append((number, 'an analysis found it caused a failure in ' +
                              ', '.join(map(self.name, caused[number])) + ', so it is left out',
                              False))
            else:
                found.append((number, *rows[number]))
        done = {}
        for review in self.every:
            done.update(review.approved())
        return text, found, done

    def qa_posted(self):
        """(where, when) of the approval on the QA tracker, if a run's W posted it, or
        this did; else None."""
        return next((review.posted_for_run()['qa'] for review in self.every
                     if review.posted_for_run().get('qa')), None)

    def qa_approval(self):
        """(the QA tracker, its author: (id, name) or None, the comment, and the PRs an
        analysis found caused a failure in any run), as Review.qa_approval gives them for
        one run."""
        qa, author, text, _ = self.qa_review.qa_approval()
        caused = sorted({review.blamed_pr(rs[0]) for review in self.reviews
                         for _, rs in report.groups(review.results)} - {None}, key=int)
        return qa, author, text, caused

    # Posting, in the background: what the screen asked about first.

    def not_yet(self):
        """Raise, if W must wait for a run."""
        # Taken here, not above: review imports the screen (tui), which imports this.
        from .review import QA_WAITS
        left = self.waits()
        if left:
            raise ValueError(f'not yet: {QA_WAITS} ' + '; '.join(f'{run}: {why}'
                                                                for run, why in left))

    def post_sightings(self, say):
        """A comment on each known tracker issue the runs saw again (sightings), with
        the tracker's API key; kept as posted for each run whose jobs it lists."""
        self.not_yet()
        todo = self.sightings()
        key = self.lead.needs_tracker_key() if todo else None
        done, failed = 0, []
        for k, (issue, parts, text) in enumerate(todo, 1):
            say(f'Comment {k} of {len(todo)}: tracker issue {issue}')
            try:
                url = self.lead.comment_issue(key, issue, text)
            except (urllib.error.URLError, OSError, ValueError) as e:
                failed.append(f'Tracker issue {issue}: the tracker did not take it: {e}')
                continue
            line = f'Commented on tracker issue {issue}: {url}'
            say(line)
            for review, rs in parts:
                review.state.keep(rs, 'posted', 'a reviewer', 0, [line], paid=False,
                                  summary=f'tracker {issue}')
            done += 1
        say(*failed, f'Posted {done} of {len(todo)} comments on tracker issues the runs saw '
                     'again.')

    def post_approvals(self, say):
        """ "Rados approved" on each PR to approve (approval), with gh or a GitHub token;
        kept as posted for every run."""
        self.not_yet()
        text, rows, done = self.approval()
        todo = [number for number, _, ok in rows if ok and number not in done]
        posted, failed = 0, []
        for k, number in enumerate(todo, 1):
            say(f'Approval {k} of {len(todo)}: PR #{number}')
            try:
                url = self.lead.comment_pr(number, text)
            except (urllib.error.URLError, OSError, ValueError,
                    subprocess.SubprocessError) as e:
                failed.append(f'PR #{number}: GitHub did not take it: {e}')
                continue
            for review in self.reviews:
                review._posted(f'pr {number}', url)
            say(f'Approved PR #{number}: {url}')
            posted += 1
        say(*failed, f'Posted the approval on {posted} of the {len(todo)} PRs to approve.')

    def approve_qa(self, how, say):
        """Approve the runs on their QA tracker, once (approve: the comment, status QA
        Approved, and assigned back to its author; comment: the comment alone), with the
        tracker's API key; kept as posted for every run."""
        self.not_yet()
        found = self.qa_posted()
        if found:
            say(f'The QA tracker was approved already, {found[1]}: {found[0]}')
            return
        from .review import QA_APPROVED
        qa, author, text, _ = self.qa_approval()
        key = self.lead.needs_tracker_key()
        try:
            url = self.lead.update_issue(
                key, qa, notes=text, status_id=QA_APPROVED if how == 'approve' else None,
                assigned_to_id=author[0] if how == 'approve' and author else None)
        except (urllib.error.URLError, OSError) as e:
            raise ValueError(f'the tracker did not take it: {e}') from e
        for review in self.reviews:
            review._posted('qa', url)
        say(f'Approved the runs on their QA tracker: {url}' if how == 'approve' else
            f'Commented on the QA tracker: {url}')

    def lines(self):
        """What W does with the runs, in lines, for the finish command."""
        if not self.every:
            return ['W finishes this run alone: it is not one of a review of several runs '
                    'with a QA tracker (watch --review).']
        said = [f'QA tracker {self.qa}: W finishes these runs together, once every one of '
                'them is done:', *(f'    {run}' for run in self.runs())]
        if self.ignored:
            said += ['Left out, as ignored:', *(f'    {review.session.run}'
                                                for review in self.ignored)]
        left = self.waits()
        if left:
            from .review import QA_WAITS
            said += [f'Not yet: {QA_WAITS}', *(f'    {run}: {why}' for run, why in left)]
        return said
