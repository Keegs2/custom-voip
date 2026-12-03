"""Settings (contract B9) and the entrypoint's gate: off unless every condition holds."""

import os
import socket
import tempfile
import unittest
from pathlib import Path

from bab import config
from bab.lua_value import to_lua

ON = {"BAB_ENABLED": "true", "BAB_PROJECT": "sandbox-project-1"}


class SettingsTest(unittest.TestCase):
    def test_off_by_default_and_defaults(self):
        s = config.settings({})
        self.assertFalse(s.enabled)
        self.assertEqual((s.location, s.model, str(s.bab_dir), s.confirm_routing, s.token_source),
                         ("us-east1", "gemini-live-2.5-flash-native-audio", "/dev/shm/bab", True, "gce"))
        self.assertFalse(config.settings({"BAB_ENABLED": "TRUE"}).enabled)

    def test_on_needs_a_project(self):
        with self.assertRaisesRegex(config.ConfigError, "BAB_PROJECT"):
            config.settings({"BAB_ENABLED": "true"})
        self.assertTrue(config.settings(ON).enabled)

    def test_bad_values_name_the_setting_never_the_value(self):
        for name, value in (("BAB_LOCATION", "us east"), ("BAB_MODEL", "a b"), ("BAB_DIR", "relative"),
                            ("BAB_DIR", "/a/../b"), ("BAB_CONFIRM_ROUTING", "yes"), ("BAB_TOKEN_SOURCE", "env"),
                            ("BAB_READY_TIMEOUT_MS", "5"), ("BAB_RENEW_AFTER_SECONDS", "x")):
            with self.assertRaisesRegex(config.ConfigError, name) as caught:
                config.settings(dict(ON, **{name: value}))
            self.assertNotIn(value, str(caught.exception).replace(name, ""))

    def test_the_vm_token_only_ever_goes_to_google_over_tls(self):
        for endpoint in ("ws://10.0.0.1:1/x", "wss://example.test/x", "wss://googleapis.com.evil.test/"):
            with self.assertRaisesRegex(config.ConfigError, "BAB_ENDPOINT"):
                config.settings(dict(ON, BAB_ENDPOINT=endpoint))
        config.settings(dict(ON, BAB_ENDPOINT="wss://us-east1-aiplatform.googleapis.com/ws/x"))
        config.settings(dict(ON, BAB_ENDPOINT="ws://127.0.0.1:9/x", BAB_TOKEN_SOURCE="file:///t"))


class TmpfsTest(unittest.TestCase):
    def table(self, text):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "mountinfo"
        path.write_text(text)
        return path

    def test_the_holding_mount_decides(self):
        table = self.table(
            "22 1 8:1 / / rw - ext4 /dev/sda1 rw\n"
            "30 22 0:25 / /dev/shm rw,nosuid - tmpfs shm rw\n"
            "31 30 0:40 / /dev/shm/bab rw - tmpfs tmpfs rw,size=16384k\n"
            "32 22 0:41 / /data\\040dir rw - tmpfs tmpfs rw\n"
            "33 22 8:2 / /var/lib rw - ext4 /dev/sda2 rw\n"
        )
        self.assertTrue(config.on_tmpfs(Path("/dev/shm/bab"), table))
        self.assertTrue(config.on_tmpfs(Path("/dev/shm/other"), table))
        self.assertTrue(config.on_tmpfs(Path("/data dir/x"), table))
        self.assertFalse(config.on_tmpfs(Path("/var/lib/bab"), table))
        self.assertFalse(config.on_tmpfs(Path("/dev/shmx"), table))
        self.assertFalse(config.on_tmpfs(Path("/dev/shm/bab"), Path("/nowhere/mountinfo")))


class GateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.module = self.dir / "mod_bab_audio.so"
        self.module.write_bytes(b"\x7fELF")
        self.bab = self.dir / "bab"
        self.bab.mkdir()
        self.mounts = self.dir / "mountinfo"
        self.mounts.write_text(f"31 30 0:40 / {self.bab} rw - tmpfs tmpfs rw\n")
        self.env = dict(ON, BAB_DIR=str(self.bab))

    def gate(self, env=None, **kwargs):
        return config.gate(env if env is not None else self.env, module=self.module, mountinfo=self.mounts, **kwargs)

    def test_every_condition_must_hold(self):
        self.assertEqual(self.gate()[1], "on")
        self.assertEqual(self.gate({}), (None, "BAB_ENABLED is not true"))
        self.assertIn("BAB_PROJECT", self.gate({"BAB_ENABLED": "true"})[1])
        self.assertEqual(self.gate(dict(self.env, BAB_DIR=str(self.dir / "missing")))[1], "BAB_DIR does not exist")
        self.mounts.write_text(f"31 30 8:1 / {self.bab} rw - ext4 /dev/sda1 rw\n")
        self.assertEqual(self.gate()[1], "BAB_DIR is not a tmpfs")
        self.mounts.write_text(f"31 30 0:40 / {self.bab} rw - tmpfs tmpfs rw\n")
        self.module.unlink()
        self.assertEqual(self.gate()[1], "the audio module is not in the image")

    def test_clean_removes_what_an_earlier_run_left(self):
        (self.bab / "x.1.result").write_text("return {}")
        if hasattr(socket, "AF_UNIX") and len(str(self.bab / "s.sock")) < 100:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.bind(str(self.bab / "s.sock"))
            sock.close()
        self.gate(clean=True)
        self.assertEqual(os.listdir(self.bab), [])


class LuaValueTest(unittest.TestCase):
    def test_values(self):
        self.assertEqual(to_lua({"a": 1, "end": True, "x-y": None, "list": [1.5, "é"]}),
                         '{a = 1, ["end"] = true, ["x-y"] = nil, list = {1.5, "\\195\\169"}}')
        self.assertEqual(to_lua({"global": 1}), '{["global"] = 1}')  # a keyword in Lua 5.5
        self.assertEqual(to_lua(float("nan")), "nil")


if __name__ == "__main__":
    unittest.main()
