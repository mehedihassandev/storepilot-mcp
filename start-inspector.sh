#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$project_dir"

exec npx -y @modelcontextprotocol/inspector \
  uv run python -m src.server
