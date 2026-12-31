# Case study: rebase vs. the whole PR diff

A reviewer has already read a PR. The author rebases onto `main`, then
edits two files. The current PR still changes ten paths. Do all ten need to
be opened again?

This is a scripted Git history with a small, local command benchmark, not a recording of the GitHub UI.
The commands measure a whole-PR diff of the kind available in a Files changed
view and the two exact review snapshots. GitHub's **changes since your last
review** filter is a separate feature; its behavior is not measured here.

## Reproduce it locally

With Git and Python 3.10+ installed, run this from the Branchweft checkout:

```sh
sh scripts/rebase_case_study.sh
```

[Read the script](../scripts/rebase_case_study.sh). It builds a temporary Git
repository, runs Branchweft from this checkout (no install or network needed),
asserts the path counts and identities, then deletes only the temporary repo.
The history and output are small enough to reproduce in seconds.

## What happens

1. `main` contains eight chapter files, a parser, its test and a release note.
2. The PR updates the release note in one commit and all ten other files in
   another. The reviewer runs `branchweft mark` on the `review` branch.
3. `main` independently lands the identical release-note patch. The author
   rebases the PR onto `main`. Git skips the already-applied patch and rewrites
   the remaining commit. The script verifies that the reviewed commit SHA has
   changed but its tree has not.
4. The author edits only `src/parse.py` and `tests/test_parse.py`. Publishing
   this rewritten branch would require updating the remote branch; the fixture
   models the reviewer's updated local checkout without a remote or a push.

## Measured file counts

| Comparison | Paths | What needs another look |
| --- | ---: | --- |
| `git diff --name-only main...HEAD` | 10 | The entire current PR, including eight unchanged chapter files |
| `git diff --name-only "$reviewed" HEAD` (exact old and new commits) | 2 | Both parser files; requires retaining the reviewed SHA |
| `branchweft --since-mark` | 2 | Both parser files; the saved review mark supplies that SHA |
| `branchweft --since-mark --base main` | 2 changed, 8 same | The two revised paths, plus evidence that the other eight are unchanged |

Relevant output from the run (the script also prints the commit IDs and warnings):

```text
Whole PR diff (git diff --name-only main...HEAD): 10 paths
Exact review-to-head git diff: 2 paths

2 changed paths  ·  +2 / -2 text lines since review
  src/parse.py  [Changed since review]
  tests/test_parse.py  [Changed since review]
```

Adding the explicit comparison base gives:

```text
0 new to review  2 re-review  0 no longer in diff  8 same as reviewed
  src/parse.py  [Re-review]
  tests/test_parse.py  [Re-review]
```

The difference from the whole-PR view is eight paths the reviewer has already
seen. Branchweft remembers the reviewed commit, gives the exact two changed
paths immediately and can group the unchanged ones for context. A direct Git
snapshot diff also produces the two paths if you saved the exact review SHA.

## Compare with Git range-diff

The same fixture also runs `git range-diff "$old_base..$reviewed" "main..HEAD"`.
It describes the changes to the **commit series**, rather than grouping exact
snapshot differences by file:

```text
1:  7653992 < -:  ------- Prepare release note
2:  813a46e = 1:  6d1786b Reviewed parser changes
-:  ------- > 2:  dcda0f7 Normalize parser case
```

The first patch is now on main, the reviewed parser patch matches its rebased
counterpart, and a third patch has been added. Branchweft instead reports the
two revised paths and eight identical paths; an exact Git snapshot diff reports
the same two paths. Neither output estimates reviewer time or effort.

The script runs two warmups and 20 interleaved measured runs per command with
stdout captured in memory. Fixture creation is excluded; process startup is
included. One run on Linux x86-64, Python 3.12.16 and Git 2.56.1 produced:

| Command/output | Median elapsed | Stdout bytes |
| --- | ---: | ---: |
| `git range-diff` (commit series) | 19.269 ms | 145 |
| `git diff --name-only` (two exact snapshots) | 4.504 ms | 33 |
| `branchweft --since-mark --base main --json` (grouped report) | 265.689 ms | 3,020 |

These timed commands produce different outputs and therefore are not a
head-to-head speed comparison. No HTML rendering, remote calls, or
human-review time is measured. Absolute times depend on system load and Git
and Python versions; rerun the script for local measurements.

## What this does not claim

The rebase above preserves every reviewed file's committed content. A rebase
that introduces actual content from upstream can change more paths. Branchweft
compares exact snapshots, not guessed author intent, and will include those
upstream differences too. With an explicit base that is not an ancestor of both
snapshots it emits a warning; the script deliberately verifies that the rebase
itself did not change the reviewed tree before counting later edits. If you use
an explicit `--reviewed` SHA instead of a mark, that commit must still be
available locally.

For everyday review, run `branchweft mark` when you finish reviewing, then
`branchweft --since-mark` when the branch is updated. Move the mark only after
you finish the next review.
