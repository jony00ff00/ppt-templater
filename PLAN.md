# ppt-templater — Implementation Plan

A self-hosted team tool that ingests PowerPoint files, learns reusable **templates** from them, and emits those templates as **static HTML/CSS** and **SVG** that can be filled with new content.

Requirements that shape the design:

1. **Flexible ingestion.** Decks can be uploaded one at a time, as a batch, or added to an existing template later to broaden what it covers.
2. **Per-file retention.** Each uploaded file is either **retained** (stored and reusable as a source) or **reference-only** (used to learn structure and use cases, then its content and original file are destroyed).
3. **Content-fit learning.** The tool learns from the *variation* across a template's slides which layout variant suits which shape of content, and uses that to place new content.
4. **Reference-only = structure only.** Reference decks contribute structure. Their colours and font families are *noted* and offered to the team as suggestions; nothing is added to the template's look without approval.
5. **Typography and image styling are first-class.** Font sizes (and the full type hierarchy) and styling applied to images are captured and reproduced.
6. **Team use, fully self-hosted,** including the LLM. No data leaves the deployment.
7. **Output priority:** static HTML first, SVG second. No React.

---

## 1. Core concepts

| Concept | Meaning |
|---|---|
| **Workspace** | A team's space: members, roles, templates, approval history. |
| **Template** | A versioned design system: theme tokens + layouts and their variants + a content-fit model. The thing users export. |
| **Source deck** | An uploaded `.pptx`/`.ppt`/`.potx` attached to a template. Has a retention mode. |
| **Retention mode** | `retained`: original file and extracted content kept. `reference_only`: only content-free structural features kept; original and content purged after analysis. |
| **Theme tokens** | Colours, fonts, type scale, spacing, line/fill/effect styles, image styles. |
| **Layout** | A slide archetype with a purpose, e.g. *comparison*. |
| **Variant** | One concrete arrangement of a layout, e.g. *comparison / 2 columns*, *comparison / 3 columns*, *comparison / table*. Variation between variants is what the content-fit model learns from. |
| **Slot** | A fillable region with a role (`title`, `body`, `image`, `chart`, `quote`, `footer`, …), styling and constraints (font size, max lines, typical length, image aspect ratio). |
| **Content profile** | A content-free description of a piece of content: item counts, text lengths, list depth, number and aspect ratio of images, presence of numbers or charts. |
| **Suggestion** | Something noted from a reference-only deck (a colour, font family) awaiting a team decision. |
| **Template IR** | The renderer-neutral JSON representation of all the above. Every exporter reads only this. |

---

## 2. Architecture (self-hosted)

```
            ┌────────────┐    ┌──────────────┐    ┌──────────────────────┐
 upload ──► │ Web app +  │──► │  Job queue   │──► │ Analysis workers     │
 (1..n)     │ API (auth) │    │  (Redis)     │    │ parse → extract →    │
            └─────┬──────┘    └──────────────┘    │ cluster → learn →    │
                  │                               │ merge → purge        │
                  ▼                               └──┬───────────┬───────┘
          ┌───────────────┐                          │           │
          │ MinIO         │◄── originals (retained) ─┘           ▼
          │ quarantine/   │                          ┌───────────────────────┐
          │ retained/     │                          │ Local LLM (vLLM /     │
          │ assets/       │                          │ Ollama), no egress    │
          └───────────────┘                          └───────────────────────┘
                  ▲                    ┌──────────────────┐
                  └──── exports ◄──────│ Postgres         │──► Exporters:
                                       │ IR, versions,    │    static HTML · SVG
                                       │ features, audit  │    · design tokens
                                       └──────────────────┘
```

**Stack**
- **Backend:** Python 3.12, FastAPI. `python-pptx` + `lxml` for OOXML.
- **Workers:** Celery or RQ with Redis.
- **Storage:** MinIO (S3-compatible) with `quarantine/`, `retained/`, `assets/` buckets; Postgres (JSONB for IR).
- **LLM:** an open-weight instruction model served locally by **vLLM** (GPU) or **Ollama** (CPU/small GPU), behind an internal OpenAI-compatible endpoint. Model choice is configuration; size for a 7–14B-class model as the baseline. Used for: labelling slide purpose, turning raw text into structured content, and naming layouts. Never used as the source of geometry or style.
- **Legacy `.ppt` and reference rendering:** headless LibreOffice in a sandboxed container (no network).
- **Frontend:** a lightweight server-rendered UI (e.g. FastAPI + Jinja + htmx) or a small SPA; the decision doesn't affect exports. Previews use the same HTML exporter.
- **Exporters:** a Python package (`pptt.render`) so exports run in workers and the CLI with no Node dependency. Text measurement uses real font metrics (`fontTools` / HarfBuzz via `uharfbuzz`).
- **Deployment:** `docker compose` for small teams; Helm chart later. Network egress blocked for workers and the LLM container.

---

## 3. Team features

- **Auth:** local accounts plus OIDC/SAML SSO (Keycloak, Entra ID, Google Workspace, etc.).
- **Roles per workspace:** `owner` (members, retention defaults, deletion), `editor` (upload, curate, approve suggestions), `viewer` (browse, export).
- **Shared templates** with per-template permissions; a template can be locked so only owners publish new versions.
- **Review flow:** supplement uploads and suggestions produce a *proposed version*; an editor approves or rejects it, with comments.
- **Audit log:** uploads, retention changes, purges, approvals, publishes, exports — who and when.
- **Workspace policy:** default retention mode (e.g. reference-only by default), whether editors may set `retained`, maximum retention period for retained files.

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
- Drag-and-drop for many files; each row has a **Retain / Reference only** toggle (default from workspace policy), progress and a preview.
- Reference-only rows show: *"Content will be deleted after analysis. Only layout structure is kept. Colours and fonts will be shown to you as suggestions."*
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

Font sizes and the type hierarchy are kept for **all** decks, including reference-only ones, because they are structure.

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
2. **A ranking model:** a small, explainable model (gradient-boosted trees or logistic regression) trained per template on profile features → variant. Cheap to retrain on every new version, runs on CPU, no GPU needed. With few examples it falls back to envelope matching only.
3. **Fit scoring at render time:** after ranking, each candidate variant is actually laid out with measured fonts; overflow, excess shrink (below the variant's minimum font size) or empty slots reduce the score. The best real fit wins.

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
| Font sizes, type hierarchy, spacing | Kept | Kept |
| Content profiles and slot statistics | Kept | Kept (bucketed, no text) |
| Theme colours | Become tokens | **Noted as suggestions** |
| Font families | Become tokens | **Noted as suggestions** |
| Logos/images in masters | Kept as template assets | **Deleted** |
| Thumbnails | Rendered | Wireframes only |
| Author, company, file properties | Kept | **Deleted** |

### 9.2 Enforcement
- Reference-only files go to `quarantine/` with a MinIO lifecycle rule (24 h hard expiry) as a backstop.
- Workers process them on tmpfs; the feature output goes through an **allow-list serializer** — only whitelisted, content-free fields can be written. A test fails if a field outside the list appears.
- The local LLM receives only content-free descriptions for these decks, and the LLM server runs with request logging disabled.
- After the merge commits: delete the quarantined object and temp files, write a **purge record** (source id, timestamp, HMAC, list of fields kept). Visible per source in the UI and in the audit log.
- On repeated failure: purge anyway, mark `failed_purged`.
- `retained → reference_only` is allowed (runs the purge on the stored file and strips content features). The reverse needs a new upload.

### 9.3 Colour and font suggestions
- Colours and font families observed in reference-only decks are compared with the template's tokens.
  - Matches an existing token → recorded as extra evidence, no action needed.
  - New → a **suggestion** with: swatch or font sample, where it was used (role: background, accent, title text…), how often, and which reference deck it came from.
- Editors see suggestions in the version review and choose: **add as token**, **add to an alternate palette**, **map to existing token** (so layouts that used it point to that token), or **dismiss**.
- Until approved, structure learned from reference decks renders with the template's existing tokens (using the closest token by role).
- Decisions are recorded in the audit log, and dismissed suggestions are remembered so the same colour isn't raised again.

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
      "source": "reference deck #4", "status": "pending" }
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
  "fitModel": { "kind": "gbdt", "uri": "models/tmpl_123/v3.bin", "features": ["items", "wordsPerItem", "images", "maxDepth"] }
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
- Retained decks: map to fonts uploaded to the workspace font library (teams upload their licensed brand fonts once).
- Otherwise metric-compatible fallbacks (Calibri → Carlito, Cambria → Caladea, Arial → Liberation Sans) with a warning in the export report.

---

## 13. Data model (Postgres)

```
workspaces(id, name, policy JSONB)
users(id, email, name, sso_subject)
memberships(workspace_id, user_id, role)
templates(id, workspace_id, name, locked, created_by, created_at)
template_versions(id, template_id, version, status[proposed|published|rejected],
                  ir JSONB, fit_model_uri, parent_version_id, created_by, approved_by, created_at)
sources(id, template_id, filename, retention, status, file_hash, storage_uri NULL,
        slide_count, added_in_version, uploaded_by, purged_at NULL)
source_features(id, source_id, payload JSONB)          -- allow-listed for reference_only
slides(id, source_id, index, variant_id, signature JSONB, profile JSONB, text JSONB NULL)
fit_examples(id, template_id, profile JSONB, variant_id, origin[source|override], created_by)
suggestions(id, template_id, kind, value, roles, count, source_id, status, decided_by, decided_at)
fonts(id, workspace_id, family, files JSONB)
purge_log(id, source_id, purged_at, fields_kept JSONB)
audit_log(id, workspace_id, actor_id, action, target, at, details JSONB)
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
GET    /workspaces/{id}/audit
```

CLI wraps the same calls: `pptt create a.pptx b.pptx --reference-only b.pptx`, `pptt add <template> c.pptx`, `pptt export <template> --target html`.

---

## 15. Milestones

| # | Milestone | Scope | Done when |
|---|---|---|---|
| **M0** | Foundations | Repo, IR JSON Schema, docker compose (Postgres, Redis, MinIO, LibreOffice, local LLM), test corpus of ~30 varied decks, CI. | `docker compose up` runs everything offline; corpus renders to PNG in CI. |
| **M1** | Single-deck parse → IR | Inheritance resolution, geometry, placeholder layouts, **typography capture**, **image styling capture**, tokens. | IR validates for all corpus decks; font sizes match PowerPoint's effective sizes on a hand-checked sample. |
| **M2** | Static HTML exporter | Layouts, type scale, text fitting with real metrics, image styles, fonts, gallery + print CSS. | SSIM ≥ 0.90 vs LibreOffice render on empty layouts; image-style test deck matches visually. |
| **M3** | Batch + clustering | Multi-file upload, layout/variant clustering, slot statistics, content profiles. | 5 decks from one brand → one template, no duplicate variants (manual review). |
| **M4** | Retention model | Reference-only path, allow-list serializer, quarantine, purge log, suggestions for colours/fonts. | Canary leak test passes; every reference deck has a purge record; colours appear only as suggestions. |
| **M5** | Team features | Auth + SSO, roles, proposed/published versions, approval flow, audit log, font library. | Two-user flow: editor uploads, another approves; audit trail complete. |
| **M6** | Content-fit learning | Envelopes, per-template ranking model, fit scoring, LLM structuring of raw text, override feedback. | On held-out slides from retained decks, the chosen variant matches the original's variant (or is rated as good by reviewers) in ≥ 80% of cases; no overflow in ≥ 95%. |
| **M7** | Supplementing | Add sources to existing templates, review diff (variants, model changes, suggestions). | Adding a deck yields a reviewable diff; earlier versions export unchanged. |
| **M8** | SVG exporter | Shared layout engine, `<defs>` for image styles, font embedding/outlining. | Same SSIM bar as HTML; HTML and SVG of the same slide differ by < 2% of pixels. |
| **M9** | Hardening | Quotas, sandboxing review, observability, backups, Helm chart. | Security review done; load test of a 50-deck batch on reference hardware. |

---

## 16. Testing strategy

- **Visual regression:** Playwright screenshots of HTML/SVG vs LibreOffice renders; SSIM plus per-element box IoU.
- **Typography tests:** a deck covering every inheritance path and autofit mode; assert effective sizes.
- **Image-style tests:** a deck with one image per effect in section 7; per-effect screenshot comparison and an "unsupported" report check.
- **Golden IR snapshots** for the corpus.
- **Privacy leak tests:** canary strings in reference-only decks (text, notes, alt text, chart data, doc properties, EXIF, master images); assert none appear in DB dumps, MinIO, logs, LLM requests or exports; assert reference-deck colours appear only in `suggestions`.
- **Fit-model tests:** held-out evaluation per template; determinism (same input → same variant).
- **Permission tests:** each role against each endpoint.

---

## 17. Risks and remaining questions

**Risks**
- *Text rendering differences* between PowerPoint and browsers. Mitigation: own wrapping with real metrics; overflow warnings.
- *Font licensing:* teams must upload fonts they are licensed to use on the web; fallbacks otherwise.
- *Small templates:* with few slides the ranking model has little to learn from. Mitigation: envelope-only matching until enough examples; overrides add examples.
- *Local LLM quality and hardware:* smaller models label less reliably. Mitigation: rules first, LLM only for the rest, labels editable; model is swappable.
- *Exotic image effects* (artistic filters, 3D bevels) have no exact CSS/SVG equivalent. Mitigation: closest approximation plus an explicit report.

**Remaining questions**
1. Target hardware for the LLM: is a GPU available, or should the baseline be CPU-only (smaller model, slower labelling)?
2. Which SSO provider does the team use, if any?
3. Should font *sizes* from reference-only decks also be suggestions, or applied directly as structure? (Plan applies them directly.)
4. Expected scale: rough number of users, templates and decks per template?
5. Is Google Slides / Keynote import in scope later?

---

## 18. Repository layout

```
ppt-templater/
├─ schema/                  template-ir.schema.json
├─ backend/
│  ├─ app/api/              FastAPI routes, auth, roles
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
└─ infra/                   docker-compose, Helm chart (later)
```
