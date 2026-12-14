---
name: template-retention
description: Change a retained source deck to reference-only, purging its file and content-bearing features.
---

# /template-retention <slug> <source-id>

Convert a retained source deck to reference-only.

1. `pptt summary <slug>` lists the template's sources and their ids (`src-1`, ...). Confirm with the
   user which deck, and tell them plainly before going on:
   - the file is deleted from `sources/`, but it stays in git history (and in any earlier download
     or clone) until history is rewritten; PLAN.md section 9.2 has the steps;
   - this cannot be undone here: to retain it again the deck must be added again.
2. Create a branch `template/<slug>/retention-<source-id>`.
3. `pptt purge --template <slug> --source <source-id>`. It needs the real file, not a Git LFS
   pointer (run `git lfs pull` first if it says so). It removes the deck, strips decorative text
   and images that only that deck contributed, turns exact text limits into buckets, replaces the
   source entry with a purge record, and notes the change in the CHANGELOG.
4. `pptt check <slug>`, then commit and open a PR. Mention the history rewrite again in the PR
   description if the deck must not stay downloadable.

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
