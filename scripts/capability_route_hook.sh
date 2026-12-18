#!/usr/bin/env bash
# Pieza 3 — hook de routing determinista (Claude Code + Cursor + Codex).
set -euo pipefail
ROOT="${CLAUDE_PROJECT_DIR:-${CURSOR_PROJECT_DIR:-}}"
if [ -z "$ROOT" ]; then
  ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
fi
cd "$ROOT"
if [ -f .venv/bin/activate ]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
fi
if [ -n "${PYTHONPATH:-}" ]; then
  export PYTHONPATH="$ROOT/src:$PYTHONPATH"
else
  export PYTHONPATH="$ROOT/src"
fi
# No asumir el alias `python`: no existe en sistemas sin python-is-python3
# (solo python3/venv). Preferir el venv del repo, luego el venv activo
# (VIRTUAL_ENV) y por último python3 del sistema.
if [ -x "$ROOT/.venv/bin/python" ]; then
  PYTHON_BIN="$ROOT/.venv/bin/python"
elif [ -n "${VIRTUAL_ENV:-}" ] && [ -x "$VIRTUAL_ENV/bin/python" ]; then
  PYTHON_BIN="$VIRTUAL_ENV/bin/python"
else
  PYTHON_BIN="python3"
fi
exec "$PYTHON_BIN" scripts/capability_route_hook.py "$@"
