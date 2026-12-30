#!/usr/bin/env python3
"""Generate the shared VeriTag AES-256-GCM key and store it in ``.env``.

The key is written with owner-only permissions.  It is never printed, so the
only copy is the local ``.env`` file.  Distribute that file to the client and
server machines through a secure channel; never commit it to Git.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from crypto import (  # noqa: E402  (path setup must happen first)
    DEFAULT_ENV_FILE,
    KEY_ENV_VAR,
    generate_key,
    key_fingerprint,
    validate_key,
    decode_key,
)

HEADER = (
    "# VeriTag shared AES-256-GCM key.\n"
    "# Generated locally. Never commit this file or share the key publicly.\n"
)


def _write_private(path: Path, text: str) -> None:
    """Write *text* with owner-only permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    os.chmod(path, 0o600)


def _replace_key(text: str, line: str) -> str:
    """Replace an existing VERITAG_KEY entry, preserving other .env entries."""
    lines = text.splitlines()
    replaced = False
    result: list[str] = []
    for existing in lines:
        stripped = existing.strip()
        if (
            stripped.startswith(f"{KEY_ENV_VAR}=")
            or stripped.startswith(f"export {KEY_ENV_VAR}=")
        ):
            if not replaced:
                result.append(line)
                replaced = True
            continue
        result.append(existing)
    if not replaced:
        if result and result[-1] != "":
            result.append("")
        result.append(line)
    return "\n".join(result) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate a shared VERITAG_KEY for AES-256-GCM.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=DEFAULT_ENV_FILE,
        help=f"Destination .env path (default: {DEFAULT_ENV_FILE})",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing VERITAG_KEY entry.",
    )
    args = parser.parse_args()

    destination = args.env_file.expanduser().resolve()
    if destination.exists() and not args.force:
        print(
            f"Refusing to overwrite {destination}. "
            "Pass --force to generate a new key (all clients and the server "
            "must then use the new key).",
            file=sys.stderr,
        )
        return 1

    encoded = generate_key()
    raw_key = validate_key(decode_key(encoded))
    line = f"{KEY_ENV_VAR}={encoded}"

    if destination.exists():
        try:
            existing_text = destination.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"Could not read {destination}: {exc}", file=sys.stderr)
            return 1
        text = _replace_key(existing_text, line)
    else:
        text = HEADER + line + "\n"

    try:
        _write_private(destination, text)
    except OSError as exc:
        print(f"Could not write {destination}: {exc}", file=sys.stderr)
        return 1

    if os.environ.get(KEY_ENV_VAR):
        print(
            "Warning: VERITAG_KEY is already exported in this shell. "
            "An exported variable overrides .env; unset it or export the new "
            "key in every client/server terminal.",
            file=sys.stderr,
        )

    print(f"Generated a 256-bit AES-GCM key in {destination}")
    print(f"Key fingerprint (safe to compare between machines): {key_fingerprint(raw_key)}")
    print("Set the same key on the server and every client, and never commit .env.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
