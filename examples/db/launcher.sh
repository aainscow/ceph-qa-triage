#!/usr/bin/env bash
# The launcher of a DB: copy it into the DB as qa_triage.sh and as bug_scrub.sh.
# It runs the core's script of the same name, with this DB as the one to run with.
#
#   ./qa_triage.sh https://pulpito.example.org/<run>/
#   ./bug_scrub.sh run
#
# Which core it runs is in this DB's qa-triage-db.yaml, as the lines
#
#   core:
#     repo: <the core's git URL>
#     branch: <its branch>
#
# This script reads those two lines without Python, so they must be written just so:
# "core:" alone on its line, then "  repo: " and "  branch: " indented by two spaces,
# each with its value to the end of the line. The core is cloned the first time into
# $QA_TRIAGE_CORE (default ~/.cache/qa_triage/core), and pulled quietly each run, with
# what was committed in it (a feature request) put on top: a pull that fails says so, and
# the core as it is runs.

set -euo pipefail

source=${BASH_SOURCE[0]}
while [ -L "$source" ]; do
    dir=$(cd "$(dirname "$source")" && pwd)
    source=$(readlink "$source")
    [[ $source == /* ]] || source=$dir/$source
done
here=$(cd "$(dirname "$source")" && pwd)
tool=$(basename "$source")

field() {
    # The value of "  <key>: <value>", in the block of core:
    awk -v key="$1" '
        /^core:[ \t]*$/ { inside = 1; next }
        /^[^ \t#]/ { inside = 0 }
        inside && $1 == key ":" {
            sub(/^[ \t]*[a-z_]+:[ \t]*/, ""); sub(/[ \t]+$/, ""); print; exit
        }
    ' "$here/qa-triage-db.yaml"
}

repo=$(field repo)
branch=$(field branch)
if [ -z "$repo" ] || [ -z "$branch" ]; then
    echo "$tool: $here/qa-triage-db.yaml has no core: repo and branch" >&2
    exit 2
fi

core=${QA_TRIAGE_CORE:-$HOME/.cache/qa_triage/core}
if [ ! -d "$core/.git" ]; then
    mkdir -p "$(dirname "$core")"
    echo "$tool: cloning the core, $repo, into $core" >&2
    git clone --quiet --branch "$branch" "$repo" "$core"
elif ! git -C "$core" pull --quiet --rebase origin "$branch" > /dev/null 2>&1; then
    # A rebase, so that a feature request committed in the core (bug_scrub request)
    # does not stop it being updated; one that cannot be made is undone.
    git -C "$core" rebase --abort > /dev/null 2>&1 || true
    echo "$tool: could not pull the core from $repo ($branch); running it as it is" >&2
fi

# qa_triage's DB: this one's repository as its origin has it, cloned into the cache and
# pulled on each run, as qa_triage has always read its library; this directory if it is
# not the top of a clone with an origin. bug_scrub's: this directory, as it always was.
origin=
if [ "$(git -C "$here" rev-parse --show-toplevel 2> /dev/null)" = "$(cd "$here" && pwd -P)" ]; then
    origin=$(git -C "$here" remote get-url origin 2> /dev/null || true)
    # A URL (scheme://, or user@host:path), not a path of this host.
    [[ $origin == *://* || $origin == *@*:* ]] || origin=
fi
export QA_TRIAGE_DB=${origin:+$origin#main}
export QA_TRIAGE_DB=${QA_TRIAGE_DB:-$here}
export BUG_SCRUB_DB=$here
exec "$core/$tool" "$@"
