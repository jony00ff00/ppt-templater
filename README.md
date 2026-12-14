# ppt-templater

Turn PowerPoint decks into reusable slide templates, published as static HTML and SVG.

- **`pptt`**: a Python tool, run from Claude Code with the skills in `.claude/skills/`, that
  extracts, checks and fills templates. Its output is committed here through pull requests.
- **Template site**: GitHub Pages, built from `templates/` and `site/` by `.github/workflows/pages.yml`
  on every push to `main`. One-time setup: Settings → Pages → Source: **GitHub Actions**.

See [PLAN.md](PLAN.md) for the full design and milestones. **Status: M0 (scaffold) done.**

> **This repository is public.** Retained decks are stored in `sources/` and anyone can download
> them. Reference-only decks are never committed: they are processed in a Claude Code cloud session
> and deleted, and the model only ever sees content-free summaries of them.

## Setup

```bash
pip install -e "tool[dev,anthropic]"
```

```bash
pptt init
```

```bash
pptt doctor
```

`pptt init` points git at `.githooks/` (a pre-commit content guard plus the Git LFS hooks),
configures Git LFS for this checkout and creates the git-ignored inbox. You also need
LibreOffice (for `.ppt` files and reference renders) and Chromium (for screenshots, from M2).

For Claude Code cloud sessions, `infra/cloud-setup.sh` is a ready-made environment setup script.

## Commands available now

| Command | What it does |
|---|---|
| `pptt doctor [--ci]` | Checks Python modules, config, schemas, git hooks, Git LFS, LibreOffice, Chromium, LLM settings |
| `pptt init` | One-time setup of a checkout |
| `pptt guard precommit\|ci` | Refuses anything that could leak deck content into this repo |
| `pptt inbox list\|add\|remove` | Decks waiting for extraction (names and sizes only) |
| `pptt llm show\|test\|pending\|answer` | The configured LLM, a content-free smoke test, and the `host` task queue |
| `pptt extract --new <name> [--deck <file>]…` | Turns the decks waiting (or the named ones) into one template in `templates/<slug>/`, merging matching layouts and variants across decks. Retained decks are stored stripped in `sources/<slug>/`; reference-only decks (cloud sessions only) add structure, are deleted, and leave a purge record and suggestions |
| `pptt summary <slug> [--out FILE]` | Markdown summary of a template (sources, layouts, variants, tokens, check results) for its pull request |
| `pptt site build [slug…] [--out DIR]` | Builds the static site into `_site/` (reads only `templates/`, `site/` and `schema/`); open `_site/index.html` or serve the folder |
| `pptt check [slug] [--update-previews] [--no-fidelity]` | Validates and renders every variant to HTML, compares with committed previews and with LibreOffice renders of the retained decks, checks `sources/` and evaluates content fit; report in `out/check/<slug>/` |
| `pptt fill <slug> <outline.json> [--out DIR]` | Chooses a variant for each slide of a JSON outline and renders the slides to `out/fill/<slug>/` (`index.html`, one file per slide, `report.json`) |
| `pptt fit choose <slug> <outline.json> [--json]` | The variant each slide would get, with reasons and alternatives |
| `pptt fit override <slug> <outline.json> --slide N --variant ID` | Records a corrected choice in `fit/overrides.json` (profile only, no text) |
| `pptt fit train` | Retrains the shared model (`fit/shared/model.json`) and per-template biases; updates variant envelopes |
| `pptt fit eval <slug> [--json]` | Held-out evaluation: how often a source slide gets its own variant back |
| `pptt suggestions list <slug> [--all] [--json]` | Colours, fonts and sizes noted from reference-only decks |
| `pptt suggestions decide <slug> <id> add\|alternate\|map\|step\|dismiss [--to TOKEN] [--name NAME]` | Records a decision and applies it to the template's tokens |
| `pptt purge [--template <slug> --source <id>]` | Deletes reference-only decks waiting; with a source, converts a retained deck to reference-only |
| `pptt corpus build` | Generates the synthetic test decks into `tests/corpus/out/` |

### Reference-only decks

A deck added with `pptt inbox add <file> --reference` is never read by the model and never
committed. `pptt extract` reads it in memory through an allow-list (slot roles, boxes, length
buckets, image styles, chart and table shapes), merges that structure into the template styled
with the template's own tokens, notes its colours, fonts and sizes in `suggestions.json`, and then
deletes it, also if extraction fails. `sources.json` keeps only a purge record: a label, a salted
fingerprint (so the same deck is recognised and `pptt check` can tell if it reappears in
`sources/`), the slide count and the list of fields kept. This runs only in Claude Code cloud
sessions.

### What `pptt extract` produces

```
templates/<slug>/template.json                    canvas, tokens (colours, fonts, type scale, image styles), assets, layoutOrder
templates/<slug>/layouts/<layout>/layout.json      purpose, how it was labelled, variantOrder
templates/<slug>/layouts/<layout>/<variant>.json   background and elements: shapes, assets and slots
templates/<slug>/assets/                           pictures from the masters and layouts (logos, backgrounds)
templates/<slug>/sources.json, CHANGELOG.md
templates/<slug>/fit/examples.json, model.json     content-fit profiles (counts only) and per-template model
fit/shared/model.json                              the ranking model shared by every template
sources/<slug>/<deck>.pptx                         the deck with notes, comments and properties removed
```

Font sizes are the effective sizes after PowerPoint's inheritance (run → paragraph → shape →
layout → master → theme → presentation defaults); a slot that shrinks text to fit records both the
nominal size (`pt`) and the smallest size seen (`minPt`). Slide text is never copied into the
template: slots keep only length statistics (characters, words, list items).

## How variants are chosen

Every source slide becomes a training example in `templates/<slug>/fit/examples.json`: its
*profile* (word counts per item, list levels, number of text blocks, figures, images and their
aspect ratios; never text) and the variant it used. To fill a slide, `pptt`:

1. places the content in each candidate variant's slots (title, text blocks with their headings,
   figures, images, charts, tables), noting what is left empty, dropped or moved;
2. lays out every text slot with the fonts the browser will use, so overflow and shrink-to-fit
   are measured rather than guessed;
3. compares the content with the variant's *envelope* (what its own slides held);
4. ranks the variants with a small model whose weights start from a readable judgement ("an empty
   image slot costs 3") and are tuned by `pptt fit train` on every template's examples. Templates
   with 30+ examples also learn a per-variant preference.

The choice is deterministic. Variants that have the same slots and differ only in design (for
example the same picture slot with different image styles) are interchangeable for content;
`pptt fit eval` counts them separately.

## Choosing the LLM

Set `[llm]` in `pptt.toml` (a reviewed change for the whole team), or override one run with
`--llm-provider/--llm-model/--llm-base-url` or the `PPTT_LLM_*` environment variables.

| `provider` | Who answers |
|---|---|
| `host` (default) | The agent running `pptt`: in Claude Code, the model Claude Code is using |
| `anthropic` | The Claude API, through the official SDK (`model` required; key from `api_key_env` or the SDK's own credentials, e.g. `ant auth login`) |
| `openai_compatible` | Any OpenAI-compatible endpoint at `base_url`: vLLM, Ollama, LM Studio, gateways |
| `none` | Nobody: rules only, undecided items are asked of the user |

Keys never go in `pptt.toml` (it is public, and `pptt` refuses to load it if it looks like it
contains one); `api_key_env` names the environment variable instead. Per-task overrides go under
`[llm.tasks.<task>]`. Whatever the provider, reference-only material is sent only as content-free
summaries that pass `schema/llm-reference-payload.schema.json`.

## Tests

```bash
pytest tool/tests -q
```
