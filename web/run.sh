#!/bin/sh
# Generic prepared-environment launcher. Run from the repo root so `engine` and
# `web` import cleanly. It does not choose an accelerator profile or sync — run
# the platform setup script first. Offline: never installs, builds, or kills.
cd "$(dirname "$0")/.."
DEBUG_MODE=0
if [ "$#" -gt 1 ]; then
  echo "Usage: ./web/run.sh [--debug]" >&2
  exit 2
fi
case "${1:-}" in
  "") ;;
  --debug) DEBUG_MODE=1 ;;
  *)
    echo "Usage: ./web/run.sh [--debug]" >&2
    exit 2
    ;;
esac
if [ ! -d ".venv" ]; then
  echo "Run the platform setup script first (setup-windows.bat / ./setup-macos.command)." >&2
  exit 1
fi
if [ "$DEBUG_MODE" -eq 1 ]; then
  export PLOTTER_DEBUG_ACTIONS=1
  export PLOTTER_LOG_LEVEL=DEBUG
  export PLOTTER_LOG_FILE=1
  echo "Debug recording enabled:"
  echo "  Actions: ~/.plotterforge/logs/debug-actions-*.jsonl"
  echo "  Server:  ~/.plotterforge/logs/plotter.log"
fi
exec uv run --locked --no-sync python -m web.server
