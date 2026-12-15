#!/usr/bin/env python3
"""Create an empty TEST session and print shell exports.

The application requires an exclusive TEST session; a bare temporary XDG
directory is not enough. This helper creates the session markers and prints
the environment needed by the diagnostic tools:

    SESSION=/tmp/esw-session
    mkdir -m 700 "$SESSION"
    eval "$(.venv/bin/python tools/test_session.py --root "$SESSION" --adopt-existing)"

After that, copy the diagnostic settings/cache into
``$XDG_CONFIG_HOME/esword4linux-test`` and
``$XDG_CACHE_HOME/esword4linux-test``. The helper is stdlib-only and creates no
permanent service or database.
"""

from __future__ import annotations

import argparse
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from esword4linux.config import (  # noqa: E402
    ConfigError,
    create_test_session,
    session_environ,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument(
        "--adopt-existing",
        action="store_true",
        help="accept an existing empty 0700 directory instead of creating it",
    )
    args = parser.parse_args()
    try:
        context = create_test_session(
            root=args.root, adopt_existing=args.adopt_existing
        )
    except ConfigError as exc:
        print(f"test_session: {exc}", file=sys.stderr)
        return 2
    print(f"# TEST session root: {context.session_root}")
    for key, value in session_environ(context).items():
        print(f"export {key}={shlex.quote(value)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
