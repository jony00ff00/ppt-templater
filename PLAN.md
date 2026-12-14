# ppt-templater — Implementation Plan

A self-hosted team tool that ingests PowerPoint files, learns reusable **templates** from them, and emits those templates as **static HTML/CSS** and **SVG** that can be filled with new content.

Requirements that shape the design:

1. **Flexible ingestion.** Decks can be uploaded one at a time, as a batch, or added to an existing template later to broaden what it covers.
2. **Per-file retention.** Each uploaded file is either **retained** (stored and reusable as a source) or **reference-only** (used to learn structure and use cases, then its content and original file are destroyed).
3. **Content-fit learning.** The tool learns from the *variation* across a template's slides which layout variant suits which shape of content, and uses that to place new content.
4. **Reference-only = structure only.** Reference decks contribute layout structure. Their colours, font families and font sizes are *noted* and offered to the team as suggestions; nothing is added to the template's look without approval.
5. **Typography and image styling are first-class.** Font sizes (and the full type hierarchy) and styling applied to images are captured and reproduced.
6. **Small team, fully self-hosted,** including the LLM. About 5 users, 20 templates, 1–5 decks per template. No login: everyone who can reach the hosted site can use it. No data leaves the deployment.
7. **Output priority:** static HTML first, SVG second. No React.
8. **Input:** PowerPoint only (`.pptx`, `.potx`, legacy `.ppt`). Google Slides and Keynote are out of scope.

---

## 1. Core concepts

| Concept | Meaning |
|---|---|
| **Template** | A versioned design system: theme tokens + layouts and their variants + a content-fit model. The thing users export. |
| **Source deck** | An uploaded `.pptx`/`.ppt`/`.potx` attached to a template. Has a retention mode. |
| **Retention mode** | `retained`: original file and extracted content kept. `reference_only`: only content-free structural features kept; original and content purged after analysis. |
| **Theme tokens** | Colours, fonts, type scale, spacing, line/fill/effect styles, image styles. |
| **Layout** | A slide archetype with a purpose, e.g. *comparison*. |
| **Variant** | One concrete arrangement of a layout, e.g. *comparison / 2 columns*, *comparison / 3 columns*, *comparison / table*. Variation between variants is what the content-fit model learns from. |
| **Slot** | A fillable region with a role (`title`, `body`, `image`, `chart`, `quote`, `footer`, …), styling and constraints (font size, max lines, typical length, image aspect ratio). |
| **Content profile** | A content-free description of a piece of content: item counts, text lengths, list depth, number and aspect ratio of images, presence of numbers or charts. |
| **Suggestion** | Something noted from a reference-only deck (a colour, font family or font size) awaiting a team decision. |
| **Template IR** | The renderer-neutral JSON representation of all the above. Every exporter reads only this. |

---

## 2. Architecture (self-hosted)

Sized for ~5 users and roughly 20–100 decks in total, so the deployment is deliberately small: one host, a handful of containers, no message broker or object store.

```
            ┌────────────┐    ┌──────────────────┐    ┌──────────────────────┐
 upload ──► │ Web app +  │──► │ Postgres         │◄──►│ Worker               │
 (1..n)     │ API        │    │ IR, versions,    │    │ parse → extract →    │
            └─────┬──────┘    │ features, jobs,  │    │ cluster → learn →    │
                  │           │ activity log     │    │ merge → purge        │
                  ▼           └──────────────────┘    └──┬───────────┬───────┘
          ┌────────────────┐                             │           │
          │ Disk volume    │◄── originals (retained) ────┘           ▼
          │ retained/      │                          ┌───────────────────────┐
          │ assets/        │                          │ Local LLM (vLLM, GPU),│
          │ exports/       │                          │ no egress             │
          └────────────────┘                          └───────────────────────┘
          quarantine/ = tmpfs (RAM), never on disk
```

**Stack**
- **Backend:** Python 3.12, FastAPI. `python-pptx` + `lxml` for OOXML.
- **Jobs:** a Postgres-backed job queue (e.g. `procrastinate`, or a `jobs` table polled with `SELECT … FOR UPDATE SKIP LOCKED`). One or two worker processes are plenty at this scale; no Redis.
- **Storage:** Postgres (JSONB for IR) plus a mounted disk volume for retained files, assets and exports. Reference-only files live only on a **tmpfs** mount, so they never touch persistent disk.
- **LLM:** a capable open-weight instruction model served by **vLLM** on the host's GPU, behind an internal OpenAI-compatible endpoint. No need to compromise on model size; the model is configuration and can be swapped. Used for: labelling slide purpose, turning raw text into structured content, and naming layouts. Never used as the source of geometry or style.
- **Legacy `.ppt` and reference rendering:** headless LibreOffice in a sandboxed container (no network).
- **Frontend:** server-rendered UI (FastAPI + Jinja + htmx). Previews use the same HTML exporter.
- **Exporters:** a Python package (`pptt.render`) so exports run in the worker and the CLI with no Node dependency. Text measurement uses real font metrics (`fontTools` + `uharfbuzz`).
- **Deployment:** a single `docker compose` file (app, worker, Postgres, LibreOffice, vLLM). Workers and the LLM container have no outbound network. Nightly backup of Postgres and the data volume.

---

## 3. Team access

- **No login.** The site is reachable by the whole team where it's hosted, and everyone can do everything (upload, curate, approve, export, delete).
- **It must stay on the internal network** (or behind the team's VPN). Because there is no login, the compose file binds to an internal interface only and the README warns against exposing it publicly. If that ever changes, a reverse proxy with basic auth can be added in front without code changes.
- **Name tag for attribution:** on first visit the UI asks for a display name and keeps it in a cookie. It is used only to attribute actions in the activity log ("Sam approved v3"). It is not an access control.
- **Review flow:** supplement uploads and suggestions produce a *proposed version*; anyone can approve or reject it, with a comment. This keeps a deliberate step before a template's look changes, which matters for suggestions.
- **Activity log:** uploads, retention changes, purges, suggestion decisions, publishes, exports, with the name tag and time.
- **Settings page:** default retention mode for new uploads (e.g. reference-only by default) and maximum retention period for retained files.
- **Destructive actions** (delete template, delete retained source) ask for confirmation and are logged.

---

## 4. Ingestion

### 4.1 Upload modes

| Mode | API | Behaviour |
|---|---|---|
| Single | `POST /templates` with 1 file | Creates a template from one deck. |
| Batch | `POST /templates` with n files | One template; decks analysed in parallel, merged in one step. |
| Supplement | `POST /templates/{id}/sources` | Adds decks to an existing template and produces a **proposed new version**. |

Each file carries its own options:

```json
{
  "files": [
    { "name": "q3-board.pptx",  "retention": "retained" },
    { "name": "client-x.pptx",  "retention": "reference_only" }
  ],
  "merge_strategy": "propose"
}
```

### 4.2 Upload UX
- Drag-and-drop for many files; each row has a **Retain / Reference only** toggle (default from settings), progress and a preview.
- Reference-only rows show: *"Content will be deleted after analysis. Only layout structure is kept. Colours, fonts and font sizes will be shown to you as suggestions."*
- Retained decks show slide thumbnails; reference-only decks show **wireframes** (boxes only).
- Supplement uploads open a review screen: new layouts and variants, variants that gained evidence, changes to the content-fit model, and suggestions.

### 4.3 Validation and safety
- Check magic bytes and zip structure; strip macros; cap size, slide count and decompressed size.
- Parsing runs sandboxed with no network.
- Duplicate detection by SHA-256 for retained files, salted HMAC for reference-only files.

---

## 5. Analysis pipeline

Runs per deck, then once per template for the merge.

1. **Normalise.** `.ppt` → `.pptx`; resolve relationships; read slide size.
2. **Resolve inheritance.** Compute effective properties for each shape and each text run through slide → layout → master → theme, including `clrMap` remapping, placeholder inheritance and the master's text-style levels (`titleStyle`, `bodyStyle`, `otherStyle`, `lvl1pPr`…`lvl9pPr`).
3. **Extract typography** (section 6).
4. **Extract image styling** (section 7).
5. **Extract other tokens.** Theme colour scheme, fonts, format scheme; observed colours clustered in Lab space; spacings snapped onto a scale.
6. **Extract geometry.** EMU → normalised units (0–1 of slide) and base px. Keep rotation, flips, z-order, groups (flattened with transforms), connectors.
7. **Fingerprint and cluster.** Each slide gets a structural signature (slot roles + normalised boxes). Clustering is two-level: **layouts** (same purpose and role set) and **variants** within a layout (different counts or arrangements of the same roles).
8. **Label purpose.** Rules first (placeholder types, counts, geometry), then the local LLM for the rest, given a **content-free description** for every deck. For retained decks the text can be added to improve labels.
9. **Build content profiles and slot statistics** (section 8).
10. **Merge into the template** (section 10).
11. **Purge** reference-only decks (section 9).

Out of scope for v1 fidelity (rasterised fallback for retained decks, an opaque placeholder slot otherwise): SmartArt internals, OLE objects, 3D, animations (metadata only), video/audio.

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

**Training data.** Every slide in every source deck is one example: *(content profile → variant used, plus how well it fit)*. Profiles come from:
- Retained decks: the actual text and images.
- Reference-only decks: the **profile only**, computed in memory before purge (counts, length buckets, image aspect ratios, list depth). No text is kept.

**What is learned per template:**
1. **Variant envelopes:** for each variant, the observed range of each profile feature (e.g. *comparison / 3 columns*: 3 items, 15–60 words each, optional icon). Built from slot statistics plus typography (font size bounds how much text fits).
2. **A ranking model:** a small, explainable model (gradient-boosted trees or logistic regression) on profile features → variant. Cheap to retrain on every new version, runs on CPU. See *Learning with small templates* below.
3. **Fit scoring at render time:** after ranking, each candidate variant is actually laid out with measured fonts; overflow, excess shrink (below the variant's minimum font size) or empty slots reduce the score. The best real fit wins.

**Learning with small templates.** With 1–5 decks per template, a template may have only 10–150 slides, and some variants only one or two examples. So:
- **Envelopes plus fit scoring are the primary mechanism** and work from a single example (an envelope starts as the example's own profile with a tolerance, then widens as evidence arrives).
- The per-template ranking model is only trained once a template has enough examples (threshold set by evaluation, e.g. ≥ 30 slides and ≥ 3 per variant).
- A **shared ranking model across all templates** learns general preferences from *relative* features ("items ÷ variant capacity", "words ÷ slot capacity at the slot's font size", "images ÷ image slots"). These features mean the same thing in every template, so the ~20 templates together give enough data. Per-template models, where they exist, are blended with it.

**Where the LLM helps:**
- Turning unstructured input (a paragraph, a document section) into structured content (`title`, `points[]`, `figures[]`) whose profile the model can rank.
- Suggesting a purpose label when rules can't decide.
- It does not choose variants on its own; the ranking model and fit score do, so the choice is reproducible and explainable ("chose *3 columns*: 3 items, each 20–40 words, matches 11 examples").

**Feedback loop:** when a team member overrides the chosen variant in the preview, that override is stored as an extra example for the next retrain.

More decks → wider, better-calibrated envelopes and more variants, which is the point of supplementing a template.

---

## 9. Retention model

### 9.1 What is kept vs destroyed

| Data | `retained` | `reference_only` |
|---|---|---|
| Original file | Kept | **Deleted** after analysis |
| Slide text, notes, comments, alt text | Kept | **Never persisted** |
| Image and media pixels | Kept (dedup'd assets) | **Deleted** |
| Image styling (crop, mask, border, shadow, effects) | Kept | Kept |
| Chart data | Kept | **Deleted**; chart type and series count kept |
| Layout geometry, slot roles, variants | Kept | Kept |
| Relative type hierarchy, spacing | Kept | Kept |
| Font sizes | Become tokens | **Noted as suggestions** |
| Content profiles and slot statistics | Kept | Kept (bucketed, no text) |
| Theme colours | Become tokens | **Noted as suggestions** |
| Font families | Become tokens | **Noted as suggestions** |
| Logos/images in masters | Kept as template assets | **Deleted** |
| Thumbnails | Rendered | Wireframes only |
| Author, company, file properties | Kept | **Deleted** |

### 9.2 Enforcement
- Reference-only files are written only to `quarantine/` on **tmpfs** (RAM), never to persistent disk. A sweep job deletes anything older than 1 hour there as a backstop, and a restart clears it entirely.
- Workers process them there; the feature output goes through an **allow-list serializer** — only whitelisted, content-free fields can be written. A test fails if a field outside the list appears.
- The local LLM receives only content-free descriptions for these decks, and the LLM server runs with request logging disabled.
- After the merge commits: delete the quarantined object and temp files, write a **purge record** (source id, timestamp, HMAC, list of fields kept). Visible per source in the UI and in the activity log.
- On repeated failure: purge anyway, mark `failed_purged`.
- `retained → reference_only` is allowed (runs the purge on the stored file and strips content features). The reverse needs a new upload.

### 9.3 Colour and font suggestions
- Colours, font families and font sizes observed in reference-only decks are compared with the template's tokens.
  - Matches an existing token → recorded as extra evidence, no action needed.
  - New → a **suggestion** with: swatch, font sample or size comparison, where it was used (role: background, accent, title text, body level 1…), how often, and which reference deck it came from.
- The team sees suggestions in the version review and chooses: **add as token**, **add to an alternate palette** (colours) or **alternate type scale** (sizes), **map to existing token** (so layouts that used it point to that token), or **dismiss**. A size suggestion can also **update the existing step**, e.g. widen title from 40–44 pt to 40–54 pt.
- Until approved, structure learned from reference decks renders with the template's existing tokens (using the closest token by role).
- Decisions are recorded in the activity log, and dismissed suggestions are remembered so the same colour isn't raised again.

---

## 10. Template building and supplementing

- **Layout/variant merge:** new clusters are matched to existing layouts by role set and purpose, then to variants by geometry similarity. Close matches add evidence; others are proposed as new variants or layouts.
- **Token merge (retained decks):** close matches absorbed; real differences raised as conflicts.
- **Model retrain:** the content-fit model is retrained for the proposed version; the review screen shows what changed ("*comparison / 4 columns* added; *timeline* now accepts 3–8 steps, was 4–6").
- **Provenance:** every variant records contributing sources.
- **Versioning:** immutable versions; exports pin a version; removing a source creates a new version.
- **Manual curation:** rename, merge/split clusters, edit slot roles, constraints and type sizes, exclude slides, hide variants from export.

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
  "fitModel": { "perTemplate": null, "shared": "models/shared/2026-12-14.bin",
               "features": ["itemsPerCapacity", "wordsPerSlotCapacity", "imagesPerImageSlot", "maxDepth"] }
}
```

Boxes are `[x, y, w, h]` as fractions of the canvas. Values can refer to tokens (`token:…`). JSON Schema in `schema/template-ir.schema.json`.

---

## 12. Exporters

All exporters take `(IR, layout/variant?, content?)`. With no content they produce the empty template; with content they produce filled slides (variant picked by the content-fit model unless pinned).

### 12.1 Static HTML (first)
- Output: a self-contained folder or zip — `index.html` (gallery of layouts), one HTML file per layout variant and per filled slide, `tokens.css`, `slides.css`, `fonts/`, `assets/`.
- No JavaScript required to display. An optional tiny script adds keyboard navigation for decks.
- Tokens as CSS custom properties (`--color-primary`, `--type-title-size`, …).
- Slide as a fixed-aspect container (`aspect-ratio: 16/9; container-type: inline-size`); elements absolutely positioned in `%`, sizes in `cqw` so the whole slide scales cleanly. Regular grids detected in analysis may use CSS grid instead.
- Image styles as reusable classes (`.img-rounded-shadow`), using CSS where it's exact and an inline SVG filter reference for duotone/recolour.
- Print stylesheet: one slide per page, for PDF export from a browser.
- Slots marked with `data-slot` / `data-role` so the HTML can be filled by other tools or a CMS.

### 12.2 SVG (second)
- One `.svg` per layout variant and per filled slide; `viewBox` in base px.
- Slots as `<g data-slot="…">`; text laid out by our wrapper as `<text>`/`<tspan>`.
- Image styles as `<clipPath>`, `<mask>`, `<filter>` definitions shared in `<defs>`.
- Font options: reference web fonts, embed subsetted `@font-face`, or convert text to paths for a fully portable file.
- Shares the layout and text-fitting engine with the HTML exporter, so both outputs match.

### 12.3 Design tokens
- `tokens.json` (W3C Design Tokens format) and `tokens.css`, so the brand can be reused elsewhere.

### 12.4 Fonts
- Retained decks: map to fonts uploaded to the shared font library (teams upload their licensed brand fonts once).
- Otherwise metric-compatible fallbacks (Calibri → Carlito, Cambria → Caladea, Arial → Liberation Sans) with a warning in the export report.

---

## 13. Data model (Postgres)

```
settings(key, value JSONB)
templates(id, name, created_by_name, created_at)
template_versions(id, template_id, version, status[proposed|published|rejected],
                  ir JSONB, fit_model_uri, parent_version_id, created_by_name, approved_by_name, created_at)
sources(id, template_id, filename, retention, status, file_hash, storage_path NULL,
        slide_count, added_in_version, uploaded_by_name, purged_at NULL)
source_features(id, source_id, payload JSONB)          -- allow-listed for reference_only
slides(id, source_id, index, variant_id, signature JSONB, profile JSONB, text JSONB NULL)
fit_examples(id, template_id, profile JSONB, variant_id, origin[source|override], created_by_name)
suggestions(id, template_id, kind[color|fontFamily|fontSize], value JSONB, roles, count,
            source_id, status, decided_by_name, decided_at)
fonts(id, family, files JSONB)
purge_log(id, source_id, purged_at, fields_kept JSONB)
activity_log(id, actor_name, action, target, at, details JSONB)
jobs(id, kind, status, progress, error, created_at)
```

---

## 14. API surface (v1)

```
POST   /templates                              create from 1..n files (per-file retention)
GET    /templates/{id}
POST   /templates/{id}/sources                 supplement → proposed version
GET    /templates/{id}/sources
PATCH  /sources/{id}                           retention change (retained → reference_only)
DELETE /sources/{id}                           → new version
GET    /templates/{id}/versions/{v}            IR
POST   /templates/{id}/versions/{v}/approve    publish a proposed version
POST   /templates/{id}/versions/{v}/reject
GET    /templates/{id}/suggestions
POST   /suggestions/{id}/decision              { action: add|alternate|map, token? } | dismiss
PATCH  /templates/{id}/versions/{v}/layouts/{layoutId}   curation
POST   /templates/{id}/versions/{v}/fit        { content } → ranked variants with reasons
POST   /templates/{id}/versions/{v}/export     { target: html|svg|tokens, variants?, content? } → zip
POST   /templates/{id}/versions/{v}/render     { variant?, content } → single HTML/SVG preview
POST   /fit-feedback                           { renderId, chosenVariant }
GET    /jobs/{id}
GET    /activity
GET/PUT /settings
```

CLI wraps the same calls: `pptt create a.pptx b.pptx --reference-only b.pptx`, `pptt add <template> c.pptx`, `pptt export <template> --target html`.

---

## 15. Milestones

| # | Milestone | Scope | Done when |
|---|---|---|---|
| **M0** | Foundations | Repo, IR JSON Schema, docker compose (app, worker, Postgres, LibreOffice, vLLM), test corpus of ~30 varied decks, CI. | `docker compose up` runs everything offline; corpus renders to PNG in CI. |
| **M1** | Single-deck parse → IR | Inheritance resolution, geometry, placeholder layouts, **typography capture**, **image styling capture**, tokens. | IR validates for all corpus decks; font sizes match PowerPoint's effective sizes on a hand-checked sample. |
| **M2** | Static HTML exporter | Layouts, type scale, text fitting with real metrics, image styles, fonts, gallery + print CSS. | SSIM ≥ 0.90 vs LibreOffice render on empty layouts; image-style test deck matches visually. |
| **M3** | Batch + clustering | Multi-file upload, layout/variant clustering, slot statistics, content profiles. | 5 decks from one brand → one template, no duplicate variants (manual review). |
| **M4** | Retention model | Reference-only path on tmpfs, allow-list serializer, purge log, suggestions for colours, fonts and font sizes. | Canary leak test passes; every reference deck has a purge record; their colours, fonts and sizes appear only as suggestions. |
| **M5** | Team UI | Name tag, proposed/published versions, review and suggestion decisions, activity log, settings, font library. | One person uploads, another reviews and approves from their own browser; activity log shows both. |
| **M6** | Content-fit learning | Envelopes, fit scoring, shared + per-template ranking, LLM structuring of raw text, override feedback. | On held-out slides from retained decks, the chosen variant matches the original's (or is rated good by reviewers) in ≥ 80% of cases, including templates built from a single deck; no overflow in ≥ 95%. |
| **M7** | Supplementing | Add sources to existing templates, review diff (variants, model changes, suggestions). | Adding a deck yields a reviewable diff; earlier versions export unchanged. |
| **M8** | SVG exporter | Shared layout engine, `<defs>` for image styles, font embedding/outlining. | Same SSIM bar as HTML; HTML and SVG of the same slide differ by < 2% of pixels. |
| **M9** | Hardening | Sandboxing review, backups and restore drill, basic monitoring. | A 5-deck batch analyses in under 5 minutes on the target host; restore from backup works. |

---

## 16. Testing strategy

- **Visual regression:** Playwright screenshots of HTML/SVG vs LibreOffice renders; SSIM plus per-element box IoU.
- **Typography tests:** a deck covering every inheritance path and autofit mode; assert effective sizes.
- **Image-style tests:** a deck with one image per effect in section 7; per-effect screenshot comparison and an "unsupported" report check.
- **Golden IR snapshots** for the corpus.
- **Privacy leak tests:** canary strings in reference-only decks (text, notes, alt text, chart data, doc properties, EXIF, master images); assert none appear in DB dumps, the data volume, logs, LLM requests or exports; assert reference-deck colours, font families and font sizes appear only in `suggestions`; assert nothing from them is ever written outside tmpfs.
- **Fit-model tests:** held-out evaluation per template; determinism (same input → same variant).
- **Network tests:** worker and LLM containers cannot reach the internet; the app is not bound to a public interface by default.

---

## 17. Risks and decisions

**Risks**
- *Text rendering differences* between PowerPoint and browsers. Mitigation: own wrapping with real metrics; overflow warnings.
- *Font licensing:* the team must upload fonts it is licensed to use on the web; fallbacks otherwise.
- *Small templates* (1–5 decks): little per-template data. Mitigation: envelopes and fit scoring work from one example; a shared model learns across all templates; overrides add examples.
- *No login:* anyone who can reach the site can delete or change templates. Mitigation: internal-only binding, confirmations, activity log, versioning (nothing published is overwritten), nightly backups.
- *Exotic image effects* (artistic filters, 3D bevels) have no exact CSS/SVG equivalent. Mitigation: closest approximation plus an explicit report.

**Decisions recorded**
- LLM: GPU host, capable open-weight model via vLLM; no small-model fallback planned.
- Access: no SSO or accounts; internal hosting; name tag for attribution only.
- Reference-only font sizes: suggestions, like colours and font families.
- Scale: ~5 users, ~20 templates, 1–5 decks per template.
- Input: PowerPoint only.

---

## 18. Repository layout

```
ppt-templater/
├─ schema/                  template-ir.schema.json
├─ backend/
│  ├─ app/api/              FastAPI routes
│  ├─ app/ingest/           validation, conversion, quarantine
│  ├─ app/analysis/         inheritance, typography, image styles, geometry, clustering, labelling
│  ├─ app/fit/              content profiles, envelopes, ranking model, fit scoring
│  ├─ app/retention/        allow-list serializer, purge, suggestions
│  ├─ app/templates/        merge, versioning, review
│  ├─ app/llm/              client for the local LLM endpoint
│  └─ tests/
├─ render/                  pptt.render: html, svg, tokens; layout + text-fitting engine
├─ web/                     team UI
├─ cli/                     pptt CLI
├─ corpus/                  test decks (license-cleared)
└─ infra/                   docker-compose, backup scripts
```
