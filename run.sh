#!/usr/bin/env bash
# esword4linux source launcher. It never creates or repairs the environment.
set -euo pipefail
cd "$(dirname "$0")"

# The source checkout is always DEV. The application resolves all paths before
# reading any persistent state.
export ESWORD4LINUX_PROFILE=dev

VENV=".venv"
if [ ! -x "$VENV/bin/python" ]; then
    echo "esword4linux: the DEV venv is missing at $PWD/$VENV." >&2
    echo "Create it explicitly with: make install" >&2
    exit 1
fi

if ! "$VENV/bin/python" -c "import PySide6, yaml, esword4linux" >/dev/null 2>&1; then
    echo "esword4linux: the DEV venv is incomplete or broken." >&2
    echo "Repair it explicitly with: make deps" >&2
    exit 1
fi

exec "$VENV/bin/python" -m esword4linux "$@"
