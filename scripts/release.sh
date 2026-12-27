#!/usr/bin/env bash
# Release an already reviewed version. Only the tag workflow uploads artifacts.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
version="${1:-}"
if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "Usage: $0 X.Y.Z" >&2
  exit 1
fi
python scripts/check_version.py "$version"
python -m scripts.check_delivery
if [[ -n "$(git status --porcelain)" || "$(git branch --show-current)" != main ]]; then
  echo "Release from a clean main branch." >&2
  exit 1
fi
if git rev-parse --verify "refs/tags/v$version" >/dev/null 2>&1; then
  echo "Tag v$version already exists." >&2
  exit 1
fi
make check
git tag "v$version"
git push --atomic origin main "refs/tags/v$version"
