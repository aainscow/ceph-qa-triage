Splitting a broad leaf. This job's path ends at $leaf, a broad leaf: leaf.txt lists
the records that can place the jobs that end there, each telling them apart with
regexes of its own, and the jobs people placed there, by issue. Records whose
`facts` differ, as asserts at crash/assert/specific differ by expression and
function, are already apart: split only those that share facts. The tree stops there
at a symptom that many problems share, so that its explanation looks complete, to the
tool and to every analyst after you, when it is not. So prefer teaching the tree to
adding or loosening a record here: find what tells the problems apart in the logs,
and add a node at $leaf (tree.grows_at), or mend one there, whose done answers send
the jobs of each problem down a branch of their own, citing the lines that show it,
and that answers unknown for a job it does not know, which leaves that job where it
was. Hang a record you are sure of at its problem's branch (its `tree`), so that it is
asked only of the jobs there.

To see what tells them apart, read the logs of the jobs leaf.txt lists: a request
{"job": "<run>/<job>", "file": a glob, "pattern": a regex} gives the lines of that
job's files that the regex finds, as a file request does of this job's (another job's
files are named as this job's are in archive.txt). Compare jobs of different issues,
and jobs of the same one. Put each job you read and are sure of in the node file's
EXAMPLES, with the path it takes: every example is checked. You have $requests
requests a round here, more than in other lessons, as a split needs them. A job the
node leaves unknown on purpose takes the path the tree stops at, with ? at its end,
such as 'hung/command?'.

A record alone is right where the tree's facts already tell this problem apart, or
where only this problem has the line that does. A node is right where one question,
asked of every job here, tells several problems apart, such as which error came
before a generic assert: give its answer as a branch or a fact that records match.
If you make a record alone here, say why in "explanation".

