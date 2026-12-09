"""Tests for Windows tray subcommand dispatch, 64-bit Win32 safety, and packaging imports."""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TRAY_WIN_PATH = ROOT / "modules" / "tray_app" / "implementation" / "windows" / "tray_win.py"
BUILD_WIN_PATH = ROOT / "modules" / "release_packager" / "implementation" / "build_windows.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class WindowsTrayTests(unittest.TestCase):
    def test_main_dispatches_serve_agent_to_supervisor_without_tray_ui(self) -> None:
        tray_win = _load_module("test_tray_win_mod", TRAY_WIN_PATH)
        fake_sup = mock.MagicMock()
        fake_sup.main.return_value = 0

        with mock.patch.object(tray_win, "_load_supervisor_module", return_value=fake_sup), mock.patch.object(
            tray_win, "run_windows_tray", side_effect=AssertionError("serve-agent 不应进入托盘界面或互斥锁")
        ):
            rc = tray_win.main(["serve-agent", "--agent-script", "x.py", "--", "--serve-only"])

        self.assertEqual(rc, 0)
        fake_sup.main.assert_called_once_with(["serve-agent", "--agent-script", "x.py", "--", "--serve-only"])

    def test_tray_win_declares_64bit_safe_win32_signatures(self) -> None:
        src = TRAY_WIN_PATH.read_text(encoding="utf-8")
        self.assertIn("LRESULT = ctypes.c_ssize_t", src)
        for api in (
            "kernel32.CreateMutexW.restype",
            "kernel32.GetModuleHandleW.restype",
            "user32.CreateWindowExW.restype",
            "user32.DefWindowProcW.restype",
            "user32.LoadIconW.restype",
            "shell32.Shell_NotifyIconW.argtypes",
        ):
            self.assertIn(api, src, f"缺少 64 位安全的 Win32 签名声明: {api}")

    def test_build_windows_includes_required_hidden_imports(self) -> None:
        build_win = _load_module("test_build_win_mod", BUILD_WIN_PATH)
        hidden = set(build_win.FROZEN_HIDDEN_IMPORTS)
        for mod in ("http.server", "http.client", "urllib.request", "mimetypes", "uuid", "zipfile", "runpy", "secrets"):
            self.assertIn(mod, hidden)

    def test_supervisor_parse_args_splits_serve_agent_extra_cleanly(self) -> None:
        sup_mod = _load_module(
            "test_supervisor_parse_mod",
            ROOT / "modules" / "agent_supervisor" / "implementation" / "supervisor.py",
        )
        ns = sup_mod.parse_args(
            ["serve-agent", "--agent-script", "C:\\app\\local-artifact-sync.py", "--", "--serve-only", "--port", "18793"]
        )
        self.assertEqual(ns.command, "serve-agent")
        self.assertEqual(ns.agent_script, "C:\\app\\local-artifact-sync.py")
        self.assertEqual(ns.extra, ["--serve-only", "--port", "18793"])


if __name__ == "__main__":
    unittest.main()
