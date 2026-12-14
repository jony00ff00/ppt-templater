"""Facts about where pptt is running."""

from __future__ import annotations

import os

CLOUD_ENV_VAR = "CLAUDE_CODE_REMOTE"


def is_cloud_session() -> bool:
    """True inside a Claude Code cloud session, whose container is discarded afterwards."""
    return os.environ.get(CLOUD_ENV_VAR, "").strip().lower() == "true"


class ReferenceOnlyNotAllowedHere(RuntimeError):
    pass


def require_cloud_for_reference(require_cloud: bool) -> None:
    """Refuse to process reference-only decks outside a cloud session when the repo requires it."""
    if require_cloud and not is_cloud_session():
        raise ReferenceOnlyNotAllowedHere(
            "Reference-only decks can only be processed in a Claude Code cloud session "
            f"({CLOUD_ENV_VAR}=true), so that nothing is left behind on a personal computer. "
            "Start a cloud session for this repo and add the deck there. "
            "(This rule is `reference_only.require_cloud` in pptt.toml.)"
        )
