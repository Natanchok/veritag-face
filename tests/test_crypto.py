"""Unit tests for mandatory AES-256-GCM encryption and key loading."""

from __future__ import annotations

import base64
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from crypto import (  # noqa: E402
    KEY_BYTES,
    NONCE_BYTES,
    DecryptionError,
    KeyConfigurationError,
    decode_key,
    decrypt_message,
    encrypt_message,
    generate_key,
    load_key,
    validate_key,
)


class CryptoRoundTripTests(unittest.TestCase):
    def setUp(self) -> None:
        self.key = decode_key(generate_key())

    def test_message_can_be_encrypted_and_decrypted(self) -> None:
        plaintext = b'{"action":"hello","role":"launcher"}'
        encrypted = encrypt_message(plaintext, self.key)
        self.assertEqual(decrypt_message(encrypted, self.key), plaintext)

    def test_encrypted_payload_does_not_contain_plaintext(self) -> None:
        plaintext = b"TOP SECRET authentication payload"
        encrypted = encrypt_message(plaintext, self.key)
        self.assertNotIn(plaintext, encrypted)
        self.assertGreaterEqual(len(encrypted), NONCE_BYTES + 16)

    def test_every_message_uses_a_fresh_nonce(self) -> None:
        plaintext = b"same message"
        first = encrypt_message(plaintext, self.key)
        second = encrypt_message(plaintext, self.key)
        self.assertNotEqual(first[:NONCE_BYTES], second[:NONCE_BYTES])
        self.assertNotEqual(first, second)

    def test_modified_ciphertext_fails_authentication(self) -> None:
        encrypted = bytearray(encrypt_message(b"secret", self.key))
        encrypted[-1] ^= 0x01
        with self.assertRaises(DecryptionError):
            decrypt_message(bytes(encrypted), self.key)

    def test_modified_nonce_fails_authentication(self) -> None:
        encrypted = bytearray(encrypt_message(b"secret", self.key))
        encrypted[0] ^= 0x01
        with self.assertRaises(DecryptionError):
            decrypt_message(bytes(encrypted), self.key)

    def test_different_key_fails_authentication(self) -> None:
        other_key = decode_key(generate_key())
        encrypted = encrypt_message(b"secret", self.key)
        with self.assertRaises(DecryptionError):
            decrypt_message(encrypted, other_key)

    def test_truncated_payload_is_rejected(self) -> None:
        encrypted = encrypt_message(b"secret", self.key)
        with self.assertRaises(DecryptionError):
            decrypt_message(encrypted[: NONCE_BYTES + 15], self.key)

    def test_wrong_key_length_is_rejected(self) -> None:
        with self.assertRaises(KeyConfigurationError):
            validate_key(b"x" * 16)
        with self.assertRaises(KeyConfigurationError):
            validate_key(b"x" * 24)
        self.assertEqual(len(validate_key(b"x" * 32)), 32)


class KeyManagementTests(unittest.TestCase):
    def test_generated_key_is_32_bytes_and_base64(self) -> None:
        encoded = generate_key()
        self.assertEqual(len(validate_key(decode_key(encoded))), KEY_BYTES)
        self.assertEqual(len(base64.urlsafe_b64decode(encoded)), KEY_BYTES)

    def test_missing_key_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            missing_env = Path(directory) / "missing.env"
            with mock.patch.dict(os.environ, {"VERITAG_KEY": ""}, clear=False):
                with self.assertRaises(KeyConfigurationError):
                    load_key(env_file=missing_env)

    def test_invalid_keys_are_rejected(self) -> None:
        invalid_values = [
            "not base64!",
            base64.b64encode(b"too short").decode("ascii"),
            base64.b64encode(b"x" * 48).decode("ascii"),
            "a" * 64,  # hex-like value that decodes to 48 bytes
        ]
        for value in invalid_values:
            with self.subTest(value=value):
                with self.assertRaises(KeyConfigurationError):
                    decode_key(value)

    def test_key_can_be_loaded_from_env_file(self) -> None:
        encoded = generate_key()
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text(
                f"# generated in a test\nVERITAG_KEY={encoded}\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"VERITAG_KEY": ""}, clear=False):
                self.assertEqual(load_key(env_file=env_file), decode_key(encoded))

    def test_existing_environment_wins_over_env_file(self) -> None:
        file_key = generate_key()
        env_key = generate_key()
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text(f"VERITAG_KEY={file_key}\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"VERITAG_KEY": env_key}, clear=False):
                self.assertEqual(load_key(env_file=env_file), decode_key(env_key))


if __name__ == "__main__":
    unittest.main()
