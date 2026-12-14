---
name: template-suggestions
description: Walk the user through colour, font family and font size suggestions noted from reference-only decks, and record each decision.
---

# /template-suggestions <slug>

Colours, font families and font sizes seen in reference-only decks never enter a template on
their own: `pptt` notes them in `templates/<slug>/suggestions.json`, and the user decides.

1. Work on the template's open branch, or create `template/<slug>/suggestions`.
2. `pptt suggestions list <slug>` shows the pending ones (`--all` includes decided ones, `--json`
   gives every field). Go through them one at a time.
3. For each, show what it is (the hex value, the font family, or the size next to the type-scale
   step it falls in), where it was used (its roles), how often, and which reference deck it came
   from. For colours, name the nearest existing token. Then offer:
   - **add** as a new token: `pptt suggestions decide <slug> <id> add [--name <token>]`
   - **alternate**: an alternate palette colour, font or size:
     `pptt suggestions decide <slug> <id> alternate`
   - **map** to an existing token, i.e. "this is our accent, just a different shade":
     `pptt suggestions decide <slug> <id> map --to token:color.accent1`
   - **step** (sizes only): widen that type-scale step's range to include it:
     `pptt suggestions decide <slug> <id> step`
   - **dismiss**: `pptt suggestions decide <slug> <id> dismiss`
   Decided values are not raised again when more reference decks are added.
4. `pptt check <slug>`, then commit `templates/<slug>/` to the template's PR with a message that
   lists the decisions.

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
