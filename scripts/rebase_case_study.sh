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
# Don't inherit an enclosing hook's repository, index or commit identity.
local_vars=$(git rev-parse --local-env-vars)
for name in $local_vars; do
    unset "$name"
done
unset GIT_AUTHOR_NAME GIT_AUTHOR_EMAIL GIT_COMMITTER_NAME GIT_COMMITTER_EMAIL
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
git init -q -b main --object-format=sha1 --template=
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
old_base=$(git rev-parse HEAD)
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

# Compare tools on the same two ranges. range-diff reports commit-series
# relationships, not the count of paths a reviewer should reopen.
printf '\nCommit-series comparison (git range-diff):\n'
git range-diff --no-color "$old_base..$reviewed" "main..HEAD"

# Wall-clock timing includes fresh command startup, captures output in memory,
# and excludes fixture creation. These commands produce different artifacts.
"${PYTHON:-python3}" - "$old_base" "$reviewed" "$root" <<'PYBENCH'
import json
import os
import statistics
import subprocess
import sys
import time

old_base, reviewed, root = sys.argv[1:]
env = dict(os.environ, PYTHONPATH=os.path.join(root, "src"))
commands = {
    "git range-diff (commit series)": ["git", "range-diff", "--no-color",
                                      f"{old_base}..{reviewed}", "main..HEAD"],
    "git diff (changed paths)": ["git", "diff", "--name-only", reviewed, "HEAD"],
    "branchweft (grouped JSON)": [sys.executable, "-m", "branchweft",
                                  "--since-mark", "--base", "main", "--json"],
}

def run(command):
    started = time.perf_counter()
    result = subprocess.run(command, env=env, capture_output=True, check=True)
    return result.stdout, (time.perf_counter() - started) * 1000

outputs = {}
samples = {name: [] for name in commands}
for _ in range(2):
    for name, command in commands.items():
        outputs[name], _ = run(command)
for _ in range(20):
    for name, command in commands.items():
        actual, elapsed = run(command)
        assert actual == outputs[name], name
        samples[name].append(elapsed)
assert set(outputs["git diff (changed paths)"].decode().splitlines()) == {
    "src/parse.py", "tests/test_parse.py"
}
report = json.loads(outputs["branchweft (grouped JSON)"])
assert report["counts"] == {"new": 0, "revised": 2, "dropped": 0, "unchanged": 8}
print("\n20 warm runs per command; median elapsed ms and stdout bytes")
for name, timings in samples.items():
    print(f"{name}: {statistics.median(timings):.3f} ms, {len(outputs[name])} bytes")
PYBENCH
