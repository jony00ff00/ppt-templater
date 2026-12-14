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
4. Create the branch first: `git checkout -b template/<slug>/initial` (slug = the name in lowercase
   with hyphens; `pptt` prints it).
5. `pptt extract --new <name>`. With no `--deck`, every retained deck waiting is used and they make
   **one** template: layouts that match across decks are merged, and slides with the same structure
   become one variant, so decks from the same brand do not produce duplicates. To use only some,
   repeat `--deck <file name>`. Decks with a different slide size are refused (make separate
   templates); a deck identical to another is skipped. Every reference-only deck waiting is used
   too: only its structure joins the template (styled with the retained decks' colours and fonts,
   or neutral ones if every deck is reference-only), and it is deleted afterwards, even if
   extraction fails. Reference-only decks need a cloud session; `pptt` exits with code 2 otherwise.
   Exit code 3 means the LLM still has to label a layout or name a variant: answer the pending
   tasks (see below) and run the same command again.
   Before committing, read the user `pptt`'s line "These retained decks will be public once
   pushed" and get their explicit yes for each deck it lists.
6. Summarise what `pptt` created: `pptt summary <slug>` lists sources, layouts, variants (with how
   many slides each covers), tokens and type scale. Confirm purpose labels and variant names with
   the user; use `/template-curate` for changes. If `pptt` noted suggestions from reference-only
   decks, offer `/template-suggestions <slug>`.
7. `pptt check <slug>`. Show the user the side-by-side images in `out/check/<slug>/fidelity/` for
   the lowest-scoring layouts and slides (retained decks only), and explain any warning plainly.
   Then `pptt check <slug> --update-previews` to add the preview snapshots.
8. Commit `templates/<slug>/` and `sources/<slug>/` (write the message to a file and use
   `git commit -F`), push the branch, and open a pull request:
   `pptt summary <slug> --out <scratch file>` gives its description. Tell the user that merging it
   publishes the template on the site within minutes.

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
