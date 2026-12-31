"""Read the pre-commit boundary and the branch's local upstream snapshot."""

from __future__ import annotations

from pathlib import Path

from .engine import AnalysisError, _Git, _decode, _fields, _SHA

LANES = ("untracked", "unstaged", "staged", "ahead")
LABELS = {"untracked": "Untracked", "unstaged": "Unstaged", "staged": "Staged", "ahead": "Ahead"}
CODES = {
    "A": "added", "D": "deleted", "M": "modified", "R": "renamed", "C": "copied",
    "T": "type changed", "U": "unmerged",
}
ROW_LIMIT = 4000


def _status(raw):
    rows, headers = {}, {}
    records = iter(_fields(raw))
    for item in records:
        kind = item[:1]
        if kind == b"#":
            key, _, value = item[2:].partition(b" ")
            headers[key] = _decode(value)
            continue
        old = None
        if kind in (b"1", b"2", b"u"):
            fields = item.split(b" ", {b"1": 8, b"2": 9, b"u": 10}[kind])
            expected = {b"1": 9, b"2": 10, b"u": 11}[kind]
            if len(fields) != expected or len(fields[1]) != 2:
                raise AnalysisError("Git returned an invalid status record.")
            path = _decode(fields[-1])
            ix, wt = fields[1].decode("ascii")
            if kind == b"2":
                source = next(records, None)
                if not source:
                    raise AnalysisError("Git returned a rename without a source path.")
                old = _decode(source)
        elif kind == b"?":
            path = _decode(item[2:])
        else:
            raise AnalysisError("Git returned an unsupported status record.")
        row = rows.setdefault(path, {"path": path, "lanes": {}})
        if kind == b"?":
            row["lanes"]["untracked"] = "not in index"
        elif kind == b"u":
            # There is no next commit snapshot while conflicts remain.
            row["conflict"] = True
            row["lanes"]["unstaged"] = "unmerged"
        else:
            if ix != ".":
                row["lanes"]["staged"] = CODES.get(ix, "changed")
            if wt != ".":
                row["lanes"]["unstaged"] = CODES.get(wt, "changed")
            if old is not None:
                row["old_path"] = old
    return rows, headers


def _without_external_filters(git):
    # A status refresh can compare worktree bytes using an attribute clean
    # filter. Keep external programs disabled, even in a configured checkout.
    raw = git.run("config", "--null", "--name-only", "--get-regexp",
                  r"^filter\..*\.(clean|process|required)$", optional=True)
    keys = set(_decode(key) for key in _fields(raw)) if raw else set()
    overrides = []
    for key in sorted(keys):
        overrides.extend(("-c", key + ("=false" if key.endswith(".required") else "=")))
    return overrides


def _committed(git, rows, headers, warnings):
    upstream = headers.get(b"branch.upstream")
    if not upstream:
        return "No upstream configured. The local lanes are still available."
    head = git.resolve("HEAD")
    upstream_sha = git.resolve("@{upstream}")
    if not head or not upstream_sha:
        return "The local upstream or HEAD commit is unavailable."
    bases = git.run("merge-base", "--all", upstream_sha, head, optional=True)
    if not bases or not _SHA.fullmatch(bases.strip()):
        return "No single shared base is available; ahead paths are unknown."
    entries = _fields(git.run("diff", "--name-status", "-z", "--no-ext-diff", "--no-textconv",
                              "--no-relative", "--no-renames", "--ignore-submodules=none",
                              bases.strip().decode("ascii"), head, "--"))
    if len(entries) % 2:
        raise AnalysisError("Git returned an incomplete committed path list.")
    for status, path in zip(entries[::2], entries[1::2]):
        path = _decode(path)
        rows.setdefault(path, {"path": path, "lanes": {}})["lanes"]["ahead"] = CODES.get(
            _decode(status), "changed",
        )
    if headers.get(b"branch.ab", "+0 -0").split()[-1] != "-0":
        warnings.append("Branches have diverged or are behind. Ahead paths show local changes since the shared base, not a push preview.")
    return None


def preflight(repo: str | Path = ".", *, timeout: float = 4.0) -> dict:
    git = _Git(repo, timeout)
    where = git.run("rev-parse", "--is-inside-work-tree", optional=True)
    if where != b"true\n":
        raise AnalysisError("Preflight needs a Git worktree.")
    root = git.run("rev-parse", "--show-toplevel")
    configured = _without_external_filters(git)
    raw = git.run(*configured, "status", "--porcelain=v2", "-z", "--branch", "--ahead-behind",
                  "--untracked-files=all", "--no-renames", "--ignore-submodules=dirty")
    rows, headers = _status(raw)
    warnings = []
    if configured:
        warnings.append("External Git filters were disabled. Worktree status can differ from your configured Git status.")
    ahead_note = _committed(git, rows, headers, warnings)
    counts = {lane: sum(lane in r["lanes"] for r in rows.values()) for lane in LANES}
    overlap = sum("staged" in r["lanes"] and "unstaged" in r["lanes"] for r in rows.values())
    conflicts = sum(r.get("conflict", False) for r in rows.values())
    ordered = sorted(rows.values(), key=lambda r: (
        not r.get("conflict"), not ("staged" in r["lanes"] and "unstaged" in r["lanes"]), r["path"],
    ))
    if len(ordered) > ROW_LIMIT:
        warnings.append(f"Showing {ROW_LIMIT:,} of {len(ordered):,} paths; totals cover all parsed paths.")
    if conflicts:
        warnings.append("Resolve unmerged paths before committing. Staged rows are not a committable snapshot yet.")
    git.check()
    return {
        "schema_version": 1, "kind": "preflight",
        "repo": Path(_decode(root.removesuffix(b"\n"))).name,
        "branch": headers.get(b"branch.head", "(unknown)"),
        "upstream": headers.get(b"branch.upstream"),
        "ahead_note": ahead_note, "counts": counts, "overlap": overlap,
        "conflicts": conflicts, "files": ordered[:ROW_LIMIT], "warnings": warnings,
    }


def terminal(report, *, color, limit, plain):
    def tint(value, code):
        return f"\x1b[{code}m{value}\x1b[0m" if color else str(value)
    lines = [
        f"{tint('BRANCHWEFT / PREFLIGHT', '1;36')}  {plain(report['repo'])} · {plain(report['branch'])}",
        "  ".join(f"{tint('—' if lane == 'ahead' and report['ahead_note'] else report['counts'][lane], code)} {LABELS[lane].lower()}"
                  for lane, code in zip(LANES, ("35", "33", "32", "36"))),
    ]
    if report.get("conflicts"):
        lines.append(tint(f"{report['conflicts']} conflicted path(s) need resolution before committing.", "1;31"))
    if report["overlap"]:
        lines.append(tint(f"{report['overlap']} path(s) staged and edited again; only the staged version enters the commit.", "1;33"))
    for file in report["files"][:limit]:
        present = " · ".join(LABELS[lane].lower() for lane in LANES if lane in file["lanes"])
        if file.get("conflict"):
            present = f"{present} · unmerged" if present else "unmerged"
        lines.append(f"  {plain(file['path'])}  [{present}]")
    if 0 < limit < len(report["files"]):
        omitted = len(report["files"]) - limit
        lines.append(f"  ... {omitted} more path{'s' if omitted != 1 else ''} omitted by --top")
    if report["ahead_note"]:
        lines.append(f"  Ahead: {report['ahead_note']}")
    lines.extend(f"  Note: {warning}" for warning in report["warnings"])
    return "\n".join(lines)
