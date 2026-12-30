import base64
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import klippo
from masker import MaskStore


class FakeSystem:
    """Records clipboard writes and notifications instead of using the desktop."""

    PASTE = "Ctrl+V"

    def __init__(self):
        self.written = None
        self.notes = []

    def write(self, text):
        self.written = text

    def notify(self, body, summary="Klippo", timeout_ms=4000):
        self.notes.append((summary, body))

    def serve(self):
        pass


class MaskAndRestore(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.store = lambda: MaskStore(Path(self.folder.name) / "klippo-masks.json")

    def tearDown(self):
        self.folder.cleanup()

    def run_command(self, command, text):
        system = FakeSystem()
        klippo.mask_or_restore(system, command, text, self.store())
        return system

    def test_mask_then_restore(self):
        system = self.run_command("mask", "Write to jane@example.com from 10.0.0.5, or jane@example.com")
        self.assertEqual(system.written, "Write to [EMAIL_1] from [IP_1], or [EMAIL_1]")
        self.assertEqual(system.notes, [("✓ Masked: press Ctrl+V", "2 EMAIL, 1 IP")])

        system = self.run_command("restore", "Dear [EMAIL_1], the server [IP_1] is back.")
        self.assertEqual(system.written, "Dear jane@example.com, the server 10.0.0.5 is back.")
        self.assertEqual(system.notes, [("✓ Restored: press Ctrl+V", "2 original values put back.")])
        # The notification never shows the original values.
        self.assertNotIn("jane", repr(system.notes))

    def test_nothing_to_mask_or_restore_leaves_the_clipboard_alone(self):
        system = self.run_command("mask", "Nothing sensitive.")
        self.assertIsNone(system.written)
        self.assertEqual(system.notes, [("Klippo", "Nothing to mask; clipboard unchanged.")])
        system = self.run_command("restore", "No placeholders, or an unknown [EMAIL_7].")
        self.assertIsNone(system.written)

    def test_custom_terms_from_the_file_next_to_klippo(self):
        terms = Path(self.folder.name) / "custom-terms.txt"
        terms.write_text("Project Falcon\n\nAcme\n", encoding="utf-8")
        with mock.patch.object(klippo, "CUSTOM_TERMS", terms):
            system = self.run_command("mask", "Acme's Project Falcon ships Monday.")
        self.assertEqual(system.written, "[TERM_1]'s [TERM_2] ships Monday.")


class Mac(unittest.TestCase):
    def test_clipboard_uses_pbpaste_and_pbcopy_in_utf8(self):
        with mock.patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, stdout="café ✓".encode("utf-8"))
            self.assertEqual(klippo.Mac().read(), "café ✓")
            klippo.Mac().write("naïve ✓")
        (paste, paste_kwargs), (copy, copy_kwargs) = [(call.args[0], call.kwargs) for call in run.call_args_list]
        self.assertEqual((paste, copy), (["pbpaste"], ["pbcopy"]))
        self.assertEqual(copy_kwargs["input"], "naïve ✓".encode("utf-8"))
        self.assertEqual(paste_kwargs["env"]["LANG"], "en_US.UTF-8")

    def test_notification_text_is_passed_as_arguments(self):
        with mock.patch("subprocess.run") as run:
            klippo.Mac().notify('say "hi" & quit', summary="Klippo")
        command = run.call_args.args[0]
        self.assertEqual(command[0], "osascript")
        self.assertEqual(command[-2:], ['say "hi" & quit', "Klippo"])
        self.assertNotIn('say "hi"', " ".join(command[:-2]))


class Windows(unittest.TestCase):
    def test_notification_text_is_passed_in_the_environment(self):
        system = klippo.Windows.__new__(klippo.Windows)  # skips loading the Win32 libraries
        with mock.patch("subprocess.run") as run:
            system.notify("Masked 'it' $(x)", summary="✓ Masked")
        command, kwargs = run.call_args.args[0], run.call_args.kwargs
        self.assertEqual(command[:4], ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand"])
        script = base64.b64decode(command[4]).decode("utf-16-le")
        self.assertIn("$env:KLIPPO_BODY", script)
        self.assertNotIn("Masked 'it'", script)
        self.assertEqual((kwargs["env"]["KLIPPO_BODY"], kwargs["env"]["KLIPPO_SUMMARY"]), ("Masked 'it' $(x)", "✓ Masked"))


class WindowsClipboard(unittest.TestCase):
    """The Win32 calls, with fake libraries: the real ones exist only on Windows."""

    def system(self, open_results, set_result=1):
        system = klippo.Windows.__new__(klippo.Windows)
        system.user32 = mock.Mock()
        system.user32.CreateWindowExW.return_value = 42
        system.user32.OpenClipboard.side_effect = open_results
        system.user32.GetClipboardData.return_value = 7
        system.user32.SetClipboardData.return_value = set_result
        system.kernel32 = mock.Mock()
        system.kernel32.GlobalAlloc.return_value = 9
        system.ctypes = mock.Mock()
        system.ctypes.wstring_at.return_value = "text ✓"
        return system

    def test_waits_for_another_program_to_release_the_clipboard(self):
        system = self.system([0, 0, 1])
        with mock.patch("time.sleep"):
            self.assertEqual(system.read(), "text ✓")
        system.user32.OpenClipboard.assert_called_with(42)
        system.user32.CloseClipboard.assert_called_once()
        system.user32.DestroyWindow.assert_called_once_with(42)

    def test_writes_utf16_text_and_frees_it_if_the_clipboard_refuses(self):
        system = self.system([1])
        system.write("ok ✓")
        data = system.ctypes.memmove.call_args.args[1]
        self.assertEqual(data, "ok ✓".encode("utf-16-le") + b"\0\0")
        system.user32.SetClipboardData.assert_called_once_with(13, 9)
        system.kernel32.GlobalFree.assert_not_called()

        system = self.system([1], set_result=0)
        with self.assertRaises(OSError):
            system.write("refused")
        system.kernel32.GlobalFree.assert_called_once_with(9)
        system.user32.CloseClipboard.assert_called_once()
        system.user32.DestroyWindow.assert_called_once_with(42)

    def test_gives_up_when_the_clipboard_stays_busy(self):
        system = self.system([0] * 20)
        with mock.patch("time.sleep"), self.assertRaises(OSError):
            system.read()
        system.user32.CloseClipboard.assert_not_called()
        system.user32.DestroyWindow.assert_called_once_with(42)


class Common(unittest.TestCase):
    def test_each_system_gets_its_own_clipboard_and_notifications(self):
        for platform, expected in [("darwin", klippo.Mac), ("win32", klippo.Windows), ("linux", klippo.Gnome)]:
            with mock.patch.object(sys, "platform", platform), mock.patch.object(expected, "__init__", return_value=None):
                self.assertIsInstance(klippo.open_system(), expected)

    @unittest.skipIf(sys.platform == "win32", "Windows locks are per process")
    def test_only_one_request_at_a_time(self):
        first = klippo.single_run_lock()
        self.assertIsNotNone(first)
        try:
            self.assertIsNone(klippo.single_run_lock())
        finally:
            klippo.release(first)
            first.close()
        second = klippo.single_run_lock()
        self.assertIsNotNone(second)
        klippo.release(second)
        second.close()

    def test_split_instruction(self):
        self.assertEqual(klippo.split_instruction("cant come >> write an email"), ("cant come", "write an email"))
        self.assertEqual(klippo.split_instruction("a>>b"), ("a>>b", None))
        self.assertEqual(klippo.split_instruction("x >> first\n>> second\nmore"), ("x >> first\n>> second\nmore", None))


if __name__ == "__main__":
    unittest.main()
