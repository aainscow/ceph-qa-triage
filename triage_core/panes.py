"""Opening a program beside the review's screen, so that both are seen at once: the
person's own viewer at a line of a log, or an agent to argue a step of a
walkthrough with, in a pane of the terminal the review runs in, where it can make
one; else on the review's own terminal, until the program ends.

The panes setting says how: auto finds it from the environment, in this order:
tmux, if the review runs in it ($TMUX), which splits its pane, also under iTerm2's
tmux integration (tmux -CC), where the pane is iTerm2's own; WezTerm
($WEZTERM_PANE); iTerm2 on this Mac ($TERM_PROGRAM, not over ssh), which splits
its window by AppleScript; else here. Or tmux, wezterm, iterm2 or here, always.

The program runs from a small script, which keeps the pane open to say why if it
fails at once, and which removes itself as it starts: a new pane's environment is
the terminal's, not the review's, so the script sets the review's PATH, and an
agent's key from the file the agent reads it from, not the key itself.
"""

import os
import shlex
import shutil
import subprocess
import sys
import tempfile

HOWS = ('auto', 'tmux', 'wezterm', 'iterm2', 'here')
WHAT = {'tmux': 'a tmux pane beside this one', 'wezterm': 'a WezTerm pane beside this one',
        'iterm2': 'an iTerm2 pane beside this one', 'here': 'this terminal, until it ends'}


def detect(environ=os.environ, platform=sys.platform, which=shutil.which):
    """How a pane beside the review can be opened here: one of HOWS but auto."""
    if environ.get('TMUX') and which('tmux'):
        return 'tmux'
    if environ.get('WEZTERM_PANE') and which('wezterm'):
        return 'wezterm'
    if platform == 'darwin' and environ.get('TERM_PROGRAM') == 'iTerm.app' and \
            not environ.get('SSH_CONNECTION') and which('osascript'):
        return 'iterm2'
    return 'here'


def chosen(setting, environ=os.environ):
    """How, by the panes setting."""
    return detect(environ) if setting in (None, '', 'auto') else setting


def script(argv, cwd, said=(), env=None, directory=None, environ=os.environ):
    """The path of a script that runs argv in cwd, having printed said, with the
    environment's PATH, and env, {name: a file to read its value from}; it keeps the
    pane open, to say so, if argv fails, and removes itself as it starts."""
    lines = ['#!/bin/sh', 'rm -f "$0"', f'export PATH={shlex.quote(environ.get("PATH", ""))}',
             f'cd {shlex.quote(cwd)} || exit 1']
    for name, path in (env or {}).items():
        lines.append(f'[ -n "${name}" ] || export {name}="$(cat {shlex.quote(path)})"')
    lines += [f'printf "%s\\n" {shlex.quote(line)}' for line in said]
    lines += [shlex.join(argv), 'status=$?',
              'if [ $status -ne 0 ]; then printf "\\nqa_triage: it exited with %s; press '
              'enter to close this pane: " $status; read answer; fi']
    fd, path = tempfile.mkstemp(prefix='qa_triage-pane-', suffix='.sh', dir=directory)
    with os.fdopen(fd, 'w') as f:
        f.write('\n'.join(lines) + '\n')
    os.chmod(path, 0o700)
    return path


def applescript(command, session_id=None):
    """AppleScript that splits the iTerm2 session session_id, else the current one, to
    run command beside it."""
    quoted = command.replace('\\', '\\\\').replace('"', '\\"')
    uid = (session_id or '').split(':')[-1].replace('"', '')
    return '\n'.join([
        'tell application "iTerm2"',
        '  set found to missing value',
        '  repeat with w in windows',
        '    repeat with t in tabs of w',
        '      repeat with s in sessions of t',
        f'        if unique id of s is "{uid}" then set found to s',
        '      end repeat',
        '    end repeat',
        '  end repeat',
        '  if found is missing value then set found to current session of current window',
        '  tell found',
        f'    split vertically with default profile command "{quoted}"',
        '  end tell',
        'end tell'])


def argv_beside(how, path, cwd, environ=os.environ):
    """The command that opens the script at path in a pane beside the review, how
    says; None for here, where the review runs it itself."""
    if how == 'tmux':
        target = ['-t', environ['TMUX_PANE']] if environ.get('TMUX_PANE') else []
        return ['tmux', 'split-window', '-h', *target, '-c', cwd, shlex.join(['sh', path])]
    if how == 'wezterm':
        target = ['--pane-id', environ['WEZTERM_PANE']] if environ.get('WEZTERM_PANE') else []
        return ['wezterm', 'cli', 'split-pane', '--right', *target, '--cwd', cwd, '--',
                'sh', path]
    if how == 'iterm2':
        return ['osascript', '-e', applescript(f'/bin/sh {shlex.quote(path)}',
                                               environ.get('ITERM_SESSION_ID'))]
    return None


def open_beside(how, argv, cwd, said=(), env=None, directory=None, environ=os.environ,
                run=subprocess.run):
    """Open argv beside the review, how says (see chosen): (True, what was done) if it
    is open; (False, why not) if that failed; None for here, for the review to run it
    on its own terminal."""
    if how == 'here':
        return None
    if how not in HOWS:
        return False, f'panes is one of {", ".join(HOWS)}, not {how}'
    path = script(argv, cwd, said, env, directory, environ)
    command = argv_beside(how, path, cwd, environ)
    try:
        p = run(command, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        os.path.exists(path) and os.unlink(path)
        return False, f'{command[0]} did not start: {e}'
    if p.returncode:
        os.path.exists(path) and os.unlink(path)
        said = (p.stderr or p.stdout or '').strip().splitlines()
        return False, f'{command[0]} failed: {said[-1] if said else f"exit {p.returncode}"}'
    return True, f'opened in {WHAT[how]}'
