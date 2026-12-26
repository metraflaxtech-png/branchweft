import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from branchweft.action import (
    MARKER,
    ActionError,
    ApiError,
    GitHub,
    latest_review,
    render,
    run,
    sticky_comment,
)


class API:
    def __init__(self, reviews=(), comments=(), head=None, denied=False, heads=None, states=None):
        self.reviews, self.comments = list(reviews), list(comments)
        self.head, self.denied = head, denied
        self.heads = list(heads) if heads is not None else None
        self.states = list(states) if states is not None else None
        self.calls = []

    def pages(self, path):
        return iter(self.reviews if path.endswith("/reviews") else self.comments)

    def request(self, path, method="GET", payload=None):
        self.calls.append((path, method, payload))
        if method == "GET":
            head = self.heads.pop(0) if self.heads else self.head
            state = self.states.pop(0) if self.states else "open"
            return {"head": {"sha": head}, "state": state}
        if self.denied:
            raise ApiError(403)
        return {}


def review(sha, timestamp, state="APPROVED", identifier=1):
    return {"commit_id": sha, "submitted_at": timestamp, "state": state, "id": identifier}


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "--initial-branch=main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.test")
        self.base = self.commit("base")
        (self.repo / "first.txt").write_text("first\n")
        self.head = self.commit("change")
        self.event = self.root / "event.json"
        self.summary = self.root / "summary"
        self.outputs = self.root / "outputs"
        self.env = {
            "GITHUB_STEP_SUMMARY": str(self.summary), "GITHUB_OUTPUT": str(self.outputs),
            "GITHUB_REPOSITORY": "example/project", "GITHUB_EVENT_PATH": str(self.event),
            "GITHUB_EVENT_NAME": "pull_request", "GITHUB_WORKSPACE": str(self.repo),
            "GITHUB_SERVER_URL": "https://github.com", "GITHUB_API_URL": "https://api.github.com",
            "BRANCHWEFT_TOKEN": "test-token",
        }

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def execute(self, api):
        self.event.write_text(json.dumps({"pull_request": {"number": 1,
            "head": {"sha": self.head}, "base": {"sha": self.base, "repo": {"full_name": "example/project"}}}}))
        return run(self.env, lambda *_: api)

    def test_first_review_empty_review_list(self):
        api = API(head=self.head)
        self.assertEqual(self.execute(api), 0)
        self.assertIn("first-review=true", self.outputs.read_text())
        self.assertIn("changed-paths=1", self.outputs.read_text())
        self.assertIn("comment-status=created", self.outputs.read_text())
        self.assertEqual(api.calls[-1][1], "POST")
        self.assertIn(MARKER, self.summary.read_text())
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_empty_delta_and_fail_on_empty(self):
        self.env["BRANCHWEFT_FAIL_ON_EMPTY"] = "true"
        api = API(reviews=[review(self.head, "2026-01-01T00:00:00Z")], head=self.head)
        self.assertEqual(self.execute(api), 1)
        self.assertIn("changed-paths=0", self.outputs.read_text())
        self.assertIn("No committed paths changed", self.summary.read_text())
        self.assertIn("first-review=false", self.outputs.read_text())

    def test_fork_permission_fallback_and_disabled_comment(self):
        api = API(head=self.head, denied=True)
        self.assertEqual(self.execute(api), 0)
        self.assertIn("comment-status=summary-only", self.outputs.read_text())
        self.assertIn("Comment unavailable", self.summary.read_text())
        self.env["BRANCHWEFT_COMMENT"] = "false"
        api = API(head=self.head)
        self.assertEqual(self.execute(api), 0)
        self.assertEqual(api.calls, [])
        self.assertIn("comment-status=disabled", self.outputs.read_text())

    def test_exact_review_after_rebase(self):
        old = self.head
        self.git("checkout", "-qb", "rewritten", self.base)
        (self.repo / "different.txt").write_text("different\n")
        self.head = self.commit("rewritten")
        api = API(reviews=[review(old, "2026-01-01T00:00:00Z")], head=self.head)
        self.assertEqual(self.execute(api), 0)
        self.assertIn("reviewed-sha=" + old, self.outputs.read_text())
        self.assertIn("changed-paths=2", self.outputs.read_text())
        self.assertIn("not an ancestor", self.summary.read_text())

    def test_explicit_base_and_reject_target_event(self):
        self.env["BRANCHWEFT_BASE_REF"] = self.head
        api = API(head=self.head)
        self.assertEqual(self.execute(api), 0)
        self.assertIn("changed-paths=0", self.outputs.read_text())
        self.env["GITHUB_EVENT_NAME"] = "pull_request_target"
        self.assertEqual(self.execute(api), 2)

    def test_sticky_comment_edit_and_spoof(self):
        spoof = {"id": 1, "body": MARKER, "user": {"login": "contributor", "type": "User"}}
        own = {"id": 2, "body": MARKER + "\nold", "user": {"login": "github-actions[bot]", "type": "Bot"}}
        api = API(comments=[spoof, own], head=self.head)
        self.assertEqual(sticky_comment(api, "example/project", 1, self.head, MARKER + "\nnew"), "updated")
        self.assertEqual(api.calls[-1][0], "/repos/example/project/issues/comments/2")
        self.assertEqual(api.calls[-1][1], "PATCH")
        self.assertEqual(sticky_comment(api, "example/project", 1, self.head, own["body"]), "unchanged")
        self.assertEqual(sticky_comment(api, "example/project", 1, self.base, "x"), "stale")

    def test_latest_review_ignores_dismissed_pending_and_sorts(self):
        self.assertEqual(latest_review([
            review(self.head, "2026-01-01T00:00:00Z"),
            review(self.base, "2026-01-02T00:00:00Z", "CHANGES_REQUESTED"),
            review(self.head, "2026-01-03T00:00:00Z", "DISMISSED"),
            review(self.head, "2026-01-04T00:00:00Z", "PENDING"),
        ]), self.base)

    def test_review_query_failure_is_not_a_first_review(self):
        api = API(head=self.head)
        with patch.object(api, "pages", side_effect=ApiError(403)):
            self.assertEqual(self.execute(api), 2)
        self.assertIn("HTTP 403", self.summary.read_text())
        self.assertFalse(self.outputs.exists())

    def test_missing_old_review_fails_instead_of_substituting_base(self):
        api = API(reviews=[review("f" * 40, "2026-01-01T00:00:00Z")], head=self.head)
        self.event.write_text(json.dumps({"pull_request": {"number": 1,
            "head": {"sha": self.head}, "base": {"sha": self.base, "repo": {"full_name": "example/project"}}}}))
        def ensure(repo, sha, server, repository, token):
            if sha == "f" * 40:
                raise ActionError("Commit unavailable.")
        self.assertEqual(run(self.env, lambda *_: api, ensure), 2)
        self.assertIn("Commit unavailable", self.summary.read_text())
        self.assertFalse(self.outputs.exists())

    def test_api_paginates_instead_of_ignoring_older_pages(self):
        api = GitHub("https://api.github.com", "token")
        with patch.object(api, "request", side_effect=[list(range(100)), [100]]) as request:
            self.assertEqual(list(api.pages("/reviews")), list(range(101)))
        self.assertEqual([c.args[0] for c in request.call_args_list],
                         ["/reviews?per_page=100&page=1", "/reviews?per_page=100&page=2"])

    def test_path_markup_is_escaped_and_limited(self):
        report = {"reviewed": {"sha": self.base}, "head": {"sha": self.head}, "base": None,
                  "summary": {"changed": 21, "added": 2, "deleted": 1},
                  "files": [{"path": "</code><!--evil-->\n@someone", "group": "changed", "since_review": {}}
                            for _ in range(21)], "warnings": []}
        body = render(report, False)
        self.assertNotIn("<!--evil-->", body)
        self.assertEqual(body.count("&lt;/code&gt;"), 20)
        self.assertIn("1 more changed paths", body)

    def test_head_changes_while_reading_comments_is_stale_new_comment(self):
        api = API(heads=[self.head, self.base])
        self.assertEqual(self.execute(api), 0)
        self.assertIn("comment-status=stale", self.outputs.read_text())
        self.assertEqual(api.calls, [("/repos/example/project/pulls/1", "GET", None)] * 2)

    def test_head_changes_while_reading_comments_is_stale_existing_comment(self):
        api = API(comments=[{"id": 7, "body": MARKER + "\nold", "user": {"login": "github-actions[bot]", "type": "Bot"}}], heads=[self.head, self.base])
        self.assertEqual(self.execute(api), 0)
        self.assertIn("comment-status=stale", self.outputs.read_text())
        self.assertEqual(api.calls, [("/repos/example/project/pulls/1", "GET", None)] * 2)

    def test_pr_closes_while_reading_comments_is_stale(self):
        api = API(head=self.head, states=["open", "closed"])
        self.assertEqual(self.execute(api), 0)
        self.assertIn("comment-status=stale", self.outputs.read_text())
        self.assertEqual(api.calls, [("/repos/example/project/pulls/1", "GET", None)] * 2)

    def test_sticky_duplicate_markers_ignore_contributor(self):
        contributor = {"id": 1, "body": MARKER, "user": {"login": "contributor", "type": "User"}}
        first_bot = {"id": 2, "body": MARKER + "\nold", "user": {"login": "github-actions[bot]", "type": "Bot"}}
        second_bot = {"id": 3, "body": MARKER + "\nolder", "user": {"login": "github-actions[bot]", "type": "Bot"}}
        spoof = {"id": 0, "body": MARKER, "user": {"login": "github-actions[bot]", "type": "User"}}
        api = API(comments=[contributor, second_bot, spoof, first_bot], head=self.head)
        self.assertEqual(sticky_comment(api, "example/project", 1, self.head, MARKER + "\nnew"), "updated")
        self.assertEqual([call for call in api.calls if call[1] != "GET"], [("/repos/example/project/issues/comments/2", "PATCH", {"body": MARKER + "\nnew"})])
        api.calls.clear()
        self.assertEqual(sticky_comment(api, "example/project", 1, self.head, first_bot["body"]), "unchanged")
        self.assertFalse(any(call[1] != "GET" for call in api.calls))

    def test_sticky_contributor_only_creates_new_comment(self):
        contributor = {"id": 1, "body": MARKER, "user": {"login": "contributor", "type": "User"}}
        api = API(comments=[contributor], head=self.head)
        self.assertEqual(sticky_comment(api, "example/project", 1, self.head, MARKER + "\nnew"), "created")
        self.assertNotIn("PATCH", [call[1] for call in api.calls])

    def test_pages_rejects_capped_partial_result(self):
        api = GitHub("https://api.github.com", "token")
        calls = []

        def request(path):
            calls.append(path)
            return [{}] * 100

        api.request = request
        with patch("branchweft.action.MAX_PAGES", 2):
            with self.assertRaisesRegex(ActionError, "pagination exceeded the limit; refusing a partial result"):
                list(api.pages("/items"))
        self.assertEqual(calls, ["/items?per_page=100&page=1", "/items?per_page=100&page=2"])

    def test_pages_allows_short_page_at_cap(self):
        api = GitHub("https://api.github.com", "token")
        pages = [[{}] * 100, [{"id": 1}]]
        api.request = lambda path: pages.pop(0)
        with patch("branchweft.action.MAX_PAGES", 2):
            self.assertEqual(len(list(api.pages("/items"))), 101)
        self.assertEqual(pages, [])


if __name__ == "__main__":
    unittest.main()
