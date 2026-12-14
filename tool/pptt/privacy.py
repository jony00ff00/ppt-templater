"""Rules for what may leave the machine or be written, by where the material came from.

Every LLM request passes through `check_payload` before any provider sees it.
"""

from __future__ import annotations

import hashlib
import hmac
from enum import Enum
from pathlib import Path
from typing import Any

from pptt import schemas


class Origin(str, Enum):
    REFERENCE = "reference"  # a reference-only deck: content-free summaries only, never configurable
    RETAINED = "retained"    # a retained deck: content allowed if llm.reads_retained_content
    TEMPLATE = "template"    # files in templates/ (public anyway)
    USER = "user"            # content the user hands to /template-fill


class PrivacyViolation(ValueError):
    pass


def check_payload(schema_dir: Path, origin: Origin, payload: dict[str, Any], images: list[Any],
                  reads_retained_content: bool) -> None:
    """Raise PrivacyViolation if this payload may not be sent to an LLM."""
    structure_only = origin is Origin.REFERENCE or (origin is Origin.RETAINED and not reads_retained_content)
    if not structure_only:
        return
    if images:
        raise PrivacyViolation(
            f"Images may not be sent for {origin.value} material"
            + ("" if origin is Origin.REFERENCE else " while llm.reads_retained_content is false")
        )
    errs = schemas.errors(schema_dir, "llm-reference-payload", payload)
    if errs:
        raise PrivacyViolation(
            f"Payload for {origin.value} material is not on the content-free allow-list: " + "; ".join(errs[:3])
        )


def reference_hmac(data: bytes, salt: str) -> str:
    """Fingerprint for recognising a re-added reference deck without storing its plain hash."""
    return hmac.new(salt.encode("utf-8"), data, hashlib.sha256).hexdigest()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
