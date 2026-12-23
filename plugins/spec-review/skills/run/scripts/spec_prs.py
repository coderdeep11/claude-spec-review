#!/usr/bin/env python3
"""Pick, prepare and merge one author's docs-only spec PRs.

  spec_prs.py list [<pr>] [--json]
      What to do with each open PR: review, merge, waiting or skip, and why.
      A commit is reviewed once. It is reviewed again after a push or a new comment.
      Naming a PR skips the quiet time and the "already reviewed" rule only.

  spec_prs.py digest [--days 7]
      How many spec PRs are open, waiting, reviewed and merged. Writes nothing.

  spec_prs.py prepare <pr> [--at <commit>]
      Copy the PR's files to a temporary folder, with a packet.json that names
      everything one reviewer needs. --at shows the PR as it was at an earlier commit, without
      later comments, to test the checks on a spec whose problems are known.

  spec_prs.py merge <pr> --reviewed <commit> [--shipped] [--yes]
      Fix the index if it conflicts, approve, and squash merge. --shipped also
      marks a spec that is already built. Without --yes it only says what it would do.

Every rule about what counts as docs, and what may be merged, lives here and not
in the skill text. Settings: ~/.config/spec-review/settings.json, or the path in
$SPEC_REVIEW_SETTINGS.
"""
import argparse
import concurrent.futures
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

DEFAULT_SETTINGS = "~/.config/spec-review/settings.json"
OK_MARK = "<!-- spec-review: ok -->"
BACK_MARK = "<!-- spec-review: request-changes -->"
MAX_FILES = 3000  # GitHub lists no more files than this for one PR

REQUIRED = ("repo", "author", "docs_dir")
OPTIONAL = {
    "base": "main",       # branch the specs merge into
    "index": None,        # table that lists the specs; <docs_dir>/README.md
    "quiet_hours": 24,    # leave a PR alone this long after a push
    "ask_first": False,   # True: show the results and ask before posting or merging
    "built_in": None,     # repos to search for "already built"; [repo]
    "code": [],           # [{"path": local checkout, "ref": branch}] to check claims against
    "roles": [],          # user roles to walk each journey as
    "guidance": [],       # files with the team's own product and UI rules
    "notes": "",          # anything else a reviewer should know
}


class Stop(Exception):
    """A reason to stop, written for the person running the command."""


class GhError(Exception):
    """A gh command failed."""


# --- settings ---------------------------------------------------------------

def check_settings(raw):
    missing = [k for k in REQUIRED if not raw.get(k)]
    if missing:
        raise Stop(f"settings: missing {', '.join(missing)}")
    unknown = sorted(set(raw) - set(REQUIRED) - set(OPTIONAL))
    if unknown:
        raise Stop(f"settings: unknown {', '.join(unknown)}")
    s = {**OPTIONAL, **raw}
    # Every file under docs_dir can be merged without a code review, so a folder
    # that covers the whole repo must never get through.
    docs = s["docs_dir"].rstrip("/")
    if not docs or docs.startswith("/") or any(p in ("", ".", "..") for p in docs.split("/")):
        raise Stop(f"settings: docs_dir must be a folder inside the repo, not {raw['docs_dir']!r}")
    s["docs_dir"] = docs
    s["index"] = s["index"] or f"{docs}/README.md"
    if not in_docs(s["index"], docs):
        raise Stop(f"settings: index must be inside {docs}")
    s["built_in"] = s["built_in"] or [s["repo"]]
    return s


def load_settings(path=None):
    path = os.path.expanduser(path or os.environ.get("SPEC_REVIEW_SETTINGS") or DEFAULT_SETTINGS)
    try:
        with open(path) as f:
            return check_settings(json.load(f))
    except FileNotFoundError:
        raise Stop(f"no settings file at {path}. The README shows what goes in it.")
    except json.JSONDecodeError as e:
        raise Stop(f"{path} is not valid JSON: {e}")


# --- GitHub -----------------------------------------------------------------

def run_gh(args, stdin=None):
    done = subprocess.run(["gh", *args], input=stdin, capture_output=True, text=True)
    if done.returncode:
        raise GhError((done.stderr or done.stdout).strip())
    return done.stdout


def read_pages(text):
    """gh --paginate prints one JSON array per page, back to back."""
    out, pos, decoder = [], 0, json.JSONDecoder()
    text = text.strip()
    while pos < len(text):
        page, pos = decoder.raw_decode(text, pos)
        out.extend(page)
        while pos < len(text) and text[pos].isspace():
            pos += 1
    return out


def get(gh, path):
    return json.loads(gh(["api", path]))


def get_all(gh, path):
    return read_pages(gh(["api", "--paginate", f"{path}{'&' if '?' in path else '?'}per_page=100"]))


def parse_time(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def same_login(a, b):
    return a.lower() == b.lower()


def runner(settings, gh):
    """The person running this. GitHub does not count a review of your own PR."""
    me = get(gh, "user")["login"]
    if same_login(me, settings["author"]):
        raise Stop(f"you are signed in as {me}, who writes these PRs. Someone else has to run this.")
    return me


# --- digest -----------------------------------------------------------------

GROUPS = (("review", "To review"), ("merge", "Fine, not merged yet"),
          ("waiting", "Waiting on {author}"), ("skip", "Not ready"))


def digest(settings, gh, now, days=7):
    """Counts for people. Anyone may read it, the author too."""
    repo, docs = settings["repo"], settings["docs_dir"]
    since = (now - datetime.timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = [r for r in triage(settings, gh, now, get(gh, "user")["login"]) if r["is_spec"]]
    found = json.loads(gh(["pr", "list", "--repo", repo, "--state", "merged", "--author", settings["author"],
                           "--limit", "200", "--search", f"merged:>={since:%Y-%m-%d}",
                           "--json", "number,title,url,mergedAt,files,reviews"]))
    merged = [p for p in found if p["files"] and all(in_docs(f["path"], docs) for f in p["files"])]
    reviews = [(r["number"], v["verdict"], v["when"]) for r in rows for v in r["spec_reviews"]]
    for p in merged:
        same_shape = [{"user": r["author"], "body": r["body"], "submitted_at": r["submittedAt"], "commit_id": None}
                      for r in p["reviews"]]
        reviews += [(p["number"], v["verdict"], v["when"]) for v in spec_reviews(same_shape, settings)]
    reviews = [r for r in reviews if parse_time(r[2]) >= since]
    groups = {key: [r for r in rows if r["action"] == key] for key, _ in GROUPS}
    groups["waiting"].sort(key=lambda r: -r["days_since_review"])
    return {"date": f"{now:%Y-%m-%d}", "days": days, "pending": len(rows), "open": groups,
            "reviewed": sorted({n for n, _, _ in reviews}),
            "sent_back": sorted({n for n, verdict, _ in reviews if verdict == "back"}),
            "merged": sorted(merged, key=lambda p: p["mergedAt"])}


def digest_text(d, settings):
    lines = [f"Spec PRs in {settings['repo']}, {d['date']}", "", f"Open now: {d['pending']}"]
    for key, name in GROUPS:
        rows = d["open"][key]
        if rows:
            lines.append(f"  {name.format(author=settings['author'])}: {len(rows)}")
        for r in rows:
            n = r["days_since_review"]
            extra = {"waiting": f" ({n} day{'' if n == 1 else 's'})", "skip": f" ({r['reason']})"}.get(key, "")
            lines.append(f"    #{r['number']} {r['title']}{extra}")
    lines += ["", f"Last {d['days']} days: {len(d['reviewed'])} reviewed, {len(d['sent_back'])} sent back, "
                  f"{len(d['merged'])} merged"]
    lines += [f"    #{p['number']} {p['title']} (merged {p['mergedAt'][:10]})" for p in d["merged"]]
    return "\n".join(lines)


# --- git --------------------------------------------------------------------

def git(repo_dir, *args, stdin=None, env=None, ok=(0,)):
    """Raw bytes out, because a docs folder can hold images."""
    done = subprocess.run(["git", "-C", repo_dir, *args], input=stdin, capture_output=True,
                          env={**os.environ, **(env or {})})
    if done.returncode not in ok:
        raise Stop(f"git {args[0]} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def git_text(repo_dir, *args, **kw):
    return git(repo_dir, *args, **kw).decode(errors="replace").strip()


def is_checkout_of(path, repo):
    if not os.path.isdir(path):
        return False
    done = subprocess.run(["git", "-C", path, "remote", "get-url", "origin"], capture_output=True, text=True)
    url = done.stdout.strip().removesuffix("/").removesuffix(".git").lower()
    return done.returncode == 0 and re.split(r"[/:]", url)[-2:] == repo.lower().split("/")


def find_checkout(settings, start=None):
    """The current folder, or else a checkout named in the code setting."""
    for path in [start or os.getcwd(), *(c["path"] for c in settings["code"])]:
        path = os.path.expanduser(path)
        if is_checkout_of(path, settings["repo"]):
            return git_text(path, "rev-parse", "--show-toplevel")
    raise Stop(f"run this inside a checkout of {settings['repo']}, or add one to code in the settings")


def fetch_base(repo_dir, settings):
    """The base branch as it is on GitHub now. Local branches are not touched."""
    git(repo_dir, "fetch", "-q", "--no-tags", "origin",
        f"+refs/heads/{settings['base']}:refs/spec-review/base")
    return git_text(repo_dir, "rev-parse", "refs/spec-review/base")


def fetch_pr(repo_dir, number):
    git(repo_dir, "fetch", "-q", "--no-tags", "origin", f"+refs/pull/{number}/head:refs/spec-review/pr-{number}")
    return git_text(repo_dir, "rev-parse", f"refs/spec-review/pr-{number}")


def changed(repo_dir, old, new):
    """[(path, mode at new or None when deleted, blob)] between two commits, renames as two paths."""
    raw = git(repo_dir, "diff", "--raw", "-z", "--no-renames", "--no-abbrev", old, new).decode(errors="replace")
    parts = raw.split("\0")
    out = []
    for meta, path in zip(parts[::2], parts[1::2]):
        _, mode, _, blob, status = meta.lstrip(":").split(" ")
        out.append((path, None if status == "D" else mode, blob))
    return out


# --- which PRs --------------------------------------------------------------

def in_docs(path, docs_dir):
    return path.startswith(docs_dir + "/") and ".." not in path.split("/")


def outside_docs(files, docs_dir):
    """Paths that are not docs. A renamed file counts under both names."""
    names = [f[k] for f in files for k in ("filename", "previous_filename") if f.get(k)]
    return [n for n in names if not in_docs(n, docs_dir)]


def not_eligible(pr, files, settings):
    """Why this PR can never be merged by this script, or None."""
    if pr["draft"]:
        return "draft"
    if pr["base"]["ref"] != settings["base"]:
        return f"goes into {pr['base']['ref']}, not {settings['base']}"
    if ((pr["head"].get("repo") or {}).get("full_name") or "").lower() != settings["repo"].lower():
        return "comes from a fork"
    if not files:
        return "no files"
    if len(files) >= MAX_FILES:
        return "more files than GitHub lists, so they cannot all be checked"
    outside = outside_docs(files, settings["docs_dir"])
    if outside:
        more = f" and {len(outside) - 1} more" if len(outside) > 1 else ""
        return f"changes {outside[0]}{more}, outside {settings['docs_dir']}"
    return None


def blocked_by(reviews, me):
    """People other than the runner whose Request changes is still open."""
    state = {}
    for r in reviews:
        login = (r.get("user") or {}).get("login")
        if login and r["state"] in ("CHANGES_REQUESTED", "APPROVED", "DISMISSED"):
            state[login] = r["state"]
    return sorted(who for who, s in state.items() if s == "CHANGES_REQUESTED" and not same_login(who, me))


def spec_reviews(reviews, settings):
    """The reviews this tool posted, oldest first."""
    found = []
    for r in reviews:
        login, body = (r.get("user") or {}).get("login") or "", r.get("body") or ""
        if (BACK_MARK in body or OK_MARK in body) and not same_login(login, settings["author"]):
            found.append({"id": r.get("id"), "login": login, "verdict": "back" if BACK_MARK in body else "ok",
                          "when": r["submitted_at"], "commit": r["commit_id"]})
    return found


def last_spec_review(reviews, settings, sha=None):
    """The latest one, on one commit or on any."""
    found = [r for r in spec_reviews(reviews, settings) if sha in (None, r["commit"])]
    return found[-1] if found else None


def pushed_at(gh, repo, pr):
    """GitHub keeps no push time. The first check on the commit starts at the push."""
    sha = pr["head"]["sha"]
    times = [parse_time(get(gh, f"repos/{repo}/commits/{sha}")["commit"]["committer"]["date"]),
             parse_time(pr["created_at"])]
    suites = get(gh, f"repos/{repo}/commits/{sha}/check-suites?per_page=100")["check_suites"]
    if suites:
        times.append(min(parse_time(s["created_at"]) for s in suites))
    return max(times)


def commented_since(gh, repo, number, seen):
    """Who commented after that review: a person, and not as part of the review itself."""
    comments = (get_all(gh, f"repos/{repo}/issues/{number}/comments")
                + get_all(gh, f"repos/{repo}/pulls/{number}/comments"))
    for c in comments:
        user = c.get("user") or {}
        own = seen["id"] is not None and c.get("pull_request_review_id") == seen["id"]
        if user.get("type") != "Bot" and not own and parse_time(c["created_at"]) > parse_time(seen["when"]):
            return user.get("login")
    return None


def ago(delta):
    hours = int(delta.total_seconds() // 3600)
    return "less than an hour ago" if hours < 1 else f"{hours} hour{'s' if hours > 1 else ''} ago"


def decide(pr, files, reviews, settings, gh, me, now, named):
    repo, number, sha = settings["repo"], pr["number"], pr["head"]["sha"]
    why = not_eligible(pr, files, settings)
    if why:
        return "skip", why
    others = blocked_by(reviews, me)
    if others:
        return "skip", f"{' and '.join(others)} requested changes, and only they can clear it"
    if named:
        return "review", "you named it"
    seen = last_spec_review(reviews, settings, sha)
    if seen and seen["verdict"] == "ok":
        if same_login(seen["login"], me):
            return "merge", "you reviewed this commit and it was fine, but it is not merged yet"
        return "skip", f"{seen['login']} reviewed this commit and it was fine, so they can merge it"
    if seen:
        who = commented_since(gh, repo, number, seen)
        if who:
            return "review", f"{who} commented since the last review"
        days = (now - parse_time(seen["when"])).days
        return "waiting", f"waiting on {settings['author']} for {days} day{'' if days == 1 else 's'}"
    age = now - pushed_at(gh, repo, pr)
    if age < datetime.timedelta(hours=settings["quiet_hours"]):
        return "skip", f"pushed {ago(age)}, still inside the {settings['quiet_hours']} hour quiet time"
    return "review", "ready to review"


def pick(settings, gh, now, only=None):
    return triage(settings, gh, now, runner(settings, gh), only)


def triage(settings, gh, now, me, only=None):
    prs = [p for p in get_all(gh, f"repos/{settings['repo']}/pulls?state=open")
           if same_login(p["user"]["login"], settings["author"])]
    if only is not None:
        prs = [p for p in prs if p["number"] == only]
        if not prs:
            raise Stop(f"#{only} is not an open PR by {settings['author']}")
    prs.sort(key=lambda p: p["number"])

    def row(pr):
        files = get_all(gh, f"repos/{settings['repo']}/pulls/{pr['number']}/files")
        reviews = get_all(gh, f"repos/{settings['repo']}/pulls/{pr['number']}/reviews")
        action, reason = decide(pr, files, reviews, settings, gh, me, now, only is not None)
        seen = last_spec_review(reviews, settings)
        return {"number": pr["number"], "title": pr["title"], "head": pr["head"]["sha"],
                "action": action, "reason": reason,
                "is_spec": bool(files) and not outside_docs(files, settings["docs_dir"]),
                "days_since_review": (now - parse_time(seen["when"])).days if seen else None,
                "spec_reviews": spec_reviews(reviews, settings)}
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        return list(pool.map(row, prs))


# --- what one reviewer reads ------------------------------------------------

TICKET = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")
DATA_URI = re.compile(rb"(data:[\w.+/-]*(?:;[\w=.+-]+)*;base64,)[A-Za-z0-9+/=]{80,}")


def front_matter(text):
    m = re.match(r"---\r?\n(.*?\n)---\r?\n", text, re.S)
    return m.group(1) if m else ""


def tickets_in(title, specs):
    found = TICKET.findall(title)
    for text in specs:
        for line in front_matter(text).splitlines():
            if re.match(r"(jira|tickets?):", line):
                found += TICKET.findall(line)
    return list(dict.fromkeys(found))


def built_by(gh, settings, tickets, before=None):
    """Merged PRs that name the ticket and change something besides docs."""
    out = []
    for repo in settings["built_in"]:
        docs = {"docs", settings["docs_dir"]} if same_login(repo, settings["repo"]) else {"docs"}
        seen = set()
        for key in tickets:
            found = json.loads(gh(["pr", "list", "--repo", repo, "--state", "merged", "--limit", "50",
                                   "--search", f"{key} in:title", "--json", "number,title,url,mergedAt,files"]))
            for pr in found:
                if pr["number"] in seen or key not in TICKET.findall(pr["title"]):
                    continue
                if before and parse_time(pr["mergedAt"]) > before:
                    continue
                if all(any(in_docs(f["path"], d) for d in docs) for f in pr["files"]):
                    continue
                seen.add(pr["number"])
                out.append({"repo": repo, "number": pr["number"], "title": pr["title"],
                            "url": pr["url"], "ticket": key})
    return out


def write_comments(gh, repo, number, path, before=None):
    items = []
    for r in get_all(gh, f"repos/{repo}/pulls/{number}/reviews"):
        if r.get("body"):
            items.append((r["submitted_at"], r, f"review, {r['state'].lower()}"))
    for c in get_all(gh, f"repos/{repo}/pulls/{number}/comments"):
        items.append((c["created_at"], c, f"on {c['path']}:{c.get('line') or c.get('original_line')}"))
    for c in get_all(gh, f"repos/{repo}/issues/{number}/comments"):
        items.append((c["created_at"], c, "comment"))
    items = [i for i in items if not before or parse_time(i[0]) <= before]
    with open(path, "w") as f:
        f.write(f"# Earlier reviews and comments on #{number}\n")
        if not items:
            f.write("\nNone.\n")
        for when, item, kind in sorted(items, key=lambda i: i[0]):
            f.write(f"\n## @{(item.get('user') or {}).get('login')}, {when}, {kind}\n\n{item['body']}\n")


def previous_review(gh, repo_dir, settings, number, head, paths, out):
    """The last spec review, and a file with what changed in this PR's files since."""
    seen = last_spec_review(get_all(gh, f"repos/{settings['repo']}/pulls/{number}/reviews"), settings)
    if not seen:
        return None
    seen = {**seen, "changes": None}
    known = subprocess.run(["git", "-C", repo_dir, "cat-file", "-e", f"{seen['commit']}^{{commit}}"],
                           capture_output=True)
    if known.returncode == 0:
        diff = git(repo_dir, "diff", "--no-renames", seen["commit"], head, "--", *paths)
        seen["changes"] = os.path.join(out, "since-last-review.diff")
        with open(seen["changes"], "wb") as f:
            f.write(DATA_URI.sub(rb"\1(cut)", diff) or b"No file changed. Read the new comments.\n")
    return seen


def open_specs(gh, repo_dir, settings, base, number):
    """The author's other open spec PRs, fetched, because specs often build on each other."""
    prs = [p for p in get_all(gh, f"repos/{settings['repo']}/pulls?state=open")
           if same_login(p["user"]["login"], settings["author"]) and p["number"] != number
           and p["base"]["ref"] == settings["base"]]
    prs.sort(key=lambda p: p["number"])
    if prs:
        git(repo_dir, "fetch", "-q", "--no-tags", "origin",
            *(f"+refs/pull/{p['number']}/head:refs/spec-review/pr-{p['number']}" for p in prs))
    out = []
    for p in prs:
        commit = git_text(repo_dir, "rev-parse", f"refs/spec-review/pr-{p['number']}")
        files = [path for path, _, _ in changed(repo_dir, git_text(repo_dir, "merge-base", base, commit), commit)]
        if files and all(in_docs(f, settings["docs_dir"]) for f in files):
            out.append({"number": p["number"], "title": p["title"], "commit": commit, "files": files})
    return out


def code_refs(settings):
    out = []
    for c in settings["code"]:
        path = os.path.expanduser(c["path"])
        if not os.path.isdir(path):
            raise Stop(f"settings: code path {path} does not exist")
        remote, _, branch = c["ref"].partition("/")
        if remote == "origin" and branch:
            git(path, "fetch", "-q", "--no-tags", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
        out.append({"path": path, "ref": c["ref"], "sha": git_text(path, "rev-parse", f"{c['ref']}^{{commit}}")})
    return out


def prepare(settings, gh, repo_dir, number, at=None):
    repo = settings["repo"]
    pr = get(gh, f"repos/{repo}/pulls/{number}")
    base, head, before = fetch_base(repo_dir, settings), fetch_pr(repo_dir, number), None
    if at:
        head = git_text(repo_dir, "rev-parse", "--verify", f"{at}^{{commit}}")
        before = parse_time(git_text(repo_dir, "show", "-s", "--format=%cI", head))
    else:
        why = not_eligible(pr, get_all(gh, f"repos/{repo}/pulls/{number}/files"), settings)
        if why:
            raise Stop(f"#{number}: {why}")
        if head != pr["head"]["sha"]:
            raise Stop(f"#{number} changed while it was being read. Run this again.")
    start = git_text(repo_dir, "merge-base", base, head)
    out = os.path.join(tempfile.gettempdir(), "spec-review", repo.replace("/", "__"), f"{number}-{head[:8]}")
    shutil.rmtree(out, ignore_errors=True)  # an old review here would steer the new one
    added = {}
    for line in git_text(repo_dir, "diff", "--numstat", "-z", "--no-renames", start, head).split("\0"):
        if line:
            plus, _, path = line.split("\t", 2)
            added[path] = int(plus) if plus.isdigit() else 0
    files, specs = [], []
    for path, mode, _ in changed(repo_dir, start, head):
        entry = {"path": path, "added": added.get(path, 0), "lines": 0, "deleted": mode is None}
        if mode in ("100644", "100755"):
            data = DATA_URI.sub(rb"\1(cut)", git(repo_dir, "show", f"{head}:{path}"))
            entry["lines"] = data.count(b"\n")
            full = os.path.join(out, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb") as f:
                f.write(data)
            if path.endswith(".md"):
                specs.append(data.decode(errors="replace"))
        files.append(entry)
    comments = os.path.join(out, "comments.md")
    os.makedirs(out, exist_ok=True)
    write_comments(gh, repo, number, comments, before)
    tickets = tickets_in(pr["title"], specs)
    packet = {
        "number": number, "title": pr["title"], "url": pr["html_url"], "description": pr.get("body") or "",
        "head": head, "range": f"{start}...{head}", "checkout": repo_dir, "dir": out, "files": files,
        "previous": None if at else previous_review(gh, repo_dir, settings, number, head,
                                                    [f["path"] for f in files], out),
        "comments": comments, "review_file": os.path.join(out, "review.md"),
        "tickets": tickets, "built_by": built_by(gh, settings, tickets, before),
        "open_specs": [] if at else open_specs(gh, repo_dir, settings, base, number),
        "docs_dir": settings["docs_dir"], "index": settings["index"], "code": code_refs(settings),
        "roles": settings["roles"], "guidance": [os.path.expanduser(g) for g in settings["guidance"]],
        "notes": settings["notes"],
    }
    with open(os.path.join(out, "packet.json"), "w") as f:
        json.dump(packet, f, indent=2)
    return packet


# --- merging ----------------------------------------------------------------

MARKER = 40  # longer than git's usual 7, so no line in the index can look like one


def cells(row):
    return re.split(r"(?<!\\)\|", row)


def merge_index(base, ours, theirs):
    """Keep the rows both sides added at the same place. Anything else is a real conflict."""
    with tempfile.TemporaryDirectory() as tmp:
        for name, text in (("ours", ours), ("base", base), ("theirs", theirs)):
            with open(os.path.join(tmp, name), "w", newline="") as f:
                f.write(text)
        done = subprocess.run(["git", "merge-file", "-p", "--diff3", f"--marker-size={MARKER}",
                               "ours", "base", "theirs"], cwd=tmp, capture_output=True)
    if not 0 < done.returncode < 128:
        raise Stop("the index conflicts in a way this script cannot read")
    out, side, hunk = [], None, {}
    for line in done.stdout.decode().splitlines(keepends=True):
        if line.startswith("<" * MARKER):
            side, hunk = "ours", {"ours": [], "base": [], "theirs": []}
        elif side and line.startswith("|" * MARKER):
            side = "base"
        elif side and line.startswith("=" * MARKER):
            side = "theirs"
        elif side and line.startswith(">" * MARKER):
            added = hunk["ours"] + hunk["theirs"]
            if hunk["base"] or not all(row.startswith("|") and row.endswith("\n") for row in added):
                raise Stop("the index conflict is more than two sets of new rows")
            links = [{link for cell in cells(row)[1:3] for link in re.findall(r"\]\(([^)]+)\)", cell)}
                     for row in added]
            twice = set().union(*links[:len(hunk["ours"])]) & set().union(*links[len(hunk["ours"]):])
            if twice:
                raise Stop(f"both sides added an index row for {sorted(twice)[0]}")
            out += added
            side = None
        elif side:
            hunk[side].append(line)
        else:
            out.append(line)
    return "".join(out)


def ship_spec(text):
    """The spec with status: shipped, or None when its front matter has no status."""
    head = front_matter(text)
    new, count = re.subn(r"(?m)^(status:[ \t]*)[\w-]+", r"\g<1>shipped", head, count=1)
    return text.replace(head, new, 1) if count else None


def ship_rows(text, rows):
    """The index with those rows' Status set to shipped."""
    out, status = [], None
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if re.match(r"\|[\s:|-]+\|\s*$", line) and i:
            names = [c.strip().lower() for c in cells(lines[i - 1])]
            status = names.index("status") if "status" in names else None
        if line in rows and status is not None:
            parts = cells(line)
            parts[status] = " shipped "
            line = "|".join(parts)
        out.append(line)
    return "".join(out)


def build(repo_dir, head, base, settings, shipped):
    """(tree, notes): head merged with base, plus this script's own edits and nothing else."""
    index = settings["index"]

    def read(rev, path=index):
        return git(repo_dir, "show", f"{rev}:{path}").decode()
    merged = git(repo_dir, "merge-tree", "--write-tree", "--no-messages", "--name-only", "-z", base, head, ok=(0, 1))
    tree, *conflicts = [p for p in merged.decode(errors="replace").split("\0") if p]
    others = [c for c in conflicts if c != index]
    if others:
        raise Stop(f"{others[0]} conflicts with {settings['base']}, so {settings['author']} has to fix it")
    start, edits, notes = git_text(repo_dir, "merge-base", base, head), {}, []
    if conflicts:
        edits[index] = merge_index(read(start), read(base), read(head))
        notes.append("keep the index rows from both sides")
    if shipped:
        touched = [path for path, mode, _ in changed(repo_dir, start, head) if mode]
        specs = {p: read(tree, p) for p in touched if p.endswith(".md") and p != index}
        done = {p: ship_spec(text) for p, text in specs.items()}
        if not any(done.values()):
            raise Stop("no spec in this PR has a status line to set to shipped")
        for path, text in done.items():
            if text and text != specs[path]:
                edits[path] = text
                notes.append(f"set {path} to shipped")
        if index in touched:
            before = set(read(start).splitlines(keepends=True))
            rows = {r for r in read(head).splitlines(keepends=True) if r.startswith("|") and r not in before}
            old = edits.get(index) or read(tree)
            new = ship_rows(old, rows)
            if new != old:
                edits[index] = new
                notes.append("set its index row to shipped")
    if edits:
        with tempfile.TemporaryDirectory() as tmp:
            env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
            git(repo_dir, "read-tree", tree, env=env)
            for path, text in edits.items():
                blob = git_text(repo_dir, "hash-object", "-w", "--stdin", stdin=text.encode())
                mode = git_text(repo_dir, "ls-tree", tree, "--", path).split()[0]
                git(repo_dir, "update-index", "--cacheinfo", f"{mode},{blob},{path}", env=env)
            tree = git_text(repo_dir, "write-tree", env=env)
    return tree, notes


def is_own_commit(repo_dir, reviewed, tip, base, settings):
    """Is tip the reviewed commit plus only commits this script would have made itself?"""
    parents = git_text(repo_dir, "show", "-s", "--format=%P", tip).split()
    if len(parents) != 2:
        return False
    on_base = subprocess.run(["git", "-C", repo_dir, "merge-base", "--is-ancestor", parents[1], base])
    if on_base.returncode:
        return False
    if parents[0] != reviewed and not is_own_commit(repo_dir, reviewed, parents[0], base, settings):
        return False
    for shipped in (False, True):
        try:
            tree, notes = build(repo_dir, parents[0], parents[1], settings, shipped)
        except Stop:
            continue
        if notes and tree == git_text(repo_dir, "rev-parse", f"{tip}^{{tree}}"):
            return True
    return False


def check_docs_only(repo_dir, old, new, docs_dir):
    """The docs rule again, read from git and not from the API."""
    for path, mode, _ in changed(repo_dir, old, new):
        if not in_docs(path, docs_dir):
            raise Stop(f"changes {path}, outside {docs_dir}")
        if mode not in (None, "100644", "100755"):
            raise Stop(f"{path} is a link or a submodule, not a file")


def merge(settings, gh, repo_dir, number, reviewed, shipped=False, yes=False, sleep=time.sleep):
    me, repo, docs = runner(settings, gh), settings["repo"], settings["docs_dir"]
    base, tip = fetch_base(repo_dir, settings), fetch_pr(repo_dir, number)
    pr = get(gh, f"repos/{repo}/pulls/{number}")
    if pr["state"] != "open":
        raise Stop(f"#{number} is not open")
    if not same_login(pr["user"]["login"], settings["author"]):
        raise Stop(f"#{number} is not by {settings['author']}")
    why = not_eligible(pr, get_all(gh, f"repos/{repo}/pulls/{number}/files"), settings)
    if why:
        raise Stop(f"#{number}: {why}")
    reviewed = git_text(repo_dir, "rev-parse", "--verify", f"{reviewed}^{{commit}}")
    reviews = get_all(gh, f"repos/{repo}/pulls/{number}/reviews")
    others = blocked_by(reviews, me)
    if others:
        raise Stop(f"#{number}: {' and '.join(others)} requested changes, and only they can clear it")
    seen = last_spec_review(reviews, settings, reviewed)
    if seen and seen["verdict"] == "back":
        raise Stop(f"#{number} was sent back at this commit. Post the new review first.")
    if tip != pr["head"]["sha"] or (tip != reviewed and not is_own_commit(repo_dir, reviewed, tip, base, settings)):
        raise Stop(f"#{number} has changed since commit {reviewed[:8]}, so review it again")

    tree, notes = build(repo_dir, tip, base, settings, shipped)
    check_docs_only(repo_dir, base, tree, docs)
    out = {"number": number, "commit": tip, "edits": notes, "pushed": None, "merged": False, "url": pr["html_url"]}
    if not yes:
        return out

    if notes:
        message = f"Merge {settings['base']}: {notes[0]}\n" + "".join(f"\nAlso {n}." for n in notes[1:])
        out["commit"] = out["pushed"] = git_text(repo_dir, "commit-tree", tree, "-p", tip, "-p", base, "-m", message)
        # No force: if someone pushed meanwhile, this fails and nothing is lost.
        git(repo_dir, "push", "-q", "origin", f"{out['commit']}:refs/heads/{pr['head']['ref']}")
        for _ in range(10):
            if get(gh, f"repos/{repo}/pulls/{number}")["head"]["sha"] == out["commit"]:
                break
            sleep(3)
        else:
            raise Stop(f"#{number}: GitHub does not show the pushed commit yet. Run this again.")
    if not any(r["state"] == "APPROVED" and r["commit_id"] == out["commit"]
               and same_login((r.get("user") or {}).get("login") or "", me) for r in reviews):
        gh(["api", "--method", "POST", f"repos/{repo}/pulls/{number}/reviews", "--input", "-"],
           json.dumps({"commit_id": out["commit"], "event": "APPROVE", "body": approval(me, settings, notes, shipped)}))
    for attempt in range(4):
        try:
            gh(["pr", "merge", str(number), "--repo", repo, "--squash", "--match-head-commit", out["commit"]])
            break
        except GhError as e:
            if attempt == 3:
                raise Stop(f"#{number} is approved, but not merged: {e}")
            sleep(5)  # GitHub needs a moment after a push to work out that a PR can merge
    out["merged"] = bool(get(gh, f"repos/{repo}/pulls/{number}")["merged_at"])
    return out


def approval(me, settings, notes, shipped):
    lines = ["This is already built, so I marked it shipped." if shipped else "Good to build from."]
    if notes:
        lines.append(f"I merged {settings['base']} into the branch to {', and '.join(notes)}.")
    return " ".join(lines) + f"\n\nWritten by Claude with spec-review, run by @{me}.\n{OK_MARK}"


# --- command line -----------------------------------------------------------

def cmd_list(args, settings):
    rows = pick(settings, run_gh, datetime.datetime.now(datetime.timezone.utc), args.pr)
    if args.json:
        print(json.dumps({"ask_first": settings["ask_first"], "prs": rows}, indent=2))
        return
    for r in rows:
        print(f"{r['action']:<7} #{r['number']:<5} {r['head'][:8]}  {r['title']}\n{'':8}{r['reason']}")
    count = {a: sum(r["action"] == a for r in rows) for a in ("review", "merge", "waiting", "skip")}
    print(f"\n{count['review']} to review, {count['merge']} to merge, "
          f"{count['waiting']} waiting on {settings['author']}, {count['skip']} skipped. "
          f"Ask first: {'yes' if settings['ask_first'] else 'no'}")


def cmd_digest(args, settings):
    print(digest_text(digest(settings, run_gh, datetime.datetime.now(datetime.timezone.utc), args.days), settings))


def cmd_prepare(args, settings):
    p = prepare(settings, run_gh, find_checkout(settings), args.pr, args.at)
    kind = "second look" if p["previous"] and p["previous"]["changes"] else "first look"
    print(f"#{p['number']} {kind}, {len(p['files'])} files, {len(p['built_by'])} merged code PRs name its ticket\n"
          f"packet:      {os.path.join(p['dir'], 'packet.json')}\n"
          f"review file: {p['review_file']}\ncheckout:    {p['checkout']}\nrange:       {p['range']}")


def cmd_merge(args, settings):
    out = merge(settings, run_gh, find_checkout(settings), args.pr, args.reviewed, args.shipped, args.yes)
    print(json.dumps(out, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("list")
    p.add_argument("pr", type=int, nargs="?")
    p.add_argument("--json", action="store_true")
    p.set_defaults(run=cmd_list)
    p = sub.add_parser("digest")
    p.add_argument("--days", type=int, default=7)
    p.set_defaults(run=cmd_digest)
    p = sub.add_parser("prepare")
    p.add_argument("pr", type=int)
    p.add_argument("--at")
    p.set_defaults(run=cmd_prepare)
    p = sub.add_parser("merge")
    p.add_argument("pr", type=int)
    p.add_argument("--reviewed", required=True)
    p.add_argument("--shipped", action="store_true")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(run=cmd_merge)
    args = parser.parse_args(argv)
    try:
        args.run(args, load_settings())
    except (Stop, GhError) as e:
        print(f"stopped: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
