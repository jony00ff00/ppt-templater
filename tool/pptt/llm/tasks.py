"""Judgement tasks pptt asks an LLM to do, defined once for every provider.

Each task has instructions and a JSON Schema for the answer. Answers are always
validated against the schema, so any provider can be swapped in. Schemas keep to
the subset that structured-output features generally accept (objects, arrays,
strings, enums, numbers; `additionalProperties: false`, every property required).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

PURPOSES = [
    "title", "section", "agenda", "content", "comparison", "feature_grid", "timeline", "process",
    "kpi", "chart", "table", "quote", "team", "image_feature", "closing", "other",
]

_COMMON = (
    "You are a component of ppt-templater, a tool that turns PowerPoint decks into reusable "
    "HTML/SVG slide templates. You receive a JSON description and must answer with JSON only, "
    "matching the schema you are given. Never invent geometry, colours or font sizes: those come "
    "from the tool. If the input does not let you decide, say so through the schema's fields "
    "(low confidence) rather than guessing."
)


@dataclass(frozen=True)
class Task:
    name: str
    summary: str
    instructions: str
    output_schema: dict[str, Any]
    needs_vision: bool = False

    @property
    def system(self) -> str:
        return f"{_COMMON}\n\nTask: {self.summary}\n\n{self.instructions}"


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


TASKS: dict[str, Task] = {}


def _add(task: Task) -> None:
    TASKS[task.name] = task


_add(Task(
    name="label_purpose",
    summary="Decide what a slide layout is for.",
    instructions=(
        "The input describes one slide or a cluster of similar slides: each slot's role, its box "
        "as [x, y, w, h] fractions of the slide, text-length buckets, list depth, image aspect "
        "ratios and similar measurements. Choose the single best purpose from the allowed list. "
        "Give a confidence from 0 to 1 and a one-sentence reason that refers only to the layout's "
        "structure."
    ),
    output_schema=_obj({
        "purpose": {"type": "string", "enum": PURPOSES},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
    }),
))

_add(Task(
    name="name_layout",
    summary="Give a layout variant a short, human-friendly name and id.",
    instructions=(
        "Name the variant after its structure, e.g. 'Comparison, 3 columns' with id "
        "'comparison-3col'. The id must be lowercase letters, digits and hyphens, at most 40 "
        "characters. Do not use any words from slide content."
    ),
    output_schema=_obj({
        "name": {"type": "string"},
        "id": {"type": "string"},
    }),
))

_add(Task(
    name="structure_content",
    summary="Turn the user's unstructured content into slides with titled, itemised parts.",
    instructions=(
        "Split the content into slides. For each slide give a title, an ordered list of items "
        "(each with a heading, which may be empty, and body text) and any figures mentioned "
        "(label and value). Keep the user's wording; shorten only where a slide would clearly "
        "overflow. Suggest a purpose for each slide from the allowed list."
    ),
    output_schema=_obj({
        "slides": {"type": "array", "items": _obj({
            "title": {"type": "string"},
            "purpose": {"type": "string", "enum": PURPOSES},
            "items": {"type": "array", "items": _obj({
                "heading": {"type": "string"},
                "body": {"type": "string"},
                "depth": {"type": "integer"},
            })},
            "figures": {"type": "array", "items": _obj({
                "label": {"type": "string"},
                "value": {"type": "string"},
            })},
        })},
    }),
))

_add(Task(
    name="review_render",
    summary="Compare a rendered template slide with the original slide and list visible differences.",
    instructions=(
        "You get two images: the original slide (rendered by LibreOffice) and the template's "
        "rendering of the same layout. List differences a designer would notice: position, size, "
        "font size or weight, colour, image styling (crop, mask, border, shadow), missing or extra "
        "elements. Ignore differences in the text content itself. Rate overall similarity 0 to 1."
    ),
    output_schema=_obj({
        "similarity": {"type": "number"},
        "differences": {"type": "array", "items": _obj({
            "element": {"type": "string"},
            "kind": {"type": "string", "enum": [
                "position", "size", "font", "color", "image_style", "missing", "extra", "other"]},
            "severity": {"type": "string", "enum": ["minor", "noticeable", "major"]},
            "detail": {"type": "string"},
        })},
    }),
    needs_vision=True,
))

_add(Task(
    name="explain_fit",
    summary="Explain, in one or two sentences, why a layout variant was chosen for some content.",
    instructions=(
        "The input has the content's profile, the chosen variant with its envelope and score, and "
        "the runner-up variants. Explain the choice plainly and name the best alternative."
    ),
    output_schema=_obj({
        "explanation": {"type": "string"},
        "alternative": {"type": "string"},
    }),
))

_add(Task(
    name="summarise_diff",
    summary="Summarise a template change for a pull request description.",
    instructions=(
        "The input lists added, changed and removed layouts and variants, envelope changes, model "
        "changes and new suggestions. Write a short title and a bullet list a reviewer can check."
    ),
    output_schema=_obj({
        "title": {"type": "string"},
        "bullets": {"type": "array", "items": {"type": "string"}},
    }),
))

# Used by `pptt llm test`: content-free and cheap.
SMOKE_TEST_PAYLOAD: dict[str, Any] = {
    "kind": "slide",
    "slideAspect": "16:9",
    "slide": {
        "index": 0,
        "slots": [
            {"role": "title", "box": [0.05, 0.04, 0.9, 0.12], "placeholder": "title", "words": "1-10", "lines": 1},
            {"role": "body", "box": [0.05, 0.2, 0.42, 0.7], "placeholder": "body", "words": "11-30", "listDepth": 1},
            {"role": "body", "box": [0.53, 0.2, 0.42, 0.7], "placeholder": "body", "words": "11-30", "listDepth": 1},
        ],
    },
}
