#!/usr/bin/env python3
"""组装 macOS 轻量托盘伴侣应用（.app Bundle）。

规则：
- 从 prompt-workbench 主仓实时读取 local-artifact-sync.py 与 local_channels.py，不提交副本进本仓源码树。
- 若提供 --ffmpeg-dir 或本机存在 ffmpeg/ffprobe，一并打入 .app/Contents/Resources/bin/。
- 产物与版本清单统一输出到 dist/（已被 .gitignore 忽略）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import py_compile
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SWIFT_SRC = ROOT / "modules" / "tray_app" / "implementation" / "macos" / "CompanionApp.swift"
SUPERVISOR_SRC = ROOT / "modules" / "agent_supervisor" / "implementation" / "supervisor.py"
DEFAULT_APP_NAME = "提示词工作台伴侣.app"
BUNDLE_ID = "top.xunux.prompt-workbench-companion"
APP_VERSION = "0.1.0"
MIN_MACOS_VERSION = "12.0"

_MACHO_MAGICS = frozenset({
    b"\xcf\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xce",
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",
    b"\xca\xfe\xba\xbf",
    b"\xbf\xba\xfe\xca",
})


def _normalize_swift_arch(arch_label: str = "") -> str:
    raw = (arch_label or os.uname().machine).strip().lower()
    if raw in ("x64", "x86_64", "amd64"):
        return "x86_64"
    if raw in ("arm64", "aarch64"):
        return "arm64"
    return raw


def _version_tuple(version_str: str) -> tuple[int, ...]:
    parts = [int(p) for p in version_str.strip().split(".") if p.isdigit()]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts or [0])


def _is_macho_file(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(4) in _MACHO_MAGICS
    except OSError:
        return False


def read_macho_min_macos_versions(path: Path) -> list[str]:
    out = subprocess.check_output(["otool", "-l", str(path)], text=True)
    versions: list[str] = []
    current_cmd = ""
    for raw_line in out.splitlines():
        line = raw_line.strip()
        if line.startswith("cmd "):
            current_cmd = line.split(None, 1)[1].strip()
        elif current_cmd == "LC_BUILD_VERSION" and line.startswith("minos "):
            versions.append(line.split()[1])
        elif current_cmd == "LC_VERSION_MIN_MACOSX" and line.startswith("version "):
            versions.append(line.split()[1])
    return versions


def verify_macos_bundle_min_version(app_dir: Path, max_version: str = MIN_MACOS_VERSION) -> dict[str, list[str]]:
    max_tuple = _version_tuple(max_version)
    checked: dict[str, list[str]] = {}
    violations: list[str] = []
    for path in sorted(app_dir.rglob("*")):
        if not path.is_file() or path.is_symlink() or not _is_macho_file(path):
            continue
        rel = path.relative_to(app_dir).as_posix()
        versions = read_macho_min_macos_versions(path)
        checked[rel] = versions
        for ver in versions:
            if _version_tuple(ver) > max_tuple:
                violations.append(f"{rel}: minos {ver} > {max_version}")
    exec_rel = "Contents/MacOS/PromptWorkbenchCompanion"
    if not checked.get(exec_rel):
        violations.append(f"{exec_rel}: 未读取到 macOS 最低系统版本信息")
    if violations:
        raise RuntimeError(
            f"macOS 应用包含高于最低系统要求 ({max_version}) 的二进制:\n" + "\n".join(violations)
        )
    return checked


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def find_source_agent(explicit: str | None = None) -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    candidates.extend([
        ROOT.parent / "prompt-workbench-mcp" / "prompt-workbench" / "workbench" / "local-artifact-sync.py",
        ROOT.parent / "prompt-workbench" / "workbench" / "local-artifact-sync.py",
    ])
    for p in candidates:
        if p.is_file():
            return p.resolve()
    raise FileNotFoundError("未找到主仓 local-artifact-sync.py，请通过 --agent-script 指定路径")


def find_ffmpeg_pair(explicit_dir: str | None = None) -> tuple[Path | None, Path | None]:
    if explicit_dir:
        d = Path(explicit_dir).expanduser()
        ff = d / "ffmpeg"
        fp = d / "ffprobe"
        return (ff if ff.is_file() else None, fp if fp.is_file() else None)
    ff_s = shutil.which("ffmpeg")
    fp_s = shutil.which("ffprobe")
    return (Path(ff_s) if ff_s else None, Path(fp_s) if fp_s else None)


def build_macos_app(
    out_dir: Path,
    agent_script: Path,
    ffmpeg_dir: str | None = None,
    version: str = APP_VERSION,
    supervisor_bin: str | None = None,
    create_dmg: bool = False,
    arch_label: str = "",
    runtime_dir: Path | None = None,
    ui_dir: Path | None = None,
    min_macos_version: str = MIN_MACOS_VERSION,
) -> dict:
    if sys.platform != "darwin":
        raise RuntimeError("build_macos.py 仅支持在 macOS 上运行")
    swiftc = shutil.which("swiftc")
    if not swiftc:
        raise RuntimeError("未找到 swiftc 编译器")

    # 校验主仓脚本语法
    py_compile.compile(str(agent_script), doraise=True)
    py_compile.compile(str(SUPERVISOR_SRC), doraise=True)

    app_dir = out_dir / DEFAULT_APP_NAME
    if app_dir.exists():
        shutil.rmtree(app_dir)

    macos_dir = app_dir / "Contents" / "MacOS"
    res_dir = app_dir / "Contents" / "Resources"
    agent_dir = res_dir / "agent"
    bin_dir = res_dir / "bin"
    for d in (macos_dir, res_dir, agent_dir, bin_dir):
        d.mkdir(parents=True, exist_ok=True)

    exec_path = macos_dir / "PromptWorkbenchCompanion"
    swift_arch = _normalize_swift_arch(arch_label)
    cmd = [
        swiftc,
        "-O",
        "-target",
        f"{swift_arch}-apple-macos{min_macos_version}",
        "-framework",
        "Cocoa",
        str(SWIFT_SRC),
        "-o",
        str(exec_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"swiftc 编译失败:\n{res.stderr}")
    os.chmod(exec_path, 0o755)

    # 写入 Info.plist（LSUIElement=true 表示纯菜单栏应用，不占 Dock）
    info_plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>zh_CN</string>
    <key>CFBundleExecutable</key>
    <string>PromptWorkbenchCompanion</string>
    <key>CFBundleIdentifier</key>
    <string>{BUNDLE_ID}</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>提示词工作台伴侣</string>
    <key>CFBundleDisplayName</key>
    <string>提示词工作台伴侣</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>{version}</string>
    <key>CFBundleVersion</key>
    <string>{version}</string>
    <key>LSMinimumSystemVersion</key>
    <string>{min_macos_version}</string>
    <key>LSUIElement</key>
    <true/>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
"""
    (app_dir / "Contents" / "Info.plist").write_text(info_plist, encoding="utf-8")

    # 复制守护脚本（以及可选 PyInstaller 独立二进制，实现零 Python 依赖）与主仓唯一源代理脚本
    shutil.copy2(SUPERVISOR_SRC, res_dir / "supervisor.py")
    bundled_supervisor_bin = False
    if supervisor_bin:
        sup_bin_path = Path(supervisor_bin).expanduser().resolve()
        if not sup_bin_path.is_file():
            raise FileNotFoundError(f"未找到 --supervisor-bin: {sup_bin_path}")
        shutil.copy2(sup_bin_path, bin_dir / "pw-agent-supervisor")
        os.chmod(bin_dir / "pw-agent-supervisor", 0o755)
        bundled_supervisor_bin = True
    shutil.copy2(agent_script, agent_dir / "local-artifact-sync.py")
    local_channels = agent_script.with_name("local_channels.py")
    bundled_channels = False
    if local_channels.is_file():
        py_compile.compile(str(local_channels), doraise=True)
        shutil.copy2(local_channels, agent_dir / "local_channels.py")
        bundled_channels = True
    local_runtime_py = agent_script.with_name("local_workbench_runtime.py")
    bundled_local_workbench_runtime = False
    if local_runtime_py.is_file():
        py_compile.compile(str(local_runtime_py), doraise=True)
        shutil.copy2(local_runtime_py, agent_dir / "local_workbench_runtime.py")
        bundled_local_workbench_runtime = True

    bundled_runtime = False
    if runtime_dir and runtime_dir.is_dir():
        shutil.copytree(
            runtime_dir,
            res_dir / "runtime",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        bundled_runtime = True

    bundled_ui = False
    if ui_dir and ui_dir.is_dir():
        shutil.copytree(
            ui_dir,
            res_dir / "ui",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        bundled_ui = True

    # 可选打入静态 ffmpeg / ffprobe
    ff, fp = find_ffmpeg_pair(ffmpeg_dir)
    bundled_ffmpeg = False
    bundled_ffprobe = False
    if ff:
        shutil.copy2(ff, bin_dir / "ffmpeg")
        os.chmod(bin_dir / "ffmpeg", 0o755)
        bundled_ffmpeg = True
    if fp:
        shutil.copy2(fp, bin_dir / "ffprobe")
        os.chmod(bin_dir / "ffprobe", 0o755)
        bundled_ffprobe = True

    verify_macos_bundle_min_version(app_dir, max_version=min_macos_version)

    dmg_path_str = ""
    dmg_sha256 = ""
    if create_dmg:
        arch = arch_label or os.uname().machine
        dmg_name = f"prompt-workbench-companion-{version}-macos-{arch}.dmg"
        dmg_path = out_dir / dmg_name
        if dmg_path.exists():
            dmg_path.unlink()
        dmg_stage = out_dir / "_dmg_stage"
        if dmg_stage.exists():
            shutil.rmtree(dmg_stage)
        dmg_stage.mkdir(parents=True, exist_ok=True)
        shutil.copytree(app_dir, dmg_stage / DEFAULT_APP_NAME, symlinks=True)
        os.symlink("/Applications", dmg_stage / "Applications")
        hdi = None
        for attempt in range(1, 5):
            if dmg_path.exists():
                dmg_path.unlink()
            hdi = subprocess.run(
                [
                    "hdiutil",
                    "create",
                    "-volname",
                    "PromptWorkbenchCompanion",
                    "-srcfolder",
                    str(dmg_stage),
                    "-fs",
                    "HFS+",
                    "-ov",
                    "-format",
                    "UDZO",
                    str(dmg_path),
                ],
                capture_output=True,
                text=True,
            )
            if hdi.returncode == 0:
                break
            time.sleep(3 * attempt)
        shutil.rmtree(dmg_stage, ignore_errors=True)
        if hdi is None or hdi.returncode != 0:
            raise RuntimeError(f"hdiutil 生成 dmg 失败:\n{hdi.stderr if hdi else ''}")
        dmg_path_str = str(dmg_path)
        dmg_sha256 = sha256_file(dmg_path)

    manifest = {
        "app_name": DEFAULT_APP_NAME,
        "app_path": str(app_dir),
        "dmg_path": dmg_path_str,
        "dmg_sha256": dmg_sha256,
        "bundle_id": BUNDLE_ID,
        "version": version,
        "min_macos_version": min_macos_version,
        "source_agent_script": str(agent_script),
        "source_agent_sha256": sha256_file(agent_script),
        "bundled_local_channels": bundled_channels,
        "bundled_local_workbench_runtime": bundled_local_workbench_runtime,
        "bundled_runtime": bundled_runtime,
        "bundled_ui": bundled_ui,
        "bundled_supervisor_bin": bundled_supervisor_bin,
        "bundled_ffmpeg": bundled_ffmpeg,
        "bundled_ffprobe": bundled_ffprobe,
        "executable_sha256": sha256_file(exec_path),
    }
    manifest_name = f"build-manifest-macos-{arch_label}.json" if arch_label else "build-manifest.json"
    manifest_path = out_dir / manifest_name
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建 macOS 提示词工作台本机伴侣 .app / .dmg")
    parser.add_argument("--out-dir", default=str(ROOT / "dist"), help="输出目录（默认 dist/）")
    parser.add_argument("--agent-script", default="", help="主仓 local-artifact-sync.py 路径")
    parser.add_argument("--ffmpeg-dir", default="", help="静态 ffmpeg/ffprobe 所在目录")
    parser.add_argument("--runtime-dir", default="", help="本体裁剪 runtime/ 目录")
    parser.add_argument("--ui-dir", default="", help="本体前端 ui/ 目录")
    parser.add_argument("--supervisor-bin", default="", help="PyInstaller 打包后的独立 supervisor 可执行文件")
    parser.add_argument("--dmg", action="store_true", help="同时生成 .dmg 安装包")
    parser.add_argument("--arch", default="", help="架构标签（如 arm64 / x64）")
    parser.add_argument("--version", default=APP_VERSION, help="版本号")
    parser.add_argument("--min-macos-version", default=MIN_MACOS_VERSION, help="最低兼容 macOS 版本（默认 12.0）")
    args = parser.parse_args(argv)

    agent = find_source_agent(args.agent_script or None)
    manifest = build_macos_app(
        out_dir=Path(args.out_dir).expanduser().resolve(),
        agent_script=agent,
        ffmpeg_dir=args.ffmpeg_dir or None,
        version=args.version,
        supervisor_bin=args.supervisor_bin or None,
        create_dmg=args.dmg,
        arch_label=args.arch,
        runtime_dir=Path(args.runtime_dir).expanduser().resolve() if args.runtime_dir else None,
        ui_dir=Path(args.ui_dir).expanduser().resolve() if args.ui_dir else None,
        min_macos_version=args.min_macos_version,
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
