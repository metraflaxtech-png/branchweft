"""GitHub pull request review summaries, with a read-only Git comparison."""
from __future__ import annotations

import base64
import html
import json
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .engine import AnalysisError, _Git
from .review import LABELS, review_delta

MARKER = "<!-- branchweft-review-delta:v1 -->"
BOT = "github-actions[bot]"
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
MAX_PAGES = 100
MAX_RESPONSE = 8 * 1024 * 1024


class ActionError(Exception):
    """A configuration or API error that is safe to report."""


class ApiError(ActionError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"GitHub API returned HTTP {status}.")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def flag(value, name):
    normalized = value.strip().lower()
    if normalized not in {"true", "false"}:
        raise ActionError(f"{name} must be true or false.")
    return normalized == "true"


def exact_sha(value):
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise ActionError("Expected a full Git commit SHA.")
    return value


def github_url(value):
    url = urllib.parse.urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ActionError("GitHub URL must be an HTTPS URL.")
    return value.rstrip("/")


class GitHub:
    def __init__(self, root, token):
        self.root = github_url(root)
        self.token = token
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, path, method="GET", payload=None):
        req = urllib.request.Request(
            self.root + path, method=method,
            data=json.dumps(payload).encode("utf-8") if payload is not None else None,
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                     "Content-Type": "application/json", "User-Agent": "branchweft-review-action",
                     "X-GitHub-Api-Version": "2022-11-28"},
        )
        try:
            with self.opener.open(req, timeout=20) as response:
                data = response.read(MAX_RESPONSE + 1)
        except urllib.error.HTTPError as exc:
            raise ApiError(exc.code) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise ActionError("Could not reach the GitHub API.") from None
        if len(data) > MAX_RESPONSE:
            raise ActionError("GitHub API response exceeded the size limit.")
        try:
            return json.loads(data)
        except (ValueError, UnicodeError):
            raise ActionError("GitHub API returned invalid JSON.") from None

    def pages(self, path):
        for page in range(1, MAX_PAGES + 1):
            rows = self.request(f"{path}?per_page=100&page={page}")
            if not isinstance(rows, list):
                raise ActionError("GitHub API returned an unexpected list.")
            yield from rows
            if len(rows) < 100:
                return
        raise ActionError("GitHub API pagination exceeded the limit; refusing a partial result.")


def latest_review(rows):
    """Use the newest submitted, non-dismissed review; ignore pending drafts."""
    eligible = []
    for row in rows:
        if row.get("state") not in {"APPROVED", "CHANGES_REQUESTED", "COMMENTED"}:
            continue
        if not row.get("submitted_at") or not row.get("commit_id"):
            continue
        eligible.append((row["submitted_at"], row.get("id", 0), exact_sha(row["commit_id"])))
    return max(eligible)[2] if eligible else None


def require_commit(repo, sha, server, repository, token):
    """Fetch an exact missing checkpoint rather than silently changing it."""
    exact_sha(sha)
    git = _Git(repo, 15)
    if git.resolve(sha) == sha:
        return sha
    # Only fetch from the trusted event's repository, never a PR-provided remote.
    url = f"{github_url(server)}/{repository}.git"
    env = git.env.copy()
    env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"http.{github_url(server)}/.extraheader",
               GIT_CONFIG_VALUE_0="AUTHORIZATION: basic " +
               base64.b64encode(f"x-access-token:{token}".encode()).decode())
    try:
        subprocess.run([git.git, "-C", str(repo), "-c", "core.hooksPath=" + os.devnull,
                        "-c", "protocol.file.allow=never", "-c", "http.followRedirects=false",
                        "fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
                        url, sha], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=30, check=True)
    except (OSError, subprocess.SubprocessError):
        raise ActionError(f"Commit {sha[:12]} is unavailable. Use a full checkout; an old review commit may no longer be fetchable.") from None
    if _Git(repo, 15).resolve(sha) != sha:
        raise ActionError("Fetched commit is unavailable.")
    return sha


def resolve_base(repo, base_input, base_sha, head):
    git = _Git(repo, 15)
    if base_input:
        result = git.resolve(base_input)
        if not result:
            raise ActionError("base-ref cannot be resolved in the checkout.")
        return exact_sha(result)
    result = git.run("merge-base", base_sha, head, optional=True)
    if not result:
        raise ActionError("No merge base is available. Fetch full PR history or supply base-ref.")
    return exact_sha(result.decode("ascii").strip())


def safe_path(path):
    # JSON escaping keeps controls/surrogates visible and bounds each path.
    compact = json.dumps(path, ensure_ascii=True)[1:-1]
    return html.escape(compact[:240] + ("…" if len(compact) > 240 else ""))


def render(report, first_review):
    nums = report["summary"]
    lines = [
        MARKER, "### Branchweft · Review Delta", "",
        ("No submitted review yet; comparing with the PR base." if first_review
         else "Comparing the exact last reviewed commit with the current PR head."),
        "", f"Reviewed: `{report['reviewed']['sha']}`",
        f"Head: `{report['head']['sha']}`", "",
        f"**{nums['changed']} changed paths** (+{nums['added']} / -{nums['deleted']} text lines).",
    ]
    if report["base"]:
        lines.append(" · ".join(f"{report['counts'][key]} {LABELS[key].lower()}"
                               for key in ("new", "revised", "dropped", "unchanged")))
    if not nums["changed"]:
        lines.extend(["", "No committed paths changed since this checkpoint."])
    else:
        rows = [row for row in report["files"] if row["since_review"] is not None]
        lines.append("")
        for row in rows[:20]:
            lines.append(f"- <code>{safe_path(row['path'])}</code> — {LABELS[row['group']]}")
        if nums["changed"] > 20:
            lines.append(f"- … {nums['changed'] - 20} more changed paths.")
    for warning in report["warnings"]:
        lines.extend(["", f"Note: {html.escape(warning)}"])
    return "\n".join(lines) + "\n"


def sticky_comment(api, repo, number, head, body):
    """Never edit user-authored marker lookalikes or post after a stale head."""
    pr = api.request(f"/repos/{repo}/pulls/{number}")
    if exact_sha(pr["head"]["sha"]) != head or pr.get("state") != "open":
        return "stale"
    comments = api.pages(f"/repos/{repo}/issues/{number}/comments")
    existing = [c for c in comments if (c.get("user") or {}).get("login") == BOT
                and (c.get("user") or {}).get("type") == "Bot"
                and isinstance(c.get("body"), str)
                and c["body"].splitlines()[:1] == [MARKER]]
    # Recheck after pagination; a newer push may have arrived meanwhile.
    pr = api.request(f"/repos/{repo}/pulls/{number}")
    if exact_sha(pr["head"]["sha"]) != head or pr.get("state") != "open":
        return "stale"
    if existing:
        comment = min(existing, key=lambda c: c["id"])
        if comment["body"] == body:
            return "unchanged"
        api.request(f"/repos/{repo}/issues/comments/{int(comment['id'])}", "PATCH", {"body": body})
        return "updated"
    api.request(f"/repos/{repo}/issues/{number}/comments", "POST", {"body": body})
    return "created"


def append(path, text):
    with Path(path).open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def run(env, api_factory=GitHub, ensure_commit=require_commit):
    summary_path = env["GITHUB_STEP_SUMMARY"]
    output_path = env["GITHUB_OUTPUT"]
    try:
        comment = flag(env.get("BRANCHWEFT_COMMENT", "true"), "comment")
        fail_empty = flag(env.get("BRANCHWEFT_FAIL_ON_EMPTY", "false"), "fail-on-empty")
        token = env.get("BRANCHWEFT_TOKEN", "")
        if not token:
            raise ActionError("The workflow needs a GitHub token with pull-requests: read.")
        repo = env["GITHUB_REPOSITORY"]
        if not REPO.fullmatch(repo):
            raise ActionError("Invalid GitHub repository.")
        event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        pr = event.get("pull_request")
        if not isinstance(pr, dict) or env.get("GITHUB_EVENT_NAME") not in {"pull_request", "pull_request_review"}:
            raise ActionError("Run this action on pull_request or pull_request_review, not pull_request_target.")
        if pr["base"]["repo"]["full_name"].lower() != repo.lower():
            raise ActionError("The event does not belong to this repository.")
        number = pr.get("number")
        if type(number) is not int or number < 1:
            raise ActionError("Invalid pull request number.")
        workspace = Path(env["GITHUB_WORKSPACE"])
        head = exact_sha(pr["head"]["sha"])
        base = exact_sha(pr["base"]["sha"])
        server = github_url(env["GITHUB_SERVER_URL"])
        api = api_factory(env["GITHUB_API_URL"], token)
        reviewed = latest_review(api.pages(f"/repos/{repo}/pulls/{number}/reviews"))
        first = reviewed is None
        for sha in {head, base, *([reviewed] if reviewed else [])}:
            ensure_commit(workspace, sha, server, repo, token)
        anchor = resolve_base(workspace, env.get("BRANCHWEFT_BASE_REF", ""), base, head)
        reviewed = reviewed or anchor
        report = review_delta(workspace, reviewed=reviewed, head=head, base=anchor, timeout=15)
        body = render(report, first)
        append(summary_path, body + "\n")
        status = "disabled"
        if comment:
            try:
                status = sticky_comment(api, repo, number, head, body)
            except ActionError:
                # A read-only fork token can still publish a job summary.
                # Do not retry a potentially successful POST or edit.
                status = "summary-only"
                append(summary_path, "Comment unavailable; the job summary is the report.\n")
        changed = report["summary"]["changed"]
        for key, value in (("changed-paths", changed), ("reviewed-sha", reviewed), ("head-sha", head),
                           ("first-review", str(first).lower()), ("comment-status", status)):
            append(output_path, f"{key}={value}\n")
        return 1 if fail_empty and changed == 0 else 0
    except (ActionError, AnalysisError, KeyError, OSError, ValueError, TypeError) as exc:
        # No credentials or raw API responses are included in the visible error.
        message = str(exc) if isinstance(exc, ActionError) else "Could not compute the review delta. Verify the event, checkout and Git revisions."
        append(summary_path, f"### Branchweft · Review Delta\n\n{html.escape(message)}\n")
        return 2


def main(env):
    try:
        return run(env)
    except (KeyError, OSError):
        print("branchweft: missing or unwritable GitHub Actions output files")
        return 2
