---
name: template-add
description: Add more decks to an existing template to broaden what it covers. Use when the user wants to supplement a template with new .pptx files.
---

# /template-add <slug>

Supplement an existing template with more decks; produces the template's next version as a PR.

## Steps

1. `pptt doctor`, then `pptt inbox list`; settle retain vs reference for each deck as in
   `/template-new`.
2. `pptt extract --add <slug>` *(M7)*.
3. Explain the diff: new layouts and variants, variants that gained evidence, envelope and model
   changes, new suggestions. Offer `/template-suggestions <slug>` for pending suggestions.
4. `pptt check <slug>`, then branch, commit, push, and open a PR with `pptt diff` in the description.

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
