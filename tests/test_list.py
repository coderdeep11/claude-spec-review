import json
import os
import tempfile
import unittest

from helpers import NOW, RECENT, FakeGh, pull, review, settings
import spec_prs
from spec_prs import Stop

OK_MARK = "<!-- spec-review: ok -->"
BACK_MARK = "<!-- spec-review: request-changes -->"


def pick(gh, only=None, **extra):
    return spec_prs.pick(settings(**extra), gh, NOW, only)


class DocsRule(unittest.TestCase):
    def outside(self, *files):
        files = [f if isinstance(f, dict) else {"filename": f} for f in files]
        return spec_prs.outside_docs(files, "docs/specs")

    def test_files_in_the_docs_folder_are_docs(self):
        self.assertEqual(self.outside("docs/specs/README.md", "docs/specs/a/b.html"), [])

    def test_one_file_elsewhere_is_reported(self):
        self.assertEqual(self.outside("docs/specs/a.md", "src/app.ts"), ["src/app.ts"])

    def test_a_folder_that_only_starts_with_the_same_name_is_not_docs(self):
        self.assertEqual(self.outside("docs/specs-old/a.md"), ["docs/specs-old/a.md"])

    def test_a_different_letter_case_is_not_docs(self):
        self.assertEqual(self.outside("docs/Specs/a.md"), ["docs/Specs/a.md"])

    def test_a_file_moved_in_from_elsewhere_is_not_docs(self):
        moved = {"filename": "docs/specs/app.ts", "previous_filename": "src/app.ts"}
        self.assertEqual(self.outside(moved), ["src/app.ts"])


class Settings(unittest.TestCase):
    def test_a_docs_folder_that_would_cover_the_whole_repo_is_refused(self):
        for bad in ("", ".", "/", "./", "docs/..", "/docs/specs", None):
            with self.subTest(bad), self.assertRaises(Stop):
                settings(docs_dir=bad)

    def test_a_trailing_slash_is_dropped_and_the_index_defaults_to_its_readme(self):
        s = settings(docs_dir="docs/specs/")
        self.assertEqual((s["docs_dir"], s["index"]), ("docs/specs", "docs/specs/README.md"))

    def test_an_index_outside_the_docs_folder_is_refused(self):
        with self.assertRaises(Stop):
            settings(index="README.md")

    def test_a_missing_or_misspelled_setting_is_named(self):
        with self.assertRaisesRegex(Stop, "author"):
            spec_prs.check_settings({"repo": "acme/web", "docs_dir": "docs/specs"})
        with self.assertRaisesRegex(Stop, "quite_hours"):
            settings(quite_hours=1)

    def test_a_missing_file_says_where_to_put_it(self):
        with self.assertRaisesRegex(Stop, "/nope/settings.json"):
            spec_prs.load_settings("/nope/settings.json")

    def test_a_settings_file_is_read_from_disk(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "settings.json")
            with open(path, "w") as f:
                json.dump({"repo": "acme/web", "author": "designer", "docs_dir": "docs"}, f)
            s = spec_prs.load_settings(path)
        self.assertEqual((s["base"], s["quiet_hours"], s["ask_first"]), ("main", 24, False))


class Pick(unittest.TestCase):
    def one(self, gh, only=None, **extra):
        rows = pick(gh, only, **extra)
        self.assertEqual(len(rows), 1, rows)
        return rows[0]["action"], rows[0]["reason"]

    def test_a_quiet_docs_only_pr_is_reviewed(self):
        gh = FakeGh()
        gh.add(pull(7))
        self.assertEqual(self.one(gh)[0], "review")

    def test_oldest_pr_comes_first(self):
        gh = FakeGh()
        for n in (9, 7, 8):
            gh.add(pull(n))
        self.assertEqual([r["number"] for r in pick(gh)], [7, 8, 9])

    def test_other_authors_are_left_out(self):
        gh = FakeGh()
        gh.add(pull(7, user={"login": "someone"}))
        self.assertEqual(pick(gh), [])

    def test_a_pr_that_does_not_qualify_is_skipped_with_the_reason(self):
        fork = {"sha": "f" * 40, "ref": "x", "repo": {"full_name": "other/web"}}
        cases = [
            (pull(7, draft=True), ("docs/specs/a.md",), "draft"),
            (pull(7, base={"ref": "release"}), ("docs/specs/a.md",), "release"),
            (pull(7, head=fork), ("docs/specs/a.md",), "fork"),
            (pull(7, head={**fork, "repo": None}), ("docs/specs/a.md",), "fork"),
            (pull(7), ("docs/specs/a.md", "src/app.ts"), "src/app.ts"),
            (pull(7), (), "no files"),
        ]
        for pr, files, why in cases:
            for only in (None, 7):
                with self.subTest(why=why, only=only):
                    gh = FakeGh()
                    gh.add(pr, files)
                    action, reason = self.one(gh, only)
                    self.assertEqual(action, "skip")
                    self.assertIn(why, reason)

    def test_more_files_than_github_lists_is_skipped(self):
        gh = FakeGh()
        gh.add(pull(7), [f"docs/specs/{i}.md" for i in range(3000)])
        self.assertEqual(self.one(gh)[0], "skip")

    def test_a_commit_from_the_last_24_hours_waits(self):
        gh = FakeGh()
        gh.add(pull(7), date=RECENT)
        action, reason = self.one(gh)
        self.assertEqual(action, "skip")
        self.assertIn("3 hours ago", reason)

    def test_an_old_commit_pushed_today_waits(self):
        gh = FakeGh()
        pr = gh.add(pull(7))
        gh.suites[pr["head"]["sha"]] = [{"created_at": RECENT}]
        self.assertEqual(self.one(gh)[0], "skip")

    def test_a_check_run_again_today_does_not_count_as_a_push(self):
        gh = FakeGh()
        pr = gh.add(pull(7))
        gh.suites[pr["head"]["sha"]] = [{"created_at": RECENT}, {"created_at": "2030-01-01T09:01:00Z"}]
        self.assertEqual(self.one(gh)[0], "review")

    def sent_back(self, *comments, reviews=()):
        """PR 7, sent back on 1 January, with later comments."""
        gh = FakeGh()
        pr = pull(7)
        back = {**review("dev", "CHANGES_REQUESTED", pr["head"]["sha"], BACK_MARK), "id": 50}
        gh.add(pr, reviews=[back, *reviews])
        gh.line_comments[7] = list(comments)
        return gh

    def comment(self, login, at=RECENT, **extra):
        return {"user": {"login": login, "type": "User"}, "created_at": at, "body": "this is on purpose", **extra}

    def test_a_reviewed_commit_waits_for_the_author(self):
        action, reason = self.one(self.sent_back())
        self.assertEqual(action, "waiting")
        self.assertIn("waiting on designer for 9 days", reason)

    def test_a_new_comment_without_a_push_is_reviewed_again(self):
        for who in ("designer", "lead"):
            with self.subTest(who):
                action, reason = self.one(self.sent_back(self.comment(who)))
                self.assertEqual(action, "review")
                self.assertIn(f"{who} commented", reason)

    def test_a_comment_is_answered_once(self):
        again = {**review("dev", "CHANGES_REQUESTED", pull(7)["head"]["sha"], BACK_MARK, "2030-01-10T10:00:00Z"), "id": 51}
        self.assertEqual(self.one(self.sent_back(self.comment("designer"), reviews=[again]))[0], "waiting")

    def test_bots_and_the_reviews_own_comments_are_not_news(self):
        bot = self.comment("lint[bot]", user={"login": "lint[bot]", "type": "Bot"})
        own = self.comment("dev", at="2030-01-01T09:00:01Z", pull_request_review_id=50)
        self.assertEqual(self.one(self.sent_back(bot, own))[0], "waiting")

    def test_a_push_after_the_review_is_reviewed_again(self):
        gh = FakeGh()
        gh.add(pull(7), reviews=[review("dev", "CHANGES_REQUESTED", "e" * 40, BACK_MARK)])
        self.assertEqual(self.one(gh)[0], "review")

    def test_reviewed_and_fine_but_not_merged_is_ready_to_merge(self):
        gh = FakeGh()
        pr = pull(7)
        gh.add(pr, reviews=[review("dev", "COMMENTED", pr["head"]["sha"], OK_MARK)])
        self.assertEqual(self.one(gh)[0], "merge")

    def test_the_authors_own_marker_counts_for_nothing(self):
        gh = FakeGh()
        pr = pull(7)
        gh.add(pr, reviews=[review("designer", "COMMENTED", pr["head"]["sha"], OK_MARK)])
        self.assertEqual(self.one(gh)[0], "review")

    def test_a_person_reviewing_by_hand_does_not_count_as_spec_reviewed(self):
        gh = FakeGh()
        pr = pull(7)
        gh.add(pr, reviews=[review("dev", "COMMENTED", pr["head"]["sha"], "one question")])
        self.assertEqual(self.one(gh)[0], "review")

    def test_someone_elses_request_changes_is_theirs_to_clear(self):
        gh = FakeGh()
        gh.add(pull(7), reviews=[review("lead", "CHANGES_REQUESTED", "e" * 40)])
        action, reason = self.one(gh)
        self.assertEqual(action, "skip")
        self.assertIn("lead", reason)

    def test_a_later_comment_does_not_clear_request_changes_but_approval_does(self):
        gh = FakeGh()
        gh.add(pull(7), reviews=[review("lead", "CHANGES_REQUESTED", "e" * 40), review("lead", "COMMENTED", "e" * 40)])
        self.assertEqual(self.one(gh)[0], "skip")
        for state in ("APPROVED", "DISMISSED"):
            gh.reviews[7] = [review("lead", "CHANGES_REQUESTED", "e" * 40), review("lead", state, "e" * 40)]
            self.assertEqual(self.one(gh)[0], "review")

    def test_naming_a_pr_skips_the_quiet_time_and_the_reviewed_check(self):
        gh = FakeGh()
        pr = pull(7)
        gh.add(pr, date=RECENT, reviews=[review("dev", "CHANGES_REQUESTED", pr["head"]["sha"], BACK_MARK)])
        gh.add(pull(8))
        self.assertEqual(self.one(gh, only=7)[0], "review")

    def test_naming_a_pr_that_is_not_theirs_or_not_open_stops(self):
        gh = FakeGh()
        gh.add(pull(7, user={"login": "someone"}))
        for n in (7, 99):
            with self.subTest(n), self.assertRaises(Stop):
                pick(gh, only=n)

    def test_the_author_cannot_run_it(self):
        with self.assertRaisesRegex(Stop, "signed in as Designer"):
            pick(FakeGh(me="Designer"))

    def test_listing_writes_nothing(self):
        gh = FakeGh()
        gh.add(pull(7))
        pick(gh)
        self.assertEqual(gh.writes(), [])


class JsonPages(unittest.TestCase):
    def test_pages_printed_one_after_another_are_joined(self):
        self.assertEqual(spec_prs.read_pages('[{"a": 1}]\n[{"a": 2}][]'), [{"a": 1}, {"a": 2}])


if __name__ == "__main__":
    unittest.main()
