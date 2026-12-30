"""Integration tests: real server handlers over encrypted TCP-style sockets."""

from __future__ import annotations

import socket
import struct
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import server  # noqa: E402
from crypto import decode_key, generate_key  # noqa: E402
from protocol import ProtocolError, ProtocolHandler  # noqa: E402


class ServerEncryptionIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.key = decode_key(generate_key())
        self.server_handler = ProtocolHandler(self.key)
        self.client_handler = ProtocolHandler(self.key)

    def _start_server(self, server_socket: socket.socket) -> tuple[threading.Thread, list[BaseException]]:
        errors: list[BaseException] = []

        def serve() -> None:
            try:
                server.handle_client(
                    server_socket,
                    ("test-client", 0),
                    self.server_handler,
                )
            except BaseException as exc:  # pragma: no cover - diagnostic
                errors.append(exc)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        return thread, errors

    def test_client_and_server_exchange_encrypted_messages(self) -> None:
        client_socket, server_socket = socket.socketpair()
        thread, errors = self._start_server(server_socket)
        try:
            with client_socket:
                client_socket.settimeout(3)
                self.client_handler.send(
                    client_socket,
                    {"action": "hello", "role": "launcher"},
                )
                response = self.client_handler.recv(client_socket)
        finally:
            client_socket.close()
        thread.join(timeout=3)

        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(response, {"ok": True, "command": "open_interface"})

    def test_multiple_clients_can_use_the_same_key(self) -> None:
        threads: list[threading.Thread] = []
        pairs: list[tuple[socket.socket, socket.socket]] = []
        errors: list[BaseException] = []

        for _ in range(3):
            client_socket, server_socket = socket.socketpair()
            thread, pair_errors = self._start_server(server_socket)
            threads.append(thread)
            errors.extend(pair_errors)
            pairs.append((client_socket, server_socket))

        try:
            for client_socket, _ in pairs:
                with client_socket:
                    client_socket.settimeout(3)
                    self.client_handler.send(
                        client_socket,
                        {"action": "hello", "role": "launcher"},
                    )
                    response = self.client_handler.recv(client_socket)
                    self.assertEqual(
                        response,
                        {"ok": True, "command": "open_interface"},
                    )
        finally:
            for client_socket, _server_socket in pairs:
                client_socket.close()

        for thread in threads:
            thread.join(timeout=3)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_plaintext_client_is_disconnected_without_processing(self) -> None:
        client_socket, server_socket = socket.socketpair()
        thread, errors = self._start_server(server_socket)
        try:
            with client_socket:
                client_socket.settimeout(3)
                plaintext = b'{"action":"hello"}'
                frame = struct.pack("!I", len(plaintext)) + plaintext
                client_socket.sendall(frame)
                try:
                    self.assertEqual(client_socket.recv(1), b"")
                except ConnectionResetError:
                    # Either a clean EOF or a TCP reset is acceptable proof
                    # that the server closed the unencrypted connection.
                    pass
        finally:
            client_socket.close()
        thread.join(timeout=3)

        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_client_with_wrong_key_is_disconnected(self) -> None:
        wrong_handler = ProtocolHandler(decode_key(generate_key()))
        client_socket, server_socket = socket.socketpair()
        thread, errors = self._start_server(server_socket)
        try:
            with client_socket:
                client_socket.settimeout(3)
                wrong_handler.send(client_socket, {"action": "hello"})
                with self.assertRaises((ProtocolError, ConnectionError, OSError)):
                    wrong_handler.recv(client_socket)
        finally:
            client_socket.close()
        thread.join(timeout=3)

        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
