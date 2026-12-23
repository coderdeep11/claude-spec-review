import os
import tempfile
import unittest
from unittest import mock

from helpers import INDEX, OLD, RECENT, World, prd, review, row, settings, with_rows
import spec_prs
from spec_prs import BACK_MARK, OK_MARK, Stop


class MergeIndex(unittest.TestCase):
    def merge(self, ours, theirs, base=INDEX):
        return spec_prs.merge_index(base, ours, theirs)

    def test_rows_added_on_both_sides_are_kept_base_branch_first(self):
        self.assertEqual(self.merge(with_rows(row("b")), with_rows(row("a"))), with_rows(row("b"), row("a")))

    def test_several_rows_on_each_side_are_kept_in_order(self):
        self.assertEqual(self.merge(with_rows(row("b"), row("c")), with_rows(row("a"), row("d"))),
                         with_rows(row("b"), row("c"), row("a"), row("d")))

    def test_a_change_to_the_row_above_stops(self):
        ours = with_rows(row("b")).replace("| ready | Old page |", "| shipped | Old page |")
        with self.assertRaises(Stop):
            self.merge(ours, with_rows(row("a")))

    def test_a_row_the_other_side_removed_is_not_brought_back(self):
        ours = with_rows(row("b")).replace(row("old", covers="Old page"), "")
        with self.assertRaises(Stop):
            self.merge(ours, with_rows(row("a")))

    def test_text_added_next_to_a_row_stops(self):
        with self.assertRaises(Stop):
            self.merge(with_rows("Ask before adding a row.\n"), with_rows(row("a")))

    def test_the_same_spec_listed_by_both_sides_stops(self):
        with self.assertRaisesRegex(Stop, "a/a-prd.md"):
            self.merge(with_rows(row("a", covers="One page")), with_rows(row("a", covers="Two pages")))

    def test_rows_without_a_prototype_are_told_apart_by_their_spec(self):
        plain = lambda n: f"| none | [PRD]({n}/{n}-prd.md) | ready | Back end |\n"
        self.assertEqual(self.merge(with_rows(plain("b")), with_rows(plain("a"))), with_rows(plain("b"), plain("a")))


class MergeCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.w = World(os.path.realpath(tmp.name))
        self.gh = self.w.gh

    def merge(self, reviewed, number=7, **kw):
        kw.setdefault("yes", True)
        return spec_prs.merge(settings(), self.gh, self.w.dev, number, reviewed, sleep=lambda s: None, **kw)

    def refused(self, reviewed, why, **kw):
        tip = self.w.tip("spec-7")
        with self.assertRaisesRegex(Stop, why):
            self.merge(reviewed, **kw)
        self.assertEqual(self.gh.writes(), [])
        self.assertEqual(self.w.tip("spec-7"), tip)

    def conflict(self):
        """PR 7 adds a row where main has since added another."""
        head = self.w.spec_pr(7, "a")
        self.w.push("main", {"docs/specs/README.md": with_rows(row("b")), "docs/specs/b/b-prd.md": prd("b")})
        return head

    def merged_commit(self):
        self.assertEqual(len(self.gh.merged), 1)
        args = self.gh.merged[0]
        self.assertEqual(args[:7], ["pr", "merge", "7", "--repo", "acme/web", "--squash", "--match-head-commit"])
        return args[7]


class Merges(MergeCase):
    def test_a_clean_pr_is_approved_and_merged_at_the_reviewed_commit(self):
        head = self.w.spec_pr(7, "a")
        out = self.merge(head)
        self.assertEqual(self.w.tip("spec-7"), head)
        [(number, body)] = self.gh.posted
        self.assertEqual((number, body["event"], body["commit_id"]), (7, "APPROVE", head))
        self.assertEqual((self.merged_commit(), out["merged"], out["pushed"]), (head, True, None))

    def test_the_approval_says_claude_wrote_it_and_who_ran_it(self):
        self.merge(self.w.spec_pr(7, "a"))
        body = self.gh.posted[0][1]["body"]
        for part in ("Claude", "@dev", OK_MARK):
            self.assertIn(part, body)
        self.assertNotIn("—", body)

    def test_an_index_conflict_is_fixed_in_one_commit_on_top(self):
        head = self.conflict()
        out = self.merge(head)
        new = self.w.tip("spec-7")
        parents = self.w.git("show", "-s", "--format=%P", new, cwd=self.w.remote).split()
        self.assertEqual(parents, [head, self.w.tip("main")])
        self.assertEqual(self.w.show(new, "docs/specs/README.md") + "\n", with_rows(row("b"), row("a")))
        self.assertEqual(self.w.show(new, "docs/specs/a/a-prd.md") + "\n", prd("a"))
        self.assertEqual((out["pushed"], self.gh.posted[0][1]["commit_id"], self.merged_commit()), (new, new, new))

    def test_a_built_spec_is_marked_shipped_in_the_spec_and_its_row(self):
        for name, start in (("no conflict", lambda: self.w.spec_pr(7, "a")), ("conflict", self.conflict)):
            with self.subTest(name):
                self.setUp()
                self.merge(start(), shipped=True)
                new = self.merged_commit()
                self.assertEqual(self.w.show(new, "docs/specs/a/a-prd.md") + "\n", prd("a", status="shipped"))
                index = self.w.show(new, "docs/specs/README.md")
                self.assertIn(row("a", status="shipped"), index + "\n")
                self.assertIn(row("old", covers="Old page"), index)

    def test_a_built_amendment_leaves_the_shared_row_alone(self):
        self.w.push("main", {"docs/specs/old/old-prd.md": prd("old")})
        head = self.w.open_pr(7, {"docs/specs/old/old-prd.md": prd("old") + "\nR2. More.\n"})
        self.merge(head, shipped=True)
        self.assertIn(row("old", covers="Old page"), self.w.show(self.merged_commit(), "docs/specs/README.md"))

    def test_without_yes_nothing_is_written(self):
        head = self.conflict()
        out = self.merge(head, shipped=True, yes=False)
        self.assertEqual((self.gh.writes(), self.w.tip("spec-7"), out["merged"]), ([], head, False))
        self.assertEqual(len(out["edits"]), 3)

    def test_the_checkout_is_left_alone(self):
        before = self.w.git("rev-parse", "HEAD", cwd=self.w.dev)
        self.merge(self.conflict())
        self.assertEqual(self.w.git("rev-parse", "HEAD", cwd=self.w.dev), before)
        self.assertEqual(self.w.git("status", "--porcelain", cwd=self.w.dev), "")


class Refuses(MergeCase):
    def test_a_non_docs_file_is_refused(self):
        self.refused(self.w.open_pr(7, {"docs/specs/a.md": "x\n", "src/app.ts": "y\n"}), "src/app.ts")

    def test_a_non_docs_file_the_api_did_not_list_is_refused(self):
        head = self.w.open_pr(7, {"docs/specs/a.md": "x\n", "src/app.ts": "y\n"})
        self.gh.files[7] = [{"filename": "docs/specs/a.md"}]
        self.refused(head, "src/app.ts")

    def test_a_link_out_of_the_docs_folder_is_refused(self):
        self.refused(self.w.open_pr(7, {"docs/specs/a.md": ("link", "../../src/app.ts")}), "docs/specs/a.md")

    def test_a_submodule_is_refused(self):
        self.w.spec_pr(7, "a")
        self.w.git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},docs/specs/lib")
        self.w.git("commit", "-qm", "lib")
        self.w.git("push", "-q", "origin", "HEAD:refs/heads/spec-7")
        self.refused(self.w.tip("spec-7"), "docs/specs/lib")

    def test_a_commit_pushed_after_the_review_is_refused(self):
        head = self.w.spec_pr(7, "a")
        self.w.push("spec-7", {"docs/specs/a/a-prd.md": prd("a") + "R2. New.\n"}, start=head)
        self.refused(head, "review it again")

    def test_the_author_merging_main_with_an_extra_change_is_refused(self):
        head = self.conflict()
        self.w.git("fetch", "-q", "origin")
        self.w.git("checkout", "-q", "-B", "spec-7", head)
        self.w.git("merge", "-q", "-s", "ours", "--no-commit", "origin/main")
        tip = self.w.push("spec-7", {"docs/specs/a/a-prd.md": prd("a") + "R2. New.\n"}, start=None)
        self.assertEqual(len(self.w.git("show", "-s", "--format=%P", tip).split()), 2)
        self.refused(head, "review it again")

    def test_a_push_during_the_merge_is_not_overwritten(self):
        head = self.conflict()
        build = spec_prs.build
        theirs = []

        def slow_build(*args, **kw):
            out = build(*args, **kw)
            theirs.append(self.w.push("spec-7", {"docs/specs/a/new.md": "x\n"}, start=head))
            return out
        with mock.patch.object(spec_prs, "build", slow_build), self.assertRaises(Stop):
            self.merge(head)
        self.assertEqual((self.w.tip("spec-7"), self.gh.writes()), (theirs[0], []))

    def test_a_conflict_inside_a_spec_is_left_for_the_author(self):
        self.w.push("main", {"docs/specs/b.md": "one\n"})
        head = self.w.open_pr(7, {"docs/specs/b.md": "two\n"})
        self.w.push("main", {"docs/specs/b.md": "three\n"})
        self.refused(head, "docs/specs/b.md")

    def test_a_built_spec_without_a_status_line_is_refused(self):
        self.refused(self.w.open_pr(7, {"docs/specs/a/a.md": "# A\n"}), "status", shipped=True)

    def test_someone_elses_request_changes_is_refused(self):
        head = self.w.spec_pr(7, "a")
        self.gh.reviews[7] = [review("lead", "CHANGES_REQUESTED", head)]
        self.refused(head, "lead")

    def test_a_commit_its_own_review_sent_back_is_refused(self):
        head = self.w.spec_pr(7, "a")
        self.gh.reviews[7] = [review("dev", "CHANGES_REQUESTED", head, BACK_MARK)]
        self.refused(head, "sent back")

    def test_a_closed_pr_is_refused(self):
        self.refused(self.w.spec_pr(7, "a", state="closed"), "not open")

    def test_the_author_cannot_merge(self):
        self.gh.me = "designer"
        self.refused(self.w.spec_pr(7, "a"), "signed in as designer")

    def test_another_authors_pr_is_refused(self):
        self.refused(self.w.spec_pr(7, "a", user={"login": "someone"}), "designer")


class Resumes(MergeCase):
    def test_an_approval_that_does_not_count_is_explained_and_listed_for_later(self):
        head = self.conflict()
        self.gh.merge_error = "the base branch policy prohibits the merge"
        with self.assertRaisesRegex(Stop, "approved, but not merged.*policy prohibits"):
            self.merge(head)
        self.w.sync(7)
        self.gh.commit_dates[self.w.tip("spec-7")] = OLD
        [listed] = spec_prs.pick(settings(), self.gh, spec_prs.parse_time(RECENT))
        self.assertEqual(listed["action"], "merge")

    def test_the_next_run_goes_on_from_its_own_commit(self):
        head = self.conflict()
        self.gh.merge_error = "try again"
        with self.assertRaises(Stop):
            self.merge(head)
        fixed = self.w.tip("spec-7")
        self.gh.merge_error = None
        for reviewed in (head, fixed):
            with self.subTest(reviewed):
                self.gh.merged.clear()
                self.gh.pulls[7]["state"] = "open"
                out = self.merge(reviewed)
                self.assertEqual((self.w.tip("spec-7"), self.merged_commit(), out["pushed"]), (fixed, fixed, None))
        self.assertEqual(len(self.gh.posted), 1)

    def test_the_next_run_fixes_a_second_conflict_on_top_of_its_own_commit(self):
        head = self.conflict()
        self.gh.merge_error = "try again"
        with self.assertRaises(Stop):
            self.merge(head)
        first = self.w.tip("spec-7")
        self.w.push("main", {"docs/specs/README.md": with_rows(row("b"), row("c")), "docs/specs/c/c-prd.md": prd("c")})
        self.gh.merge_error = None
        self.merge(head)
        new = self.merged_commit()
        self.assertEqual(self.w.git("show", "-s", "--format=%P", new, cwd=self.w.remote).split()[0], first)
        self.assertEqual(self.w.show(new, "docs/specs/README.md") + "\n", with_rows(row("b"), row("c"), row("a")))

    def test_a_merge_github_is_not_ready_for_is_tried_again(self):
        head = self.w.spec_pr(7, "a")
        self.gh.merge_error = "not mergeable yet"
        waits = []

        def sleep(seconds):
            waits.append(seconds)
            self.gh.merge_error = None
        spec_prs.merge(settings(), self.gh, self.w.dev, 7, head, yes=True, sleep=sleep)
        self.assertEqual((self.merged_commit(), len(waits)), (head, 1))


if __name__ == "__main__":
    unittest.main()
