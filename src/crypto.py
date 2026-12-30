"""Mandatory AES-256-GCM encryption and shared-key management.

The VeriTag client and server use one shared 256-bit secret key.  Every
application message is encrypted and authenticated with AES-GCM before it is
written to a TCP socket; there is no plaintext mode.

Wire payload returned by :func:`encrypt_message`::

    [12-byte nonce][ciphertext][16-byte GCM authentication tag]

``cryptography.hazmat.primitives.ciphers.aead.AESGCM`` appends the tag to the
ciphertext, so the returned value is ``nonce || ciphertext + tag``.

The key is read from the ``VERITAG_KEY`` environment variable.  If that
variable is not already exported, it is loaded from the project's ``.env``
file.  Keys must be standard Base64 or URL-safe Base64 and must decode to
exactly 32 bytes (256 bits).  The secret key is never included in log or error
messages.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
import secrets
from pathlib import Path
from typing import Final

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_ENV_VAR: Final = "VERITAG_KEY"
KEY_BYTES: Final = 32
NONCE_BYTES: Final = 12
TAG_BYTES: Final = 16

# Additional authenticated data binds a ciphertext to this protocol.  A
# message encrypted for another purpose (or another protocol version) cannot
# be replayed into this application.
PROTOCOL_AAD: Final = b"veritag-protocol-aes256gcm-v2"

PROJECT_ROOT: Final = Path(__file__).resolve().parent.parent
DEFAULT_ENV_FILE: Final = PROJECT_ROOT / ".env"

_BASE64_RE: Final = re.compile(r"^[A-Za-z0-9+/_-]+={0,2}$")


class CryptoError(Exception):
    """Base class for encryption and key-management failures."""


class KeyConfigurationError(CryptoError):
    """Raised when the shared encryption key is missing or invalid."""


class DecryptionError(CryptoError):
    """Raised when an encrypted message is malformed or fails authentication."""


def _load_env_file(path: Path) -> bool:
    """Load simple ``NAME=value`` entries from *path* into ``os.environ``.

    Existing environment variables are never overwritten.  The project uses a
    deliberately small parser instead of a third-party dependency so the same
    behaviour is available on every client and server machine.

    Args:
        path: Candidate ``.env`` file.

    Returns:
        ``True`` when the file was read, ``False`` when it does not exist.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise KeyConfigurationError(f"Could not read {path}: {exc}") from exc

    for line in text.splitlines():
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        if entry.startswith("export "):
            entry = entry[len("export "):].lstrip()
        if "=" not in entry:
            continue

        name, value = entry.split("=", 1)
        name = name.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            continue

        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]

        # An explicitly exported non-empty variable wins over the .env file.
        if name not in os.environ or not os.environ[name].strip():
            os.environ[name] = value

    return True


def load_key(
    variable: str = KEY_ENV_VAR,
    *,
    env_file: str | Path | None = None,
) -> bytes:
    """Load and validate the shared 256-bit AES key.

    Args:
        variable: Environment variable that holds the encoded key.
        env_file: Optional explicit ``.env`` path.  When omitted, the
            project-root ``.env`` file is loaded if present.

    Returns:
        Exactly 32 raw key bytes.

    Raises:
        KeyConfigurationError: If the key is missing, unreadable or does not
            decode to exactly 32 bytes.  The error never contains the key.
    """
    if env_file is None:
        _load_env_file(DEFAULT_ENV_FILE)
    else:
        _load_env_file(Path(env_file).expanduser())

    raw = os.environ.get(variable)
    if raw is None or not raw.strip():
        raise KeyConfigurationError(
            f"{variable} is not set. Generate a 256-bit key with "
            "'python scripts/generate_key.py' and put "
            f"'{KEY_ENV_VAR}=<generated-key>' in the project's .env file, "
            "or export VERITAG_KEY before starting the application."
        )

    return decode_key(raw)


def decode_key(raw: str) -> bytes:
    """Decode a standard Base64 or URL-safe Base64 AES-256 key.

    Args:
        raw: Encoded key material from the environment or ``.env`` file.

    Returns:
        Exactly 32 raw key bytes.

    Raises:
        KeyConfigurationError: If the value is not valid Base64 or does not
            decode to 32 bytes.
    """
    value = str(raw).strip()
    if not value:
        raise KeyConfigurationError(f"{KEY_ENV_VAR} is empty.")

    if not _BASE64_RE.fullmatch(value):
        raise KeyConfigurationError(
            f"{KEY_ENV_VAR} is not valid Base64. Generate one with "
            "'python scripts/generate_key.py'."
        )

    try:
        padded = value + "=" * (-len(value) % 4)
        key = base64.b64decode(padded, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError, TypeError) as exc:
        raise KeyConfigurationError(
            f"{KEY_ENV_VAR} is not valid Base64. Generate one with "
            "'python scripts/generate_key.py'."
        ) from exc

    if len(key) != KEY_BYTES:
        raise KeyConfigurationError(
            f"{KEY_ENV_VAR} must decode to exactly {KEY_BYTES} bytes "
            f"(256 bits); got {len(key)} bytes. Generate a new key with "
            "'python scripts/generate_key.py'."
        )
    return key


def validate_key(key: bytes | bytearray | memoryview) -> bytes:
    """Return *key* as 32 validated bytes.

    Raises:
        KeyConfigurationError: If *key* is not exactly 32 bytes.
    """
    if not isinstance(key, (bytes, bytearray, memoryview)):
        raise KeyConfigurationError("The AES key must be bytes.")
    key_bytes = bytes(key)
    if len(key_bytes) != KEY_BYTES:
        raise KeyConfigurationError(
            f"The AES key must be exactly {KEY_BYTES} bytes (256 bits)."
        )
    return key_bytes


def generate_key() -> str:
    """Generate a fresh URL-safe Base64 encoded 256-bit key."""
    return base64.urlsafe_b64encode(secrets.token_bytes(KEY_BYTES)).decode("ascii")


def key_fingerprint(key: bytes | bytearray | memoryview) -> str:
    """Return a short, non-secret SHA-256 fingerprint for operator checks."""
    digest = hashlib.sha256(validate_key(key)).hexdigest()
    return digest[:12]


def encrypt_message(
    data: bytes,
    key: bytes | None = None,
) -> bytes:
    """Encrypt *data* with AES-256-GCM.

    A fresh cryptographically random 12-byte nonce is generated for every
    call.  The returned bytes are ``nonce || ciphertext || tag``.

    Args:
        data: Plaintext application bytes.
        key: Optional 32-byte key.  When omitted, the configured
            ``VERITAG_KEY`` is loaded.

    Returns:
        The authenticated encrypted payload.

    Raises:
        KeyConfigurationError: If no valid key is configured.
        TypeError: If *data* is not bytes-like.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("Messages must be bytes-like objects.")

    key_bytes = load_key() if key is None else validate_key(key)
    nonce = secrets.token_bytes(NONCE_BYTES)
    ciphertext = AESGCM(key_bytes).encrypt(nonce, bytes(data), PROTOCOL_AAD)
    return nonce + ciphertext


def decrypt_message(
    data: bytes,
    key: bytes | None = None,
) -> bytes:
    """Authenticate and decrypt an AES-256-GCM payload.

    Args:
        data: ``nonce || ciphertext || tag`` bytes.
        key: Optional 32-byte key.  When omitted, the configured
            ``VERITAG_KEY`` is loaded.

    Returns:
        The authenticated plaintext bytes.

    Raises:
        KeyConfigurationError: If no valid key is configured.
        DecryptionError: If the payload is truncated, malformed, was encrypted
            with a different key, or fails GCM authentication.
        TypeError: If *data* is not bytes-like.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("Messages must be bytes-like objects.")

    payload = bytes(data)
    if len(payload) < NONCE_BYTES + TAG_BYTES:
        raise DecryptionError(
            "Encrypted message is truncated: expected a 12-byte nonce and "
            "a 16-byte authentication tag."
        )

    key_bytes = load_key() if key is None else validate_key(key)
    nonce = payload[:NONCE_BYTES]
    ciphertext = payload[NONCE_BYTES:]

    try:
        return AESGCM(key_bytes).decrypt(nonce, ciphertext, PROTOCOL_AAD)
    except InvalidTag as exc:
        raise DecryptionError(
            "Message authentication failed: the key is wrong or the "
            "encrypted payload was modified."
        ) from exc
    except Exception as exc:  # Defensive: backend/cryptography failures.
        raise DecryptionError("Could not decrypt the encrypted message.") from exc
