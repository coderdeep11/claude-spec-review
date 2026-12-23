import json
import os
import tempfile
import unittest

from helpers import OLD, RECENT, World, prd, review, row, settings, with_rows
import spec_prs
from spec_prs import Stop

BIG = "A" * 5000


class Prepare(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.w = World(os.path.realpath(tmp.name))

    def prepare(self, number=7, at=None, **extra):
        return spec_prs.prepare(settings(**extra), self.w.gh, self.w.dev, number, at)

    def test_the_packet_names_the_commit_the_range_and_every_file(self):
        base = self.w.tip("main")
        head = self.w.spec_pr(7, "a")
        p = self.prepare()
        self.assertEqual((p["head"], p["range"]), (head, f"{base}...{head}"))
        self.assertEqual({f["path"]: f["added"] for f in p["files"]}, {
            "docs/specs/README.md": 1, "docs/specs/a/a-prd.md": 8, "docs/specs/a/a_v01.html": 1})

    def test_the_packet_is_saved_where_the_reviewer_reads_it(self):
        self.w.spec_pr(7, "a")
        p = self.prepare()
        with open(os.path.join(p["dir"], "packet.json")) as f:
            self.assertEqual(json.load(f), p)

    def test_preparing_again_starts_clean(self):
        self.w.spec_pr(7, "a")
        old = self.prepare()["review_file"]
        with open(old, "w") as f:
            f.write("an earlier review")
        self.prepare()
        self.assertFalse(os.path.exists(old))

    def test_files_are_copied_as_they_are_at_the_pr_head(self):
        self.w.spec_pr(7, "a")
        p = self.prepare()
        with open(os.path.join(p["dir"], "docs/specs/a/a-prd.md")) as f:
            self.assertEqual(f.read(), prd("a"))

    def test_inlined_fonts_are_cut_and_line_numbers_stay(self):
        html = f"<style>\nsrc: url(data:font/woff2;base64,{BIG}==)\n</style>\n<p>last</p>\n"
        self.w.open_pr(7, {"docs/specs/a/a.html": html})
        with open(os.path.join(self.prepare()["dir"], "docs/specs/a/a.html")) as f:
            lines = f.read().split("\n")
        self.assertLess(len(lines[1]), 100)
        self.assertEqual(lines[3], "<p>last</p>")

    def test_a_deleted_file_is_listed_and_not_copied(self):
        self.w.push("main", {"docs/specs/b/b.md": "x\n"})
        self.w.open_pr(7, {"docs/specs/b/b.md": None})
        p = self.prepare()
        self.assertEqual([(f["path"], f["deleted"]) for f in p["files"]], [("docs/specs/b/b.md", True)])

    def test_a_binary_file_does_not_break_it(self):
        self.w.spec_pr(7, "a")
        with open(os.path.join(self.w.author, "docs/specs/a/shot.png"), "wb") as f:
            f.write(b"\x89PNG\x00\xff\xfe")
        self.w.git("add", "-A")
        self.w.git("commit", "-qm", "shot")
        self.w.git("push", "-q", "origin", "HEAD:refs/heads/spec-7")
        self.assertIn("docs/specs/a/shot.png", [f["path"] for f in self.prepare()["files"]])

    def test_earlier_reviews_and_comments_are_written_down(self):
        head = self.w.spec_pr(7, "a")
        self.w.gh.reviews[7] = [review("lead", "COMMENTED", head, "who owns this?")]
        self.w.gh.comments[7] = [{"user": {"login": "designer"}, "created_at": OLD, "body": "I do"}]
        self.w.gh.line_comments[7] = [{"user": {"login": "lead"}, "created_at": OLD, "path": "docs/specs/a/a-prd.md",
                                      "line": 8, "original_line": 8, "body": "which page?"}]
        with open(self.prepare()["comments"]) as f:
            text = f.read()
        for part in ("who owns this?", "I do", "docs/specs/a/a-prd.md:8", "which page?", "@lead"):
            self.assertIn(part, text)

    def test_tickets_come_from_the_title_and_the_spec(self):
        self.w.spec_pr(7, "a", title="[WEB-9] A page")
        self.assertEqual(self.prepare()["tickets"], ["WEB-9", "WEB-12"])

    def test_built_by_lists_merged_code_prs_and_leaves_out_docs_and_near_matches(self):
        self.w.spec_pr(7, "a")
        merged = lambda n, title, *paths: {"number": n, "title": title, "url": f"u{n}", "mergedAt": RECENT,
                                           "files": [{"path": p} for p in paths]}
        self.w.gh.merged_prs = {
            "acme/web": [merged(3, "WEB-12 page", "docs/specs/README.md", "src/app.ts"),
                         merged(4, "WEB-12 spec", "docs/specs/a/a-prd.md"),
                         merged(5, "WEB-123 other", "src/app.ts")],
            "acme/api": [merged(6, "[WEB-12] endpoint", "app/x.rb"), merged(8, "WEB-12 notes", "docs/x.md")]}
        p = self.prepare(built_in=["acme/web", "acme/api"])
        self.assertEqual([(b["repo"], b["number"]) for b in p["built_by"]], [("acme/web", 3), ("acme/api", 6)])

    def test_the_authors_other_open_specs_can_be_read(self):
        self.w.open_pr(8, {"src/app.ts": "code\n"})
        other = self.w.spec_pr(9, "b", title="Page B")
        self.w.spec_pr(7, "a")
        p = self.prepare()
        self.assertEqual(p["open_specs"], [{"number": 9, "title": "Page B", "commit": other, "files": [
            "docs/specs/README.md", "docs/specs/b/b-prd.md", "docs/specs/b/b_v01.html"]}])
        self.assertIn("The page opens", self.w.git("show", f"{other}:docs/specs/b/b-prd.md", cwd=self.w.dev))

    def test_code_checkouts_are_reported_with_the_commit_to_read(self):
        self.w.spec_pr(7, "a")
        p = self.prepare(code=[{"path": self.w.author, "ref": "origin/main"}])
        self.assertEqual(p["code"], [{"path": self.w.author, "ref": "origin/main", "sha": self.w.tip("main")}])

    def test_a_code_checkout_that_is_missing_is_named(self):
        self.w.spec_pr(7, "a")
        with self.assertRaisesRegex(Stop, "/nope"):
            self.prepare(code=[{"path": "/nope", "ref": "origin/main"}])

    def test_a_pr_that_cannot_be_merged_here_is_not_prepared(self):
        self.w.open_pr(7, {"src/app.ts": "x\n"})
        with self.assertRaisesRegex(Stop, "src/app.ts"):
            self.prepare()

    def test_at_shows_the_pr_as_it_was_then(self):
        first = self.w.spec_pr(7, "a")
        os.environ["GIT_COMMITTER_DATE"] = RECENT
        self.w.git("commit", "-q", "--allow-empty", "-m", "later")
        self.w.git("push", "-q", "origin", "HEAD:refs/heads/spec-7")
        self.w.gh.comments[7] = [{"user": {"login": "lead"}, "created_at": RECENT, "body": "the answer"}]
        self.w.gh.merged_prs = {"acme/web": [{"number": 3, "title": "WEB-12", "url": "u", "mergedAt": RECENT,
                                              "files": [{"path": "src/app.ts"}]}]}
        self.w.gh.pulls[7]["state"] = "closed"
        p = self.prepare(at=first[:10])
        with open(p["comments"]) as f:
            self.assertNotIn("the answer", f.read())
        self.assertEqual((p["head"], p["built_by"]), (first, []))

    def test_a_second_review_gets_only_what_changed_since_the_first(self):
        first = self.w.spec_pr(7, "a")
        self.w.push("main", {"docs/specs/z/z.md": "not in this PR\n"})
        self.w.push("spec-7", {"docs/specs/a/a-prd.md": prd("a") + "R2. It closes.\n"}, start=first)
        self.w.gh.reviews[7] = [review("dev", "CHANGES_REQUESTED", first, spec_prs.BACK_MARK)]
        previous = self.prepare()["previous"]
        self.assertEqual((previous["commit"], previous["verdict"], previous["login"]), (first, "back", "dev"))
        with open(previous["changes"]) as f:
            text = f.read()
        self.assertIn("+R2. It closes.", text)
        self.assertNotIn("not in this PR", text)

    def test_a_first_review_has_no_previous(self):
        self.w.spec_pr(7, "a")
        self.assertIsNone(self.prepare()["previous"])

    def test_a_previous_commit_that_is_gone_means_a_full_review(self):
        self.w.spec_pr(7, "a")
        self.w.gh.reviews[7] = [review("dev", "CHANGES_REQUESTED", "e" * 40, spec_prs.BACK_MARK)]
        self.assertIsNone(self.prepare()["previous"]["changes"])

    def test_the_checkout_is_left_alone(self):
        self.w.spec_pr(7, "a")
        before = self.w.git("rev-parse", "HEAD", cwd=self.w.dev)
        self.prepare()
        self.assertEqual(self.w.git("rev-parse", "HEAD", cwd=self.w.dev), before)
        self.assertEqual(self.w.git("status", "--porcelain", cwd=self.w.dev), "")
        self.assertEqual(self.w.gh.writes(), [])


class Checkout(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.w = World(os.path.realpath(tmp.name))

    def test_found_from_a_folder_inside_the_repo(self):
        self.assertEqual(spec_prs.find_checkout(settings(), os.path.join(self.w.dev, "docs")), self.w.dev)

    def test_found_through_the_code_setting_when_run_elsewhere(self):
        s = settings(code=[{"path": self.w.dev, "ref": "origin/main"}])
        self.assertEqual(spec_prs.find_checkout(s, "/"), self.w.dev)

    def test_another_repo_is_refused(self):
        with self.assertRaisesRegex(Stop, "acme/other"):
            spec_prs.find_checkout(settings(repo="acme/other"), self.w.dev)


if __name__ == "__main__":
    unittest.main()
