"""Read GitLab.com merge request metadata and compare a supplied checkpoint."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from urllib.parse import quote

from .action import ActionError, MAX_RESPONSE
from .engine import _Git
from .pr import _clean_env, _object_store
from .review import review_delta

_PROJECT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)+")
_SHA = re.compile(r"[0-9a-f]{40}")


def project_path(value):
    if not isinstance(value, str) or not _PROJECT.fullmatch(value):
        raise ActionError("Use a GitLab.com project path such as group/subgroup/project.")
    return value


def _sha(value):
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise ActionError("Expected a full 40-character Git commit SHA.")
    return value


def _api_request(endpoint, cwd, timeout):
    """Delegate authentication to glab; never collect its credentials or stderr."""
    glab = shutil.which("glab")
    if not glab:
        raise ActionError("Install glab and authenticate to gitlab.com before comparing a merge request.")
    deadline = time.monotonic() + timeout
    try:
        process = subprocess.Popen(
            [glab, "api", "--hostname", "gitlab.com", "--method", "GET", endpoint],
            cwd=cwd, env=_clean_env(), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
    except OSError:
        raise ActionError("Could not start glab.") from None
    result = []

    def read():
        try:
            with process.stdout as pipe:
                result.append(pipe.read(MAX_RESPONSE + 1))
        except OSError:
            pass

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(max(deadline - time.monotonic(), 0))
    try:
        if reader.is_alive():
            raise ActionError("GitLab API request timed out.")
        if not result:
            raise ActionError("Could not read the GitLab API response.")
        if len(result[0]) > MAX_RESPONSE:
            raise ActionError("GitLab API response exceeded the size limit.")
        if process.wait(timeout=max(deadline - time.monotonic(), 0)):
            raise ActionError("glab could not read the GitLab merge request. Check access with glab.")
    except subprocess.TimeoutExpired:
        raise ActionError("GitLab API request timed out.") from None
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    try:
        return json.loads(result[0])
    except (ValueError, UnicodeError):
        raise ActionError("GitLab API returned invalid JSON.") from None


def _snapshot(response, project, iid):
    try:
        if (type(response["iid"]) is not int or response["iid"] != iid
                or response["web_url"] != f"https://gitlab.com/{project}/-/merge_requests/{iid}"):
            raise ActionError("GitLab returned a different merge request.")
        refs = response["diff_refs"]
        base, head, start = (_sha(refs[key]) for key in ("base_sha", "head_sha", "start_sha"))
        if _sha(response["sha"]) != head:
            raise ActionError("GitLab diff refs are not ready for the current head; retry later.")
    except (KeyError, TypeError):
        raise ActionError("GitLab returned incomplete merge request diff refs; retry later.") from None
    return base, head, start


def mr_delta(iid, *, project, reviewed, checkout=".", timeout=15.0,
             with_patch=False, word_diff=False, request=_api_request):
    """Compare a user-supplied SHA with GitLab's current exact diff snapshot."""
    if with_patch and word_diff:
        raise ActionError("Choose either unified or word diff previews, not both.")
    if type(iid) is not int or iid <= 0:
        raise ActionError("Merge request IID must be positive.")
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0.2 <= timeout <= 30:
        raise ActionError("Timeout must be between 0.2 and 30 seconds.")
    project = project_path(project)
    reviewed = _sha(reviewed)
    git = _Git(checkout, timeout, env=_clean_env())
    objects = _object_store(git)
    if not objects:
        raise ActionError("Run from a local checkout that contains the reviewed and current commits.")
    endpoint = f"projects/{quote(project, safe='')}/merge_requests/{iid}"
    with tempfile.TemporaryDirectory(prefix="branchweft-mr-") as temp:
        base, head, start = _snapshot(request(endpoint, temp, timeout), project, iid)
        scratch = Path(temp) / "objects.git"
        try:
            subprocess.run(
                [git.git, "init", "--quiet", "--bare", "--template=", str(scratch)],
                env=_clean_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=timeout, check=True,
            )
        except (OSError, subprocess.SubprocessError):
            raise ActionError("Could not initialize a temporary Git repository.") from None
        (scratch / "objects" / "info" / "alternates").write_bytes(os.fsencode(objects) + b"\n")
        temporary_git = _Git(scratch, timeout, env=_clean_env())
        for sha in dict.fromkeys((reviewed, head, base)):
            if temporary_git.resolve(sha) != sha:
                raise ActionError(f"Commit {sha[:12]} is unavailable locally. Fetch or retain the exact commit first.")
        report = review_delta(scratch, reviewed=reviewed, head=head, base=base,
                              timeout=timeout, with_patch=with_patch, word_diff=word_diff, _git_env=_clean_env())
        current = _snapshot(request(endpoint, temp, timeout), project, iid)
        if current != (base, head, start):
            raise ActionError("The merge request diff refs changed during comparison; run again.")
    report["repo"] = f"{project}!{iid}"
    report["reviewed"]["label"] = "explicit checkpoint"
    report["merge_request"] = {
        "project": project, "iid": iid, "checkpoint_source": "explicit",
        "url": f"https://gitlab.com/{project}/-/merge_requests/{iid}",
        "diff_refs": {"base_sha": base, "head_sha": head, "start_sha": start},
    }
    return report
