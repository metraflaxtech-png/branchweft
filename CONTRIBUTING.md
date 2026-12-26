# Contributing

Python 3.10+ and Git are enough for local use. No project dependencies are needed.

```sh
git clone https://github.com/metraflaxtech-png/branchweft
cd branchweft
python -m pip install -e .
python -m unittest discover -s tests -v
branchweft --html /tmp/branchweft-local.html
```

For an analysis change, add a test with a tiny temporary repository. For a report change, check a narrow viewport and keyboard navigation. Keep reports offline and do not interpolate path names, commit subjects, or other Git-provided data as HTML.

See the [starter issues](https://github.com/metraflaxtech-png/branchweft/issues?q=is%3Aopen+is%3Aissue+label%3A%22good+first+issue%22). If you’re contributing for the first time, please pick one or two open starter issues at a time so other newcomers get a chance to join in too.

## Trace a rename locally

After installing Branchweft, paste this into a shell such as Bash. It creates two commits in a temporary repository and returns you to your original directory.

```sh
(
  set -e
  repo=$(mktemp -d)
  git init -q "$repo"
  cd "$repo"
  git config user.name "Rename example"
  git config user.email "example@example.invalid"
  git config commit.gpgSign false

  printf 'hello\n' > old.txt
  git add old.txt
  git commit -qm "Add old.txt"
  git mv old.txt new.txt
  git commit -qm "Rename old.txt to new.txt"

  git diff --name-status --find-renames HEAD~1 HEAD
  branchweft --base HEAD~1 --head HEAD --html report.html
)
```

Git reports `R100` because the contents are identical. Open the HTML file at the path Branchweft prints. In **Filter by path**, try `old.txt` and `new.txt` in turn. Both find the same `new.txt` row. Select it to see `Previous path: old.txt` in the details.

Git infers renames from content similarity. If you rewrite enough of the file in the same commit, Git can report a deletion and an addition instead, even if you used `git mv`.
