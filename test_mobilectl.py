import subprocess as sp
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mobilectl as m
from install_hooks import merge


class Tests(unittest.TestCase):
    def test_boundaries(self):
        self.assertEqual([m.policy(x) for x in (29.99, 30, 49.99, 50, 79.99, 80)],
                         ["block", "review", "review", "target", "target", "ok"])
        for inputs in [([], [], 29, True), ([], [], 41, False),
                       (["phone"], [], 80, True), ([], ["42"], 90, True)]:
            with self.assertRaises(RuntimeError):
                m.check(*inputs)
        m.check([], [], 40, True)
        m.check([], [], 50, False)

    def test_hook(self):
        for cmd in ["xcrun simctl create foo", "./gradlew assembleDebug",
                    "npx @expo/agent-cli dev --ios", "npm run android",
                    "cd ios && xcodebuild -jobs 8", "npx expo run:ios",
                    "/bin/zsh -lc 'emulator -avd foo'", "adb -s foo install a.apk",
                    "npx @expo/agent-cli@latest smoke --android"]:
            for field in ("cmd", "command"):
                result = m.hook({"tool_input": {field: cmd}})
                self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny", cmd)
        for cmd in ["xcrun simctl list", "mobilectl test example ios", "git status",
                    "npx @expo/agent-cli dev --ios --plan", "npm test", "xcodebuild -version"]:
            self.assertIsNone(m.hook({"tool_input": {"command": cmd}}), cmd)

    def test_preserve_hooks(self):
        original = {"hooks": {"PreToolUse": [{"hooks": [{"command": "other"}]}]}}
        result = merge(merge(original, "run"), "run")
        groups = result["hooks"]["PreToolUse"]
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0]["hooks"][0]["command"], "other")

    def test_interprocess_lock(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "test.lock"
            program = "from mobilectl import *\nwith lease(Path(sys.argv[1]), 0): pass"
            def attempt():
                return sp.run([sys.executable, "-B", "-c", program, path], capture_output=True)
            with m.lease(path, 0):
                self.assertIn(b"RuntimeError", attempt().stderr)
            self.assertEqual(attempt().returncode, 0)

    def test_wrong_source(self):
        with patch.object(m, "git", side_effect=["a", "b"]):
            with self.assertRaises(RuntimeError):
                m.verify_source({"verify": ".", "source": "."}, None, True)
        with patch.object(m, "git", side_effect=["a", "a", " M file"]):
            with self.assertRaises(RuntimeError):
                m.verify_source({"verify": ".", "source": "."}, None, True)

    def test_release_on_failure(self):
        with patch.object(m, "run") as run:
            with self.assertRaises(ValueError):
                with m.ios_device("abc"):
                    raise ValueError
            run.assert_called_with(*m.SIM, "shutdown", "abc", timeout=60)

    def test_no_shutdown_on_failed_boot(self):
        with patch.object(m, "run", side_effect=RuntimeError) as run:
            with self.assertRaises(RuntimeError):
                with m.ios_device("other"):
                    self.fail()
            self.assertEqual(run.call_count, 1)

    def test_build_limits(self):
        with patch.object(m, "run") as run, patch.object(m, "git", return_value=""), patch.object(m, "artifact"):
            for platform, option in [("ios", "-jobs"), ("android", "--max-workers=2")]:
                m.build(Path("."), Path("."), {"scheme": "app", "ios": "id"}, platform)
                self.assertIn(option, run.call_args.args)
                if platform == "ios":
                    self.assertEqual(run.call_args.args[run.call_args.args.index("-jobs")+1], "2")

    def test_read_only_shell(self):
        for command in ["rg 'xcodebuild' README.md", "echo gradle", "gradle --version",
                        "npx @expo/agent-cli dev --web", "mobilectl preview example"]:
            self.assertIsNone(m.hook({"tool_input": {"cmd": command}}))

    def test_process_detection(self):
        with patch.object(m, "read", side_effect=[
                '{"devices":{"ios":[{"state":"Booted","name":"One"},{"state":"Shutdown","name":"Two"}]}}',
                "1 /usr/bin/xcodebuild build\n2 /bin/echo hi\n3 /java GradleWrapperMain task"]):
            self.assertEqual(m.snapshot(), (["One"], ["1", "3"]))

    def test_cache_hit_and_busy(self):
        from types import SimpleNamespace
        args = SimpleNamespace(command="test", platform="ios", reviewed=False)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            (path / "ios.hash").write_text("same")
            with (patch.object(m, "artifact", return_value=path),
                  patch.object(m, "fingerprint", return_value="same"),
                  patch.object(m, "snapshot", return_value=([], [])) as state,
                  patch.object(m, "free_space", return_value=60),
                  patch.object(m, "listening", return_value=False),
                  patch.object(m, "build") as build,
                  patch.object(m, "smoke") as smoke):
                m.native(args, {"agent_cli": __file__}, {}, path, path)
                build.assert_not_called()
                smoke.assert_called_once()
                state.return_value = (["unowned"], [])
                args.command = "build"
                with self.assertRaises(RuntimeError):
                    m.native(args, {}, {}, path, path)
                build.assert_not_called()

    def test_open_holds_until_closed(self):
        import contextlib
        import threading
        from types import SimpleNamespace
        events = []

        @contextlib.contextmanager
        def session(*_):
            events.append("start")
            try:
                yield SimpleNamespace(poll=lambda: None)
            finally:
                events.append("stop")
        with tempfile.TemporaryDirectory() as d, patch.object(m, "session", session):
            out, lock = Path(d), Path(d) / "native.lock"

            def work():
                with m.lease(lock, 0):
                    m.hold(out, out, {}, {}, "android", None, 1)
            thread = threading.Thread(target=work)
            thread.start()
            m.wait_for(lambda: events == ["start"], 5, "시작 안 됨")
            with self.assertRaises(RuntimeError):
                with m.lease(lock, 0):
                    self.fail()
            m.close(out, lock)
            thread.join(5)
            self.assertEqual(events, ["start", "stop"])
            self.assertFalse((out / "open").exists())
            with self.assertRaises(RuntimeError):
                m.close(out, lock)
            m.hold(out, out, {}, {}, "ios", None, 0)
            self.assertEqual(events, ["start", "stop"] * 2)

    def test_open_cleans_up_when_metro_dies(self):
        import contextlib
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as d, patch.object(
                m, "session", lambda *_: contextlib.nullcontext(SimpleNamespace(poll=lambda: 1))):
            with self.assertRaises(RuntimeError):
                m.hold(Path(d), Path(d), {}, {}, "ios", None, 1)
            self.assertFalse((Path(d) / "open").exists())

    def test_open_respects_busy_device(self):
        from types import SimpleNamespace
        args = SimpleNamespace(command="open", platform="ios", reviewed=False, minutes=1)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            (path / "ios.hash").write_text("same")
            with (patch.object(m, "artifact", return_value=path),
                  patch.object(m, "fingerprint", return_value="same"),
                  patch.object(m, "snapshot", return_value=(["unowned"], [])),
                  patch.object(m, "free_space", return_value=90),
                  patch.object(m, "listening", return_value=False),
                  patch.object(m, "hold") as hold):
                with self.assertRaises(RuntimeError):
                    m.native(args, {}, {}, path, path)
                hold.assert_not_called()
                m.snapshot.return_value = ([], [])
                m.native(args, {}, {}, path, path)
                hold.assert_called_once()

    def test_changed_prebuild(self):
        with patch.object(m, "run") as run, patch.object(m, "git", return_value=" M file"):
            with self.assertRaises(RuntimeError):
                m.build(Path("."), Path("."), {}, "ios")
            self.assertEqual(run.call_count, 1)
