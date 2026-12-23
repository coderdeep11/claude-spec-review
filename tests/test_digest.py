import unittest

from helpers import NOW, RECENT, FakeGh, pull, review, settings
import spec_prs
from spec_prs import BACK_MARK, OK_MARK

LAST_WEEK = "2030-01-05T09:00:00Z"


def merged(number, *paths, reviews=(), at=LAST_WEEK):
    return {"number": number, "title": f"Spec {number}", "url": "u", "mergedAt": at,
            "files": [{"path": p} for p in paths],
            "reviews": [{"author": {"login": "dev"}, "body": body, "submittedAt": when} for body, when in reviews]}


class Digest(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGh()

    def digest(self, days=7):
        return spec_prs.digest(settings(), self.gh, NOW, days)

    def test_open_spec_prs_are_grouped_by_what_happens_next(self):
        self.gh.add(pull(1))
        self.gh.add(pull(2), date=RECENT)
        three, four = pull(3), pull(4)
        self.gh.add(three, reviews=[review("dev", "CHANGES_REQUESTED", three["head"]["sha"], BACK_MARK, LAST_WEEK)])
        self.gh.add(four, reviews=[review("dev", "COMMENTED", four["head"]["sha"], OK_MARK, LAST_WEEK)])
        d = self.digest()
        self.assertEqual({k: [p["number"] for p in v] for k, v in d["open"].items()},
                         {"review": [1], "merge": [4], "waiting": [3], "skip": [2]})
        self.assertEqual(d["pending"], 4)

    def test_code_prs_by_the_same_author_are_not_counted(self):
        self.gh.add(pull(1), ["src/app.ts"])
        self.gh.merged_lately = [merged(8, "src/app.ts"), merged(9, "docs/specs/a.md", "src/app.ts")]
        d = self.digest()
        self.assertEqual((d["pending"], d["merged"]), (0, []))

    def test_merged_spec_prs_in_the_period_are_listed(self):
        self.gh.merged_lately = [merged(8, "docs/specs/a.md")]
        self.assertEqual([p["number"] for p in self.digest()["merged"]], [8])
        self.assertEqual(self.gh.merged_search, "merged:>=2030-01-03")

    def test_reviews_are_counted_once_per_pr_and_only_in_the_period(self):
        sha = pull(1)["head"]["sha"]
        old = "2030-01-01T09:00:00Z"
        self.gh.add(pull(1), reviews=[review("dev", "CHANGES_REQUESTED", sha, BACK_MARK, LAST_WEEK),
                                      review("dev", "CHANGES_REQUESTED", sha, BACK_MARK, RECENT)])
        self.gh.add(pull(2), reviews=[review("dev", "CHANGES_REQUESTED", pull(2)["head"]["sha"], BACK_MARK, old)])
        self.gh.merged_lately = [merged(8, "docs/specs/a.md", reviews=[(OK_MARK, LAST_WEEK)]),
                                 merged(9, "docs/specs/b.md", reviews=[("a person's review", LAST_WEEK)])]
        d = self.digest()
        self.assertEqual((d["reviewed"], d["sent_back"]), ([1, 8], [1]))

    def test_the_text_has_the_counts_and_the_longest_wait_first(self):
        for n, at in ((3, LAST_WEEK), (4, "2030-01-02T09:00:00Z")):
            pr = pull(n)
            self.gh.add(pr, reviews=[review("dev", "CHANGES_REQUESTED", pr["head"]["sha"], BACK_MARK, at)])
        self.gh.merged_lately = [merged(8, "docs/specs/a.md")]
        text = spec_prs.digest_text(self.digest(), settings())
        self.assertIn("Open now: 2", text)
        self.assertIn("Last 7 days: 1 reviewed, 1 sent back, 1 merged", text)
        self.assertLess(text.index("#4"), text.index("#3"))
        self.assertIn("8 days", text)

    def test_an_empty_digest_reads_well(self):
        text = spec_prs.digest_text(self.digest(), settings())
        self.assertIn("Open now: 0", text)
        self.assertNotIn("To review", text)

    def test_the_author_may_read_the_digest(self):
        self.gh.me = "designer"
        self.assertEqual(self.digest()["pending"], 0)

    def test_it_writes_nothing(self):
        self.gh.add(pull(1))
        self.digest()
        self.assertEqual(self.gh.writes(), [])


if __name__ == "__main__":
    unittest.main()
