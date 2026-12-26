#!/bin/sh
# Reproduce the exact-snapshot review comparison without a remote or network.
set -eu

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' 0

# Run the checkout's CLI, so no package install or network is required.
branchweft() {
    PYTHONPATH="$root/src" "${PYTHON:-python3}" -m branchweft "$@"
}

# Keep everything inside a disposable repository.
mkdir "$work/case-study"
cd "$work/case-study"
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
git init -q -b main
git config user.name 'Example Maintainer'
git config user.email 'maintainer@example.invalid'
git config commit.gpgsign false
export GIT_AUTHOR_DATE=2025-01-01T00:00:00Z GIT_COMMITTER_DATE=2025-01-01T00:00:00Z
mkdir -p src tests docs
printf 'def parse(value):\n    return value\n' > src/parse.py
printf 'from src.parse import parse\n\nassert parse(" Ada ") == " Ada "\n' > tests/test_parse.py
for n in 1 2 3 4 5 6 7 8; do
    printf '# Chapter %s\n' "$n" > "docs/chapter-$n.md"
done
printf 'Release 1\n' > release.txt
git add .
git commit -qm 'Initial tree'
git switch -qc review
printf 'Release 2\n' > release.txt
git add release.txt
git commit -qm 'Prepare release note'
printf 'def parse(value):\n    return value.strip()\n' > src/parse.py
printf 'from src.parse import parse\n\nassert parse(" Ada ") == "Ada"\n' > tests/test_parse.py
for n in 1 2 3 4 5 6 7 8; do
    printf '\nParser examples.\n' >> "docs/chapter-$n.md"
done
git add src tests docs
git commit -qm 'Reviewed parser changes'
reviewed=$(git rev-parse HEAD)
branchweft mark

git switch -q main
# Main independently lands exactly the release-note change already reviewed.
printf 'Release 2\n' > release.txt
git add release.txt
git commit -qm 'Land release note on main'
git switch -q review
git rebase main --quiet
rebased=$(git rev-parse HEAD)
# A genuine rewrite: different commit, identical reviewed tree.
test "$reviewed" != "$rebased"
git diff --quiet "$reviewed" "$rebased"
printf 'Rebase rewrote the commit; the reviewed tree is unchanged.\n'

# The author makes just two follow-up edits after the rebase.
printf 'def parse(value):\n    return value.strip().lower()\n' > src/parse.py
printf 'from src.parse import parse\n\nassert parse(" Ada ") == "ada"\n' > tests/test_parse.py
git add src tests
git commit -qm 'Normalize parser case'

whole=$(git diff --name-only main...HEAD | wc -l | tr -d '[:space:]')
delta=$(git diff --name-only "$reviewed" HEAD | wc -l | tr -d '[:space:]')
printf '\nWhole PR diff (git diff --name-only main...HEAD): %s paths\n' "$whole"
printf 'Exact review-to-head git diff: %s paths\n\n' "$delta"
test "$whole" = 10
test "$delta" = 2

branchweft --since-mark --no-html
# Check the machine-readable report, not just the displayed rows.
branchweft --since-mark --json | "${PYTHON:-python3}" -c '
import json, sys
report = json.load(sys.stdin)
assert report["summary"]["changed"] == 2, report["summary"]
assert {row["path"] for row in report["files"]} == {"src/parse.py", "tests/test_parse.py"}
'

# The fixed comparison base is current main; its release note is identical
# to what was already reviewed, so the ten PR paths remain comparable.
# Only display the two revised rows; the counts still cover every path.
printf '\nGrouped view (using main as the explicit comparison base):\n'
branchweft --since-mark --base main --no-html --top 2
branchweft --since-mark --base main --json | "${PYTHON:-python3}" -c '
import json, sys
report = json.load(sys.stdin)
assert report["counts"] == {"new": 0, "revised": 2, "dropped": 0, "unchanged": 8}
'
