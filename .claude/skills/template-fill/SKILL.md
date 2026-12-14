---
name: template-fill
description: Fill a template with new content and render slides as HTML and SVG. Use when the user gives text, a document or an outline and wants slides made from a template.
---

# /template-fill <slug>

Turn the user's material into slides from a template. You structure the content; `pptt` chooses
the variant for each slide (so choices are reproducible) and renders them.

1. `pptt summary <slug>` to see the template's layouts and variants.
2. Structure the user's material (pasted text, a document, an outline) into a JSON outline and
   write it to a scratch file, e.g. `out/fill/<slug>.outline.json`. One object per slide:

   ```json
   {"slides": [
     {"title": "Quarterly review", "subtitle": "Operations, March 2026"},
     {"title": "What we delivered", "points": ["Migrated billing", ["nested point"], "Hired two engineers"]},
     {"title": "Options", "blocks": [{"heading": "Build", "points": ["Full control"]},
                                     {"heading": "Buy", "points": ["Fast"]}]},
     {"title": "By the numbers", "numbers": [{"value": "42%", "label": "growth"}]},
     {"title": "Our office", "images": [{"src": "photo.jpg"}], "text": "A paragraph."},
     {"title": "Revenue", "chart": {"type": "bar", "labels": ["N", "S"], "series": [{"name": "2025", "values": [4, 6]}]}},
     {"title": "Plan", "table": [["Step", "Owner"], ["Design", "Ana"]]},
     {"quote": "…", "caption": "…"}
   ]}
   ```

   Keep the user's wording; split long material into slides of a sensible size rather than
   cramming. Use `blocks` for parallel groups (columns, options, before/after), `points` for one
   list, `text` for prose. Image paths are relative to the outline file. Optional per slide:
   `"purpose"` (a layout purpose hint, e.g. `comparison`) and `"variant"` (force a variant).
3. `pptt fill <slug> <outline>` renders every slide to `out/fill/<slug>/` (git-ignored):
   `index.html` shows the deck, `slide-NN.html` one slide each, `report.json` the choices.
   `pptt fit choose <slug> <outline>` shows the choices without rendering.
4. Tell the user which variant each slide got and why (the printed reasons: how many example
   slides it matches, what was left empty or shrunk), and the next-best alternative. Offer to show
   a slide in another variant: set `"variant"` on that slide and run `pptt fill` again.
5. If the user prefers another variant, record it with
   `pptt fit override <slug> <outline> --slide <n> --variant <id>` (it stores the slide's profile
   only: counts, no text), then `pptt fit train`. Offer to commit `templates/<slug>/fit/` and
   `fit/shared/model.json` on a branch `template/<slug>/fit-overrides` and open a small PR, so the
   next choices learn from it.

Never commit `out/` or the outline: they hold the user's content.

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
