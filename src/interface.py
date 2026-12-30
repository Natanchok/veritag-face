import base64
import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import filedialog, font as tkfont

from crypto import CryptoError
from protocol import get_default_handler, request

# --- Configuration & Paths ---
BASE_DIR = Path(__file__).parent.resolve()
ROOT = BASE_DIR.parent
COMBINED_SCRIPT = BASE_DIR / "combined.py"
FIELD_IMAGE = ROOT / "data" / "Field.png"

HOST = os.environ.get("VERITAG_HOST", "127.0.0.1")
PORT = int(os.environ.get("VERITAG_PORT", "5000"))
try:
    DRAW_POLL_MS = max(50, int(os.environ.get("VERITAG_DRAW_POLL_MS", "150")))
except ValueError:
    DRAW_POLL_MS = 150

if sys.platform == "win32":
    VENV_PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
else:
    VENV_PYTHON = ROOT / ".venv" / "bin" / "python"

ALLOWED_PHOTO_SUFFIXES = {".jpg", ".jpeg", ".png"}
AUTH_PREFIX = "VERITAG_AUTH:"


def parse_auth_line(line: str) -> dict[str, object] | None:
    """Extract the authenticated user from a combined.py stdout line."""
    if not line.startswith(AUTH_PREFIX):
        return None
    try:
        payload = json.loads(line[len(AUTH_PREFIX):])
        user_id = int(payload["id"])
        name = str(payload["name"]).strip()
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None
    return {"id": user_id, "name": name} if name else None


# --- Palette ---
BG = "#0d0f14"
CARD = "#161a22"
BORDER = "#242a36"
TEXT = "#f3f5f8"
MUTED = "#7a8497"
ACCENT = "#e63946"
ACCENT_HOVER = "#f04d5a"
ACCENT_PRESS = "#c92f3d"
GHOST = "#222834"
GHOST_HOVER = "#2d3442"
GHOST_PRESS = "#1b202a"
SUCCESS = "#3ddc84"


# --- Server registration ---
def register_user(user_id, name, source_photo):
    """Send a registration request to the server (which owns the database)."""
    source = Path(source_photo)
    if user_id <= 0:
        return False, "ID must be a positive integer."
    if not name:
        return False, "Name is required."
    if not source.is_file():
        return False, "Please choose a photo."
    if source.suffix.lower() not in ALLOWED_PHOTO_SUFFIXES:
        return False, "Please choose a JPG or PNG photo."

    try:
        photo_b64 = base64.b64encode(source.read_bytes()).decode("ascii")
        response = request(HOST, PORT, {
            "action": "register",
            "id": user_id,
            "name": name,
            "filename": source.name,
            "photo": photo_b64,
        })
    except Exception as exc:
        return False, f"Could not reach server: {exc}"

    return bool(response.get("ok")), response.get("message", "Registration failed.")


# --- Helpers ---
def pick_font(*choices, fallback="TkDefaultFont"):
    available = set(tkfont.families())
    for name in choices:
        if name in available:
            return name
    return fallback


def round_rect(canvas, x1, y1, x2, y2, radius, **kwargs):
    points = [
        x1 + radius, y1,
        x2 - radius, y1,
        x2, y1,
        x2, y1 + radius,
        x2, y2 - radius,
        x2, y2,
        x2 - radius, y2,
        x1 + radius, y2,
        x1, y2,
        x1, y2 - radius,
        x1, y1 + radius,
        x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **kwargs)


class RoundedButton(tk.Canvas):
    def __init__(self, parent, text, command, width=170, height=44,
                 fill=ACCENT, hover=ACCENT_HOVER, press=ACCENT_PRESS,
                 fg="#ffffff", bg=CARD, font=None, radius=12):
        super().__init__(parent, width=width, height=height,
                         bg=bg, highlightthickness=0, bd=0)
        self.command = command
        self.fill = fill
        self.hover = hover
        self.press = press
        self._inside = False

        self.configure(cursor="hand2")
        self._rect = round_rect(self, 1, 1, width - 1, height - 1, radius, fill=fill, outline="")
        self._label = self.create_text(width / 2, height / 2, text=text,
                                       fill=fg, font=font)

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    def _paint(self, color):
        self.itemconfigure(self._rect, fill=color)

    def _on_enter(self, _):
        self._inside = True
        self._paint(self.hover)

    def _on_leave(self, _):
        self._inside = False
        self._paint(self.fill)

    def _on_press(self, _):
        self._paint(self.press)

    def _on_release(self, event):
        if self._inside and self.command:
            self._paint(self.hover)
            self.command()


def launch_script(status_var):
    python_exe = str(VENV_PYTHON) if VENV_PYTHON.is_file() else sys.executable
    try:
        process = subprocess.Popen(
            [python_exe, str(COMBINED_SCRIPT)],
            cwd=str(COMBINED_SCRIPT.parent),
            stdout=subprocess.PIPE,
            bufsize=1,
            text=True,
        )
    except Exception as e:
        status_var.set("Failed to launch combined.py")
        print(f"Error launching script: {e}")
        return None, None

    # combined.py prints progress for every frame, so drain its stdout in a
    # thread; an unread pipe would eventually block the camera process.
    auth = {"user": None}

    def read_output():
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="")
            parsed = parse_auth_line(line.strip())
            if parsed is not None:
                auth["user"] = parsed

    threading.Thread(target=read_output, name="veritag-stdout", daemon=True).start()

    status_var.set("Running combined.py")
    print(f"Launched {COMBINED_SCRIPT.name} successfully.")
    return process, auth


def main():
    try:
        get_default_handler()
    except CryptoError as exc:
        print(f"Encryption configuration error: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    root = tk.Tk()
    root.title("VeriTag Face")
    root.configure(bg=BG)

    # Arch / tiling WM fix: float instead of tiling.
    try:
        root.attributes("-type", "dialog")
    except Exception:
        pass

    def toggle_fullscreen(_=None):
        root.attributes("-fullscreen", not root.attributes("-fullscreen"))

    root.attributes("-fullscreen", True)

    ui_font = pick_font("Inter", "Segoe UI", "Helvetica Neue", "Helvetica", "DejaVu Sans")
    mono_font = pick_font("JetBrains Mono", "SF Mono", "Consolas", "DejaVu Sans Mono")

    # Backdrop canvas so the card can have rounded corners and scale to any screen.
    canvas = tk.Canvas(root, bg=BG, highlightthickness=0)
    canvas.pack(fill="both", expand=True)

    content = tk.Frame(canvas, bg=CARD)

    def make_screen():
        frame = tk.Frame(content, bg=CARD)
        frame.place(relwidth=1, relheight=1)
        return frame

    def show(frame):
        frame.tkraise()

    def build_header(parent, title_text, on_back=None):
        header = tk.Frame(parent, bg=CARD)
        header.pack(fill="x")

        accent = tk.Canvas(header, width=4, height=32, bg=CARD, highlightthickness=0)
        accent.create_rectangle(0, 0, 4, 32, fill=ACCENT, outline="")
        accent.pack(side="left", padx=(0, 14))

        tk.Label(header, text=title_text, font=(ui_font, 26, "bold"),
                 bg=CARD, fg=TEXT).pack(side="left")

        if on_back is not None:
            back = RoundedButton(
                header, "Back", on_back,
                width=96, height=36, radius=10,
                fill=GHOST, hover=GHOST_HOVER, press=GHOST_PRESS,
                fg=TEXT, font=(ui_font, 10, "bold"),
            )
            back.pack(side="right")
        return header

    # ---------------- Welcome screen ----------------
    welcome = make_screen()
    build_header(welcome, "VeriTag Face")
    tk.Label(
        welcome,
        text="Welcome. Secure webcam access control for your space.",
        font=(ui_font, 11), bg=CARD, fg=MUTED,
    ).pack(anchor="w", pady=(12, 0))

    welcome_actions = tk.Frame(welcome, bg=CARD)
    welcome_actions.pack(side="bottom")
    RoundedButton(
        welcome_actions, "Start", lambda: show(menu),
        width=220, height=52, font=(ui_font, 12, "bold"),
    ).pack(side="left", padx=(0, 14))
    RoundedButton(
        welcome_actions, "Close", lambda: shutdown(),
        width=120, height=52,
        fill=GHOST, hover=GHOST_HOVER, press=GHOST_PRESS,
        fg=TEXT, font=(ui_font, 12, "bold"),
    ).pack(side="left")

    # ---------------- Login / registration choice ----------------
    menu = make_screen()
    build_header(menu, "Access Control", on_back=lambda: show(welcome))
    tk.Label(
        menu,
        text="Sign in to launch the recognition camera, or register a new face.",
        font=(ui_font, 11), bg=CARD, fg=MUTED,
    ).pack(anchor="w", pady=(12, 0))

    menu_status_var = tk.StringVar(value="")
    menu_status = tk.Label(menu, textvariable=menu_status_var,
                           font=(mono_font, 10), bg=CARD, fg=MUTED)
    menu_status.pack(anchor="w", pady=(18, 0))

    def watch_combined(process, auth):
        """Wait for combined.py, then open FTC for the verified user."""
        if process.poll() is None:
            root.after(150, watch_combined, process, auth)
            return

        # The process has exited; give the stdout reader a moment to consume
        # the final VERITAG_AUTH line before we decide what happened.
        process.wait()
        for reader in threading.enumerate():
            if reader.name == "veritag-stdout":
                reader.join(timeout=1)
                break

        root.deiconify()
        root.attributes("-fullscreen", True)
        root.lift()
        root.focus_force()

        user = auth["user"]
        if process.returncode == 0 and user is not None:
            enter_ftc(int(user["id"]), str(user["name"]))
            return

        show(menu)
        menu_status.configure(fg=ACCENT)
        if process.returncode != 0:
            menu_status_var.set("Recognition cancelled.")
        else:
            menu_status_var.set("Login succeeded but no user was reported.")

    def handle_login():
        try:
            response = request(HOST, PORT, {"action": "get_users"}, timeout=5)
        except Exception as exc:
            menu_status.configure(fg=ACCENT)
            menu_status_var.set(f"Server unavailable: {exc}")
            return

        if not response.get("ok") or not response.get("users"):
            menu_status.configure(fg=ACCENT)
            menu_status_var.set("No registered users. Register a face first.")
            return

        process, auth = launch_script(menu_status_var)
        if process is None:
            menu_status.configure(fg=ACCENT)
            return

        # Hide the launcher while the camera/success window is on screen.
        menu_status.configure(fg=SUCCESS)
        root.withdraw()
        watch_combined(process, auth)

    menu_actions = tk.Frame(menu, bg=CARD)
    menu_actions.pack(side="bottom")
    RoundedButton(
        menu_actions, "Login", handle_login,
        width=190, height=52, font=(ui_font, 12, "bold"),
    ).pack(side="left", padx=(0, 14))
    RoundedButton(
        menu_actions, "Register Account", lambda: show(register),
        width=190, height=52,
        fill=GHOST, hover=GHOST_HOVER, press=GHOST_PRESS,
        fg=TEXT, font=(ui_font, 12, "bold"),
    ).pack(side="left")

    # ---------------- Registration screen ----------------
    register = make_screen()
    build_header(register, "Register Account")
    tk.Label(
        register,
        text="Enter a name, an integer ID, and upload a photo of the face.",
        font=(ui_font, 11), bg=CARD, fg=MUTED,
    ).pack(anchor="w", pady=(12, 0))

    form = tk.Frame(register, bg=CARD)
    form.pack(anchor="w", fill="x", pady=(20, 0))

    name_row = tk.Frame(form, bg=CARD)
    name_row.pack(anchor="w", fill="x", pady=(0, 12))
    tk.Label(name_row, text="Name", font=(ui_font, 11, "bold"),
             bg=CARD, fg=TEXT, width=10, anchor="w").pack(side="left")

    name_entry = tk.Entry(
        name_row, font=(mono_font, 12), bg=GHOST, fg=TEXT,
        insertbackground=TEXT, relief="flat", highlightthickness=1,
        highlightbackground=BORDER, highlightcolor=ACCENT,
    )
    name_entry.pack(side="left", ipady=6, ipadx=8)

    id_row = tk.Frame(form, bg=CARD)
    id_row.pack(anchor="w", fill="x", pady=(0, 12))
    tk.Label(id_row, text="ID", font=(ui_font, 11, "bold"),
             bg=CARD, fg=TEXT, width=10, anchor="w").pack(side="left")

    id_entry = tk.Entry(
        id_row, font=(mono_font, 12), bg=GHOST, fg=TEXT,
        insertbackground=TEXT, relief="flat", highlightthickness=1,
        highlightbackground=BORDER, highlightcolor=ACCENT,
    )
    id_entry.pack(side="left", ipady=6, ipadx=8)

    photo_row = tk.Frame(form, bg=CARD)
    photo_row.pack(anchor="w", fill="x")

    tk.Label(photo_row, text="Photo", font=(ui_font, 11, "bold"),
             bg=CARD, fg=TEXT, width=10, anchor="w").pack(side="left")

    selected_photo = {"path": None}

    photo_label = tk.Label(photo_row, text="No file selected",
                           font=(mono_font, 9), bg=CARD, fg=MUTED)

    def choose_photo():
        path = filedialog.askopenfilename(
            title="Select a face photo",
            filetypes=[("Images", "*.jpg *.jpeg *.png")],
        )
        if path:
            selected_photo["path"] = Path(path)
            photo_label.configure(text=Path(path).name, fg=TEXT)

    RoundedButton(
        photo_row, "Upload Photo", choose_photo,
        width=150, height=40, radius=10,
        fill=GHOST, hover=GHOST_HOVER, press=GHOST_PRESS,
        fg=TEXT, font=(ui_font, 10, "bold"),
    ).pack(side="left")
    photo_label.pack(side="left", padx=(12, 0))

    register_status_var = tk.StringVar(value="")
    register_status = tk.Label(register, textvariable=register_status_var,
                               font=(mono_font, 10), bg=CARD, fg=MUTED)
    register_status.pack(anchor="w", pady=(16, 0))

    def handle_register():
        name = name_entry.get().strip()
        raw_id = id_entry.get().strip()

        if not name:
            register_status.configure(fg=ACCENT)
            register_status_var.set("Enter a name.")
            return
        if not raw_id.isdigit() or int(raw_id) <= 0:
            register_status.configure(fg=ACCENT)
            register_status_var.set("Enter a positive integer ID.")
            return
        if selected_photo["path"] is None:
            register_status.configure(fg=ACCENT)
            register_status_var.set("Please upload a photo first.")
            return

        ok, message = register_user(int(raw_id), name, selected_photo["path"])
        register_status.configure(fg=SUCCESS if ok else ACCENT)
        register_status_var.set(message)

        if ok:
            name_entry.delete(0, tk.END)
            id_entry.delete(0, tk.END)
            selected_photo["path"] = None
            photo_label.configure(text="No file selected", fg=MUTED)

    register_actions = tk.Frame(register, bg=CARD)
    register_actions.pack(side="bottom")
    RoundedButton(
        register_actions, "Register", handle_register,
        width=200, height=52, font=(ui_font, 12, "bold"),
    ).pack(side="left", padx=(0, 14))
    RoundedButton(
        register_actions, "Back", lambda: show(menu),
        width=120, height=52,
        fill=GHOST, hover=GHOST_HOVER, press=GHOST_PRESS,
        fg=TEXT, font=(ui_font, 12, "bold"),
    ).pack(side="left")

    # ---------------- FTC trajectory drawing (after login) ----------------
    FTC = make_screen()
    ftc_state = {
        "listbox": None,
        "canvas": None,
        "board_strokes": [],
        "local_strokes": {},
        "drawing_version": -1,
        "field_rect": None,
        "drawing": False,
        "stroke_id": None,
        "last_norm": None,
        "last_pixel": None,
        "drawing_job": None,
        "job": None,
        "field_image": None,
    }
    drawing_queue: queue.Queue[dict] = queue.Queue()
    current_user = {"id": None, "name": None}
    pen_color = tk.StringVar(value=ACCENT)
    ftc_welcome_var = tk.StringVar(value="")

    def draw_field(canvas):
        """Draw the scaled FTC field image and re-render shared strokes on it."""
        canvas.delete("field")
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 20 or height < 20:
            return

        # Without the field image, fall back to the whole canvas so the shared
        # coordinate system still works.
        rect = (0.0, 0.0, float(width), float(height))
        photo = None
        if FIELD_IMAGE.is_file():
            try:
                import cv2

                field = cv2.imread(str(FIELD_IMAGE), cv2.IMREAD_UNCHANGED)
                if field is not None:
                    scale = min(width / field.shape[1], height / field.shape[0])
                    size = (max(1, int(field.shape[1] * scale)),
                            max(1, int(field.shape[0] * scale)))
                    interpolation = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
                    field = cv2.resize(field, size, interpolation=interpolation)
                    ok, encoded = cv2.imencode(".png", field)
                    if ok:
                        photo = tk.PhotoImage(
                            data=base64.b64encode(encoded.tobytes()).decode("ascii")
                        )
                        x0, y0 = (width - size[0]) / 2, (height - size[1]) / 2
                        rect = (x0, y0, float(size[0]), float(size[1]))
            except Exception as exc:
                print(f"Could not load field image: {exc}")
                photo = None
                rect = (0.0, 0.0, float(width), float(height))

        if photo is not None:
            # Keep a reference so Tk does not garbage-collect the image.
            ftc_state["field_image"] = photo
            canvas.create_image(width / 2, height / 2, image=photo, tags="field")
        ftc_state["field_rect"] = rect
        if canvas.find_withtag("field"):
            canvas.tag_lower("field")
        render_board()

    def render_board():
        """Re-create every shared stroke using the current field geometry."""
        canvas = ftc_state["canvas"]
        rect = ftc_state["field_rect"]
        if canvas is None or rect is None:
            return
        x0, y0, field_w, field_h = rect
        if field_w <= 0 or field_h <= 0:
            return

        canvas.delete("stroke")
        stroke_ids = set()
        for stroke in ftc_state["board_strokes"]:
            stroke_id = str(stroke.get("id", ""))
            stroke_ids.add(stroke_id)
            color = stroke.get("color", ACCENT)
            for point in stroke.get("points", []):
                try:
                    x1, y1, x2, y2 = (float(value) for value in point)
                except (TypeError, ValueError):
                    continue
                canvas.create_line(
                    x0 + x1 * field_w, y0 + y1 * field_h,
                    x0 + x2 * field_w, y0 + y2 * field_h,
                    fill=color, width=3,
                    capstyle="round", smooth=True, tags="stroke",
                )

        # Local strokes are drawn immediately for responsiveness.  Once the
        # server acknowledges them, drop the local copies to avoid duplicates.
        for stroke_id, items in list(ftc_state["local_strokes"].items()):
            if stroke_id in stroke_ids:
                for item in items:
                    canvas.delete(item)
                del ftc_state["local_strokes"][stroke_id]
        if canvas.find_withtag("field"):
            canvas.tag_lower("field")

    def point_on_field(event):
        """Return (normalised x, y, pixel x, pixel y) for a pointer event."""
        rect = ftc_state["field_rect"]
        if rect is None:
            return None
        x0, y0, field_w, field_h = rect
        if field_w <= 0 or field_h <= 0:
            return None
        nx = min(1.0, max(0.0, (event.x - x0) / field_w))
        ny = min(1.0, max(0.0, (event.y - y0) / field_h))
        return nx, ny, x0 + nx * field_w, y0 + ny * field_h

    def queue_drawing(op, **payload):
        """Hand a drawing operation to the network worker thread."""
        if current_user["id"] is None:
            return
        drawing_queue.put({"op": op, "user_id": current_user["id"], "payload": payload})

    def drawing_worker():
        """Batch segments and send drawing operations without blocking the UI."""
        pending = None
        while True:
            item = drawing_queue.get() if pending is None else pending
            pending = None

            # Drop operations left over from a session that has ended.
            if item["user_id"] != current_user["id"]:
                continue

            if item["op"] == "segments":
                segments = [item["payload"]]
                while len(segments) < 64:
                    try:
                        following = drawing_queue.get_nowait()
                    except queue.Empty:
                        break
                    if (following["op"] == "segments"
                            and following["user_id"] == item["user_id"]):
                        segments.append(following["payload"])
                    else:
                        pending = following
                        break
                message = {"action": "draw_segments",
                           "user_id": item["user_id"], "segments": segments}
            elif item["op"] == "undo":
                message = {"action": "draw_undo", "user_id": item["user_id"]}
            elif item["op"] == "clear":
                message = {"action": "draw_clear", "user_id": item["user_id"]}
            else:
                continue

            try:
                response = request(HOST, PORT, message, timeout=3)
                if not response.get("ok"):
                    print(f"Drawing sync rejected: {response.get('message')}")
            except Exception as exc:
                print(f"Drawing sync failed: {exc}")

    def start_stroke(event):
        point = point_on_field(event)
        if point is None:
            return
        nx, ny, px, py = point
        ftc_state["drawing"] = True
        ftc_state["stroke_id"] = uuid.uuid4().hex[:16]
        ftc_state["last_norm"] = (nx, ny)
        ftc_state["last_pixel"] = (px, py)

    def extend_stroke(event):
        if not ftc_state["drawing"]:
            return
        canvas = ftc_state["canvas"]
        point = point_on_field(event)
        last_norm, last_pixel = ftc_state["last_norm"], ftc_state["last_pixel"]
        if canvas is None or point is None or last_norm is None or last_pixel is None:
            return

        nx, ny, px, py = point
        if abs(nx - last_norm[0]) + abs(ny - last_norm[1]) < 0.001:
            return

        color = pen_color.get()
        item = canvas.create_line(
            last_pixel[0], last_pixel[1], px, py,
            fill=color, width=3, capstyle="round", smooth=True, tags="stroke",
        )
        stroke_id = ftc_state["stroke_id"]
        ftc_state["local_strokes"].setdefault(stroke_id, []).append(item)
        queue_drawing(
            "segments", stroke_id=stroke_id, color=color,
            x1=last_norm[0], y1=last_norm[1], x2=nx, y2=ny,
        )
        ftc_state["last_norm"] = (nx, ny)
        ftc_state["last_pixel"] = (px, py)

    def end_stroke(_event):
        ftc_state["drawing"] = False
        ftc_state["stroke_id"] = None
        ftc_state["last_norm"] = None
        ftc_state["last_pixel"] = None

    def undo_stroke():
        """Undo the most recent stroke for everyone (not just this client)."""
        queue_drawing("undo")

    def clear_strokes():
        """Clear the shared board for everyone and give instant local feedback."""
        canvas = ftc_state["canvas"]
        if canvas is not None:
            canvas.delete("stroke")
        ftc_state["local_strokes"].clear()
        ftc_state["board_strokes"].clear()
        # Force the next poll to fetch a fresh snapshot, even if the clear
        # request failed and the server still has strokes.
        ftc_state["drawing_version"] = -1
        queue_drawing("clear")

    def send_logout(user_id):
        if user_id is None:
            return
        try:
            request(HOST, PORT, {"action": "logout", "user_id": user_id}, timeout=2)
        except Exception:
            pass

    def stop_polling():
        """Cancel the active-user and shared-board poll loops."""
        for key in ("job", "drawing_job"):
            job = ftc_state[key]
            if job is not None:
                try:
                    root.after_cancel(job)
                except Exception:
                    pass
            ftc_state[key] = None

    def clear_canvas_strokes():
        canvas = ftc_state["canvas"]
        if canvas is not None:
            canvas.delete("stroke")
        ftc_state["board_strokes"].clear()
        ftc_state["local_strokes"].clear()
        ftc_state["drawing_version"] = -1
        ftc_state["drawing"] = False
        ftc_state["stroke_id"] = None
        ftc_state["last_norm"] = None
        ftc_state["last_pixel"] = None

    def sync_drawing():
        """Fetch the shared board when the server's version has changed."""
        if current_user["id"] is None:
            return
        try:
            response = request(
                HOST, PORT,
                {"action": "get_drawing", "version": ftc_state["drawing_version"]},
                timeout=2,
            )
        except Exception:
            return
        if not response.get("ok"):
            return
        try:
            ftc_state["drawing_version"] = int(
                response.get("version", ftc_state["drawing_version"])
            )
        except (TypeError, ValueError):
            pass
        if response.get("changed"):
            strokes = response.get("strokes")
            if isinstance(strokes, list):
                ftc_state["board_strokes"] = strokes
                render_board()

    def poll_drawing():
        """Keep every client's canvas in sync with the server's board."""
        if current_user["id"] is None or ftc_state["listbox"] is None:
            return
        sync_drawing()
        ftc_state["drawing_job"] = root.after(DRAW_POLL_MS, poll_drawing)

    def refresh_active_users():
        """Poll the server's active-user list and keep our session alive."""
        listbox = ftc_state["listbox"]
        if listbox is None:
            return
        try:
            if current_user["id"] is not None:
                request(HOST, PORT, {"action": "heartbeat",
                                     "user_id": current_user["id"]}, timeout=2)
            response = request(HOST, PORT, {"action": "get_active_users"}, timeout=2)
        except Exception:
            entries = ["Server unavailable"]
        else:
            users = response.get("users", []) if response.get("ok") else []
            entries = [
                f"🟢  {user['name']} (ID {user['id']}) {user.get('last_seen', '')}"
                for user in users
            ] or ["No active users"]
        listbox.delete(0, tk.END)
        for entry in entries:
            listbox.insert(tk.END, entry)
        ftc_state["job"] = root.after(2000, refresh_active_users)

    def sign_out():
        """End the session, stop polling, and return to the access menu."""
        stop_polling()
        ftc_state["listbox"] = None
        clear_canvas_strokes()
        send_logout(current_user["id"])
        current_user.update(id=None, name=None)
        show(menu)
        menu_status.configure(fg=MUTED)
        menu_status_var.set("Signed out.")

    def shutdown():
        """Send logout (if signed in) before closing the app."""
        stop_polling()
        send_logout(current_user["id"])
        root.destroy()

    def enter_ftc(user_id, name):
        """Show the drawing screen for the user who just logged in."""
        stop_polling()
        current_user.update(id=user_id, name=name)
        ftc_welcome_var.set(
            f"Welcome, {name} (ID {user_id}) — draw a trajectory on the field."
        )
        clear_canvas_strokes()
        show(FTC)
        root.update_idletasks()
        draw_field(ftc_canvas)
        refresh_active_users()
        poll_drawing()

    build_header(FTC, "FTC Trajectory Planner", on_back=sign_out)
    tk.Label(
        FTC, textvariable=ftc_welcome_var,
        font=(ui_font, 11), bg=CARD, fg=MUTED,
    ).pack(anchor="w", pady=(12, 0))

    # Split layout: left sidebar for active clients, right area for drawing.
    ftc_layout = tk.Frame(FTC, bg=CARD)
    ftc_layout.pack(fill="both", expand=True, pady=(16, 0))

    clients_panel = tk.Frame(ftc_layout, bg=GHOST, width=220)
    clients_panel.pack(side="left", fill="y", padx=(0, 16))
    clients_panel.pack_propagate(False)  # Keep fixed width

    tk.Label(
        clients_panel, text="Active Users", font=(ui_font, 12, "bold"),
        bg=GHOST, fg=TEXT,
    ).pack(anchor="w", padx=12, pady=(12, 6))

    clients_listbox = tk.Listbox(
        clients_panel, bg=CARD, fg=TEXT, selectbackground=ACCENT,
        selectforeground="#ffffff", highlightthickness=1,
        highlightbackground=BORDER, relief="flat", font=(mono_font, 10),
        activestyle="none",
    )
    clients_listbox.pack(fill="both", expand=True, padx=12, pady=(0, 12))
    ftc_state["listbox"] = clients_listbox

    canvas_panel = tk.Frame(ftc_layout, bg=CARD)
    canvas_panel.pack(side="right", fill="both", expand=True)

    toolbar = tk.Frame(canvas_panel, bg=CARD)
    toolbar.pack(fill="x", pady=(0, 8))
    for label, color in (("Red", ACCENT), ("Blue", "#4d9fff"),
                         ("Green", SUCCESS), ("White", TEXT)):
        RoundedButton(
            toolbar, label, lambda c=color: pen_color.set(c),
            width=54, height=30, radius=8, fill=color,
            hover=color, press=color,
            fg=BG if color == TEXT else "#ffffff",
            font=(ui_font, 9, "bold"),
        ).pack(side="left", padx=(0, 6))
    RoundedButton(
        toolbar, "Undo", undo_stroke, width=64, height=30, radius=8,
        fill=GHOST, hover=GHOST_HOVER, press=GHOST_PRESS,
        fg=TEXT, font=(ui_font, 9, "bold"),
    ).pack(side="left", padx=(0, 6))
    RoundedButton(
        toolbar, "Clear", clear_strokes, width=64, height=30, radius=8,
        fill=GHOST, hover=GHOST_HOVER, press=GHOST_PRESS,
        fg=TEXT, font=(ui_font, 9, "bold"),
    ).pack(side="left")

    ftc_canvas = tk.Canvas(
        canvas_panel, bg="#10241c",
        highlightthickness=1, highlightbackground=BORDER,
    )
    ftc_canvas.pack(fill="both", expand=True)
    ftc_canvas.bind("<Configure>", lambda _: draw_field(ftc_canvas))
    ftc_canvas.bind("<ButtonPress-1>", start_stroke)
    ftc_canvas.bind("<B1-Motion>", extend_stroke)
    ftc_canvas.bind("<ButtonRelease-1>", end_stroke)
    ftc_state["canvas"] = ftc_canvas
    draw_field(ftc_canvas)

    # ---------------- Responsive card layout ----------------
    def layout(_=None):
        width = root.winfo_width()
        height = root.winfo_height()
        card_w = min(760, max(420, width - 120))
        card_h = min(520, max(340, height - 120))
        x1 = (width - card_w) // 2
        y1 = (height - card_h) // 2

        canvas.delete("card")
        round_rect(canvas, x1, y1, x1 + card_w, y1 + card_h, 26,
                   fill=CARD, outline=BORDER, width=1, tags="card")
        canvas.tag_lower("card")
        content.place(x=x1 + 48, y=y1 + 48, width=card_w - 96, height=card_h - 96)

    canvas.bind("<Configure>", layout)

    threading.Thread(target=drawing_worker, name="veritag-draw", daemon=True).start()
    show(welcome)

    root.protocol("WM_DELETE_WINDOW", shutdown)
    root.bind("<Escape>", lambda _: root.attributes("-fullscreen", False))
    root.bind("<F11>", toggle_fullscreen)
    root.bind("<Control-q>", lambda _: shutdown())

    # Subtle fade-in when the window manager supports alpha.
    try:
        root.attributes("-alpha", 0.0)

        def fade(step=0):
            root.attributes("-alpha", min(1.0, step / 10))
            if step < 10:
                root.after(16, fade, step + 1)

        fade()
    except Exception:
        pass

    root.mainloop()


if __name__ == "__main__":
    main()
