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


if __name__ == "__main__":
    unittest.main()
