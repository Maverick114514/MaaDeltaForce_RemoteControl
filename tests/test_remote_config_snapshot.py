from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class RemoteConfigSnapshotTests(unittest.TestCase):
    def _run_python(self, script: str, env: dict[str, str]) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-X", "utf8", "-c", script],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )

    def test_user_config_path_uses_env_snapshot_without_touching_repo_config(self):
        repo_config = PROJECT_ROOT / "user_config.yaml"
        original_repo_bytes = repo_config.read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "snapshot.yaml"
            snapshot.write_text(
                json.dumps({"tech": [["物品A", 2]], "work": [], "medical": [], "armor": []}, ensure_ascii=False),
                encoding="utf-8",
            )
            expected_snapshot = snapshot.read_text(encoding="utf-8")
            script = f"""
import json
from pathlib import Path
from agent.craft_service import USER_CONFIG_PATH, load_user_config, consume_queue_item
import agent.profit_service as profit_service

expected = Path({str(snapshot)!r}).resolve()
assert USER_CONFIG_PATH == expected, str(USER_CONFIG_PATH)
assert profit_service.USER_CONFIG_PATH == expected, str(profit_service.USER_CONFIG_PATH)
assert str(Path(profit_service.USER_CONFIG_PATH)) == str(expected.resolve())
before = load_user_config()
assert before["tech"] == [["物品A", 2]], before
consume_queue_item("tech")
after = load_user_config()
assert after["tech"] == [["物品A", 1]], after
print("SNAPSHOT_OK")
"""
            env = dict(os.environ)
            env["DFMAA_USER_CONFIG"] = str(snapshot)
            proc = self._run_python(script, env)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("SNAPSHOT_OK", proc.stdout)
            self.assertNotEqual(repo_config.read_bytes(), b"")
            self.assertEqual(repo_config.read_bytes(), original_repo_bytes)
            self.assertNotEqual(snapshot.read_text(encoding="utf-8"), expected_snapshot)

        env = dict(os.environ)
        env.pop("DFMAA_USER_CONFIG", None)
        script = """
from pathlib import Path
from agent.craft_service import USER_CONFIG_PATH, CONFIG_PATH, PROJECT_ROOT
import agent.profit_service as profit_service

expected = (PROJECT_ROOT / "user_config.yaml").resolve()
assert USER_CONFIG_PATH.resolve() == expected, str(USER_CONFIG_PATH)
assert profit_service.USER_CONFIG_PATH.resolve() == expected
assert CONFIG_PATH == PROJECT_ROOT / "config.yaml"
print("DEFAULT_OK")
"""
        proc = self._run_python(script, env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("DEFAULT_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
