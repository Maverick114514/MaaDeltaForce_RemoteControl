from __future__ import annotations

import json
import unittest

from agent import remote_protocol as rp


def _default_task_config(**overrides):
    cfg = {key: value for key, value in rp.DEFAULT_TASK_CONFIG.items()}
    for key, value in overrides.items():
        cfg[key] = value
    return cfg


def _envelope(command="ping", payload=None, request_id="req-1", version=1):
    return json.dumps(
        {
            "version": version,
            "request_id": request_id,
            "command": command,
            "payload": {} if payload is None else payload,
        },
        ensure_ascii=False,
    ).encode("utf-8")


class RemoteProtocolTests(unittest.TestCase):
    def test_parse_request_accepts_valid_envelope(self):
        raw = _envelope(command="start_job", payload={"task": "EnterBlackSiteEntry"}, request_id="A-1.b_2")
        parsed = rp.parse_request(raw)
        self.assertEqual(parsed["request_id"], "A-1.b_2")
        self.assertEqual(parsed["command"], "start_job")
        self.assertEqual(parsed["payload"], {"task": "EnterBlackSiteEntry"})

    def test_parse_request_rejects_bad_version_command_and_extra_fields(self):
        with self.assertRaises(rp.RemoteProtocolError) as cm:
            rp.parse_request(_envelope(version=2))
        self.assertEqual(cm.exception.code, "unsupported_version")

        with self.assertRaises(rp.RemoteProtocolError) as cm:
            rp.parse_request(_envelope(command="reboot"))
        self.assertEqual(cm.exception.code, "unknown_command")

        raw = json.loads(_envelope())
        raw["extra"] = 1
        with self.assertRaises(rp.RemoteProtocolError) as cm:
            rp.parse_request(json.dumps(raw).encode("utf-8"))
        self.assertEqual(cm.exception.code, "invalid_request")

    def test_parse_request_rejects_oversize_body_and_bad_request_id(self):
        with self.assertRaises(rp.RemoteProtocolError) as cm:
            rp.parse_request(b" " * (rp.MAX_BODY_BYTES + 1))
        self.assertEqual(cm.exception.code, "request_too_large")

        for bad_id in ("", "has space", "has\nnewline", "a" * 65):
            with self.assertRaises(rp.RemoteProtocolError) as cm:
                rp.parse_request(_envelope(request_id=bad_id))
            self.assertEqual(cm.exception.code, "invalid_request")

    def test_start_payload_rejects_unknown_task_extra_field_bad_env_level_and_non_bool_flags(self):
        base = {
            "task": "EnterBlackSiteEntry",
            "config_version": 1,
            "task_config": _default_task_config(),
        }
        cases = [
            {**base, "task": "LocalShellEntry"},
            {**base, "extra": True},
            {**base, "env": "release"},
            {**base, "level": "4"},
            {**base, "loop": 1},
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(rp.RemoteProtocolError) as cm:
                    rp.validate_start_payload(payload)
                self.assertEqual(cm.exception.code, "invalid_request")

    def test_start_payload_fills_defaults_and_accepts_all_business_flags(self):
        minimal = {
            "task": "BlackSiteCraftLoopEntry",
            "config_version": 1,
            "task_config": _default_task_config(),
        }
        result = rp.validate_start_payload(minimal)
        self.assertEqual(result["env"], "prod")
        self.assertEqual(result["level"], "all")
        for key in ("profit", "loop", "no_auto_exit", "no_auto_launch", "dry_run"):
            self.assertIs(result[key], False)

        full = {
            "task": "BlackSiteProfitLoopEntry",
            "env": "dev",
            "level": "2",
            "profit": True,
            "loop": True,
            "no_auto_exit": True,
            "no_auto_launch": True,
            "dry_run": True,
            "config_version": 1,
            "task_config": _default_task_config(
                tech=[["物品A", 2]], notify_webhook_url="https://example.com/hook"
            ),
        }
        normalized = rp.validate_start_payload(full)
        for key in ("profit", "loop", "no_auto_exit", "no_auto_launch", "dry_run"):
            self.assertIs(normalized[key], True)
        self.assertEqual(normalized["task_config"]["tech"], [["物品A", 2]])

        missing_cfg = {"task": "EnterBlackSiteEntry", "config_version": 1}
        with self.assertRaises(rp.RemoteProtocolError):
            rp.validate_start_payload(missing_cfg)
        missing_ver = {"task": "EnterBlackSiteEntry", "task_config": _default_task_config()}
        with self.assertRaises(rp.RemoteProtocolError):
            rp.validate_start_payload(missing_ver)

    def test_extract_local_task_config_strips_machine_keys_and_fills_defaults(self):
        local = {
            "local_launcher_path": "C:/launcher.exe",
            "remote_agent_port": 8765,
            "tech": [["物品A", 1]],
            "work": [],
            "medical": None,
            "auto_exit_cloud_on_wait": False,
        }
        result = rp.extract_local_task_config(local)
        self.assertEqual(set(result.keys()), rp.TASK_CONFIG_KEYS)
        self.assertEqual(result["tech"], [["物品A", 1]])
        self.assertEqual(result["armor"], [])
        self.assertEqual(result["medical"], [])
        self.assertIs(result["auto_exit_cloud_on_wait"], False)
        self.assertEqual(result["cloud_exit_min_wait"], 600)
        self.assertEqual(result["notify_webhook_url"], "")
        for key in ("local_launcher_path", "remote_agent_port"):
            self.assertNotIn(key, result)

    def test_validate_task_config_requires_exact_keys_and_rejects_bad_values(self):
        valid = _default_task_config()
        self.assertEqual(rp.validate_task_config(valid), valid)

        missing = dict(valid)
        missing.pop("tech")
        with self.assertRaises(rp.RemoteProtocolError) as cm:
            rp.validate_task_config(missing)
        self.assertEqual(cm.exception.code, "invalid_request")

        with self.assertRaises(rp.RemoteProtocolError):
            rp.validate_task_config({**valid, "extra": 1})
        with self.assertRaises(rp.RemoteProtocolError):
            rp.validate_task_config("not a mapping")

        bad_values = [
            {"auto_exit_cloud_on_wait": 1},
            {"tech": [["物品A"]]},
            {"tech": [["", 1]]},
            {"tech": [["a" * 129, 1]]},
            {"tech": [["物品A", -2]]},
            {"tech": [["物品A", "1"]]},
            {"tech": [["物品A", True]]},
            {"tech": [["物品A", 1]] * 201},
            {"cloud_exit_min_wait": 86401},
            {"cloud_wake_lead_seconds": -1},
            {"cloud_keepalive_interval": 29},
            {"stash_full_retry_interval": 7201},
            {"notify_webhook_url": "file:///tmp/hook"},
            {"notify_webhook_url": "https://example.com/" + "a" * 2048},
        ]
        for override in bad_values:
            with self.subTest(override=override):
                with self.assertRaises(rp.RemoteProtocolError) as cm:
                    rp.validate_task_config({**valid, **override})
                self.assertEqual(cm.exception.code, "invalid_request")

        payload = {
            "task": "EnterBlackSiteEntry",
            "config_version": 2,
            "task_config": valid,
        }
        with self.assertRaises(rp.RemoteProtocolError) as cm:
            rp.validate_start_payload(payload)
        self.assertEqual(cm.exception.code, "unsupported_version")

    def test_merge_effective_user_config_keeps_remote_launcher_and_overrides_task_values(self):
        base = {
            "local_launcher_path": "D:/remote/launcher.exe",
            "local_launch_timeout_seconds": 240,
            "remote_agent_port": 8765,
            "tech": [["旧物品", 9]],
            "custom_key": "keep-me",
        }
        task_cfg = _default_task_config(
            tech=[["新物品", 3]], cloud_keepalive_interval=90, notify_webhook_url="https://example.com/h"
        )
        base_copy = {key: (list(value) if isinstance(value, list) else value) for key, value in base.items()}
        task_copy = dict(task_cfg)

        merged = rp.merge_effective_user_config(base, task_cfg)
        self.assertEqual(base, base_copy)
        self.assertEqual(task_cfg, task_copy)
        self.assertEqual(merged["local_launcher_path"], "D:/remote/launcher.exe")
        self.assertEqual(merged["local_launch_timeout_seconds"], 240)
        self.assertEqual(merged["remote_agent_port"], 8765)
        self.assertEqual(merged["custom_key"], "keep-me")
        self.assertEqual(merged["tech"], [["新物品", 3]])
        self.assertEqual(merged["cloud_keepalive_interval"], 90)
        self.assertEqual(set(rp.TASK_CONFIG_KEYS) - set(merged.keys()), set())

    def test_extract_local_task_config_rejects_invalid_local_values(self):
        cases = [
            {"tech": [["物品A", -5]]},
            {"cloud_exit_min_wait": -1},
            {"notify_webhook_url": "ftp://example.com/hook"},
        ]
        for local in cases:
            with self.subTest(local=local):
                with self.assertRaises(rp.RemoteProtocolError) as cm:
                    rp.extract_local_task_config(local)
                self.assertEqual(cm.exception.code, "invalid_request")

    def test_build_start_payload_shared_by_cli_and_gui_fills_task_config(self):
        local = {
            "local_launcher_path": "C:/launcher.exe",
            "remote_agent_url": "https://example.com:8765",
            "tech": [["物品A", 1]],
            "cloud_wake_lead_seconds": 120,
        }
        payload = rp.build_start_payload(
            local,
            task="BlackSiteCraftLoopEntry",
            level="2",
            loop=True,
            dry_run=True,
        )
        self.assertEqual(payload["config_version"], 1)
        self.assertEqual(set(payload["task_config"].keys()), rp.TASK_CONFIG_KEYS)
        self.assertEqual(payload["task_config"]["tech"], [["物品A", 1]])
        self.assertEqual(payload["task_config"]["cloud_wake_lead_seconds"], 120)
        self.assertNotIn("local_launcher_path", payload)
        self.assertNotIn("remote_agent_url", payload)
        self.assertEqual(payload, rp.validate_start_payload(payload))

        with self.assertRaises(rp.RemoteProtocolError):
            rp.build_start_payload(local, task="LocalShellEntry")
        with self.assertRaises(rp.RemoteProtocolError):
            rp.build_start_payload(local, task="EnterBlackSiteEntry", level="4")
        with self.assertRaises(rp.RemoteProtocolError):
            rp.build_start_payload(local, task="EnterBlackSiteEntry", loop=1)

    def test_build_runner_argv_only_uses_whitelisted_flags_and_native_controller(self):
        payload = rp.build_start_payload(
            {"tech": [["物品A", 1]], "cloud_keepalive_interval": 90},
            task="BlackSiteProfitLoopEntry",
            env="dev",
            level="3",
            profit=True,
            loop=True,
            no_auto_exit=True,
            no_auto_launch=True,
            dry_run=True,
        )
        argv = rp.build_runner_argv("python", "maa_runner.py", payload)
        self.assertEqual(argv[:5], ["python", "-X", "utf8", "maa_runner.py", "--env"])
        self.assertIn("native", argv)
        self.assertEqual(argv[argv.index("--controller") + 1], "native")
        self.assertEqual(argv[argv.index("--task") + 1], "BlackSiteProfitLoopEntry")
        self.assertEqual(argv[argv.index("--env") + 1], "dev")
        self.assertEqual(argv[argv.index("--level") + 1], "3")
        self.assertEqual(argv[argv.index("--keepalive") + 1], "90")
        for flag in ("--profit", "--loop", "--no-auto-exit", "--no-auto-launch", "--dry-run"):
            self.assertIn(flag, argv)
        for flag in ("--controller", "--task", "--env"):
            self.assertEqual(argv.count(flag), 1)

        minimal = rp.build_start_payload({}, task="EnterBlackSiteEntry")
        minimal_argv = rp.build_runner_argv("python", "maa_runner.py", minimal)
        for flag in ("--profit", "--loop", "--no-auto-exit", "--no-auto-launch", "--dry-run"):
            self.assertNotIn(flag, minimal_argv)
        self.assertEqual(minimal_argv[minimal_argv.index("--keepalive") + 1], "180")


if __name__ == "__main__":
    unittest.main()
