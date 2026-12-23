"""A fake `gh` and small builders. All names are made up."""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "plugins", "spec-review", "skills", "run", "scripts")
sys.path.insert(0, SCRIPTS)
sys.dont_write_bytecode = True

import spec_prs  # noqa: E402

NOW = spec_prs.parse_time("2030-01-10T12:00:00Z")
OLD = "2030-01-01T09:00:00Z"
RECENT = "2030-01-10T09:00:00Z"


def settings(**extra):
    raw = {"repo": "acme/web", "author": "designer", "docs_dir": "docs/specs", **extra}
    return spec_prs.check_settings(raw)


def pull(number, **extra):
    """An open PR in the shape GitHub's API returns."""
    head = extra.pop("sha", f"{number:040x}")
    data = {
        "number": number, "title": f"Spec {number}", "draft": False, "state": "open",
        "created_at": OLD, "merged_at": None, "user": {"login": "designer"},
        "base": {"ref": "main"},
        "head": {"sha": head, "ref": f"spec-{number}", "repo": {"full_name": "acme/web"}},
        "html_url": f"https://github.com/acme/web/pull/{number}",
    }
    data.update(extra)
    return data


def review(login, state, sha, body="", at=OLD):
    return {"user": {"login": login}, "state": state, "commit_id": sha, "body": body,
            "submitted_at": at}


class FakeGh:
    """Answers the exact gh calls the script makes, and records every one."""

    def __init__(self, me="dev"):
        self.me = me
        self.pulls, self.files, self.reviews = {}, {}, {}
        self.comments, self.line_comments = {}, {}
        self.commit_dates, self.suites = {}, {}
        self.merged_prs = {}          # repo -> list of {number, title, mergedAt, files}
        self.calls, self.posted, self.merged = [], [], []
        self.merge_error = None
        self.on_merge = None

    def add(self, pr, files=("docs/specs/a/a-prd.md",), date=OLD, reviews=()):
        n = pr["number"]
        self.pulls[n] = pr
        self.files[n] = [f if isinstance(f, dict) else {"filename": f} for f in files]
        self.reviews[n] = list(reviews)
        self.commit_dates[pr["head"]["sha"]] = date
        return pr

    def writes(self):
        return [c for c in self.calls if "POST" in c or c[:2] == ["pr", "merge"]]

    def __call__(self, args, stdin=None):
        self.calls.append(list(args))
        if args[:2] == ["pr", "merge"]:
            if self.merge_error:
                raise spec_prs.GhError(self.merge_error)
            self.merged.append(args)
            self.pulls[int(args[2])].update(state="closed", merged_at=RECENT)
            return ""
        if args[:2] == ["pr", "list"]:
            repo = args[args.index("--repo") + 1]
            return json.dumps(self.merged_prs.get(repo, []))
        assert args[0] == "api", args
        if "POST" in args:
            path = next(a for a in args if a.startswith("repos/"))
            n = int(re.search(r"/pulls/(\d+)/reviews$", path).group(1))
            body = json.loads(stdin)
            self.posted.append((n, body))
            self.reviews[n].append(review(self.me, "APPROVED", body["commit_id"], body["body"], RECENT))
            return "{}"
        path = args[-1].split("?")[0]
        if path == "user":
            return json.dumps({"login": self.me})
        rest = path[len("repos/acme/web/"):]
        if rest == "pulls":
            return json.dumps([p for p in self.pulls.values() if p["state"] == "open"])
        m = re.fullmatch(r"pulls/(\d+)", rest)
        if m:
            return json.dumps(self.pulls[int(m.group(1))])
        m = re.fullmatch(r"pulls/(\d+)/(files|reviews|comments)", rest)
        if m:
            store = {"files": self.files, "reviews": self.reviews, "comments": self.line_comments}
            return json.dumps(store[m.group(2)].get(int(m.group(1)), []))
        m = re.fullmatch(r"issues/(\d+)/comments", rest)
        if m:
            return json.dumps(self.comments.get(int(m.group(1)), []))
        m = re.fullmatch(r"commits/(\w+)", rest)
        if m:
            return json.dumps({"commit": {"committer": {"date": self.commit_dates[m.group(1)]}}})
        m = re.fullmatch(r"commits/(\w+)/check-suites", rest)
        if m:
            return json.dumps({"check_suites": self.suites.get(m.group(1), [])})
        raise AssertionError(f"unexpected gh call: {args}")
