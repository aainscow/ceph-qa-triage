#!/usr/bin/env bash
# bug_scrub: what each issue of a tracker list needs, for a bug scrub; see
# bug_scrub/cli.py. Run it from anywhere, or from a link to it on your PATH:
#
#   bug_scrub.sh run rados
#
# The first time, it makes its own Python environment, with the packages that
# pyproject.toml lists, in the cache: $BUG_SCRUB_CACHE/venv, by default
# ~/.cache/bug_scrub/venv. After that it only checks that the list has not
# changed. BUG_SCRUB_PYTHON names the Python 3.9 or later to make it with
# (default: python3).
#
# The DB it runs with (the library, and the values of its site) is --db, or
# $BUG_SCRUB_DB, or the db setting, else the upstream DB: see docs/db.md.

set -euo pipefail

# This directory, where the code is, even when run through a link.
source=${BASH_SOURCE[0]}
while [ -L "$source" ]; do
    dir=$(cd "$(dirname "$source")" && pwd)
    source=$(readlink "$source")
    [[ $source == /* ]] || source=$dir/$source
done
here=$(cd "$(dirname "$source")" && pwd)

venv=${BUG_SCRUB_CACHE:-$HOME/.cache/bug_scrub}/venv
python=${BUG_SCRUB_PYTHON:-python3}
wanted=$(sed -n 's/^dependencies = \[\(.*\)\]$/\1/p' "$here/pyproject.toml" | tr -d '" ' |
         tr ',' ' ')
read -ra packages <<< "$wanted"

if [ "$(cat "$venv/.packages" 2> /dev/null)" != "$wanted" ]; then
    if [ ! -x "$venv/bin/python" ]; then
        if ! "$python" -c 'import sys; sys.exit(sys.version_info < (3, 9))'; then
            echo "bug_scrub: needs Python 3.9 or later, and $python is not;" \
                 "BUG_SCRUB_PYTHON names another" >&2
            exit 2
        fi
        echo "bug_scrub: making its Python environment in $venv" >&2
        "$python" -m venv "$venv"
    fi
    "$venv/bin/python" -m pip install --quiet --disable-pip-version-check "${packages[@]}"
    echo "$wanted" > "$venv/.packages"
fi

# The code in this directory, not a copy: so that each checkout runs its own.
PYTHONPATH="$here${PYTHONPATH:+:$PYTHONPATH}" exec "$venv/bin/python" -m bug_scrub "$@"
