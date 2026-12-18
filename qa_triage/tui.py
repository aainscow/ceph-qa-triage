"""A full-screen front end for qa_triage review, in curses.

The screen lists the run's groups of jobs, as the summary gives them, shows what
the tree and the records found for the one selected, and does a command for a
key. The commands are review.Review's, which does the work: the screen shows
their output. The keys that ask an agent say so. The judge's are done when
pressed, as a call of the judge's costs little; the analyst's ask first, saying the
most a lesson may cost. While the agent works, the screen says so, and how long it
has taken. The bottom line always says what the agents have cost.
"""

import base64
import contextlib
import curses
import datetime
import difflib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import textwrap
import traceback
from dataclasses import dataclass, replace

from triage_core import places, web
from triage_core.screen import coloured

from . import approve, batch, config, report, share, trackerpane, watch
from .agents import UNUSABLE, readable
from .sources import github_token, https_base, tracker_key

# The keys along the bottom: those that cost nothing, then, on a line of their own,
# those that ask an agent, which costs.
FREE_KEYS = (('↑↓', 'select'), ('space', 'agree'), ('+ -', 'jobs'), ('enter', 'details'),
             ('v', 'walk through'), ('h', 'history'), ('tab', 'pane'), ('T', 'tracker'),
             ('s', 'sort'),
             ('y', 'copy'),
             ('m', 'mouse'), ('f', 'files'), ('i', 'update records'), ('p', 'PRs'),
             ('w', 'wiki'), ('c', 'comment'), ('r', 'retriage'), ('W', 'done'),
             ('o', 'options'), ('?', 'help'), ('q', 'quit'))
# The top line says so, on red, always: what the agents say may be wrong.
AI_WARNING = ' AI CAN MAKE MISTAKES: CHECK IT '
# Beside the agents on the status line.
CHOOSE_AI = '   (press o to choose the AI agents)'
AI_KEYS = (('j', 'judge'), ('u', 'judge all'), ('l', 'learn'), ('d', 'doubt'), ('t', 'talk'),
           ('J', 'judge again'), ('L', 'learn again'))
HELP = '''Keys

  up, down, page up, page down, home, end   choose a group of jobs
  space     agree: tick the group if you agree with its result, or clear the
            tick. [✓] marks it in the list, and the line under the run shows
            how many groups you have agreed with, so you can see where you got
            to. The tick is cleared if the group's result changes, for example
            after a retriage. W waits until you have agreed with every group.
            On a group that a PR under test may have caused, space instead
            says that the PR did not cause it (the key hint reads "not the
            PR"). The jobs keep their result, and the wiki lists the PR as
            unrelated.
  +         show the group's jobs, one row each with its own tick, or hide them
            again. space on a job's row ticks that job; on the group's row it
            ticks every job in the group. The group's box is [✓] once every
            job is ticked, and [-] while only some are.
  -         hide the group's jobs again
  enter     show the lower pane's account of the group's first job in a pager
  h         history: show, or hide again, what is left out of the lower pane
            at first. It shows the latest explanation, from the analyst or the
            judge, or, where neither has explained the group, what the tree and
            the records found. With history on, it also shows what the agents
            said before, the discussions, and what the tree and the records
            found.
  v         walk through why the group has the result it has, one step at a
            time. The steps are on the left. On the right, a viewer shows the
            log lines each step rests on, opened at the right line with its
            regex matches highlighted. You can wrap, search, filter, go to a
            line, open your own viewer there (e), or start an agent beside the
            review to argue the step you are on (a, costs AI). The walk starts
            at the group's first job, or at the job you chose. [ and ] move to
            the group's other jobs, so you can check that each belongs there.
            Press ? there for more.
  tab       move to the lower pane, where the same keys scroll it, then to the
            tracker pane if it is shown (T), and back to the list
  T         tracker: show, or hide again, on the right of the list and the lower
            pane, the tracker issue the group is placed in, as bug_scrub's review
            shows one: its fields, its description, its history, and the PRs it
            names, with whether each is merged. It is read from the tracker as it
            is first shown, and kept in the cache, which is shown, saying so, if
            the tracker cannot be read. A group placed in a PR, or that an
            analysis found a PR under test caused, shows the PR. A group placed in
            nothing shows the record that nearly fits it, if one does. The pane's
            title says why it shows what it does, and its first line names the
            other issues the group's record names. tab moves into it, and the
            keys and the wheel scroll it. It needs a terminal at least 120
            columns wide. The review remembers whether it is shown.
  s         sort the list: by group (the default), or one row per job, by job
            number or by the test it ran. The keys act on the job's whole
            group, as they do on the group's row. The lower pane shows the job
            itself.
  shift-up, shift-down                      scroll the lower pane
  m    turn the mouse on or off (the mouse setting; it starts on). With the
       mouse on, the wheel scrolls whichever of the list, the lower pane or a
       pager it is over. A click goes into the list or the lower pane, and
       on a row it chooses that row (enter shows all of it). A drag selects
       text, staying in the pane it began in where panes are side by side, and
       copies it to the clipboard when you let go, as Claude Code's full
       screen does. A double click selects and copies a word, and a triple
       click the line. The text stays highlighted: shift and an arrow move its
       far end and copy it again, and a click anywhere, escape or another key
       clears it. Turn the mouse off to use the terminal's own selection; or
       hold shift (option in iTerm2) to select as the terminal does while the
       mouse is on.
       Tracker issues (TR 82976, issue 82976), PRs (PR #61202) and URLs are
       links, in terminals that support them (OSC 8: iTerm2, WezTerm, kitty,
       Ghostty, GNOME Terminal, Konsole, Windows Terminal; tmux 3.4 with its
       hyperlinks feature). The end of the key hints line shows how to open
       one in your terminal (cmd-click in iTerm2), going by its environment.
       The links setting turns links off.
  y    copy the lower pane to the clipboard, or all of a pager
  f    files: list the files in the job's archive
  c    comment: show the draft comment for the run's QA tracker issue
  i    update records: tell the people who need to know about the group's
       failure. A box offers the recommended action first:
       - a comment on the PR under test that the analyst found caused the
         failure, explaining it to its developer;
       - a comment on the tracker issue the failure is, saying it was seen
         again, with only its jobs (as /a/ paths) or with what was found;
       - for a new failure, "Open a new tracker issue": it shows the subject and
         description (the analyst's suggestion, if it made one, else a draft
         from what was found) and opens the tracker's new-issue form in your
         browser (o), filled in. Nothing is made until you press Create
         there, so you need not have an API key, only be signed in on the
         tracker. If the description is too long for a link, the form has its
         first part and the clipboard has all of it, to paste. Afterwards
         choose "Keep a record for a tracker issue you filed by hand", with
         the new issue's number, so the tree places jobs like these in it.
       It can also comment on all the tracker issues the run saw again at
       once, as the I key does. Whatever it posts is shown to you first, in full, so
       you can post it, edit it or leave it. Anyone can read what is posted,
       and it does not name the agent. The box can also keep a record for an
       issue you filed by hand, so the tree places jobs like these in it: with
       no AI where the tree explains the failure; where it does not, it asks
       the analyst to place them there, once you say so.
       Commenting on a PR needs gh signed in, or a GitHub token. Commenting
       on a tracker issue needs the tracker's API key. The setup page (o)
       takes both and tells you how to get them.
  W    done, once you have agreed with every group (space). It wraps up the
       run step by step, asking before each:
       - the groups still to look into;
       - the changes waiting for approval;
       - a tracker issue for each new failure (its form is opened for you);
       - a comment on each PR that an analysis found caused a failure;
       - a comment on each known issue seen again (I);
       - the run's section of the RADOS wiki, copied for you to paste in;
       - "Rados approved" on the PRs (P);
       - the run approved on its QA tracker.
       Where a key is missing, it tells you how to make one and takes it.
       You can also do any step by hand: it copies the text and opens the
       page.
       In a review of all the runs of a branch or a QA tracker issue (watch
       --review; ? in its pane of runs says more), W finishes the runs of the
       QA tracker together instead, once every run that is not ignored is
       done: it names the runs first, then goes through these steps once for
       all of them, with the jobs of every run.
  I    update every tracker issue the run saw again. Once you are happy with
       the issues the groups are placed in, this comments on each one, with
       its jobs as /a/ paths. It skips issues that a PR under test caused,
       and issues resolved after the run began (the run saw those before
       their fix). All the comments are shown first, for you to post or leave.
       Comments already posted are not posted again.
  P    approve the PRs: post "Rados approved", with a link to the run's
       section of the RADOS wiki (post that first, with w), on each PR the run
       tests that was merged into the build it ran, except any that an
       analysis found caused a failure. The PRs, and why each is or is not
       approved, are shown first.
  w    wiki: the run's section for the RADOS team's wiki of reviewed runs, in
       Textile, to paste there (drafts/wiki.textile has it too)
  p    PRs: the PRs the run tests, from its QA tracker and the PRs merged into
       its branch. Each is shown with its title from GitHub and the groups
       whose jobs ran a file it changes. The line under the title says how
       many there are.
  r    retriage: triage again with the records and the tree as they are now.
       This works while an agent is working too, but not while the run is
       first being triaged. Whatever an agent says meanwhile is given to the
       groups as they are at that point. If a lesson is checking a change
       against earlier runs, the retriage waits for that to finish.
  j    judge: get the judge's verdict on the group                   costs AI
  u    judge all: get the judge's verdict on every group it has not been
       asked about                                                   costs AI
       The judge decides the groups the tree and the records could not, and
       checks and explains the ones they did decide. If it disagrees with a
       decision, the group moves to its own section, "The judge disagrees
       with these", with what the judge says it is instead. Then it
       recommends the groups the analyst should learn from, and offers to ask
       the analyst. It is suggested when the review starts. A group the
       judge recommends asking the analyst about is marked [analyst?] in the
       list, and its lower pane says why and how to ask (l).
       The judge works in the background, so you can keep using the screen.
       The line above the keys shows its progress. The group it is working on
       shows a spinner where the list marks the chosen one. While that group
       is chosen, the lower pane shows what the judge writes, as it writes it.
       Its answers appear in the lower pane as it gives them. x stops it.
  l    learn: ask the analyst to learn from the group                costs AI
       The analyst works in the background, as the judge does. While it works,
       the lower pane shows what it is doing when its group is selected. Once
       it has answered, the answer is shown there. If the failure is new and
       no tracker issue fits, the analyst may suggest one, with a subject and
       a description; the lower pane shows it and how to raise it (i).
       A key that asks an agent while another is working in the background
       waits for it. The group is marked … in the meantime, the line above
       the keys shows what is waiting, and x stops it all.
  d    doubt: ask the analyst whether the group's result is right    costs AI
       On a job's own row (+ shows them), it asks about that job alone; on the
       group's row, about the group's first job. Say why you doubt it, and
       what the job is if you know: a tracker number (the analyst must then
       place the job in that issue) or new. When it is done, a box shows the
       analyst's response, whether it agrees with you or not. You can:
       - accept it, which keeps the response and any change it made, checks
         the change again and pushes it;
       - dismiss it;
       - discuss it with the analyst, in the analyst's own program if it has
         one, continuing its session with all the evidence. When you leave,
         it is asked once more for its final answer, including any change the
         discussion called for, and the box shows that.
       Press d on the group again to see a response that is waiting for you.
  t    talk: talk with an analyst about the group's first job        costs AI
       Choose the analyst from a menu. Agents with an interactive program
       start it on this terminal; for the others, you talk here. It starts
       with the evidence, what the tool found, how to change the records and
       the tree, and what was said about the job before. Ask it for its
       proposal and it writes proposal.json. When you leave the program, the
       proposal is checked, and kept only if it passes. An analyst with no
       program of its own is talked with here, where /propose asks for the
       proposal.
  o    options: choose the analyst that learn, doubt and talk use in this
       review, from a menu: the agents in your config, each kind of agent
       installed here, or any agent you type, with its model. Or open the
       setup page over the review, as qa_triage setup shows it: each setting
       in your config file, with what it is for, to change, check and save.
       The review picks up what you save at once: the judge, the analyst,
       their keys, the limits on lessons, approval, the editor, the tracker
       and the mouse. The job files, the ceph clone and the library belong to
       the triage, so changes to them take effect in the next review. The
       setup page changes the analyst for every review. The line above the
       keys shows which agents will be asked. Or change the keys of this
       screen: choose an action, then press its new key. A key that another
       action has swaps with it. They are saved as the keys setting in your
       config file, and used at once.
  J L  judge or learn again, though already asked                    costs AI
  A    approve: review the changes to the records and the tree that are
       waiting for your approval, one at a time in a box. The box shows what
       failed, as the analyst found it, what the change does, and the commit
       to inspect its code in (with git show). If you keep a change, it is
       made again on top of the library as others have changed it meanwhile,
       checked again, and pushed to the shared library. If that fails, a box
       says why and offers to have the analyst make the change again (costs
       AI). If you reject a change, it is set aside. The review asks about
       the changes waiting as it opens, and about a lesson's change as soon
       as the lesson is done. The line above the keys shows how many are
       waiting. A works while an agent does, and what you keep is checked once
       the agent is done.
       If you keep none of those waiting, A then asks about each change kept
       here and not pushed yet, as when a push failed: push it or drop it. No
       one else has those until they are pushed. The line above the keys shows
       how many there are.
  x    stop the agent working in the background, or the checks of its answer.
       When the screen is waiting for the analyst, as it does to get a talk
       ready, press x or escape. Nothing the agent was doing is kept, and
       what it had cost by then is spent. While the run is being triaged, x
       stops the triage: the jobs triaged by then stay, and the rest (for
       example, jobs whose logs take long to read) are left for the next
       review.

The list's colours:
  green   a known problem's failure, as the tool takes it
  red     a regression: a failure that an analysis found a PR under test
          caused (these come first, in a section of their own)
  yellow  everything else: a failure the tool is not sure of, one the judge
          disagrees with (in a section of their own), and a new problem
A new problem the tree explains is one the tree's questions explained
conclusively, with no record that nearly fits. It is new for sure and needs
no judge, but it needs a tracker issue (i opens its form). Groups for you to look
into are marked "unmatched" when the judge is needed or was not sure, and
"judged" when the judge said the problem is new.

What an agent said is kept in review.json in the output directory, and shown in
the lower pane, newest first. The report, the drafts and results.json are
written there each time the results change. j and l show an agent's answer
again, at no cost, once it has been asked. A discussion continues the analyst's
session about the job. If you start the review again with the same output
directory, it starts from all of this.
  ctrl-l   redraw the screen
  q    quit

In a pager: up, down, page up, page down and home, end scroll; y copies it all;
q closes it.
A question waits for your answer in a box in the middle of the screen. Enter
answers and escape cancels. A paste of several lines is one answer. Press y or
n, then enter, to answer yes or no.
The bottom line shows what the agents have cost so far.'''
SPINNER = '|/-\\'
# The mark of a group that waits for a turn of the AI, or for the groups before it.
WAITING = '…'
# What stopping an agent means, asked before, and said after.
STOPPING = 'What it has cost so far is spent, and nothing it was doing is kept.'
STOPPED = 'Nothing it was doing is kept, and what it had cost by then is spent.'
# The keys that talk with an agent on this terminal: they are refused while an
# agent works in the background. Those that ask an agent in the background wait
# for it instead; r, which triages again, is refused only while the run is first
# triaged.
BUSY = [ord(key) for key in 't']
# How wide a box with something to read in it is, at most.
DIALOG_WIDTH = 100
# The keys that choose yes and no in a box that asks.
YES_NO = {ord('y'): 0, ord('Y'): 0, ord('n'): 1, ord('N'): 1}
# What the person may do with a change that waits for approval.
# The tracker issues and pull requests the screens name, and the URLs they show: each
# is a hyperlink (OSC 8), its text as it is and the URL hidden, which a click opens
# (cmd-click in iTerm2), as Claude Code's links are. Off with the links setting.
LINK = re.compile(r'(?P<url>https?://[^\s\'"<>()\[\]]*[^\s\'"<>()\[\].,;:])'
                  r'|\b(?:TR|[Tt]racker(?: issue)?|[Ii]ssues?|[Pp]roblem) #?(?P<issue>\d{4,6})\b'
                  r'|\bPR ?#?(?P<pr>\d{3,6})\b')
# What a double click selects: a word, as a terminal's is, with a path's or a URL's
# parts.
WORD = re.compile(r'[\w./:@~+#-]+')
# What can be done with a change that approving did not keep.
REVISE = 'Ask the analyst to make the change again, against the library as it is now (costs AI)'
REJECT_NEEDLESS = 'Reject it (the library already places the job this way)'
SHOW_CHECKS = 'Show every check from the rerun'
TRY_AGAIN = 'Try again (check it again now)'
LATER = 'Later (press A to come back to it)'
# What A and W ask of each change kept here and not pushed yet.
PUSH_ONE = ('Push it', 'Do not push it (drop it)', 'Show everything it changes')
PUSH_BACK = 'Back to the previous one'
# How long the count of the changes kept here and not pushed yet stands before git is
# asked again: the screen is drawn several times a second.
UNPUSHED_FOR = 30
APPROVING = ('Keep it (check it again, then push it to the shared library)',
             'Show everything: what the analyst found, and the code', 'Reject it',
             'Later (press A, here or in any review, to come back to it; '
             'qa_triage pending lists it)')
# Shift and an arrow: they move the far end of the text selected.
SHIFTED = (curses.KEY_SLEFT, curses.KEY_SRIGHT, curses.KEY_SR, curses.KEY_SF)
# How many lines the mouse wheel scrolls.
WHEEL = 3
# The fewest rows of the list, as the line under it is dragged.
LIST_ROWS = 3
# Where the screen's layout is kept, in the cache: the rows of the list, and the
# columns of watch's pane, as the person dragged them.
LAYOUT = 'layout.json'
# A "press" and the key it names, in what the review says: the keys setting may name
# another key.
PRESS = re.compile(r'\b([Pp]ress) (space|enter|tab|backspace|delete|[^\s,.;:()])(?=[\s,.;:)]|$)')


def key_codes(key):
    """The codes window.getch() gives for key, as config.REVIEW_KEYS names keys."""
    named = {'enter': (10, 13, curses.KEY_ENTER), 'space': (ord(' '),), 'tab': (9,),
             'backspace': (curses.KEY_BACKSPACE, 127, 8), 'delete': (curses.KEY_DC,)}
    return named[key] if key in named else (ord(key),)


def key_name(code):
    """What config.REVIEW_KEYS calls the key whose code window.getch() gave; None for
    one the keys setting cannot give an action."""
    named = next((name for name in config.KEY_NAMES if code in key_codes(name)), None)
    return named or (chr(code) if 32 < code < 127 else None)


def keymap(chosen):
    """The review's keys, as the keys setting, chosen, changes them: ({the code of a
    key pressed: the code of the key REVIEW_KEYS gives its action, or None for a key no
    action has any more}, {the key REVIEW_KEYS gives an action: the key it has now}),
    for the keys that changed alone. The defaults, if the setting does not hold
    together, as config.load says it must."""
    try:
        keys = config.review_keys(chosen)
    except ValueError:
        keys = config.REVIEW_KEYS
    changed = {action: key for action, key in keys.items() if key != config.REVIEW_KEYS[action]}
    codes = {code: None for action in changed
             for code in key_codes(config.REVIEW_KEYS[action])}
    for action, key in changed.items():
        codes.update(dict.fromkeys(key_codes(key), key_codes(config.REVIEW_KEYS[action])[0]))
    return codes, {config.REVIEW_KEYS[action]: key for action, key in changed.items()}


def unnamed(code):
    """What to call a key the keys setting cannot give an action, from its code."""
    if 0 <= code < 32:
        return f'ctrl-{chr(code + 96)}'
    try:
        return curses.keyname(code).decode(errors='replace')
    except (curses.error, ValueError):
        return f'the key {code}'


def keys_now(chosen):
    """The keys setting, chosen, in a few words: 'walk through enter, details v'."""
    return ', '.join(f'{config.action_named(action) or action} {key}'
                     for action, key in (chosen or {}).items())


def layout(cache, **changed):
    """The screen's layout, as kept in cache, with changed kept too; {} for none."""
    path = cache and os.path.join(cache, LAYOUT)
    try:
        with open(path) as f:
            kept = json.load(f)
    except (OSError, TypeError, ValueError):
        kept = {}
    if changed and path:
        kept.update(changed)
        with contextlib.suppress(OSError):
            os.makedirs(cache, exist_ok=True)
            with open(path + '.new', 'w') as f:
                json.dump(kept, f)
            os.replace(path + '.new', path)
    return kept
# The terminal's reports of the mouse, asked of it directly, as Claude Code's full
# screen does: a button pressed and let go, and the mouse's motion while one is held
# (1002), in SGR's form (1006), which tells pressing from letting go, and the wheel
# from motion, as the older form that macOS's ncurses reads does not. With them, the
# screen selects the text a drag goes over itself, and copies it as the button is let
# go, as a terminal would.
MOUSE_ON, MOUSE_OFF = '\x1b[?1002h\x1b[?1006h', '\x1b[?1006l\x1b[?1002l'
SGR = re.compile(r'\[<(\d+);(\d+);(\d+)([Mm])')
# What ncurses reports of the mouse, where it reads SGR's form itself.
DECODED = curses.ALL_MOUSE_EVENTS | curses.REPORT_MOUSE_POSITION
# Two clicks this many seconds apart, on the same row, are a double click.
DOUBLE = 0.4


@dataclass
class Pointer:
    """A report of the mouse's: its button (0 the left), where it is, whether it was
    pressed or let go, whether it moved with the button held, and the wheel: -1 up,
    1 down, 0 not."""
    button: int
    y: int
    x: int
    pressed: bool
    motion: bool = False
    wheel: int = 0


# The keys a terminal sends as escape sequences, by the sequence's last letter or, for
# those that end in ~, its number: as ncurses reads them only where the terminal's
# description says that form, and the cursor keys come in two (ESC [ A, as most
# terminals send them, and ESC O A, in the mode curses asks for, which some do not
# keep to). Shifted, as Claude Code and a terminal select with them.
FINAL = {'A': curses.KEY_UP, 'B': curses.KEY_DOWN, 'C': curses.KEY_RIGHT,
         'D': curses.KEY_LEFT, 'H': curses.KEY_HOME, 'F': curses.KEY_END, 'Z': curses.KEY_BTAB}
TILDE = {'1': curses.KEY_HOME, '7': curses.KEY_HOME, '4': curses.KEY_END, '8': curses.KEY_END,
         '5': curses.KEY_PPAGE, '6': curses.KEY_NPAGE, '3': curses.KEY_DC, '2': curses.KEY_IC}
SHIFT_FINAL = {'A': curses.KEY_SR, 'B': curses.KEY_SF, 'C': curses.KEY_SRIGHT,
               'D': curses.KEY_SLEFT, 'H': curses.KEY_SHOME, 'F': curses.KEY_SEND}
KEY_SEQUENCE = re.compile(r'(?:\[(\d*)(?:;(\d+))?|O)([A-Za-z~])')


def escaped(text):
    """The key code of a key the terminal sent as an escape sequence, text being what
    came after the escape: [A or OA for the up arrow, [5~ for page up, [1;2A for the
    up arrow with shift; None for anything else."""
    found = KEY_SEQUENCE.fullmatch(text)
    if not found:
        return None
    number, modifier, final = found.groups()
    # The modifier is 1 and what is held: 1 shift, 2 alt, 4 control.
    shift = bool(modifier) and int(modifier) - 1 == 1
    if final == '~':
        return TILDE.get(number) if not modifier or shift else None
    if number and number != '1':
        return None
    if modifier and not shift:
        # Alt or control with an arrow: the arrow, as nothing here tells them apart.
        return FINAL.get(final)
    return (SHIFT_FINAL if shift else FINAL).get(final)


def sgr(text):
    """The Pointer of a report in SGR's form, after its escape: [<b;x;yM; or None."""
    found = SGR.fullmatch(text)
    if not found:
        return None
    b, x, y = (int(v) for v in found.groups()[:3])
    return Pointer(b & 3, y - 1, x - 1, found.group(4) == 'M', bool(b & 32),
                   (1 if b & 1 else -1) if b & 64 else 0)


def decoded():
    """The Pointer of what ncurses read of the mouse itself, or None."""
    try:
        _, x, y, _, state = curses.getmouse()
    except curses.error:
        return None
    let_go = curses.BUTTON1_RELEASED | curses.BUTTON1_CLICKED
    for bit, pointer in ((curses.BUTTON4_PRESSED, Pointer(0, y, x, True, wheel=-1)),
                         (getattr(curses, 'BUTTON5_PRESSED', 0), Pointer(0, y, x, True, wheel=1)),
                         (curses.BUTTON1_PRESSED, Pointer(0, y, x, True)),
                         (let_go, Pointer(0, y, x, False)),
                         (curses.REPORT_MOUSE_POSITION, Pointer(0, y, x, True, motion=True))):
        if state & bit:
            return pointer
    return None


def terminal(text):
    """Say text to the terminal itself, past curses: an escape sequence."""
    with contextlib.suppress(OSError):
        with open('/dev/tty', 'w') as tty:
            tty.write(text)


# Where what is copied is written too, for a terminal that does not take OSC 52.
COPIED = os.path.join('~', '.cache', 'qa_triage', 'copied.txt')


def link_of(m):
    """The URL of a LINK match."""
    if m.group('url'):
        return m.group('url')
    if m.group('issue'):
        return f'{places.issues()}{m.group("issue")}'
    return places.pull_url(m.group('pr'))


def rendition(attr):
    """The escape that draws text as curses draws it with attr, underlined: a link."""
    codes = ['0', '4']
    for flag, code in ((curses.A_BOLD, '1'), (curses.A_DIM, '2'), (curses.A_REVERSE, '7')):
        if attr & flag:
            codes.append(code)
    try:
        pair = curses.pair_number(attr & curses.A_COLOR)
        fg, bg = curses.pair_content(pair) if pair else (-1, -1)
    except (curses.error, ValueError):
        fg = bg = -1
    for colour, base in ((fg, 30), (bg, 40)):
        if colour >= 0:
            codes.append(str(base + colour) if colour < 8 else f'{base + 8};5;{colour}')
    return f'\x1b[{";".join(codes)}m'


def hyperlinks(links, oy=0, ox=0):
    """What draws links, [(row, column, text, url, attr)], over the screen as curses
    left it: each text again, at its place, as it was drawn but underlined, between
    OSC 8's escapes, which make it a hyperlink; the cursor and the attributes saved
    first and put back after (DECSC, DECRC), so that curses goes on as it was. A
    terminal that has no hyperlinks ignores the escapes."""
    if not links:
        return b''
    out = ['\x1b7']
    for y, x, text, url, attr in links:
        out.append(f'\x1b[{oy + y + 1};{ox + x + 1}H{rendition(attr)}\x1b]8;;{url}\x1b\\{text}'
                   '\x1b]8;;\x1b\\')
    out.append('\x1b[0m\x1b8')
    return ''.join(out).encode()


def link_click(mouse, env=None, platform=None):
    """What opens a link in the terminal qa_triage runs in, for the end of the keys'
    line: '(Cmd-click to open links)', or '' in a terminal that has no links. The
    terminal is told by what it sets in the environment: iTerm2's LC_TERMINAL, which
    ssh and tmux pass on, TERM_PROGRAM, and the variables kitty, VTE (GNOME Terminal
    and others), Konsole and Windows Terminal set. While qa_triage has the mouse
    (mouse), WezTerm, kitty and Ghostty open a link only with shift held, which keeps
    the click from qa_triage; iTerm2's cmd-click opens the link and is a click here
    too. A terminal not told apart gets both ways."""
    env = os.environ if env is None else env
    program, term = env.get('TERM_PROGRAM', ''), env.get('TERM', '')
    command = 'Cmd' if (platform or sys.platform) == 'darwin' else 'Ctrl'
    shift = 'Shift-' if mouse else ''
    if env.get('LC_TERMINAL') == 'iTerm2' or program == 'iTerm.app':
        how = 'Cmd-click'
    elif program == 'Apple_Terminal' or term == 'linux':
        return ''
    elif program == 'WezTerm' or env.get('KITTY_WINDOW_ID') or term == 'xterm-kitty':
        how = f'{shift}click'
    elif program == 'ghostty':
        how = f'{shift}{command}-click'
    elif program == 'vscode':
        how = f'{command}-click'
    elif env.get('VTE_VERSION') or env.get('KONSOLE_VERSION') or env.get('WT_SESSION'):
        how = 'Ctrl-click'
    else:
        how = 'Cmd-click or Ctrl-click'
    return f'({how[0].upper()}{how[1:]} to open links)'


def copy(text):
    """Put text on the clipboard: with the system's command for it, or else by
    asking the terminal to (OSC 52, which iTerm2 and others take); how, or None.
    It is written to COPIED too, which a terminal that takes no OSC 52 needs."""
    kept = None
    try:
        kept = os.path.expanduser(COPIED)
        os.makedirs(os.path.dirname(kept), exist_ok=True)
        with open(kept, 'w') as f:
            f.write(text)
    except OSError:
        kept = None
    for argv in (['pbcopy'], ['wl-copy'], ['xclip', '-selection', 'clipboard'],
                 ['xsel', '--clipboard', '--input']):
        if shutil.which(argv[0]):
            try:
                subprocess.run(argv, input=text.encode(), check=True, timeout=10)
                return argv[0]
            except (OSError, subprocess.SubprocessError):
                continue
    try:
        with open('/dev/tty', 'w') as tty:
            tty.write('\x1b]52;c;' + base64.b64encode(text.encode()).decode() + '\x07')
        return 'the terminal, if it takes OSC 52' + (f'; it is in {COPIED} too' if kept else '')
    except OSError:
        return None


class Model:
    """What the screen shows, without curses: the rows of the list, the details of
    a group, and the output of a command."""

    def __init__(self, review):
        self.review = review
        self.selected = 0
        self.details = {}
        # How the list is ordered: one of ORDERS.
        self.order = 'groups'
        # The groups shown with a row for each of their jobs (+), by their first job's
        # id, which stays the group's as the triage adds others.
        self.expanded = set()

    def groups(self):
        return report.groups(self.review.results)

    def numbered(self):
        """[(number, (section, rs))] of the groups, in the list's order, each numbered as
        the review numbers it for the whole review (Review.numbered)."""
        numbered = getattr(self.review, 'numbered', None)
        return numbered() if numbered else list(enumerate(self.groups(), 1))

    def by_number(self):
        """{number: rs} of the groups, in the list's order."""
        return {number: rs for number, (_, rs) in self.numbered()}

    def group(self, number):
        """The results of group number; [] if no group has it."""
        return self.by_number().get(number, []) if number else []

    def rows(self):
        """[(group number or None for a heading, text)] for the list."""
        return [(number, text) for number, text, _ in self.entries()]

    def entries(self):
        """[(group number or None for a heading, text, key or None for a heading)] for
        the list, in the order chosen: a row a group, its key its number; or a row a job,
        its key its id, its number the group it is in."""
        if self.order != 'groups':
            return self.job_entries()
        titles, rows, last = dict(report.SECTIONS), [], None
        for number, (section, rs) in self.numbered():
            if section != last:
                rows.append((None, titles[section], None))
                last = section
            mark, text = ' ', report.row(section, rs)
            rows.append((number, f'{number:>3}{mark}{self.box(rs)} {text}', number))
            if rs[0].job.id in self.expanded:
                # A row for each job, with its own tick, under the group's.
                rows += [(number, f'      {self.box([r])} {r.job.id:>8}  '
                                  f'{r.job.status:<5} {short_test(r.job.description)}', r.job.id)
                         for r in rs]
        return rows

    def box(self, rs):
        """The tick box of jobs rs: [✓] once the person agreed with every one's result,
        [-] with some, [ ] with none."""
        agreed = getattr(self.review, 'agreed', None)
        if not agreed:
            return '[ ]'
        some = sum(1 for r in rs if agreed([r]))
        return '[✓]' if some == len(rs) else '[-]' if some else '[ ]'

    def job_entries(self):
        """entries for a row a job, in the order chosen: by job number, or by the test
        each ran (its description), then number."""
        groups = self.by_number()
        found = [(number, r) for number, rs in groups.items() for r in rs]

        def number_of(r):
            return (0, int(r.job.id), '') if r.job.id.isdigit() else (1, 0, r.job.id)
        if self.order == 'tests':
            found.sort(key=lambda f: (short_test(f[1].job.description), number_of(f[1])))
        else:
            found.sort(key=lambda f: number_of(f[1]))
        rows = [(None, dict(ORDERS)[self.order][0].upper() + dict(ORDERS)[self.order][1:] +
                 ': job, its group and what it is', None)]
        for number, r in found:
            mark = ' '
            what = (f'{r.problem.label:>9}  {r.problem.title}' if r.problem else
                    f'{r.verdict:>9}  {report.what(r)}')
            if r.blamed:
                what = f'{r.blamed[0][0]:>9}  Regression: {r.blamed[0][2]}'
            elif report.disagrees(r):
                what = (f'{r.problem.label if r.problem else r.verdict:>9}  Judge disagrees: it '
                        f'says {report.judge_says(r)}. ' +
                        (r.problem.title if r.problem else report.what(r)))
            if self.order == 'tests':
                what = f'{short_test(r.job.description):<44.44} {what}'
            rows.append((number, f'{r.job.id:>8} {number:>3}{mark}'
                                 f'{self.box(groups[number])} {what}', r.job.id))
        return rows

    def command(self, line, out=None):
        """Do a review command; its output, as lines. out, if given, gets the output
        as the command goes, for the screen to show while it works."""
        out, err = out or io.StringIO(), io.StringIO()
        self.review.stdout = out
        with contextlib.redirect_stderr(err):
            self.review.onecmd(line)
        if not line.startswith(('show', 'grep', 'open', 'files', 'comment', 'cost')):
            self.details.clear()
        return (out.getvalue() + err.getvalue()).rstrip('\n').split('\n')

    def call(self, do, *args):
        """do(*args), a method of the review: what it said, as lines, and the error it
        raised, if it did, as an error: line."""
        out = io.StringIO()
        self.review.stdout = out
        try:
            do(*args)
        except (ValueError, OSError) as e:
            print(f'error: {e}', file=out)
        self.details.clear()
        return out.getvalue().rstrip('\n').split('\n')

    def detail(self, key):
        """What show says of a row's key: a group's number, or a job's id."""
        if key not in self.details:
            self.details[key] = self.command(f'show {"job:" if isinstance(key, str) else ""}'
                                             f'{key}')
        return self.details[key]

    def status(self):
        return self.review.spent()


# The orders the list can be in (s): what each is, as the box and the list's heading
# say it.
ORDERS = (('groups', 'by problem (one row for each group of jobs that failed the same way)'),
          ('jobs', 'by job number'),
          ('tests', 'by the test each job ran'))


# The verdicts that say a job is a known problem's.
KNOWN = ('duplicate', 'probable-duplicate', 'seen-after-fix')


def run_through_interrupts(argv, **kw):
    """Run argv on this terminal until it ends. Ctrl-C there is the program's own, as
    the terminal sends it to both: the review waits on for it, rather than end."""
    p = subprocess.Popen(argv, **kw)
    while True:
        try:
            return p.wait()
        except KeyboardInterrupt:
            continue


def row_colour(r):
    """The colour of the list's row of a group whose first result is r: red where an
    analysis found a PR under test caused it, a regression; green where the tool
    takes it for a known problem's; yellow for everything else: where it is not
    sure, the judge disagrees, or it is new."""
    if r.blamed:
        return 'regression'
    if report.disagrees(r):
        return 'unsure'
    return 'sure' if r.sure and r.verdict in KNOWN else 'unsure'


def short_test(description):
    """A job's description, short enough for a row: its suite and the facets that
    tell its test, such as rados/thrash-erasure-code-isa/... workloads/ec-rados-plugin."""
    text = str(description or '')
    suite, _, rest = text.partition('/{')
    facets = re.findall(r'(?:thrashers|workloads|tasks|all)/\{?([\w.=-]+)', rest)
    return suite + (' ' + ' '.join(dict.fromkeys(facets)) if facets else '')


# A line saying how far checks have got, which the next of the same checks says again,
# further on: "  checks: 315 of 849 jobs settled before triaged with the change; ...".
PROGRESS = re.compile(r'^\s*checks: \d+ of \d+ ([^;]*)')


def collapsed(lines):
    """lines, with each run of lines saying how far the same checks have got cut to
    its last, which says how far they are now."""
    out = []
    for line in lines:
        now = PROGRESS.match(line)
        last = PROGRESS.match(out[-1]) if now and out else None
        if last and last.group(1) == now.group(1):
            out[-1] = line
        else:
            out.append(line)
    return out


def wrap(lines, width):
    """lines, each one cut into lines of at most width, keeping its indent."""
    out = []
    for line in lines:
        indent = len(line) - len(line.lstrip())
        out += textwrap.wrap(line.strip(), width, initial_indent=' ' * indent,
                             subsequent_indent=' ' * (indent + 2),
                             break_on_hyphens=False) or ['']
    return out


def _changes(n):
    return f'{n} change{"" if n == 1 else "s"}'


def spread(parts, name):
    """Where the jobs of parts, [(a run's review, a group's number, its results)], are,
    in words: how many, and of which runs, each by name(run)."""
    by_run = {}
    for review, _, rs in parts:
        by_run.setdefault(review.session.run, []).extend(r.job.id for r in rs)
    jobs = sum(len(ids) for ids in by_run.values())
    return (f'{jobs} job{"" if jobs == 1 else "s"} of {len(by_run)} '
            f'run{"" if len(by_run) == 1 else "s"}: ' +
            '; '.join(f'{name(run)} ({", ".join(ids)})' for run, ids in by_run.items()))


def not_kept_by_job(output):
    """[(job, lines)] of what approve said of each change it did not keep: why, with
    the checks that fail, or what clashes, under it."""
    found, under = [], False
    for line in output:
        if f': {approve.NOT_KEPT}, ' in line:
            found.append((line.split(f': {approve.NOT_KEPT}, ')[0], [line]))
            under = True
        elif under and line.startswith('    '):
            found[-1][1].append(line)
        else:
            under = False
    return found


def not_kept(output):
    """The lines of what approve said that tell why the changes it did not keep were
    not: each change's line, and the failing checks under it."""
    return [line for n, (_, lines) in enumerate(not_kept_by_job(output))
            for line in ([''] if n else []) + lines]


def parse_draft(text, subject):
    """(subject, text) of a draft as the person edited it: with subject, its first
    line is "Subject: ..." and the rest is the text."""
    if not subject:
        return None, text.strip('\n')
    first, _, rest = text.lstrip('\n').partition('\n')
    return first.split(':', 1)[1].strip() if first.startswith('Subject:') else first.strip(), \
        rest.strip('\n')


class Screen:
    # What Clean up and exit chose, for what runs the screen to hand back ('keep' or
    # 'all'), and the watch this is a run of, if it is one.
    leaving = watching = None

    def __init__(self, stdscr, model):
        self.stdscr, self.model = stdscr, model
        self.top = 0
        # A line for the bottom of the screen, until the next key.
        self.flash = None
        # The lower pane: whether the keys scroll it, how far it is scrolled, and
        # for which group's details.
        self.focus, self.pane_top, self.pane_for, self.pane_room = 'list', 0, None, 1
        # The judge, working in the background, if it is; and the spinner's turn.
        self.bg, self.tick = None, 0
        # How many results the list showed, and the job of the group chosen then: the
        # choice stays with it as the triage adds groups.
        self.seen, self.held = 0, None
        # Where the list's rows and the lower pane are, for the mouse.
        self.rows_at, self.pane_at = {}, (0, 0)
        # The mouse: its last report; where a drag began and has got to; the text
        # it selected, (anchor, extent), kept highlighted until a click or a key
        # leaves it; the last click, (time, row), for a double click; and what the
        # screen shows, by row, for the text a drag selects.
        self.event, self.anchor, self.extent, self.kept, self.clicked, self.shadow = \
            None, None, None, None, None, {}
        # The columns, (left, right), of the panes side by side, as a screen drawing
        # them says (the walkthrough's), that a selection keeps to; and the pane's a
        # selection began in.
        self.columns, self.box = [], None
        # The links drawn: [(row, column, text, url, attr)], made hyperlinks as the
        # screen is shown (hyperlinks), unless the links setting is off or the
        # terminal is the Linux console, which would show the escapes.
        self.links = []
        # The changes that wait for approval that the person was asked about: each is
        # asked about once, as the review opens or as its lesson is done.
        self.offered = set()
        # The tracker pane (T), on the right, if shown, as the person left it: how far it
        # is scrolled, and for which row; and what reads its issues.
        self.side_on = bool(layout(self.cache()).get('tracker'))
        self.side_top, self.side_for, self.tracker_reader = 0, None, None
        # What to do in the background once what is done there now is done, in turn:
        # [{title, line, kind, load, job}], job the first job of the group it is for,
        # if one.
        self.queued = []
        curses.curs_set(0)
        settings = getattr(getattr(model, 'review', None), 'args', None)
        self.settings = getattr(settings, 'settings', None) or {}
        # On, by the mouse setting: the wheel scrolls, a click chooses and a drag
        # selects and copies; m turns it off, for the terminal's own selection.
        self.mouse_on = False
        if model is not None:
            self.set_mouse(bool(self.settings.get('mouse', True)))
        self.linking = bool(self.settings.get('links', True)) and \
            os.environ.get('TERM') != 'linux'
        # The keys that the keys setting changed: what each key pressed stands for, and
        # what the screen calls each key that has another now.
        self.keymap, self.key_names = keymap(self.settings.get('keys'))

        self.colours = {}
        if curses.has_colors():
            curses.start_color()
            curses.use_default_colors()
            for n, (name, fg, bg) in enumerate((('head', curses.COLOR_WHITE, curses.COLOR_BLUE),
                                                ('section', curses.COLOR_CYAN, -1),
                                                ('sure', curses.COLOR_GREEN, -1),
                                                ('unsure', curses.COLOR_YELLOW, -1),
                                                ('foot', curses.COLOR_BLACK, curses.COLOR_CYAN),
                                                ('cost', curses.COLOR_MAGENTA, -1),
                                                ('ai', curses.COLOR_BLACK, curses.COLOR_YELLOW),
                                                # The top line's warning that AI can
                                                # make mistakes.
                                                ('warning', curses.COLOR_WHITE, curses.COLOR_RED),
                                                # A regression, a PR under test's: red,
                                                # as the run fails for it.
                                                ('regression', curses.COLOR_RED, -1),
                                                # The walkthrough's viewer: the line a step
                                                # points at, and what a regex finds.
                                                ('target', curses.COLOR_BLACK, curses.COLOR_YELLOW),
                                                ('found', curses.COLOR_BLACK, curses.COLOR_CYAN)),
                                               1):
                curses.init_pair(n, fg, bg)
                self.colours[name] = curses.color_pair(n)

    def colour(self, name):
        return self.colours.get(name, curses.A_NORMAL)

    def put(self, y, x, text, attr=curses.A_NORMAL, room=None):
        """text at row y, column x: as much of it as fits on the screen, or in room
        columns."""
        height, width = self.stdscr.getmaxyx()
        if 0 <= y < height and x < width:
            room = min(width - x - (y == height - 1), width if room is None else max(0, room))
            with contextlib.suppress(curses.error):
                self.stdscr.addnstr(y, x, text, room, attr)
            text = text[:room]
            row = self.shadow.get(y, '').ljust(x)
            self.shadow[y] = row[:x] + text + row[x + len(text):]
            # The links it covers go; those it draws come.
            self.links = [link for link in self.links if link[0] != y or
                          link[1] >= x + len(text) or link[1] + len(link[2]) <= x]
            if getattr(self, 'linking', False):
                self.links += [(y, x + m.start(), m.group(0), link_of(m), attr)
                               for m in LINK.finditer(text)]

    def clear(self):
        self.stdscr.erase()
        self.shadow, self.links, self.columns = {}, [], []

    def refresh(self):
        """Show what was drawn, with the text a drag is selecting, or selected, in
        reverse, in the pane it began in; and the links drawn, as hyperlinks."""
        span = (self.anchor, self.extent) if self.anchor and self.extent else self.kept
        rows = None
        if span:
            (y0, x0), (y1, x1) = sorted(span)
            left, right = getattr(self, 'box', None) or (0, self.stdscr.getmaxyx()[1])
            rows = (y0, y1)
            for y in range(y0, y1 + 1):
                start, end = (x0 if y == y0 else left), (x1 + 1 if y == y1 else right)
                with contextlib.suppress(curses.error):
                    self.stdscr.chgat(y, start, max(0, min(end, right) - start),
                                      curses.A_REVERSE)
        self.stdscr.refresh()
        if getattr(self, 'linking', False) and self.links:
            # Those on the rows selected stay as they are, in reverse.
            shown = [link for link in self.links
                     if not rows or not rows[0] <= link[0] <= rows[1]]
            oy, ox = self.stdscr.getbegyx()
            with contextlib.suppress(OSError, ValueError):
                os.write(sys.stdout.fileno(), hyperlinks(shown, oy, ox))

    # The mouse.

    def set_mouse(self, on):
        """Have the terminal report the mouse, or not, for its own selection."""
        self.mouse_on, self.anchor, self.extent, self.kept = on, None, None, None
        # Where ncurses reads SGR's form itself, it reads the reports; else the
        # screen does, from the keys.
        known = (curses.tigetstr('kmous') or b'').startswith(b'\x1b[<')
        curses.mousemask(DECODED if on and known else 0)
        if known:
            curses.mouseinterval(0)
        terminal(MOUSE_ON if on else MOUSE_OFF)

    def key(self, window=None):
        """The next key, as window.getch() gives it; curses.KEY_MOUSE for a report of
        the mouse's, which is then in self.event."""
        window = window or self.stdscr
        key = window.getch()
        if key == curses.KEY_MOUSE:
            self.event = self.relative(decoded())
            return key
        if key != 27:
            return key
        # Escape alone; a key ncurses did not know in the form the terminal sent it (see
        # escaped), which would come as escape, [ and a letter: the up arrow as escape and
        # A, approve; or the start of a report of the mouse's: ESC [ < b ; x ; y M.
        came = []
        window.timeout(30)
        try:
            while len(came) < 24:
                c = window.getch()
                if c == -1:
                    break
                came.append(c)
                if len(came) == 1:
                    if c not in (ord('['), ord('O')):
                        break
                elif came[0] == ord('O') or came[1] != ord('<') and 0x40 <= c <= 0x7e or \
                        came[1] == ord('<') and c in (ord('M'), ord('m')):
                    break
        finally:
            window.timeout(-1)
        text = ''.join(chr(c) for c in came if 0 <= c < 0x110000)
        self.event = self.relative(sgr(text)) if self.mouse_on else None
        if self.event:
            return curses.KEY_MOUSE
        if escaped(text):
            return escaped(text)
        for c in reversed(came):
            curses.ungetch(c)
        return 27

    def relative(self, event):
        """A report of the mouse's, in the rows and columns of the screen's window,
        which may be a part of the terminal, as a run's is beside watch's pane."""
        oy, ox = self.stdscr.getbegyx()
        return replace(event, y=event.y - oy, x=event.x - ox) if event and (oy or ox) else \
            event

    def resize(self):
        """Take the mouse's report if it drags the line under the list, which moves
        it: True if it did."""
        e = self.event
        if not e or e.wheel or e.button:
            return False
        if e.pressed and not e.motion and e.y == getattr(self, 'divider_at', None):
            self.event, self.dragging = None, True
            return True
        if not getattr(self, 'dragging', False):
            return False
        self.event, self.list_rows = None, max(LIST_ROWS, e.y - getattr(self, 'list_top', 2))
        if not e.pressed:
            self.dragging = False
            layout(self.cache(), list_rows=self.list_rows)
        return True

    def cache(self):
        """The cache directory, where the screen's layout is kept."""
        return getattr(getattr(getattr(self.model, 'review', None), 'args', None), 'cache', None)

    def selected(self, anchor, extent):
        """The text the screen shows from anchor to extent, (row, column) each, in the
        pane the selection began in."""
        (y0, x0), (y1, x1) = sorted([anchor, extent])
        left, right = getattr(self, 'box', None) or (0, None)
        lines = []
        for y in range(y0, y1 + 1):
            row = self.shadow.get(y, '')
            right_here = len(row) if right is None else min(right, len(row))
            lines.append(row[x0 if y == y0 else left:x1 + 1 if y == y1 else right_here]
                         .rstrip())
        return '\n'.join(lines)

    def live_view(self, live, width, room, top):
        """(the lines of what the agent is doing, live, that the pane from row top
        shows, room of them, True if they are held): its latest steps, as many as fit;
        while text is selected in it, the steps it showed, so that what is copied is
        what was selected, until the selection goes."""
        lines = wrap(collapsed(live), width)
        held = self.selecting_rows(top, top + room) and \
            getattr(self, 'live_shown', None) is not None
        end = min(self.live_shown, len(lines)) if held else len(lines)
        self.live_shown = end
        return lines[max(0, end - room):end], end < len(lines)

    def selecting_rows(self, top, bottom):
        """True if text is selected, or being selected, on a row from top to bottom."""
        anchor, extent, kept = (getattr(self, name, None) for name in ('anchor', 'extent', 'kept'))
        ends = ([anchor, extent] if anchor else []) + list(kept or ())
        return any(top <= end[0] < bottom for end in ends if end)

    def pane_of(self, x):
        """The columns, (left, right), of the pane side by side that column x is in, for
        a selection to keep to; None where the screen has no such panes."""
        return next(((left, right) for left, right in getattr(self, 'columns', [])
                     if left <= x < right), None)

    def select_at(self, y, x, count):
        """Select, and copy, what a double click (count 2) at row y, column x is on, a
        word, or a triple click's, the line, in the pane it is in; False if nothing."""
        row = self.shadow.get(y, '')
        left, right = getattr(self, 'box', None) or (0, len(row))
        if count >= 3:
            part = row[left:right]
            start, end = left + len(part) - len(part.lstrip()), left + len(part.rstrip())
        else:
            word = next((m for m in WORD.finditer(row, left, min(right, len(row)))
                         if m.start() <= x < m.end()), None)
            if not word:
                return False
            start, end = word.start(), word.end()
        if end <= start:
            return False
        self.kept = ((y, start), (y, end - 1))
        self.copy_kept()
        return True

    # The main screen.

    def footer(self, width, free=FREE_KEYS, costly=AI_KEYS):
        """The keys along the bottom, as lines of ([(text, attribute)], the rest's
        attribute), each key in bold, then what it does: the free ones, on as few
        lines as they fit in; then, on a line of their own, those that cost. At the
        right-hand end of the last of the free ones with room, or else of those that
        cost, what opens a link (link_click)."""
        def lay(hint, keys, plain):
            lines, line, used = [], [(hint, plain | curses.A_BOLD)], len(hint)
            for key, what in keys:
                size = len(key) + len(what) + 3
                if used + size + 1 > width - 1 and used > len(hint):
                    lines.append(line)
                    line, used = [(' ' * len(hint), plain)], len(hint)
                if used > len(hint):
                    line.append(('│', plain))
                    used += 1
                line += [(f' {key}', plain | curses.A_BOLD), (f' {what} ', plain)]
                used += size
            return [(pieces, plain) for pieces in lines + [line]]

        foot = self.colour('foot')
        keys = [(self.label(key), f'mouse {"on" if self.mouse_on else "off"}' if key == 'm'
                 else what) for key, what in free]
        lines = lay('', keys, foot)
        costs = lay(' Costs AI: ', [(self.label(key), what) for key, what in costly],
                    self.colours.get('ai', curses.A_REVERSE)) if costly else []
        opens = link_click(self.mouse_on) if getattr(self, 'linking', False) else ''
        for pieces, plain in (lines[::-1] + costs) if opens else []:
            used = sum(len(text) for text, _ in pieces)
            if used + len(opens) + 2 <= width - 1:
                pieces += [(' ' * (width - 1 - used - len(opens)), plain), (opens, plain)]
                break
        return lines + costs

    def label(self, key):
        """What the screen calls key, a key REVIEW_KEYS gives an action (or several, as
        '+ -'), as the keys setting changes it."""
        names = getattr(self, 'key_names', None) or {}
        return ' '.join(names.get(part, part) for part in key.split(' ')) if names else key

    def keyed(self, text):
        """text, with each key it says to press as the keys setting changes it."""
        names = getattr(self, 'key_names', None)
        if not names or not text:
            return text
        text = PRESS.sub(lambda m: f'{m[1]} {names.get(m[2], m[2])}', text)
        return text.replace('[A]', f'[{names["A"]}]') if 'A' in names else text

    def keys_said(self):
        """The lines that open the help: the keys that the keys setting changed."""
        names = getattr(self, 'key_names', None)
        if not names:
            return []
        actions = {key: action for action, key in config.REVIEW_KEYS.items()}
        changed = '; '.join(f'{actions[default]} is {key}' for default, key in names.items())
        return textwrap.wrap(f'Your keys setting changes these keys: {changed}. The help below '
                             'gives the keys as they are without it.', 80) + ['']

    def link_job(self, y, text, job, run, attr, room=None):
        """A job's row, text, drawn at y after its marker: its number is a link to the
        job's page on pulpito, as a terminal shows links, if it is in the room columns
        the row has."""
        at = re.search(rf'(?<![\w.]){re.escape(job)}(?![\w.])', text)
        if at and room is not None and 1 + at.end() > room:
            at = None
        if at and getattr(self, 'linking', False):
            self.links.append((y, 1 + at.start(), job, f'{places.pulpito()}/{run}/{job}/', attr))

    def headline(self, text, url=None):
        """The top line: text, and at its end, on red, that AI can make mistakes. With
        url, the text is a link to it, as the terminal shows links: no URL is shown."""
        width = self.stdscr.getmaxyx()[1]
        room = max(0, width - len(AI_WARNING))
        attr = self.colour('head') | curses.A_BOLD
        self.put(0, 0, text[:room].ljust(room), attr)
        self.put(0, room, AI_WARNING[:width], self.colour('warning') | curses.A_BOLD)
        shown = text[:room]
        words = shown.strip()
        if url and words and getattr(self, 'linking', False):
            self.links.append((0, shown.index(words), words, url, attr))

    def put_pieces(self, y, pieces, fill):
        """A line of (text, attribute) pieces, the rest of it in fill."""
        self.put(y, 0, ' ' * self.stdscr.getmaxyx()[1], fill)
        x = 0
        for text, attr in pieces:
            self.put(y, x, text, attr)
            x += len(text)

    def draw(self, busy=None, live=None):
        self.clear()
        height, width = self.stdscr.getmaxyx()
        review = self.model.review
        # The title is a link to the run's QA tracker issue, if it has one.
        qa = review.qa_tracker()
        self.headline(f' qa_triage review  {review.session.run} ',
                      f'{places.issues()}{qa}' if qa else None)
        tracker = [h for h in review.session.header if h.startswith('QA tracker')]
        results = review.results
        matched = sum(1 for r in results if r.sure)
        skipped = getattr(review.session, 'skipped', [])
        if getattr(review.session, 'triaged', True):
            counts = (f' {len(results) + len(skipped)} failed or dead jobs, {matched} matched, '
                      f'{len(results) - matched} unmatched' +
                      (f', {len(skipped)} not triaged (the triage was stopped)' if skipped
                       else '') + '.  ')
        else:
            counts = (f' {len(results)} of {len(review.session.jobs) or "the"} failed or dead '
                      f'jobs triaged so far, {matched} matched.  ')
        if getattr(review.session, 'triaged', True) and hasattr(review, 'unagreed'):
            total = len(self.model.groups())
            counts += f'You agreed with {total - len(review.unagreed())} of {total} groups.  '
        if self.watching and review.ignored():
            counts = ' Ignored in this review: press X to count it again.' + counts
        prs, number = review.under_test(), review.qa_tracker()
        self.put(1, 0, counts + (f'QA tracker {number}, ' if number else '') +
                 (f'{len(prs)} PR{"" if len(prs) == 1 else "s"} under test: p lists them'
                  if prs else tracker[0] if tracker else ''))
        foot = self.footer(width, self.free_keys())
        status = height - len(foot) - 1
        # The list and the lower pane on the left, and the tracker pane, if shown, on
        # the rest.
        side = self.side_shown(width)
        if not side and self.focus == 'side':
            self.focus = 'list'
        left = width - width * trackerpane.SHARE // 100 if side else width
        if len(results) != self.seen:
            # Groups the triage added may come before the one chosen: it stays chosen.
            self.seen = len(results)
            self.model.details.clear()
            if self.held:
                self.select(self.held, row=getattr(self, 'held_row', False))
        rows, groups = self.model.entries(), self.model.by_number()
        keys = [(k, n) for n, _, k in rows if k is not None]
        self.model.selected = min(self.model.selected, len(keys) - 1) if keys else 0
        key, chosen = keys[self.model.selected] if keys else (None, None)
        self.held = key if isinstance(key, str) else \
            groups[chosen][0].job.id if chosen in groups else None
        self.held_row = isinstance(key, str)
        list_rows = getattr(self, 'list_rows', None) or layout(self.cache()).get('list_rows')
        list_height = max(LIST_ROWS, min(list_rows or (status - 3) // 2, status - 6))
        at = next((i for i, (_, _, k) in enumerate(rows) if k == key), 0)
        if at < self.top:
            self.top = at
        elif at >= self.top + list_height:
            self.top = at - list_height + 1
        self.top = max(0, min(self.top, len(rows) - list_height))
        self.rows_at = {}
        working, waiting = self.busy(), self.waiting_for_ai() | self.queued_groups()
        alone = self.working_alone()
        for i, (number, text, row) in enumerate(rows[self.top:self.top + list_height]):
            y = 2 + i
            self.rows_at[y] = row
            # Each group an agent works on turns, and each that waits for one is marked
            # so, where the chosen one is marked.
            marker = WAITING if number and number in waiting else \
                SPINNER[self.tick % 4] if self.turns(number, row, working, alone) else \
                '>' if row is not None and row == key else ' '
            if number is None:
                heading = {dict(report.SECTIONS)['regression']: 'regression',
                           dict(report.SECTIONS)['suspected']: 'unsure',
                           dict(report.SECTIONS)['disagreed']: 'unsure'}.get(text, 'section')
                self.put(y, 1, text, self.colour(heading) | curses.A_BOLD, room=left - 1)
                continue
            if number not in groups:
                # Changed on another thread since the list was made: drawn again soon.
                continue
            first = groups[number][0]
            if row == key and self.focus != 'list':
                # The keys are a pane's: the list keeps only its marker.
                attr = self.colour(row_colour(first)) | curses.A_BOLD
                self.put(y, 0, f'{marker}{text}', attr, room=left)
            elif row == key:
                attr = curses.A_REVERSE
                self.put(y, 0, f'{marker}{text}'.ljust(left), attr, room=left)
            else:
                attr = self.colour(row_colour(first))
                self.put(y, 0, f'{marker}{text}', attr, room=left)
            if isinstance(row, str):
                self.link_job(y, text, row, review.session.run, attr, room=left)
        y = self.divider_at = 2 + list_height
        room = max(1, status - y - 1)
        self.pane_at, self.pane_room = (y + 1, y + 1 + room), room
        self.put(y, 0, '─' * left, self.colour('section'))
        title = ' What the agent is doing '
        if live is None:
            live = self.at_work(chosen)
            if live is not None:
                written = self.written(chosen)
                title = self.working_on(chosen, bool(written))
                live = written or live
                if not any(line.strip() for line in live):
                    live = ['Nothing yet. It reads the job\'s logs first, which can take a '
                            'while for big ones.']
        if live is None and chosen is None and self.bg:
            # Nothing to choose yet: what the triage is doing.
            live = self.bg['out'].getvalue().rstrip('\n').split('\n')
            title = f' {self.bg["title"]}: what it is doing '
        if live is not None:
            shown, held = self.live_view(live, left - 2, room, y + 1)
            self.put(y, 2, title + ('(paused while text is selected; press any key to '
                                    'resume) ' if held else ''),
                     self.colour('section') | curses.A_BOLD, room=left - 2)
            for i, line in enumerate(shown):
                self.put(y + 1 + i, 1, line, room=left - 1)
        elif chosen:
            detail = self.model.detail(key)
            if self.pane_for != (key, id(detail)):
                self.pane_for, self.pane_top = (key, id(detail)), 0
            # Above it, what of its own waits for the background, if anything does.
            waits = self.waits(chosen)
            lines = wrap(([waits, ''] if waits else []) + list(detail), left - 2)
            self.pane_top = max(0, min(self.pane_top, len(lines) - room))
            for i, line in enumerate(lines[self.pane_top:self.pane_top + room]):
                self.put(y + 1 + i, 1, line, room=left - 1)
            where = (f' lines {self.pane_top + 1}-{min(self.pane_top + room, len(lines))} '
                     f'of {len(lines)}: ')
            if self.focus == 'pane':
                # The keys are this pane's: its top line is the one highlighted.
                self.put(y, 0, f'>{where}the keys and the wheel scroll it; press tab to go '
                               f'{"on" if side else "back to the list"} '.ljust(left),
                         curses.A_REVERSE | curses.A_BOLD, room=left)
            elif len(lines) > room:
                self.put(y, 2, where + 'tab or the wheel scrolls it ',
                         self.colour('section') | curses.A_BOLD, room=left - 2)
        self.side_at = None
        if side:
            rs = groups.get(chosen, []) if chosen else []
            if isinstance(key, str):
                rs = [r for r in rs if r.job.id == key] or rs
            self.draw_side(key, rs, left, width, status)
        analyst, judge = review.analyst, review.judge
        # An agent that can answer nothing until it is set up again says so here.
        broken = ' (CANNOT ANSWER: see its error)'
        agents = (f' Analyst: {readable(analyst.name) if analyst else "none"}'
                  f'{broken if analyst and type(analyst).__name__ in UNUSABLE else ""}   Judge: '
                  f'{readable(judge.name) if judge else "none"}'
                  f'{broken if judge and type(judge).__name__ in UNUSABLE else ""}')
        cost = f' {self.model.status()} '
        self.tick += 1
        if self.bg and self.bg['kind'] == 'triage':
            done, total = self.progress()
            seconds = int(time.time() - self.bg['started'])
            slow = https_base(getattr(getattr(review, 'args', None), 'archive', None))
            agents = (f' {SPINNER[self.tick % 4]} ' +
                      (f'Triaging, with the tree and the records, no AI: {done} of {total} jobs'
                       if total else 'Finding the run\'s failed jobs') +
                      f', {seconds // 60}:{seconds % 60:02}; ' +
                      ('logs are downloaded over https, which is slow'
                       if slow and total else 'jobs appear in the list as they are decided') +
                      ('; x stops it' if total else ''))
        elif self.bg:
            done, total = self.progress()
            seconds = int(time.time() - self.bg['started'])
            waiting = len(self.waiting_for_ai())
            agents = (f' {SPINNER[self.tick % 4]} {self.bg["title"]}' +
                      (f': {done} of {total}' if total else '') +
                      (f', {waiting} waiting ({WAITING}) for the AI' if waiting else '') +
                      f', {seconds // 60}:{seconds % 60:02}, ' +
                      ('stopping: it stops at its next step' if self.bg.get('stopping') else
                       'in the background; x stops it'))
        if self.bg and self.queued:
            # And what waits for it.
            then = self.queued[0]['title']
            agents += (f'; then ({WAITING}) {then[0].lower()}{then[1:]}' +
                       (f', and {len(self.queued) - 1} more' if len(self.queued) > 1 else ''))
        pending = self.pending_status()
        if not (self.bg or pending) and len(agents) + len(CHOOSE_AI) + len(cost) < width:
            agents += CHOOSE_AI
        # Said while an agent works too: A asks about them at any time.
        agents += pending
        said = busy or self.flash
        if said:
            # What is being done, or was just done, over the status: the keys stay.
            agents = f' {said}'
        agents = self.keyed(agents)
        self.put(status, 0, agents, curses.A_BOLD if self.bg or said else curses.A_NORMAL)
        # The cost after them, on the same line if it fits.
        self.put(status, max(len(agents) + 1, width - len(cost) - 1), cost, self.colour('cost'))
        for i, (pieces, fill) in enumerate(foot):
            self.put_pieces(status + 1 + i, pieces, fill)
        self.refresh()

    # The tracker pane.

    def side_shown(self, width):
        """True if the tracker pane is shown, on a screen width wide."""
        return bool(getattr(self, 'side_on', False)) and width >= trackerpane.WIDTH

    def reader(self):
        """What reads the tracker pane's issues and PRs, made as it is first shown."""
        if getattr(self, 'tracker_reader', None) is None:
            settings = getattr(self, 'settings', None) or {}
            self.tracker_reader = trackerpane.Reader(
                self.cache(), web.Tracker(key=tracker_key(settings.get('tracker_key'))),
                web.GitHub(token=github_token(settings.get('github_key'))))
        return self.tracker_reader

    def side_reading(self):
        """True while the tracker pane waits for what it shows."""
        reader = getattr(self, 'tracker_reader', None)
        return bool(reader and reader.reading())

    def draw_side(self, key, rs, left, width, status):
        """The tracker pane: what it shows for rs, the results of the row chosen (key),
        right of column left, down to the status line."""
        for y in range(2, status):
            self.put(y, left, '│', self.colour('section'))
        x, room = left + 2, width - left - 3
        shown = trackerpane.shown_for(rs)
        if shown:
            kind, number, why = shown[0]
            title = f'{trackerpane.name(kind, number)}: {why}'
            lines = list(self.reader().lines(kind, number))
            if shown[1:]:
                lines = ['Also: ' + '; '.join(f'{trackerpane.name(k, n)} ({w})'
                                              for k, n, w in shown[1:]), ''] + lines
        else:
            title = 'The tracker'
            lines = ['Nothing chosen.'] if not rs else \
                ['The group is placed in no tracker issue or PR, and no record nearly fits it.']
        if getattr(self, 'side_for', None) != key:
            # A row chosen anew shows its issue from the top.
            self.side_for, self.side_top = key, 0
        lines = self.side_lines = coloured(lines, room)
        rows = self.side_rows = max(1, status - 3)
        self.side_top = max(0, min(getattr(self, 'side_top', 0), len(lines) - rows))
        if self.focus == 'side':
            self.put(2, left + 1, f'> {title}: lines {self.side_top + 1}-'
                                  f'{min(self.side_top + rows, len(lines))} of {len(lines)}; the '
                                  'keys and the wheel scroll it; tab goes back to the list '
                     .ljust(width - left - 1), curses.A_REVERSE | curses.A_BOLD,
                     room=width - left - 1)
        else:
            self.put(2, x, f' {title} ' + (f'({len(lines)} lines; tab scrolls it) '
                                          if len(lines) > rows else ''),
                     self.colour('section') | curses.A_BOLD, room=room)
        for i, (text, colour, _) in enumerate(lines[self.side_top:self.side_top + rows]):
            self.put(3 + i, x, text, self.colour(colour), room=room)
        # A drag selects in one pane or the other; the mouse scrolls this one.
        self.columns = [(0, left), (left + 1, width)]
        self.side_at = (left, 2, status)

    def scroll_side(self, by):
        self.side_top = max(0, getattr(self, 'side_top', 0) + by)

    def mouse(self, select=True):
        """What the mouse did, from its report: ('up' or 'down' for the wheel,
        'click', 'double' or 'triple' as the button is let go, 'drag' while it selects
        text, 'copied' when the drag ends, or None; the row it was on). A drag selects
        the text it goes over, in the pane it began in, which is copied as the button
        is let go, as the terminal would; with select, a double click selects the word
        it is on, and a triple click the line, and copies it."""
        e, self.event = self.event, None
        if not e:
            return None, -1
        if e.wheel:
            return ('up' if e.wheel < 0 else 'down'), e.y
        if e.button:
            return None, e.y
        if e.motion:
            if not self.anchor:
                return None, e.y
            box = getattr(self, 'box', None)
            self.extent = (e.y, max(box[0], min(box[1] - 1, e.x)) if box else e.x)
            return 'drag', e.y
        if e.pressed:
            # A click anywhere leaves what was selected; a drag from here keeps to the
            # pane it is in.
            self.anchor, self.extent, self.kept = (e.y, e.x), None, None
            self.box = self.pane_of(e.x)
            return None, e.y
        anchor, extent, self.anchor, self.extent = self.anchor, self.extent, None, None
        if anchor and extent and extent != anchor:
            self.kept = (anchor, extent)
            self.copy_kept()
            return 'copied', e.y
        # A second click soon after, on the same row, selects the word it is on, and a
        # third the line, as a terminal's do; each is still a click where it is.
        now = time.time()
        again = bool(self.clicked) and now - self.clicked[0] < DOUBLE and \
            self.clicked[1] == e.y
        count = min(3, self.clicked[2] + 1) if again else 1
        self.clicked = (now, e.y, count)
        if count > 1 and select:
            self.select_at(e.y, e.x, count)
        return ('click', 'double', 'triple')[count - 1], e.y

    def copy_kept(self):
        """Copy the text selected, saying so."""
        text = self.selected(*self.kept)
        how = copy(text) if text.strip() else None
        self.flash = (f'Copied {len(text)} characters with {how}.' if how else
                      'Nothing was copied.' if not text.strip() else
                      f'Could not copy to the clipboard. The text is in {COPIED}.')

    def selecting(self, key):
        """Take a key for the text selected: shift and an arrow move its far end, as
        in a terminal or Claude Code, and copy it again; True if the key did that.
        Any other key but the mouse's leaves it."""
        if key in SHIFTED and self.kept:
            height, width = self.stdscr.getmaxyx()
            anchor, (y, x) = self.kept
            left, right = getattr(self, 'box', None) or (0, width)
            if key == curses.KEY_SLEFT:
                y, x = (y, x - 1) if x > left else (y - 1, right - 1)
            elif key == curses.KEY_SRIGHT:
                y, x = (y, x + 1) if x < right - 1 else (y + 1, left)
            else:
                y += -1 if key == curses.KEY_SR else 1
            self.kept = (anchor, (max(0, min(height - 1, y)), x))
            self.copy_kept()
            return True
        if key not in (-1, curses.KEY_MOUSE, curses.KEY_RESIZE):
            self.kept = None
        return False

    def scroll_pane(self, by):
        self.pane_top = max(0, self.pane_top + by)

    def suspected_group(self, n):
        """(the PR, its file the jobs ran, what they are otherwise) if a PR under test
        may have caused group n, as it changes a file its jobs ran; else None."""
        rs = self.model.group(n)
        r = rs[0] if rs else None
        if not r or not r.suspects or r.blamed:
            return None
        pr, path = r.suspects[0]
        return pr, path, r.problem.label if r.problem else r.verdict

    def free_keys(self):
        """FREE_KEYS, space saying what it does to the group chosen: on one a PR under
        test may have caused, that the PR did not."""
        keys = [n for n, _, k in self.model.entries() if k is not None]
        n = keys[self.model.selected] if 0 <= self.model.selected < len(keys) else None
        free = FREE_KEYS
        if n and self.suspected_group(n):
            free = tuple(('space', 'not the PR') if key == 'space' else (key, what)
                         for key, what in FREE_KEYS)
        if self.watching:
            # A run of watch's: watch's keys for it too, before help and quit.
            review = self.model.review
            free = free[:-2] + tuple(('X', 'count run') if key == 'X' and review.ignored()
                                     else (key, what) for key, what in RUN_KEYS) + free[-2:]
        return free

    def chosen(self):
        """The number of the group chosen: the row's, or the group the job chosen is in."""
        keys = [n for n, _, k in self.model.entries() if k is not None]
        return keys[self.model.selected] if keys else None

    def title_of(self, key):
        """A row's title, for a pager: its group, or its job and the group it is in."""
        if isinstance(key, str):
            return f'Job {key}, in group {self.chosen()}'
        return f'Group {key}'

    def chosen_key(self):
        """The key of the row chosen: its group's number, or its job's id."""
        keys = [k for _, _, k in self.model.entries() if k is not None]
        return keys[self.model.selected] if keys else None

    def sort(self):
        """s: the order of the list, from a box: by group, or a row a job, by its number
        or the test it ran. The job chosen stays chosen."""
        orders = [o for o, _ in ORDERS]
        picked = self.choose('Sort the list', [f'{what[0].upper()}{what[1:]}' +
                                               (' (as now)' if o == self.model.order else '')
                                               for o, what in ORDERS],
                             orders.index(self.model.order))
        if picked is None:
            return
        held, self.model.order = self.held, orders[picked]
        self.model.details.clear()
        if held:
            self.select(held)

    def walkthrough(self):
        """v: take the person through the result of the group chosen, or of the job
        chosen, a step at a time, with the logs each step rests on beside it."""
        from .walkscreen import Walk
        key, n = self.chosen_key(), self.chosen()
        rs = self.model.group(n)
        at = next((i for i, o in enumerate(rs) if o.job.id == key), 0) \
            if isinstance(key, str) else 0
        while True:
            r = rs[at]
            # [ and ] go through each of the group's jobs, round.
            title = (f'Walk through group {n}, job {r.job.id}' +
                     (f' ({at + 1} of {len(rs)}; [ ] for the others)' if len(rs) > 1 else '') +
                     ': ' + report.headline(r).replace('\n', ' '))
            went = Walk(self, r, title, others=len(rs) > 1).run()
            if not went:
                break
            at = (at + (1 if went == 'next' else -1)) % len(rs)
        self.stdscr.clear()

    # Pagers, questions and work.

    def pager(self, title, lines):
        height, width = self.stdscr.getmaxyx()
        whole, lines = list(lines), wrap(lines, width - 2)
        top, said = 0, ''
        while True:
            height, width = self.stdscr.getmaxyx()
            self.clear()
            self.put(0, 0, f' {title} '.ljust(width), self.colour('head') | curses.A_BOLD)
            for i, line in enumerate(lines[top:top + height - 2]):
                self.put(1 + i, 1, line)
            self.put(height - 1, 0, f' {top + 1}-{min(top + height - 2, len(lines))} of '
                                    f'{len(lines)}   ↑↓ pgup pgdn home end   y copy   q close'
                                    f'{"   " + said if said else ""} '
                     .ljust(width), self.colour('foot'))
            self.refresh()
            key = self.key()
            said = ''
            page = max(1, height - 3)
            selected = self.kept
            if self.selecting(key):
                said, self.flash = self.flash, None
                continue
            if key == 27 and selected:
                continue
            if key in (ord('q'), 27, 10, 13, curses.KEY_ENTER):
                return
            if key == ord('y'):
                how = copy('\n'.join(whole))
                said = f'copied with {how}' if how else f'could not copy; the text is in {COPIED}'
                continue
            if key == curses.KEY_MOUSE:
                what, _ = self.mouse()
                top += {'up': -WHEEL, 'down': WHEEL}.get(what, 0)
                if what == 'copied':
                    said, self.flash = self.flash, None
            top = {curses.KEY_DOWN: top + 1, curses.KEY_UP: top - 1,
                   curses.KEY_NPAGE: top + page, ord(' '): top + page,
                   curses.KEY_PPAGE: top - page, curses.KEY_HOME: 0,
                   curses.KEY_END: len(lines)}.get(key, top)
            top = max(0, min(top, len(lines) - (height - 2)))

    def waiting(self, window=None):
        """A key that came already, as with the rest of a paste, or None."""
        window = window or self.stdscr
        window.nodelay(True)
        try:
            return window.get_wch()
        except curses.error:
            return None
        finally:
            window.nodelay(False)

    def typed(self, key, text, came, window=None):
        """(text, done) after key, of a line being typed: done is True once enter
        ends it, and None for escape. The lines of a paste are one answer, and the
        escape sequences around it are not escape: so that none of it is taken for
        keys afterwards. A key that came with enter is kept in came."""
        if key in ('\n', '\r', curses.KEY_ENTER):
            more = self.waiting(window)
            if more is None:
                return text, True
            came.append(more)
            return text + (' ' if text and not text.endswith(' ') else ''), False
        if key == '\x1b':
            more = self.waiting(window)
            if more is None:
                return text, None
            # ESC [ ... final, ESC O x, or alt and a key.
            if more == '[':
                while (more := self.waiting(window)) is not None and \
                        not (isinstance(more, str) and '@' <= more <= '~'):
                    pass
            elif more == 'O':
                self.waiting(window)
            return text, False
        if key in (curses.KEY_BACKSPACE, '\x7f', '\b'):
            return text[:-1], False
        if isinstance(key, str) and key.isprintable():
            return text + key, False
        return text, False

    def ask_line(self, question):
        """A line the person types on the bottom line, as a conversation's are, or
        None if they press escape."""
        height, width = self.stdscr.getmaxyx()
        self.put(height - 1, 0, f' {question} '.ljust(width), self.colour('foot'))
        self.stdscr.refresh()
        curses.curs_set(1)
        text, x0, came = '', min(len(question) + 2, width - 10), []
        try:
            while True:
                self.put(height - 1, x0, text[-(width - x0 - 2):].ljust(width - x0 - 1),
                         self.colour('foot'))
                self.stdscr.move(height - 1, min(x0 + len(text), width - 2))
                text, done = self.typed(came.pop() if came else self.stdscr.get_wch(), text,
                                        came)
                if done or done is None:
                    return text if done else None
        finally:
            curses.curs_set(0)

    def dialog(self, h, w):
        """A box of h rows and w columns, at most, in the middle of the screen, over
        it, for a question that waits for its answer: (box, its top row, its left
        column), on the screen."""
        height, width = self.stdscr.getmaxyx()
        h, w = max(3, min(height - 2, h)), max(10, min(width - 2, w))
        y0, x0 = max(0, (height - h) // 2), max(0, (width - w) // 2)
        oy, ox = self.stdscr.getbegyx()
        box = curses.newwin(h, w, oy + y0, ox + x0)
        box.keypad(True)
        return box, y0, x0

    def ask(self, question, secret=False):
        """A line the person types, in a box in the middle of the screen, or None if
        they press escape. A secret is shown as dots."""
        w = min(self.stdscr.getmaxyx()[1] - 2, DIALOG_WIDTH)
        heading = wrap([question], w - 4)
        box, _, _ = self.dialog(len(heading) + 5, w)
        h, w = box.getmaxyx()
        heading, field, room = heading[:max(1, h - 5)], min(len(heading), h - 5) + 2, w - 6
        curses.curs_set(1)
        text, came = '', []
        try:
            while True:
                shown = ('•' * len(text) if secret else text)[-room:]
                box.erase()
                box.border()
                with contextlib.suppress(curses.error):
                    for i, line in enumerate(heading):
                        box.addnstr(1 + i, 2, line, w - 4, curses.A_BOLD)
                    box.addnstr(field, 2, f' {shown.ljust(room)} ', w - 4, curses.A_REVERSE)
                    # The cursor, drawn here as a cell the field's colours swapped back,
                    # as the terminal's own may not show on the field in a light theme.
                    box.addnstr(field, 3 + len(shown), ' ', 1, curses.A_NORMAL)
                    box.addnstr(h - 1, 2, ' enter answers, escape cancels ', w - 4)
                    box.move(field, 3 + len(shown))
                box.refresh()
                try:
                    key = came.pop() if came else box.get_wch()
                except curses.error:
                    continue
                text, done = self.typed(key, text, came, box)
                if done or done is None:
                    return text if done else None
        finally:
            curses.curs_set(0)
            del box
            self.stdscr.touchwin()
            self.stdscr.refresh()

    def choose(self, title, options, chosen=0, body=(), keys=None, hint=None, at_once=False):
        """The number of the option the person picks, with the arrows and enter or
        with the mouse, from a box in the middle of the screen, below title and body,
        if given: lines that say what the choice is about; None for escape. keys,
        {key: option}, are keys that choose an option, for enter to answer with, or, with
        at_once, that answer with it."""
        height, width = self.stdscr.getmaxyx()
        # The keys they say to press, as the keys setting has them.
        title, options = self.keyed(title), [self.keyed(o) for o in options]
        body = [self.keyed(line) for line in body]
        w = min(width - 2, max(min(len(title) + 6, DIALOG_WIDTH),
                               *(len(o) + 6 for o in options), DIALOG_WIDTH if body else 0))
        heading = wrap([title], w - 4)
        text = (wrap(list(body), w - 4) if body else []) + ['']
        text = text[:max(0, height - len(heading) - min(len(options), 5) - 4)]
        box, y0, x0 = self.dialog(len(heading) + len(text) + len(options) + 2, w)
        h, w = box.getmaxyx()
        # Where the options begin, below the title and the text; how many fit, and the
        # first shown: more than fit scroll, to keep the one chosen in sight.
        first = 1 + len(heading) + len(text)
        room, top = max(1, h - 1 - first), 0
        try:
            while True:
                top = min(max(top, chosen - room + 1), chosen)
                shown = options[top:top + room]
                box.erase()
                box.border()
                with contextlib.suppress(curses.error):
                    for i, line in enumerate(heading):
                        box.addnstr(1 + i, 2, line, w - 4, curses.A_BOLD)
                    for i, line in enumerate(text):
                        box.addnstr(1 + len(heading) + i, 2, line, w - 4)
                    for i, option in enumerate(shown):
                        box.addnstr(first + i, 2, f' {option} '.ljust(w - 4), w - 4,
                                    curses.A_REVERSE if top + i == chosen else curses.A_NORMAL)
                    box.addnstr(h - 1, 2, hint or ' ↑↓ or the mouse to move, enter to choose, '
                                                  'escape to cancel ', w - 4)
                    if len(shown) < len(options):
                        more = f' {top + 1}-{top + len(shown)} of {len(options)} '
                        box.addnstr(0, max(2, w - len(more) - 2), more, w - 4)
                box.refresh()
                key = self.key(box)
                if key in (keys or {}):
                    chosen = keys[key]
                    if at_once:
                        return chosen
                    continue
                if key in (27, ord('q')):
                    return None
                if key in (10, 13, curses.KEY_ENTER):
                    return chosen
                if key == curses.KEY_MOUSE:
                    what, y = self.mouse(select=False)
                    if what in ('click', 'double', 'triple') and \
                            y0 + first <= y < y0 + first + len(shown):
                        return top + y - y0 - first
                    key = {'up': curses.KEY_UP, 'down': curses.KEY_DOWN}.get(what)
                if key == curses.KEY_UP:
                    chosen = (chosen - 1) % len(options)
                elif key == curses.KEY_DOWN:
                    chosen = (chosen + 1) % len(options)
                elif key in (curses.KEY_PPAGE, curses.KEY_NPAGE):
                    chosen = max(0, min(len(options) - 1,
                                        chosen + (room if key == curses.KEY_NPAGE else -room)))
        finally:
            del box
            self.stdscr.touchwin()
            # What was under it, at once: another box may come over the screen next.
            self.stdscr.refresh()

    def pick_analyst(self, title):
        """An analyst's name, from a menu of the ones to choose from, the one asked
        now first chosen; None if the person cancels."""
        review = self.model.review
        found = review.described()
        width = max(len(name) for name, _, _ in found)
        now = review.analyst.name if review.analyst else None
        options = [f'{name:<{width}}  {program or "talks in the review"}' +
                   ('  (now)' if made == now else '') for name, made, program in found]
        options.append('Another agent (type its name and model, as --analyst takes them)')
        current = next((i for i, (_, made, _) in enumerate(found) if made == now), 0)
        picked = self.choose(title, options, current)
        if picked is None:
            return None
        if picked == len(found):
            name = self.ask('The agent:')
            if not name or not name.strip():
                return None
            self.flash = ' '.join(self.model.command(f'analyst {name.strip()}'))
            return name.strip()
        name, made, _ = found[picked]
        if made != now:
            self.flash = ' '.join(self.model.command(f'analyst {name}'))
        return name

    def confirm(self, question):
        """Yes or no, from a box in the middle of the screen: no, unless the person
        says yes."""
        picked = self.choose(question, ['Yes', 'No'], 1, keys=YES_NO,
                             hint=' y or n, or ↑↓ then enter; escape means no ')
        # Keys typed ahead are not taken for commands.
        curses.flushinp()
        return picked == 0

    def asking(self, question):
        """confirm, for something that costs: saying so if it is not asked."""
        if self.confirm(question):
            return True
        self.flash = 'Not asked: nothing was spent.'
        return False

    def select(self, job_id, row=False):
        """Choose the group that job_id is in now; or, where the list has a row a job,
        or the job's group is shown with its jobs and row is true, the job's row."""
        keys = [k for _, _, k in self.model.entries() if k is not None]
        if job_id in keys and (row or self.model.order != 'groups'):
            self.model.selected = keys.index(job_id)
            return
        number = next((n for n, (_, rs) in self.model.numbered()
                       if any(r.job.id == job_id for r in rs)), None)
        if number in keys:
            self.model.selected = keys.index(number)

    def wait(self, title, line, render, hint, stops=True):
        """Do a command that asks an agent, saying how long it has taken and
        rendering its steps as they come: render(busy line, steps). Its output.
        Unless not stops, x or escape stops the agent, once the person says so."""
        review = self.model.review
        found, live = [], io.StringIO()
        if stops:
            review.go()
            hint += '; x stops it'
        worker = threading.Thread(target=lambda: found.append(self.model.command(line, live)),
                                  daemon=True)
        started = time.time()
        worker.start()
        try:
            tick = 0
            while worker.is_alive():
                # Each time: a question asked meanwhile waits for its answer.
                self.stdscr.timeout(250)
                seconds = int(time.time() - started)
                render(f'{SPINNER[tick % 4]} {title}: {seconds // 60}:{seconds % 60:02} - '
                       f'{hint}', live.getvalue().rstrip('\n').split('\n'))
                tick += 1
                key = self.key()
                stop = key == 27 or getattr(self, 'keymap', {}).get(key, key) == ord('x')
                if stop and stops and worker.is_alive() and \
                        self.confirm(f'Stop {title[0].lower()}{title[1:]}? {STOPPING}'):
                    review.stop()
        finally:
            self.stdscr.timeout(-1)
            curses.flushinp()
            if stops:
                review.go()
        return found[0] if found else ['No output.']

    def first(self, number):
        return self.model.group(number)[0].job.id

    def waiting_count(self):
        """How many changes wait for the person's approval."""
        args = getattr(getattr(self.model, 'review', None), 'args', None)
        cache = getattr(args, 'cache', None)
        return approve.count_waiting(cache) if cache else 0

    def unpushed(self):
        """The changes kept in the library here and not pushed yet (share.unpushed)."""
        review = getattr(self.model, 'review', None)
        return review.unpushed() if hasattr(review, 'unpushed') else []

    def unpushed_count(self):
        """How many changes are kept in the library here and not pushed yet, as when a
        push failed: git is asked at most every UNPUSHED_FOR seconds, and again once
        background work ends, which may have pushed them."""
        at, count = getattr(self, 'unpushed_seen', None) or (None, 0)
        now = time.monotonic()
        if at is None or now - at > UNPUSHED_FOR:
            try:
                count = len(self.unpushed())
            except (OSError, subprocess.SubprocessError, RuntimeError):
                count = 0
            self.unpushed_seen = (now, count)
        return count

    def pending_status(self, where=''):
        """What the line above the keys says of the changes to the tree that wait for
        the person: for approval, and kept here and not pushed yet, which no one else
        has; '' with none. where says where A asks about them, if not here."""
        waiting, unpushed = self.waiting_count(), self.unpushed_count()
        parts = [f'{_changes(waiting)} to the tree {"is" if waiting == 1 else "are"} '
                 'waiting for your approval'] if waiting else []
        if unpushed:
            parts.append((f'{unpushed}' if waiting else f'{_changes(unpushed)} to the tree') +
                         f' {"is" if unpushed == 1 else "are"} kept here and not pushed yet')
        return f'   [A] {"; ".join(parts)}{where}' if parts else ''

    def approvals(self, paths=None):
        """Ask the person about each change that waits for approval, of paths if
        given: to keep it, which checks it again, in the background, and pushes it;
        to see all of it; to reject it; or to leave it for later."""
        review = self.model.review
        todo = [(path, held) for path, held in review.waiting()
                if paths is None or path in paths]
        if not todo:
            self.flash = 'No changes are waiting for approval.'
            return 0
        keep, rejected, gone = [], 0, 0
        for n, (path, held) in enumerate(todo, 1):
            self.offered.add(path)
            if not os.path.exists(path):
                # Kept or set aside meanwhile, by another qa_triage or another box.
                gone += 1
                continue
            title = ('A change to the tree is waiting for your approval' +
                     (f' ({n} of {len(todo)})' if len(todo) > 1 else ''))
            while True:
                self.draw()
                picked = self.choose(title, list(APPROVING), body=review.held_lines(path, held))
                if picked != 1:
                    break
                self.pager(f'The change for {held.get("job")}', review.change_lines(path, held))
            if picked == 0:
                keep.append(path)
            elif picked == 2:
                if approve.reject(path, review.args.cache):
                    rejected += 1
                else:
                    gone += 1
        later = len(todo) - len(keep) - rejected - gone
        said = [f'{rejected} rejected' if rejected else '',
                f'{gone} no longer waiting (kept or set aside meanwhile)' if gone else '',
                f'{later} left for later (press A, here or in any review, to come back '
                'to them; qa_triage pending lists them)' if later else '']
        self.flash = '; '.join(s for s in said if s) or None
        if keep:
            numbers = [str(i) for i, (path, _) in enumerate(review.waiting(), 1)
                       if path in keep]
            self.background(f'Keeping {len(keep)} change{"" if len(keep) == 1 else "s"}',
                            'approve ' + ' '.join(numbers), kind='approve')
        return len(keep)

    def approve_or_push(self):
        """A: ask about each change that waits for approval (approvals); then, if none
        was kept, as keeping one pushes those kept here and not pushed yet too, about
        each of those in turn, to push or drop it (push_kept)."""
        review = self.model.review
        if review.waiting() and self.approvals():
            return
        commits = review.unpushed()
        if not commits:
            if not review.waiting():
                self.flash = ('No change is waiting for your approval, and none is kept here '
                              'and not pushed yet.')
            return
        said = self.push_kept(commits)
        count = _changes(len(commits))
        line = (f'The {count} not pushed yet: {said}.' if said else
                f'The {count} not pushed yet: left for now; A will ask again.')
        self.flash = '; '.join(s for s in (self.flash, line) if s)
        self.unpushed_seen = None

    def push_kept(self, commits):
        """Ask about each change kept here and not pushed yet, in turn (choose_pushes),
        and push those not dropped, in the background. What is being done, as a phrase;
        None if the person left them for later."""
        drop = self.choose_pushes(commits)
        if drop is None:
            return None
        keep = len(commits) - len(drop)
        title = (f'Pushing {_changes(keep)}' + (f', dropping {len(drop)}' if drop else '')
                 if keep else f'Dropping {_changes(len(drop))}')
        self.background(title, 'push' + ''.join(f' {d}' for d in ['without', *drop] if drop),
                        kind='approve')
        return f'{title[0].lower()}{title[1:]}, in the background'

    # W: done with the run.

    def finish(self):
        """W: done with the run (wrap_up), once the person agreed with every group. In a
        review of several runs (watch --review), done with the runs of its QA tracker,
        together (finish_together), once every one of them that is not ignored is done:
        until then, which are left, and what each still needs."""
        review = self.model.review
        runs = batch.Batch(review) if getattr(review, 'batch', False) else None
        if runs and runs.every:
            left = runs.waits()
            mine = [] if review.ignored() else review.unagreed()
            if left:
                name = self.watching.name if self.watching else runs.name
                if mine:
                    self.select(self.first(mine[0]))
                self.flash = (f'Not yet: W finishes the runs of QA tracker {runs.qa} together '
                              'once every one that is not ignored is done; left: ' +
                              '; '.join(f'{name(run)}, {why}' for run, why in left) + '.' +
                              (f' Here, group {mine[0]}, chosen, is the first not agreed '
                               'with: space ticks it.' if mine else ''))
            elif not runs.reviews:
                self.flash = (f'Every run of QA tracker {runs.qa} is ignored: X in a run counts '
                              'it again.')
            else:
                self.finish_together(runs)
            return
        if review.unagreed():
            left = review.unagreed()
            self.select(self.first(left[0]))
            self.flash = (f'You have not agreed with {len(left)} group'
                          f'{"" if len(left) == 1 else "s"} yet. Press space to tick the one '
                          f'chosen, group {left[0]}, the first. W wraps the run up once you '
                          'have agreed with every group.')
            return
        self.wrap_up()

    def wrap_up(self):
        """W: done with the run. Each update owed to the people who need to know about
        it, in turn, each asked about first, and skipped if there is nothing to do:
        the groups still to look into; the changes that wait for approval; a tracker
        issue for each new failure; a comment on each PR found to cause one; a comment
        on each known issue seen again; the run's section of the RADOS wiki; the PRs
        approved; and the run approved on its QA tracker. A step that needs a key the
        person has not given says how to make one and takes it, or is done by hand."""
        review = self.model.review
        self.wrapping = {'said': [], 'keys': {}}
        groups = self.model.by_number()
        look = [n for n, rs in groups.items()
                if not rs[0].problem and not rs[0].sure and not review.blamed_pr(rs[0])]
        new = [n for n, rs in groups.items()
               if not rs[0].problem and not review.blamed_pr(rs[0]) and not any(
                   w['posted'] for w in review.ways(rs) if w['way'] in ('issue', 'tracker'))]
        caused = [n for n, rs in groups.items() if review.blamed_pr(rs[0]) and
                  not any(w['posted'] for w in review.ways(rs) if w['way'] == 'pr')]
        try:
            review.wiki_link()
            qa = True
        except ValueError:
            qa = False
        done = review.posted_for_run()
        self.ask_resolved()
        steps = [s for s, todo in (
            (lambda k, n: self._wrap_look(k, n, look), look),
            (lambda k, n: self._wrap_waiting(k, n), review.waiting()),
            (lambda k, n: self._wrap_unpushed(k, n), review.unpushed()),
            (lambda k, n: self._wrap_groups(k, n, new, 'tracker'), new),
            (lambda k, n: self._wrap_groups(k, n, caused, 'github'), caused),
            (self._wrap_sightings, [f for f in review.sightings(news=True) if not f[4]]),
            (self._wrap_wiki, qa),
            (self._wrap_approvals, qa and review.under_test()),
            (self._wrap_qa, qa and 'qa' not in done and not review.qa_posted())) if todo]
        if not steps:
            self.flash = 'Nothing left to do: every update for this run has been posted.'
            return
        for k, step in enumerate(steps, 1):
            if step(k, len(steps)) == 'stop':
                self.wrapping['said'].append('Stopped here. Press W to continue with what is left.')
                break
        self.pager('Done with the run: what was done', [self.keyed(line) for line in
                                                        self.wrapping['said']] + [
            '', 'Updates are posted in the background, one at a time. Progress is shown '
                'above the keys.'])

    def _step(self, k, n, title, body, options, posts=False):
        """Ask about step k of n: the option picked, 'skip', or 'stop'. A step whose
        first options post where anyone can read them (posts) is skipped by enter
        alone, as i's box cancels: posting is chosen."""
        options = list(options) + ['Skip this step',
                                    'Stop here (press W to continue with what is left)']
        self.draw()
        picked = self.choose(f'{self.wrapping.get("title", "Done with the run")}, step {k} '
                             f'of {n}: {title}', options, len(options) - 2 if posts else 0,
                             body=body)
        if picked is None or picked == len(options) - 1:
            return 'stop'
        return 'skip' if picked == len(options) - 2 else options[picked]

    def _said(self, line):
        self.wrapping['said'].append(line)

    def _wrap_look(self, k, n, look):
        groups = self.model.by_number()
        body = [f'{g}: {report.headline(groups[g][0])}' for g in look if g in groups]
        got = self._step(k, n, f'{len(look)} group{"" if len(look) == 1 else "s"} still to '
                               'look into', body, ['Continue (they go in the wiki under "Still to '
                                                   'look into")'])
        if got == 'stop':
            return got
        self._said(f'Still to look into: group{"" if len(look) == 1 else "s"} '
                   f'{", ".join(map(str, look))}.')

    def _wrap_waiting(self, k, n):
        waiting = self.model.review.waiting()
        got = self._step(k, n, f'{len(waiting)} change{"" if len(waiting) == 1 else "s"} to '
                               'the records and the tree '
                               f'{"is" if len(waiting) == 1 else "are"} waiting for your approval',
                         [str(held.get('summary') or held.get('job')) for _, held in waiting],
                         ['Ask about each now'])
        if got in ('stop', 'skip'):
            self._said('The changes waiting for approval: left for now; press A to review them.')
            return got
        self.approvals()
        self._said('The changes waiting for approval: reviewed.')

    def _wrap_unpushed(self, k, n):
        """The changes kept here and never pushed, as when a push failed: each asked
        about in turn, to push or drop it; then pushed, without those dropped, after
        any that approving keeps, one after another."""
        review = self.model.review
        commits = review.unpushed()
        if not commits:
            return None
        count = _changes(len(commits))
        alone = sum(1 for c in commits if c.get('alone'))
        got = self._step(k, n, f'{count} kept here and not pushed yet (push to share with '
                               'everyone)',
                         [f'{c["commit"][:8]}  ' + (f'job {c["job"]}: ' if c['job'] else '') +
                          c['subject'].split(': ', 1)[-1] for c in commits] +
                         ['', 'You will be asked about each in turn: push it or drop it. Changes '
                              'you '
                              'push are applied on top of the library as it is now. If one '
                              'was made against a different version of the library (because '
                              'you dropped another change, or others have pushed since), it '
                              'is checked there first.'] +
                         (['', ('One of them settles its job only' if alone == 1 else
                                f'{alone} of them settle their jobs only') +
                           ': it does not teach the tool to place other runs\' jobs that fail the '
                           'same way. ' + ('Its box says why.' if alone == 1 else
                                           'Their boxes say why.')] if alone else []),
                         ['Go through them one at a time, pushing or dropping each'])
        if got in ('stop', 'skip'):
            self._said(f'The {count} not pushed yet: left for now; A or W will ask again.')
            return got
        said = self.push_kept(commits)
        if said is None:
            self._said(f'The {count} not pushed yet: left for now; A or W will ask again.')
            return None
        self._said(f'The {count} not pushed yet: {said}.')

    def choose_pushes(self, commits):
        """Ask about each change kept here and not pushed yet, in turn: push it, or
        drop it; then, if any is dropped, whether to go ahead. The commits to drop, []
        for none; or None if the person left it for later. What they chose is
        remembered, and chosen at first when they are asked again."""
        review = self.model.review
        chosen = getattr(self, 'pushing', None)
        if chosen is None:
            chosen = self.pushing = {}
        while True:
            i = 0
            while i < len(commits):
                c = commits[i]
                options = list(PUSH_ONE) + ([PUSH_BACK] if i else [])
                self.draw()
                picked = self.choose(f'Change {i + 1} of {len(commits)} kept here and not '
                                     'pushed yet', options, 0 if chosen.get(c['sha'], True)
                                     else 1, body=review.unpushed_lines(c))
                if picked is None:
                    return None
                if picked == 2:
                    self.pager(f'The change {c["commit"][:8]}', review.commit_lines(c))
                    continue
                if picked == 3:
                    i -= 1
                    continue
                chosen[c['sha']] = picked == 0
                i += 1
            drop = [c['sha'] for c in commits if not chosen.get(c['sha'], True)]
            if not drop:
                return []
            pushed = [c for c in commits if chosen.get(c['sha'], True)]
            analyst = getattr(review, 'analyst', None)
            self.draw()
            picked = self.choose(
                f'Push {_changes(len(pushed))}, and drop {_changes(len(drop))}?' if pushed
                else 'Drop the change, and push none?' if len(drop) == 1
                else f'Drop all {len(drop)} changes, and push none?',
                ['Go ahead', 'Go through them again', 'Later (A or W will ask again)'], body=[
                    *(['To push:'] + [f'  {review.unpushed_lines(c)[0]}' for c in pushed]
                      if pushed else []),
                    'To drop:', *(f'  {review.unpushed_lines(c)[0]}' for c in commits
                                  if c['sha'] in drop), '',
                    'Dropped changes are not pushed, but their commits are kept so you can '
                    'inspect them.' +
                    (' The rest are applied on top of the library as it is now, without '
                     'them, one at a time. Each one that follows a dropped change is '
                     'checked first: qa_triage lint and verify check what it changes, and '
                     'the tool\'s tests run if it changes the tree\'s nodes. A change that '
                     'does not apply, or fails its checks, is set aside, and ' +
                     (f'the analyst ({analyst.name}) is asked to make it again (costs AI). '
                      'You will be asked about the new change as for any other.' if analyst
                      else 'remake asks an analyst to make it again, once you have chosen '
                      'one.')
                     if pushed else '')])
            if picked == 0:
                return drop
            if picked != 1:
                return None

    def _wrap_groups(self, k, n, numbers, where):
        """A tracker issue for each new failure (where is tracker), or a comment on the
        PR that caused each (github): through each group's update box, as i shows it."""
        review, groups = self.model.review, self.model.by_number()
        what = ('new failure' if where == 'tracker' else 'failure a PR under test caused')
        if self.wrapping['keys'].get(where) == 'skip':
            self._said(f'The {what}s: left for now; press i to update each.')
            return None
        body = [f'{g}: {report.headline(groups[g][0])}' for g in numbers if g in groups]
        got = self._step(k, n, f'{len(numbers)} {what}{"" if len(numbers) == 1 else "s"}: '
                               + ('a tracker issue for each' if where == 'tracker' else
                                  'a comment on each PR, for its developer'), body,
                         ['Go through them, one at a time'])
        if got in ('stop', 'skip'):
            self._said(f'The {what}s: left for now; press i to update each.')
            return got
        # A new issue is made on the tracker by the person, from a link: it needs no key.
        how = 'key' if where == 'tracker' else self.keys('github')
        if how == 'skip':
            self._said(f'The {what}s: left for now; press i to update each.')
            return None
        for g in numbers:
            if how == 'key':
                self.idle()
                self.update_records(g, title=f'Group {g} of the {what}s: update the records')
            else:
                self.by_hand_group(g, where)
        self._said(f'The {what}s: gone through, groups {", ".join(map(str, numbers))}.')

    def _wrap_sightings(self, k, n):
        todo = [f for f in self.model.review.sightings(news=True) if not f[4]]
        if self.wrapping['keys'].get('tracker') == 'skip':
            self._said('The known issues seen again: left for now; press I to comment on them.')
            return None
        got = self._step(k, n, f'{len(todo)} known tracker issue'
                               f'{"" if len(todo) == 1 else "s"} the run saw again: a comment '
                               'on each, listing its jobs',
                         [f'#{issue}: {text.count("/a/")} job'
                          f'{"" if text.count("/a/") == 1 else "s"}'
                          for issue, _, _, text, _ in todo],
                         ['Continue (the comments are shown first)'])
        if got in ('stop', 'skip'):
            self._said('The known issues seen again: left for now; press I to comment on them.')
            return got
        how = self.keys('tracker')
        if how == 'key':
            self.post_sightings()
            self._said('The known issues seen again: commented on (I).')
        elif how == 'hand':
            lines = [line for issue, _, _, text, _ in todo for line in
                     [f'{places.issues()}{issue}', *text.split('\n'), '']]
            self.by_hand('The comments for the known issues', '\n'.join(lines), None, [
                'Paste each issue\'s lines as a comment on it. Its link is above them.'])
            self._said('The known issues seen again: copied, for you to comment on by hand.')
        else:
            self._said('The known issues seen again: left for now; press I to comment on them.')

    def _wrap_wiki(self, k, n):
        """The run's section of the RADOS wiki: copied, for the person to paste in."""
        review = self.model.review
        section = '\n'.join(self.model.command('wiki'))
        page = review.wiki_page_name()
        got = self._step(k, n, f'the run\'s section of the RADOS wiki, page {page}, to paste '
                               'in', section.split('\n'), ['Copy it, then paste it in'])
        if got in ('stop', 'skip'):
            self._said('The wiki: left for now; w shows the run\'s section, and y copies it.')
            return got
        copied = copy(section)
        self.pager('The run\'s section of the RADOS wiki', [
            (f'Copied with {copied}.' if copied else f'Copy it from {COPIED}.'),
            f'Paste it at {places.wiki()}/{page} (Edit), at the top of the runs, under '
            '"Summaries are ordered latest --> oldest.", or in place of the run\'s section '
            'if it already has one. The approvals that follow link to it.', '',
            *section.split('\n')])
        self._said('The wiki: the run\'s section is copied, ready to paste in.')

    def _wrap_approvals(self, k, n):
        review = self.model.review
        text, rows = review.approval()
        done = review.approved()
        todo = [number for number, _, ok in rows if ok and number not in done]
        if not todo:
            return None
        how = self.keys('github')
        if how == 'key':
            self.post_approvals()
            self._said('The PRs: approved (P).')
        elif how == 'hand':
            self.by_hand('The approval for the PRs', text, None, [
                'Post it as a comment on each of these PRs:',
                *[f'  {places.pull_url(number)}' for number in todo]])
            self._said('The PRs: the approval is copied, for you to post by hand.')
        else:
            self._said('The PRs: left for now; press P to approve them.')

    def _wrap_qa(self, k, n):
        review = self.model.review
        qa, author, text, caused = review.qa_approval()
        left = review.qa_waits()
        if left:
            # In a review of several runs, the approval is for them all.
            name = self.watching.name if self.watching else (lambda run: run)
            self._said(f'The QA tracker: not yet. Issue {qa} is approved once every run of '
                       'the review that is not ignored is done; left: ' +
                       '; '.join(f'{name(run)}, {why}' for run, why in left) + '.')
            return None
        who = author[1] if author else 'its author'
        body = [f'{places.issues()}{qa}', f'The comment: {text}', 'Its status: QA Approved',
                f'Assigned back to: {who}'] + ([
                    '', 'An analysis found PRs under test caused failures: '
                        f'{", ".join("#" + c for c in caused)}.'] if caused else [])
        how = self.keys('tracker')
        if how == 'skip':
            self._said('The QA tracker: left for now; qa approve, at the prompt, approves it.')
            return None
        if how == 'hand':
            self.by_hand('The approval for the QA tracker', text, f'{places.issues()}{qa}', [
                f'Post it as a comment, set its status to QA Approved, and assign it to {who}.'])
            self._said('The QA tracker: the approval is copied, for you to post by hand.')
            return None
        got = self._step(k, n, f'approve the run on its QA tracker, issue {qa}', body,
                         [f'Approve it (comment, set QA Approved, assign it to {who})',
                          'Comment only'], posts=True)
        if got in ('stop', 'skip'):
            self._said('The QA tracker: left.')
            return got
        self.background('Approving the run on its QA tracker',
                        'qa comment' if got == 'Comment only' else 'qa approve', kind='post')
        self._said('The QA tracker: ' + ('commented on.' if got == 'Comment only' else
                                         f'approved, and assigned to {who}.'))

    # W in a review of several runs: the runs of its QA tracker, finished together.

    def finish_together(self, runs):
        """W in a review of several runs (watch --review), once every run of its QA
        tracker that is not ignored is done: first a pane names the runs it finishes
        together, and those ignored, left out, and says how X changes them; then each
        update owed, as wrap_up's, in its order, but once for all the runs, with the jobs
        of every run (batch.py): the groups still to look into; the changes that wait for
        approval, and those not pushed; a tracker issue for each new failure, however
        many runs it failed in; a comment on each PR found to cause one; a comment on
        each known issue the runs saw again; the runs' one section of the RADOS wiki;
        the PRs approved; and the runs approved on their QA tracker. What a run's own W
        posted is not posted again."""
        name = self.watching.name if self.watching else runs.name
        if not self.finish_first(runs, name):
            return
        review = self.model.review
        self.wrapping = {'said': [], 'keys': {}, 'title': 'Done with the runs'}
        look, new, caused = runs.look(), runs.new(), runs.caused()
        for each in runs.reviews:
            self.ask_resolved(each)
        _, rows, approved = runs.approval()
        steps = [s for s, todo in (
            (lambda k, n: self._together_look(k, n, look, name), look),
            (lambda k, n: self._wrap_waiting(k, n), review.waiting()),
            (lambda k, n: self._wrap_unpushed(k, n), review.unpushed()),
            (lambda k, n: self._together_new(k, n, new, name), new),
            (lambda k, n: self._together_caused(k, n, runs, caused, name), caused),
            (lambda k, n: self._together_sightings(k, n, runs), runs.sightings()),
            (lambda k, n: self._together_wiki(k, n, runs), True),
            (lambda k, n: self._together_approvals(k, n, runs),
             [number for number, _, ok in rows if ok and number not in approved]),
            (lambda k, n: self._together_qa(k, n, runs), not runs.qa_posted())) if todo]
        for k, step in enumerate(steps, 1):
            if step(k, len(steps)) == 'stop':
                self._said('Stopped here. Press W to continue with what is left.')
                break
        self.pager('Done with the runs: what was done', [self.keyed(line) for line in
                                                         self.wrapping['said']] + [
            '', 'Updates are posted in the background, one at a time. Progress is shown '
                'above the keys.'])

    def finish_first(self, runs, name):
        """The first pane of W in a review of several runs: the runs it finishes
        together, and those of the QA tracker ignored, left out; then to go on, or to go
        back to change them, and how (X). True to go on."""
        count = len(runs.reviews)

        def counted(n):
            return f'{n} run{"" if n == 1 else "s"}'
        body = [f'W finishes the runs of QA tracker {runs.qa} together. Each update is '
                'posted once, with the jobs of every run: a comment on each known tracker '
                'issue they saw again, and on each PR found to cause a failure; a new tracker '
                'issue for each new failure; one section of the RADOS wiki; "Rados approved" '
                'on each PR under test; and the QA tracker approved. Each step is asked about '
                'first.', '', f'To finish together, {counted(count)}:',
                # The newest first, as the pane of runs has them.
                *(f'  {name(review.session.run)}' for review in reversed(runs.reviews))]
        if runs.ignored:
            body += [f'Left out, as ignored, {counted(len(runs.ignored))}: none of '
                     f'{"its" if len(runs.ignored) == 1 else "their"} jobs are posted',
                     *(f'  {name(review.session.run)}' for review in reversed(runs.ignored))]
        body += ['', 'To change them, go back: X on a run, in the pane of runs or in the '
                     'run\'s own screen, ignores it, as not valid, and leaves its jobs out of '
                     'all of it; X again counts it again. Then press W again.']
        self.draw()
        picked = self.choose(f'Done with the runs of QA tracker {runs.qa}: finish them together?',
                             [f'Finish these {count} runs together' if count > 1 else
                              'Finish this run', 'Go back, to change them'], 0, body=body)
        if picked == 0:
            return True
        self.flash = ('Nothing was done. X on a run ignores it, or counts it again; then W '
                      'finishes the runs not ignored.')
        return False

    def _together_look(self, k, n, look, name):
        body = [f'{name(review.session.run)}, group {g}: {report.headline(rs[0])}'
                for review, g, rs in look]
        got = self._step(k, n, f'{len(look)} group{"" if len(look) == 1 else "s"} of the runs '
                               'still to look into', body,
                         ['Continue (they go in the wiki under "Still to look into")'])
        if got == 'stop':
            return got
        by_run = {}
        for review, g, _ in look:
            by_run.setdefault(review.session.run, []).append(g)
        self._said('Still to look into: ' + '; '.join(
            f'{name(run)}, group{"" if len(gs) == 1 else "s"} {", ".join(map(str, gs))}'
            for run, gs in by_run.items()) + '.')

    def _together_new(self, k, n, new, name):
        """A tracker issue for each new failure, however many runs it failed in, with the
        jobs of every run: through each failure's update box (update_records)."""
        left = 'The new failures: left for now; W again goes through them.'
        if self.wrapping['keys'].get('tracker') == 'skip':
            self._said(left)
            return None
        body = [f'{report.headline(failure[0][2][0])}: {spread(failure, name)}'
                for failure in new]
        got = self._step(k, n, f'{len(new)} new failure{"" if len(new) == 1 else "s"} of the '
                               'runs: a tracker issue for each, with the jobs of every run',
                         body, ['Go through them, one at a time'])
        if got in ('stop', 'skip'):
            self._said(left)
            return got
        for i, failure in enumerate(new, 1):
            self.idle()
            self.update_records(None, title=f'New failure {i} of {len(new)}: update the records',
                                parts=failure)
        self._said(f'The new failures: gone through, {len(new)} of them.')

    def _together_caused(self, k, n, runs, caused, name):
        """A comment on each PR found to cause a failure in any of the runs, for its
        developer, with the jobs of every run: once each, shown first."""
        left = 'The PRs found to cause failures: left for now; W again comments on them.'
        if self.wrapping['keys'].get('github') == 'skip':
            self._said(left)
            return None
        body = [f'PR #{pr}: {report.headline(parts[0][2][0])}; {spread(parts, name)}'
                for pr, parts in caused.items()]
        got = self._step(k, n, f'{len(caused)} PR{"" if len(caused) == 1 else "s"} found to '
                               'cause a failure: a comment on each, for its developer, with '
                               'the jobs of every run', body, ['Go through them, one at a time'])
        if got in ('stop', 'skip'):
            self._said(left)
            return got
        how = self.keys('github')
        if how == 'skip':
            self._said(left)
            return None
        for pr, parts in caused.items():
            text = runs.pr_text(pr, parts)
            if how == 'hand':
                self.by_hand(f'A comment on PR #{pr}', text, places.pull_url(pr), [])
                continue
            self.idle()
            self.post_together(parts, 'pr', pr, text, f'PR #{pr}, on GitHub')
        self._said('The PRs found to cause failures: gone through, ' +
                   ', '.join(f'#{pr}' for pr in caused) + '.')

    def post_together(self, parts, way, number, text, where):
        """Show what is to be posted to where about the failures of parts, [(a run's
        review, its group's number, its results)], whole, and post it once the person says
        so, as update_records does: through this run's review, and kept as posted in each
        run's."""
        while True:
            body = text.split('\n')
            self.draw()
            picked = self.choose(f'Post this to {where}? Anyone can read it.',
                                 ['Post it', 'Edit it first', 'Show everything', 'Cancel'], 3,
                                 body=body)
            if picked == 0:
                break
            if picked == 1:
                changed = self.edited(text)
                if changed is not None:
                    text = changed
            elif picked == 2:
                self.pager(f'To post to {where}', body)
            else:
                self.flash = 'Nothing was posted.'
                return
        self.draw(busy=f'Posting it to {where}...')
        output = self.model.call(self.model.review.post, batch.results(parts), way, number,
                                 text, None, 'product',
                                 [(each, its) for each, _, its in parts])
        if any(line.startswith('error:') for line in output):
            self.pager(f'Posting to {where}', output)
        else:
            self.flash = output[-1] if output else 'Posted.'

    def _together_sightings(self, k, n, runs):
        """A comment on each known tracker issue the runs saw again, with the jobs of
        every run: all shown first, then posted in the background."""
        todo = runs.sightings()
        left = 'The known issues seen again: left for now; W again comments on them.'
        if self.wrapping['keys'].get('tracker') == 'skip':
            self._said(left)
            return None
        body = [f'#{issue}: {text.count("/a/")} job{"" if text.count("/a/") == 1 else "s"} of '
                f'{len(parts)} run{"" if len(parts) == 1 else "s"}'
                for issue, parts, text in todo]
        got = self._step(k, n, f'{len(todo)} known tracker issue{"" if len(todo) == 1 else "s"} '
                               'the runs saw again: a comment on each, listing the jobs of every '
                               'run', body, ['Continue (the comments are shown first)'])
        if got in ('stop', 'skip'):
            self._said(left)
            return got
        how = self.keys('tracker')
        if how == 'hand':
            lines = [line for issue, _, text in todo for line in
                     [f'{places.issues()}{issue}', *text.split('\n'), '']]
            self.by_hand('The comments for the known issues', '\n'.join(lines), None, [
                'Paste each issue\'s lines as a comment on it. Its link is above them.'])
            self._said('The known issues seen again: copied, for you to comment on by hand.')
            return None
        if how != 'key':
            self._said(left)
            return None
        whole = [line for issue, _, text in todo
                 for line in [f'Tracker issue {issue}:', '', *text.split('\n'), '']]
        while True:
            self.draw()
            picked = self.choose(
                f'Comment on the {len(todo)} tracker issue{"" if len(todo) == 1 else "s"} the '
                'runs saw again, listing their jobs? Anyone can read them.',
                ['Post them', 'Show each comment as it will be posted', 'Not now'], body=body)
            if picked != 1:
                break
            self.pager('The comments for the tracker issues', whole)
        if picked != 0:
            self._said(left)
            return None
        self.background(f'Commenting on {len(todo)} tracker issue{"" if len(todo) == 1 else "s"}',
                        'finish sightings post', kind='post')
        self._said('The known issues seen again: commented on, once for all the runs.')

    def _together_wiki(self, k, n, runs):
        """The runs' one section of the RADOS wiki: copied, for the person to paste in."""
        section = runs.wiki()
        page = runs.qa_review.wiki_page_name()
        got = self._step(k, n, f'the runs\' section of the RADOS wiki, page {page}, to paste '
                               'in', section.split('\n'), ['Copy it, then paste it in'])
        if got in ('stop', 'skip'):
            self._said('The wiki: left for now; W again copies the runs\' section.')
            return got
        copied = copy(section)
        self.pager('The runs\' section of the RADOS wiki', [
            (f'Copied with {copied}.' if copied else f'Copy it from {COPIED}.'),
            f'Paste it at {places.wiki()}/{page} (Edit), at the top of the runs, under '
            '"Summaries are ordered latest --> oldest.", or in place of the section of QA '
            f'tracker {runs.qa} if it already has one. The approvals that follow link to it.',
            '', *section.split('\n')])
        self._said('The wiki: the runs\' section is copied, ready to paste in.')

    def _together_approvals(self, k, n, runs):
        """"Rados approved" on each PR under test, once for all the runs, but those found
        to cause a failure in any of them."""
        text, rows, done = runs.approval()
        todo = [number for number, _, ok in rows if ok and number not in done]
        if not todo:
            return None
        how = self.keys('github')
        if how == 'hand':
            self.by_hand('The approval for the PRs', text, None, [
                'Post it as a comment on each of these PRs:',
                *[f'  {places.pull_url(number)}' for number in todo]])
            self._said('The PRs: the approval is copied, for you to post by hand.')
            return None
        if how != 'key':
            self._said('The PRs: left for now; W again approves them.')
            return None
        body = [f'The comment: {text}', ''] + [
            f'#{number}  {"posted before" if number in done else "approve" if ok else "leave out"}'
            f': {why}' for number, why, ok in rows]
        self.draw()
        many = f'{len(todo)} PR{"" if len(todo) == 1 else "s"}'
        picked = self.choose(f'Post the approval on the {many} marked approve, once for all the '
                             'runs? Anyone can read it. Paste the runs\' wiki section in first.',
                             [f'Post it on the {many}', 'Not now'], body=body)
        if picked != 0:
            self._said('The PRs: left for now; W again approves them.')
            return None
        self.background(f'Approving {many}', 'finish approvals post', kind='post')
        self._said('The PRs: approved, once for all the runs.')

    def _together_qa(self, k, n, runs):
        """The runs approved on their QA tracker, once."""
        qa, author, text, caused = runs.qa_approval()
        who = author[1] if author else 'its author'
        body = [f'{places.issues()}{qa}', f'The comment: {text}', 'Its status: QA Approved',
                f'Assigned back to: {who}', '',
                f'Once, for the {len(runs.reviews)} run{"" if len(runs.reviews) == 1 else "s"} '
                'finished together.'] + ([
                    '', 'An analysis found PRs under test caused failures: '
                        f'{", ".join("#" + c for c in caused)}.'] if caused else [])
        how = self.keys('tracker')
        if how == 'skip':
            self._said('The QA tracker: left for now; W again approves it.')
            return None
        if how == 'hand':
            self.by_hand('The approval for the QA tracker', text, f'{places.issues()}{qa}', [
                f'Post it as a comment, set its status to QA Approved, and assign it to {who}.'])
            self._said('The QA tracker: the approval is copied, for you to post by hand.')
            return None
        got = self._step(k, n, f'approve the runs on their QA tracker, issue {qa}', body,
                         [f'Approve them (comment, set QA Approved, assign it to {who})',
                          'Comment only'], posts=True)
        if got in ('stop', 'skip'):
            self._said('The QA tracker: left.')
            return got
        self.background('Approving the runs on their QA tracker',
                        'finish qa comment' if got == 'Comment only' else 'finish qa approve',
                        kind='post')
        self._said('The QA tracker: ' + ('commented on.' if got == 'Comment only' else
                                         f'approved, and assigned to {who}.'))

    def idle(self):
        """Wait, drawing, for what works in the background to finish, as a step that
        changes the records needs: any box its end shows is shown."""
        while self.bg:
            if self.bg['thread'].is_alive():
                done, total = self.progress()
                self.draw(busy=f'{SPINNER[self.tick % 4]} Waiting for '
                               f'{self.bg["title"].lower()} to finish' +
                               (f': {done} of {total}' if total else '') + '...')
                time.sleep(0.3)
            else:
                self.watch()

    def keys(self, where):
        """How the steps that post to where (tracker or github) are done: 'key', with
        the person's key; 'hand', by hand; or 'skip'. Without a key, asked once: to
        make one and give it, or to do them by hand, or to skip them."""
        known = self.wrapping['keys']
        if where in known:
            return known[where]
        from . import setup as setup_page
        from .sources import _token
        review = self.model.review
        if where == 'tracker':
            if review.tracker_key():
                known[where] = 'key'
                return 'key'
            title = f'Posting to {places.tracker_host()} needs your API key, and none is set'
            options = ['Make one now (shows how and opens the page; then paste it here)']
        else:
            self.draw(busy='Asking GitHub who you are...')
            if setup_page._gh_user() or _token():
                known[where] = 'key'
                return 'key'
            title = 'Posting to GitHub needs gh signed in, or a token, and you have neither'
            options = (['Sign gh in now (gh auth login)'] if shutil.which('gh') else []) + \
                ['Make a token now (shows how and opens the page; then paste it here)']
        options += ['Do these steps by hand (copies the text and opens the page)',
                    'Skip the steps that post there']
        while True:
            self.draw()
            picked = self.choose(title, options)
            label = options[picked] if picked is not None else options[-1]
            if label.startswith('Sign gh in'):
                self.outside(['gh', 'auth', 'login'], said='Signing gh in to GitHub with gh '
                             'auth login. Answer its questions.', pause=True)
                if setup_page._gh_user():
                    known[where] = 'key'
                    return 'key'
                self.flash = 'gh is not signed in.'
            elif label.startswith('Make'):
                if self.make_key('tracker_key' if where == 'tracker' else 'github_key'):
                    known[where] = 'key'
                    return 'key'
            else:
                known[where] = 'hand' if label.startswith('Do these') else 'skip'
                return known[where]

    def make_key(self, name):
        """Show how to make the key name (tracker_key or github_key), open its page,
        and take it: checked, and kept as the setup page keeps it. True if it was."""
        from . import setup as setup_page
        from .sources import github_user, tracker_user, use_github_key, use_tracker_key
        self.pager('How to make one', setup_page.HOWTO[name])
        url = setup_page.PAGES[name]
        opened = setup_page.open_page(url)
        key = self.ask(f'{"Opened" if opened else "Open"} {url}' +
                       ('' if opened else ' in your browser') + '. Paste the key here (it is '
                       'shown as dots), or nothing to go back:', secret=True)
        if not key:
            return False
        self.draw(busy='Checking it...')
        try:
            if name == 'tracker_key':
                who = tracker_user(key.strip())
            else:
                who, scopes = github_user(key.strip())
                if scopes is not None and not {'public_repo', 'repo'} & set(scopes):
                    self.flash = 'That token is read-only, so it cannot comment on PRs.'
                    return False
        except (OSError, KeyError, ValueError) as e:
            self.flash = f'The key was not accepted: {e}'
            return False
        page = setup_page.Setup()
        path = page.keep_key(name, key)
        page.set(name, path)
        page.save()
        settings = getattr(self.model.review.args, 'settings', None)
        if isinstance(settings, dict):
            settings[name] = path
        (use_tracker_key if name == 'tracker_key' else use_github_key)(key.strip())
        self.flash = f'Saved {who}\'s key to {path}; it will be used for every review.'
        return True

    def by_hand(self, title, text, url, how):
        """A step done by hand: text copied, url opened, if given, and how to finish
        it, with the text, shown."""
        from . import setup as setup_page
        copied = copy(text)
        opened = setup_page.open_page(url) if url else False
        self.pager(title, [
            (f'Copied with {copied}.' if copied else f'Copy it from {COPIED}.'),
            *([f'{"Opened" if opened else "Open"} {url}' + ('' if opened else
                                                            ' in your browser') + '.']
              if url else []), *how, '', *text.split('\n')])

    def by_hand_group(self, number, where):
        """A tracker issue for group number's new failure, or a comment on the PR that
        caused it, by hand: its draft copied, its page opened; then, for an issue, its
        number, to keep a record for it."""
        review = self.model.review
        rs = self.model.group(number)
        if where == 'tracker':
            subject, text = review.draft(rs, 'issue')
            self.by_hand(f'A tracker issue for group {number}', f'{subject}\n\n{text}',
                         f'{places.tracker()}/projects/{review.tracker_project()}/issues/new',
                         ['The first line is the subject; the description follows.'])
            self.idle()
            self.track_by_hand(number)
        else:
            pr = review.blamed_pr(rs[0])
            self.by_hand(f'A comment on PR #{pr}', review.draft(rs, 'pr', pr)[1],
                         places.pull_url(pr), [])

    def post_sightings(self):
        """I: a comment on each tracker issue the run saw again, with its jobs, all
        shown first, to post or leave."""
        review = self.model.review
        self.ask_resolved()
        found = review.sightings()
        news = {f[0] for f in review.sightings(news=True)}
        before = [f[0] for f in found if f[0] not in news and not f[4]]
        todo = [f for f in found if not f[4] and f[0] in news]
        if not todo:
            self.flash = ('Every tracker issue the run saw again already has its comment.'
                          if found else 'No group is placed in a tracker issue, other than '
                                        'any that a PR under test caused.')
            return
        if not review.tracker_key():
            self.flash = ('Commenting on the tracker needs your tracker API key. Press o, then '
                          'Tracker key, to enter one; it also explains how to make one.')
            return
        body = [f'#{issue}: group{"" if len(numbers) == 1 else "s"} '
                f'{", ".join(map(str, numbers))}, {text.count("/a/")} '
                f'job{"" if text.count("/a/") == 1 else "s"}'
                for issue, numbers, _, text, _ in todo]
        if len(todo) + len(before) < len(found):
            body.append(f'({len(found) - len(todo) - len(before)} already posted; '
                        'not posted again)')
        if before:
            body.append(f'(left out: {", ".join("#" + i for i in before)}. These were resolved '
                        'after the run began, so the run saw them before their fix.)')
        whole = [line for issue, numbers, _, text, _ in todo
                 for line in [f'Tracker issue {issue} (group'
                              f'{"" if len(numbers) == 1 else "s"} '
                              f'{", ".join(map(str, numbers))}):', '', *text.split('\n'), '']]
        while True:
            self.draw()
            picked = self.choose(
                f'Comment on the {len(todo)} tracker issue{"" if len(todo) == 1 else "s"} '
                'the run saw again, listing its jobs? Anyone can read them.',
                ['Post them', 'Show each comment as it will be posted', 'Not now'], body=body)
            if picked != 1:
                break
            self.pager('The comments for the tracker issues', whole)
        if picked == 0:
            self.background(f'Commenting on {len(todo)} tracker issue'
                            f'{"" if len(todo) == 1 else "s"}', 'sightings post', kind='post')

    def ask_resolved(self, review=None):
        """Ask the tracker, issue by issue, which of the tracker issues the run, or
        review's, saw again were resolved after it began (once a review), saying how far
        it has got: the tracker takes a while for each, and sightings asks of them all."""
        review = review or self.model.review
        todo = [i for i in review.seen_issues() if i not in getattr(review, '_resolved', {})]
        for k, issue in enumerate(todo, 1):
            self.draw(busy=f'Asking the tracker whether issue {issue} was resolved after the '
                           f'run began: {k} of {len(todo)}...')
            review.resolved_after_run(issue)

    def post_approvals(self):
        """P: "Rados approved" on each PR the run tests that it approves, the PRs and
        why shown first, to post or leave."""
        review = self.model.review
        try:
            text, rows = review.approval()
        except ValueError as e:
            self.flash = f'No approval: {e}.'
            return
        if not rows:
            self.flash = 'No PRs under test are known. Press p to see where they are looked for.'
            return
        done = review.approved()
        todo = [number for number, _, ok in rows if ok and number not in done]
        body = [f'The comment: {text}', ''] + [
            f'#{number}  {"posted before" if number in done else "approve" if ok else "leave out"}'
            f': {why}' for number, why, ok in rows]
        if not todo:
            self.pager('The PRs under test', body + ['', 'No PRs are left to approve.'])
            return
        picked = self.choose(
            f'Post the approval on the {len(todo)} PR{"" if len(todo) == 1 else "s"} marked '
            'approve? Anyone can read it. Paste the wiki section (w) in first.',
            [f'Post it on the {len(todo)} PR{"" if len(todo) == 1 else "s"}', 'Not now'],
            body=body)
        if picked == 0:
            self.background(f'Approving {len(todo)} PR{"" if len(todo) == 1 else "s"}',
                            'approvals post', kind='post')

    def not_kept_box(self, output):
        """For each change that approving did not keep: why, in a box, and what to do
        about it: have the analyst make it again for the library as it is now, see
        every check, reject it, or leave it for later."""
        review = self.model.review
        for job, lines in not_kept_by_job(output):
            path = next((p for p, h in review.waiting() if h.get('job') == job), None)
            if not path:
                continue
            if 'kept changing' in lines[0]:
                options = [(TRY_AGAIN, 'again')]
            elif 'may not be needed any more' in lines[0]:
                options = [(REJECT_NEEDLESS, 'reject'), (REVISE, 'revise')]
            else:
                options = [(REVISE, 'revise'), ('Reject it', 'reject')]
            options[1:1] = [(SHOW_CHECKS, 'show')]
            options.append((LATER, 'later'))
            while True:
                self.draw()
                picked = self.choose(f'Not kept: the change for {job}', [o for o, _ in options],
                                     body=lines)
                act = 'later' if picked is None else options[picked][1]
                if act != 'show':
                    break
                self.pager(f'The checks of the change for {job}, rerun',
                           [*lines, '', 'What the analyst found, and every check:', '', *output])
            if act == 'revise':
                # Its revision is asked about as a new change is.
                self.offered.discard(path)
                self.background(f'Revising the change for {job}', f'revise {job}',
                                kind='analyst', job=job.rpartition('/')[2])
            elif act == 'reject':
                approve.reject(path, review.args.cache)
                self.flash = (f'{job}: rejected and set aside in '
                              f'{approve.rejected(review.args.cache)}')
            elif act == 'again':
                number = next(n for n, (p, _) in enumerate(review.waiting(), 1) if p == path)
                self.background('Keeping 1 change', f'approve {number}', kind='approve')

    def offer_waiting(self):
        """As the review opens: offer to ask about the changes that wait for
        approval, such as those a review before made."""
        new = [path for path, _ in self.model.review.waiting() if path not in self.offered]
        if not new:
            return
        self.offered.update(new)
        n = len(new)
        self.draw()
        if self.confirm(f'The analyst made {n} change{"" if n == 1 else "s"} to the tree '
                        f'earlier, and {"it is" if n == 1 else "they are"} waiting for your '
                        f'approval. Review {"it" if n == 1 else "them"} now?'):
            self.approvals(new)
        else:
            self.flash = 'Press A when you are ready to review them.'

    def offer_changes(self):
        """Ask about the changes that wait for approval that the person was not asked
        about yet, as a lesson's is once it is done; True if there were some."""
        new = [path for path, _ in self.model.review.waiting() if path not in self.offered]
        if new:
            self.approvals(new)
        return bool(new)

    def work(self, title, line, job=None):
        """Ask the analyst, in the background, as the judge is asked: its answer
        comes into the lower pane, with the group's, or with job's, if it is for one
        job of a group."""
        self.background(title, line, kind='analyst', job=job)

    def background(self, title, line=None, kind='judge', load=None, job=None):
        """Do a command that asks an agent on its own thread, while the screen stays
        in use: the line above the keys says how far it has got, the lower pane shows
        what the agent is doing while the group it works on is selected, and each
        answer once it is given. kind is whose work it is: the judge's, the
        analyst's, or, with load(say) in place of a command, the triage's; job is
        the first job of the group it is for, if not the group chosen."""
        if self.bg and self.bg['thread'].is_alive():
            # One thing at a time in the background: this waits for what is there, and
            # its group, if it is for one, is marked as waiting.
            # A command for a job, by its id, as digest is, keeps its line.
            named = bool(job and {job, f'job:{job}'} & set((line or '').split()))
            number = self.number_in(line) if kind in ('judge', 'analyst') and not named else None
            self.queued.append({'title': title, 'line': line, 'kind': kind, 'load': load,
                                'job': job if named else self.first(number) if number else None,
                                **({'named': True} if named else {})})
            self.flash = f'{title}: waiting ({WAITING}) for {self.doing()} to finish, then it ' \
                         'will start.'
            return
        number = self.chosen()
        out = io.StringIO()

        def work():
            try:
                if load:
                    load(lambda said: print(said, file=out))
                else:
                    self.model.review.in_background(line, out)
            except Exception:
                out.write(traceback.format_exc())
            finally:
                self.model.review.go()

        self.model.review.go()

        self.bg = {'title': title, 'line': line, 'out': out, 'started': time.time(),
                   'done': 0, 'thread': threading.Thread(target=work, daemon=True),
                   'job': job or (self.first(number) if number else None), 'kind': kind,
                   # The jobs as triaged now: one triaged again meanwhile is given its
                   # answers once it is done.
                   'generation': getattr(self.model.review, 'generation', 0)}
        self.bg['thread'].start()

    def doing(self):
        """What is done in the background now, for a sentence."""
        now = self.bg['title']
        return now[0].lower() + now[1:]

    @staticmethod
    def number_in(line):
        """The group a command is for, by its number, as in learn 5; None if none."""
        words = (line or '').split()
        return int(words[1]) if len(words) > 1 and words[1].isdigit() else None

    def number_of(self, job_id):
        """The number of the group job_id is in now; None if it is in none."""
        return next((n for n, (_, rs) in self.model.numbered()
                     if any(r.job.id == job_id for r in rs)), None)

    def begin(self, task):
        """Begin what waited for the background: for a group, under its number now,
        as the groups may have been numbered anew while it waited."""
        title, line = task['title'], task['line']
        if task['job'] and not task.get('named'):
            number = self.number_of(task['job'])
            if not number:
                self.flash = (f'{title}: not started, because its job {task["job"]} is no '
                              'longer in any group.')
                return
            words = line.split(' ', 2)
            line = ' '.join([words[0], str(number), *words[2:]])
            title = re.sub(r'\bgroup \d+', f'group {number}', title)
        self.background(title, line, task['kind'], task['load'], job=task['job'])

    def unqueued(self):
        """What stopping the background does not begin of what waits for it, for the
        question: all that asks an agent."""
        titles = [t['title'] for t in self.queued if t['kind'] not in ('approve', 'post')]
        return (f' The work waiting for it will not be started either: '
                f'{", ".join(t[0].lower() + t[1:] for t in titles)}.' if titles else '')

    def unqueue(self):
        """Not begin what waits for the background and asks an agent: changes the
        person kept are still kept."""
        self.queued = [t for t in self.queued if t['kind'] in ('approve', 'post')]

    def waits(self, number):
        """What waits for the background to be done, of group number's: a line for the
        lower pane; None if nothing does."""
        if not (self.bg and number):
            return None
        job_id = self.first(number)
        task = next((t for t in self.queued if t['job'] == job_id), None)
        if task:
            return (f'{WAITING} {task["title"]} is waiting for {self.doing()} to finish, then it '
                    'will start. x stops both.')
        if number in self.waiting_for_ai():
            who = 'the judge' if self.bg['kind'] == 'judge' else 'the analyst'
            others = ', and watch\'s other runs,' if getattr(self.model.review, 'turns', None) \
                else ''
            return (f'{WAITING} This group is waiting for its turn with {who}. The groups '
                    f'before it{others} are being done first.')
        return None

    def working(self):
        """{job: what the agent has said about its group so far} for each group the
        agent in the background works on now: several, as judges at once are; {} if
        no agent works."""
        if not (self.bg and self.bg['thread'].is_alive()) or \
                self.bg['kind'] in ('triage', 'approve', 'post'):
            return {}
        at_once = getattr(self.model.review, 'at_work', None)
        if at_once is not None:
            return {job_id: list(said) for job_id, said in dict(at_once).items()}
        text = self.bg['out'].getvalue()
        # Of several groups one after the other, the one it says it has begun last.
        begun = list(re.finditer(r'^Group \d+ of \d+, job (\S+):$', text, re.M))
        job_id = begun[-1].group(1) if begun else self.bg['job']
        return {job_id: text[begun[-1].start() if begun else 0:].rstrip('\n').split('\n')} \
            if job_id else {}

    def queued_groups(self):
        """The numbers of the groups whose work waits for what the background does now."""
        jobs = {t['job'] for t in getattr(self, 'queued', ()) if t['job']}
        return {n for n in map(self.number_of, jobs) if n} if jobs else set()

    def waiting_for_ai(self):
        """The numbers of the groups that wait for a turn of the AI, or for the groups
        before them."""
        waiting = set(getattr(self.model.review, 'waiting_for_ai', ()) or ())
        return {n for n, (_, rs) in self.model.numbered()
                if any(r.job.id in waiting for r in rs)} if waiting else set()

    @staticmethod
    def turns(number, row, working, alone):
        """True if a row's marker turns: a group's, while an agent works on the group
        (working, the numbers of the groups busy() gives); a job's, listed under its
        group, only if it is the job an agent works on by itself (alone, as
        working_alone gives it), when one does, as a doubt about that job does."""
        if isinstance(row, str) and alone:
            return row in alone
        return bool(number and number in working)

    def working_alone(self):
        """The job the agent in the background works on by itself, as a doubt about one
        job of a group does (its command names job:<id>), in a set; empty if it works on
        a whole group, or nothing."""
        if not (self.bg and self.bg['thread'].is_alive()):
            return set()
        job = self.bg.get('job')
        return {job} if job and f'job:{job}' in (self.bg.get('line') or '').split() else set()

    def busy(self):
        """The numbers of the groups the agent in the background works on."""
        working = self.working()
        return {n for n, (_, rs) in self.model.numbered()
                if any(r.job.id in working for r in rs)}

    def working_job(self, number, working=None):
        """The job of group number that the agent in the background works on, or
        None; of working, as working() gives it, if given."""
        rs = self.model.group(number)
        if not rs:
            return None
        working = self.working() if working is None else working
        return next((r.job.id for r in rs if r.job.id in working), None)

    def at_work(self, number):
        """What the agent in the background has said about group number so far, while
        it works on it; None if it is not working on it."""
        working = self.working()
        job_id = self.working_job(number, working)
        return working[job_id] if job_id else None

    def working_on(self, number, writes=False):
        """Who is at work on group number, and on what, for the lower pane's title:
        what it writes, as it writes it, if it writes."""
        review = self.model.review
        agent = review.judge if self.bg['kind'] == 'judge' else review.analyst
        who = 'The judge' if self.bg['kind'] == 'judge' else 'The analyst'
        job_id = self.working_job(number)
        streams = any(getattr(a, 'streams', False) for a in getattr(agent, 'judges', [agent]))
        return (f' {who} ({readable(agent.name) if agent else "none"}) on group {number}, job '
                f'{job_id}: ' +
                ('what it writes, as it writes it ' if writes else
                 'what it is thinking and reading ' if streams or who != 'The judge'
                 else 'it gives its answer all at once when it is done '))

    def written(self, number):
        """What the judge has written about group number so far, as it is, as lines,
        while it works on it; None if it has written nothing."""
        writing = getattr(self.model.review, 'writing', None)
        rs = self.model.group(number) if writing else []
        if not rs:
            return None
        text = next((''.join(list(writing.get(r.job.id) or ())) for r in rs
                     if r.job.id in writing), '')
        return text.rstrip('\n').split('\n') if text.strip() else None

    def progress(self):
        """(the groups the judge has begun, of how many) in the background, as it
        says, or, of groups judged at once, those it has done; (0, 0) for one group.
        Of the triage: (the jobs triaged, of how many)."""
        if self.bg['kind'] == 'triage':
            session = self.model.review.session
            return len(session.results), len(session.jobs)
        out = self.bg['out'].getvalue()
        # Of comments or approvals posted: the one it is posting, of how many.
        posting = re.findall(r'^(?:Comment|Approval) (\d+) of (\d+):', out, re.M)
        if posting:
            return int(posting[-1][0]), int(posting[-1][1])
        found = re.findall(r'^Group (\d+) of (\d+)', out, re.M)
        if not found:
            return 0, 0
        at_once = getattr(self.model.review, 'at_work', None)
        begun, total = int(found[-1][0]), int(found[-1][1])
        return (begun - len(at_once) if at_once is not None else begun), total

    def watch(self):
        """While the judge works in the background: show each answer as it comes,
        and what it did once it is done."""
        done, _ = self.progress()
        working = frozenset(self.working())
        if (done, working) != (self.bg['done'], self.bg.get('working')):
            self.bg['done'], self.bg['working'] = done, working
            self.model.details.clear()
        if self.bg['thread'].is_alive():
            return
        bg, self.bg = self.bg, None
        self.model.details.clear()
        # It may have pushed what was kept here, or kept more.
        self.unpushed_seen = None
        self.finished(bg)
        queued = getattr(self, 'queued', None)
        if queued and not self.bg:
            self.begin(queued.pop(0))

    def finished(self, bg):
        """What the background work bg did, once it is done: what it found, or
        what to do next."""
        output = bg['out'].getvalue().rstrip('\n').split('\n')
        review = self.model.review
        if bg['kind'] != 'triage' and hasattr(review, 'catch_up') and \
                review.catch_up(bg.get('generation', getattr(review, 'generation', 0))):
            self.model.details.clear()
        if any(line.startswith(('error:', 'Traceback')) for line in output):
            self.pager(bg['title'], output)
            return
        if bg['kind'] == 'triage' and not self.model.review.session.triaged:
            self.pager(bg['title'], output)
            return
        skipped = getattr(self.model.review.session, 'skipped', [])
        if bg['kind'] == 'triage' and skipped:
            self.flash = (f'Triage stopped: {len(skipped)} jobs not triaged '
                          f'({", ".join(skipped)}); start the review again to triage them.')
            return
        if any(line.startswith('Stopped:') for line in output):
            self.flash = f'{bg["title"]}: stopped. {STOPPED}'
            return
        if any(line.startswith('error:') for line in output):
            self.pager(bg['title'], output)
            return
        if bg['kind'] == 'triage':
            # Then the judge, as the settings say: the run is triaged, judged, and then
            # learned from.
            self.suggest()
            return
        if bg['kind'] == 'post':
            self.flash = next((line for line in reversed(output) if line.startswith('Posted ')),
                              f'{bg["title"]}: done.')
            if any(' did not take it' in line for line in output):
                self.pager(bg['title'], output)
            return
        if (bg['line'] or '').split()[:1] == ['push']:
            self.pushed(bg, output)
            return
        if bg['kind'] == 'approve':
            self.flash = next((line for line in reversed(output) if line.startswith('Kept ')),
                              f'{bg["title"]}: done.')
            self.not_kept_box(output)
            return
        if (bg['line'] or '').startswith(('revise ', 'remake ')):
            # What came of it: a revision waits, or why none does.
            said = next((line for line in reversed(output) if ': revised' in line or
                         ': remade' in line or ': not remade' in line or
                         line.startswith(('Not revised', 'Not remade'))), None)
            if said and ('does not pass' in said or said.startswith(('Not revised',
                                                                     'Not remade'))):
                self.pager(bg['title'], output)
            self.flash = said or f'{bg["title"]}: done.'
            if 'waits for your approval' in (said or ''):
                self.offer_changes()
            return
        alone = sum(1 for line in output if share.ALONE in line)
        self.flash = f'{bg["title"]}: done. Its answers are in the lower pane, with each group.'
        if alone:
            # Lessons that settle a job, but teach the tool nothing for other runs.
            self.flash += (' One lesson settles its job only and teaches other runs nothing'
                           if alone == 1 else f' {alone} lessons settle their jobs only and '
                           'teach other runs nothing') + '. The lower pane says why.'
        if bg['kind'] == 'analyst' and (bg['line'] or '').split()[:1] in (['doubt'], ['digest']) \
                and bg.get('job') and self.model.review.response_lines(bg['job']):
            # The analyst's response, whatever it says, for the person who doubted.
            self.respond_box(bg['job'])
            return
        if bg['kind'] == 'analyst' and self.offer_changes():
            return
        if bg['line'] == 'judge all':
            self.suggest_learning()

    def pushed(self, bg, output):
        """Once push is done: what it did; and for each change it set aside, as it did
        not go onto the library without those dropped, or failed its checks there,
        the analyst asked to make it again, in the background, if there is one."""
        review = self.model.review
        said = next((line for line in output if line.startswith(
            ('Pushed ', 'Not pushed', 'Nothing to push', 'Set aside'))), f'{bg["title"]}: done.')
        again = [kept for _, kept in review.unapplied() if kept.get('job')]
        if again and getattr(review, 'analyst', None):
            for kept in again:
                self.background(f'Remaking the change for job {kept["job"]}',
                                f'remake {kept["sha"]}', kind='analyst', job=kept['job'])
            said += (f' The analyst is remaking the {_changes(len(again))} set aside, in '
                     'the background.')
        elif review.unapplied():
            self.pager(bg['title'], output)
        self.flash = said

    def suggest_learning(self):
        """Offer the analyst the groups it could learn from."""
        review = self.model.review
        todo = review.to_learn()
        if not (todo and review.analyst):
            return
        numbers = {id(rs[0]): n for n, (_, rs) in self.model.numbered()}
        which = ', '.join(str(numbers.get(id(rs[0]), '?')) for rs, _ in todo)
        groups = f'{len(todo)} group{"" if len(todo) == 1 else "s"}'
        self.draw()
        if self.asking(f'Learn from {groups} ({which}) with {readable(review.analyst.name)}? '
                       f'{self.most()}'):
            self.work(f'The analyst on {groups}', 'learn all')
        else:
            self.flash = (f'The analyst could learn from {groups} ({which}). Press l on one, or u '
                          'to be offered them all again.')

    def draw_chat(self, number, job_id, busy=None, live=None):
        """The discussion of a job: what the agents said about it before, then the
        conversation, the newest at the bottom, and the steps of a reply coming."""
        review = self.model.review
        self.clear()
        height, width = self.stdscr.getmaxyx()
        agent = readable(review.analyst.name) if review.analyst else 'the analyst'
        self.put(0, 0, f' Discussing group {number} (job {job_id}) with {agent} '.ljust(width),
                 self.colour('head') | curses.A_BOLD)
        lines = []
        for answer in review.state.answers.get(job_id, []):
            if answer['kind'] != 'discussion':
                lines += [f'From {answer["kind"]} ({answer["agent"]}), {answer["when"]}:',
                          *answer['lines'], '']
        if lines:
            lines.append('─' * 40)
        for talk in review.state.discussions.get(job_id, []):
            for turn in talk['turns']:
                lines += ['', f'{turn["who"]}:',
                          *[f'  {line}' for line in turn['text'].split('\n')]]
        if live:
            lines += ['', f'{agent} is working:', *live]
        shown = wrap(lines, width - 2)[-(height - 3):]
        for i, line in enumerate(shown):
            self.put(1 + i, 1, line, curses.A_BOLD if line.endswith(':') and
                     not line.startswith(' ') else curses.A_NORMAL)
        cost = f' {self.model.status()} '
        self.put(height - 2, max(0, width - len(cost) - 1), cost, self.colour('cost'))
        if busy:
            self.put(height - 1, 0, f' {busy} '.ljust(width), self.colour('foot'))
        self.refresh()

    def outside(self, argv, said=None, pause=False):
        """Run argv on this terminal, as the person's editor, or a program that asks
        questions, such as gh auth login, until it is done: said, if given, is printed
        first, and with pause, the person presses enter to come back. An error, if it
        did not start, or None."""
        failed = None
        curses.def_prog_mode()
        terminal(MOUSE_OFF)
        curses.endwin()
        try:
            if said:
                print(said, flush=True)
            run_through_interrupts(argv)
        except OSError as e:
            failed = f'error: {argv[0]} did not start: {e}'
        finally:
            if pause:
                try:
                    input('\nPress enter to go back: ')
                except EOFError:
                    pass
            curses.reset_prog_mode()
            if self.mouse_on:
                terminal(MOUSE_ON)
            curses.flushinp()
            self.stdscr.clear()
        return failed

    def edited(self, text):
        """text, as the person leaves it in their editor ($VISUAL, $EDITOR or vim);
        None if the editor did not start."""
        editor = os.environ.get('VISUAL') or os.environ.get('EDITOR') or 'vim'
        with tempfile.NamedTemporaryFile('w', suffix='.md', prefix='qa_triage-',
                                         delete=False) as f:
            f.write(text)
        try:
            failed = self.outside([*shlex.split(editor), f.name])
            if failed:
                self.pager('Editing it', [failed])
                return None
            with open(f.name) as kept:
                return kept.read()
        finally:
            os.unlink(f.name)

    def update_records(self, number, title=None, parts=None):
        """Tell the people who need to know about group number's failure, as the
        person chooses from a box, the recommended way first (see Review.ways): a
        comment on the PR that caused it, a comment on the tracker issue it is, or a
        new issue; or keep a record for an issue filed by hand. What is posted is
        shown first, whole, and posted only once the person says so: anyone can
        read it. parts, in place of number, in W's finish of several runs
        (finish_together): [(a run's review, its group's number, its results)] of a
        failure of several runs, told of once, with the jobs of every run, drafted by
        the first run's review and kept as posted in each run's."""
        poster = self.model.review
        if parts:
            review, rs = parts[0][0], batch.results(parts)
        else:
            review, rs = poster, self.model.group(number)
        ways = review.ways(rs)
        options = [w['says'] + (' (recommended)' if w['recommended'] else '') +
                   (f' (posted {w["posted"]})' if w['posted'] else '') for w in ways]
        options.append('Keep a record for a tracker issue you filed by hand, so the tree can '
                       'place jobs like these in it' +
                       ('' if review.explained(rs) else
                        ' (the tree does not explain it: the analyst is asked, which costs AI)'))
        # The run's other groups that are tracker issues too: all at once, as I does,
        # offered after this group's own ways while more than one is left to comment on,
        # and chosen at first where this group's comment would be.
        issues = 0
        if not parts and any(w['way'] == 'jobs' for w in ways):
            self.ask_resolved()
            issues = sum(1 for f in review.sightings(news=True) if not f[4])
        default = next((i for i, w in enumerate(ways) if w['recommended']), 0)
        if issues > 1:
            options.insert(len(ways), f'Comment on all {issues} tracker issues the run saw '
                                      'again at once, each with only its jobs as /a/ paths '
                                      '(I; W does it too, with the rest of the run\'s updates)')
            if ways[default]['way'] == 'jobs':
                default = len(ways)
        name = self.watching.name if self.watching else (lambda run: run)
        picked = self.choose(title or f'Update the records about group {number}', options,
                             default, body=[report.headline(rs[0])] +
                             ([spread(parts, name)] if parts else []))
        if picked is None:
            return
        if issues > 1 and picked == len(ways):
            self.post_sightings()
            return
        if picked == len(ways) + (1 if issues > 1 else 0):
            if parts:
                self.track_together(parts)
            else:
                self.track_by_hand(number)
            return
        way, n = ways[picked]['way'], ways[picked]['number']
        if way == 'pr' and not n:
            prs = list(review.under_test().items())
            got = self.choose('Comment on which PR under test?',
                              [f'#{pr}: {"; ".join(how)}' for pr, how in prs])
            if got is None:
                return
            n = prs[got][0]
        elif way == 'tracker' and not n:
            n = (self.ask('The number of the tracker issue:') or '').strip().lstrip('#')
            if not n.isdigit():
                self.flash = 'Nothing was posted: no tracker issue was given.'
                return
        where = {'pr': f'PR #{n}, on GitHub', 'tracker': f'tracker issue {n}',
                 'jobs': f'tracker issue {n}',
                 'issue': f'a new issue in {review.tracker_project()}'}[way]
        try:
            subject, text = review.draft(rs, way, n)
        except ValueError as e:
            self.pager('Update records', [f'error: {e}'])
            return
        while True:
            body = ([f'Subject: {subject}', ''] if subject else []) + text.split('\n')
            if way == 'issue':
                # Nothing is posted: the tracker's own form is opened, filled in.
                picked = self.choose(
                    f'Open the tracker\'s new-issue form for {where}, filled in with this? '
                    'You create the issue there.',
                    ['Open it in your browser (o)', 'Edit it first', 'Show everything',
                     'Copy the link and the whole description', 'Cancel'], 0, body=body,
                    keys={ord('o'): 0}, at_once=True)
                if picked == 3:
                    self.copy_issue(number, rs, subject, text)
                    continue
                if picked == 4:
                    picked = 3
                elif picked == 0:
                    self.open_issue(number, rs, subject, text, parts)
                    return
            else:
                picked = self.choose(f'Post this to {where}? Anyone can read it.',
                                     ['Post it', 'Edit it first', 'Show everything', 'Cancel'],
                                     3, body=body)
            if picked == 0:
                break
            if picked == 1:
                changed = self.edited('\n'.join(body))
                if changed is not None:
                    subject, text = parse_draft(changed, subject is not None)
            elif picked == 2:
                self.pager(f'To post to {where}', body)
            else:
                self.flash = 'Nothing was posted.'
                return
        job_id = None if parts else self.first(number)
        self.draw(busy=f'Posting it to {where}...')
        output = self.model.call(poster.post, rs, way, n, text, subject, 'product',
                                 [(each, its) for each, _, its in parts] if parts else None)
        if job_id:
            self.select(job_id)
        if any(line.startswith('error:') for line in output):
            self.pager(f'Posting to {where}', output)
        else:
            self.flash = output[-1] if output else 'Posted.'

    def copy_issue(self, number, rs, subject, text):
        """Copy the link of group number's new issue, and then its whole description, to
        the clipboard, saying so."""
        info = self.model.review.new_issue(rs, subject, text)
        if not info['link']:
            self.flash = ('A link cannot be made for this tracker: ' +
                          ('the description was copied.' if copy(info['description'])
                           else f'copy it from {COPIED}.'))
            return
        how = copy(info['link'])
        self.flash = (f'The link was copied with {how}. Its whole description is in the pager '
                      '("Show everything").' if how else f'Could not copy: it is in {COPIED}.')

    def open_issue(self, number, rs, subject, text, parts=None):
        """Open the tracker's new-issue form for group number's failure, filled in, in a
        browser; where the link had to cut the description, the whole is put on the
        clipboard first. Then say how to keep a record of the issue once it is created.
        parts, for the failure of several runs (see update_records), in place of
        number."""
        from . import setup as setup_page
        review = self.model.review
        info = review.new_issue(rs, subject, text)
        if not info['link']:
            copied = copy(f'{info["subject"]}\n\n{info["description"]}')
            self.pager('A new issue: no link can be made', [
                f'No link can be made for a {places.tracker_kind()} tracker. ' +
                (f'The subject and description were copied with {copied}.' if copied else
                 f'They are in {COPIED}.'),
                f'Create a new issue in {info["project"]} with them.', '',
                f'Subject: {info["subject"]}', '', *info['description'].split('\n')])
            return
        pasted = copy(info['description']) if info['cut'] else None
        opened = setup_page.open_page(info['link'])
        # With no browser here, the link is copied, unless the clipboard has the rest of
        # the description to paste: then it is only in the pager.
        kept = copy(info['link']) if not opened and not pasted else None
        if opened:
            for each, its in ([(each, its) for each, _, its in parts] if parts else
                              [(review, rs)]):
                self.model.call(each.mark_opened, its)
        if parts:
            # A record is kept for one run's group, which the tree then places the other
            # runs' jobs like these by.
            owner, group, its = parts[0]
            name = self.watching.name(owner.session.run) if self.watching else \
                owner.session.run
            how = [f'Keep the record in {name}, for its group {group}: the tree then places '
                   'the other runs\' jobs like these too.', *owner.record_how(its)]
        else:
            how = review.record_how(rs)
        self.pager('A new issue for the failure of the runs' if parts else
                   f'A new issue for group {number}', [
            *(['Opened the tracker\'s new-issue form in your browser, filled in. Nothing is '
               'made until you press Create there.'] if opened else
              ['No browser could be opened here: copy the link below into one. Nothing is '
               'made until you press Create there.' +
               (f' It was copied with {kept}.' if kept else '')]),
            *(['The description was too long for the link: the whole of it is on the '
               'clipboard. Paste it where the form says so.'] if pasted else []),
            '', *how, '', f'Link: {info["link"]}', '',
            f'Subject: {info["subject"]}', '', *info['description'].split('\n')])

    def track_by_hand(self, number):
        """Keep a record for a tracker issue the person filed by hand for group
        number's failure, if it passes the checks. Where the tree does not explain the
        failure, so that no record can be kept for it without the analyst, ask the
        analyst to place the group in the issue, if the person agrees: it costs AI."""
        review = self.model.review
        explained = review.explained(self.model.group(number))
        if explained and self.bg:
            self.flash = (f'{self.bg["title"]} is still working. You can keep a record once '
                          'it is done.')
            return
        issue = self.ask('The number of the tracker issue you filed for it:')
        if not issue:
            return
        issue = issue.strip().lstrip('#')
        if not issue.isdigit():
            self.flash = 'Give the number of the tracker issue: nothing was kept.'
            return
        if not explained:
            if not review.analyst:
                self.flash = ('The tree does not explain this failure, so a record for it '
                              'needs the analyst: choose one with o.')
            elif self.asking(f'The tree does not explain group {number}\'s failure, so a '
                             f'record for {issue} needs the analyst. Ask it to place the '
                             f'group in {issue}? {self.most(number)}'):
                self.work(f'The analyst placing group {number} in {issue}',
                          f'doubt {number} --says {issue} \'A person filed tracker issue '
                          f'{issue} for this failure by hand: place its jobs there.\'')
            return
        got = self.choose('What needs fixing?', ['product', 'test', 'infra'])
        if got is None:
            return
        job_id = self.first(number)
        output = self.model.command(f'track {number} {issue} {("product", "test", "infra")[got]}')
        self.select(job_id)
        self.pager(f'Tracking group {number} as {issue}', output)

    def track_together(self, parts):
        """Keep a record for a tracker issue the person filed by hand for a failure of
        several runs, parts (see update_records): from the first run's group, on its
        screen, as track_by_hand keeps one; the tree then places the other runs' jobs like
        these too."""
        owner, number, _ = parts[0]
        screen = self.watching.screens.get(owner.session.run) if self.watching else None
        if screen is None and owner is self.model.review:
            screen = self
        if screen is None:
            self.flash = 'Keep the record from the run\'s own screen: i on its group.'
            return
        screen.track_by_hand(number)

    def options(self):
        """The analyst for this review, or the setup page, from a box."""
        review = self.model.review
        analyst = readable(review.analyst.name) if review.analyst else 'none'
        changed = len(getattr(self, 'key_names', None) or {})
        picked = self.choose('Options', [
            f'The analyst for learn, doubt and talk in this review (now {analyst})',
            'The settings (the setup page, for the judge and everything else)',
            'The keys of this screen (now ' + (f'{changed} changed' if changed else
                                               'as they come') + ')',
            'Clean up: choose runs and leftovers to delete',
            'Clean up and exit: delete everything qa_triage keeps on this computer'])
        if picked == 0:
            self.pick_analyst('The analyst, for learn, doubt and talk:')
        elif picked == 1:
            self.configure()
        elif picked == 2:
            self.change_keys()
        elif picked == 3:
            from . import cleanscreen
            cleanscreen.clean_up(self)
        elif picked == 4:
            # The review ends; the command deletes everything once curses has gone.
            from . import cleanscreen
            self.leaving = cleanscreen.clean_up_and_exit(self)
            return 'quit' if self.leaving else None
        return None

    def talk(self, number):
        """Talk with the analyst about a group's first job in the analyst's own
        program, on this terminal, until the person leaves it; then check what it
        proposed."""
        review, job_id = self.model.review, self.first(number)
        name, program = review.analyst.name, review.analyst.program
        ready = review.program(job_id)
        if not ready:
            output = self.wait(f'Getting {name} ready on group {number}', f'ready {job_id}',
                               lambda busy, live: self.draw(busy=busy, live=live),
                               'it reads the evidence and says what it makes of it')
            ready = review.program(job_id)
            if not ready:
                self.pager('Getting it ready', output)
                return
        argv, workdir = ready
        found = review.approving()
        after = ('you are back in the review, and qa_triage checks its proposal against every '
                 'job already triaged and keeps it only if it passes' +
                 ('. Then it waits for your approval (qa_triage pending).' if found['approve'] else
                  ', and shares it at once.' if found['library'] else '.'))
        since = self.hand_over(argv, workdir, program,
                               ['', f'qa_triage: {program} on group {number} (job {job_id}), in '
                                    f'{workdir}.', ''] + approve.guidance(program, after))
        if since is None:
            return
        output = self.wait(f'Checking what {name} proposed on group {number}',
                           f'back {job_id} {since}',
                           lambda busy, live: self.draw(busy=busy, live=live),
                           'checking a proposal against the earlier runs takes a minute or two')
        self.select(job_id)
        if any(': proposed in' in line or line.startswith('error:') for line in output):
            # What the analyst proposed, and what the checks made of it, in full.
            self.pager('What it proposed', output)
        else:
            self.flash = output[-1] if output else 'Back from talking.'

    def hand_over(self, argv, workdir, program, said):
        """Leave the terminal to the analyst's own program, run in workdir, once the
        person has read said and starts it; back once they leave it. When it started,
        or None if it did not, as the screen then says."""
        since, failed, went = time.time(), None, True
        curses.def_prog_mode()
        terminal(MOUSE_OFF)
        curses.endwin()
        try:
            print('\n'.join(said), flush=True)
            try:
                went = not input(f'\nPress enter to start {program}, or q then enter to go back: '
                                 ).strip().lower().startswith('q')
            except EOFError:
                went = False
            since = time.time()
            if went:
                run_through_interrupts(argv, cwd=workdir,
                                       env=getattr(self.model.review.analyst, 'env',
                                                   lambda: None)())
        except OSError as e:
            failed = f'error: {program} did not start: {e}'
        finally:
            curses.reset_prog_mode()
            if self.mouse_on:
                terminal(MOUSE_ON)
            curses.flushinp()
            self.stdscr.clear()
        if failed:
            self.pager('Talking', [failed])
            return None
        if not went:
            self.flash = f'{program} was not started.'
            return None
        return since

    def respond_box(self, job_id):
        """The analyst's response to the person's doubt about job_id's group, in a box,
        whether it agrees with them or not: to accept it, to discuss it with the
        analyst, after which it gives its final answer, in the background, and the box
        shows that once it is done; to see all of it; to dismiss it; or to leave it."""
        review = self.model.review
        while True:
            found = review.response_lines(job_id)
            if not found:
                return
            lines, can = found
            latest, got = review.response_of(job_id)
            # Its change is asked about here, not again as a lesson's.
            self.offered.update(p for p in (got.get('held'), got.get('kept')) if p)
            name = readable(latest.get('agent') or 'the analyst')
            analyst = review.analyst
            program = getattr(analyst, 'program', None)
            # Only the analyst that responded, in its own session, can discuss it.
            talks = bool(analyst and analyst.name == latest.get('agent') and
                         latest.get('session') and getattr(analyst, 'resumes', False))
            number = self.number_of(job_id)
            choices = ([('accept', 'Accept it (keep its answer and any change it made; the change is '
                                   'checked again and pushed to the shared library)')]
                       if 'accept' in can else []) + \
                ([('discuss', f'Discuss it with {name}' + (f' in {program}' if program else
                                                            ' here') +
                   ' (when you leave, it gives its final answer)')] if talks else []) + \
                [('show', 'Show everything it found, and its change')] + \
                ([('dismiss', 'Dismiss it (keep nothing it made)')] if 'dismiss' in can else []) + \
                [('later', 'Leave it for now (press d on the group to see it again)' if can else
                  'Close')]
            self.draw()
            picked = self.choose(f'{name}\'s response to your doubt about group {number}',
                                 [text for _, text in choices], body=lines)
            kind = choices[picked][0] if picked is not None else 'later'
            if kind == 'show':
                self.pager(f'{name}\'s full response', review.response_whole(job_id))
                continue
            if kind == 'accept':
                self.background(f'Accepting {name}\'s response on group {number}',
                                f'accept {job_id}', kind='approve', job=job_id)
            elif kind == 'dismiss':
                output = self.model.command(f'dismiss {job_id}')
                self.flash = output[-1] if output else None
            elif kind == 'discuss':
                self.discuss_response(job_id)
            elif can:
                self.flash = 'Press d on the group to see its response again.'
            return

    def discuss_response(self, job_id):
        """Discuss the analyst's response to the person's doubt about job_id's group:
        in its own program, if it has one, going on from the doubt's session, or here;
        then ask it, in the background, for its final answer."""
        review = self.model.review
        name, program = readable(review.analyst.name), review.analyst.program
        number = self.number_of(job_id)
        output = self.wait(f'Getting {name} ready to discuss its response on group {number}',
                           f'ready {job_id} response',
                           lambda busy, live: self.draw(busy=busy, live=live),
                           'it summarises its conclusion in a few lines')
        if any(line.startswith(('error:', 'Traceback')) for line in output):
            self.pager('Getting it ready', output)
            return
        if program:
            ready = review.program(job_id)
            if not ready:
                self.pager('Getting it ready', output)
                return
            argv, workdir = ready
            since = self.hand_over(argv, workdir, program, [
                '', f'qa_triage: {program}, to discuss its response to your doubt about group '
                    f'{number} (job {job_id}), in {workdir}.', '',
                f'It continues from its response, with all the evidence it had. Ask it what you '
                'like, and tell',
                'it where you think it is wrong. It is told not to start a new analysis '
                'unless you ask.',
                f'When you leave {program}, {name} is asked once more for its final answer, '
                'including any change',
                'the discussion calls for. The answer is checked, and then you can accept '
                'it or not.'])
            if since is None:
                self.flash = (self.flash or '') + ' Press d on the group to see its response again.'
                return
        else:
            self.discuss(number, final=True)
        self.background(f'{name}\'s final answer on group {number}', f'digest {job_id}',
                        kind='analyst', job=job_id)

    def discuss(self, number, final=False):
        """Talk with the analyst about a group's first job here, until the person
        leaves: for an analyst with no program of its own. final, when they discuss
        its response to their doubt, after which it gives its final answer."""
        job_id = self.first(number)
        while True:
            self.draw_chat(number, job_id)
            message = self.ask_line(
                'You (enter sends; an empty line or escape leaves, and it then gives its final '
                'answer):' if final else
                'You (enter sends; /propose asks for a change to the records or the tree; an '
                'empty line or escape leaves):')
            if not message or not message.strip():
                break
            if message.strip().startswith('/propose') and not final:
                note = message.strip()[len('/propose'):].strip()
                line, hint = f'propose {job_id} {note}'.rstrip(), \
                    'a proposal is checked before it is kept, which can take a few minutes'
            else:
                line, hint = f'discuss {job_id} {message}', \
                    'a reply usually takes under two minutes'
            output = self.wait(f'The analyst on group {number}', line,
                               lambda busy, live: self.draw_chat(number, job_id, busy, live),
                               hint)
            if any(line.startswith('error:') for line in output):
                self.pager('The discussion', output)
        self.select(job_id)
        self.flash = ('The discussion is saved and shown in the lower pane; press enter to '
                      'see all of it.')

    def suggest(self):
        """Once the tree and the records have triaged the run: ask about the changes
        that wait for approval, then offer the judge for the groups they could not
        decide."""
        self.offer_waiting()
        review = self.model.review
        todo = len(review.unjudged())
        if not todo:
            return
        groups = f'{todo} group{"" if todo == 1 else "s"}'
        if not review.judge:
            self.flash = (f'The tree and the records could not decide {groups}, and there is '
                          'no judge. Set one with --judge or in your config file.')
            return
        self.draw()
        if self.settings.get('judge_on_open') or self.asking(
                f'{groups} not judged yet. Ask {readable(review.judge.name)} about '
                f'{"it" if todo == 1 else "them"} in the background? This costs AI.'):
            self.background(f'The judge on {groups}', 'judge all')
        else:
            self.flash = 'Press u to ask the judge about all of them, or j for one.'

    def again(self, number, kind, command, what):
        """Show what an agent answered about a group before, for nothing; or, if it
        was not asked, ask it, which costs."""
        if self.model.review.state.latest(self.first(number), kind):
            self.model.command(f'{command} {number}')
            self.flash = (f'{what} answered before; the answer is in the lower pane. '
                          f'Press {command[0].upper()} to ask again (costs AI).')
        elif kind == 'judge':
            # A judge's call costs little: asked for, it is made.
            self.background(f'The judge on group {number}', f'judge {number}')
        elif self.asking(f'Ask {what.lower()} about group {number}? {self.most(number)}'):
            self.work(f'{what} on group {number}', f'{command} {number}')

    def configure(self):
        """The setup page, over the review: what is saved there, the review takes up
        at once where it can."""
        # The setup page is built on this module's Screen.
        from . import setup
        page = setup.SetupScreen(self.stdscr, setup.Setup())
        try:
            page.run()
        finally:
            curses.curs_set(0)
        changed = page.setup.since()
        self.flash = self.model.review.take(changed)
        self.set_mouse(bool(self.settings.get('mouse', True)) if 'mouse' in changed
                       else self.mouse_on)
        if 'keys' in changed:
            self.keymap, self.key_names = keymap(self.settings.get('keys'))

    def change_keys(self):
        """Change the keys of this screen, in boxes, and save them as the keys setting
        of your config file, as the setup page does: the review uses them at once."""
        from . import setup
        chosen = self.edit_keys(self.settings.get('keys'))
        if chosen is None:
            self.flash = 'The keys are as they were.'
            return
        page = setup.Setup()
        page.set('keys', chosen)
        page.save()
        self.settings['keys'] = chosen
        self.keymap, self.key_names = keymap(chosen)
        self.flash = (f'Saved the keys to {page.path}' +
                      (f': {keys_now(chosen)}.' if chosen else ': all as they come.'))

    def edit_keys(self, chosen):
        """The keys setting, as the person changes it, from chosen, in boxes: {action:
        key} for each action whose key is not the one it comes with ({} for none);
        None if they leave it as it was. A key that another action has swaps with it,
        if they say so."""
        try:
            keys = config.review_keys(chosen)
        except ValueError:
            keys = dict(config.REVIEW_KEYS)
        actions, before, at, said = list(config.REVIEW_KEYS), dict(keys), 0, []
        width = max(len(action) for action in actions)
        while True:
            rows = [f'{action:<{width}}  {keys[action]:<9}' +
                    ('' if keys[action] == config.REVIEW_KEYS[action] else
                     f'(it comes as {config.REVIEW_KEYS[action]})') for action in actions]
            picked = self.choose('The keys of the review\'s list: choose one to change it',
                                 rows + ['Every key as it comes', 'Done'], at, body=said,
                                 hint=' ↑↓ to move, enter to change the key chosen, escape '
                                      'when done ')
            said = []
            if picked is None or picked == len(rows) + 1:
                break
            at = picked
            if picked == len(rows):
                keys = dict(config.REVIEW_KEYS)
                continue
            action = actions[picked]
            code = self.press(f'Press the key for {action}, now {keys[action]}: a letter, a '
                              'digit or a symbol, or enter, space, tab, backspace or delete.')
            key = None if code is None else key_name(code)
            if code is not None and key is None:
                said = [f'{unnamed(code)} cannot be a key here: {action} still has '
                        f'{keys[action]}.']
            other = next((a for a, k in keys.items() if k == key and a != action), None)
            if key is None or other and not self.confirm(
                    f'{key} is the key for {other}. Give {other} {keys[action]} instead, '
                    f'and {action} {key}?'):
                continue
            if other:
                keys[other] = keys[action]
            keys[action] = key
        if keys == before:
            return None
        return {a: k for a, k in keys.items() if k != config.REVIEW_KEYS[a]}

    def press(self, question):
        """The code of the key the person presses, in a box that asks question; None
        for escape."""
        w = min(self.stdscr.getmaxyx()[1] - 2, DIALOG_WIDTH)
        heading = wrap([question], w - 4)
        box, _, _ = self.dialog(len(heading) + 3, w)
        h, w = box.getmaxyx()
        try:
            box.erase()
            box.border()
            with contextlib.suppress(curses.error):
                for i, line in enumerate(heading[:max(1, h - 2)]):
                    box.addnstr(1 + i, 2, line, w - 4, curses.A_BOLD)
                box.addnstr(h - 1, 2, ' escape to cancel ', w - 4)
            box.refresh()
            while True:
                key = self.key(box)
                if key == 27:
                    return None
                if key not in (-1, curses.KEY_MOUSE, curses.KEY_RESIZE):
                    return key
        finally:
            del box
            self.stdscr.touchwin()
            self.stdscr.refresh()

    def most(self, n=None):
        """What one lesson of the analyst's may cost at most, for the question that
        asks before it spends (Review.lesson_cost), for group n if given."""
        return self.model.review.lesson_cost(self.model.group(n) if n else None)

    # The keys.

    def run(self, load=None):
        """Until the person quits; with load(say), which triages the run into the
        review, in the background first."""
        self.start(load)
        while True:
            self.draw()
            # While the judge works in the background, the screen keeps up with it.
            self.stdscr.timeout(500 if self.bg or self.side_reading() else -1)
            key = self.key()
            self.stdscr.timeout(-1)
            if self.handle(key) == 'quit':
                return self.leaving

    def start(self, load=None):
        """As the screen opens: triage the run into the review with load(say), in the
        background, if given; else offer what to do next."""
        if load:
            self.background('Triaging the run', kind='triage', load=load)
        else:
            self.suggest()

    def handle(self, key):
        """Do what key says: 'quit' if the person quits, else None. Background work
        that is done is taken up first."""
        if self.bg:
            self.watch()
        if key == -1:
            return None
        self.flash = None
        selected = self.kept
        if self.selecting(key) or key == 27 and selected:
            return None
        # The key the action has by default, for the key the keys setting gives it.
        pressed, key = key, getattr(self, 'keymap', {}).get(key, key)
        if key is None:
            default = next(k for k in config.REVIEW_KEYS.values() if pressed in key_codes(k))
            action = next(a for a, k in config.REVIEW_KEYS.items() if k == default)
            self.flash = (f'{default} does nothing here now: your keys setting gives {action} '
                          f'the key {self.label(default)}.')
            return None
        if key == ord('x'):
            if not self.bg:
                self.flash = 'No agent is working. Press x to stop one while it is.'
            elif self.bg['kind'] == 'triage':
                session = self.model.review.session
                if session.stop.is_set():
                    self.flash = 'The triage is stopping.'
                elif self.confirm('Stop the triage? The jobs triaged so far stay. The '
                                  'rest (for example, jobs whose logs take long to read) '
                                  'are left, and triaged when you start the review again.' +
                                  self.unqueued()):
                    session.stop.set()
                    self.unqueue()
            elif self.bg.get('stopping'):
                self.flash = f'{self.bg["title"]} is stopping; it will stop at its next step.'
            elif self.confirm(f'Stop {self.doing()}? {STOPPING}{self.unqueued()}'):
                self.model.review.stop()
                self.unqueue()
                # The status line says so until it has stopped.
                self.bg['stopping'] = True
            return None
        if self.bg and (key in BUSY or key == ord('r') and self.bg['kind'] == 'triage'):
            done, total = self.progress()
            action = dict(FREE_KEYS + AI_KEYS).get(chr(key), chr(key))
            self.flash = (f'{self.bg["title"]}: still in progress' +
                          (f' ({done} of {total})' if total else '') +
                          f'. You can use {action} ({self.label(chr(key))}) once it is done.')
            return None
        count = len([k for _, _, k in self.model.entries() if k is not None])
        height = self.stdscr.getmaxyx()[0]
        step = max(1, (height - 4) // 2 - 1)
        moves = {curses.KEY_DOWN: 1, curses.KEY_UP: -1, curses.KEY_NPAGE: step,
                 curses.KEY_PPAGE: -step, curses.KEY_HOME: -count, curses.KEY_END: count}
        if key == 9:
            # The list, the lower pane, and the tracker pane if it is shown, in turn.
            panes = ['list', 'pane'] + (['side'] if self.side_shown(self.stdscr.getmaxyx()[1])
                                        else [])
            self.focus = panes[(panes.index(self.focus) + 1) % len(panes)] \
                if self.focus in panes else 'list'
            return None
        if key == 27:
            self.focus = 'list'
            return None
        if key in (curses.KEY_SR, curses.KEY_SF):
            self.scroll_pane(-1 if key == curses.KEY_SR else 1)
            return None
        if key in moves and self.focus == 'side':
            page = max(1, getattr(self, 'side_rows', 1) - 1)
            self.scroll_side({curses.KEY_DOWN: 1, curses.KEY_UP: -1, curses.KEY_NPAGE: page,
                              curses.KEY_PPAGE: -page, curses.KEY_HOME: -1 << 30,
                              curses.KEY_END: 1 << 30}[key])
            return None
        if key in moves and self.focus == 'pane':
            page = max(1, self.pane_room - 1)
            self.scroll_pane({curses.KEY_DOWN: 1, curses.KEY_UP: -1, curses.KEY_NPAGE: page,
                              curses.KEY_PPAGE: -page, curses.KEY_HOME: -1 << 30,
                              curses.KEY_END: 1 << 30}[key])
            return None
        if key in moves:
            self.model.selected = max(0, min(count - 1, self.model.selected + moves[key]))
            return None
        if key == curses.KEY_MOUSE:
            if self.resize():
                return None
            x = getattr(getattr(self, 'event', None), 'x', -1)
            what, y = self.mouse()
            side = getattr(self, 'side_at', None)
            if side and x > side[0] and side[1] <= y < side[2]:
                # In the tracker pane: the wheel scrolls it, and a click goes into it.
                if what in ('up', 'down'):
                    self.scroll_side(-WHEEL if what == 'up' else WHEEL)
                elif what in ('click', 'double', 'triple'):
                    self.focus = 'side'
                return None
            in_pane = self.pane_at[0] <= y < self.pane_at[1]
            if what in ('up', 'down') and in_pane:
                self.scroll_pane(-WHEEL if what == 'up' else WHEEL)
            elif what in ('up', 'down') and y in self.rows_at:
                self.model.selected = max(0, min(count - 1, self.model.selected +
                                                 (-1 if what == 'up' else 1)))
            elif what in ('click', 'double', 'triple') and self.rows_at.get(y):
                keys = [k for _, _, k in self.model.entries() if k is not None]
                self.model.selected, self.focus = keys.index(self.rows_at[y]), 'list'
            elif what in ('click', 'double', 'triple') and in_pane:
                self.focus = 'pane'
            elif what in ('click', 'double', 'triple') and 0 < y < self.pane_at[0]:
                # Anywhere else in the list, a heading or below its rows, chooses it.
                self.focus = 'list'
            return None
        if key == curses.KEY_RESIZE or key == 12:
            self.stdscr.clear()
            return None
        n = self.chosen()
        if key == ord('q'):
            # The report is written as it is now; an agent in the background stops.
            if self.bg:
                self.model.review.stop()
            return 'quit'
        elif key == ord('?'):
            self.pager('Help', self.keys_said() + HELP.split('\n'))
        elif key in (10, 13, curses.KEY_ENTER) and n:
            self.pager(self.title_of(self.chosen_key()), self.model.detail(self.chosen_key()))
        elif key == ord('v') and n:
            self.walkthrough()
        elif key == ord('h'):
            # The command makes the lower pane be shown again, as it now says.
            self.model.command('history')
            self.flash = ('History on: the lower pane also shows what the agents said before, '
                          'and what the tree and the records found. Press h to hide them again.'
                          if self.model.review.history else
                          'History off: the lower pane shows the latest explanation, or what the '
                          'tree and the records found where no agent has explained the group. '
                          'Press h to show the history.')
        elif key == ord('s'):
            self.sort()
        elif key == ord('i') and n:
            self.update_records(n)
        elif key in (ord('+'), ord('-')) and n and self.model.order == 'groups':
            # + shows the group's jobs, or, as it always has, hides them again; - hides them.
            first = self.model.group(n)[0].job.id
            if first in self.model.expanded:
                self.model.expanded.discard(first)
                self.select(first)
            elif key == ord('+'):
                self.model.expanded.add(first)
        elif key == ord(' ') and n:
            group, review = self.model.group(n), self.model.review
            chosen = self.chosen_key()
            # The job's own row ticks the job; the group's, every job of it.
            rs = [r for r in group if r.job.id == chosen] if isinstance(chosen, str) else group
            agreed = not review.agreed(rs)
            review.agree(rs, agreed)
            left = len(review.unagreed())
            done = sum(1 for r in group if review.agreed([r]))
            what = f'Job {chosen}' if isinstance(chosen, str) else f'Group {n}'
            suspect = self.suspected_group(n)
            said = ('agreed' if agreed else 'not agreed') if not suspect else \
                (f'not caused by {suspect[0]}, so it stays {suspect[2]}, and the wiki lists '
                 f'{suspect[0]} as unrelated' if agreed else
                 f'back to possibly caused by {suspect[0]}')
            self.flash = (f'{what}: {said}' +
                          (f' (group {n}: {done} of {len(group)} jobs)'
                           if isinstance(chosen, str) else '') +
                          f'; {left} group{"" if left == 1 else "s"} not agreed yet' +
                          ('.' if left else '. Press W to wrap the run up.'))
        elif key == ord('W'):
            self.finish()
        elif key == ord('I'):
            self.post_sightings()
        elif key == ord('P'):
            self.post_approvals()
        elif key == ord('T'):
            self.side_on = not getattr(self, 'side_on', False)
            layout(self.cache(), tracker=self.side_on)
            width = self.stdscr.getmaxyx()[1]
            if not self.side_on:
                self.focus = 'list' if self.focus == 'side' else self.focus
                self.flash = 'The tracker pane is hidden. Press T to show it again.'
            elif width < trackerpane.WIDTH:
                self.flash = (f'The tracker pane needs a terminal at least {trackerpane.WIDTH} '
                              f'columns wide; this is {width}. It shows once there is room. '
                              'Press T to hide it.')
            else:
                self.flash = ('The tracker pane is on the right: tab moves into it, and the keys '
                              'and the wheel scroll it. Press T to hide it.')
        elif key == ord('y') and self.focus == 'side' and getattr(self, 'side_lines', None):
            how = copy('\n'.join(text for text, _, _ in self.side_lines))
            self.flash = (f'Copied the tracker pane to the clipboard with {how}.' if how else
                          f'Could not copy to the clipboard. The text is in {COPIED}.')
        elif key == ord('y') and n:
            how = copy('\n'.join(self.model.detail(self.chosen_key())))
            self.flash = (f'Copied the lower pane, {self.title_of(self.chosen_key()).lower()}, '
                          f'to the clipboard with {how}.'
                          if how else f'Could not copy to the clipboard. The text is in {COPIED}.')
        elif key == ord('m'):
            self.set_mouse(not self.mouse_on)
            self.flash = ('The mouse is on: the wheel scrolls, a click chooses, and a drag '
                          'selects and copies. Press m to turn it off.' if self.mouse_on else
                          'The mouse is off: the terminal selects text as usual. Press m to '
                          'turn it on again.')
        elif key == ord('w'):
            self.pager('The run\'s section for the RADOS wiki', self.model.command('wiki'))
        elif key == ord('p'):
            self.draw(busy='Asking GitHub for the titles of the PRs under test...')
            self.pager('The PRs under test', self.model.command('prs'))
        elif key == ord('c'):
            self.pager('Draft comment for the QA tracker', self.model.command('comment'))
        elif key == ord('r'):
            output = self.wait('Triaging again', 'retriage',
                               lambda busy, live: self.draw(busy=busy, live=live),
                               'using the records and the tree as they are now; no AI',
                               stops=False)
            self.pager('Triaged again', output)
        elif key == ord('f') and n:
            glob = self.ask('Files matching (empty for the top-level files and the '
                            'daemons\' logs):')
            if glob is not None:
                self.pager(f'Files of group {n}', self.model.command(f'files {n} {glob}'))
        elif key == ord('j') and n:
            self.again(n, 'judge', 'judge', 'The judge')
        elif key == ord('l') and n:
            self.again(n, 'lesson', 'learn', 'The analyst')
        elif key == ord('u'):
            todo = len(self.model.review.unjudged())
            groups = f'{todo} group{"" if todo == 1 else "s"}'
            if not todo:
                # All judged: what the analyst could learn from them.
                self.suggest_learning()
                self.flash = self.flash or 'Every group has been judged.'
            elif any(t['line'] == 'judge all' for t in
                     ([self.bg] if self.bg else []) + self.queued):
                self.flash = 'The judge is already being asked about every group not yet judged.'
            else:
                self.background(f'The judge on {groups}', 'judge all')
        elif key == ord('J') and n:
            self.background(f'The judge on group {n}', f'judge {n} again')
        elif key == ord('L') and n:
            if self.asking(f'Ask the analyst to learn from group {n} again? {self.most(n)}'):
                self.work(f'The analyst on group {n}', f'learn {n} again')
        elif key == ord('t') and n:
            if self.pick_analyst(f'Talk about group {n} with (what you say costs AI):') is None:
                self.flash = 'Not asked: nothing was spent.'
            elif self.model.review.analyst.program:
                self.talk(n)
            else:
                self.discuss(n)
        elif key == ord('A'):
            self.approve_or_push()
        elif key == ord('o'):
            if self.options() == 'quit':
                return 'quit'
        elif key == ord('d') and n:
            # A job's own row doubts that job alone; the group's, its first job.
            chosen = self.chosen_key()
            job = chosen if isinstance(chosen, str) else None
            which = f'job {job} of group {n}' if job else f'group {n}'
            if (self.model.review.response_lines(job or self.first(n)) or (None, None))[1]:
                # The response to the doubt before waits for the person.
                self.respond_box(job or self.first(n))
                return None
            settled = self.model.review.settlement(job or self.first(n))
            why = self.ask((f'{settled} ' if settled else '') +
                           f'Why do you doubt the result of {which}?')
            if not why or not why.strip():
                self.flash = 'No doubt given; nothing was asked.'
                return None
            says = self.ask('What do you think the job is? A tracker number (the '
                            'analyst must then place it there), new, or empty to let the '
                            'analyst find out:')
            if says is None:
                self.flash = 'No doubt given; nothing was asked.'
                return None
            if self.asking(f'Ask the analyst about {which}? {self.most(n)}'):
                quoted = why.replace("'", "'\"'\"'")
                self.work(f'The analyst on a doubt about {which}',
                          f'doubt {f"job:{job}" if job else n} ' +
                          (f'--says {says} ' if says.strip() else '') + f"'{quoted}'",
                          job=job)


# watch's screen: the pane down its left, and what is beside it.

# The columns of the pane, unless the person dragged its edge; the fewest it keeps,
# and the fewest it leaves beside it.
PANE, PANE_LEAST, BESIDE_LEAST = 34, 18, 50
# The keys of watch's summary, and what watch adds to a run's: wherever the keys are.
SUMMARY_KEYS = (('↑↓', 'select'), ('enter', 'details'), ('→', 'its run'), ('←', 'the runs'),
                ('F', 'find runs'), ('D', 'dates'), ('R', 'runs pane'), ('y', 'copy'),
                ('m', 'mouse'), ('?', 'help'), ('q', 'quit'))
RUN_KEYS = (('X', 'ignore run'), ('R', 'runs pane'))
WATCH_HELP = """watch

Down the left is a pane. At the top is the summary of the runs, with each run
below it, newest first. At the bottom is F, to find the runs again: the suite's
runs of the base branch, and of the QA batches for it, between the dates (by
default the last week; D changes them). Each run shows how far its triage has
got (the tree and the records, no AI), then how many of its jobs failed or
died: with ✓ once you agreed with every group, or ignored if you ignored it.

  ←, →      switch between the pane and what is beside it. In the pane, ↑↓
            choose, enter or → goes to the one chosen, and x leaves a run out
            of the watch
  [ ]       the run before, or after, the one shown
  X         ignore the run shown, as not valid: its failures leave the summary,
            W no longer waits for it, and none of its jobs are posted. X again
            counts it again. The run's review remembers it
  W         in a review of runs: finish the runs of the QA tracker together,
            on the summary or in a run (see below)
  R         hide the pane, for the run beside it to have the whole screen, or
            show it again. The screen remembers it
  F         find the runs again, between the dates. Runs that fall outside the
            dates leave the pane, and new ones are added and triaged. If you
            started with --prs, the runs found are those of the PRs, in any
            suite (see qa_triage watch --help), and the pane shows under each
            run how it is known to test them
  D         set the dates of the runs to find: from a date, or a number of days
            back, until a date, or today. The runs are then found again
  q         quit

A review of all the runs of a branch or a QA tracker issue (qa_triage review
<branch or issue>, then a) takes the runs of one suite: rados, unless you give
--suite. The pane lists the others under the runs, as left out, with why.
W, in a run or on the summary, finishes the runs of the QA tracker together,
once every run that is not ignored is done (you agreed with every group); until
then it says which runs are left, and what each still needs, as the summary
does. First it names the runs it finishes, and those ignored, which are left
out: go back to change them, with X. Then it goes through the steps of a run's
W (? in a run lists them), each once for all the runs: one comment on each
known tracker issue they saw again, listing the /a/ paths of every run's jobs;
one new tracker issue for each new failure, with its jobs of every run, even
those a later run passed; one comment on each PR found to cause a failure; one
section of the RADOS wiki, headed by the QA tracker, each failure with its jobs
of every run; "Rados approved" on each PR under test, once, but those found to
cause a failure in any run; and the QA tracker approved, once. An ignored run's
jobs are in none of it. What a run's own W posted before is not posted again,
and what this posts is kept as posted for every run, so that no W posts it
twice. With the runs of several QA trackers, press W in a run of the one to
finish. In the watchers' watch (no --review), W finishes each run alone.

The summary lists the failures of every run together, the commonest first: those
in the most runs, then those with the most jobs. Each is a known problem, one
seen again after its fix, a new one the tree explains (which needs a tracker
issue filed), or one for you to look into. It also shows whether the base
branch's runs have it too. enter shows a failure's runs, jobs and explanation.
→ goes to it in the newest run that has it, where every key of the review works
on it: j and l ask the judge and the analyst.

Each run is its own review, with all its keys; press ? there to list them. The
pane shows the PRs the chosen run tests, from its QA tracker and its branch, and
p in the run lists them with their titles. The runs share the AI: the judge
takes so many turns at once (judges_at_once) and the analyst so many
(lessons_at_once), for all the runs together. A group waiting for a turn is
marked …, where a group being worked on shows a spinner, and a run whose agent
is working shows AI.

The mouse: click in the pane to choose, and use the wheel to move through it.
Drag the pane's right edge to make it wider or narrower, and the line under a
list to give the list more or fewer rows. The review remembers both."""


class SummaryModel:
    """What watch's summary shows: the failures of every run together, the commonest
    first, and the details of each."""

    def __init__(self, watching):
        self.watching = watching
        self.review = None
        self.selected = 0
        self.details = {}

    def failures(self):
        """Those of the tree's and the records' that are not the test infrastructure's
        first, then those that are; of the runs not ignored."""
        results = [r for review in list(self.watching.reviews.values())
                   if not review.ignored() for r in list(review.results)]
        found = watch.combine(results)
        return [f for f in found if not f.infra] + [f for f in found if f.infra]

    def detail(self, f):
        """A failure's runs, jobs and explanation, and its first job as the tree and the
        records found it."""
        key = (f.key, len(f.results))
        if key not in self.details:
            r, base = f.first, self.watching.base
            kind = watch.KINDS[f.kind]
            lines = [f'{f.label}: {f.title}' if f.problem else f'{f.label}: {report.what(r)}',
                     '', f'{kind[0].upper()}{kind[1:]}; {watch.where(f, base)}.']
            if f.problem:
                lines.append(f'Its tracker: {r.problem.tracker}')
            lines += ['', f'{len(f.results)} job{"" if len(f.results) == 1 else "s"} in '
                          f'{len(f.runs)} run{"" if len(f.runs) == 1 else "s"}:']
            for run in f.runs:
                ids = ', '.join(o.job.id for o in f.results if o.job.run == run)
                lines.append(f'  {watch.short_name(run)}: {ids}   ({run})')
            screen = self.watching.screens.get(r.job.run)
            lines += ['', f'Its job {r.job.path}, as the tree and the records found it:', '']
            lines += screen.model.command(f'show {r.job.id}') if screen else \
                report.decisions(r)
            self.details[key] = lines
        return self.details[key]

    def status(self):
        return ''


class Summary(Screen):
    """watch's summary: the failures of every run together, the commonest first, above
    the details of the one chosen."""

    def __init__(self, stdscr, model, watching):
        # Before Screen's own: it reads cache(), which is the watching's.
        self.watching = watching
        super().__init__(stdscr, model)
        self.listed, self.held_key = [], None

    def cache(self):
        return self.watching.cache

    def waiting_count(self):
        return approve.count_waiting(self.watching.cache) if self.watching.cache else 0

    def unpushed(self):
        library = self.watching.library
        return share.unpushed(library) if library and share.root(library) else []

    def chosen_failure(self):
        return self.listed[self.model.selected] if self.listed else None

    def key_at(self, n):
        return self.listed[n].key if 0 <= n < len(self.listed) else None

    def draw(self, busy=None, live=None):
        self.clear()
        height, width = self.stdscr.getmaxyx()
        watching = self.watching
        self.listed = self.model.failures()
        if self.held_key:
            # The failure the person chose stays chosen as the runs add to the list.
            keys = [f.key for f in self.listed]
            if self.held_key in keys:
                self.model.selected = keys.index(self.held_key)
        self.model.selected = max(0, min(self.model.selected, len(self.listed) - 1))
        chosen = self.chosen_failure()
        runs = [run for run in watching.runs if not watching.ignored(run)]
        left = [run for run in runs if not watching.triaged(run)]
        self.put(0, 0, f' qa_triage watch  The commonest failures of {len(runs)} run'
                       f'{"" if len(runs) == 1 else "s"} '.ljust(width),
                 self.colour('head') | curses.A_BOLD)
        jobs = sum(len(f.results) for f in self.listed)
        self.put(1, 0, f' {jobs} failed or dead jobs, {len(self.listed)} failures, the '
                       'commonest first' +
                       (f'; {len(left)} run{"" if len(left) == 1 else "s"} still being '
                        'triaged' if left else '') + '.')
        # Under it, what the review of the runs waits for, and the runs it leaves out.
        notes = [line for line in wrap(watching.notes(), width - 2) if line][:4]
        for i, line in enumerate(notes):
            self.put(2 + i, 1, line)
        head = self.list_top = 2 + len(notes)
        foot = self.footer(width, SUMMARY_KEYS[:-2] + (('W', 'done'),) + SUMMARY_KEYS[-2:]
                           if watching.state.get('review') else SUMMARY_KEYS, ())
        status = height - len(foot) - 1
        if not hasattr(self, 'list_rows'):
            self.list_rows = layout(self.cache()).get('list_rows')
        list_height = max(LIST_ROWS, min(self.list_rows or (status - head - 1) // 2,
                                         status - head - 4))
        at = self.model.selected
        if at < self.top:
            self.top = at
        elif at >= self.top + list_height:
            self.top = at - list_height + 1
        self.top = max(0, min(self.top, len(self.listed) - list_height))
        self.rows_at = {}
        for i, f in enumerate(self.listed[self.top:self.top + list_height]):
            n, y = self.top + i, head + i
            self.rows_at[y] = n + 1
            runs, jobs = len(f.runs), len(f.results)
            text = (f'{n + 1:>3} {f.label + (" (infra)" if f.infra else ""):<17} '
                    f'{runs:>2} run{"s" if runs != 1 else " "} '
                    f'{jobs:>4} job{"s" if jobs != 1 else " "}  {f.title}')
            if n == self.model.selected:
                self.put(y, 0, f'>{text}'.ljust(width), curses.A_REVERSE)
            else:
                self.put(y, 0, f' {text}', self.colour('sure' if f.kind == 'known' else
                                                       'unsure'))
        if not self.listed:
            self.put(head + 1, 2, 'No failures yet; the runs are being triaged.' if left else
                     f'No failures. Press F to find the runs of {watch.said(watching.state)} '
                     'again.')
        y = self.divider_at = head + list_height
        room = max(1, status - y - 1)
        self.pane_at, self.pane_room = (y + 1, y + 1 + room), room
        self.put(y, 0, '─' * width, self.colour('section'))
        if chosen:
            lines = wrap(self.model.detail(chosen), width - 2)
            self.pane_top = max(0, min(self.pane_top, len(lines) - room))
            for i, line in enumerate(lines[self.pane_top:self.pane_top + room]):
                self.put(y + 1 + i, 1, line)
            if len(lines) > room:
                self.put(y, 2, f' lines {self.pane_top + 1}-{min(self.pane_top + room, len(lines))}'
                               f' of {len(lines)}: shift-↑↓ or the wheel scrolls it ',
                         self.colour('section') | curses.A_BOLD)
        said = busy or self.flash or (
            ' → goes to the chosen failure in its newest run, where the review\'s keys '
            'work on it' if chosen else '')
        if not busy and not self.flash:
            said += self.pending_status(', in a run')
        self.put(status, 0, said, curses.A_BOLD if busy or self.flash else curses.A_NORMAL)
        for i, (pieces, fill) in enumerate(foot):
            self.put_pieces(status + 1 + i, pieces, fill)
        self.refresh()

    def handle(self, key):
        """Do what key says: 'quit', ('go', run, job id) to go to a failure in its
        newest run, or None."""
        if key == -1:
            return None
        self.flash = None
        selected = self.kept
        if self.selecting(key) or key == 27 and selected:
            return None
        count = len(self.listed)
        step = max(1, (self.stdscr.getmaxyx()[0] - 4) // 2 - 1)
        moves = {curses.KEY_DOWN: 1, curses.KEY_UP: -1, curses.KEY_NPAGE: step,
                 curses.KEY_PPAGE: -step, curses.KEY_HOME: -count, curses.KEY_END: count}
        chosen = self.chosen_failure()
        if key in moves:
            self.model.selected = max(0, min(count - 1, self.model.selected + moves[key]))
            self.pane_top, self.held_key = 0, self.key_at(self.model.selected)
        elif key in (curses.KEY_SR, curses.KEY_SF):
            self.scroll_pane(-1 if key == curses.KEY_SR else 1)
        elif key == curses.KEY_MOUSE:
            if self.resize():
                return None
            what, y = self.mouse()
            if what in ('up', 'down') and self.pane_at[0] <= y < self.pane_at[1]:
                self.scroll_pane(-WHEEL if what == 'up' else WHEEL)
            elif what in ('up', 'down') and y in self.rows_at:
                self.model.selected = max(0, min(count - 1, self.model.selected +
                                                 (-1 if what == 'up' else 1)))
                self.held_key = self.key_at(self.model.selected)
            elif what in ('click', 'double', 'triple') and y in self.rows_at:
                self.model.selected, self.pane_top = self.rows_at[y] - 1, 0
                self.held_key = self.key_at(self.model.selected)
        elif key in (10, 13, curses.KEY_ENTER) and chosen:
            self.pager('A failure across the runs', self.model.detail(chosen))
        elif key in (curses.KEY_RIGHT, ord('g')) and chosen:
            run = chosen.runs[0]
            return 'go', run, next(r.job.id for r in chosen.results if r.job.run == run)
        elif key == ord('y') and chosen:
            how = copy('\n'.join(self.model.detail(chosen)))
            self.flash = (f'Copied the failure\'s details with {how}.' if how else
                          f'Could not copy to the clipboard. The text is in {COPIED}.')
        elif key == ord('m'):
            self.set_mouse(not self.mouse_on)
        elif key == ord('W') and self.watching.state.get('review'):
            self.watching.finish()
        elif key == ord('?'):
            self.pager('Help', WATCH_HELP.split('\n'))
        elif key in (curses.KEY_RESIZE, 12):
            self.stdscr.clear()
        elif key == ord('q'):
            return 'quit'
        return None


class Watching:
    """watch's screen: down the left, a pane of the summary of the runs, each run, and
    a way to find the last week's runs again; beside it, the one chosen there: the
    summary of the runs' failures together, or a run's own review, with all its keys.

    review_of(run) gives (a run's Review, load(say), which triages the run into it);
    find() gives (the last week's runs, [(a run left out, why)]); state is the runs
    watched, as watch.kept gives it.

    In a review of the runs of a branch or a QA tracker issue (watch --review, the
    state's review), the runs of one QA tracker are finished together: W, in a run or
    on the summary, waits until every one of them that the person did not ignore (X) is
    done, then posts each update once for them all (Screen.finish_together). In the
    watchers' watch, W finishes each run alone, and its QA tracker's approval waits for
    the other runs of it. R hides the pane, for the run beside it to have the whole
    screen."""

    # What Clean up and exit chose in one of the runs' screens, if it did; and whether
    # the pane is shown.
    leaving, pane_on = None, True

    def __init__(self, stdscr, state, review_of, find, cache, base, library=None):
        self.stdscr, self.state, self.review_of, self.find_runs = stdscr, state, review_of, find
        self.cache, self.base, self.library = cache, base, library
        self.runs = watch.watched(state)
        self.reviews, self.screens = {}, {}
        # 0 is the summary, then each run, then the way to find runs; and whether
        # the keys are the pane's or what is beside it.
        self.chosen, self.focus = 0, 'main'
        self.width = layout(cache).get('pane') or PANE
        # Whether the pane is shown, as the person left it (R).
        self.pane_on = layout(cache).get('runs_pane', True) is not False
        self.dragging, self.finding, self.tick, self.entry_at = False, None, 0, {}
        # So many runs are triaged at once; the rest wait their turn.
        self.turns = threading.Semaphore(3)
        # The changes that wait for approval that the person was asked about, by any
        # run's screen.
        self.offered = set()
        self.main = self.summary = self.placed = None

    def place(self):
        """The window beside the pane, or the whole screen while the pane is hidden: made
        again as the terminal or the pane changes size."""
        height, width = self.stdscr.getmaxyx()
        self.width = max(PANE_LEAST, min(self.width, width - BESIDE_LEAST))
        left = self.width if self.pane_on else 0
        if (height, width, left) == self.placed:
            return
        self.placed = (height, width, left)
        self.main = self.stdscr.derwin(height, max(1, width - left), 0, left)
        self.main.keypad(True)
        for screen in [self.summary, *self.screens.values()]:
            if screen:
                screen.stdscr = self.main
        self.stdscr.clear()

    def triaged(self, run):
        review = self.reviews.get(run)
        return bool(review and review.session.triaged)

    def ignored(self, run):
        """True if the person ignored run in this review (X)."""
        review = self.reviews.get(run)
        return bool(review and review.ignored())

    def done(self, run):
        """True once run is triaged and the person agreed with every group of it."""
        review = self.reviews.get(run)
        return bool(review and review.session.triaged and review.done())

    def name(self, run):
        """run in a few words, told apart from the others watched (watch.names)."""
        return watch.names(self.runs).get(run) or watch.short_name(run)

    def of_qa(self, run):
        """The runs watched that one approval on run's QA tracker covers, run among them:
        those of its suite, and of its QA tracker, or of its branch, as a run's QA tracker
        is not known until its triage finds it."""
        def qa(other):
            review = self.reviews.get(other)
            return review.qa_tracker() if review else None
        mine = qa(run)
        return [other for other in self.runs
                if watch.suite_of(other) == watch.suite_of(run) and
                (watch.branch_of(other) == watch.branch_of(run) or mine and qa(other) == mine)]

    def notes(self):
        """Lines for the summary, under its counts: in a review of runs (watch --review,
        as review gives it), how many are done, and which W, which finishes them
        together, waits for; and the runs left out of the review, and those ignored."""
        lines = []
        counted = [run for run in self.runs if not self.ignored(run)]
        review = next((self.reviews[run] for run in counted if run in self.reviews), None)
        if self.state.get('review') and review:
            qa = next((r.qa_tracker() for r in self.reviews.values() if r.qa_tracker()), None)
            what = f'QA tracker {qa}' if qa else 'the QA tracker'
            waits = review.qa_waits()
            if review.qa_posted():
                lines.append(f'{what[0].upper()}{what[1:]} is approved.')
            elif waits:
                lines.append(f'{len(counted) - len(waits)} of {len(counted)} runs done. W '
                             f'finishes the runs of {what} together, and approves it, once every '
                             'run is done; left: ' +
                             '; '.join(f'{self.name(run)}, {why}' for run, why in waits) + '.')
            else:
                lines.append(f'Every run is done: W finishes the runs of {what} together, and '
                             'approves it.')
        elif self.state.get('review') and self.runs:
            lines.append('Every run is ignored: X in a run counts it again.')
        said = []
        left = self.state.get('left') or []
        if left:
            reasons = {}
            for _, why in left:
                reasons[why] = reasons.get(why, 0) + 1
            said.append('left out of the review: ' + '; '.join(
                f'{n} run{"" if n == 1 else "s"} ({why})' for why, n in reasons.items()))
        ignored = [run for run in self.runs if self.ignored(run)]
        if ignored:
            said.append('ignored: ' + ', '.join(self.name(run) for run in ignored) +
                        ' (X in a run counts it again)')
        if said:
            text = '; '.join(said)
            lines.append(f'{text[0].upper()}{text[1:]}.')
        return lines

    def finish(self):
        """W on the summary, in a review of runs: finish the runs together, as W in one of
        them does, on the newest run's screen, if every run counted is of its QA tracker;
        else say to press W in a run of the tracker to finish, or, with no QA tracker
        known, in each run."""
        counted = [run for run in self.runs if not self.ignored(run) and run in self.reviews]
        if not counted:
            self.summary.flash = 'Every run is ignored: X in a run counts it again.'
            return
        runs = batch.Batch(self.reviews[counted[0]])
        trackers = sorted({self.reviews[run].qa_tracker() for run in counted} - {None})
        if not runs.every:
            self.summary.flash = ('No QA tracker is known for the runs: W in each run finishes '
                                  'it alone.')
        elif set(counted) - set(runs.runs()):
            self.summary.flash = ('The runs are of ' +
                                  (f'{len(trackers)} QA trackers ({", ".join(trackers)})'
                                   if len(trackers) > 1 else 'more than one QA tracker') +
                                  ': press W in a run of the tracker to finish; its runs are '
                                  'finished together.')
        elif runs.waits():
            self.summary.flash = (f'Not yet: W finishes the runs of QA tracker {runs.qa} '
                                  'together once every one that is not ignored is done; left: ' +
                                  '; '.join(f'{self.name(run)}, {why}'
                                            for run, why in runs.waits()) + '.')
        else:
            self.chosen, self.focus = self.runs.index(counted[0]) + 1, 'main'
            self.screens[counted[0]].finish()

    def ignore(self):
        """X: ignore the run shown in this review, as not valid, or count it again."""
        run = self.current_run()
        review = self.reviews.get(run)
        if not review:
            self.current().flash = 'Choose a run first: X ignores the run shown.'
            return
        on = not review.ignored()
        review.ignore(on)
        self.current().flash = (
            f'{self.name(run)} is ignored in this review: its failures leave the summary, and '
            'the approval on its QA tracker does not wait for it. Press X to count it again.'
            if on else f'{self.name(run)} counts in this review again.')

    def toggle_pane(self):
        """R: hide the pane, for what is beside it to have the whole screen, or show it
        again. The screen remembers it."""
        self.pane_on = not self.pane_on
        layout(self.cache, runs_pane=self.pane_on)
        if not self.pane_on:
            self.focus = 'main'
        self.place()
        self.current().flash = ('The pane of runs is shown.' if self.pane_on else
                                'The pane of runs is hidden: press R to show it again. [ and ] '
                                'still go to the run before or after.')

    def add(self, run):
        """Watch run: its review, triaged in the background, in its turn."""
        review, load = self.review_of(run)

        def in_turn(say):
            if not self.turns.acquire(blocking=False):
                say('Waiting for the triage of other runs to finish...')
                self.turns.acquire()
            try:
                load(say)
            finally:
                self.turns.release()

        review.followed = (self.state.get('tests') or {}).get(run) or {}
        # The approval on the run's QA tracker is for all the runs of it watched; and in
        # a review of runs, W finishes them together.
        review.together = lambda: [self.reviews[other] for other in self.of_qa(run)
                                   if other != run and other in self.reviews]
        review.batch = bool(self.state.get('review'))
        screen = Screen(self.main, Model(review))
        screen.offered, screen.watching = self.offered, self
        self.reviews[run], self.screens[run] = review, screen
        screen.start(in_turn)

    def drop(self, run):
        """Watch run no more: its triage stops, if it is at work."""
        review = self.reviews.pop(run, None)
        self.screens.pop(run, None)
        if review:
            review.session.stop.set()
            review.stop()

    def find(self):
        """Find the last week's runs again, in the background."""
        if self.finding:
            return
        result = {}

        def work():
            try:
                result['runs'], result['left'] = self.find_runs()
            except Exception as e:  # noqa: BLE001 - said on the screen
                result['error'] = f'{type(e).__name__}: {e}'

        self.finding = {'thread': threading.Thread(target=work, daemon=True),
                        'result': result}
        self.finding['thread'].start()

    def found(self):
        """Take up the runs found, once they are: those that fell out of the week leave
        the pane, and new ones come into it."""
        if not self.finding or self.finding['thread'].is_alive():
            return
        result, self.finding = self.finding['result'], None
        if 'error' in result:
            self.current().flash = f'Could not find the runs: {result["error"]}'
            return
        self.state.update(found=result['runs'],
                          found_at=datetime.datetime.now().isoformat(timespec='seconds'))
        watch.keep(self.cache, self.state)
        shown = self.current_run()
        runs = watch.watched(self.state)
        for run in [r for r in self.runs if r not in runs]:
            self.drop(run)
        for run in [r for r in runs if r not in self.reviews]:
            self.add(run)
        for run, review in self.reviews.items():
            review.followed = (self.state.get('tests') or {}).get(run) or {}
        self.runs = runs
        self.chosen = runs.index(shown) + 1 if shown in runs else 0
        left = result['left']
        why = ('not started, or older than the runs taken' if self.state.get('prs') else
               'part of the suite, or not started')
        self.current().flash = (f'{len(result["runs"])} runs of {watch.said(self.state)}' +
                                (f'; {len(left)} left out ({why})' if left else '') + '.')

    def current_run(self):
        return self.runs[self.chosen - 1] if 1 <= self.chosen <= len(self.runs) else None

    def current(self):
        run = self.current_run()
        return self.screens[run] if run else self.summary

    def colour(self, name):
        return self.summary.colour(name)

    def put(self, y, x, text, attr=curses.A_NORMAL):
        room = self.width - 1 - x
        if room > 0:
            with contextlib.suppress(curses.error):
                self.stdscr.addnstr(y, x, text.ljust(room), room, attr)

    def entry(self, run):
        """A run, for the pane: its name in a few words, and how far its triage has
        got, or how many of its jobs failed or died, and whether an agent works on it
        or waits for a turn of the AI."""
        review, screen = self.reviews.get(run), self.screens.get(run)
        session = review.session if review else None
        bg = screen.bg if screen and screen.bg and screen.bg['thread'].is_alive() else None
        spin = SPINNER[self.tick % 4]
        if not session:
            said = ''
        elif review.ignored():
            said = 'ignored'
        elif bg and bg['kind'] != 'triage':
            waiting = review.waiting_for_ai
            icon = WAITING if waiting and not set(screen.working()) - waiting else spin
            said = f'{icon} AI {len(session.results)} failed'
        elif session.triaged:
            said = f'{"✓ " if review.done() else ""}{len(session.results)} failed'
        elif session.jobs:
            said = f'{spin} {len(session.results)}/{len(session.jobs)}'
        else:
            said = f'{spin} ...'
        name = self.name(run)
        room = self.width - 4 - len(said)
        return f'{name[:room]:<{room}} {said}'

    def under_test(self, run):
        """Lines for the pane, under the run chosen: the PRs it tests, of those
        followed, with how it is known to, if the runs are the PRs'; else those its
        QA tracker and its branch name."""
        followed = (self.state.get('tests') or {}).get(run)
        if followed:
            lines = wrap(['tests ' + ' '.join(f'#{n}' for n in sorted(followed, key=int))],
                         self.width - 5)
            return lines[:3] + (['... press p in the run to see how'] if len(lines) > 3 else
                                ['press p in the run to see how'])
        review = self.reviews.get(run)
        if not (review and review.session.triage):
            return ['finding the PRs it tests...']
        prs = review.under_test()
        if not prs:
            return [f'no PRs under test (a run of {watch.branch_of(run)})'
                    if watch.branch_of(run) == self.base else 'no PRs under test found']
        tracker = review.qa_tracker()
        lines = wrap([(f'QA tracker {tracker}, ' if tracker else '') +
                      f'{len(prs)} PR{"" if len(prs) == 1 else "s"}: ' +
                      ' '.join(f'#{n}' for n in prs)], self.width - 5)
        return lines[:3] + (['... press p in the run to list them'] if len(lines) > 3 else
                            ['press p in the run to list their titles'])

    def draw_pane(self):
        height = self.stdscr.getmaxyx()[0]
        self.tick += 1
        for y in range(height):
            self.put(y, 0, '')
        self.put(0, 0, ' qa_triage watch', self.colour('head') | curses.A_BOLD)
        self.entry_at = {}

        def entry(y, n, text):
            self.entry_at[y] = n
            # A run ignored is dimmed.
            ignored = isinstance(n, int) and 0 < n <= len(self.runs) and \
                self.ignored(self.runs[n - 1])
            attr = curses.A_REVERSE if n == self.chosen and self.focus == 'pane' else \
                curses.A_BOLD if n == self.chosen else \
                curses.A_DIM if ignored else curses.A_NORMAL
            self.put(y, 0, ('>' if n == self.chosen else ' ') + text, attr)

        entry(1, 0, 'Summary of the runs')
        self.put(2, 0, '─' * self.width, self.colour('section'))
        # The runs, the one chosen with the PRs it tests under it, then those left out
        # of the review: as many as fit above what is at the bottom, around the one
        # chosen.
        rows = []
        for n, run in enumerate(self.runs, 1):
            rows.append((n, self.entry(run)))
            if n == self.chosen:
                rows += [(None, f'   {line}') for line in self.under_test(run)]
        left = self.state.get('left') or []
        if left:
            rows += [('left', ' Left out of the review:')] + [
                ('left', f'   {why}: {watch.short_name(run)}') for run, why in left]
        room = max(1, height - 12)
        at = next((i for i, (n, _) in enumerate(rows) if n == self.chosen), 0)
        under = next((i for i, (n, _) in enumerate(rows[at + 1:]) if n is not None),
                     len(rows) - at - 1)
        top = getattr(self, 'pane_top', 0)
        top = max(min(top, at), at + under - room + 1)
        top = self.pane_top = max(0, min(top, len(rows) - room))
        y = 3
        if top:
            self.put(y - 1, 2, f' {top} more above ', self.colour('section'))
        for n, text in rows[top:top + room]:
            if n in (None, 'left'):
                self.put(y, 0, text, self.colour('section'))
            else:
                entry(y, n, text)
            y += 1
        if top + room < len(rows):
            self.put(y, 2, f' {len(rows) - top - room} more below ', self.colour('section'))
        if not self.runs:
            self.put(y, 1, 'No runs yet.' if not self.finding else 'Finding the runs...')
        y = max(y + 1, height - 8)
        self.put(y, 0, '─' * self.width, self.colour('section'))
        found = self.state.get('found_at')
        entry(y + 1, len(self.runs) + 1,
              f'F {SPINNER[self.tick % 4]} finding the runs' if self.finding else
              'F find the runs again' if found else 'F find the runs')
        self.put(y + 2, 0, f'   of {watch.said(self.state)}')
        entry(y + 3, 'dates', 'D other dates')
        if found and not self.finding:
            self.put(y + 4, 0, f'   found {found.replace("T", " ")[5:16]}')
        self.put(height - 3, 0, ' X ignore run, R hide pane', self.colour('section'))
        self.put(height - 2, 0, ' ← → pane or run, [ ] runs', self.colour('section'))
        self.put(height - 1, 0, ' drag this edge to resize', self.colour('section'))
        for y in range(height):
            with contextlib.suppress(curses.error):
                self.stdscr.addstr(y, self.width - 1, '┃' if self.dragging else '│',
                                   self.colour('section'))
        self.stdscr.noutrefresh()

    def pane_mouse(self, screen):
        """Take the mouse's report if it is the pane's, or drags its edge: True if it
        was. Beside the pane, the report's column is the screen's, from its left."""
        e = screen.event
        if not e or not self.pane_on:
            return False
        if self.dragging:
            screen.event = None
            self.width = max(PANE_LEAST, self.width + e.x + 1)
            if not e.pressed:
                self.dragging = False
                layout(self.cache, pane=self.width)
            return True
        if e.x >= 0:
            # A click beside the pane gives the keys to what it clicked on: the arrows
            # move there, and not the runs of the pane.
            if e.pressed and not e.motion and not e.wheel:
                self.focus = 'main'
            return False
        screen.event = None
        if e.pressed and not e.motion and e.x >= -2:
            self.dragging = True
        elif e.wheel:
            self.chosen = max(0, min(len(self.runs), self.chosen + e.wheel))
        elif not e.pressed and not e.motion and self.entry_at.get(e.y) == 'dates':
            self.dates()
        elif not e.pressed and not e.motion and e.y in self.entry_at:
            self.chosen, self.focus = self.entry_at[e.y], 'pane'
            if self.chosen == len(self.runs) + 1:
                self.find()
        return True

    def pane_key(self, key):
        """Take key if it is the pane's: True if it was."""
        last = len(self.runs) + 1
        moves = {curses.KEY_DOWN: 1, curses.KEY_UP: -1, curses.KEY_HOME: -last,
                 curses.KEY_END: last, curses.KEY_NPAGE: 5, curses.KEY_PPAGE: -5}
        if key in moves:
            self.chosen = max(0, min(last, self.chosen + moves[key]))
        elif key in (curses.KEY_RIGHT, 10, 13, curses.KEY_ENTER, 9):
            if self.chosen == last:
                self.find()
            else:
                self.focus = 'main'
        elif key in (ord('x'), curses.KEY_DC) and self.current_run():
            run = self.current_run()
            if self.summary.confirm(f'Leave {watch.short_name(run)} out of the watch?'):
                for part in ('given', 'found'):
                    self.state[part] = [r for r in self.state[part] if r != run]
                watch.keep(self.cache, self.state)
                self.drop(run)
                self.runs.remove(run)
                self.chosen = min(self.chosen, len(self.runs))
        elif key == ord('?'):
            self.current().pager('Help', WATCH_HELP.split('\n'))
        else:
            return False
        return True

    def dates(self):
        """Ask for the dates of the runs to find, then find them."""
        screen = self.current()
        since = screen.ask(f'Runs from: a date such as 10-29, or a number of days back (now '
                           f'{watch.said(self.state)}; leave empty to keep it):')
        if since is None:
            return
        until = screen.ask('Until: a date, or leave empty for today:')
        if until is None:
            return
        since, changed = since.strip(), {}
        try:
            if since.isdigit():
                changed.update(since=None, days=int(since))
            elif since:
                changed['since'] = str(watch.day(since))
            changed['until'] = str(watch.day(until)) if until.strip() else None
            watch.span(dict(self.state, **changed))
        except ValueError as e:
            screen.flash = f'{e}. The dates are unchanged.'
            return
        self.state.update(changed)
        watch.keep(self.cache, self.state)
        self.find()

    def go(self, run, job_id):
        """Show run, with the group job_id is in chosen."""
        if run in self.runs:
            self.chosen, self.focus = self.runs.index(run) + 1, 'main'
            self.screens[run].select(job_id)

    def run(self):
        curses.curs_set(0)
        self.place()
        self.summary = Summary(self.main, SummaryModel(self), self)
        for run in self.runs:
            self.add(run)
        if not self.runs:
            self.find()
        while True:
            self.place()
            self.found()
            screen = self.current()
            if self.pane_on:
                self.draw_pane()
            screen.draw()
            # The pane keeps up with every run's triage.
            self.main.timeout(500)
            key = screen.key()
            self.main.timeout(-1)
            if self.take(screen, key) == 'quit':
                return

    def take(self, screen, key):
        """Do what key says: watch's own keys wherever the keys are; then the pane's,
        if they are the pane's, else what is shown beside it, screen's. 'quit' once the
        person quits, else None."""
        if key == curses.KEY_MOUSE and self.pane_mouse(screen):
            screen.handle(-1)
            return None
        own = {ord('F'): self.find, ord('D'): self.dates, ord('R'): self.toggle_pane,
               ord('X'): self.ignore}
        if key in own:
            own[key]()
            return None
        if self.focus == 'pane':
            if key == ord('q'):
                return 'quit'
            if self.pane_key(key):
                screen.handle(-1)
                return None
        elif key == curses.KEY_LEFT:
            if self.pane_on:
                self.focus = 'pane'
            else:
                screen.flash = 'The pane of runs is hidden: press R to show it.'
            return None
        elif key in (ord('['), ord(']')):
            self.chosen = max(0, min(len(self.runs), self.chosen + (1 if key == ord(']')
                                                                   else -1)))
            return None
        got = screen.handle(key)
        if got == 'quit':
            self.leaving = screen.leaving
            return 'quit'
        if isinstance(got, tuple) and got[0] == 'go':
            self.go(got[1], got[2])
        return None


def watch_runs(state, review_of, find, cache, base, leave=None, library=None):
    """Show watch's screen until the person quits (see Watching); what was written,
    for the terminal afterwards. If the person chose Clean up and exit, leave['clean']
    says how."""
    os.environ.setdefault('ESCDELAY', '25')
    watching = {}

    def show(stdscr):
        watching['screen'] = Watching(stdscr, state, review_of, find, cache, base, library)
        watching['screen'].run()

    printed = []
    try:
        with contextlib.redirect_stderr(Lines(printed.append)):
            curses.wrapper(show)
    finally:
        terminal(MOUSE_OFF)
        for line in printed:
            print(line, file=sys.stderr)
    screen = watching.get('screen')
    if not screen:
        return ''
    if leave is not None and screen.leaving:
        leave['clean'] = screen.leaving
    lines = []
    for run, review in screen.reviews.items():
        if review.session.triaged and not review.saved:
            review.write()
        lines.append(f'{run}: ' + (f'{review.session.out}/report.md' if review.session.triaged
                                   else 'not triaged (the watch stopped first)'))
        review.session.stop.set()
    return '\n'.join(lines)

class Lines(io.TextIOBase):
    """A stream that gives each line written to it to say."""

    def __init__(self, say):
        self.say, self.part = say, ''

    def write(self, text):
        *lines, self.part = (self.part + text).split('\n')
        for line in lines:
            self.say(line)
        return len(text)


def run(review, load, leave=None):
    """Show the review on the whole screen until the person quits: at once, while
    load(say) triages the run into it, its jobs coming into the list as they are
    decided. What the agents cost, for the terminal afterwards. If the person chose
    Clean up and exit, leave['clean'] says how."""
    # Escape answers at once, not after a second.
    os.environ.setdefault('ESCDELAY', '25')
    # git asks nothing while the screen is up: it could not be answered (see
    # setup.quiet_git), and git would wait at it, the screen frozen, until it timed out.
    from .setup import quiet_git
    for name, value in quiet_git({}).items():
        os.environ.setdefault(name, value)
    model = Model(review)

    def show(stdscr):
        left = Screen(stdscr, model).run(load)
        if leave is not None and left:
            leave['clean'] = left

    # What is printed while the screen is up would mark it: it is said afterwards.
    printed = []
    try:
        with contextlib.redirect_stderr(Lines(printed.append)):
            curses.wrapper(show)
    finally:
        terminal(MOUSE_OFF)
        for line in printed:
            print(line, file=sys.stderr)
    if not review.session.triaged:
        return 'Stopped before the triage finished; nothing was written.'
    if not review.saved:
        review.write()
    return f'Report: {model.review.session.out}/report.md\n{model.status()}'
