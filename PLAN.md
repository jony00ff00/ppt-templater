# ppt-templater — Implementation Plan

Turn PowerPoint decks into reusable templates, published as **static HTML** (first) and **SVG** (second), in two components that share one GitHub repository:

| | Component | What it is | Who uses it |
|---|---|---|---|
| **A** | **Extractor** | A Python command-line tool (`pptt`) plus Claude Code skills and hooks, kept in this repo. Team members run it from Claude Code (desktop, CLI or a cloud session) to extract, check, curate and fill templates. Output is committed to the repo through pull requests. | The team (~5 people) |
| **B** | **Template site** | A static site on **GitHub Pages**, built by GitHub Actions from the `templates/` folder on every merge to `main`. Browse templates, preview layouts, copy HTML, download HTML/SVG/token packs. | Anyone with the link |

The repository is the single source of truth: templates, retained source decks, versions (git tags), review (pull requests) and the activity log (git history). No server or database to run.

> **The repository is public.** As decided for now, retained decks are stored in this repo (`sources/`, Git LFS), so **anyone can download them and read their content**. Only add decks as *retained* if they are fine to publish. Moving them later to a private store is one setting (`sources.path` in `pptt.toml`) plus a history clean-up (section 9.2).

**Requirements carried over**

1. **Flexible ingestion:** decks can be added one at a time, as a batch, or later to supplement an existing template.
2. **Per-file retention:** each deck is either **retained** (kept as a source) or **reference-only** (used to learn structure and content fit, then deleted; its content is never written anywhere).
3. **Content-fit learning:** learn from the variation across a template's slides which layout variant suits which shape of content.
4. **Reference-only = structure only:** their colours, font families and font sizes are only *noted* as suggestions for the team to accept or dismiss.
5. **Typography and image styling** are captured and reproduced.
6. **Small team:** ~5 people, ~20 templates, 1–5 decks per template.
7. **Output:** static HTML first, SVG second. No React.
8. **Input:** PowerPoint only (`.pptx`, `.potx`, legacy `.ppt`).

**What changes from the previous plan**

| Before | Now |
|---|---|
| Web app + API + Postgres + worker | `pptt` CLI run by Claude Code; state is files in git |
| Self-hosted LLM (vLLM) | The LLM is **configurable** (3.6). Default: Claude, driving the tool in Claude Code. Alternatives: any Claude model by API, any OpenAI-compatible endpoint (including self-hosted vLLM/Ollama), or none. |
| Proposed/published versions in a database | Pull request = proposed version; merge = published; git tag = version |
| Activity log table, name tags | Git history and PR comments, with git authors |
| Team UI for browsing and preview | GitHub Pages site |
| Retained originals in server storage | `sources/` in this repo, via Git LFS (section 9.2) |
| Reference-only decks processed anywhere | Reference-only decks are processed **only in Claude Code cloud sessions** (3.3) |

---

## 1. Core concepts

| Concept | Meaning |
|---|---|
| **Template** | A versioned design system: theme tokens + layouts and their variants + content-fit data. Lives in `templates/<slug>/`. |
| **Source deck** | A `.pptx`/`.ppt`/`.potx` used to build a template. Has a retention mode. |
| **Inbox** | The git-ignored folder where decks are dropped before extraction: `inbox/retain/` and `inbox/reference/`. |
| **Retention mode** | `retained`: original kept in `sources/` (public, see above), content usable. `reference_only`: only allow-listed, content-free features are written; the original is deleted from the inbox after extraction. |
| **Theme tokens** | Colours, fonts, type scale, spacing, line/fill/effect styles, image styles. |
| **Layout / variant** | A slide purpose (*comparison*) and its concrete arrangements (*2 columns*, *3 columns*, *table*). |
| **Slot** | A fillable region with a role, styling and constraints. |
| **Content profile** | Content-free description of content: counts, lengths, list depth, images and their aspect ratios. |
| **Suggestion** | A colour, font family or font size noted from a reference-only deck, awaiting a team decision. |
| **LLM provider** | The model `pptt` uses for judgement tasks: the host agent (Claude Code), an API, or none (3.6). |
| **Template IR** | The renderer-neutral JSON description of a template. Exporters and the site read only this. |

---

## 2. Architecture

```
 Team member: Claude Code (desktop / CLI / cloud session) with this repo checked out
 ┌───────────────────────────────────────────────────────────────────────────┐
 │  inbox/retain/        inbox/reference/          (git-ignored)              │
 │        │                    │  Claude is blocked from reading these (3.4)  │
 │        └────────┬───────────┘                                              │
 │                 ▼                                                          │
 │        pptt extract  ── deterministic Python: parse, tokens, geometry,     │
 │                 │        clustering, profiles; allow-list for reference    │
 │                 ▼                                                          │
 │        templates/<slug>/…   ◄── LLM: purpose labels, names, curation,      │
 │                 │                suggestion walkthrough, visual review     │
 │                 ▼                                                          │
 │        pptt check  ── schema, privacy guards, render HTML/SVG, visual diff │
 │                 ▼                                                          │
 │        branch → commit → pull request                                      │
 └─────────────────┬─────────────────────────────────────────────────────────┘
                   ▼
 GitHub repo ── PR: validate.yml (schema, privacy, tests, render snapshots)
                   │ merge to main
                   ▼
              pages.yml: pptt site build ──► GitHub Pages (public site)

 Retained originals ──► sources/ in this repo (Git LFS; public)
 Reference-only decks ──► only ever inside a Claude Code cloud session container
```

**Division of labour**

| `pptt` (deterministic Python) | LLM (Claude in Claude Code by default; configurable, 3.6) |
|---|---|
| Parsing, inheritance resolution, typography and image-style capture | Labelling slide purpose where rules can't decide |
| Geometry, clustering into layouts and variants | Naming layouts and variants; explaining clusters to the user |
| Allow-list serialisation, purge, guards | Asking the user retain vs reference per deck |
| Content profiles, envelopes, ranking model, fit scoring | Walking the team through suggestions and conflicts |
| HTML/SVG/token export, site build | Reviewing rendered screenshots against the original (retained decks only) and flagging differences |
| Visual diff metrics | Turning unstructured text into structured content for filling |
| | Writing commit messages, PR descriptions and changelog entries |

The LLM never invents geometry or styling; every number in a template comes from `pptt`.

---

## 3. Component A: the extractor in Claude Code

### 3.1 What lives in the repo

- `tool/` — the `pptt` Python package (installable with `pip install -e tool/` or `uv`).
- `.claude/skills/` — one skill per workflow (3.2). Each tells Claude which `pptt` commands to run, what to ask the user, and what it may and may not read.
- `.claude/settings.json` — permission rules (deny reads of `inbox/reference/**`) and hook registration.
- `.claude/hooks/guard_reference.py` — a `PreToolUse` hook that blocks any Read/Grep/Glob/Bash call touching `inbox/reference/`, except the exact `pptt extract` / `pptt purge` invocations.
- `pptt.toml` — repo config: default retention mode, sources path, LLM provider and model (3.6), what the LLM may read (3.4), cloud-only rule for reference decks (3.3), canvas defaults. Holds **no secrets**: API keys are read from environment variables.
- `.githooks/pre-commit` — installed by `pptt init`; refuses Office files anywhere except LFS-tracked files in `sources/` that are registered as retained, anything under `inbox/`, and reference features that fail the allow-list schema.

### 3.2 Workflows (Claude Code skills)

| Skill | What happens |
|---|---|
| `/template-new <name>` | Lists decks in the inbox; asks retain vs reference for each (default from `pptt.toml`); runs `pptt extract`; summarises the clusters found; proposes purpose labels and names for the user to confirm; runs `pptt check`; shows screenshots of rendered layouts next to the original slides (retained decks only); creates a branch, commits and opens a PR. |
| `/template-add <slug>` | Same, but merges into an existing template. The PR description lists new layouts and variants, variants that gained evidence, envelope and model changes, and new suggestions. |
| `/template-suggestions <slug>` | Goes through pending colour, font and font-size suggestions one by one; records each decision in `suggestions.json`; re-renders affected layouts; commits to the open PR. |
| `/template-curate <slug>` | Rename, merge/split clusters, edit slot roles, constraints and type sizes, hide variants; `pptt` applies the edit, Claude explains the effect and re-checks. |
| `/template-check [slug]` | Runs all checks (section 14) and reports in plain language. |
| `/template-fill <slug>` | Takes content (pasted text, a document, a JSON outline); Claude structures it; `pptt fit` picks variants and renders filled slides to `out/` (git-ignored) as HTML and SVG. If the user overrides a choice, the override (profile only) is recorded as a training example. |
| `/template-retention <source>` | Changes a retained source to reference-only: purges the original and its content features. (The reverse needs the deck to be added again.) |

Every skill also works as plain CLI (`pptt extract`, `pptt check`, …) for anyone not using Claude Code; Claude adds the judgement steps and the PR plumbing.

### 3.3 Where it runs

- **Claude Code cloud sessions (required for reference-only decks):** decks are uploaded into the session and moved into the inbox. A cloud environment setup script installs LibreOffice and the Python dependencies (Chromium and Playwright are already present). The container is discarded after the session, so a reference-only deck leaves nothing behind; everything worth keeping is committed and pushed.
- **Claude Code on a team member's computer:** allowed for **retained** decks and all other work (curation, checks, filling, suggestions). Requires Python 3.12, LibreOffice and Chromium (Playwright); `pptt doctor` checks these.
- **Enforcement:** `pptt extract` refuses any reference-only deck unless it is running in a Claude Code cloud session (detected from the `CLAUDE_CODE_REMOTE=true` environment variable those sessions set). The rule is `reference_only.require_cloud = true` in `pptt.toml`; turning it off is a reviewed change to a committed file, not a command-line flag. The skills also tell the user, before they upload, to switch to a cloud session for reference decks.
- **Network:** with the default LLM (Claude Code itself) no extra network access is needed. With an API provider (3.6), the cloud environment must allow that provider's host and hold its key as an environment secret.

### 3.4 What the LLM may see

Whatever the LLM reads leaves the machine (to Anthropic, or to whichever provider is configured in 3.6, unless that is self-hosted). The tool controls what reaches it, the same way for every provider:

| Material | The LLM sees |
|---|---|
| Reference-only decks | **Only** the content-free summary `pptt` produces: slot roles, normalised boxes, counts, length buckets, image aspect ratios, style references. Never the file, text, images, renders or metadata. Not configurable. Enforced by `pptt` building every LLM request for these decks from allow-listed fields only, and, in Claude Code, by the hook and permission rules (3.1). |
| Retained decks | Structure summaries, slide text, notes and rendered slide images (`llm.reads_retained_content = true`, as decided). Used for better purpose labels and for visual review of renders against the originals. Can be set to `false`, e.g. when pointing at a provider the team trusts less. |
| Templates in `templates/` | Everything (it is public on the site). |
| Content passed to `/template-fill` | What the user gives it. |

The hook is pattern-based on Bash commands, so the allow-list in `pptt` is the primary protection: nothing content-bearing is printed or sent for reference decks, whatever flags are used.

### 3.5 Team workflow through git

- **One branch per change** (`template/<slug>/<short-desc>`); the PR is the proposed version.
- **Review:** another team member reviews the PR. The PR description (written by Claude from `pptt diff`) shows what changed, with rendered previews attached as a CI artifact.
- **Publish:** merging to `main` publishes. CI tags the merge `<slug>/v<n>` and appends to `templates/<slug>/CHANGELOG.md`.
- **Who did what:** git authors and PR history replace the activity log.
- **Concurrent edits:** two PRs touching the same template conflict in JSON. `pptt` writes files deterministically (sorted keys, stable IDs, one file per variant), and `/template-add` rebases by re-running the merge from the sources rather than hand-merging JSON.
- **Branch protection on `main`:** require one review and passing checks.

### 3.6 Configurable LLM

Every judgement task `pptt` needs is defined once, independent of the model, in `tool/pptt/llm/tasks/`: a prompt, an input built only from permitted fields (3.4), and a JSON Schema for the answer. Tasks: `label_purpose`, `name_layout`, `structure_content`, `review_render` (needs vision), `explain_fit`, `summarise_diff`. Because answers are schema-checked, any provider can be swapped in without changing the rest of the tool.

**Provider modes** (`[llm]` in `pptt.toml`):

| `provider` | How tasks are answered | Typical use |
|---|---|---|
| `host` (default) | `pptt` writes the task (input + schema) for the agent running it; in Claude Code the skill has Claude answer and passes the answer back (`pptt answer`). The model is whatever Claude Code is using; change it with Claude Code's own model setting. | Normal use in Claude Code |
| `anthropic` | `pptt` calls the Claude API directly with the configured model. | Running `pptt` outside Claude Code, CI-style batch jobs, or pinning a specific Claude model |
| `openai_compatible` | `pptt` calls any endpoint speaking the OpenAI chat-completions API at `base_url`: self-hosted vLLM, Ollama or LM Studio, or hosted gateways and providers. | Self-hosted or alternative models |
| `none` | No LLM. Rules only; anything rules can't decide is asked of the user at the prompt; visual review uses metrics only. | Offline, or when no model may be used |

**Config example**

```toml
[llm]
provider = "openai_compatible"       # host | anthropic | openai_compatible | none
model = "qwen3-72b-instruct"
base_url = "http://llm.internal:8000/v1"
api_key_env = "PPTT_LLM_API_KEY"     # name of the env var; the key itself is never in the repo
vision = true                        # false → review_render falls back to metrics only
reads_retained_content = true
timeout_s = 120
max_retries = 2

[llm.tasks.review_render]            # optional per-task override
provider = "anthropic"
model = "claude-opus-5-5"
api_key_env = "ANTHROPIC_API_KEY"
```

**Behaviour**
- **Switching:** edit `pptt.toml` (a reviewed change for the whole team), or override for one run with `PPTT_LLM_PROVIDER`, `PPTT_LLM_MODEL` and `PPTT_LLM_BASE_URL` environment variables, or `pptt --llm-provider … --llm-model …`. `pptt llm show` prints the effective setting; `pptt llm test` sends a small task and checks the answer validates.
- **Capability checks:** if a model can't return valid JSON for a task after retries, or lacks vision for `review_render`, `pptt` falls back to the `none` behaviour for that task and says so in its output and the PR.
- **Recording:** each template's `sources.json` notes which provider and model produced its labels, so a PR shows when the model changed.
- **In Claude Code with an API provider:** Claude still runs the skills (the conversation, git and PRs), but `pptt` sends its judgement tasks to the configured provider instead of asking Claude. The skills read `pptt llm show` and adjust.
- **Reference-only rule** (3.4) applies to every provider; a self-hosted provider does not relax it.

---

## 4. Component B: the GitHub Pages site

### 4.1 Build and deploy
- `pages.yml` runs on push to `main`: install `pptt`, run `pptt site build` into `_site/`, upload with `actions/upload-pages-artifact`, deploy with `actions/deploy-pages`.
- The build reads **only** `templates/` and `site/` (page templates and styles). It never reads the inbox or `sources/`.
- Pure static output: HTML, CSS, SVG, a little vanilla JS for filtering and copy buttons. The generator is part of `pptt` (Jinja), so there is no Node toolchain.

### 4.2 Pages
| Page | Contents |
|---|---|
| **Home** | Gallery of templates with a cover preview; filter by purpose (comparison, timeline, KPI…). |
| **Template** | Colour tokens with swatches, type scale with live samples, image styles, all layouts and variants as previews, changelog, download links. |
| **Variant** | Live HTML preview (empty, and filled with sample content) at several widths; the SVG version side by side; slot specification (roles, font sizes, constraints); its content envelope ("fits 2 items, 10–80 words each, up to 2 images"); copy-HTML button; download HTML and SVG. |
| **Downloads** | Per template version: zip of `html/`, `svg/`, `tokens.json`, `tokens.css`, fonts where licence allows. |
| **Versions** | Each published version stays available at `/t/<slug>/v<n>/`; `/t/<slug>/` points to the latest, so links can pin a version. |
| **Playground** (later) | Paste a JSON outline; a small JavaScript port of the envelope matching and fit scoring (using canvas text measurement) picks a variant and renders it in the browser. |

### 4.3 Public (as decided)
The repository and the Pages site are public. Consequences:
- The site shows template structure, tokens, approved assets and **sample content**. It does not link to or display retained decks, even though they are downloadable from the repo itself.
- Logos and other images in masters become template assets only when the team approves them.
- Fonts: only fonts licensed for web distribution (e.g. Google Fonts) are bundled; others fall back to metric-compatible open fonts (Calibri → Carlito, Cambria → Caladea, Arial → Liberation Sans) and the download notes which font to install.

---

## 5. Ingestion and analysis pipeline

### 5.1 Adding decks
| Mode | How |
|---|---|
| Single | One deck in the inbox, `/template-new`. |
| Batch | Several decks in the inbox, `/template-new`; analysed in parallel, merged in one step. |
| Supplement | Decks in the inbox, `/template-add <slug>`; creates a PR for the next version. |

Decks placed in `inbox/retain/` or `inbox/reference/` take that mode; decks placed directly in `inbox/` are asked about one by one, with the default from `pptt.toml`.

### 5.2 Validation and safety
- Check magic bytes and zip structure; strip macros; cap size, slide count and decompressed size.
- LibreOffice runs with no network access where the platform allows (always in CI and cloud sessions).
- Duplicate detection: SHA-256 for retained decks; salted HMAC for reference-only decks, stored in `sources.json` so a re-added deck is recognised without a reversible fingerprint.

### 5.3 Pipeline (`pptt extract`)
1. **Normalise.** `.ppt` → `.pptx` via LibreOffice; resolve relationships; read slide size.
2. **Resolve inheritance** through slide → layout → master → theme, including `clrMap`, placeholder inheritance and the master's text-style levels.
3. **Typography** (section 6).
4. **Image styling** (section 7).
5. **Other tokens:** colour scheme, fonts, format scheme; observed colours clustered in Lab space; spacings snapped to a scale.
6. **Geometry:** EMU → normalised units and base px; rotation, flips, z-order, groups, connectors.
7. **Cluster** into layouts (purpose + role set) and variants (counts/arrangements).
8. **Label purpose:** rules first; ambiguous clusters are listed for Claude to label from the content-free summary (and, for retained decks, text only if allowed by 3.4). The user confirms.
9. **Content profiles and slot statistics** (section 8).
10. **Merge** into the template (section 10).
11. **Purge** reference-only decks (section 9).

Out of scope for v1 fidelity: SmartArt internals, OLE objects, 3D, animations (metadata only), video/audio. These become opaque placeholder slots.

---

## 6. Typography capture

Font sizes and the type hierarchy are captured for all decks. For **retained** decks they become tokens directly. For **reference-only** decks the sizes are **suggestions** (section 9.3); what is kept as structure is only the *relative* hierarchy (which slot is the largest, list levels step down, title vs body ratio), so layouts learned from them still render sensibly with the template's own type scale.

Captured per text slot and per paragraph level:
- **Effective font size** after inheritance (in pt and in canvas-relative units), and the **autofit state**: `normAutofit fontScale` / `lnSpcReduction`, `spAutoFit`, or none. Both the nominal size and the size actually displayed are stored, so the template can say "44 pt, shrinks to ~36 pt for long titles".
- Size per **list level** (`lvl1`–`lvl9`), bullet character/image, indent and hanging indent.
- Line spacing, space before/after, letter spacing (`spc`), baseline offset, alignment, vertical anchor, text box insets, column count, wrap mode.
- Weight, italic, underline, caps (`cap="all"`/`small`), text colour (as token reference), text outline/shadow/glow.

Derived:
- A **type scale** token set (`display`, `title`, `h2`, `body`, `body-sm`, `caption`, `footnote`), built by clustering observed sizes and ranking them by role. Each step records its range across the template ("title: 40–44 pt, 44 typical").
- Per-slot size ranges across variants, which feed the content-fit model (a variant with 32 pt body text fits fewer words than one with 18 pt).

**Font families:**
- Retained decks: family and fallback stack become tokens directly.
- Reference-only decks: families are recorded as **suggestions** only (section 9.3).

**Font sizes from reference-only decks:** each observed size is mapped to a step of the template's type scale by role (title, body level 1, caption…). Where it matches the existing step's range it is just extra evidence; otherwise it becomes a suggestion ("reference deck #2 uses 54 pt titles; template uses 40–44 pt"). Until approved, the layout uses the template's existing step.

Export: CSS `font-size` in `cqw`/`%` of the slide container (scales with the slide), with pt values kept in comments and tokens; SVG `font-size` in viewBox units. Autofit is reproduced by our own fitting step (measured with real font metrics), not by browser auto-sizing.

---

## 7. Image styling capture

Styling applied to images is kept for **all** decks; the image pixels themselves are kept only for retained decks.

| PowerPoint property | Captured as | HTML/CSS | SVG |
|---|---|---|---|
| Crop (`srcRect`) | crop insets in % | `object-fit` + `object-position`, or wrapper with offset image | `<image>` inside `<clipPath>` / nested `<svg>` viewBox |
| Fill mode (stretch / tile) | `fit: cover\|contain\|stretch\|tile` | `object-fit`, `background-repeat` | `preserveAspectRatio`, `<pattern>` |
| Shape mask (rounded rect, ellipse, custom geometry) | mask geometry (preset + adjust values, or path) | `border-radius`, `clip-path: path()/ellipse()` | `<clipPath>` |
| Border / outline (`ln`) | width, colour token, dash, compound, cap | `border` / `outline` (or SVG overlay for compound lines) | `stroke` on mask shape |
| Shadow (outer/inner/perspective) | blur, distance, angle, colour, alpha | `box-shadow` / `filter: drop-shadow()` | `<filter>` with `feDropShadow` |
| Glow, soft edges | radius, colour | `filter`, `mask-image` gradient | `<filter>` / `<mask>` |
| Reflection | distance, size, alpha | `-webkit-box-reflect` (with fallback) | mirrored `<use>` + gradient mask |
| Transparency (`alphaModFix`) | opacity | `opacity` | `opacity` |
| Recolour: grayscale, duotone, `clrChange`, colour wash | filter recipe | `filter: grayscale()`, duotone via SVG filter reference | `<feColorMatrix>` / `<feComponentTransfer>` |
| Brightness / contrast (`lum`) | values | `filter: brightness() contrast()` | `<feComponentTransfer>` |
| Picture style presets (frames, bevels) | decomposed into the above where possible | as above | as above |
| Rotation, flip | transform | `transform` | `transform` |
| Image as shape fill (`blipFill` on a shape) | treated as image slot with the shape as mask | as above | as above |
| Artistic effects (blur, pencil, etc.) | effect name + params | `filter: blur()` where possible, else flagged | `<filter>` where possible, else flagged |

Image styles are tokenised (`image-style.rounded-shadow`, `image-style.duotone-primary`) so a slot refers to a named style, and new images placed in that slot get the same treatment. Unsupported effects are listed in the export report rather than silently dropped.

For reference-only decks, recolour/duotone colours are stored as token references if they match existing tokens, otherwise as suggestions.

---


## 8. Content-fit learning ("use cases")

The goal: given new content, pick the layout variant that fits it best, based on how the template's own slides vary.

**Training data.** Every slide in every source deck is one example: *(content profile → variant used, plus how well it fit)*. Profiles are computed by `pptt` from the deck while it is open:
- Retained decks: from the actual text and images.
- Reference-only decks: the **profile only** (counts, length buckets, image aspect ratios, list depth), written through the allow-list. No text is kept.

Profiles are stored in `templates/<slug>/fit/examples.json`, so the training data is in the repo and the models can be rebuilt by anyone.

**What is learned per template:**
1. **Variant envelopes:** for each variant, the observed range of each profile feature (e.g. *comparison / 3 columns*: 3 items, 15–60 words each, optional icon). Built from slot statistics plus typography (font size bounds how much text fits).
2. **A ranking model:** a small, explainable model (gradient-boosted trees or logistic regression) on profile features → variant. Retrained by `pptt fit train` whenever a template changes; runs on a laptop CPU in seconds. Stored as JSON so it can be diffed and loaded by the site's playground later.
3. **Fit scoring at render time:** each candidate variant is actually laid out with measured fonts; overflow, excess shrink (below the variant's minimum font size) or empty slots reduce the score. The best real fit wins.

**Learning with small templates.** With 1–5 decks per template, a template may have only 10–150 slides, and some variants only one or two examples. So:
- **Envelopes plus fit scoring are the primary mechanism** and work from a single example (an envelope starts as the example's own profile with a tolerance, then widens as evidence arrives).
- The per-template ranking model is only trained once a template has enough examples (e.g. ≥ 30 slides and ≥ 3 per variant).
- A **shared ranking model across all templates** (`fit/shared/`) learns general preferences from *relative* features ("items ÷ variant capacity", "words ÷ slot capacity at the slot's font size", "images ÷ image slots"). These mean the same thing in every template, so the ~20 templates together give enough data. Per-template models, where they exist, are blended with it.

**Where Claude helps:**
- Turning unstructured input (a paragraph, a document section) into structured content (`title`, `points[]`, `figures[]`) whose profile can be ranked.
- Explaining the choice and offering alternatives ("chose *3 columns*: 3 items, each 20–40 words, matches 11 examples; *table* also fits").
- It does not choose variants itself; the ranking model and fit score do, so choices are reproducible.

**Feedback loop:** when a user overrides a choice in `/template-fill`, the override (profile and chosen variant, no text) is added to `fit/overrides.json` in a small PR, and used in the next retrain.

---

## 9. Retention and privacy

### 9.1 What is kept vs destroyed

| Data | `retained` | `reference_only` |
|---|---|---|
| Original file | `sources/` (Git LFS, **public**) | **Deleted** after extraction; container discarded |
| Slide text, notes, comments, alt text | Inside the original in `sources/`; not copied elsewhere in the repo | **Never written anywhere** |
| Image and media pixels | Inside the original; as separate files only when approved as template assets | **Deleted** |
| Image styling | Repo (tokens) | Repo (tokens) |
| Chart data | Inside the original | **Deleted**; chart type and series count kept |
| Layout geometry, slot roles, variants | Repo | Repo |
| Relative type hierarchy, spacing | Repo | Repo |
| Font sizes | Repo (tokens) | Repo, **as suggestions** |
| Colours | Repo (tokens) | Repo, **as suggestions** |
| Font families | Repo (tokens) | Repo, **as suggestions** |
| Content profiles | Repo (`fit/examples.json`) | Repo, bucketed |
| Logos/images in masters | Template asset only once approved (then public) | **Deleted** |
| Author, company, file properties, speaker notes, comments | **Stripped by default** from the committed copy (can be kept per deck with an explicit choice) | **Deleted** |

### 9.2 Retained decks in this repo (for now)
- Retained decks are committed to `sources/<slug>/` and tracked with **Git LFS** (`.gitattributes`: `sources/** filter=lfs`). Check the account's LFS storage and bandwidth allowance; ~20 templates × 1–5 decks is well within normal use, but large image-heavy decks add up.
- **They are public.** Before committing, the skill shows the list of retained decks and asks the user to confirm each is fine to publish. By default `pptt` **strips** document properties (core, app and custom: author, company, last modified by, etc.), speaker notes and comments from the committed copy, and flags hidden slides for the user to keep or remove. Keeping any of these needs an explicit per-deck choice (`--keep-notes`, `--keep-properties`), recorded in `sources.json`. The SHA-256 registered for the deck is of the stripped copy.
- Text extracted from retained decks for the content-fit model is stored only as profiles (counts, lengths), not as text; the text stays inside the original file.
- `pptt check` uses `sources/` for visual-fidelity diffs. CI does not need to fetch LFS objects (`lfs: false` on checkout) except in an optional scheduled job.
- **Moving to a private store later:** set `sources.path` in `pptt.toml` to a checkout of a private repo or a shared drive and run `pptt sources move`. Removing the decks from this public repo's *history* additionally needs `git filter-repo` (or BFG), a force-push, and pruning LFS objects through GitHub support; copies already downloaded by others can't be recalled. `pptt` documents the steps but does not rewrite history itself.

### 9.3 Suggestions (colours, font families, font sizes)
- Values observed in reference-only decks are compared with the template's tokens.
  - Matches an existing token (or the range of a type-scale step) → recorded as extra evidence.
  - New → a **suggestion** in `templates/<slug>/suggestions.json`: value, where it was used (role: background, accent, title text, body level 1…), how often, which reference deck (`reference deck #n`).
- `/template-suggestions` walks through them; the options are **add as token**, **add to an alternate palette / type scale**, **map to existing token**, **update the existing step** (sizes: e.g. widen title from 40–44 pt to 40–54 pt), or **dismiss**.
- Decisions are part of the PR, so a reviewer approves them by merging. Dismissed suggestions are remembered and not raised again.
- Until accepted, layouts learned from reference decks render with the template's existing tokens (closest by role).

### 9.4 Enforcement
- `inbox/` is git-ignored. The pre-commit hook and CI refuse anything under `inbox/`, and Office files anywhere except `sources/`. Every file in `sources/` must be LFS-tracked and listed as `retained` in a `sources.json` with a matching SHA-256; any file whose hash matches a reference-only HMAC entry is rejected.
- Reference features pass through an **allow-list serializer** in `pptt`; the files they land in are validated against JSON Schemas with `additionalProperties: false`, locally and in CI.
- Reference decks are processed only in cloud sessions (3.3). `pptt` reads them into memory, never writes extracted content to disk, and deletes the inbox file after a successful merge. It then writes a **purge record** to `templates/<slug>/sources.json` (source id, date, HMAC, list of fields kept).
- On failure, the deck is deleted anyway and marked `failed_purged`.
- Every LLM request for a reference deck is built from allow-listed fields only, whatever the provider; the Claude Code hook and permission rules also keep Claude from opening the files (3.4).
- Limits, stated honestly: the cloud-only rule is what makes deletion reliable; if it is ever switched off, a deleted file on a personal computer may survive in disk backups or sync folders. And anything pushed to this public repo should be treated as published, which is why the commit-time guards matter.
- Changing a source from retained to reference-only (`/template-retention`) removes it from `sources/` and strips its content-bearing features from the current tree. It remains in git history until history is rewritten (9.2).

---

## 10. Template building and supplementing

- **Layout/variant merge:** new clusters are matched to existing layouts by role set and purpose, then to variants by geometry similarity. Close matches add evidence; others are proposed as new variants or layouts.
- **Token merge (retained decks):** close matches absorbed; real differences raised as conflicts for the user in Claude Code, and listed in the PR.
- **Model retrain:** `pptt fit train` runs as part of the merge; `pptt diff` summarises the effect ("*comparison / 4 columns* added; *timeline* now accepts 3–8 steps, was 4–6").
- **Provenance:** every variant records contributing sources by id (`reference deck #n` for reference-only).
- **Versioning:** each merge to `main` that changes a template is a new version, tagged `<slug>/v<n>`. The site keeps every version's pages and downloads.
- **Removing a source:** a PR that re-runs the merge without it, producing the next version.

---

## 11. Template IR (sketch)

```json
{
  "id": "tmpl_123", "version": 3,
  "canvas": { "aspect": "16:9", "baseWidthPx": 1920, "baseHeightPx": 1080 },
  "tokens": {
    "color": { "primary": "#0B3D91", "accent1": "#F2A900", "text": "#1A1A1A", "bg": "#FFFFFF" },
    "font":  { "heading": { "family": "Montserrat", "fallback": ["Arial", "sans-serif"] },
               "body":    { "family": "Open Sans",  "fallback": ["Arial", "sans-serif"] } },
    "type":  { "title": { "pt": 44, "minPt": 36, "lineHeight": 1.0, "weight": 700 },
               "body":  { "pt": 18, "minPt": 14, "lineHeight": 1.2,
                          "levels": [{ "pt": 18, "indent": 0.0 }, { "pt": 16, "indent": 0.02 }] },
               "caption": { "pt": 12 } },
    "imageStyle": {
      "rounded-shadow": { "mask": { "preset": "roundRect", "radius": 0.04 },
                          "border": { "width": 2, "color": "token:color.bg" },
                          "shadow": { "blur": 12, "dist": 4, "angle": 90, "color": "#000", "alpha": 0.25 } },
      "duotone-primary": { "recolor": { "kind": "duotone", "dark": "token:color.primary", "light": "#FFFFFF" } }
    },
    "space": [8, 16, 24, 48, 96]
  },
  "suggestions": [
    { "id": "sug_9", "kind": "color", "value": "#2E8B57", "roles": ["accent"], "count": 23,
      "source": "reference deck #4", "status": "pending" },
    { "id": "sug_10", "kind": "fontSize", "step": "title", "valuePt": 54, "current": [40, 44],
      "count": 9, "source": "reference deck #4", "status": "pending" }
  ],
  "layouts": [{
    "id": "comparison", "purpose": "comparison",
    "variants": [{
      "id": "comparison-2col",
      "envelope": { "items": [2, 2], "wordsPerItem": [10, 80], "images": [0, 2] },
      "evidence": 14,
      "elements": [
        { "kind": "shape", "geom": "rect", "box": [0, 0, 1, 0.12], "fill": "token:color.primary" },
        { "kind": "slot", "id": "title", "role": "title", "box": [0.05, 0.02, 0.9, 0.08],
          "text": { "font": "token:font.heading", "type": "token:type.title", "color": "#FFFFFF",
                    "align": "left", "anchor": "middle", "autofit": "shrink" },
          "constraints": { "maxLines": 1, "chars": { "p10": 18, "p90": 52 } } },
        { "kind": "slot", "id": "left",  "role": "body", "box": [0.05, 0.18, 0.43, 0.72],
          "text": { "type": "token:type.body" }, "list": { "maxDepth": 2, "items": { "p90": 6 } } },
        { "kind": "slot", "id": "right-img", "role": "image", "box": [0.52, 0.18, 0.43, 0.72],
          "image": { "style": "token:imageStyle.rounded-shadow", "fit": "cover", "aspect": [1.2, 1.6] } }
      ]
    }]
  }],
  "fitModel": { "perTemplate": null, "shared": "fit/shared/model.json",
               "features": ["itemsPerCapacity", "wordsPerSlotCapacity", "imagesPerImageSlot", "maxDepth"] }
}
```

Shown here as one document; in the repo it is split across files (section 13) so git diffs stay readable. Boxes are `[x, y, w, h]` as fractions of the canvas. Values can refer to tokens (`token:…`). JSON Schema in `schema/template-ir.schema.json`.

---


## 12. Exporters

Exporters live in `pptt.render` and are used by `/template-fill`, `pptt check` and the site build, so previews, checks and downloads are identical. All take `(IR, variant?, content?)`; with no content they produce the empty template.

### 12.1 Static HTML (first)
- Output per template: `index.html` (gallery), one HTML file per variant (and per filled slide), `tokens.css`, `slides.css`, `fonts/`, `assets/`.
- No JavaScript needed to display; an optional tiny script adds keyboard navigation for filled decks.
- Tokens as CSS custom properties (`--color-primary`, `--type-title-size`, …).
- Slide as a fixed-aspect container (`aspect-ratio: 16/9; container-type: inline-size`); elements absolutely positioned in `%`, sizes in `cqw` so the slide scales cleanly. Detected regular grids may use CSS grid.
- Image styles as reusable classes (`.img-rounded-shadow`), with an inline SVG filter reference for duotone/recolour.
- Print stylesheet: one slide per page, for PDF from a browser.
- Slots marked with `data-slot` / `data-role` so other tools can fill them.
- Text fitting with real font metrics (`fontTools` + `uharfbuzz`), so autofit matches the template's minimum sizes.

### 12.2 SVG (second)
- One `.svg` per variant and per filled slide; `viewBox` in base px.
- Slots as `<g data-slot="…">`; text laid out by the same wrapper as `<text>`/`<tspan>`.
- Image styles as shared `<clipPath>`, `<mask>`, `<filter>` definitions in `<defs>`.
- Font options: reference web fonts, embed subsetted fonts (licence permitting), or convert text to paths.

### 12.3 Design tokens
- `tokens.json` (W3C Design Tokens format) and `tokens.css`.

### 12.4 Fonts
- Brand fonts are **not** committed (publishing them usually breaks their licence). Each user installs them locally, or keeps them in a git-ignored `fonts/` folder, for checks and `/template-fill` output.
- The site and downloads bundle only fonts licensed for web distribution; otherwise metric-compatible fallbacks, with a note in the download.

---

## 13. Repository layout and file formats

```
ppt-templater/                       (public)
├─ PLAN.md
├─ pptt.toml                         config: retention, sources path, [llm] provider/model/base_url/api_key_env, cloud-only rule
├─ .claude/
│  ├─ settings.json                  deny rules, hook registration
│  ├─ hooks/guard_reference.py       blocks Claude reading reference decks
│  └─ skills/
│     ├─ template-new/SKILL.md
│     ├─ template-add/SKILL.md
│     ├─ template-suggestions/SKILL.md
│     ├─ template-curate/SKILL.md
│     ├─ template-check/SKILL.md
│     ├─ template-fill/SKILL.md
│     └─ template-retention/SKILL.md
├─ .githooks/pre-commit              installed by `pptt init`
├─ .github/workflows/
│  ├─ validate.yml                   PR checks
│  └─ pages.yml                      build + deploy site on main
├─ tool/                             the pptt package
│  ├─ pptt/ingest/                   validation, conversion
│  ├─ pptt/analysis/                 inheritance, typography, image styles, geometry, clustering
│  ├─ pptt/retention/                allow-list serializer, purge, suggestions
│  ├─ pptt/fit/                      profiles, envelopes, ranking, fit scoring
│  ├─ pptt/llm/                      providers (host, anthropic, openai_compatible, none) + task definitions
│  ├─ pptt/templates/                merge, diff, versioning
│  ├─ pptt/render/                   html, svg, tokens; layout + text fitting
│  ├─ pptt/site/                     static site generator
│  └─ tests/
├─ schema/                           JSON Schemas: template IR, sources, suggestions, fit examples
├─ site/                             site page templates, CSS, small JS
├─ templates/
│  └─ <slug>/
│     ├─ template.json               meta + tokens
│     ├─ layouts/<layout>/<variant>.json
│     ├─ assets/                     approved images/logos (public)
│     ├─ suggestions.json
│     ├─ sources.json                provenance, retention, purge records (no content)
│     ├─ fit/examples.json, overrides.json, model.json
│     ├─ previews/                   PNG snapshots of empty variants (for regression)
│     └─ CHANGELOG.md
├─ fit/shared/model.json             shared ranking model
├─ sources/<slug>/                   retained decks (Git LFS, public)
├─ .gitattributes                    LFS tracking for sources/
├─ fonts/                            git-ignored, local brand fonts
├─ tests/corpus/                     synthetic decks generated by script (safe to publish)
├─ inbox/                            git-ignored
└─ out/                              git-ignored (filled slides)
```

All JSON is written with sorted keys and stable IDs so diffs in PRs are small and readable.

---

## 14. Checks (`pptt check` and CI)

| Check | Local (`/template-check`) | CI (`validate.yml`) |
|---|---|---|
| JSON Schema validation (IR, sources, suggestions, fit) | ✓ | ✓ |
| Privacy guards: no Office files, nothing from `inbox/`, allow-list schemas, no fields outside the allow-list in reference features | ✓ | ✓ |
| Render every variant to HTML and SVG without errors | ✓ | ✓ |
| Visual regression vs committed `previews/` (template changes are intentional, so the PR shows before/after) | ✓ | ✓, previews uploaded as an artifact |
| Visual fidelity vs original slides (LibreOffice render of the source, SSIM + box IoU) | ✓ retained decks (`sources/`) | optional scheduled job (fetches LFS) |
| Sources integrity: every file in `sources/` is LFS-tracked, registered as retained, hash matches | ✓ | ✓ |
| LLM config valid; no secrets in `pptt.toml` | ✓ (`pptt llm test` on demand) | ✓ (static check only) |
| LLM visual review of screenshots vs originals (vision-capable provider) | ✓ | — |
| HTML vs SVG consistency (< 2% pixel difference) | ✓ | ✓ |
| Fit model evaluation (held-out accuracy, no overflow rate) | ✓ | ✓ |
| Unit and golden-IR tests on the synthetic corpus | ✓ | ✓ |

---

## 15. Milestones

| # | Milestone | Scope | Done when |
|---|---|---|---|
| **M0** ✅ | Scaffold | `pptt` package skeleton, IR schemas, `pptt.toml`, `pptt init` + pre-commit hook, `.claude` settings and guard hook, skill stubs, synthetic corpus generator, `validate.yml`, cloud environment setup script, Git LFS for `sources/`, **LLM provider layer** (`host`, `anthropic`, `openai_compatible`, `none`) with `pptt llm show/test`. | `pptt doctor` passes locally and in a cloud session; CI green; guard hook blocks a test read of `inbox/reference/`; `pptt llm test` passes against at least `host` and one OpenAI-compatible endpoint. |
| **M1** ✅ | Single-deck extraction | Inheritance, geometry, placeholder layouts, **typography**, **image styling**, tokens. | IR validates for the corpus; font sizes match PowerPoint's effective sizes on a hand-checked sample. |
| **M2** ✅ | HTML exporter + checks | HTML export, text fitting, image styles, fonts; `pptt check` with visual diff; `/template-check`. | SSIM ≥ 0.90 vs LibreOffice render on empty layouts; image-style test deck matches. |
| **M3** ✅ | Pages site v1 | `pptt site build`, home/template/variant pages, downloads, `pages.yml`. | Merging a template to `main` publishes it on Pages within minutes. |
| **M4** ✅ | Batch, clustering, `/template-new` end to end | Multi-deck extraction, layout/variant clustering, Claude labelling and naming, branch + PR creation. | 5 decks from one brand → one template PR with no duplicate variants (manual review). |
| **M5** ✅ | Retention and suggestions | Reference-only path with cloud-only enforcement, allow-list, purge records, `sources/` integrity checks and publish confirmation, suggestions + `/template-suggestions`, `/template-retention`. | Canary leak test passes (section 16); colours, fonts and sizes from reference decks appear only in `suggestions.json`. |
| **M6** ✅ | Content-fit learning | Profiles, envelopes, shared + per-template ranking, fit scoring, `/template-fill`, overrides. | ≥ 80% variant match on held-out slides, including single-deck templates; no overflow in ≥ 95%. |
| **M7** | Supplementing + versions | `/template-add`, `pptt diff` in PRs, tags, versioned site paths. | Adding a deck yields a readable PR diff; earlier versions remain on the site unchanged. |
| **M8** | SVG exporter | SVG export sharing the layout engine; SVG on site and in downloads. | Same SSIM bar as HTML; HTML vs SVG < 2% difference. |
| **M9** | Site playground (stretch) | JS port of envelope matching + fit scoring. | Playground choice matches `pptt fit` on the test set. |

---

## 16. Testing strategy

- **Visual regression:** Playwright screenshots of HTML/SVG vs LibreOffice renders (locally) and vs committed previews (CI).
- **Typography tests:** synthetic deck covering every inheritance path and autofit mode.
- **Image-style tests:** synthetic deck with one image per effect in section 7.
- **Golden IR snapshots** for the synthetic corpus.
- **Privacy leak tests:** reference-only test decks contain unique canary strings in text, notes, alt text, chart data, document properties, EXIF and master images. After `pptt extract`, assert the canaries appear nowhere in the repo working tree, git index, `out/`, temp directories or `pptt`'s printed output; assert their colours, fonts and sizes appear only in `suggestions.json`; assert the inbox file is gone.
- **Guard tests:** the Claude Code hook blocks Read/Grep/Bash access to `inbox/reference/`; the pre-commit hook and CI reject `inbox/` paths, Office files outside `sources/`, unregistered or non-LFS files in `sources/`; `pptt extract` refuses reference decks when `CLAUDE_CODE_REMOTE` is not set.
- **LLM provider tests:** each provider against a recorded/mock endpoint; schema validation and fallback to `none`; canary test that no reference-deck content appears in any request payload for any provider; secrets never written to `pptt.toml` or logs.
- **Fit tests:** held-out evaluation per template; determinism (same input → same variant).
- **Site tests:** build the site from fixture templates; link check; no files outside `templates/` and `site/` in `_site/`.

---

## 17. Risks, decisions and open questions

**Risks**
- *Text rendering differences* between PowerPoint and browsers. Mitigation: own wrapping with real metrics; overflow warnings.
- *Public site and repo:* anything merged is public. Mitigation: sample content only on the site, commit guards, assets published only on approval.
- *Retained decks are public* while they live in this repo. Mitigation: per-deck publish confirmation, notes/comments/properties stripped by default, hidden slides flagged, easy move to a private store later (history rewrite needed).
- *Font licensing:* brand fonts can't usually be published. Mitigation: fallbacks on the site, fonts installed locally.
- *Weaker models* (if the LLM is switched) may label less well or fail JSON output. Mitigation: schema validation, retries, fallback to rules + user prompts, model recorded per template.
- *Hook coverage:* Bash command matching can't catch every possible way of reading a file. Mitigation: `pptt`'s allow-list is the primary protection; the hook is a second line.
- *Small templates:* little per-template data. Mitigation: envelopes from one example, shared model, overrides.
- *Exotic image effects* have no exact CSS/SVG equivalent. Mitigation: closest approximation plus an explicit report.

**Decisions recorded**
- Two components in one repo: `pptt` run from Claude Code, and a GitHub Pages site built by Actions.
- The site and repo are public.
- Retained decks live in this repo for now (`sources/`, Git LFS), and are therefore public.
- The LLM is configurable; default is Claude in Claude Code. The LLM may read retained-deck content; it only ever sees content-free summaries of reference-only decks, whatever the provider.
- Reference-only decks are processed only in Claude Code cloud sessions.
- Git is the shared state: PRs for review, merges to publish, tags for versions.
- Reference-only colours, font families and font sizes are suggestions.
- Scale: ~5 users, ~20 templates, 1–5 decks per template. Input: PowerPoint only.

- Retained decks have document properties, speaker notes and comments stripped by default before commit.

**Open questions**
- None.
