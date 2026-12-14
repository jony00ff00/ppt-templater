---
name: template-new
description: Create a new template from PowerPoint decks in the inbox. Use when the user wants to turn one or more .pptx/.ppt/.potx decks into a new template.
---

# /template-new <name>

Create a new template from decks in the inbox.

## Steps

1. `pptt doctor`: stop and report if anything required fails.
2. `pptt inbox list`. If decks were uploaded into the conversation instead, ask the user retain or
   reference **before** touching them, then move each in without opening it:
   `pptt inbox add <path> --retain` or `pptt inbox add <path> --reference`.
3. For decks listed as `undecided`, ask the user, one by one: *retain* (kept in `sources/`, public)
   or *reference only* (structure learned, then deleted; colours, fonts and sizes become suggestions).
4. `pptt extract --new <name>`, adding `--deck <file name>` when several decks are waiting.
   *Today (M1) this takes one retained deck; several decks per template arrive in M4 and
   reference-only decks in M5. Tell the user if they ask for either.* Exit code 3 means a layout
   still needs a purpose label: answer the pending tasks (see below) and run the same command again.
5. Summarise what `pptt` created (layouts, variants, type scale, image styles from
   `templates/<slug>/template.json`); confirm purpose labels and names with the user.
6. `pptt check <slug>`; show the user screenshots of the rendered layouts next to the originals
   (retained decks only).
7. Branch, commit, push, and open a pull request whose description comes from `pptt diff`.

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
