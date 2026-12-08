import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD_PATH = ROOT / "modules" / "release_packager" / "implementation" / "build_macos.py"
spec = importlib.util.spec_from_file_location("companion_build_macos", BUILD_PATH)
builder = importlib.util.module_from_spec(spec)
assert spec and spec.loader
sys.modules["companion_build_macos"] = builder
spec.loader.exec_module(builder)


class PackagerTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "仅在 macOS 执行 .app 构建验收")
    def test_build_macos_bundle_structure(self) -> None:
        agent = builder.find_source_agent()
        with tempfile.TemporaryDirectory() as td:
            manifest = builder.build_macos_app(Path(td), agent)
            app_dir = Path(manifest["app_path"])
            self.assertTrue((app_dir / "Contents" / "Info.plist").is_file())
            self.assertTrue((app_dir / "Contents" / "MacOS" / "PromptWorkbenchCompanion").is_file())
            self.assertTrue((app_dir / "Contents" / "Resources" / "supervisor.py").is_file())
            self.assertTrue((app_dir / "Contents" / "Resources" / "agent" / "local-artifact-sync.py").is_file())
            self.assertTrue((Path(td) / "build-manifest.json").is_file())


if __name__ == "__main__":
    unittest.main()
