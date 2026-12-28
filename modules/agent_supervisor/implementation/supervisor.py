#!/usr/bin/env python3
"""Prompt Workbench 本机代理守护进程。

职责：
- 复用主仓唯一事实源 local-artifact-sync.py（不复制分叉业务逻辑）。
- 自动探测端口、避免与已有代理或未知进程冲突。
- 将内置 ffmpeg/ffprobe 与常见包管理器路径前置注入 PATH。
- 崩溃自动退避重启，退出时干净清理自建子进程。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import runpy
import signal
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_PORT = 18793
SMOKE_TEST_PORT = 18799
DEFAULT_DIR_NAME = "提示词工作台产物"
HEALTH_TIMEOUT_SEC = 1.5
STARTUP_WAIT_SEC = 10.0
MAX_CONSECUTIVE_FAILURES = 5
_SMOKE_DIR_PATTERNS = (
    re.compile(r"(?i)(?:^|[\\/])pw-builder[\\/]work[\\/]job-[^\\/]+[\\/]smoke(?:[\\/].*)?$"),
    re.compile(r"(?i)(?:^|[\\/])pw-arm64-build-[^\\/]+[\\/]smoke(?:[\\/].*)?$"),
    re.compile(r"(?i)(?:^|[\\/])pw-lan-win64-[^\\/]+[\\/]smoke(?:[\\/].*)?$"),
    re.compile(r"(?i)(?:^|[\\/])pw-companion-smoke-[^\\/]+(?:[\\/].*)?$"),
    re.compile(r"(?i)(?:^|[\\/])pw-smoke-(?:mac|win)(?:-[^\\/]+)?(?:[\\/].*)?$"),
)


def default_artifact_dir() -> Path:
    override = os.environ.get("PROMPT_WORKBENCH_DEFAULT_ARTIFACT_ROOT", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / "Documents" / DEFAULT_DIR_NAME


def default_config_path() -> Path:
    override = os.environ.get("PROMPT_WORKBENCH_SYNC_CONFIG", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "prompt-workbench-local-sync" / "config.json"
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg) if xdg else (Path.home() / ".config")
    return base / "prompt-workbench-local-sync" / "config.json"


def default_log_dir() -> Path:
    override = os.environ.get("PROMPT_WORKBENCH_LOG_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / "PromptWorkbenchCompanion"
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg) if xdg else (Path.home() / ".local" / "state")
    return base / "prompt-workbench-companion" / "logs"


def is_smoke_polluted_artifact_dir(raw_dir: str) -> bool:
    text = str(raw_dir or "").strip()
    if not text:
        return False
    return any(pat.search(text) for pat in _SMOKE_DIR_PATTERNS)


def detect_smoke_config_pollution(path: Path) -> dict[str, Any]:
    """只读检测 config.json 是否受打包冒烟测试污染，绝不改动用户自定义端口与目录。"""
    resolved = path.expanduser().resolve()
    cfg = load_config(resolved)
    issues: list[dict[str, Any]] = []
    proposed_restore: dict[str, Any] = {}

    raw_dir = str(cfg.get("artifact_dir") or "").strip()
    raw_port = cfg.get("local_port")
    try:
        parsed_port = int(raw_port) if raw_port not in (None, "") else None
    except (TypeError, ValueError):
        parsed_port = None

    if is_smoke_polluted_artifact_dir(raw_dir):
        rec_dir = str(default_artifact_dir())
        issues.append({
            "field": "artifact_dir",
            "current": raw_dir,
            "reason": "产物目录指向打包冒烟测试临时目录",
            "recommended": rec_dir,
        })
        proposed_restore["artifact_dir"] = rec_dir

    if parsed_port == SMOKE_TEST_PORT:
        issues.append({
            "field": "local_port",
            "current": parsed_port,
            "reason": f"监听端口为打包冒烟测试端口 {SMOKE_TEST_PORT}",
            "recommended": DEFAULT_PORT,
        })
        proposed_restore["local_port"] = DEFAULT_PORT

    preserved_fields = sorted(k for k in cfg.keys() if k not in proposed_restore)
    return {
        "ok": True,
        "config_path": str(resolved),
        "exists": resolved.is_file(),
        "polluted": bool(issues),
        "issues": issues,
        "current": {"artifact_dir": raw_dir or None, "local_port": parsed_port},
        "proposed_restore": proposed_restore,
        "preserved_fields": preserved_fields,
    }


def _backup_config_file(path: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = f"{path.name}.bak-{stamp}"
    candidate = path.parent / base
    idx = 1
    while candidate.exists():
        candidate = path.parent / f"{base}-{idx:02d}"
        idx += 1
    raw = path.read_bytes()
    fd, tmp_name = tempfile.mkstemp(prefix=".companion-cfg-bak-", suffix=".tmp", dir=str(path.parent))
    try:
        os.write(fd, raw)
        os.close(fd)
        try:
            os.chmod(tmp_name, 0o600)
        except OSError:
            pass
        os.replace(tmp_name, candidate)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return candidate


def repair_smoke_polluted_config(path: Path, *, confirmed: bool) -> dict[str, Any]:
    """仅在用户确认后备份原配置并恢复受打包冒烟污染的字段，不覆盖用户自定义设置。"""
    resolved = path.expanduser().resolve()
    report = detect_smoke_config_pollution(resolved)
    if not report["polluted"]:
        return {
            **report,
            "repaired": False,
            "backup_path": None,
            "message": "未检测到打包冒烟测试导致的配置污染，保留现有配置不做修改。",
        }
    if not confirmed:
        return {
            **report,
            "ok": False,
            "error_code": "CONFIRMATION_REQUIRED",
            "repaired": False,
            "backup_path": None,
            "message": "检测到打包冒烟测试污染的配置项；恢复前将先备份原配置，请用户确认后传入 --confirm 执行恢复。",
        }
    backup_path = _backup_config_file(resolved)
    save_config_preserving(resolved, report["proposed_restore"])
    return {
        "ok": True,
        "config_path": str(resolved),
        "polluted": True,
        "repaired": True,
        "backup_path": str(backup_path),
        "restored_fields": dict(report["proposed_restore"]),
        "preserved_fields": report["preserved_fields"],
        "message": f"已备份原配置至 {backup_path} 并仅恢复受冒烟测试影响的字段。",
    }


def load_config(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_config_preserving(path: Path, updates: dict[str, Any]) -> dict[str, Any]:
    """原子更新 config.json，完整保留用户已有字段（如 token/server/project_dirs）。"""
    current = load_config(path)
    merged = dict(current)
    merged.update(updates)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(merged, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".companion-cfg-", suffix=".tmp", dir=str(path.parent))
    try:
        os.write(fd, raw)
        os.close(fd)
        try:
            os.chmod(tmp_name, 0o600)
        except OSError:
            pass
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return merged


def is_port_listening(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def probe_health(port: int, timeout: float = HEALTH_TIMEOUT_SEC) -> dict[str, Any]:
    """探测 127.0.0.1:<port>/local/health 并区分 online / port_conflict / offline。"""
    url = f"http://127.0.0.1:{port}/local/health"
    req = Request(url, headers={"Accept": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            data = json.loads(body)
            if isinstance(data, dict) and data.get("ok"):
                return {
                    "state": "online",
                    "port": port,
                    "ffmpeg": bool(data.get("ffmpeg")),
                    "ffprobe": bool(data.get("ffprobe")),
                    "version": str(data.get("version") or ""),
                    "artifact_dir": str(data.get("artifact_dir") or ""),
                    "raw": data,
                }
            return {
                "state": "port_conflict",
                "port": port,
                "error": f"端口 {port} 返回了非本机代理响应",
            }
    except (HTTPError, URLError, json.JSONDecodeError, OSError, ValueError):
        if is_port_listening(port):
            return {
                "state": "port_conflict",
                "port": port,
                "error": f"端口 {port} 已被其他程序占用，无法启动本机代理",
            }
        return {"state": "offline", "port": port}


def resolve_agent_script(explicit: str | None = None) -> Path | None:
    """按优先级查找 local-artifact-sync.py：显式参数 -> 环境变量 -> 打包资源 -> 开发期同级主仓。"""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env_script = os.environ.get("PW_COMPANION_AGENT_SCRIPT", "").strip()
    if env_script:
        candidates.append(Path(env_script).expanduser())

    here = Path(__file__).resolve()
    # 打包在 .app/Contents/Resources/ 下时的相对路径
    candidates.append(here.parent / "agent" / "local-artifact-sync.py")
    candidates.append(here.parents[1] / "agent" / "local-artifact-sync.py")
    # 开发期同级主仓自动定位（不复制副本）
    for parent in here.parents:
        candidates.append(parent / "prompt-workbench-mcp" / "prompt-workbench" / "workbench" / "local-artifact-sync.py")
        candidates.append(parent / "prompt-workbench" / "workbench" / "local-artifact-sync.py")

    for path in candidates:
        if path.is_file():
            return path
    return None


def build_child_env(
    ffmpeg_dir: Path | None = None,
    *,
    config_path: Path | None = None,
    workspace_dir: Path | None = None,
    log_dir: Path | None = None,
) -> dict[str, str]:
    """构建子进程环境，确保 macOS .app 从 Finder 启动时也能找到内置或系统 ffmpeg 并继承配置隔离。"""
    env = dict(os.environ)
    extra_paths: list[str] = []
    if ffmpeg_dir and ffmpeg_dir.is_dir():
        extra_paths.append(str(ffmpeg_dir))
    if sys.platform == "darwin":
        extra_paths.extend(["/opt/homebrew/bin", "/usr/local/bin"])
    current_path = env.get("PATH", "")
    parts = [p for p in extra_paths if p] + ([current_path] if current_path else [])
    env["PATH"] = os.pathsep.join(parts)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if config_path is not None:
        env["PROMPT_WORKBENCH_SYNC_CONFIG"] = str(config_path.expanduser().resolve())
    if workspace_dir is not None:
        env["PROMPT_WORKBENCH_LOCAL_WORKSPACE"] = str(workspace_dir.expanduser().resolve())
    if log_dir is not None:
        env["PROMPT_WORKBENCH_LOG_DIR"] = str(log_dir.expanduser().resolve())
    return env


@dataclass
class SupervisorConfig:
    port: int = DEFAULT_PORT
    artifact_dir: Path = default_artifact_dir()
    config_path: Path = default_config_path()
    workspace_dir: Path | None = None
    agent_script: Path | None = None
    ffmpeg_dir: Path | None = None
    python_exe: str = sys.executable
    log_dir: Path = default_log_dir()
    poll_interval: float = 3.0
    startup_timeout: float = STARTUP_WAIT_SEC


class AgentSupervisor:
    def __init__(self, cfg: SupervisorConfig) -> None:
        self.cfg = cfg
        self.proc: subprocess.Popen[bytes] | None = None
        self.external_agent: bool = False
        self.stop_requested: bool = False
        self.consecutive_failures: int = 0
        self._log_file = None

    def _open_log(self):
        self.cfg.log_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.cfg.log_dir / "agent.log"
        # 超过 5MB 时轮转一份旧日志
        if log_path.exists() and log_path.stat().st_size > 5 * 1024 * 1024:
            backup = self.cfg.log_dir / "agent.log.1"
            try:
                os.replace(log_path, backup)
            except OSError:
                pass
        return open(log_path, "ab")

    def start_once(self) -> dict[str, Any]:
        """探测并拉起一次本机代理，等待健康检查通过或返回明确错误。"""
        health = probe_health(self.cfg.port)
        if health["state"] == "online":
            self.external_agent = True
            return {**health, "managed": False}
        if health["state"] == "port_conflict":
            return {**health, "managed": False}

        script = self.cfg.agent_script or resolve_agent_script()
        if not script or not script.is_file():
            return {
                "state": "error",
                "port": self.cfg.port,
                "managed": False,
                "error": "未找到本机代理脚本 local-artifact-sync.py",
            }

        self.cfg.artifact_dir.mkdir(parents=True, exist_ok=True)
        agent_args = [
            "--serve-only",
            "--port",
            str(self.cfg.port),
            "--dir",
            str(self.cfg.artifact_dir),
            "--config",
            str(self.cfg.config_path),
        ]
        if self.cfg.workspace_dir is not None:
            agent_args.extend(["--workspace", str(self.cfg.workspace_dir)])
        if getattr(sys, "frozen", False):
            cmd = [self.cfg.python_exe, "serve-agent", "--agent-script", str(script), "--", *agent_args]
        else:
            cmd = [self.cfg.python_exe, str(script), *agent_args]
        env = build_child_env(
            self.cfg.ffmpeg_dir,
            config_path=self.cfg.config_path,
            workspace_dir=self.cfg.workspace_dir,
            log_dir=self.cfg.log_dir,
        )
        self._log_file = self._open_log()
        self.external_agent = False
        popen_kwargs: dict[str, Any] = {
            "stdout": self._log_file,
            "stderr": subprocess.STDOUT,
            "env": env,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        else:
            popen_kwargs["start_new_session"] = True
        self.proc = subprocess.Popen(cmd, **popen_kwargs)

        deadline = time.monotonic() + self.cfg.startup_timeout
        while time.monotonic() < deadline:
            if self.stop_requested:
                self.stop()
                return {"state": "stopped", "port": self.cfg.port, "managed": True}
            if self.proc.poll() is not None:
                code = self.proc.returncode
                self._close_log()
                self.proc = None
                return {
                    "state": "error",
                    "port": self.cfg.port,
                    "managed": True,
                    "error": f"本机代理启动后立即退出（退出码 {code}），请查看日志 {self.cfg.log_dir / 'agent.log'}",
                }
            status = probe_health(self.cfg.port, timeout=1.0)
            if status["state"] == "online":
                self.consecutive_failures = 0
                return {**status, "managed": True, "pid": self.proc.pid}
            time.sleep(0.25)

        self.stop()
        return {
            "state": "error",
            "port": self.cfg.port,
            "managed": True,
            "error": f"等待本机代理启动超时（>{self.cfg.startup_timeout:.0f}s）",
        }

    def _close_log(self) -> None:
        if self._log_file is not None:
            try:
                self._log_file.close()
            except OSError:
                pass
            self._log_file = None

    def stop(self, timeout: float = 5.0) -> None:
        self.stop_requested = True
        proc = self.proc
        self.proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except OSError:
                    pass
            except OSError:
                pass
        self._close_log()

    def run_forever(self, emit_json: bool = True) -> int:
        def _emit(payload: dict[str, Any]) -> None:
            if emit_json:
                print(json.dumps(payload, ensure_ascii=False), flush=True)

        def _handle_signal(_signum, _frame) -> None:
            self.stop_requested = True

        signal.signal(signal.SIGTERM, _handle_signal)
        signal.signal(signal.SIGINT, _handle_signal)

        try:
            while not self.stop_requested:
                res = self.start_once()
                _emit(res)
                if res["state"] == "port_conflict":
                    return 2
                if res["state"] == "error":
                    self.consecutive_failures += 1
                    if self.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                        _emit({
                            "state": "failed",
                            "port": self.cfg.port,
                            "error": f"连续 {self.consecutive_failures} 次启动失败，已停止自动重试",
                        })
                        return 1
                    backoff = min(16.0, float(2 ** (self.consecutive_failures - 1)))
                    time.sleep(backoff)
                    continue

                # 进入稳定巡检循环
                while not self.stop_requested:
                    time.sleep(self.cfg.poll_interval)
                    if self.stop_requested:
                        break
                    if not self.external_agent and (self.proc is None or self.proc.poll() is not None):
                        _emit({
                            "state": "restarting",
                            "port": self.cfg.port,
                            "error": "检测到本机代理意外退出，正在自动重启",
                        })
                        self._close_log()
                        self.proc = None
                        break
                    status = probe_health(self.cfg.port)
                    _emit({**status, "managed": not self.external_agent})
                    if status["state"] != "online":
                        if self.external_agent:
                            break
                        self.stop()
                        self.stop_requested = False
                        break
        finally:
            self.stop()
        return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    raw = list(sys.argv[1:] if argv is None else argv)
    extra: list[str] = []
    if "--" in raw:
        idx = raw.index("--")
        extra = raw[idx + 1 :]
        raw = raw[:idx]
    parser = argparse.ArgumentParser(description="提示词工作台本机代理守护")
    parser.add_argument(
        "command",
        choices=["run", "status", "set-dir", "serve-agent", "check-config", "repair-config"],
        default="status",
        nargs="?",
    )
    parser.add_argument("--port", type=int, default=0, help="监听端口（默认读取配置或 18793）")
    parser.add_argument("--dir", dest="artifact_dir", default="", help="本机产物目录")
    parser.add_argument("--config", default="", help="配置文件路径")
    parser.add_argument("--workspace", default="", help="独立工作台状态目录")
    parser.add_argument("--agent-script", default="", help="local-artifact-sync.py 路径")
    parser.add_argument("--ffmpeg-dir", default="", help="内置 ffmpeg/ffprobe 所在目录")
    parser.add_argument("--python", dest="python_exe", default="", help="运行代理的 Python 可执行文件路径")
    parser.add_argument("--new-dir", default="", help="set-dir 子命令的新产物目录")
    parser.add_argument("--confirm", action="store_true", help="确认已获用户同意执行 repair-config")
    ns = parser.parse_args(raw)
    ns.extra = extra
    return ns


def _extract_cli_option(argv_list: list[str], opt_name: str) -> str:
    prefix = f"{opt_name}="
    for idx, tok in enumerate(argv_list):
        if tok == opt_name and idx + 1 < len(argv_list):
            return argv_list[idx + 1]
        if tok.startswith(prefix):
            return tok[len(prefix):]
    return ""


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_stdio()
    args = parse_args(argv)
    if args.command == "serve-agent":
        script = resolve_agent_script(args.agent_script or None)
        if not script or not script.is_file():
            print("未找到 local-artifact-sync.py", file=sys.stderr)
            return 2
        extra = list(args.extra or [])
        if extra and extra[0] == "--":
            extra = extra[1:]
        cfg_opt = args.config or _extract_cli_option(extra, "--config")
        if cfg_opt:
            resolved_cfg = str(Path(cfg_opt).expanduser().resolve())
            os.environ["PROMPT_WORKBENCH_SYNC_CONFIG"] = resolved_cfg
            if not _extract_cli_option(extra, "--config"):
                extra.extend(["--config", resolved_cfg])
        ws_opt = args.workspace or _extract_cli_option(extra, "--workspace")
        if ws_opt:
            resolved_ws = str(Path(ws_opt).expanduser().resolve())
            os.environ["PROMPT_WORKBENCH_LOCAL_WORKSPACE"] = resolved_ws
            if not _extract_cli_option(extra, "--workspace"):
                extra.extend(["--workspace", resolved_ws])
        script_dir = str(script.parent)
        if script_dir not in sys.path:
            sys.path.insert(0, script_dir)
        sys.argv = [str(script), *extra]
        runpy.run_path(str(script), run_name="__main__")
        return 0

    config_path = Path(args.config).expanduser() if args.config else default_config_path()
    os.environ["PROMPT_WORKBENCH_SYNC_CONFIG"] = str(config_path.expanduser().resolve())

    if args.command == "check-config":
        print(json.dumps(detect_smoke_config_pollution(config_path), ensure_ascii=False, indent=2))
        return 0

    if args.command == "repair-config":
        res = repair_smoke_polluted_config(config_path, confirmed=bool(args.confirm))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 2

    saved = load_config(config_path)

    port = args.port or int(saved.get("local_port") or DEFAULT_PORT)
    artifact_dir = Path(
        args.artifact_dir or saved.get("artifact_dir") or default_artifact_dir()
    ).expanduser()

    if args.command == "status":
        status = probe_health(port)
        status["config_path"] = str(config_path)
        status["artifact_dir"] = status.get("artifact_dir") or str(artifact_dir)
        print(json.dumps(status, ensure_ascii=False))
        return 0 if status["state"] == "online" else 1

    if args.command == "set-dir":
        target = args.new_dir or args.artifact_dir
        if not target:
            print(json.dumps({"ok": False, "error": "缺少 --new-dir"}, ensure_ascii=False))
            return 2
        resolved = Path(target).expanduser().resolve()
        resolved.mkdir(parents=True, exist_ok=True)
        save_config_preserving(config_path, {"artifact_dir": str(resolved)})
        print(json.dumps({"ok": True, "artifact_dir": str(resolved)}, ensure_ascii=False))
        return 0

    python_exe = args.python_exe or sys.executable
    ffmpeg_dir = Path(args.ffmpeg_dir).expanduser() if args.ffmpeg_dir else None
    script = resolve_agent_script(args.agent_script or None)
    workspace_dir = Path(args.workspace).expanduser().resolve() if args.workspace else None
    sup = AgentSupervisor(
        SupervisorConfig(
            port=port,
            artifact_dir=artifact_dir,
            config_path=config_path,
            workspace_dir=workspace_dir,
            agent_script=script,
            ffmpeg_dir=ffmpeg_dir,
            python_exe=python_exe,
        )
    )
    return sup.run_forever(emit_json=True)


if __name__ == "__main__":
    raise SystemExit(main())
