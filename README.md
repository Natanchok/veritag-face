# VeriTag Face

Python computer-vision access-control demo: a webcam recognises a registered
face, an AprilTag supplies a second factor, and a TCP server verifies that the
face ID and tag ID match. The server owns the SQLite database and the face
models; the client machine runs the launcher and camera UI.

Built with OpenCV (YuNet face detection, SFace face recognition, AprilTag
detection via the contrib ArUco module), SQLite3, TCP sockets, threading and
**mandatory AES-256-GCM authenticated encryption**.

## Project structure

| File | Responsibility |
| --- | --- |
| `src/crypto.py` | Mandatory AES-256-GCM, key loading, key validation |
| `src/protocol.py` | Versioned, length-prefixed, always-encrypted frames and `ProtocolHandler` |
| `src/database.py` | Thread-safe, fully parameterised SQLite access via `DatabaseHandler` |
| `src/vision.py` | `CameraHandler`, `FaceDetector`, `FaceRecognizer`, `ArUcoDetector` |
| `src/server.py` | Multi-threaded TCP server and request handlers |
| `src/combined.py` | Camera loop: recognise face, detect AprilTag, verify login |
| `src/interface.py` | Tkinter launcher: login and account registration |
| `src/client.py` | Connects to the server and opens the launcher |
| `scripts/generate_key.py` | Generates the shared key and writes a private `.env` |
| `tests/` | Encryption, protocol and client/server integration tests |

## Install

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

`opencv-contrib-python` is required because `cv2.aruco` and the AprilTag
dictionaries are not included in the plain `opencv-python` wheel. The
`cryptography` package supplies AES-256-GCM.

The YuNet and SFace models must exist at `models/yunet.onnx` and
`models/sface.onnx`.

## Generate the shared key (required)

Encryption is mandatory, so **the server and every client must have the same
`VERITAG_KEY` before they start**. Generate it once:

```bash
python scripts/generate_key.py
```

This creates `.env` in the project root with a cryptographically random
256-bit key encoded as URL-safe Base64 and sets owner-only permissions
(`0600`). It refuses to overwrite an existing key unless you pass `--force`:

```bash
python scripts/generate_key.py --force
```

The script never prints the secret. It prints a short SHA-256 **fingerprint**
that is safe to compare between machines to confirm they use the same key.

To use the same key on another machine, transfer `.env` through a secure
channel (for example a password manager or an encrypted file transfer). Do not
email, chat or commit the real key. If the key is pre-exported, it overrides
`.env`.

`.env.example` is a safe placeholder template; `.env` is ignored by Git.

## Run

Start the server in one terminal:

```bash
.venv/bin/python src/server.py
```

Start the client in another terminal (using the **same** `.env` or the same
`VERITAG_KEY`):

```bash
.venv/bin/python src/client.py
```

Or in VS Code, choose **Run VeriTag (Server + Client)** in the Run and Debug
panel and press Run. Press `q` in the camera window to cancel; after a
successful login, close the success window to open the FTC trajectory drawing
screen.

Register a user from the launcher's **Register Account** screen. The ID must
be the same integer encoded in that user's AprilTag.

The drawing screen shows a list of users currently active on the server on
the left and an editable field on the right. A session starts when a user
verifies successfully, stays alive while the drawing screen sends heartbeats,
and ends on **Back**, app close, or after `VERITAG_ACTIVE_TIMEOUT` seconds.

### Shared drawing

The drawing board is shared: when one signed-in user draws, every other
drawing screen receives the same strokes. The server owns the board in memory
and assigns a version to every change; each client polls for new versions and
re-renders the board. Coordinates are normalised to the field image, so the
trajectory lines up even when clients have different window sizes.

**Undo** removes the most recent stroke for everyone, and **Clear** wipes the
board for everyone. The board survives sign-outs but is cleared when the server
restarts. Stroke batches are sent by a background thread, so drawing stays
responsive. `VERITAG_DRAW_POLL_MS` controls how quickly other clients see new
strokes (default `150` ms).

## Encryption architecture (mandatory)

There is no plaintext mode and no setting that turns encryption off.

1. **Shared key** — one 256-bit secret is generated with
   `secrets.token_bytes(32)` (the operating system CSPRNG). It is Base64
   encoded and stored in `.env` as `VERITAG_KEY`. `src/crypto.py` loads and
   validates it; `ProtocolHandler` cannot be constructed without a valid key.
2. **Every message is encrypted** — client requests, server responses,
   authentication/registration data, face embeddings, heartbeats and drawing
   updates all pass through `ProtocolHandler.send`/`recv`. The JSON plaintext
   never reaches the socket.
3. **AES-256-GCM** — `encrypt_message` uses a fresh random 12-byte nonce for
   every message. The GCM authentication tag (16 bytes) detects any modified
   nonce, ciphertext or tag. `decrypt_message` verifies the tag before any
   JSON is parsed or any request is dispatched.
4. **Framing** — TCP needs message boundaries. The wire frame is:

   ```text
   +---------------+---------+----------------+---------------------------+
   | 4-byte length | version | 12-byte nonce  | ciphertext + 16-byte tag  |
   +---------------+---------+----------------+---------------------------+
   ```

   `length` is big-endian and counts the version byte plus the encrypted
   payload. The current protocol version is `2`; old plaintext/encrypted
   formats use a different version or fail length/authentication checks and
   are rejected.
5. **Fail closed** — a missing/invalid key stops startup. A bad length,
   unsupported version, truncated payload, wrong key or invalid authentication
   tag raises `ProtocolError`; the server logs it and closes that connection
   immediately without processing any unauthenticated data. The client never
   retries with plaintext.

The `cryptography` implementation produces `nonce || ciphertext + tag`, which
is the binary format documented above. The secret key is never logged or
included in error text.

## Tests

Run the encryption, protocol and integration tests with the standard library:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

They verify round-tripping, nonce freshness, plaintext invisibility, tampered
ciphertext/nonce/tag rejection, wrong-key rejection, missing/invalid key
handling, plaintext-frame rejection, and real client/server message exchange.

## Environment variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `VERITAG_HOST` | `0.0.0.0` (server), `127.0.0.1` (client) | Bind/connect address |
| `VERITAG_PORT` | `5000` | TCP port |
| `VERITAG_KEY` | **required** | Shared Base64/URL-safe-Base64 256-bit AES key; also loaded from `.env` |
| `VERITAG_DB` | `data/veritag.db` | Server database path |
| `VERITAG_CLIENT_TIMEOUT` | `120` | Idle client timeout in seconds |
| `VERITAG_ACTIVE_TIMEOUT` | `300` | How long a login stays "active" without a heartbeat |
| `VERITAG_DRAW_POLL_MS` | `150` | How often a client checks for shared drawing updates |
| `VERITAG_LOG_LEVEL` | `INFO` | Server log level |

## Security design

- **Mandatory transport encryption**: AES-256-GCM with a fresh 96-bit nonce
  per message and a 128-bit authentication tag. No plaintext fallback exists
  in the application protocol.
- **Key hygiene**: key generated from a CSPRNG, stored in ignored `.env` with
  owner-only permissions, never hard-coded, never logged, never committed.
- **SQL injection**: every statement in `database.py` uses `?` placeholders;
  no user input is formatted into SQL text. `sqlite3.Row` is used for safe
  column access.
- **Malformed frames**: `ProtocolHandler.recv` validates the length prefix
  (`29..64 MiB` for the encrypted minimum), protocol version, nonce/tag
  length and JSON type, and converts every parsing failure into
  `ProtocolError`.
- **Broken clients**: `handle_client` catches `ProtocolError`,
  `ConnectionResetError`, `BrokenPipeError`, `ConnectionError`, timeouts and
  generic `OSError`. Only that client's daemon thread ends; the accept loop
  and other clients keep running. `SO_REUSEADDR` is enabled.
- **Audit log**: successful logins, denials and registrations are written to
  the `logs` table and can be read with `DatabaseHandler.get_logs()`.
  Deleting an account keeps its history by default and appends a
  `user_deleted` event; pass `purge_logs=True` to erase it.
- **Upload limits**: registration photos are capped at 8 MiB, names at 100
  characters, and only `.jpg`, `.jpeg` and `.png` filenames are accepted.

> **Warning:** the shared key authenticates every message. Anyone who obtains
> it can impersonate a client or server. Distribute it only through a secure
> channel, restrict access to `.env`, and never commit the real key to GitHub
> or paste it into logs/issues. Rotate the key with
> `python scripts/generate_key.py --force` and update every client and the
> server together.

This is a school demonstration project, not a production authentication
system. A real deployment would add TLS or Noise for forward secrecy and
endpoint identity, OS keyring/HSM storage, rate limiting, liveness detection
and a stronger enrolment policy.

## Database

`DatabaseHandler` creates both tables on first use:

- `users`: `id`, `name`, `photo_path`, `embedding` (raw `float32` BLOB),
  `registered_at`.
- `logs`: `id`, `user_id`, `event`, `details`, `created_at`.

Useful helpers: `add_user`, `add_embedding`, `user_exists`, `get_user`,
`get_users`, `verify_credentials`, `add_log`, `get_logs`, `delete_user`.

## Troubleshooting

- **`VERITAG_KEY is not set` / `Encryption configuration error`**: run
  `python scripts/generate_key.py` in the project root, or export the same
  `VERITAG_KEY` in both terminals. Do not fall back to plaintext; there is no
  plaintext mode.
- **`must decode to exactly 32 bytes` / `not valid Base64`**: the key is
  malformed. Generate a new one with
  `python scripts/generate_key.py --force` and copy it securely to every
  machine.
- **`Message authentication failed` / connection closes immediately after
  connect**: the client and server keys differ, or traffic was altered. Compare
  the safe key fingerprint printed by `scripts/generate_key.py`, make sure no
  stale `VERITAG_KEY` is exported, and restart both ends.
- **`Unsupported protocol version`**: an old client/server (plaintext-era
  code) tried to connect. Update both ends; mixed encrypted/plaintext
  deployments are intentionally unsupported.
- **`Encrypted message is truncated` / `Invalid frame length`**: corrupted or
  incomplete TCP data was received. The connection is closed and must be
  retried with a fresh connection; partial data is never processed.
- **`No camera returned a frame`**: close other apps using the camera and
  check that `/dev/video*` is accessible. The working index is cached in
  `data/.camera_index`.
- **`cv2.aruco is missing`**: install `opencv-contrib-python`, not only
  `opencv-python`.
