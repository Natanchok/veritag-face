"""Protocol frame tests: mandatory encryption and rejection of plaintext."""

from __future__ import annotations

import json
import socket
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from crypto import decode_key, encrypt_message, generate_key  # noqa: E402
from protocol import (  # noqa: E402
    PROTOCOL_VERSION,
    KeyConfigurationError,
    ProtocolError,
    ProtocolHandler,
)


def recv_exact(sock: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def recv_raw_frame(sock: socket.socket) -> bytes:
    header = recv_exact(sock, 4)
    (length,) = struct.unpack("!I", header)
    return header + recv_exact(sock, length)


class ProtocolEncryptionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.key = decode_key(generate_key())
        self.handler = ProtocolHandler(self.key)

    def test_wire_frame_is_encrypted_and_has_version(self) -> None:
        message = {"action": "hello", "role": "launcher"}
        client, peer = socket.socketpair()
        try:
            self.handler.send(client, message)
            raw = recv_raw_frame(peer)
        finally:
            client.close()
            peer.close()

        plaintext = json.dumps(message, separators=(",", ":")).encode("utf-8")
        self.assertNotIn(plaintext, raw)
        self.assertNotIn(b'"action"', raw)
        (length,) = struct.unpack("!I", raw[:4])
        self.assertEqual(length, len(raw) - 4)
        self.assertEqual(raw[4], PROTOCOL_VERSION)

    def test_tampered_ciphertext_is_rejected(self) -> None:
        plaintext = b'{"action":"hello"}'
        encrypted = bytearray(encrypt_message(plaintext, self.key))
        encrypted[-1] ^= 0x01
        body = bytes((PROTOCOL_VERSION,)) + bytes(encrypted)
        frame = struct.pack("!I", len(body)) + body

        client, peer = socket.socketpair()
        try:
            peer.sendall(frame)
            with self.assertRaises(ProtocolError):
                self.handler.recv(client)
        finally:
            client.close()
            peer.close()

    def test_plaintext_json_frame_is_rejected(self) -> None:
        plaintext = b'{"action":"hello","role":"launcher"}'
        frame = struct.pack("!I", len(plaintext)) + plaintext
        client, peer = socket.socketpair()
        try:
            peer.sendall(frame)
            with self.assertRaises(ProtocolError):
                self.handler.recv(client)
        finally:
            client.close()
            peer.close()

    def test_old_plaintext_flag_frame_is_rejected(self) -> None:
        plaintext = b'{"action":"hello"}'
        body = b"\x00" + plaintext
        frame = struct.pack("!I", len(body)) + body
        client, peer = socket.socketpair()
        try:
            peer.sendall(frame)
            with self.assertRaises(ProtocolError):
                self.handler.recv(client)
        finally:
            client.close()
            peer.close()

    def test_unsupported_protocol_version_is_rejected(self) -> None:
        body = bytes((PROTOCOL_VERSION + 1,)) + b"\x00" * 28
        frame = struct.pack("!I", len(body)) + body
        client, peer = socket.socketpair()
        try:
            peer.sendall(frame)
            with self.assertRaises(ProtocolError):
                self.handler.recv(client)
        finally:
            client.close()
            peer.close()

    def test_invalid_frame_length_is_rejected(self) -> None:
        client, peer = socket.socketpair()
        try:
            peer.sendall(struct.pack("!I", 0))
            with self.assertRaises(ProtocolError):
                self.handler.recv(client)
        finally:
            client.close()
            peer.close()

    def test_truncated_frame_raises_connection_error(self) -> None:
        client, peer = socket.socketpair()
        try:
            peer.sendall(struct.pack("!I", 29) + b"\x02\x00\x00")
            peer.shutdown(socket.SHUT_WR)
            with self.assertRaises(ConnectionError):
                self.handler.recv(client)
        finally:
            client.close()
            peer.close()

    def test_handler_requires_a_valid_key(self) -> None:
        for invalid in (None, b"", b"x" * 16, b"x" * 24):
            with self.subTest(invalid=invalid):
                with self.assertRaises(KeyConfigurationError):
                    ProtocolHandler(invalid)  # type: ignore[arg-type]

    def test_handler_refuses_to_start_without_environment_key(self) -> None:
        from unittest import mock

        import os

        with mock.patch.dict(os.environ, {"VERITAG_KEY": ""}, clear=False):
            with self.assertRaises(KeyConfigurationError):
                ProtocolHandler.from_env(env_file="/nonexistent/veritag.env")


if __name__ == "__main__":
    unittest.main()
