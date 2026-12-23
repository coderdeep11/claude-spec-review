"""post-review.sh against a fake gh on PATH that saves what would be posted."""
import json
import os
import subprocess
import tempfile
import unittest

from helpers import SCRIPTS, World
from spec_prs import BACK_MARK, OK_MARK

GH = """#!/bin/sh
case "$*" in
  "api user --jq .login") echo "$FAKE_ME" ;;
  *"--json headRefOid"*) echo "$FAKE_HEAD" ;;
  *"--json author"*) echo designer ;;
  *"--method POST"*) while [ "$1" != --input ]; do shift; done; cp "$2" "$FAKE_OUT"; echo https://example.com/review ;;
  *) echo "unexpected: $*" >&2; exit 9 ;;
esac
"""

BACK = "**Recommendation: request changes.** Two rules disagree."
MERGE = "**Recommendation: merge.**"
BLOCKER = "## 1. [blocker] inline docs/specs/a/a-prd.md:8\n\n> R1 says it opens, line 8 says it stays shut.\n"
MINOR = "## 1. [minor] inline docs/specs/a/a-prd.md:8\n\n> which page?\n"


class PostReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.w = World(self.tmp)
        self.head = self.w.spec_pr(7, "a")
        self.w.git("fetch", "-q", "origin", cwd=self.w.dev)
        os.makedirs(os.path.join(self.tmp, "bin"))
        with open(os.path.join(self.tmp, "bin", "gh"), "w") as f:
            f.write(GH)
        os.chmod(f.name, 0o755)

    def post(self, *parts, me="dev", head=None):
        path, out = os.path.join(self.tmp, "review.md"), os.path.join(self.tmp, "posted.json")
        with open(path, "w") as f:
            f.write("# Spec review: A\n\n" + "\n\n---\n\n".join(parts) + "\n")
        env = {**os.environ, "PATH": f"{self.tmp}/bin:{os.environ['PATH']}", "FAKE_ME": me,
               "FAKE_HEAD": head or self.head, "FAKE_OUT": out}
        done = subprocess.run(["bash", os.path.join(SCRIPTS, "post-review.sh"), path, "7", f"origin/main...{self.head}"],
                              cwd=self.w.dev, env=env, capture_output=True, text=True)
        posted = None
        if os.path.exists(out):
            with open(out) as f:
                posted = json.load(f)
        return done, posted

    def test_a_blocker_is_posted_as_request_changes_on_its_line(self):
        done, posted = self.post(BACK, BLOCKER)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((posted["event"], posted["commit_id"]), ("REQUEST_CHANGES", self.head))
        self.assertIn(BACK_MARK, posted["body"])
        self.assertEqual(posted["comments"], [{"path": "docs/specs/a/a-prd.md", "line": 8, "side": "RIGHT",
                                               "body": "R1 says it opens, line 8 says it stays shut."}])

    def test_small_comments_are_posted_as_a_comment(self):
        _, posted = self.post(MERGE, MINOR)
        self.assertEqual(posted["event"], "COMMENT")
        self.assertIn(OK_MARK, posted["body"])

    def test_a_review_without_comments_can_be_posted(self):
        _, posted = self.post(MERGE)
        self.assertEqual((posted["event"], posted["comments"]), ("COMMENT", []))

    def test_every_review_says_claude_wrote_it_and_who_ran_it(self):
        for parts in ((BACK, BLOCKER), (MERGE, MINOR)):
            _, posted = self.post(*parts)
            self.assertIn("Written by Claude with spec-review, run by @dev.", posted["body"])

    def test_the_proof_of_work_lines_are_not_posted(self):
        _, posted = self.post(MERGE + "\n\n**Walked:** `x` -> :8 -> opens\n**Facts:** \"opens today\" (:8): true", MINOR)
        self.assertNotIn("Walked", json.dumps(posted))
        self.assertNotIn("Facts", json.dumps(posted))

    def test_a_verdict_that_does_not_match_the_comments_is_refused(self):
        for parts in ((MERGE, BLOCKER), (BACK, MINOR), (BACK,), ("**Recommendation: looks fine.**",), ("no verdict",)):
            with self.subTest(parts):
                done, posted = self.post(*parts)
                self.assertEqual((done.returncode, posted), (1, None))

    def test_the_author_cannot_post(self):
        done, posted = self.post(MERGE, MINOR, me="designer")
        self.assertEqual((done.returncode, posted), (1, None))

    def test_a_review_of_an_older_commit_is_refused(self):
        done, posted = self.post(MERGE, MINOR, head="e" * 40)
        self.assertEqual((done.returncode, posted), (1, None))

    def test_a_comment_on_a_line_the_pr_did_not_add_is_refused(self):
        done, posted = self.post(MERGE, MINOR.replace(":8", ":99"))
        self.assertEqual((done.returncode, posted), (1, None))


if __name__ == "__main__":
    unittest.main()
