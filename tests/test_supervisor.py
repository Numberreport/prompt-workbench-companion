import importlib.util
import json
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUP_PATH = ROOT / "modules" / "agent_supervisor" / "implementation" / "supervisor.py"
spec = importlib.util.spec_from_file_location("companion_supervisor", SUP_PATH)
sup = importlib.util.module_from_spec(spec)
assert spec and spec.loader
sys.modules["companion_supervisor"] = sup
spec.loader.exec_module(sup)


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class SupervisorTest(unittest.TestCase):
    def test_save_config_preserves_existing_fields(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg_path.write_text(
                json.dumps({"token": "secret-tok", "server": "https://workbench.xunux.top", "local_port": 18793}),
                encoding="utf-8",
            )
            merged = sup.save_config_preserving(cfg_path, {"artifact_dir": "/tmp/demo-dir"})
            self.assertEqual(merged["token"], "secret-tok")
            self.assertEqual(merged["artifact_dir"], "/tmp/demo-dir")
            reloaded = sup.load_config(cfg_path)
            self.assertEqual(reloaded["token"], "secret-tok")
            self.assertEqual(reloaded["artifact_dir"], "/tmp/demo-dir")

    def test_probe_health_detects_port_conflict(self) -> None:
        class DummyHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"not a workbench agent")

            def log_message(self, format, *args):
                return

        port = pick_free_port()
        srv = HTTPServer(("127.0.0.1", port), DummyHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            res = sup.probe_health(port)
            self.assertEqual(res["state"], "port_conflict")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_start_and_stop_real_local_agent(self) -> None:
        agent_script = sup.resolve_agent_script()
        self.assertIsNotNone(agent_script, "开发期应能自动定位主仓 local-artifact-sync.py")
        port = pick_free_port()
        with tempfile.TemporaryDirectory() as td:
            cfg = sup.SupervisorConfig(
                port=port,
                artifact_dir=Path(td) / "artifacts",
                config_path=Path(td) / "config.json",
                agent_script=agent_script,
                log_dir=Path(td) / "logs",
                startup_timeout=10.0,
            )
            manager = sup.AgentSupervisor(cfg)
            try:
                started = manager.start_once()
                self.assertEqual(started["state"], "online", started)
                self.assertTrue(started["managed"])
                self.assertEqual(started["port"], port)

                # 再次探测应识别为已在线并复用，不报冲突
                second = sup.AgentSupervisor(cfg).start_once()
                self.assertEqual(second["state"], "online")
                self.assertFalse(second["managed"])
            finally:
                manager.stop()

            # 退出后端口应已释放
            after = sup.probe_health(port)
            self.assertEqual(after["state"], "offline")

    def test_check_and_repair_smoke_polluted_config_preserves_custom_settings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1) Polluted config requires confirmation, backs up original, restores only polluted fields
            polluted = root / "polluted.json"
            original = {
                "token": "keep-token",
                "project_dirs": {"项目1": "/data/p1"},
                "artifact_dir": r"C:\pw-builder\work\job-0.2.24-1798391240\smoke",
                "local_port": 18799,
            }
            polluted.write_text(json.dumps(original, ensure_ascii=False, indent=2), encoding="utf-8")
            orig_bytes = polluted.read_bytes()

            report = sup.detect_smoke_config_pollution(polluted)
            self.assertTrue(report["polluted"])
            self.assertEqual(set(report["proposed_restore"].keys()), {"artifact_dir", "local_port"})

            denied = sup.repair_smoke_polluted_config(polluted, confirmed=False)
            self.assertFalse(denied["ok"])
            self.assertEqual(denied["error_code"], "CONFIRMATION_REQUIRED")
            self.assertEqual(polluted.read_bytes(), orig_bytes)

            repaired = sup.repair_smoke_polluted_config(polluted, confirmed=True)
            self.assertTrue(repaired["ok"])
            self.assertTrue(repaired["repaired"])
            bak = Path(repaired["backup_path"])
            self.assertTrue(bak.is_file())
            self.assertEqual(bak.read_bytes(), orig_bytes)
            after = sup.load_config(polluted)
            self.assertEqual(after["local_port"], 18793)
            self.assertEqual(after["token"], "keep-token")
            self.assertEqual(after["project_dirs"], {"项目1": "/data/p1"})
            self.assertNotIn("pw-builder", after["artifact_dir"])

            # 2) User custom port and dir are NEVER treated as polluted
            custom = root / "custom.json"
            custom_data = {"artifact_dir": "/Users/me/MyCustomDir", "local_port": 18888, "token": "t"}
            custom.write_text(json.dumps(custom_data), encoding="utf-8")
            self.assertFalse(sup.detect_smoke_config_pollution(custom)["polluted"])
            noop = sup.repair_smoke_polluted_config(custom, confirmed=True)
            self.assertFalse(noop["repaired"])
            self.assertEqual(sup.load_config(custom), custom_data)

    def test_build_child_env_and_cli_config_inheritance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_file = Path(td) / "iso" / "config.json"
            ws_dir = Path(td) / "iso" / "workspace"
            log_dir = Path(td) / "iso" / "logs"
            env = sup.build_child_env(config_path=cfg_file, workspace_dir=ws_dir, log_dir=log_dir)
            self.assertEqual(env["PROMPT_WORKBENCH_SYNC_CONFIG"], str(cfg_file.resolve()))
            self.assertEqual(env["PROMPT_WORKBENCH_LOCAL_WORKSPACE"], str(ws_dir.resolve()))
            self.assertEqual(env["PROMPT_WORKBENCH_LOG_DIR"], str(log_dir.resolve()))


if __name__ == "__main__":
    unittest.main()
