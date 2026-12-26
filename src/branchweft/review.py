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


def _patches(git, before, after):
    """Pair raw NUL-delimited paths with patch blocks in the same Git output.

    Each patch starts with an unprefixed diff header. A hunk line begins with
    space, +, or -, so even source text resembling a header cannot split it.
    Git's raw list is emitted in the same order, with renames disabled.
    """
    data = git.run("diff", "--raw", "-z", "--patch", "--no-ext-diff", "--no-textconv",
                   "--no-color", "--no-relative", "--no-renames", "--ignore-submodules=none",
                   "--submodule=short", before, after, "--")
    if not data:
        return {}, False
    raw, separator, body = data.partition(b"\0\0")
    fields = raw.split(b"\0")
    blocks = re.split(rb"(?m)(?=^diff --git )", body)
    blocks = blocks[1:] if blocks and blocks[0] == b"" else []
    if not separator or len(fields) % 2 or len(fields) // 2 != len(blocks):
        raise AnalysisError("Git returned patch blocks that cannot be paired safely with paths. Retry without --with-patch.")
    patches = {}
    remaining = TOTAL_PATCH_LIMIT
    truncated = False
    for path, block in zip(fields[1::2], blocks):
        cut = min(PATCH_LIMIT, remaining)
        kept = block[:cut]
        clipped = len(kept) != len(block)
        truncated |= clipped
        remaining -= len(kept)
        patches[path] = {"text": kept.decode("utf-8", "replace"), "truncated": clipped}
    return patches, truncated


def _evidence(row):
    if row is None:
        return None
    return {key: row[key] for key in ("status", "added", "deleted")}


def review_delta(repo: str | Path = ".", *, reviewed: str, head: str = "HEAD",
                 base: str | None = None, timeout: float = 4.0, with_patch: bool = False) -> dict:
    """Compare reviewed and current commits directly, optionally against a fixed base.

    No implicit merge-base substitution: this mode compares the exact snapshots
    supplied. With a base, paths identical to their base state disappear from the
    current review; they may still need the reviewer to acknowledge the removal.
    """
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise AnalysisError("The timeout must be a positive number.")
    for ref in (reviewed, head, base):
        if ref is not None and (not isinstance(ref, str) or not ref or "\0" in ref):
            raise AnalysisError("Git revisions must be non-empty strings.")
    git = _Git(repo, timeout)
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
    patches, patch_truncated = _patches(git, old["sha"], current["sha"]) if with_patch else ({}, False)
    if with_patch and patches.keys() != delta.keys():
        raise AnalysisError("Git returned inconsistent patch paths. Retry without --with-patch.")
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
        "base": anchor, "reviewed": old, "head": current, "includes_patches": with_patch,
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
