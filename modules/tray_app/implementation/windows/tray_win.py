#!/usr/bin/env python3
"""Windows 系统托盘伴侣（纯 Python 标准库 + Win32 ctypes，零外部 GUI 依赖）。

功能与 macOS 菜单栏伴侣一致：
- 支持 frozen 子进程模式（serve-agent / run / status / set-dir），直接转交 supervisor.main
- 单实例互斥锁（CreateMutexW）
- 64 位安全的 Win32 系统托盘图标与右键菜单
- 内置守护线程持续管理 local-artifact-sync.py（127.0.0.1:18793）与静态 ffmpeg/ffprobe
"""
from __future__ import annotations

import ctypes
import importlib.util
import os
import sys
import threading
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path

WORKBENCH_URL = "http://127.0.0.1:18793/projects.html"
REMOTE_URL = "https://workbench.xunux.top/"
APP_NAME = "提示词工作台伴侣"
AUTOSTART_VALUE_NAME = "PromptWorkbenchCompanion"
MUTEX_NAME = "Global\\PromptWorkbenchCompanionSingleInstance"
SUPERVISOR_SUBCOMMANDS = frozenset({"serve-agent", "run", "status", "set-dir", "check-config", "repair-config"})


def _resource_root() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[4]


def _load_supervisor_module():
    root = _resource_root()
    exe_dir = Path(sys.executable).resolve().parent
    candidates = [
        root / "supervisor.py",
        exe_dir / "supervisor.py",
        exe_dir / "_internal" / "supervisor.py",
        root / "modules" / "agent_supervisor" / "implementation" / "supervisor.py",
    ]
    for path in candidates:
        if path.is_file():
            spec = importlib.util.spec_from_file_location("companion_supervisor", path)
            mod = importlib.util.module_from_spec(spec)
            assert spec and spec.loader
            sys.modules["companion_supervisor"] = mod
            spec.loader.exec_module(mod)
            return mod
    raise FileNotFoundError("未找到 supervisor.py")


def _resolve_ffmpeg_dir() -> Path | None:
    root = _resource_root()
    exe_dir = Path(sys.executable).resolve().parent
    for d in (root / "bin", exe_dir / "bin", exe_dir / "_internal" / "bin"):
        if (d / "ffmpeg.exe").is_file():
            return d
    return None


def _resolve_agent_script() -> Path | None:
    root = _resource_root()
    exe_dir = Path(sys.executable).resolve().parent
    for p in (
        root / "agent" / "local-artifact-sync.py",
        exe_dir / "agent" / "local-artifact-sync.py",
        exe_dir / "_internal" / "agent" / "local-artifact-sync.py",
    ):
        if p.is_file():
            return p
    return None


def _log_tray_error(sup, message: str) -> None:
    try:
        log_dir = sup.default_log_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with (log_dir / "tray.log").open("a", encoding="utf-8") as fp:
            fp.write(f"[{stamp}] {message}\n")
    except Exception:
        pass


def _is_autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_READ,
        ) as key:
            winreg.QueryValueEx(key, AUTOSTART_VALUE_NAME)
            return True
    except OSError:
        return False


def _toggle_autostart() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    enabled = _is_autostart_enabled()
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            try:
                winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
            except OSError:
                pass
            return False
        exe_cmd = f'"{sys.executable}"' if getattr(sys, "frozen", False) else f'"{sys.executable}" "{Path(__file__).resolve()}"'
        winreg.SetValueEx(key, AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, exe_cmd)
        return True


def _pick_folder_dialog(initial_dir: str) -> str | None:
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        chosen = filedialog.askdirectory(initialdir=initial_dir, title="选择本机产物保存目录")
        root.destroy()
        return chosen or None
    except Exception:
        return None


def run_windows_tray() -> int:
    if sys.platform != "win32":
        print("tray_win.py 仅用于 Windows 平台")
        return 1

    from ctypes import wintypes

    LRESULT = ctypes.c_ssize_t
    HANDLE = wintypes.HANDLE
    HWND = wintypes.HWND
    HMENU = wintypes.HMENU
    HINSTANCE = wintypes.HINSTANCE
    HICON = wintypes.HICON
    HBRUSH = wintypes.HBRUSH
    LPCWSTR = wintypes.LPCWSTR
    UINT = wintypes.UINT
    DWORD = wintypes.DWORD
    BOOL = wintypes.BOOL
    WPARAM = wintypes.WPARAM
    LPARAM = wintypes.LPARAM
    ATOM = wintypes.ATOM

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, BOOL, LPCWSTR]
    kernel32.CreateMutexW.restype = HANDLE
    kernel32.CloseHandle.argtypes = [HANDLE]
    kernel32.CloseHandle.restype = BOOL
    kernel32.GetModuleHandleW.argtypes = [LPCWSTR]
    kernel32.GetModuleHandleW.restype = HINSTANCE

    # 单实例互斥锁（必须在托盘模式下启用，不能影响 serve-agent 子进程）
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        if mutex:
            kernel32.CloseHandle(mutex)
        return 0

    sup = _load_supervisor_module()
    config_path = sup.default_config_path()
    saved = sup.load_config(config_path)
    port = int(saved.get("local_port") or sup.DEFAULT_PORT)
    artifact_dir = Path(saved.get("artifact_dir") or sup.default_artifact_dir()).expanduser()

    state = {"text": "本机代理：正在启动…", "dir": str(artifact_dir), "online": False}
    supervisor_holder: dict[str, object] = {"sup": None}
    lock = threading.Lock()

    def start_bg_supervisor() -> None:
        with lock:
            old = supervisor_holder.get("sup")
            if old is not None:
                old.stop()
            cur_saved = sup.load_config(config_path)
            cur_dir = Path(cur_saved.get("artifact_dir") or sup.default_artifact_dir()).expanduser()
            state["dir"] = str(cur_dir)
            mgr = sup.AgentSupervisor(
                sup.SupervisorConfig(
                    port=port,
                    artifact_dir=cur_dir,
                    config_path=config_path,
                    agent_script=_resolve_agent_script() or sup.resolve_agent_script(),
                    ffmpeg_dir=_resolve_ffmpeg_dir(),
                )
            )
            supervisor_holder["sup"] = mgr

        def _worker() -> None:
            try:
                res = mgr.start_once()
                if res.get("state") == "online":
                    state["online"] = True
                    ff = "ffmpeg 就绪" if res.get("ffmpeg") else "缺 ffmpeg"
                    state["text"] = f"本机代理在线（{port}）· {ff}"
                elif res.get("state") == "port_conflict":
                    state["online"] = False
                    state["text"] = f"端口 {port} 被占用"
                else:
                    state["online"] = False
                    state["text"] = f"异常：{res.get('error', '启动失败')}"
            except Exception:
                state["online"] = False
                state["text"] = "异常：后台代理启动失败"
                _log_tray_error(sup, traceback.format_exc())

        threading.Thread(target=_worker, daemon=True).start()

    start_bg_supervisor()

    # Win32 托盘消息循环（完整 64 位签名，防止指针截断导致崩溃）
    WM_NULL = 0x0000
    WM_USER = 0x0400
    WM_TRAY = WM_USER + 20
    WM_DESTROY = 0x0002
    WM_COMMAND = 0x0111
    WM_RBUTTONUP = 0x0205
    WM_LBUTTONDBLCLK = 0x0203

    NIM_ADD = 0x00000000
    NIM_DELETE = 0x00000002
    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004
    IDI_APPLICATION = 32512

    MF_STRING = 0x0000
    MF_GRAYED = 0x0001
    MF_CHECKED = 0x0008
    MF_SEPARATOR = 0x0800
    TPM_RIGHTBUTTON = 0x0002

    CMD_OPEN_LOCAL = 1001
    CMD_OPEN_REMOTE = 1002
    CMD_SET_DIR = 1003
    CMD_RESTART = 1004
    CMD_LOGS = 1005
    CMD_AUTOSTART = 1006
    CMD_QUIT = 1007

    WNDPROCTYPE = ctypes.WINFUNCTYPE(LRESULT, HWND, UINT, WPARAM, LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", UINT),
            ("lpfnWndProc", WNDPROCTYPE),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", HINSTANCE),
            ("hIcon", HICON),
            ("hCursor", HICON),
            ("hbrBackground", HBRUSH),
            ("lpszMenuName", LPCWSTR),
            ("lpszClassName", LPCWSTR),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", DWORD),
            ("hWnd", HWND),
            ("uID", UINT),
            ("uFlags", UINT),
            ("uCallbackMessage", UINT),
            ("hIcon", HICON),
            ("szTip", wintypes.WCHAR * 128),
        ]

    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = ATOM
    user32.CreateWindowExW.argtypes = [
        DWORD, LPCWSTR, LPCWSTR, DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        HWND, HMENU, HINSTANCE, ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = HWND
    user32.DefWindowProcW.argtypes = [HWND, UINT, WPARAM, LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.LoadIconW.argtypes = [HINSTANCE, LPCWSTR]
    user32.LoadIconW.restype = HICON
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = HMENU
    user32.AppendMenuW.argtypes = [HMENU, UINT, ctypes.c_size_t, LPCWSTR]
    user32.AppendMenuW.restype = BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = BOOL
    user32.SetForegroundWindow.argtypes = [HWND]
    user32.SetForegroundWindow.restype = BOOL
    user32.TrackPopupMenu.argtypes = [HMENU, UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, HWND, ctypes.c_void_p]
    user32.TrackPopupMenu.restype = BOOL
    user32.PostMessageW.argtypes = [HWND, UINT, WPARAM, LPARAM]
    user32.PostMessageW.restype = BOOL
    user32.DestroyMenu.argtypes = [HMENU]
    user32.DestroyMenu.restype = BOOL
    user32.DestroyWindow.argtypes = [HWND]
    user32.DestroyWindow.restype = BOOL
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), HWND, UINT, UINT]
    user32.GetMessageW.restype = BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = LRESULT
    shell32.Shell_NotifyIconW.argtypes = [DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = BOOL

    def show_menu(hwnd) -> None:
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, state["text"])
        user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, f"产物目录：{state['dir']}")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, CMD_OPEN_LOCAL, "打开本机工作台")
        user32.AppendMenuW(menu, MF_STRING, CMD_OPEN_REMOTE, "打开公网工作台")
        user32.AppendMenuW(menu, MF_STRING, CMD_SET_DIR, "设置产物目录…")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, CMD_RESTART, "重启本机代理")
        user32.AppendMenuW(menu, MF_STRING, CMD_LOGS, "打开日志目录")
        auto_flags = MF_STRING | (MF_CHECKED if _is_autostart_enabled() else 0)
        user32.AppendMenuW(menu, auto_flags, CMD_AUTOSTART, "开机自动启动")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, CMD_QUIT, "退出本机伴侣")

        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(hwnd)
        user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None)
        user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(menu)

    def wnd_proc(hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                if lparam == WM_RBUTTONUP:
                    show_menu(hwnd)
                    return 0
                if lparam == WM_LBUTTONDBLCLK:
                    webbrowser.open(WORKBENCH_URL)
                    return 0
            elif msg == WM_COMMAND:
                cmd = wparam & 0xFFFF
                if cmd == CMD_OPEN_LOCAL:
                    webbrowser.open(WORKBENCH_URL)
                elif cmd == CMD_OPEN_REMOTE:
                    webbrowser.open(REMOTE_URL)
                elif cmd == CMD_SET_DIR:
                    chosen = _pick_folder_dialog(state["dir"])
                    if chosen:
                        sup.save_config_preserving(config_path, {"artifact_dir": chosen})
                        start_bg_supervisor()
                elif cmd == CMD_RESTART:
                    start_bg_supervisor()
                elif cmd == CMD_LOGS:
                    log_dir = sup.default_log_dir()
                    log_dir.mkdir(parents=True, exist_ok=True)
                    os.startfile(str(log_dir))
                elif cmd == CMD_AUTOSTART:
                    _toggle_autostart()
                elif cmd == CMD_QUIT:
                    user32.DestroyWindow(hwnd)
                return 0
            elif msg == WM_DESTROY:
                old = supervisor_holder.get("sup")
                if old is not None:
                    old.stop()
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            _log_tray_error(sup, traceback.format_exc())
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    wnd_proc_cb = WNDPROCTYPE(wnd_proc)
    hinstance = kernel32.GetModuleHandleW(None)
    class_name = "PromptWorkbenchCompanionTray"
    wc = WNDCLASSW()
    wc.lpfnWndProc = wnd_proc_cb
    wc.hInstance = hinstance
    wc.lpszClassName = class_name
    user32.RegisterClassW(ctypes.byref(wc))

    hwnd = user32.CreateWindowExW(0, class_name, APP_NAME, 0, 0, 0, 0, 0, None, None, hinstance, None)
    if not hwnd:
        err = ctypes.get_last_error()
        _log_tray_error(sup, f"CreateWindowExW 失败: last_error={err}")
        old = supervisor_holder.get("sup")
        if old is not None:
            old.stop()
        if mutex:
            kernel32.CloseHandle(mutex)
        return 1

    nid = NOTIFYICONDATAW()
    nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
    nid.hWnd = hwnd
    nid.uID = 1
    nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
    nid.uCallbackMessage = WM_TRAY
    nid.hIcon = user32.LoadIconW(None, ctypes.cast(IDI_APPLICATION, LPCWSTR))
    nid.szTip = APP_NAME
    shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

    try:
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    finally:
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
        if mutex:
            kernel32.CloseHandle(mutex)
    return 0


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdio()
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in SUPERVISOR_SUBCOMMANDS:
        try:
            sup = _load_supervisor_module()
            return int(sup.main(args))
        except SystemExit as exc:
            code = exc.code
            return int(code) if isinstance(code, int) else (0 if code is None else 1)
        except Exception:
            traceback.print_exc()
            return 1
    return run_windows_tray()


if __name__ == "__main__":
    raise SystemExit(main())
