# Review Delta JSON snapshot

`branchweft --reviewed <commit> --json` writes a single JSON object to stdout
(`schema_version: 1`, `kind: "review_delta"`). This is distinct from the
branch-history and preflight JSON formats. It compares the exact reviewed and
current committed snapshots; it does not inspect the working tree.

Using `--json` without an explicit report option writes no HTML report. To
save the JSON, redirect stdout as shown below. Add `--html <path>` if you
also want an HTML report.

## GitLab.com merge request metadata

The GitLab.com command `branchweft mr IID --project GROUP/PROJECT --reviewed SHA --json` returns the same review-delta schema with an additional `merge_request` object containing the target project path, project-local IID, URL, `checkpoint_source: "explicit"`, and GitLab's exact `diff_refs` (`base_sha`, `head_sha`, `start_sha`). The reviewed SHA is explicitly supplied by the caller, not derived from approval state. The three compared commits must already be available in the local repository. The endpoint's current head and latest diff refs must agree and are rechecked after comparison.

See the [GitLab merge request API](https://docs.gitlab.com/api/merge_requests/) for the diff-ref definitions.

## Runnable example

With Branchweft installed, run these commands in a shell. They create a disposable
repository, not a branch in an existing project.

```sh
demo=$(mktemp -d)
git init -q -b main "$demo/demo"
cd "$demo/demo"
git config user.name "Review example"
git config user.email "example@example.invalid"
git config commit.gpgSign false

printf 'base\n' > revised.txt
printf 'base\n' > dropped.txt
printf 'base\n' > same.txt
printf '\000base' > binary.dat
git add .
git commit -qm "Base"
base=$(git rev-parse HEAD)

printf 'reviewed\n' > revised.txt
printf 'reviewed\n' > dropped.txt
printf 'reviewed\n' > same.txt
printf '\000reviewed' > binary.dat
git add .
git commit -qm "Reviewed changes"

printf 'current\n' > revised.txt
printf 'base\n' > dropped.txt
printf 'new\n' > new.txt
printf '\000current' > binary.dat
git add .
git commit -qm "Changes since review"

branchweft --reviewed HEAD~1 --json > "$demo/exact.json"
branchweft --reviewed HEAD~1 --base "$base" --json > "$demo/fixed.json"
branchweft --reviewed HEAD~1 --base "$base" --with-patch --json > "$demo/patches.json"
```

The first command compares the two commits directly. Its `counts` is
`{"changed": 4}`, and `summary` is:

```json
{
  "changed": 4,
  "previous_paths": null,
  "current_paths": null,
  "added": 3,
  "deleted": 2
}
```

All four rows have group `"changed"`. The second command compares both review
rounds with the same fixed base and produces these counts:

```json
{
  "new": 1,
  "revised": 2,
  "dropped": 1,
  "unchanged": 1
}
```

Its summary has `changed: 4`, `previous_paths: 4`, `current_paths: 4`,
`added: 3`, and `deleted: 2`. The five rows are:

| Path | Group | Previous | Current | Since review |
|---|---|---|---|---|
| `binary.dat` | `revised` | modified | modified | modified |
| `revised.txt` | `revised` | modified | modified | modified |
| `new.txt` | `new` | `null` | added | added |
| `dropped.txt` | `dropped` | modified | `null` | modified |
| `same.txt` | `unchanged` | modified | modified | `null` |

For instance, the complete `dropped.txt` row in `fixed.json` is:

```json
{
  "path": "dropped.txt",
  "group": "dropped",
  "previous": {"status": "modified", "added": 1, "deleted": 1},
  "current": null,
  "since_review": {"status": "modified", "added": 1, "deleted": 1},
  "patch": null
}
```

The file still exists; it was restored to its base contents, so it is no longer
part of the base-to-current diff.

## Key fields

- **`schema_version`, `kind`, `repo`** — The schema number, report type, and
  repository directory name. Use `kind: "review_delta"` to distinguish this
  format from other Branchweft JSON exports.
- **`base`, `reviewed`, `head`** — Each provided revision has a `label` (the
  input revision) and `sha` (the full resolved commit ID). `head` defaults to
  `HEAD`. `base` is `null` unless supplied; this mode does not substitute a
  merge base. Warnings identify non-ancestor revisions or a drifting base.
- **`counts`** — Number of paths in each group. Without a base, only
  `changed` is present. With a fixed base, `new` means absent from the
  reviewed diff but present in the current one, `revised` means the path is
  in both diffs and changed since review, `dropped` means no longer in the
  current diff, and `unchanged` means identical to its reviewed state.
  Renames count as separate removed and added paths.
- **`summary`** — `changed` counts paths in the direct reviewed-to-head
  diff. `previous_paths` and `current_paths` count paths in the two fixed-base
  diffs, or are `null` if no base was supplied. `added` and `deleted` total
  text lines in the direct reviewed-to-head diff, excluding binary line counts.
- **`files`** — Ordered rows grouped as `revised`, `new`, `dropped`,
  `changed`, `unchanged`, then sorted by path within each group. Each row
  holds `path`, `group` and evidence for three comparisons: `previous`
  (base to reviewed), `current` (base to head), and `since_review`
  (reviewed to head). An evidence object has `status`, `added` and
  `deleted`. An absent entry in a comparison is `null`, not a zero-line
  change. Without a base, `previous` and `current` are always `null`.
  Binary files have `added: null` and `deleted: null` inside their evidence
  object, even though they count as changed paths.
- **`includes_patches`, `files[].patch`** — Without either `--with-patch` or `--word-diff`,
  `includes_patches` is `false` and each row's `patch` is `null`.
  The third command sets `includes_patches` to `true`, adding a
  `{"text": "...", "truncated": false}` object for changed paths only.
  The preview compares reviewed to head, not base to either round. It includes
  Git's patch headers and may contain source text (or a binary-diff notice).
  Unchanged rows still have `patch: null`. Previews are capped at 12,000 bytes
  per file and 600,000 bytes across the report; `truncated` flags a clipped
  preview. Use Git for the full patch and review the JSON before sharing it.
  With `--word-diff` instead of `--with-patch`, the same patch object has
  an additional `"format": "word"` field. Its text is Git word-diff porcelain:
  runs beginning with space, `-` or `+` represent unchanged, removed or
  added text; a standalone `~` represents a newline. This is not an applicable
  unified patch and may not show line-ending changes. The same byte budgets
  apply; line counts and path grouping remain unchanged. Pristine unified
  patch objects have no `format` key.
- **`warnings`** — Non-fatal notes such as non-ancestor comparisons or
  truncation. At most 4,000 file rows are returned; if that limit is exceeded,
  a warning reports the displayed and full counts. `counts` and `summary`
  continue to cover all compared paths.
