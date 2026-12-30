"""Mandatory AES-256-GCM encrypted message protocol.

Wire format (integers are big-endian)::

    +---------------+---------+----------------+---------------------------+
    | 4-byte length | version | 12-byte nonce  | ciphertext + 16-byte tag  |
    +---------------+---------+----------------+---------------------------+

``length`` counts the version byte and the encrypted payload.  ``version`` is
currently ``2``.  Every frame is encrypted with AES-256-GCM; there is no
plaintext frame flag and no configuration option that disables encryption.

The key is loaded from ``VERITAG_KEY`` (or the project ``.env`` file) when a
:class:`ProtocolHandler` is created.  A missing or invalid key raises
:class:`crypto.KeyConfigurationError`, so the application refuses to start
instead of silently falling back to plaintext.

All framing or decryption failures are converted to :class:`ProtocolError`.
Callers (for example the server worker threads) catch that single exception
and close only the affected connection.
"""

from __future__ import annotations

import json
import socket
import struct
import threading
from collections.abc import Mapping
from typing import Any, Final

from crypto import (
    NONCE_BYTES,
    TAG_BYTES,
    CryptoError,
    KeyConfigurationError,
    decrypt_message,
    encrypt_message,
    load_key,
    validate_key,
)

MAX_MESSAGE_BYTES: Final = 64 * 1024 * 1024
PROTOCOL_VERSION: Final = 2
_MIN_FRAME_BODY: Final = 1 + NONCE_BYTES + TAG_BYTES


class ProtocolError(Exception):
    """Raised when a frame is malformed, too large, or cannot be decrypted."""


class ProtocolHandler:
    """Encode and decode mandatory AES-256-GCM VeriTag frames.

    Args:
        key: A raw 32-byte AES-256 key.  There is no plaintext mode.
        timeout: Optional socket timeout applied by :meth:`request` only.
    """

    def __init__(
        self,
        key: bytes,
        *,
        timeout: float | None = None,
    ) -> None:
        """Create a handler using *key*; the key must be exactly 32 bytes."""
        try:
            self._key = validate_key(key)
        except CryptoError as exc:
            raise KeyConfigurationError(str(exc)) from exc
        self._timeout = timeout

    @classmethod
    def from_env(
        cls,
        variable: str = "VERITAG_KEY",
        *,
        env_file: str | None = None,
    ) -> "ProtocolHandler":
        """Build a mandatory encrypted handler from the environment.

        Args:
            variable: Environment variable that holds the encoded key.
            env_file: Optional explicit ``.env`` path, used by tests.

        Returns:
            A handler configured with the shared 256-bit key.

        Raises:
            KeyConfigurationError: If the key is missing or invalid.
        """
        return cls(load_key(variable, env_file=env_file))

    @property
    def encrypted(self) -> bool:
        """Encryption is mandatory, so this is always ``True``."""
        return True

    def send(self, sock: socket.socket, message: Mapping[str, Any]) -> None:
        """Serialise, encrypt and write one frame to *sock*.

        Args:
            sock: Connected stream socket.
            message: JSON-serialisable mapping.

        Raises:
            ProtocolError: If the message cannot be serialised, encrypted or
                is too big.
            OSError: If the socket write fails.
        """
        try:
            document = dict(message)
            plaintext = json.dumps(document, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise ProtocolError("Message is not JSON serialisable") from exc

        try:
            encrypted_payload = encrypt_message(plaintext, self._key)
        except CryptoError as exc:
            raise ProtocolError(f"Could not encrypt message: {exc}") from exc

        body = bytes((PROTOCOL_VERSION,)) + encrypted_payload
        if len(body) > MAX_MESSAGE_BYTES:
            raise ProtocolError("Message too large")

        sock.sendall(struct.pack("!I", len(body)) + body)

    def recv(self, sock: socket.socket) -> dict[str, Any]:
        """Read, authenticate and decode one frame from *sock*.

        Args:
            sock: Connected stream socket.

        Returns:
            The decoded JSON object.

        Raises:
            ProtocolError: If the frame is malformed, oversized, uses an
                unsupported protocol version, or cannot be authenticated.
            ConnectionError: If the peer closes the connection mid-frame.
            OSError: If the socket read fails.
        """
        header = self._recv_exact(sock, 4)
        try:
            (frame_length,) = struct.unpack("!I", header)
        except struct.error as exc:  # pragma: no cover - defensive
            raise ProtocolError("Invalid frame header") from exc

        if frame_length < _MIN_FRAME_BODY or frame_length > MAX_MESSAGE_BYTES:
            raise ProtocolError(f"Invalid frame length: {frame_length}")

        body = self._recv_exact(sock, frame_length)
        version = body[0]
        if version != PROTOCOL_VERSION:
            raise ProtocolError(f"Unsupported protocol version: {version}")

        try:
            plaintext = decrypt_message(body[1:], self._key)
        except CryptoError as exc:
            raise ProtocolError(f"Encrypted frame rejected: {exc}") from exc

        try:
            message = json.loads(plaintext.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProtocolError("Frame does not contain valid JSON") from exc

        if not isinstance(message, dict):
            raise ProtocolError("Frame payload must be a JSON object")
        return message

    @staticmethod
    def _recv_exact(sock: socket.socket, size: int) -> bytes:
        """Read exactly *size* bytes or raise a connection error."""
        chunks: list[bytes] = []
        remaining = size
        while remaining > 0:
            try:
                chunk = sock.recv(remaining)
            except TimeoutError as exc:
                raise ConnectionError(
                    "Connection timed out while receiving a frame"
                ) from exc
            if not chunk:
                raise ConnectionError("Connection closed while receiving a frame")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def request(
        self,
        host: str,
        port: int,
        message: Mapping[str, Any],
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        """Open a short-lived connection, send one encrypted request and reply.

        Args:
            host: Server hostname or IP address.
            port: Server TCP port.
            message: Request payload.
            timeout: Connection and read timeout in seconds.

        Returns:
            The server's decoded response.
        """
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            self.send(sock, message)
            return self.recv(sock)


_default_handler: ProtocolHandler | None = None
_default_handler_lock = threading.Lock()


def get_default_handler() -> ProtocolHandler:
    """Return the process-wide mandatory encryption handler.

    Raises:
        KeyConfigurationError: If ``VERITAG_KEY`` is missing or invalid.
    """
    global _default_handler
    if _default_handler is None:
        with _default_handler_lock:
            if _default_handler is None:
                _default_handler = ProtocolHandler.from_env()
    return _default_handler


def reset_default_handler() -> None:
    """Forget the cached handler (used by tests after changing ``VERITAG_KEY``)."""
    global _default_handler
    with _default_handler_lock:
        _default_handler = None


def send_message(sock: socket.socket, message: Mapping[str, Any]) -> None:
    """Send one encrypted message using the process-wide handler."""
    get_default_handler().send(sock, message)


def recv_message(sock: socket.socket) -> dict[str, Any]:
    """Receive and decrypt one message using the process-wide handler."""
    return get_default_handler().recv(sock)


def request(
    host: str,
    port: int,
    message: Mapping[str, Any],
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Send one encrypted request using the process-wide handler."""
    return get_default_handler().request(host, port, message, timeout=timeout)
