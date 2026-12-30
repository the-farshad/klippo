#!/usr/bin/python3
"""Correct the text in the clipboard with a local LLM and put the result back,
or mask the credentials and personal data in it.

Usage: klippo.py [style]     (style = a file name in prompts/, default "fix")
       klippo.py mask        replace sensitive values with placeholders such as [EMAIL_1]
       klippo.py restore     put the original values back in place of the placeholders

Workflow: Ctrl+C some text -> press the hotkey -> wait for the notification -> Ctrl+V.
Inline instruction: end the copied text with ">> <instruction>", e.g.
    "cant come tmrw, kid sick >> write a short email to my manager"
and the model follows the instruction instead of just correcting.
Runs on Linux with GNOME (with the *system* python3, which has python3-gi / GTK 3,
not the vLLM venv), on macOS, and on Windows.
"""
import base64
import contextlib
import getpass
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections import Counter
from pathlib import Path

from masker import MaskStore

HERE = Path(__file__).resolve().parent
API_URL = os.environ.get("KLIPPO_URL", "http://127.0.0.1:8000/v1/chat/completions")
MODEL = os.environ.get("KLIPPO_MODEL", "klippo")
MARKER = os.environ.get("KLIPPO_MARKER", ">>")  # "text >> instruction"
MAX_CHARS = 12000  # keep well inside the server's context window
CUSTOM_TERMS = HERE / "custom-terms.txt"  # words to mask, one per line


class Gnome:
    """Linux with GNOME: GTK clipboard and GNOME notifications over D-Bus."""

    PASTE = "Ctrl+V"
    SERVER_HINT = "Is the server running?  systemctl --user status klippo-llm"

    def __init__(self):
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk, GLib, Gtk

        self.Gtk, self.GLib = Gtk, GLib
        self.clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        self.notify_id = 0  # reuse one notification bubble instead of stacking them

    def read(self):
        return self.clipboard.wait_for_text()

    def write(self, text):
        self.clipboard.set_text(text, -1)
        self.clipboard.store()  # hand off to a clipboard manager if one is running

    def serve(self):
        """On X11 the clipboard lives in the owning process, so stay alive until
        someone else copies something (or a clipboard manager takes it over)."""
        events = {"n": 0}

        def on_owner_change(*_):
            events["n"] += 1
            if events["n"] > 1:  # first event is our own set_text
                self.Gtk.main_quit()

        self.clipboard.connect("owner-change", on_owner_change)
        self.GLib.timeout_add_seconds(6 * 3600, self.Gtk.main_quit)
        self.Gtk.main()

    def notify(self, body, summary="Klippo", timeout_ms=4000):
        """Show a GNOME notification via D-Bus (no notify-send needed)."""
        try:
            out = subprocess.run(
                ["gdbus", "call", "--session",
                 "--dest", "org.freedesktop.Notifications",
                 "--object-path", "/org/freedesktop/Notifications",
                 "--method", "org.freedesktop.Notifications.Notify",
                 "Klippo", str(self.notify_id), "accessories-text-editor",
                 summary, body[:300], "[]", "{}", str(timeout_ms)],
                capture_output=True, text=True, timeout=3,
            ).stdout
            # Reply looks like "(uint32 42,)"
            self.notify_id = int(out.strip("()\n, ").split()[-1])
        except Exception:
            pass


class Mac:
    """macOS: pbpaste and pbcopy, and notifications through AppleScript."""

    PASTE = "⌘V"
    SERVER_HINT = "Is the model server running at %s?" % API_URL
    ENV = dict(os.environ, LANG="en_US.UTF-8")  # pbcopy and pbpaste use LANG for the encoding

    def read(self):
        return subprocess.run(["pbpaste"], capture_output=True, env=self.ENV, check=True).stdout.decode("utf-8")

    def write(self, text):
        subprocess.run(["pbcopy"], input=text.encode("utf-8"), env=self.ENV, check=True)

    def serve(self):
        pass  # the system keeps the clipboard

    def notify(self, body, summary="Klippo", timeout_ms=4000):
        # The texts are passed as arguments, so quotes in them cannot break the script.
        script = ["on run argv", "display notification (item 1 of argv) with title (item 2 of argv)", "end run"]
        lines = [part for line in script for part in ("-e", line)]
        try:
            subprocess.run(["osascript", *lines, body[:300], summary], capture_output=True, timeout=5)
        except Exception:
            pass


class Windows:
    """Windows: the Win32 clipboard through ctypes, and toast notifications
    through Windows PowerShell."""

    PASTE = "Ctrl+V"
    SERVER_HINT = "Is the model server running at %s?" % API_URL
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    CREATE_NO_WINDOW = 0x08000000
    # The texts come from environment variables, so quotes in them cannot break the script.
    TOAST = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$text = $xml.GetElementsByTagName('text')
$text.Item(0).AppendChild($xml.CreateTextNode($env:KLIPPO_SUMMARY)) | Out-Null
$text.Item(1).AppendChild($xml.CreateTextNode($env:KLIPPO_BODY)) | Out-Null
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
$toast.Tag = 'klippo'
$toast.Group = 'klippo'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe').Show($toast)
"""

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        self.ctypes = ctypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # Handles are pointer-sized; without these declarations ctypes would cut them to 32 bits.
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.CloseClipboard.restype = wintypes.BOOL
        user32.EmptyClipboard.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
        self.user32, self.kernel32 = user32, kernel32

    @contextlib.contextmanager
    def _clipboard(self):
        # The clipboard is opened for a hidden window: opened for no window,
        # EmptyClipboard leaves it without an owner and SetClipboardData fails.
        window = self.user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, None, None, None, None)
        try:
            # Another program may hold the clipboard for a moment.
            for _ in range(20):
                if self.user32.OpenClipboard(window):
                    break
                time.sleep(0.05)
            else:
                raise OSError("the clipboard is in use by another program")
            try:
                yield
            finally:
                self.user32.CloseClipboard()
        finally:
            self.user32.DestroyWindow(window)

    def read(self):
        with self._clipboard():
            handle = self.user32.GetClipboardData(self.CF_UNICODETEXT)
            if not handle:
                return ""
            pointer = self.kernel32.GlobalLock(handle)
            try:
                return self.ctypes.wstring_at(pointer)
            finally:
                self.kernel32.GlobalUnlock(handle)

    def write(self, text):
        data = text.encode("utf-16-le") + b"\0\0"
        handle = self.kernel32.GlobalAlloc(self.GMEM_MOVEABLE, len(data))
        if not handle:
            raise OSError("out of memory")
        self.ctypes.memmove(self.kernel32.GlobalLock(handle), data, len(data))
        self.kernel32.GlobalUnlock(handle)
        with self._clipboard():
            self.user32.EmptyClipboard()
            if not self.user32.SetClipboardData(self.CF_UNICODETEXT, handle):
                self.kernel32.GlobalFree(handle)  # the clipboard owns it only on success
                raise OSError("could not set the clipboard")

    def serve(self):
        pass  # the system keeps the clipboard

    def notify(self, body, summary="Klippo", timeout_ms=4000):
        env = dict(os.environ, KLIPPO_SUMMARY=summary, KLIPPO_BODY=body[:300])
        command = base64.b64encode(self.TOAST.encode("utf-16-le")).decode("ascii")
        try:
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
                           env=env, capture_output=True, timeout=10, creationflags=self.CREATE_NO_WINDOW)
        except Exception:
            pass


def open_system():
    if sys.platform == "darwin":
        return Mac()
    if sys.platform == "win32":
        return Windows()
    return Gnome()


def single_run_lock():
    """Returns a lock held while a request is in flight, or None if another
    Klippo run already holds it."""
    lock = open(Path(tempfile.gettempdir()) / ("klippo-%s.lock" % getpass.getuser()), "w")
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None
    return lock


def release(lock):
    if sys.platform == "win32":
        import msvcrt

        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(lock, fcntl.LOCK_UN)


def split_instruction(text):
    """'some text >> summarize it'  ->  ('some text', 'summarize it').

    The instruction is whatever follows the LAST marker, and only counts if it
    is a single non-empty line, so a `>>` in the middle of code is ignored."""
    head, sep, tail = text.rpartition(MARKER)
    instruction = tail.strip()
    if not sep or not instruction or "\n" in instruction:
        return text, None
    if head and not head[-1].isspace():  # require a space/newline before the marker
        return text, None
    return head.strip(), instruction


def run_llm(text, style):
    content, instruction = split_instruction(text)
    if instruction:
        system_prompt = (HERE / "prompts" / "instruct.txt").read_text()
        user_msg = f"Instruction: {instruction}"
        if content:
            user_msg += f"\n\n<text>\n{content}\n</text>"
        temperature = 0.7  # writing/summarizing benefits from a bit more freedom
    else:
        system_prompt = (HERE / "prompts" / f"{style}.txt").read_text()
        user_msg = text
        # Low temperature and no presence penalty keep the output close to the original wording.
        temperature = 0.3
    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_msg},
        ],
        "temperature": temperature,
        "top_p": 0.8,
        "top_k": 20,
        "max_tokens": max(1024, len(text) // 2),
        # Qwen3.x "thinks" by default; for copy-editing that only adds latency.
        "chat_template_kwargs": {"enable_thinking": False},
    }
    req = urllib.request.Request(
        API_URL, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        out = json.load(resp)["choices"][0]["message"]["content"]
    return out.strip()


def custom_terms():
    try:
        return CUSTOM_TERMS.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def mask_or_restore(system, command, text, store=None):
    """Masks the clipboard text, or puts the original values back. The
    notification never shows the original values."""
    store = store or MaskStore()
    if command == "mask":
        result, kinds = store.mask(text, custom_terms())
        if not kinds:
            system.notify("Nothing to mask; clipboard unchanged.")
            return
        summary = "✓ Masked: press %s" % system.PASTE
        body = ", ".join("%d %s" % (count, kind) for kind, count in Counter(kinds).items())
    else:
        result, count = store.restore(text)
        if not count:
            system.notify("No Klippo placeholders to restore; clipboard unchanged.")
            return
        summary = "✓ Restored: press %s" % system.PASTE
        body = "%d original value%s put back." % (count, "" if count == 1 else "s")
    system.write(result)
    system.notify(body, summary=summary)
    system.serve()


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else "fix"
    system = open_system()

    text = system.read()
    if not text or not text.strip():
        system.notify("Clipboard is empty: copy some text first.")
        return
    if command in ("mask", "restore"):
        mask_or_restore(system, command, text)
        return

    # Ignore repeated hotkey presses while a request is in flight.
    lock = single_run_lock()
    if not lock:
        system.notify("Already working on it…")
        return
    if len(text) > MAX_CHARS:
        system.notify(f"Text too long ({len(text)} chars, max {MAX_CHARS}).")
        return

    system.notify("Correcting…", timeout_ms=0)
    try:
        fixed = run_llm(text, command)
    except Exception as e:
        system.notify(f"Failed: {e}\n{system.SERVER_HINT}", summary="Klippo error", timeout_ms=8000)
        return
    if not fixed:
        system.notify("Model returned nothing; clipboard unchanged.")
        return

    system.write(fixed)
    system.notify(fixed, summary="✓ Corrected: press %s" % system.PASTE)
    release(lock)  # done with the model; allow a new run
    system.serve()


if __name__ == "__main__":
    main()
