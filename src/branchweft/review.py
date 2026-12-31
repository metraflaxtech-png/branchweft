"""Compare the exact committed snapshots from two review rounds."""
from __future__ import annotations

import math
import re
from pathlib import Path

from .engine import AnalysisError, _Git, _decode, _net

GROUPS = ("new", "revised", "dropped", "unchanged")
LABELS = {
    "new": "New to review",
    "revised": "Re-review",
    "dropped": "No longer in diff",
    "unchanged": "Same as reviewed",
    "changed": "Changed since review",
}
ROW_LIMIT = 4000
PATCH_LIMIT = 12_000
TOTAL_PATCH_LIMIT = 600_000


def _changes(git, before, after):
    # Path identity is intentional here: rename heuristics can produce different
    # pairs in each comparison. Keep old/new paths separate and comparable.
    return _net(git.run("diff", "--no-ext-diff", "--no-textconv", "--no-color",
                        "--no-relative", "--no-renames", "--ignore-submodules=none",
                        "--raw", "--numstat", "-z", before, after, "--"))


def _patches(git, before, after, *, word_diff=False):
    """Pair raw NUL-delimited paths with patch blocks in the same Git output.

    Each patch starts with an unprefixed diff header. A hunk line begins with
    space, +, or -, so even source text resembling a header cannot split it.
    Git's raw list is emitted in the same order, with renames disabled.
    """
    # Porcelain prefixes every run, and represents newlines with "~" lines.
    # Explicit regex includes horizontal whitespace rather than hiding it.
    word_args = ("--word-diff=porcelain", "--word-diff-regex=[^[:space:]]+|[[:blank:]]+|.") if word_diff else ()
    data = git.run("diff", "--raw", "-z", "--patch", "--no-ext-diff", "--no-textconv",
                   "--no-color", "--no-relative", "--no-renames", "--ignore-submodules=none",
                   "--submodule=short", *word_args, before, after, "--")
    if not data:
        return {}, False
    raw, separator, body = data.partition(b"\0\0")
    fields = raw.split(b"\0")
    blocks = iter(re.split(rb"(?m)(?=^diff --git )", body))
    option = "--word-diff" if word_diff else "--with-patch"
    error = f"Git returned patch blocks that cannot be paired safely with paths. Retry without {option}."
    if not separator or len(fields) % 2 or next(blocks) != b"":
        raise AnalysisError(error)
    patches = {}
    remaining = TOTAL_PATCH_LIMIT
    truncated = False
    for raw_entry, path in zip(fields[::2], fields[1::2]):
        entry = re.fullmatch(rb":([0-7]{6}) ([0-7]{6}) [0-9a-f]+ [0-9a-f]+ ([ADMT])", raw_entry)
        block = next(blocks, b"")
        if not entry or not path or path in patches or not block:
            raise AnalysisError(error)
        if entry[3] == b"T":
            # Git emits one raw type change, but deletes and recreates the path
            # in two adjacent patches. Check both headers before consuming it.
            second = next(blocks, b"")
            header = block.partition(b"\n")[0]
            if (entry[1][:3] == entry[2][:3]
                    or not block.startswith(header + b"\ndeleted file mode " + entry[1] + b"\n")
                    or not second.startswith(header + b"\nnew file mode " + entry[2] + b"\n")):
                raise AnalysisError(error)
            block += second
        cut = min(PATCH_LIMIT, remaining)
        kept = block[:cut]
        clipped = len(kept) != len(block)
        truncated |= clipped
        remaining -= len(kept)
        text = kept.decode("utf-8", "replace")
        if word_diff or entry[3] == b"T":
            # Replacement characters may expand invalid UTF-8; bound the
            # actual serialized text too, without cutting a UTF-8 character.
            encoded = text.encode("utf-8")
            if len(encoded) > cut:
                text = encoded[:cut].decode("utf-8", "ignore")
                clipped = truncated = True
            remaining -= max(0, len(text.encode("utf-8")) - len(kept))
        patches[path] = {"text": text, "truncated": clipped}
        if word_diff:
            patches[path]["format"] = "word"
    if next(blocks, None) is not None:
        raise AnalysisError(error)
    return patches, truncated


def _evidence(row):
    if row is None:
        return None
    return {key: row[key] for key in ("status", "added", "deleted")}


def review_delta(repo: str | Path = ".", *, reviewed: str, head: str = "HEAD",
                 base: str | None = None, timeout: float = 4.0, with_patch: bool = False,
                 word_diff: bool = False, _git_env=None) -> dict:
    """Compare reviewed and current commits directly, optionally against a fixed base.

    No implicit merge-base substitution: this mode compares the exact snapshots
    supplied. With a base, paths identical to their base state disappear from the
    current review; they may still need the reviewer to acknowledge the removal.
    """
    if with_patch and word_diff:
        raise AnalysisError("Choose either unified or word diff previews, not both.")
    include_patches = with_patch or word_diff
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise AnalysisError("The timeout must be a positive number.")
    for ref in (reviewed, head, base):
        if ref is not None and (not isinstance(ref, str) or not ref or "\0" in ref):
            raise AnalysisError("Git revisions must be non-empty strings.")
    git = _Git(repo, timeout, env=_git_env)
    top = git.run("rev-parse", "--show-toplevel", optional=True)
    if top is None:
        if git.run("rev-parse", "--is-bare-repository", optional=True) != b"true\n":
            raise AnalysisError("No Git repository found at the requested path.")
        top = git.run("rev-parse", "--absolute-git-dir")
    name = Path(_decode(top.removesuffix(b"\n"))).name

    def resolve(label, role):
        sha = git.resolve(label)
        if not sha:
            raise AnalysisError(f"Could not resolve {role} revision {label!r}; provide a locally available commit.")
        return {"sha": sha, "label": label}

    old = resolve(reviewed, "reviewed")
    current = resolve(head, "head")
    anchor = resolve(base, "base") if base is not None else None
    warnings = []
    if git.run("merge-base", "--is-ancestor", old["sha"], current["sha"], optional=True) is None:
        warnings.append("The reviewed commit is not an ancestor visible locally. Comparing the two exact snapshots, not a history range.")
    if anchor and any(git.run("merge-base", "--is-ancestor", anchor["sha"], ref["sha"],
                              optional=True) is None for ref in (old, current)):
        warnings.append("The fixed base is not an ancestor visible for both revisions. Base drift may be included; verify that this is the intended comparison.")

    delta = _changes(git, old["sha"], current["sha"])
    patches, patch_truncated = (_patches(git, old["sha"], current["sha"], word_diff=word_diff)
                                if include_patches else ({}, False))
    if include_patches and patches.keys() != delta.keys():
        raise AnalysisError("Git returned inconsistent patch paths. Retry without " + ("--word-diff." if word_diff else "--with-patch."))
    if patch_truncated:
        warnings.append("Patch previews are truncated at per-file or report byte limits; use Git for the full patch.")
    before = _changes(git, anchor["sha"], old["sha"]) if anchor else {}
    after = _changes(git, anchor["sha"], current["sha"]) if anchor else {}
    rows = []
    counts = dict.fromkeys(GROUPS if anchor else ("changed",), 0)
    for path in set(delta) | set(before) | set(after):
        if anchor:
            if path not in delta:
                group = "unchanged"
            elif path not in before:
                group = "new"
            elif path not in after:
                group = "dropped"
            else:
                group = "revised"
        else:
            group = "changed"
        counts[group] += 1
        rows.append({"path": _decode(path), "group": group,
                     "previous": _evidence(before.get(path)),
                     "current": _evidence(after.get(path)),
                     "since_review": _evidence(delta.get(path)),
                     "patch": patches.get(path)})
    priority = {key: i for i, key in enumerate(("revised", "new", "dropped", "changed", "unchanged"))}
    rows.sort(key=lambda r: (priority[r["group"]], r["path"]))
    if len(rows) > ROW_LIMIT:
        warnings.append(f"Showing {ROW_LIMIT:,} of {len(rows):,} paths. Totals cover all compared paths.")
    git.check()
    return {
        "schema_version": 1, "kind": "review_delta", "repo": name,
        "base": anchor, "reviewed": old, "head": current, "includes_patches": include_patches,
        "counts": counts, "summary": {"changed": len(delta), "previous_paths": len(before) if anchor else None,
                                       "current_paths": len(after) if anchor else None,
                                       "added": sum(row["added"] or 0 for row in delta.values()),
                                       "deleted": sum(row["deleted"] or 0 for row in delta.values())},
        "files": rows[:ROW_LIMIT], "warnings": warnings,
    }


def terminal(report, *, color, limit, plain):
    def paint(value, code):
        return f"\x1b[{code}m{value}\x1b[0m" if color else str(value)

    old, head = report["reviewed"], report["head"]
    stats = report["summary"]
    lines = [
        f"{paint('BRANCHWEFT / REVIEW DELTA', '1;36')}  {plain(report['repo'])}",
        f"Reviewed {plain(old['label'])} ({old['sha'][:8]}) → {plain(head['label'])} ({head['sha'][:8]})",
        f"{stats['changed']} changed paths  ·  +{stats['added']} / -{stats['deleted']} text lines since review",
    ]
    if report["base"]:
        lines.append("  ".join(f"{paint(report['counts'][key], code)} {LABELS[key].lower()}"
                               for key, code in zip(GROUPS, ("32", "33", "35", "36"))))
    shown = report["files"][:limit]
    for row in shown:
        lines.append(f"  {plain(row['path'])}  [{LABELS[row['group']]}]")
    omitted = len(report["files"]) - len(shown)
    if limit > 0 and omitted > 0:
        noun = "path" if omitted == 1 else "paths"
        lines.append(f"  ... {omitted:,} more {noun} omitted by --top")
    lines.extend(f"  Note: {plain(w)}" for w in report["warnings"])
    return "\n".join(lines)
