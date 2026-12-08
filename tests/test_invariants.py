import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class InvariantsTest(unittest.TestCase):
    def test_no_forked_agent_script_in_repo(self) -> None:
        """代理脚本唯一事实源在 prompt-workbench 主仓，本仓源码树不得滞留副本。"""
        hits = [
            p for p in ROOT.rglob("local-artifact-sync.py")
            if "dist" not in p.parts and "build" not in p.parts and "workspace" not in p.parts
        ]
        self.assertEqual(hits, [], f"不应在本仓源码树保存代理脚本副本: {hits}")

    def test_required_modules_exist(self) -> None:
        for mod in ("agent_supervisor", "tray_app", "mcp_setup", "release_packager"):
            self.assertTrue((ROOT / "modules" / mod / "module.json").is_file(), mod)


if __name__ == "__main__":
    unittest.main()
