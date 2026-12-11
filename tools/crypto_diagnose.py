#!/usr/bin/env python3
"""Print the effective crypto policy and a privacy-safe backend report.

Examples:
    ESWORD4LINUX_NATIVE_CRYPTO=off .venv/bin/python tools/crypto_diagnose.py
    ESWORD4LINUX_NATIVE_CRYPTO=auto .venv/bin/python tools/crypto_diagnose.py
    ESWORD4LINUX_NATIVE_CRYPTO=required .venv/bin/python tools/crypto_diagnose.py

The probe decrypts a synthetic SQLitePlus blob; no module, key or decrypted
content is printed.  Exit status is 1 when ``required`` cannot use libgcrypt.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

ENV_VAR = "ESWORD4LINUX_NATIVE_CRYPTO"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("off", "auto", "required"))
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.mode:
        os.environ[ENV_VAR] = args.mode

    from esword4linux.core.esword.decrypt import (
        CryptoBackendError,
        backend_report,
        decrypt_payload,
    )
    from qa.sqliteplus import wrap_sqliteplus

    report: dict = {"synthetic_plaintext_ok": False}
    try:
        plain = b"PR5 synthetic diagnostic payload"
        decrypted = decrypt_payload(wrap_sqliteplus(plain))
        report["synthetic_plaintext_ok"] = decrypted == plain
    except CryptoBackendError as exc:
        report["error"] = {"type": type(exc).__name__, "reason": exc.reason}
        report.update(backend_report())
    except Exception as exc:  # noqa: BLE001 - report type only
        report["error"] = {"type": type(exc).__name__}
        report.update(backend_report())
    else:
        report.update(backend_report())

    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0 if report.get("synthetic_plaintext_ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
