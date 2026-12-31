"""Look up a personal GitHub review checkpoint without changing the checkout."""
from __future__ import annotations

import base64
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit

from .action import ActionError, GitHub, exact_sha, latest_review
from .engine import AnalysisError, _Git, _decode
from .review import review_delta


_REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+")


def repository_name(value):
    if not isinstance(value, str) or not _REPOSITORY.fullmatch(value) or value.split("/")[1] in {".", ".."}:
        raise ActionError("Use a GitHub repository in owner/name form.")
    return value


def remote_repository(value):
    """Recognize GitHub HTTPS and SSH remotes, not lookalike domains."""
    if value.startswith("git@github.com:"):
        path = value[len("git@github.com:"):]
    else:
        try:
            url = urlsplit(value)
            if (url.scheme not in {"https", "ssh", "git"} or url.hostname != "github.com"
                    or url.port is not None or url.password or url.query or url.fragment
                    or (url.username is not None and (url.scheme != "ssh" or url.username != "git"))):
                return None
        except ValueError:
            return None
        path = url.path.removeprefix("/")
    try:
        return repository_name(path.removesuffix(".git"))
    except ActionError:
        return None


def local_repository(git):
    names = git.run("remote", optional=True)
    candidates = {}
    for name in _decode(names or b"").splitlines():
        url = git.run("remote", "get-url", "--", name, optional=True)
        if url:
            repo = remote_repository(_decode(url).removesuffix("\n"))
            if repo:
                candidates[name] = repo
    if "origin" in candidates:
        return candidates["origin"]
    unique = {value.lower(): value for value in candidates.values()}
    if len(unique) == 1:
        return next(iter(unique.values()))
    raise ActionError("Cannot identify a single GitHub remote. Specify --repo owner/name.")


def github_token():
    """Use a token already available to this process or the authenticated CLI."""
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        gh = shutil.which("gh")
        if gh:
            try:
                result = subprocess.run([gh, "auth", "token", "--hostname", "github.com"],
                                        stdin=subprocess.DEVNULL, capture_output=True,
                                        timeout=10, check=True, text=True)
                token = result.stdout.strip()
            except (OSError, subprocess.SubprocessError):
                pass
    if not token or not re.fullmatch(r"[!-~]+", token):
        raise ActionError("Authenticate with gh auth login or set GH_TOKEN for github.com.")
    return token


def _clean_env():
    # Ignore inherited Git configuration, including URL rewrites and custom
    # helpers, for the temporary object store. No contributor code is executed.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_COUNT="0",
               GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    return env


def _fetch_commit(repo, sha, repository, token):
    git = _Git(repo, 15, env=_clean_env())
    # The store may already contain the commit, including objects from the
    # user's local checkout. Never change their worktree, index, refs or config.
    if git.resolve(sha) == sha:
        return
    env = _clean_env()
    env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
               GIT_CONFIG_VALUE_0="AUTHORIZATION: basic " +
               base64.b64encode(f"x-access-token:{token}".encode()).decode())
    try:
        subprocess.run([git.git, "-C", str(repo), "-c", "core.hooksPath=" + os.devnull,
                        "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
                        "-c", "http.followRedirects=false", "fetch", "--no-tags",
                        "--no-recurse-submodules", "--no-write-fetch-head",
                        f"https://github.com/{repository}.git", sha],
                       env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=30, check=True)
    except (OSError, subprocess.SubprocessError):
        raise ActionError(f"Commit {sha[:12]} is unavailable. An old review commit may no longer be fetchable; run from a checkout that retains it.") from None
    if _Git(repo, 15, env=_clean_env()).resolve(sha) != sha:
        raise ActionError("Fetched commit is unavailable.")


def _checkpoint(api, repository, number):
    user = api.request("/user")
    if not isinstance(user, dict) or not isinstance(user.get("login"), str) or not user["login"]:
        raise ActionError("Could not identify the authenticated GitHub user.")
    path = f"/repos/{repository}/pulls/{number}"
    pr = api.request(path)
    try:
        if pr["base"]["repo"]["full_name"].lower() != repository.lower():
            raise ActionError("The pull request does not belong to the requested repository.")
        head, base = exact_sha(pr["head"]["sha"]), exact_sha(pr["base"]["sha"])
    except (KeyError, TypeError, AttributeError):
        raise ActionError("GitHub returned incomplete pull request details.") from None
    login = user["login"]
    user_id = user.get("id")
    reviews = []
    for row in api.pages(path + "/reviews"):
        if not isinstance(row, dict):
            raise ActionError("GitHub returned an invalid review.")
        author = row.get("user")
        if not isinstance(author, dict):
            continue
        same_user = (author["id"] == user_id if user_id is not None and author.get("id") is not None
                     else str(author.get("login", "")).lower() == login.lower())
        if same_user:
            reviews.append(row)
    try:
        reviewed = latest_review(reviews)
    except (TypeError, ValueError):
        raise ActionError("GitHub returned an invalid review checkpoint.") from None
    if reviewed is None:
        raise ActionError(f"No submitted, non-dismissed review by {login} on {repository}#{number}. Submit a review before comparing its changes.")
    return login, reviewed, head, base


def _object_store(git):
    """Find local objects, including those from a linked worktree, if available."""
    path = git.run("rev-parse", "--path-format=absolute", "--git-path", "objects", optional=True)
    if not path:
        return None
    path = _decode(path).removesuffix("\n").removesuffix("\r")
    if "\n" in path or "\r" in path:
        return None
    return Path(path).as_posix() if Path(path).is_dir() else None


def pr_delta(number, *, repository=None, checkout=".", timeout=15.0, with_patch=False, word_diff=False,
             api_factory=GitHub, token_factory=github_token, ensure_commit=_fetch_commit):
    """Compare the authenticated reviewer's latest submitted commit to the PR head."""
    if with_patch and word_diff:
        raise ActionError("Choose either unified or word diff previews, not both.")
    git = _Git(checkout, timeout)
    repository = repository_name(repository) if repository is not None else local_repository(git)
    if type(number) is not int or number <= 0:
        raise ActionError("Pull request number must be positive.")
    token = token_factory()
    api = api_factory("https://api.github.com", token)
    login, reviewed, head, base = _checkpoint(api, repository, number)
    objects = _object_store(git)
    with tempfile.TemporaryDirectory(prefix="branchweft-pr-") as temp:
        scratch = Path(temp) / "objects.git"
        try:
            subprocess.run([git.git, "init", "--quiet", "--bare", "--template=", str(scratch)],
                           env=_clean_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=15, check=True)
        except (OSError, subprocess.SubprocessError):
            raise ActionError("Could not initialize a temporary Git repository.") from None
        if objects:
            # Git parses alternate object paths as LF-delimited records.
            # Binary writes avoid CRLF translation on Windows.
            (scratch / "objects" / "info" / "alternates").write_bytes(os.fsencode(objects) + b"\n")
        for sha in dict.fromkeys((reviewed, head, base)):
            ensure_commit(scratch, sha, repository, token)
        temporary_git = _Git(scratch, timeout, env=_clean_env())
        anchor = temporary_git.run("merge-base", base, head, optional=True)
        if not anchor:
            raise ActionError("No merge base is available for the current PR. Fetch full history or use a full local checkout.")
        anchor = exact_sha(anchor.decode("ascii").strip())
        report = review_delta(scratch, reviewed=reviewed, head=head, base=anchor,
                              timeout=timeout, with_patch=with_patch, word_diff=word_diff, _git_env=_clean_env())
    # Do not claim that a superseded force-push is the current head.
    current = api.request(f"/repos/{repository}/pulls/{number}")
    try:
        if exact_sha(current["head"]["sha"]) != head or exact_sha(current["base"]["sha"]) != base:
            raise ActionError("The PR head or base changed during comparison; run the command again.")
    except (KeyError, TypeError):
        raise ActionError("GitHub returned incomplete pull request details.") from None
    report["repo"] = f"{repository}#{number}"
    report["pull_request"] = {"repository": repository, "number": number, "reviewer": login,
                              "url": f"https://github.com/{repository}/pull/{number}"}
    return report
