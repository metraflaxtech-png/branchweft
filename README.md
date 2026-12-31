<div align="center">
  <h1><img src="https://raw.githubusercontent.com/metraflaxtech-png/branchweft/main/assets/mark.svg" width="46" alt=""> Branchweft</h1>
  <a href="https://github.com/metraflaxtech-png/branchweft/actions/workflows/ci.yml"><img alt="Main CI" src="https://github.com/metraflaxtech-png/branchweft/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/metraflaxtech-png/branchweft/blob/main/LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-6657c5"></a>
  <a href="#30-second-quickstart"><img alt="Python 3.10 or newer; Git required" src="https://img.shields.io/badge/Python-3.10%2B-4e527d"></a>
  <a href="https://pypi.org/project/branchweft/"><img alt="PyPI release version" src="https://img.shields.io/pypi/v/branchweft?color=6657c5"></a>
  <a href="https://github.com/metraflaxtech-png/branchweft/blob/main/pyproject.toml"><img alt="Zero Python runtime dependencies" src="https://img.shields.io/badge/Python_runtime_deps-0-1a7970"></a>
  <p><strong>Review only what changed.</strong></p>
  <p>A local Git CLI that shows which files changed since you last reviewed a pull request, even after a rebase.</p>
  <p><code>pip install &quot;branchweft>=0.8.0&quot;</code> · <code>uvx branchweft --reviewed HEAD~1 --open</code></p>
  <p><a href="https://metraflaxtech-png.github.io/branchweft/review.html"><strong>Try the Live Interactive Demo</strong></a></p>
  <a href="https://github.com/metraflaxtech-png/branchweft/blob/main/docs/rebase-case-study.md"><img src="https://raw.githubusercontent.com/metraflaxtech-png/branchweft/main/assets/rebase-review.gif" alt="Review checkpoint saved before a rebase; the whole PR diff has 10 files, but Branchweft shows two changed paths: src/parse.py and tests/test_parse.py." width="768"></a>
</div>

### Review a GitHub pull request in one command

If you have submitted a review on a GitHub PR, Branchweft can find your last reviewed commit and compare it to the current PR head, even if the author rebased and force-pushed.

```sh
gh auth login                 # once, if not already authenticated
branchweft pr 42 --open       # uses the current checkout's GitHub remote
branchweft pr 42 --repo owner/name --json
```

You can also use a read-only GitHub token through `GH_TOKEN` (or `GITHUB_TOKEN`). The command uses the authenticated user's latest submitted, non-dismissed review, not another reviewer's checkpoint. A PR number without a previous review produces an explicit error. The `--repo` option identifies the base repository and also works outside a checkout; use it for a PR against upstream when `origin` points to your fork.

The command compares exact snapshots against the current PR merge base. Upstream content changes can still appear in the delta. It fetches missing commits into a temporary Git object store and never changes your working tree, index or refs. If GitHub can no longer serve an old checkpoint, run it from a checkout that retained the commit. No review or comment is posted.

### Review a GitLab.com merge request from a known checkpoint

Branchweft 0.8.0 supports GitLab.com merge requests with an explicit reviewed commit. Install with `pip install "branchweft>=0.8.0"`, then run from the project checkout with the actual 40-character SHA of the commit you reviewed in `REVIEWED_SHA`:

```sh
glab auth login --hostname gitlab.com   # once, if needed
branchweft mr 42 --project group/subgroup/project --reviewed "$REVIEWED_SHA" --open
```

Use the target project path (including any subgroups) and the merge request's project-local IID. `--repo PATH` selects another local Git checkout. Branchweft asks `glab` for the latest available merge request diff refs and compares the exact supplied SHA with that published diff head and base. It does not independently query the source branch, which may advance before GitLab refreshes the diff. It does not infer a previous reviewed SHA from GitLab approval status or fetch missing commits. The old checkpoint, head and diff base must all be present locally; retain the checkpoint before a rebase and fetch current history yourself. The command fails if the metadata changes during comparison. It supports GitLab.com only, makes read-only API requests, and does not post a review or alter your Git worktree, index or refs. Use `--json` for machine-readable output or `--no-html` for terminal-only output.

From a Git checkout with at least two commits, try:

```sh
branchweft --reviewed HEAD~1 --open
```

When you finish reviewing a commit, save it locally. After the next update or rebase, compare it without looking up a SHA:

```sh
branchweft mark
branchweft --since-mark --open
branchweft mark  # after reviewing the new version
```

For a real PR using an explicit checkpoint instead, replace the placeholder in `branchweft --reviewed <last-reviewed-sha> --open` with the commit you last reviewed. Add `--base <fixed-pr-base-sha>` to group paths against the original PR base.

The offline commands never fetch or write the Git index. Only the explicit `pr` command and optional GitHub Action can fetch missing review commits.

Use `branchweft mark --list` to inspect the current worktree’s checkpoints without changing them. Add `--json` to either mark command for [machine-readable output](#local-review-marks). Report commands also accept `--repo PATH` instead of a positional checkout path (not both).

For optional Bash completion, source the script from a local checkout: `source scripts/branchweft.bash`.

<div align="center">
  <a href="https://metraflaxtech-png.github.io/branchweft/review.html"><img src="https://raw.githubusercontent.com/metraflaxtech-png/branchweft/main/assets/review-hero.png" alt="Branchweft Review Delta compares two Click commits, showing 28 changed paths and 60 unchanged since review." width="800"></a>
</div>

### Why not just git diff?

| Tool | What you see |
| --- | --- |
| `git diff A..B` (PR base to current head) | The whole branch diff again. You can compare review checkpoints directly, but the diff does not group paths against a fixed PR base. |
| `git range-diff OLD_BASE..REVIEWED NEW_BASE..HEAD` | Compares two commit series and how individual patches changed. |
| GitHub's changes since your last review | A commit-based review filter inside GitHub, not the four fixed-base path groups. |
| Branchweft | Local comparison of exact snapshots, even after a rebase; with a fixed base, paths are grouped as new to review, re-review, no longer in diff, or same as reviewed. |

[Reproduce the rebase case study](https://github.com/metraflaxtech-png/branchweft/blob/main/docs/rebase-case-study.md): 10 files in the whole PR diff, 2 changed paths since the saved review mark, and 8 unchanged PR paths; includes a local comparison with Git range-diff.

[Explore the Click demo](https://metraflaxtech-png.github.io/branchweft/review.html): a simulated review checkpoint in a real release range shows 28 changed paths and 60 still identical to the reviewed snapshot. Switch to Flask to see paths restored to the base.

## Preflight

[<img src="https://raw.githubusercontent.com/metraflaxtech-png/branchweft/main/assets/preflight-hero.png" alt="Branchweft Preflight worktree overview" width="800">](https://metraflaxtech-png.github.io/branchweft/preflight.html)

**Staged a file, then edited it again?** Run `branchweft --preflight`. One screen shows untracked paths, unstaged edits, the staged snapshot, and committed paths ahead of your local upstream. Choose **Edited again** to spot staged files with later edits.

Choose a path to see which snapshots it belongs to. Preflight records path and ref names, never file contents. It does not fetch or change the index. [Explore Flask, Click, and Rich](https://metraflaxtech-png.github.io/branchweft/preflight.html): the committed history is real; the local edits are labeled examples.


In a scratch checkout of [repoweight](https://github.com/metraflaxtech-png/repoweight/tree/a257122c046c5c1377d17139a3e2d9089c11c772), I staged `README.md`, edited it again, then ran Preflight. The two local edits were deliberate; the 14 ahead paths came from comparing the committed tree with the local ref set to [v0.2.0](https://github.com/metraflaxtech-png/repoweight/tree/v0.2.0).

```text
1 untracked  1 unstaged  1 staged  14 ahead
  README.md  [unstaged · staged · ahead]
```

Commit now and the staged README goes in. The later edit stays out.

## Branch history

A diff tells you where a branch ended. Branchweft also shows how it got there: what was touched repeatedly, which commits touched each path, and which paths disappeared from the final comparison. Run it on a local Git checkout. It prints a colored summary and writes a single HTML report you can open offline.

| Terminal | Interactive report |
| --- | --- |
| <img src="https://raw.githubusercontent.com/metraflaxtech-png/branchweft/main/assets/terminal-preview.svg" alt="Terminal summary showing Flask's 36 commits and two history-only paths."> | <a href="https://metraflaxtech-png.github.io/branchweft/"><img src="https://raw.githubusercontent.com/metraflaxtech-png/branchweft/main/assets/report-preview.svg" alt="Report with a commit lane, paths filter and evidence panel."></a> |

## Install

Choose one of the following ways to run Branchweft. Git is required.

| Method | Command |
| --- | --- |
| pip (Python 3.10+) | `pip install "branchweft>=0.8.0"` |
| uvx (run without installing globally) | `uvx branchweft --help` |
| Homebrew | `brew install metraflaxtech-png/tap/branchweft` |
| GitHub CLI extension | `gh extension install metraflaxtech-png/gh-branchweft` |

After installing with pip or Homebrew, run `branchweft --help`. For the GitHub CLI extension, run `gh branchweft --help`; it uses an installed Branchweft, or falls back to uvx or pipx.

## 30-second quickstart

You need Python 3.10+ and Git. No config, network calls, or Python runtime dependencies for the offline commands once installed. The optional `pr` command needs GitHub authentication and network access; the optional `mr` command needs the authenticated GitLab CLI and network access. The Review Delta example uses a repository with at least two commits.

```sh
pip install "branchweft>=0.8.0"
cd your-repo
branchweft --preflight --no-html    # terminal only, no report written
branchweft --reviewed HEAD~1        # terminal + branchweft-review.html
branchweft                         # terminal + branchweft.html
```

Prefer a direct download? Install the [v0.8.0 wheel from GitHub Releases](https://github.com/metraflaxtech-png/branchweft/releases/download/v0.8.0/branchweft-0.8.0-py3-none-any.whl).

Add `--open` to an HTML-generating command to try opening the report in your default browser. Run preflight first: HTML reports written inside the checkout can appear as untracked paths on later preflight runs. For HTML, run `branchweft --preflight` (writes `branchweft-preflight.html`) or choose a report path outside the checkout with `--html`. Use `branchweft --preflight --json` for a structured snapshot (see the [Preflight JSON format](https://github.com/metraflaxtech-png/branchweft/blob/main/docs/preflight-json.md)). **Ahead** uses the shared base of HEAD and the local upstream. It is not what a remote currently knows or a dry-run push. Renames are shown by their two paths; dirty files inside submodules are not scanned. If Git hits the deadline or scan cap, the command fails explicitly rather than claiming the worktree is clean.

A reproducible comparison, a JSON export, or a terminal-only view:

```sh
branchweft --base origin/main --head HEAD --html review.html
branchweft --base origin/main --json > review.json
branchweft --no-html
```

Review Delta also supports [`--json`](https://github.com/metraflaxtech-png/branchweft/blob/main/docs/review-json.md) and `--no-html`; the default report is `branchweft-review.html`. To see a file restored to the fixed base, try the [runnable Review Delta example](https://github.com/metraflaxtech-png/branchweft/blob/main/docs/review-json.md#runnable-example): `dropped.txt` still exists, but no longer appears in the base-to-current diff.

With `--json`, stdout contains only versioned JSON. In the example above, the shell creates `review.json` via `>`.

`--top` and `--color` affect only the terminal summary. JSON output and the data embedded in HTML keep every row without terminal colors.

| Command | What happens on disk |
| --- | --- |
| `branchweft --json` | Writes no files. |
| `branchweft --json --html path.html` | Also writes the HTML report to `path.html`. |
| `branchweft --json --open` | Writes `branchweft.html` and tries to open it in your default browser. |

By default, History writes `branchweft.html`, Preflight writes `branchweft-preflight.html`, and Review Delta writes `branchweft-review.html`. Use `--html PATH` to override the mode-specific default.

- **Commit lane:** Click a bar to see what that commit touched. Merge commits are compared with their first parent.
- **File explorer:** Search a path, filter to the final diff or history-only paths, and select a row to read its commit evidence.
- **What “history only” means:** The path was touched in the scanned commits but isn't in the final path diff. That can happen when a temporary file is added then removed, or an edit is undone. It doesn't prove why it happened.

## GitHub Actions

Add the following workflow to `.github/workflows/review-delta.yml`. It reads the latest submitted, non-dismissed review on the PR, compares that exact commit to the current head, and updates one summary comment. Before the first review, it compares with the PR merge base.

```yaml
name: Review delta
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review]
  pull_request_review:
    types: [submitted, dismissed]
permissions:
  contents: read
  pull-requests: write
concurrency:
  group: branchweft-review-${{ github.event.pull_request.number }}
  cancel-in-progress: true
jobs:
  delta:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
          ref: ${{ github.event.pull_request.head.sha }}
          persist-credentials: false
      - uses: metraflaxtech-png/branchweft@v0.8.0
        id: review
        with:
          comment: 'true'
          fail-on-empty: 'false'
```

Use a fixed, locally available `base-ref` to choose a different grouping base. Set `comment: 'false'` for summary-only runs (and change permissions to `pull-requests: read`). Fork PRs can have read-only tokens: the job summary is always written, and if a comment cannot be written the action returns `summary-only` rather than failing the comparison. Use the PR events above, not `pull_request_target`; the action does not run scripts from the PR checkout. The concurrency group prevents overlapping runs for one PR.

Outputs: `changed-paths`, `reviewed-sha`, `head-sha`, `first-review` and `comment-status`. An empty delta reports zero changed paths and succeeds unless `fail-on-empty` is true. The action can fetch missing exact commits from the PR repository; if a rebased-away review checkpoint cannot be retrieved, it reports that error instead of silently substituting another revision. It includes path names and counts, not source patches.

Give the action step an `id` (as above) to read its outputs in later steps. Pass them through `env:` instead of interpolating them into a shell command, so an output containing shell metacharacters cannot change what runs:

```yaml
      - name: Show review delta
        env:
          CHANGED_PATHS: ${{ steps.review.outputs.changed-paths }}
          FIRST_REVIEW: ${{ steps.review.outputs.first-review }}
          COMMENT_STATUS: ${{ steps.review.outputs.comment-status }}
        run: |
          echo "Changed paths: $CHANGED_PATHS"
          echo "First review: $FIRST_REVIEW"
          echo "Comment status: $COMMENT_STATUS"
```

- `changed-paths` is the number of paths in the review delta, as a decimal string (for example `0` or `3`).
- `first-review` is the string `true` when no earlier submitted review was found, and `false` otherwise.
- `comment-status` is `created` or `updated` for a successful write, `unchanged` when the existing comment already matches, `stale` when the PR head or state changed, `summary-only` when only the job summary was written, and `disabled` when `comment: 'false'` was set.

### Offline report artifact

Generate a review artifact without commenting on the PR or sending its Git history to an outside service. Set checkout depth to 0 so Git can find the merge base. A generated artifact includes paths and commit subjects; check before sharing.

```yaml
name: Branch report
on: pull_request
permissions:
  contents: read
jobs:
  report:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
          ref: ${{ github.event.pull_request.head.sha }}
          persist-credentials: false
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: python -m pip install branchweft==0.8.0
      - run: branchweft --base "$BASE_SHA" --html branch-report.html
        env:
          BASE_SHA: ${{ github.event.pull_request.base.sha }}
      - uses: actions/upload-artifact@v4
        with:
          name: branch-report
          path: branch-report.html
```

## Review Delta details

Both review rounds use the same **exact** base, not a newly calculated merge base. Without a base, the report lists only exact changed paths. With the original PR base, it shows four groups:

| Group | Meaning |
| --- | --- |
| New to review | A path was not in the original base diff, but is now. |
| Re-review | The path is in both review rounds and its committed state changed. |
| No longer in diff | The previously changed path now matches the fixed base. |
| Same as reviewed | The path's committed state is identical to what you reviewed. |

The numbers are paths, not commits or approval decisions. Renames intentionally appear as a removed and added path. Base drift is not hidden: a non-ancestor base produces a warning. A rewritten branch is compared directly; no commit pairing is guessed. For a manually supplied revision, Git may need you to fetch the old reviewed commit first. Because Branchweft compares exact snapshots, reported differences can include upstream changes brought in by a rebase or merge, not only new author edits.

### Local review marks

`branchweft mark [REF]` saves the resolved commit (default: HEAD) for the current branch. `branchweft --since-mark` compares that same commit with the current HEAD, even after a rebase. Add `--base` for the four review groups, or use `--json`, `--no-html`, `--with-patch`, `--word-diff` and `--open` as with `--reviewed`. Reviewing does not advance the mark; run `branchweft mark` again when you finish.

Use `branchweft mark --key pr-123` and `branchweft --since-mark --key pr-123` for a named checkpoint independent of the branch name, including a detached HEAD. Marks are stored in each worktree's local Git directory (`git rev-parse --git-path branchweft-marks.json`), and private worktree refs retain their commits. They are not shared between worktrees. Marking never fetches, writes the working tree or changes the index. A generated HTML report can still create an untracked file; use `--no-html` or `--json` to avoid that.

For scripts, the save and list commands write one JSON document to stdout:

```sh
branchweft mark --json          # save HEAD and print the saved checkpoint
branchweft mark --list --json   # inspect all checkpoints without saving
```

Both documents have `schema_version: 1`. A save returns `kind: "mark"` and a single `mark` object. A list returns `kind: "marks"` and a `marks` array sorted by kind and name, or `[]` when there are none. Each checkpoint contains `kind` (`branch` or `named`), `name` and the full commit `sha`. On error the command exits nonzero and writes the diagnostic to stderr instead of printing JSON.

Source patches are **opt-in** with `--with-patch`. The report shows bounded inline previews (+/− lines); oversized patches are marked truncated. Use Git for the full diff, and check exported HTML or JSON before sharing source. Plain reports include paths, refs and counts but not source text.

Choose `--word-diff` instead of `--with-patch` for a word-level preview on
the same exact review revisions (also supported by `branchweft pr NUMBER`,
`branchweft mr IID` and `--since-mark`). Removed and added runs appear inline as `[-old-]`
and `{+new+}`; horizontal whitespace is included. Counts still describe
changed lines, and binary files show Git's binary notice. This is a preview,
not a patch to apply: use the unified preview or the full Git diff to inspect
exact line breaks and line endings. Both preview modes may contain source text.

To try patch previews outside the checkout in a POSIX shell, use a repository with at least three commits. For a real PR, substitute the last-reviewed and original base SHAs:

```sh
REVIEWED_SHA=HEAD~1
BASE_SHA=HEAD~2
REPORT_DIR=$(mktemp -d)
branchweft --reviewed "$REVIEWED_SHA" --base "$BASE_SHA" --with-patch --html "$REPORT_DIR/branchweft-review.html" --open
```

On Windows, choose an existing directory outside the checkout and pass a report filename there with `--html`.

| Review sample (real commits, simulated checkpoint) | Changed since review | Same as reviewed | Median |
| --- | ---: | ---: | ---: |
| Click | 28 | 60 | 100 ms |
| Flask | 44 | 5 | 87 ms |
| Rich | 2 | 8 | 39 ms |

Five warm runs including analysis and writing HTML with patch previews, excluding clone/startup. [Pinned revisions](https://github.com/metraflaxtech-png/branchweft/blob/main/docs/review-sources.json) · [raw timings](https://github.com/metraflaxtech-png/branchweft/blob/main/docs/review-benchmarks.json) · [rebuild](https://github.com/metraflaxtech-png/branchweft/blob/main/scripts/build_review_demo.py).

## Real demos, measured locally

| Preflight sample | Untracked | Unstaged | Staged | Ahead paths | Median |
| --- | ---: | ---: | ---: | ---: | ---: |
| Flask | 1 | 1 | 1 | 47 | 41 ms |
| Click | 1 | 1 | 1 | 88 | 41 ms |
| Rich | 1 | 1 | 1 | 10 | 84 ms |

Five warm runs per sample, including analysis and writing HTML, on Linux x86_64 with Python 3.12.16 and Git 2.56.1. Excludes checkout and startup. [Raw timings](https://github.com/metraflaxtech-png/branchweft/blob/main/docs/preflight-benchmarks.json) · [rebuild the preflight demo](https://github.com/metraflaxtech-png/branchweft/blob/main/scripts/build_preflight_demo.py).

### Branch history

| Repository / range | Commits | Final paths | History only | Median |
| --- | ---: | ---: | ---: | ---: |
| [Flask](https://github.com/pallets/flask), 3.1.1 → 3.1.3 | 36 | 47 | 2 | 39 ms |
| [Click](https://github.com/pallets/click), 8.2.1 → 8.3.1 | 70 | 85 | 2 | 54 ms |
| [Rich](https://github.com/Textualize/rich), v14.1.0 → v14.2.0 | 4 | 10 | 0 | 21 ms |

Median of five warm runs per comparison, including analysis and HTML write, on Linux x86_64, Python 3.12.16 and Git 2.56.1. Excludes clone time. See [samples](https://github.com/metraflaxtech-png/branchweft/blob/main/docs/benchmarks.json), [pinned commits](https://github.com/metraflaxtech-png/branchweft/blob/main/docs/demo-sources.json), and the [rebuild script](https://github.com/metraflaxtech-png/branchweft/blob/main/scripts/build_demo.py).

| Question | What Branchweft reads |
| --- | --- |
| What will I review? | Git's tree diff from the resolved base to head, with text counts and detected renames. |
| How did we get there? | Up to 120 first-parent commits by default. No blame, source upload, or working-tree changes. |
| What if history is missing or unusually large? | The report flags missing history and omits uncertain history-only totals. The default Git scan has a four-second deadline and output caps, not a speed guarantee for every repo. |

An explicit base is compared from its merge base with head when one exists. For an automatic base, the tool checks the upstream or default branch before falling back to a bounded recent window. See the [design notes](https://github.com/metraflaxtech-png/branchweft/blob/main/docs/design.md) for details.

## Contributing

Start with an [open good first issue](https://github.com/metraflaxtech-png/branchweft/issues?q=is%3Aopen+is%3Aissue+label%3A%22good+first+issue%22) or see the [contributor guide](https://github.com/metraflaxtech-png/branchweft/blob/main/CONTRIBUTING.md).

[MIT](https://github.com/metraflaxtech-png/branchweft/blob/main/LICENSE) · Sangram More
