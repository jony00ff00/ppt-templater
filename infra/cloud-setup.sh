#!/usr/bin/env bash
# Setup script for a Claude Code cloud environment (runs as root before the session starts,
# from the folder that holds the repository checkouts). Idempotent.
set -euo pipefail

if ! command -v soffice >/dev/null 2>&1; then
  apt-get update -q
  apt-get install -y -q --no-install-recommends libreoffice-impress
fi

if [ -d ppt-templater ]; then
  cd ppt-templater
  python3 -m pip install -q -e "tool[dev,anthropic]" \
    || python3 -m pip install -q --break-system-packages -e "tool[dev,anthropic]"
  pptt init
fi
