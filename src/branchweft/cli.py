"""Command-line entry point and safe, single-file report export."""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import webbrowser
from importlib.resources import files

from . import __version__
from .engine import AnalysisError, analyze
from .marks import list_marks, load_mark, save_mark
from .preflight import preflight, terminal as preflight_summary
from .review import review_delta, terminal as review_summary
from .action import ActionError
from .pr import pr_delta
from .mr import mr_delta

REPORT_MARK = "<!--BRANCHWEFT_REPORT_V1-->"
DATA_MARK = "<!--BRANCHWEFT_DATA-->"


def render_report(reports: list[dict]) -> str:
    """Render an offline report without treating Git-controlled strings as markup."""
    kind = reports[0].get("kind") if reports else None
    template_name = {"preflight": "preflight.html", "review_delta": "review.html"}.get(kind, "report.html")
    template = files("branchweft").joinpath(template_name).read_text(encoding="utf-8")
    if template.count(DATA_MARK) != 1:
        raise ValueError("report template is missing its data slot")
    # The HTML parser can close a script element even when it holds only JSON.
    data = json.dumps({"reports": reports}, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return template.replace(DATA_MARK, data, 1) + "\n" + REPORT_MARK + "\n"


def write_report(path: Path, reports: list[dict], *, force: bool = False) -> None:
    """Atomically replace a generated report, but protect unrelated files."""
    path = path.expanduser()
    if not path.parent.is_dir():
        raise OSError(f"parent directory does not exist: {path.parent} (for {path}); create it first or choose another --html path")
    if path.is_symlink():
        raise OSError(f"refusing to replace a symlink: {path}")
    if path.exists() and not force:
        with path.open("rb") as old:
            old.seek(max(0, path.stat().st_size - 128))
            if not old.read().rstrip().endswith(REPORT_MARK.encode("ascii")):
                raise OSError(f"{path} already exists and is not a Branchweft report; choose --html or use --force")
    html = render_report(reports)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False,
        ) as writer:
            temp = Path(writer.name)
            writer.write(html)
        os.replace(temp, path)
        temp = None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def plain(value: object) -> str:
    """Prevent control sequences and invisible Unicode from reaching a terminal."""
    return "".join(char if char.isprintable() else repr(char)[1:-1] for char in str(value))


def emit(text: str, stream) -> None:
    """Keep Unicode on modern terminals and escape only unavailable characters."""
    encoding = getattr(stream, "encoding", None)
    if encoding:
        try:
            text.encode(encoding)
        except UnicodeEncodeError:
            text = text.replace("→", "->")
            if encoding.lower() in {"ascii", "us-ascii"}:
                text = text.replace("·", "|")
            text = text.encode(encoding, errors="backslashreplace").decode(encoding)
    print(text, file=stream)


def summary(report: dict, *, color: bool, limit: int) -> str:
    def paint(text: str, code: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if color else text

    nums = report["summary"]
    base = report.get("base") or {}
    head = report.get("head") or {}
    label = lambda ref: plain(ref.get("label") or (ref.get("sha") or "")[:8] or "empty")
    lines = [
        f"{paint('BRANCHWEFT', '1;36')}  {plain(report['repo'])}  {label(base)} → {label(head)}",
        (
            f"{nums['commits']} commits  ·  {nums['net_files']} files in final diff  ·  "
            f"{paint(str(nums['history_only']), '1;35')} history-only"
        ),
        f"{paint('+' + str(nums['added']), '32')} / {paint('-' + str(nums['deleted']), '31')} text lines in final diff",
    ]
    if limit:
        order = sorted(report["files"], key=lambda f: (bool(f["net"]), -f["touches"], f["path"]))
        if order:
            lines.append("")
        for hit in order[:limit]:
            path = plain(hit["path"])
            if hit.get("old_path") and hit.get("old_path") != hit["path"]:
                path = f"{plain(hit['old_path'])} → {path}"
            tag = paint("history only", "35") if not hit["net"] else paint(plain(hit["status"]), "36")
            lines.append(f"  {hit['touches']:>3}  {path}  [{tag}]")
        omitted = len(order) - limit
        if omitted > 0:
            lines.append(f"  ... {omitted} more path{'s' if omitted != 1 else ''} omitted by --top")
    lines.extend(f"  Note: {plain(w)}" for w in report.get("warnings", []))
    return "\n".join(lines)


def _bounded_int(value: str) -> int:
    try:
        count = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a whole number") from exc
    if not 1 <= count <= 500:
        raise argparse.ArgumentTypeError("must be between 1 and 500")
    return count


def _timeout(value: str) -> float:
    try:
        duration = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if not math.isfinite(duration) or not 0.2 <= duration <= 30:
        raise argparse.ArgumentTypeError("must be between 0.2 and 30 seconds")
    return duration


def _mark_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="branchweft mark", description="Save a local review checkpoint for this branch or a named key.",
    )
    parser.add_argument("ref", nargs="?", default=None, help="local commit to mark (default: HEAD)")
    parser.add_argument("--repo", default=".", help="path to a local Git repository")
    parser.add_argument("--key", metavar="NAME", help="save under a custom name instead of the current branch")
    parser.add_argument("--timeout", type=_timeout, default=4.0, metavar="SECONDS", help="Git operation deadline")
    parser.add_argument("--list", action="store_true", help="list saved review marks without changing them")
    parser.add_argument("--json", action="store_true", help="emit versioned JSON for a saved mark or mark list")
    args = parser.parse_args(argv)
    if args.list and (args.ref is not None or args.key is not None):
        parser.error("--list cannot be combined with a ref or --key")
    try:
        if args.list:
            rows = list_marks(args.repo, timeout=args.timeout)
            if args.json:
                print(json.dumps({
                    "schema_version": 1, "kind": "marks",
                    "marks": [{"kind": kind, "name": name, "sha": sha} for kind, name, sha in rows],
                }, ensure_ascii=True, allow_nan=False))
            else:
                if not rows:
                    emit("No saved review marks.", sys.stdout)
                for kind, name, sha in rows:
                    emit(f"{kind} {plain(name)}: {sha}", sys.stdout)
            return 0
        label, sha = save_mark(args.repo, ref="HEAD" if args.ref is None else args.ref, key=args.key, timeout=args.timeout)
    except (AnalysisError, OSError, ValueError) as exc:
        emit(f"branchweft: {plain(exc)}", sys.stderr)
        return 2
    if args.json:
        print(json.dumps({
            "schema_version": 1, "kind": "mark",
            "mark": {
                "kind": "branch" if args.key is None else "named",
                "name": label, "sha": sha,
            },
        }, ensure_ascii=True, allow_nan=False))
    else:
        emit(f"Saved review mark for {plain(label)}: {sha}", sys.stdout)
    return 0


def _pr_main(argv: list[str], *, merge_request: bool = False) -> int:
    parser = argparse.ArgumentParser(
        prog="branchweft mr" if merge_request else "branchweft pr",
        description=("Compare an explicit checkpoint with the current GitLab.com merge request diff."
                     if merge_request else
                     "Compare your latest submitted GitHub review with the current pull request head."),
    )
    if merge_request:
        parser.add_argument("number", type=int, help="positive GitLab merge request IID")
        parser.add_argument("--project", required=True, metavar="GROUP/PROJECT", help="target GitLab.com project path (subgroups supported)")
        parser.add_argument("--reviewed", required=True, metavar="SHA", help="exact locally available reviewed commit (not inferred from approvals)")
        parser.add_argument("--repo", default=".", metavar="PATH", help="local Git checkout containing all three commits")
    else:
        parser.add_argument("number", type=int, help="positive GitHub pull request number")
        parser.add_argument("--repo", metavar="OWNER/NAME", help="GitHub repository (default: current checkout's remote)")
    parser.add_argument("--timeout", type=_timeout, default=15.0, metavar="SECONDS", help="Git analysis deadline and each API request timeout" if merge_request else "Git analysis deadline")
    parser.add_argument("--top", type=int, default=10, metavar="N", help="terminal file rows, 0 for none")
    patch_mode = parser.add_mutually_exclusive_group()
    patch_mode.add_argument("--with-patch", action="store_true", help="include bounded source patch previews")
    patch_mode.add_argument("--word-diff", action="store_true", help="include bounded word-level diff previews")
    parser.add_argument("--html", type=Path, metavar="PATH", help="HTML output (default: branchweft-review.html)")
    parser.add_argument("--no-html", action="store_true", help="print a summary without writing a report")
    parser.add_argument("--json", action="store_true", help="emit versioned JSON; no HTML unless requested")
    parser.add_argument("--open", action="store_true", help="open the completed HTML in your default browser")
    parser.add_argument("--force", action="store_true", help="replace an existing non-Branchweft output file")
    parser.add_argument("--color", choices=("auto", "always", "never"), default="auto")
    args = parser.parse_args(argv)
    if args.number <= 0:
        parser.error("merge request IID must be positive" if merge_request else "pull request number must be positive")
    if args.top < 0:
        parser.error("--top must not be negative")
    if args.no_html and (args.html or args.open):
        parser.error("--no-html cannot be combined with --html or --open")
    output = None if args.no_html or (args.json and not (args.html or args.open)) else args.html or Path("branchweft-review.html")
    try:
        if merge_request:
            report = mr_delta(args.number, project=args.project, reviewed=args.reviewed,
                              checkout=args.repo, timeout=args.timeout, with_patch=args.with_patch,
                              word_diff=args.word_diff)
        else:
            report = pr_delta(args.number, repository=args.repo, timeout=args.timeout,
                              with_patch=args.with_patch, word_diff=args.word_diff)
        if output is not None:
            write_report(output, [report], force=args.force)
    except (ActionError, AnalysisError, OSError, ValueError) as exc:
        emit(f"branchweft: {plain(exc)}", sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=True, allow_nan=False))
    else:
        color = args.color == "always" or (
            args.color == "auto" and sys.stdout.isatty()
            and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"
        )
        emit(review_summary(report, color=color, limit=args.top, plain=plain), sys.stdout)
        if output is not None:
            emit(f"\nReport: {plain(output.resolve())}", sys.stdout)
    if args.open and output is not None:
        try:
            opened = webbrowser.open(output.resolve().as_uri())
        except webbrowser.Error:
            opened = False
        if not opened:
            print("branchweft: report saved; could not launch a browser", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["mark"]:
        return _mark_main(argv[1:])
    if argv[:1] == ["pr"]:
        return _pr_main(argv[1:])
    if argv[:1] == ["mr"]:
        return _pr_main(argv[1:], merge_request=True)
    parser = argparse.ArgumentParser(
        prog="branchweft", description="See the work a Git branch did, not just the diff it left behind.",
        epilog="Save a review checkpoint with branchweft mark [REF], or look up a previous GitHub review with branchweft pr NUMBER. Use branchweft mr IID with an explicit GitLab.com review checkpoint. Use --help after each command for options.",
    )
    parser.add_argument("repo", nargs="?", default=None, help="path to a local Git repository")
    parser.add_argument("--repo", dest="repo_named", metavar="PATH", help="path to a local Git repository (named alternative to the positional checkout)")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preflight", action="store_true", help="compare untracked, unstaged, staged and ahead paths")
    mode.add_argument("--reviewed", metavar="REF", help="compare the exact last-reviewed commit with --head; optional --base groups review paths")
    mode.add_argument("--since-mark", action="store_true", help="compare the saved local review mark with --head")
    parser.add_argument("--key", metavar="NAME", help="use a custom saved mark with --since-mark")
    patch_mode = parser.add_mutually_exclusive_group()
    patch_mode.add_argument("--with-patch", action="store_true", help="include bounded source patch previews in a review-delta report")
    patch_mode.add_argument("--word-diff", action="store_true", help="include bounded word-level diff previews in a review-delta report")
    parser.add_argument("--base", help="explicit base ref (exact snapshot in review-delta mode)")
    parser.add_argument("--head", help="head ref (default: HEAD)")
    parser.add_argument("--max-commits", type=_bounded_int, default=None, metavar="N", help="history window, 1–500")
    parser.add_argument("--timeout", type=_timeout, default=4.0, metavar="SECONDS", help="analysis deadline")
    parser.add_argument("--top", type=int, default=10, metavar="N", help="terminal file rows, 0 for none")
    parser.add_argument("--html", type=Path, metavar="PATH", help="HTML output (default: branchweft.html)")
    parser.add_argument("--no-html", action="store_true", help="print a summary without writing a report")
    parser.add_argument("--json", action="store_true", help="emit versioned JSON; no HTML unless --html or --open is supplied")
    parser.add_argument("--open", action="store_true", help="open the completed HTML in your default browser")
    parser.add_argument("--force", action="store_true", help="replace an existing non-Branchweft output file")
    parser.add_argument("--color", choices=("auto", "always", "never"), default="auto")
    args = parser.parse_args(argv)
    if args.repo is not None and args.repo_named is not None:
        parser.error("give the checkout either positionally or with --repo, not both")
    args.repo = args.repo_named if args.repo_named is not None else args.repo if args.repo is not None else "."
    if args.top < 0:
        parser.error("--top must not be negative")
    if args.no_html and (args.html or args.open):
        parser.error("--no-html cannot be combined with --html or --open")
    if args.preflight and (args.base or args.head is not None or args.max_commits is not None):
        parser.error("--preflight uses the current worktree and cannot take a history range")
    if args.head is None:
        args.head = "HEAD"
    review_mode = args.reviewed is not None or args.since_mark
    if args.key is not None and not args.since_mark:
        parser.error("--key requires --since-mark")
    if args.with_patch and not review_mode:
        parser.error("--with-patch requires --reviewed or --since-mark")
    if args.word_diff and not review_mode:
        parser.error("--word-diff requires --reviewed or --since-mark")
    if review_mode and args.max_commits is not None:
        parser.error("--reviewed and --since-mark compare exact snapshots, not a history window")
    default_output = Path("branchweft-preflight.html" if args.preflight else
                          "branchweft-review.html" if review_mode else "branchweft.html")
    output = None if args.no_html or (args.json and not (args.html or args.open)) else args.html or default_output
    try:
        if args.preflight:
            report = preflight(args.repo, timeout=args.timeout)
        elif review_mode:
            reviewed = load_mark(args.repo, key=args.key, timeout=args.timeout) if args.since_mark else args.reviewed
            report = review_delta(args.repo, reviewed=reviewed, head=args.head, base=args.base, timeout=args.timeout, with_patch=args.with_patch, word_diff=args.word_diff)
        else:
            report = analyze(args.repo, base=args.base, head=args.head, max_commits=120 if args.max_commits is None else args.max_commits, timeout=args.timeout)
        if output is not None:
            write_report(output, [report], force=args.force)
    except (AnalysisError, OSError, ValueError) as exc:
        emit(f"branchweft: {plain(exc)}", sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=True, allow_nan=False))
    else:
        color = args.color == "always" or (
            args.color == "auto" and sys.stdout.isatty()
            and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"
        )
        if args.preflight:
            text = preflight_summary(report, color=color, limit=args.top, plain=plain)
        elif review_mode:
            text = review_summary(report, color=color, limit=args.top, plain=plain)
        else:
            text = summary(report, color=color, limit=args.top)
        emit(text, sys.stdout)
        if output is not None:
            emit(f"\nReport: {plain(output.resolve())}", sys.stdout)
    if args.open and output is not None:
        try:
            opened = webbrowser.open(output.resolve().as_uri())
        except webbrowser.Error:
            opened = False
        if not opened:
            print("branchweft: report saved; could not launch a browser", file=sys.stderr)
    return 0
