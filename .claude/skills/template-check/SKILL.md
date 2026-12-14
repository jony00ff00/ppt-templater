---
name: template-check
description: Run pptt's checks on the repo or one template and explain the results in plain language. Use when the user asks whether the setup or a template is OK.
---

# /template-check [slug]

## Available now (M0)

1. `pptt doctor`: machine and repo readiness (Python modules, LibreOffice, Chromium, Git LFS, hooks,
   config, schemas, LLM provider). If git hooks or the LFS filter are missing, run `pptt init`.
2. `pptt guard ci`: nothing in the repo that could leak content (no Office files outside
   `sources/`, nothing from the inbox, every deck in `sources/` LFS-tracked and registered, template
   JSON files valid against their schemas).
3. `pptt llm show` and, if the user wants, `pptt llm test` (with the `host` provider, answer the
   pending task as described below, then re-run).
4. `pytest tool/tests -q`.

Report each as passed or problem, with the fix for any problem.

## Later milestones

`pptt check <slug>` (M2): render every variant to HTML and SVG, compare with committed previews and
with the original slides, check HTML vs SVG consistency and fit-model accuracy.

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
