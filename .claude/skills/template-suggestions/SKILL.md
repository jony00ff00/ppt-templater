---
name: template-suggestions
description: Walk the user through colour, font family and font size suggestions noted from reference-only decks, and record each decision.
---

# /template-suggestions <slug>

Go through `templates/<slug>/suggestions.json` entries with status `pending`, one at a time.

For each, show what it is (swatch hex, font family, or size compared with the current type-scale
step), where it was used, how often, and which reference deck it came from. Offer:

- **add** as a new token
- **alternate**: add to an alternate palette (colours) or alternate type scale (sizes)
- **map** to an existing token
- **update step** (sizes only): widen the existing step's range
- **dismiss**

Record decisions with `pptt suggestions decide` *(M5)*, re-render affected layouts with
`pptt check <slug>`, and commit to the template's open PR.

## Rules that always apply

- **Never open, read, list, search or render anything in `inbox/reference/`.** Reference-only decks
  must not reach the model. Use only `pptt inbox list` (names), `pptt inbox add <file> --reference`
  (to move an uploaded deck in, without opening it) and `pptt extract`. A hook enforces this, and it
  blocks any shell command that mentions the inbox unless it is one of those pptt commands. If a
  commit message needs to mention the inbox, write it to a file and use `git commit -F <file>`.
- Reference-only decks can only be processed in a Claude Code cloud session. If `pptt` refuses
  because this is not one, tell the user to start a cloud session for this repo; do not work around it.
- This repository is **public**. Retained decks go to `sources/` and can be downloaded by anyone:
  confirm with the user, deck by deck, that each retained deck is fine to publish. Speaker notes,
  comments and document properties are stripped by default.
- Every number in a template (geometry, colours, sizes) comes from `pptt`. Do not invent or edit
  values by hand; use `pptt` commands.
- Judgement tasks: if `pptt llm show` says the provider is `host`, `pptt` may exit with code 3 and
  list pending tasks. Run `pptt llm pending`, read each task file, answer with
  `pptt llm answer <id> '<json>'` following its instructions and schema, then re-run the command.
  If another provider is configured, `pptt` calls it itself; do not answer for it.
- Work on a branch named `template/<slug>/<short-description>`, commit with clear messages, and open
  a pull request for review. Never push to `main`.
