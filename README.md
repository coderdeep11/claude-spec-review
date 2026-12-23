# spec-review

**A Claude Code skill that reviews spec PRs, merges the ones a developer can build from, and sends back the rest.**

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Claude Code](https://img.shields.io/badge/Claude%20Code-plugin-d97757.svg)](https://claude.com/claude-code)

Some teams keep their specs in the repo: a PRD, often with an HTML prototype, one docs-only PR each. Those PRs pile up, because the author can't approve their own and developers are busy with code. This skill reads each one, squash merges it if it's ready to build, and requests changes with short line comments if it isn't.

## Quick start

1. In Claude Code, add the plugin:

   ```
   /plugin marketplace add coderdeep11/claude-spec-review
   /plugin install spec-review@claude-spec-review
   ```

2. Create `~/.config/spec-review/settings.json`:

   ```json
   {
     "repo": "acme/web",
     "author": "octo-designer",
     "docs_dir": "docs/specs"
   }
   ```

3. Open Claude Code in a checkout of that repo. Check that `gh auth status` says you're logged in.
4. Try it without posting anything: `/spec-review:run dry run`
5. Run it: `/spec-review:run`

Reviews, approvals and merges carry **your** GitHub name, and each one says Claude wrote it.

---

## Why use it

| Problem | What spec-review does |
| --- | --- |
| Spec PRs wait for days | Reviews them all in one command, and merges at once when the verdict is merge. |
| A merge that wasn't docs-only | A script decides what counts as docs, never the model. One file outside the folder means the PR is skipped. |
| Someone pushes between the review and the merge | It merges only the commit it reviewed. Anything newer is reviewed again. |
| Every PR adds a row to the same index, so every merge conflicts | The script keeps both rows. Any other conflict is left for the author. |
| Reviews that are opinions | Taste is never a comment. A PR goes back only when users would get a wrong or stuck result. |
| The same PR reviewed every day | A commit is reviewed once. It's read again only after a push or a new comment. |
| Costs too many tokens | One reviewer per PR, embedded fonts cut out, and a second look reads only what changed. |

### The difference in one comment

Typical AI review comment:

> There appears to be an inconsistency between the requirement on line 41, which states that the export is emailed to all members, and the acceptance criterion on line 88, which indicates that only the requester receives it. Could we clarify the intended behavior?

spec-review:

> line 41 emails the file to everyone, line 88 says only the person who asked gets it. Which one?

---

## What it reviews

One question: **can a developer build this without guessing, and can every user finish the task?**

| Check | Looks for |
| --- | --- |
| Is it already built? | Merged code PRs with the same ticket key. If so, it compares, marks the spec `shipped`, and merges. |
| Does it agree with itself? | Two current rules that give different results for the same input. A promised message that no input can reach. |
| Can each role finish? | Dead ends, lost drafts, and missing empty, loading, error or no-permission states. |
| Does it fit the product? | Endpoints, screens and roles that don't exist. Conflicts with merged specs, the author's other open specs, or your team's written rules. |
| Is it finished? | An open question that blocks the build, while the status says ready. |

**Taste isn't on the list.** Layout, color and wording are the author's call. Every comment needs proof: two lines of the spec that disagree, a rule your team wrote down, the code, or steps that leave a user stuck. If two good designers could disagree about it, it says nothing.

**Reviews stay short.** It leaves out any comment that wouldn't change what gets built. No comments is a good result.

**Plain docs work too.** A spec without a prototype gets the same checks. Notes and research with nothing to build are only checked for facts and contradictions.

### Verdicts

| Severity | Meaning | Result |
| --- | --- | --- |
| `blocker` | Built as written, users get a wrong or stuck result, and only the author can decide the fix. Or the spec says it isn't finished. | Request changes, PR stays open |
| `minor`, `question` | A smaller problem a developer would trip over | Comments, then approve and squash merge |
| none | Nothing to say | Approve and squash merge |

---

## Use it

| Type | To |
| --- | --- |
| `/spec-review:run` | Review every spec PR that's ready, and act on each |
| `/spec-review:run 482` | Review one PR now, even if it was just pushed or already reviewed |
| `/spec-review:run dry run` | See what it would merge and send back. Nothing is posted. |
| `/spec-review:run digest` | See how many are open, reviewed, sent back, waiting and merged in the last 7 days |

You can also ask in plain words: `which spec PRs can be merged?`

```mermaid
flowchart TD
    A["Open PRs by the author"] --> B{"Every file in the docs folder?"}
    B -- no --> S["Skip"]
    B -- yes --> C{"Pushed in the last 24 hours?"}
    C -- yes --> S
    C -- no --> D{"This commit already reviewed?"}
    D -- "yes, nothing new" --> W["Waiting on the author"]
    D -- "no, or a new comment" --> R["One reviewer reads it"]
    R --> V{"Any blocker?"}
    V -- yes --> RC["Request changes"]
    RC --> W
    W -- "author pushes or replies" --> R
    V -- no --> M["Comment, approve, squash merge"]
```

### So they don't pile up

- **Nothing new costs nothing.** If nobody pushed or commented since the last review, the script skips the PR and the model never sees it.
- **A reply counts.** If the author answers without pushing, the next run reads the answer.
- **You see who is waiting.** The run ends with the PRs waiting on the author, longest first. It never posts reminders.

### Digest

```
Spec PRs in acme/web, 2030-01-10

Open now: 4
  To review: 1
    #482 Export
  Waiting on octo-designer: 2
    #479 Import (6 days)
    #485 Billing (1 day)
  Not ready: 1
    #490 Search (pushed 3 hours ago, still inside the 24 hour quiet time)

Last 7 days: 5 reviewed, 2 sent back, 3 merged
    #471 Invoices (merged 2030-01-06)
    #474 Teams (merged 2030-01-08)
    #476 Tags (merged 2030-01-09)
```

---

## Settings

`~/.config/spec-review/settings.json`, or the file named in `$SPEC_REVIEW_SETTINGS`. It stays on your computer. To share it with your team, send them the file.

| Setting | Default | Meaning |
| --- | --- | --- |
| `repo` | required | The repo with the specs, as `owner/name` |
| `author` | required | GitHub login of the person who writes the specs |
| `docs_dir` | required | Only PRs where every file is in this folder are touched |
| `base` | `main` | The branch the specs merge into |
| `index` | `<docs_dir>/README.md` | The table that lists the specs |
| `quiet_hours` | `24` | Leave a PR alone this long after a push |
| `ask_first` | `false` | `true` shows the results and asks once before posting or merging |
| `built_in` | `[repo]` | Repos to search for "already built" |
| `code` | `[]` | Local checkouts to check the spec's claims against |
| `roles` | `[]` | User roles to walk each journey as |
| `guidance` | `[]` | Files with your team's own UI and product rules |
| `notes` | `""` | Anything else a reviewer should know |

<details>
<summary>A full example</summary>

```json
{
  "repo": "acme/web",
  "author": "octo-designer",
  "docs_dir": "docs/specs",
  "built_in": ["acme/web", "acme/api"],
  "code": [
    { "path": "~/code/web", "ref": "origin/main" },
    { "path": "~/code/api", "ref": "origin/main" }
  ],
  "roles": ["Owner", "Member", "Viewer"],
  "guidance": ["~/code/web/docs/ui-rules.md"],
  "notes": "acme/api is the backend for acme/web."
}
```

</details>

**What a spec looks like.** To mark a built spec, the script changes `status:` in its front matter and the Status column of its index row:

```yaml
---
status: ready     # draft, ready, partial or shipped
jira: WEB-12      # or ticket:
---
```

### Requirements

| Tool | Needed for |
| --- | --- |
| [Claude Code](https://claude.com/claude-code) | running the skill |
| `git` 2.38 or newer | reading PRs and fixing the index without touching your checkout |
| `python3`, `bash`, `awk` | the scripts |
| [`gh`](https://cli.github.com), logged in with write access | reading, posting, approving, merging |
| `jq` | posting the review |

---

## What it will and won't do

| Will | Won't |
| --- | --- |
| Approve and squash merge docs-only PRs by the author you name | Touch a PR with any file outside the docs folder |
| Push one commit to the PR branch when the index conflicts or a built spec needs its status changed | Force push, or push over someone else's commit |
| Fetch from GitHub into your checkout | Check out, stash, reset or edit your files |
| Leave a PR alone when another person requested changes | Dismiss or override someone's review |
| Run for anyone with write access | Run for the PRs' own author, because GitHub doesn't let you approve your own PR |

**Run it as the same person each time.** On GitHub, a Request changes review stays until the person who posted it approves or someone dismisses it. **One person at a time:** two runs at once could post twice.

---

## Troubleshooting

**`stopped: no settings file at ...`**
Create the file from step 2 of the quick start.

**`#482 is approved, but not merged: ...`**
GitHub refused the merge. The rest of the line is GitHub's reason, often a branch rule that needs another approval or a passing check. The next run lists the PR as ready to merge and doesn't review it again.

**`#482 has changed since commit ..., so review it again`**
Someone pushed after the review. Run it again.

**`docs/specs/... conflicts with main, so ... has to fix it`**
Two PRs changed the same spec. The script only fixes the index table.

**A PR is skipped and you want it reviewed now**
Name it: `/spec-review:run 482`. This skips the quiet time, never the docs-only rule.

**A PR was sent back, and the author disagrees**
They reply on the PR. The next run reads the reply.

---

## Repo layout

```
.claude-plugin/marketplace.json        marketplace entry
plugins/spec-review/
  .claude-plugin/plugin.json           plugin manifest
  skills/run/
    SKILL.md                           the workflow
    references/checks.md               what a reviewer checks, and what counts as serious
    references/voice.md                comment style guide
    scripts/spec_prs.py                picks, prepares and merges PRs, and prints the digest
    scripts/post-review.sh             posts a review file as one GitHub review
    scripts/check-review.sh            validates anchors, numbering, severity order
    scripts/anchors.sh                 prints added or removed lines as path:LINE:content
tests/                                 tests for the scripts, with a fake gh and real git repos
```

**Update:** `claude plugin update spec-review@claude-spec-review`. **Remove:** `claude plugin uninstall spec-review@claude-spec-review`.

## Contributing

Issues and pull requests are welcome. Before opening a PR:

```bash
claude plugin validate .
tests/run.sh
```

To try a change to the checks on a spec whose problems you already know, `spec_prs.py prepare <pr> --at <commit>` shows the PR as it was at that commit, without later comments.

Bump `version` in `plugins/spec-review/.claude-plugin/plugin.json` with every change. Installed copies only update when the version changes.

The comment scripts come from [claude-pr-reviewer](https://github.com/coderdeep11/claude-pr-reviewer), which does the same job for code.

## License

[MIT](LICENSE)
