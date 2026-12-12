#!/usr/bin/env python3
"""Small, auditable GnuPG checks for the release workflow.

Only public metadata is printed.  Private key material and passphrases are
never read or reported by this module.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

FPR_RE = re.compile(r"^[0-9A-F]{40,64}$")


class GpgError(RuntimeError):
    pass


def normalize_fingerprint(value: str) -> str:
    normalized = re.sub(r"\s+", "", value or "").upper()
    if not FPR_RE.fullmatch(normalized):
        raise GpgError("fingerprint must be 40 or 64 hexadecimal characters")
    return normalized


def _gpg(gnupghome: str, *args: str, input_text: str | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["GNUPGHOME"] = gnupghome
    return subprocess.run(
        ["gpg", "--batch", "--no-tty", *args],
        input=input_text,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        check=False,
    )


def inspect_secret_key(fingerprint: str, gnupghome: str) -> dict:
    expected = normalize_fingerprint(fingerprint)
    result = _gpg(gnupghome, "--with-colons", "--list-secret-keys", expected)
    if result.returncode != 0:
        raise GpgError("the requested secret key is not available")
    keys: list[dict] = []
    current_caps = ""
    current_expiry = ""
    for line in result.stdout.splitlines():
        fields = line.split(":")
        if fields[0] in ("sec", "ssb"):
            current_caps = fields[11] if len(fields) > 11 else ""
            current_expiry = fields[6] if len(fields) > 6 else ""
        elif fields[0] == "fpr":
            fpr = fields[9].upper() if len(fields) > 9 else ""
            if fpr:
                keys.append({"fingerprint": fpr, "caps": current_caps.lower(),
                             "expiry": current_expiry})
    if not keys or keys[0]["fingerprint"] != expected:
        raise GpgError("primary fingerprint does not match the authorized key")
    now = int(time.time())
    primary = keys[0]
    if primary["expiry"] not in ("", "0"):
        try:
            if int(primary["expiry"]) < now:
                raise GpgError("the authorized primary key is expired")
        except ValueError:
            raise GpgError("invalid primary-key expiry metadata")
    signing = []
    for key in keys:
        if "s" not in key["caps"]:
            continue
        if key["expiry"] not in ("", "0"):
            try:
                if int(key["expiry"]) < now:
                    continue
            except ValueError:
                continue
        signing.append(key["fingerprint"])
    if not signing:
        raise GpgError("the authorized key has no usable signing capability")
    return {
        "fingerprint": expected,
        "signing_fingerprints": signing,
        "has_secret": True,
        "expired": False,
    }


BAD_SIGNATURE_STATUS = (
    "BADSIG", "ERRSIG", "REVKEYSIG", "EXPKEYSIG", "EXPSIG",
    "NO_PUBKEY", "FAILURE", "KEYREVOKED", "SIGEXPIRED",
)


def verify_signature(path: Path, fingerprint: str, gnupghome: str) -> dict:
    expected = normalize_fingerprint(fingerprint)
    result = _gpg(gnupghome, "--status-fd", "1", "--verify", str(path))
    if result.returncode != 0:
        raise GpgError(f"GnuPG rejected the signature (exit {result.returncode})")
    good: list[str] = []
    valid: list[str] = []
    for line in result.stdout.splitlines():
        if not line.startswith("[GNUPG:] "):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        status = parts[1]
        if status in BAD_SIGNATURE_STATUS:
            raise GpgError(f"GnuPG reported an unacceptable status: {status}")
        if status == "GOODSIG":
            good.append(line)
        elif status == "VALIDSIG":
            valid.append(line)
    if len(good) != 1 or len(valid) != 1:
        raise GpgError("expected exactly one valid signature")
    valid_parts = valid[0].split()
    fingerprints = [
        value.upper() for value in valid_parts[2:]
        if re.fullmatch(r"[0-9A-Fa-f]{40,64}", value)
    ]
    if not fingerprints:
        raise GpgError("VALIDSIG did not contain a fingerprint")
    primary = fingerprints[-1]
    if primary != expected:
        raise GpgError(f"signature primary fingerprint is {primary}, not {expected}")
    return {
        "path": path.name,
        "fingerprint": expected,
        "signing_fingerprint": fingerprints[0],
        "valid": True,
    }

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check-key")
    check.add_argument("--fingerprint", required=True)
    check.add_argument("--gnupghome", required=True)
    verify = sub.add_parser("verify-signature")
    verify.add_argument("--path", type=Path, required=True)
    verify.add_argument("--fingerprint", required=True)
    verify.add_argument("--gnupghome", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "check-key":
            result = inspect_secret_key(args.fingerprint, args.gnupghome)
        else:
            result = verify_signature(args.path, args.fingerprint, args.gnupghome)
    except GpgError as exc:
        print(f"gpg check failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
