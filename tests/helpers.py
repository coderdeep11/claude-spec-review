"""A fake `gh` and small builders. All names are made up."""
import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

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
        self.merged_lately = []       # what a search for the author's merged PRs returns
        self.calls, self.posted, self.merged = [], [], []
        self.merge_error = None
        self.on_get_pull = None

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
            if "--author" in args:
                self.merged_search = args[args.index("--search") + 1]
                return json.dumps(self.merged_lately)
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
            if self.on_get_pull:
                self.on_get_pull(int(m.group(1)))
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


HOOK = """#!/bin/sh
# GitHub moves refs/pull/<n>/head when the branch spec-<n> moves.
while read old new ref; do
  case $ref in refs/heads/spec-*) git update-ref refs/pull/${ref#refs/heads/spec-}/head $new ;; esac
done
"""

INDEX = """# Specs

| Prototype | Spec | Status | Covers |
|---|---|---|---|
| [old_v01.html](old/old_v01.html) | [PRD](old/old-prd.md) | ready | Old page |

## Notes

Read the PRD first.
"""


def row(name, status="ready", covers="A page"):
    return f"| [{name}_v01.html]({name}/{name}_v01.html) | [PRD]({name}/{name}-prd.md) | {status} | {covers} |\n"


def with_rows(*rows, index=INDEX):
    """The index with rows added at the end of its table."""
    return index.replace("| Old page |\n", "| Old page |\n" + "".join(rows))


def prd(name="a", status="ready", ticket="WEB-12"):
    return f"---\nstatus: {status}\njira: {ticket}\n---\n\n# {name}\n\nR1. The page opens.\n"


class World:
    """A GitHub-like remote, the author's clone, and the clone the script runs in."""

    template = None  # the first world, copied for every later test because git is slow to start

    def __init__(self, tmp, me="dev"):
        self.tmp = tmp
        self.remote = os.path.join(tmp, "acme", "web.git")
        self.author, self.dev = os.path.join(tmp, "author"), os.path.join(tmp, "dev")
        env = {"GIT_CONFIG_GLOBAL": os.path.join(ROOT, "tests", "gitconfig"), "GIT_CONFIG_SYSTEM": "/dev/null",
               "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.com",
               "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.com",
               "GIT_AUTHOR_DATE": OLD, "GIT_COMMITTER_DATE": OLD, "TMPDIR": tmp}
        os.environ.update(env)
        if World.template:
            shutil.copytree(World.template, tmp, dirs_exist_ok=True)
            for clone in (self.author, self.dev):
                self.git("remote", "set-url", "origin", self.remote, cwd=clone)
        else:
            self.create()
            World.template = tempfile.mkdtemp()
            atexit.register(shutil.rmtree, World.template)
            shutil.copytree(tmp, World.template, dirs_exist_ok=True)
        self.gh = FakeGh(me)
        self.gh.on_get_pull = self.sync

    def create(self):
        os.makedirs(self.remote)
        self.git("init", "-q", "--bare", "-b", "main", ".", cwd=self.remote)
        hooks = os.path.join(self.remote, "hooks")
        shutil.rmtree(hooks, ignore_errors=True)
        os.makedirs(hooks)
        with open(os.path.join(hooks, "post-receive"), "w") as f:
            f.write(HOOK)
        os.chmod(f.name, 0o755)
        self.git("clone", "-q", self.remote, self.author, cwd=self.tmp)
        self.push("main", {"docs/specs/README.md": INDEX, "src/app.ts": "export {}\n"}, start=None)
        self.git("clone", "-q", self.remote, self.dev, cwd=self.tmp)

    def git(self, *args, cwd=None, stdin=None):
        done = subprocess.run(["git", *args], cwd=cwd or self.author, input=stdin,
                              capture_output=True, text=True)
        assert done.returncode == 0, f"git {args}: {done.stderr}"
        return done.stdout.strip()

    def push(self, branch, files, start="origin/main", message="change"):
        """Commit files (None deletes, ("link", target) is a symlink) on a branch and push it."""
        if start:
            self.git("fetch", "-q", "origin")
            self.git("checkout", "-q", "-B", branch, start)
        for path, content in files.items():
            full = os.path.join(self.author, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            if os.path.lexists(full):
                os.remove(full)
            if isinstance(content, tuple):
                os.symlink(content[1], full)
            elif content is not None:
                with open(full, "w") as f:
                    f.write(content)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        self.git("push", "-q", "-f", "origin", f"HEAD:refs/heads/{branch}")
        return self.git("rev-parse", "HEAD")

    def tip(self, branch):
        return self.git("rev-parse", f"refs/heads/{branch}", cwd=self.remote)

    def show(self, rev, path):
        return self.git("show", f"{rev}:{path}", cwd=self.remote)

    def open_pr(self, number, files, **extra):
        """Push spec-<number> and open its PR. Returns the head commit."""
        sha = self.push(f"spec-{number}", files)
        names = self.git("diff", "--name-only", "--no-renames", "origin/main...HEAD").split("\n")
        self.gh.add(pull(number, sha=sha, **extra), names)
        return sha

    def spec_pr(self, number, name, **extra):
        """A normal PR: a PRD, a prototype and one index row."""
        return self.open_pr(number, {
            f"docs/specs/{name}/{name}-prd.md": prd(name),
            f"docs/specs/{name}/{name}_v01.html": "<h1>page</h1>\n",
            "docs/specs/README.md": with_rows(row(name)),
        }, **extra)

    def sync(self, number):
        """What the API reports follows the branch."""
        pr = self.gh.pulls[number]
        pr["head"]["sha"] = self.tip(pr["head"]["ref"])
