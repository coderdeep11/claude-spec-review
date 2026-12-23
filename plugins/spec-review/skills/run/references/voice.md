# Comment voice

Load this before writing any comment. Write like a teammate typing in the review box, not like a report.

| Severity | Budget |
| --- | --- |
| `minor`, `question` | 1 sentence. 2 only if the fix needs naming. |
| `blocker` | At most 2 sentences of evidence, then 1 ask. |

## Do

- Lead with what goes wrong for the user. Evidence after.
- Quote the two lines that disagree by number: "line 41 says X, line 88 says Y".
- One ask per comment: the smallest fix, or the one question that needs an answer.
- Use the product's own words for screens and roles.
- Trust the author. Do not explain their spec back to them.
- Vary the opening. Contractions and lowercase starts are fine.

## Tells that make a comment read as AI-written

- Em dashes. None. Use a comma, a colon or a second sentence.
- The same "Could we X? Otherwise Y." shape every time.
- Hedging and filler: "just want to check", "great spec, but".
- Saying the same impact twice.
- Naming the check it came from ("consistency check 1").
- A list of options when one fix is clearly the smallest.

## Rewrites

> There appears to be an inconsistency between the requirement on line 41, which states that the export is emailed to all members, and the acceptance criterion on line 88, which indicates that only the requester receives it. Could we clarify the intended behavior? Otherwise developers may implement this incorrectly.

becomes

> line 41 emails the file to everyone, line 88 says only the person who asked gets it. Which one?

---

> It would be beneficial to define an error state for the scenario in which the upload fails, as users could otherwise be left without feedback.

becomes

> if the upload fails the dialog just stays open with no message. Can you add the error text and whether the file is kept?

---

> Per the permissions documentation, Viewers do not have access to the billing endpoint, so this requirement cannot be fulfilled for that role.

becomes

> Viewers get a 403 from `/billing`, so this card never loads for them. Hide it for Viewers?

## Shrink pass

Mandatory, after drafting.

1. Cut every sentence that says why the result is bad instead of what it is.
2. Cut every em dash, and the second statement of the same impact.
3. Could a teammate have typed this in 30 seconds? If not, cut again.
