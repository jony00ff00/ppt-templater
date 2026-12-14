# ppt-templater — Implementation Plan

A tool that ingests PowerPoint files, learns reusable **templates** from them, and emits those templates as **web code (HTML/CSS, React)** or **SVG** that can be filled with new content.

Two requirements shape the design:

1. **Flexible ingestion.** Decks can be uploaded one at a time, as a batch, or added to an existing template later to broaden what it covers.
2. **Per-file retention.** Each uploaded file is either **retained** (stored and reusable as a source) or **reference-only** (used to learn layouts and use cases, then its content and original file are destroyed).

---

## 1. Core concepts

| Concept | Meaning |
|---|---|
| **Template** | A versioned design system: theme tokens + a set of layouts + a catalog of use cases. The thing users export. |
| **Source deck** | An uploaded `.pptx`/`.ppt`/`.potx` attached to a template. Has a retention mode. |
| **Retention mode** | `retained`: original file and extracted content kept. `reference_only`: only content-free derived features kept; original and content purged after analysis. |
| **Theme tokens** | Colors, fonts, sizes, spacing, line/fill/effect styles taken from theme, master and observed usage. |
| **Layout** | A slide archetype: named frames (slots) with geometry, style and constraints, e.g. *Title + 2 columns*. |
| **Slot** | A fillable region with a role (`title`, `body`, `image`, `chart`, `quote`, `footer`, …), plus constraints (max lines, typical length, aspect ratio). |
| **Use case** | The intended purpose of a layout ("agenda", "comparison", "KPI summary", "timeline", "section divider"), with stats on how it's used across decks. |
| **Template IR** | The renderer-neutral JSON representation of all the above. Every exporter reads only this. |

---

## 2. Architecture

```
            ┌────────────┐    ┌──────────────┐    ┌──────────────────┐
 upload ──► │ Ingest API │──► │  Job queue   │──► │ Analysis workers │
 (1..n)     └────────────┘    └──────────────┘    │  parse → extract │
                 │                                │  → classify      │
                 ▼                                │  → merge → purge │
         ┌───────────────┐                        └────────┬─────────┘
         │ Object store  │◄── originals (retained only) ───┤
         │ (quarantine + │                                 ▼
         │  retained)    │                        ┌──────────────────┐
         └───────────────┘                        │ Postgres         │
                                                  │ templates, IR    │
                                                  │ versions, features│
                                                  └────────┬─────────┘
                                                           ▼
                                                  ┌──────────────────┐
                                                  │ Exporters/render │
                                                  │ SVG · HTML/CSS · │
                                                  │ React · (PPTX)   │
                                                  └──────────────────┘
```

**Proposed stack**
- **Backend:** Python 3.12, FastAPI. Python has the best OOXML tooling (`python-pptx` + `lxml` for the parts it doesn't model).
- **Workers:** Celery or RQ with Redis. Analysis is CPU-heavy and must not block uploads.
- **Storage:** S3-compatible object store (MinIO locally) with separate `quarantine/` and `retained/` prefixes; Postgres (JSONB for IR).
- **Legacy `.ppt`:** convert to `.pptx` with headless LibreOffice in a sandboxed container before parsing.
- **Reference rendering:** LibreOffice → PNG per slide, used for thumbnails and visual-fidelity tests.
- **Frontend:** React + TypeScript. Upload manager, template browser, layout editor/preview, export panel.
- **Exporters:** TypeScript package (`@ppt-templater/render`) so the same code runs in the browser preview and in a CLI/Node build step.

---

## 3. Ingestion

### 3.1 Upload modes
All three use the same endpoint and pipeline; only the target differs.

| Mode | API | Behavior |
|---|---|---|
| Single | `POST /templates` with 1 file | Creates a template from one deck. |
| Batch | `POST /templates` with n files | Creates one template; decks are analyzed in parallel, then merged in one step. |
| Supplement | `POST /templates/{id}/sources` | Adds decks to an existing template and produces a **new template version** (never changes an existing version in place). |

Each file in a request carries its own options:

```json
{
  "files": [
    { "name": "q3-board.pptx",  "retention": "retained" },
    { "name": "client-x.pptx",  "retention": "reference_only" }
  ],
  "merge_strategy": "propose"   // "propose" (human review) | "auto"
}
```

### 3.2 Upload UX
- Drag-and-drop for many files. A per-file row shows a **Retain / Reference only** toggle (default set at template level), a thumbnail strip and progress.
- Reference-only rows get a clear badge: *"Content will be deleted after analysis. Only layout and usage patterns are kept."*
- For a supplement upload, a diff screen shows new layouts, layouts that gained use-case evidence, and token conflicts (e.g. a different accent color) before the version is published.

### 3.3 Validation and safety
- Check magic bytes and the zip structure; reject macros (`.pptm`) or strip `vbaProject.bin`; cap file size, slide count and decompressed size (zip-bomb guard).
- Parsing runs in a sandboxed worker with no network access.
- Content hash (SHA-256) to detect duplicate uploads; for reference-only files the hash is kept only as a salted HMAC so a re-upload can be spotted without storing a reversible fingerprint.

---

## 4. Analysis pipeline

Runs per deck, then once per template for the merge.

1. **Normalize.** `.ppt` → `.pptx`; resolve relationships; read slide size.
2. **Resolve inheritance.** For each shape, compute effective properties through slide → layout → master → theme, including `clrMap` color remapping, placeholder inheritance and text-style levels. This is the hardest and most important step: most "missing style" bugs come from skipping it.
3. **Extract theme tokens.** From `theme1.xml`: the 12 color scheme slots, major/minor fonts, format scheme. Add *observed* tokens: colors, sizes and spacings that are actually used, clustered (e.g. k-means in Lab space for colors, rounding for spacings onto a scale).
4. **Extract geometry.** Convert EMU to normalized units (0–1 of slide width/height) and to a configurable px grid. Keep rotation, flips, crop, z-order, groups (flattened with transforms), connectors.
5. **Fingerprint layouts.** Each slide gets a structural signature: the slot set with roles and normalized bounding boxes. Slides that use the same `slideLayout` *and* similar effective geometry fall together; free-form slides are clustered by signature similarity (IoU of slot boxes plus role match).
6. **Classify slots and use cases.**
   - Slot roles: from placeholder types first (`title`, `body`, `pic`, `chart`, `dt`, `ftr`, `sldNum`), then heuristics for free shapes (position, font size rank, text length).
   - Use case: rules (e.g. "≥3 equal columns with icons" → *feature grid*) plus an LLM pass over a **content-free description** of the slide (slot roles, counts, geometry, text-length buckets) and, only for retained decks, its text. Output: a use-case label plus confidence.
7. **Gather slot statistics.** Per slot: character and line count distribution, bullet depth, list length, image aspect ratios, chart types. These become constraints ("title: 20–60 chars, 1–2 lines") and drive layout selection when filling content.
8. **Merge into the template** (section 6).
9. **Purge** (reference-only decks, section 5).

Out of scope for v1 fidelity (kept as a rasterized fallback or an opaque "embedded" slot): SmartArt internals, OLE objects, 3D effects, animations and transitions (recorded as metadata only), video/audio.

---

## 5. Retention model (reference-only files)

### 5.1 What is kept vs. destroyed

| Data | `retained` | `reference_only` |
|---|---|---|
| Original file | Kept (`retained/`) | **Deleted** after analysis |
| Slide text, notes, comments | Kept | **Never persisted** |
| Images and media | Kept (dedup'd assets) | **Deleted**; only aspect ratio and slot placement kept |
| Chart data | Kept | **Deleted**; only chart type and series count kept |
| Theme tokens | Kept | Kept (design, not content) |
| Layout geometry and slot roles | Kept | Kept |
| Slot statistics (lengths, counts) | Kept | Kept, aggregated and bucketed |
| Use-case labels | Kept | Kept |
| Slide thumbnails | Kept | **Not generated**, or generated as *wireframes* (boxes only, no pixels from the deck) |
| Author, company, file properties | Kept | **Deleted** |
| Logos and brand imagery in masters | Kept | Configurable: by default deleted; a user can explicitly promote a master image to a template asset |

### 5.2 How purge is enforced
- Reference-only files go to `quarantine/` with an object-store lifecycle rule (e.g. 24 h hard expiry) as a backstop.
- Workers process them in memory or on tmpfs; no content is written to Postgres. The feature-extraction output for these decks goes through an **allow-list serializer**: only whitelisted, content-free fields can be written. A test fails if any text field leaks.
- After the merge commits, the worker deletes the quarantined object and any temp files, then writes a **purge record** (source id, timestamp, hash-HMAC, fields kept). The UI shows this per source.
- On failure: retry analysis up to N times, then purge anyway and mark the source `failed_purged`. A failure never leaves content behind.
- LLM calls for reference-only decks send only the content-free description, never text or images.

### 5.3 Changing retention later
- `retained → reference_only`: allowed; runs the purge path on the stored original and strips content from that source's features.
- `reference_only → retained`: not possible; the user must upload again.

---

## 6. Template building and supplementing

- **Layout merge:** new layout clusters are matched against existing ones by signature similarity. Above a threshold → same layout, evidence and stats are combined. Below → proposed as a new layout or a *variant* of an existing one (same roles, different geometry).
- **Token merge:** new colors and fonts are compared with the template's tokens. Close matches are absorbed; real differences become a **conflict** for the user to resolve (keep, replace, or add as an alternate palette).
- **Use-case catalog:** each use case lists the layouts that serve it, ranked by evidence count and confidence. More decks → better rankings and tighter slot constraints.
- **Provenance:** every layout and use case records which sources contributed (by source id; reference-only sources appear as "reference deck #n").
- **Versioning:** each supplement or edit creates an immutable template version (`v1`, `v2`, …). Exports pin a version. Removing a retained source creates a new version; it does not rewrite history.
- **Manual curation:** rename layouts, merge or split clusters, edit slot roles and constraints, exclude slides, mark a layout "do not export".

---

## 7. Template IR (sketch)

```json
{
  "id": "tmpl_123", "version": 3,
  "canvas": { "aspect": "16:9", "baseWidthPx": 1920, "baseHeightPx": 1080 },
  "tokens": {
    "color": { "primary": "#0B3D91", "accent1": "#F2A900", "text": "#1A1A1A", "bg": "#FFFFFF" },
    "font":  { "heading": { "family": "Montserrat", "fallback": ["Arial", "sans-serif"] },
               "body":    { "family": "Open Sans",  "fallback": ["Arial", "sans-serif"] } },
    "size":  { "title": 44, "h2": 28, "body": 18, "caption": 12 },
    "space": [8, 16, 24, 48, 96]
  },
  "assets": [{ "id": "logo", "kind": "image", "uri": "assets/logo.svg" }],
  "layouts": [{
    "id": "two-column-compare",
    "useCases": [{ "id": "comparison", "confidence": 0.91, "evidence": 14 }],
    "background": { "fill": "token:color.bg" },
    "elements": [
      { "kind": "shape", "geom": "rect", "box": [0, 0, 1, 0.12], "fill": "token:color.primary" },
      { "kind": "slot", "id": "title", "role": "title", "box": [0.05, 0.02, 0.9, 0.08],
        "text": { "font": "token:font.heading", "size": "token:size.title", "color": "#FFFFFF", "align": "left", "anchor": "middle", "autofit": "shrink" },
        "constraints": { "maxLines": 1, "chars": { "p10": 18, "p90": 52 } } },
      { "kind": "slot", "id": "left",  "role": "body", "box": [0.05, 0.18, 0.43, 0.72], "list": { "maxDepth": 2, "items": { "p90": 6 } } },
      { "kind": "slot", "id": "right", "role": "body", "box": [0.52, 0.18, 0.43, 0.72], "list": { "maxDepth": 2, "items": { "p90": 6 } } }
    ]
  }]
}
```

Boxes are `[x, y, w, h]` as fractions of the canvas, so every exporter can scale them. Values can refer to tokens (`token:…`) so a palette change carries through everywhere.

A JSON Schema for the IR lives in `schema/template-ir.schema.json` and is the contract between backend and exporters.

---

## 8. Exporters

All exporters take `(IR, layoutId?, content?)`. With no content they produce an empty template; with content they produce filled slides.

| Target | Output | Notes |
|---|---|---|
| **SVG** | One `.svg` per layout (and per filled slide) | `viewBox` in base px; slots as `<g data-slot="title" data-role="title">`; text with `<text>`/`<tspan>` and our own line wrapping (SVG has no native wrapping); optional `<foreignObject>` mode for HTML text. Fonts embedded as subsetted `@font-face` or converted to paths for a fully portable file. |
| **HTML/CSS** | Static page or a set of pages | Tokens as CSS custom properties; slide as a fixed-aspect container; elements absolutely positioned in `%` (or CSS grid for detected regular grids); responsive scale via `container` queries. |
| **React** | Component package | `<Slide layout="two-column-compare" content={…}/>`; typed `content` props generated from slot definitions; tokens exported as a theme object. |
| **Design tokens** | `tokens.json` (W3C Design Tokens format), Tailwind config, CSS vars | So other tools can reuse the brand. |
| **PPTX (later)** | Round-trip back to PowerPoint | Useful for checking that the IR is complete. |

**Content filling and layout selection:** given content (e.g. `{ "type": "comparison", "title": "…", "left": […], "right": […] }`, or raw text to be structured), choose the layout by use case, then by fit against slot constraints. Text fitting uses measured font metrics (via `opentype.js` / canvas) to shrink, wrap or flag overflow.

**Fonts:** detect fonts the deck uses; map to web fonts where licensing allows; otherwise use a metric-compatible fallback (e.g. Calibri → Carlito) and warn the user.

---

## 9. Data model (Postgres)

```
templates(id, name, owner_id, default_retention, created_at)
template_versions(id, template_id, version, ir JSONB, parent_version_id, created_at, note)
sources(id, template_id, filename, retention, status, file_hash_hmac,
        storage_uri NULL, slide_count, added_in_version, purged_at NULL)
source_features(id, source_id, payload JSONB)   -- allow-listed, content-free
slides(id, source_id, index, layout_cluster_id, signature JSONB, text JSONB NULL)  -- text only if retained
layout_clusters(id, template_version_id, layout_id, members JSONB)
use_cases(id, template_version_id, key, label, layouts JSONB)
purge_log(id, source_id, purged_at, fields_kept JSONB, actor)
jobs(id, kind, status, progress, error, created_at)
```

---

## 10. API surface (v1)

```
POST   /templates                        create from 1..n files (multipart, per-file retention)
GET    /templates/{id}                   metadata + latest version
POST   /templates/{id}/sources           supplement with 1..n files → new version proposal
GET    /templates/{id}/sources           list sources (retention, status, purge record)
PATCH  /sources/{id}                     change retention (retained → reference_only only)
DELETE /sources/{id}                     remove source → new version
GET    /templates/{id}/versions/{v}      IR
POST   /templates/{id}/versions/{v}/publish   accept a proposed version
PATCH  /templates/{id}/versions/{v}/layouts/{layoutId}   manual curation
POST   /templates/{id}/versions/{v}/export    { target: svg|html|react|tokens, layouts?, content? } → zip
POST   /templates/{id}/versions/{v}/render    { layoutId?, content } → single SVG/HTML (preview)
GET    /jobs/{id}                        progress
```

A CLI wraps the same calls: `pptt create deck1.pptx deck2.pptx --reference-only deck2.pptx`, `pptt add <template> deck3.pptx`, `pptt export <template> --target svg`.

---

## 11. Milestones

| # | Milestone | Scope | Done when |
|---|---|---|---|
| **M0** | Foundations | Repo layout, IR JSON Schema, test corpus of ~30 varied decks (incl. legacy `.ppt`, 4:3, heavy masters), LibreOffice reference renderer, CI. | Schema validated; corpus renders to PNG in CI. |
| **M1** | Single-deck parse → IR | Inheritance resolution, tokens, geometry, placeholder-based layouts, text styles. | IR for each corpus deck validates; manual spot checks pass. |
| **M2** | SVG + HTML exporters | Static layouts, text wrapping, fonts, images, basic shapes and gradients. | Visual diff vs LibreOffice render: SSIM ≥ 0.90 on the empty layouts of the corpus. |
| **M3** | Batch + clustering | Multi-file uploads, free-form slide clustering, layout merge, slot stats. | 5 decks from one brand merge into one template with no duplicate layouts (manual review). |
| **M4** | Retention model | Reference-only path, allow-list serializer, quarantine, purge log, lifecycle backstop. | Leak test: grep of DB, object store and logs finds no text from reference-only decks; purge record exists for every one. |
| **M5** | Use-case classification | Rules + LLM labeling on content-free descriptions; use-case catalog. | ≥ 80% agreement with a hand-labeled set of 200 slides. |
| **M6** | Supplementing + versioning | Add sources to existing templates, diff/conflict review UI, immutable versions. | Adding a deck yields a reviewable diff; earlier versions export unchanged. |
| **M7** | Content filling + React export | Layout selection by use case and fit, typed React components, tokens export. | Given structured content, produces filled slides with no overflow in ≥ 95% of test cases. |
| **M8** | Hardening | Auth, quotas, sandboxing, observability, PPTX round-trip (stretch). | Security review done; load test of a 50-deck batch. |

---

## 12. Testing strategy

- **Visual regression:** render each layout via our SVG/HTML exporter (Playwright screenshot) and via LibreOffice; compare with SSIM and per-element box IoU.
- **Golden IR snapshots** for corpus decks; diffs reviewed on change.
- **Privacy leak tests:** inject unique canary strings into reference-only test decks (text, notes, alt text, chart data, doc properties, image EXIF); assert none appear in DB dumps, object store listings, logs, LLM request payloads or exports.
- **Property tests** for inheritance resolution (random placeholder overrides).
- **Merge tests:** the same deck uploaded twice must not create new layouts; decks from different brands must raise conflicts.

---

## 13. Risks and open questions

**Risks**
- *Fidelity:* PowerPoint's text layout (autofit, kerning, line spacing) differs from browsers. Mitigation: own wrapping with measured metrics; accept approximate output and show overflow warnings.
- *Font licensing:* proprietary brand fonts can't always be shipped to the web. Mitigation: user-supplied font files, metric-compatible fallbacks.
- *Clustering quality* on free-form decks with no layout discipline. Mitigation: manual curation tools; a confidence threshold below which slides are not turned into layouts.
- *"Reference only" expectations:* users may assume derived geometry is also deleted. Mitigation: clear UI copy and a per-source "what we kept" view.

**Open questions for you**
1. Is "train the use cases" meant as the statistics and labeling approach above, or do you expect an actual trained ML model (e.g. a layout recommender fine-tuned on retained decks)?
2. Should reference-only decks be allowed to contribute **theme tokens** (colors and fonts), or only structure and use cases? (Plan assumes yes; it's a toggle if not.)
3. Single-user tool, or multi-tenant with teams and shared templates?
4. Which web target matters most first: plain SVG, static HTML, or React components?
5. Hosting: self-hosted/on-prem (affects LLM choice for classification and the purge guarantees you can make) or cloud?
6. Is Google Slides / Keynote import in scope later?

---

## 14. Proposed repository layout

```
ppt-templater/
├─ schema/                  template-ir.schema.json
├─ backend/
│  ├─ app/api/              FastAPI routes
│  ├─ app/ingest/           validation, conversion, quarantine
│  ├─ app/analysis/         inheritance, tokens, geometry, clustering, classify
│  ├─ app/retention/        allow-list serializer, purge, audit
│  ├─ app/templates/        merge, versioning
│  └─ tests/
├─ packages/render/         TS exporters: svg, html, react, tokens; text fitting
├─ web/                     React frontend
├─ cli/                     pptt CLI
├─ corpus/                  test decks (retained-safe, license-cleared)
└─ infra/                   docker-compose (postgres, redis, minio, libreoffice)
```
