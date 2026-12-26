"""Local, worktree-specific review checkpoints."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .engine import AnalysisError, _Git, _SHA, _decode

_MAX_MARK_BYTES = 1024 * 1024


def _location(git, key):
    if key is None:
        branch = git.run("symbolic-ref", "--quiet", "HEAD", optional=True)
        if branch is None:
            raise AnalysisError("Detached HEAD has no current branch; use --key NAME for a named mark.")
        label = _decode(branch.removesuffix(b"\n"))
        slot = "branch:" + label
        label = label.removeprefix("refs/heads/")
    else:
        if not key.strip() or not key.isprintable() or len(key) > 200:
            raise AnalysisError("A mark key must be 1–200 printable characters and not blank.")
        slot, label = "key:" + key, key

    raw = git.run("rev-parse", "--git-path", "branchweft-marks.json")
    path = Path(_decode(raw.removesuffix(b"\n")))
    if not path.is_absolute():
        path = Path(git.repo) / path
    # Git's refs/worktree namespace is private to this checkout, like HEAD.
    # A local ref keeps the commit reachable even after reflog expiry and GC.
    pin = "refs/worktree/branchweft-marks/" + hashlib.sha256(
        slot.encode("utf-8", "surrogateescape")
    ).hexdigest()
    return path, slot, label, pin


def _read(path):
    if path.is_symlink():
        raise AnalysisError("Refusing to use a symlink as the local mark file.")
    try:
        with path.open("rb") as reader:
            raw = reader.read(_MAX_MARK_BYTES + 1)
    except FileNotFoundError:
        return {}
    try:
        if len(raw) > _MAX_MARK_BYTES:
            raise ValueError("mark file is too large")
        marks = json.loads(raw)
        if not isinstance(marks, dict) or any(
            not isinstance(k, str) or not isinstance(v, str)
            or not _SHA.fullmatch(v.encode("ascii", "replace"))
            for k, v in marks.items()
        ):
            raise ValueError("invalid mark data")
    except (ValueError, UnicodeError) as exc:
        raise AnalysisError("The local mark file is invalid; repair or move it before using marks.") from exc
    return marks


def save_mark(repo=".", *, ref="HEAD", key=None, timeout=4.0):
    git = _Git(repo, timeout)
    sha = git.resolve(ref)
    if sha is None:
        raise AnalysisError(f"Could not resolve mark revision {ref!r}; provide a locally available commit.")
    path, slot, label, pin = _location(git, key)
    lock = path.with_name(path.name + ".lock")
    # Exclusive lock prevents concurrent writers from losing another mark.
    try:
        writer = lock.open("x", encoding="utf-8", newline="\n")
    except FileExistsError as exc:
        raise AnalysisError("Local marks are locked by another writer; retry when it finishes.") from exc
    replaced = False
    try:
        with writer:
            marks = _read(path)
            marks[slot] = sha
            payload = json.dumps(marks, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
            if len(payload.encode("utf-8")) > _MAX_MARK_BYTES:
                raise AnalysisError("Local mark file is full; no marks were changed.")
            writer.write(payload)
        # Avoid running a repository's reference-transaction hooks. This is a
        # private checkpoint, not a branch, tag, or worktree/index edit.
        git.run("-c", "core.hooksPath=/dev/null", "update-ref", pin, sha)
        lock.replace(path)
        replaced = True
    finally:
        if not replaced:
            lock.unlink(missing_ok=True)
    return label, sha


def load_mark(repo=".", *, key=None, timeout=4.0):
    git = _Git(repo, timeout)
    path, slot, label, _ = _location(git, key)
    sha = _read(path).get(slot)
    if sha is None:
        command = "branchweft mark" if key is None else "branchweft mark --key NAME"
        raise AnalysisError(f"No review mark saved for {label!r}. Run {command} after reviewing a commit.")
    if git.resolve(sha) != sha:
        raise AnalysisError(f"The saved mark for {label!r} is no longer available locally. Save a new mark or restore the commit.")
    return sha


def list_marks(repo=".", *, timeout=4.0):
    """Return saved marks as sorted (kind, name, sha) rows without changing them."""
    git = _Git(repo, timeout)
    path, _, _, _ = _location(git, "list")
    rows = []
    for slot, sha in _read(path).items():
        kind, _, name = slot.partition(":")
        if kind == "branch":
            name = name.removeprefix("refs/heads/")
            rows.append(("branch", name, sha))
        elif kind == "key":
            rows.append(("named", name, sha))
    return sorted(rows)
