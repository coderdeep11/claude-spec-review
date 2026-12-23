#!/usr/bin/env python3
"""Pick, prepare and merge one author's docs-only spec PRs.

  spec_prs.py list [<pr>] [--json]
      What to do with each open PR: review, merge or skip, and why.
      Naming a PR skips the quiet time and the "already reviewed" rule only.

Every rule about what counts as docs, and what may be merged, lives here and not
in the skill text. Settings: ~/.config/spec-review/settings.json, or the path in
$SPEC_REVIEW_SETTINGS.
"""
import argparse
import concurrent.futures
import datetime
import json
import os
import subprocess
import sys

DEFAULT_SETTINGS = "~/.config/spec-review/settings.json"
OK_MARK = "<!-- spec-review: ok -->"
BACK_MARK = "<!-- spec-review: request-changes -->"
MAX_FILES = 3000  # GitHub lists no more files than this for one PR

REQUIRED = ("repo", "author", "docs_dir")
OPTIONAL = {
    "base": "main",       # branch the specs merge into
    "index": None,        # table that lists the specs; <docs_dir>/README.md
    "quiet_hours": 24,    # leave a PR alone this long after a push
    "ask_first": True,    # show the list and ask before posting or merging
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


def verdict_at(reviews, sha, settings):
    """(login, "ok" or "back", when) from the last spec review of this commit."""
    found = None
    for r in reviews:
        login = (r.get("user") or {}).get("login") or ""
        if r["commit_id"] != sha or same_login(login, settings["author"]):
            continue
        body = r.get("body") or ""
        if BACK_MARK in body:
            found = (login, "back", r["submitted_at"])
        elif OK_MARK in body:
            found = (login, "ok", r["submitted_at"])
    return found


def pushed_at(gh, repo, pr):
    """GitHub keeps no push time. The first check on the commit starts at the push."""
    sha = pr["head"]["sha"]
    times = [parse_time(get(gh, f"repos/{repo}/commits/{sha}")["commit"]["committer"]["date"]),
             parse_time(pr["created_at"])]
    suites = get(gh, f"repos/{repo}/commits/{sha}/check-suites?per_page=100")["check_suites"]
    if suites:
        times.append(min(parse_time(s["created_at"]) for s in suites))
    return max(times)


def replied_since(gh, repo, number, author, when):
    comments = (get_all(gh, f"repos/{repo}/issues/{number}/comments")
                + get_all(gh, f"repos/{repo}/pulls/{number}/comments"))
    return any(same_login((c.get("user") or {}).get("login") or "", author)
               and parse_time(c["created_at"]) > parse_time(when) for c in comments)


def ago(delta):
    hours = int(delta.total_seconds() // 3600)
    return "less than an hour ago" if hours < 1 else f"{hours} hour{'s' if hours > 1 else ''} ago"


def decide(pr, settings, gh, me, now, named):
    repo, number, sha = settings["repo"], pr["number"], pr["head"]["sha"]
    files = get_all(gh, f"repos/{repo}/pulls/{number}/files")
    why = not_eligible(pr, files, settings)
    if why:
        return "skip", why
    reviews = get_all(gh, f"repos/{repo}/pulls/{number}/reviews")
    others = blocked_by(reviews, me)
    if others:
        return "skip", f"{' and '.join(others)} requested changes, and only they can clear it"
    if named:
        return "review", "you named it"
    seen = verdict_at(reviews, sha, settings)
    if seen and seen[1] == "ok" and same_login(seen[0], me):
        return "merge", "you reviewed this commit and it was fine, but it is not merged yet"
    if seen and seen[1] == "ok":
        return "skip", f"{seen[0]} reviewed this commit and it was fine, so they can merge it"
    if seen:
        reply = (f". {settings['author']} replied since; name the PR to review it again"
                 if replied_since(gh, repo, number, settings["author"], seen[2]) else "")
        return "skip", f"{seen[0]} reviewed this commit, waiting on {settings['author']}{reply}"
    age = now - pushed_at(gh, repo, pr)
    if age < datetime.timedelta(hours=settings["quiet_hours"]):
        return "skip", f"pushed {ago(age)}, still inside the {settings['quiet_hours']} hour quiet time"
    return "review", "ready to review"


def pick(settings, gh, now, only=None):
    me = runner(settings, gh)
    prs = [p for p in get_all(gh, f"repos/{settings['repo']}/pulls?state=open")
           if same_login(p["user"]["login"], settings["author"])]
    if only is not None:
        prs = [p for p in prs if p["number"] == only]
        if not prs:
            raise Stop(f"#{only} is not an open PR by {settings['author']}")
    prs.sort(key=lambda p: p["number"])

    def row(pr):
        action, reason = decide(pr, settings, gh, me, now, only is not None)
        return {"number": pr["number"], "title": pr["title"], "head": pr["head"]["sha"],
                "action": action, "reason": reason}
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        return list(pool.map(row, prs))


# --- command line -----------------------------------------------------------

def cmd_list(args, settings):
    rows = pick(settings, run_gh, datetime.datetime.now(datetime.timezone.utc), args.pr)
    if args.json:
        print(json.dumps({"ask_first": settings["ask_first"], "prs": rows}, indent=2))
        return
    for r in rows:
        print(f"{r['action']:<7} #{r['number']:<5} {r['head'][:8]}  {r['title']}\n{'':8}{r['reason']}")
    count = {a: sum(r["action"] == a for r in rows) for a in ("review", "merge", "skip")}
    print(f"\n{count['review']} to review, {count['merge']} to merge, {count['skip']} skipped. "
          f"Ask first: {'yes' if settings['ask_first'] else 'no'}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("list")
    p.add_argument("pr", type=int, nargs="?")
    p.add_argument("--json", action="store_true")
    p.set_defaults(run=cmd_list)
    args = parser.parse_args(argv)
    try:
        args.run(args, load_settings())
    except (Stop, GhError) as e:
        print(f"stopped: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
