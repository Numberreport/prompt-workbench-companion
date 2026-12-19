#!/usr/bin/env python3
"""在 Windows 上用 PyInstaller 打包免安装提示词工作台本机伴侣（含静态 ffmpeg/ffprobe）。"""
from __future__ import annotations

import argparse
import hashlib
import json
import py_compile
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TRAY_SRC = ROOT / "modules" / "tray_app" / "implementation" / "windows" / "tray_win.py"
SUPERVISOR_SRC = ROOT / "modules" / "agent_supervisor" / "implementation" / "supervisor.py"
APP_VERSION = "0.1.0"
FROZEN_HIDDEN_IMPORTS = (
    "argparse",
    "ast",
    "atexit",
    "base64",
    "binascii",
    "concurrent.futures",
    "contextlib",
    "contextvars",
    "copy",
    "dataclasses",
    "datetime",
    "difflib",
    "filecmp",
    "fractions",
    "getpass",
    "gzip",
    "hashlib",
    "hmac",
    "http",
    "http.client",
    "http.server",
    "importlib.abc",
    "importlib.machinery",
    "importlib.util",
    "io",
    "json",
    "math",
    "mimetypes",
    "queue",
    "re",
    "runpy",
    "secrets",
    "shutil",
    "signal",
    "socket",
    "subprocess",
    "tempfile",
    "threading",
    "time",
    "urllib.error",
    "urllib.parse",
    "urllib.request",
    "uuid",
    "wave",
    "winreg",
    "xml.etree.ElementTree",
    "xml.sax.saxutils",
    "zipfile",
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_windows_zip(
    out_dir: Path,
    agent_script: Path,
    ffmpeg_dir: Path | None = None,
    version: str = APP_VERSION,
    runtime_dir: Path | None = None,
    ui_dir: Path | None = None,
) -> dict:
    if sys.platform != "win32":
        raise RuntimeError("build_windows.py 仅支持在 Windows 上运行")

    py_compile.compile(str(agent_script), doraise=True)
    py_compile.compile(str(SUPERVISOR_SRC), doraise=True)
    py_compile.compile(str(TRAY_SRC), doraise=True)

    work_dir = out_dir / "_win_build"
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    stage_agent = work_dir / "agent"
    stage_agent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(agent_script, stage_agent / "local-artifact-sync.py")
    local_channels = agent_script.with_name("local_channels.py")
    if local_channels.is_file():
        shutil.copy2(local_channels, stage_agent / "local_channels.py")
    local_runtime_py = agent_script.with_name("local_workbench_runtime.py")
    bundled_local_workbench_runtime = False
    if local_runtime_py.is_file():
        py_compile.compile(str(local_runtime_py), doraise=True)
        shutil.copy2(local_runtime_py, stage_agent / "local_workbench_runtime.py")
        bundled_local_workbench_runtime = True

    extra_data_args: list[str] = []
    bundled_runtime = False
    if runtime_dir and runtime_dir.is_dir():
        extra_data_args.extend(["--add-data", f"{runtime_dir};runtime"])
        bundled_runtime = True
    bundled_ui = False
    if ui_dir and ui_dir.is_dir():
        extra_data_args.extend(["--add-data", f"{ui_dir};ui"])
        bundled_ui = True

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onedir",
        "--name",
        "提示词工作台伴侣",
        "--distpath",
        str(work_dir / "dist"),
        "--workpath",
        str(work_dir / "work"),
        "--specpath",
        str(work_dir),
        "--add-data",
        f"{SUPERVISOR_SRC};.",
        "--add-data",
        f"{stage_agent};agent",
        *extra_data_args,
        *[arg for mod in FROZEN_HIDDEN_IMPORTS for arg in ("--hidden-import", mod)],
        str(TRAY_SRC),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"PyInstaller 打包失败:\n{res.stdout}\n{res.stderr}")

    bundle_dir = work_dir / "dist" / "提示词工作台伴侣"
    bin_dir = bundle_dir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    bundled_ffmpeg = False
    bundled_ffprobe = False
    if ffmpeg_dir and ffmpeg_dir.is_dir():
        for name in ("ffmpeg.exe", "ffprobe.exe"):
            src = ffmpeg_dir / name
            if src.is_file():
                shutil.copy2(src, bin_dir / name)
                if name == "ffmpeg.exe":
                    bundled_ffmpeg = True
                else:
                    bundled_ffprobe = True

    zip_name = f"prompt-workbench-companion-{version}-windows-x64.zip"
    zip_path = out_dir / zip_name
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(bundle_dir.rglob("*")):
            if file_path.is_file():
                arcname = Path("提示词工作台伴侣") / file_path.relative_to(bundle_dir)
                zf.write(file_path, arcname)

    manifest = {
        "platform": "windows-x64",
        "version": version,
        "artifact": str(zip_path),
        "artifact_sha256": sha256_file(zip_path),
        "bundled_ffmpeg": bundled_ffmpeg,
        "bundled_ffprobe": bundled_ffprobe,
        "bundled_local_workbench_runtime": bundled_local_workbench_runtime,
        "bundled_runtime": bundled_runtime,
        "bundled_ui": bundled_ui,
    }
    (out_dir / "build-manifest-windows-x64.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建 Windows 提示词工作台本机伴侣便携包")
    parser.add_argument("--out-dir", default=str(ROOT / "dist"))
    parser.add_argument("--agent-script", required=True)
    parser.add_argument("--ffmpeg-dir", default="")
    parser.add_argument("--runtime-dir", default="")
    parser.add_argument("--ui-dir", default="")
    parser.add_argument("--version", default=APP_VERSION)
    args = parser.parse_args(argv)

    manifest = build_windows_zip(
        out_dir=Path(args.out_dir).expanduser().resolve(),
        agent_script=Path(args.agent_script).expanduser().resolve(),
        ffmpeg_dir=Path(args.ffmpeg_dir).expanduser().resolve() if args.ffmpeg_dir else None,
        version=args.version,
        runtime_dir=Path(args.runtime_dir).expanduser().resolve() if args.runtime_dir else None,
        ui_dir=Path(args.ui_dir).expanduser().resolve() if args.ui_dir else None,
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
