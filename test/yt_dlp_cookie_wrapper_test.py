"""Offline Linux integration tests; use the candidate's yt-dlp Python venv.

Run: /opt/yt-dlp/bin/python test/yt_dlp_cookie_wrapper_test.py /path/to/wrapper.py
Only synthetic cookie values are used. No network requests are performed.
"""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

WRAPPER = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "deploy/yt-dlp-cookie-wrapper.py"
spec = importlib.util.spec_from_file_location("cookie_wrapper", WRAPPER)
wrapper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wrapper)
FAKE_COOKIE = b"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t2147483647\tTEST_ONLY\tSYNTHETIC_COOKIE_VALUE\n"

LAUNCHER = '''import importlib.util, sys
spec = importlib.util.spec_from_file_location("wrapper", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.COOKIE_SOURCE, module.EXTRACTOR = sys.argv[2:4]
sys.exit(module.run(sys.argv[4:]))
'''

EXTRACTOR = '''import json, os, signal, stat, subprocess, sys, time
from yt_dlp.cookies import YoutubeDLCookieJar
path = sys.argv[sys.argv.index("--cookies") + 1]
mode = sys.argv[-2]
ready = sys.argv[-1]
assert sys.argv[sys.argv.index("--proxy") + 1] == ""
assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
jar = YoutubeDLCookieJar(path)
jar.load(ignore_discard=True, ignore_expires=True)
assert len(jar) == 1
for cookie in jar:
    assert cookie.value == "SYNTHETIC_COOKIE_VALUE"
    cookie.value = "MUTATED_SYNTHETIC_COPY"
jar.save(ignore_discard=True, ignore_expires=True)
assert "MUTATED_SYNTHETIC_COPY" in open(path).read()
info = {"inode": os.stat(path).st_ino, "pid": os.getpid(), "parent": os.getppid(),
        "group": os.getpgrp(), "parentGroup": os.getpgid(os.getppid()),
        "familyFlags": [arg for arg in sys.argv if arg in ("--force-ipv4", "--force-ipv6")]}
if mode in ("hold", "stubborn"):
    if mode == "stubborn":
        code = "import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); signal.signal(signal.SIGINT, signal.SIG_IGN); os.close(2); time.sleep(60)"
        descendant = subprocess.Popen([sys.executable, "-c", code], pass_fds=(int(path.rsplit("/", 1)[1]),))
        info["descendant"] = descendant.pid
        time.sleep(0.15)
    with open(ready, "w") as output:
        json.dump(info, output)
    time.sleep(60)
elif mode == "failure":
    print("SYNTHETIC_PRIVATE_VALUE cookie SECRET_NAME https://example.invalid/private?token=SECRET_VALUE", file=sys.stderr)
    print("confirm you are not a bot", file=sys.stderr)
    sys.exit(1)
else:
    print(json.dumps(info))
'''


class IpFamilyTests(unittest.TestCase):
    def test_unset_empty_and_explicit_families(self):
        for value, expected in ((None, []), ("", []), ("4", ["--force-ipv4"]), ("6", ["--force-ipv6"])):
            with self.subTest(value=value):
                self.assertEqual(wrapper.ip_family_arguments(value), expected)

    def test_invalid_environment_fails_before_cookie_access_or_spawn(self):
        for value in ("ipv6", " 6", "6 ", "46", "0", "6\nPRIVATE_TEST_VALUE", "--proxy=PRIVATE_TEST_VALUE"):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"YOUTUBE_IP_FAMILY": value}), \
                    mock.patch.object(wrapper.os, "getpgrp", return_value=-1, create=True), \
                    mock.patch.object(wrapper, "private_cookie_fd") as cookies, \
                    mock.patch.object(wrapper.subprocess, "Popen") as spawn, \
                    contextlib.redirect_stdout(io.StringIO()) as stdout, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(wrapper.run([]), 1)
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(stderr.getvalue(), "YouTube authentication wrapper unavailable\n")
                cookies.assert_not_called()
                spawn.assert_not_called()


@unittest.skipUnless(sys.platform.startswith("linux") and hasattr(os, "memfd_create"), "Linux memfd is required")
class CookieWrapperTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="bap-cookie-offline-")
        self.root = Path(self.directory.name)
        self.source = self.root / "source.txt"
        self.source.write_bytes(FAKE_COOKIE)
        self.source.chmod(0o400)
        self.launcher = self.root / "launcher.py"
        self.launcher.write_text(LAUNCHER)
        self.extractor = self.root / "extractor.py"
        self.extractor.write_text("#!" + sys.executable + "\n" + EXTRACTOR)
        self.extractor.chmod(0o700)
        self.processes = []

    def tearDown(self):
        for process in self.processes:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate(timeout=5)
        self.directory.cleanup()

    def start(self, mode="normal", name="ready.json", ip_family=None):
        ready = self.root / name
        environment = os.environ.copy()
        environment.pop("YOUTUBE_IP_FAMILY", None)
        if ip_family is not None:
            environment["YOUTUBE_IP_FAMILY"] = ip_family
        process = subprocess.Popen(
            [sys.executable, str(self.launcher), str(WRAPPER), str(self.source), str(self.extractor), mode, str(ready)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True, env=environment,
        )
        self.processes.append(process)
        return process, ready

    def ready(self, process, path):
        for _ in range(100):
            if path.exists():
                try:
                    return json.loads(path.read_text())
                except json.JSONDecodeError:
                    pass
            if process.poll() is not None:
                self.fail("Synthetic extractor exited before readiness")
            time.sleep(0.05)
        self.fail("Synthetic extractor readiness timed out")

    def assert_fds_closed(self, pids):
        # A killed adopted child may briefly remain a zombie until PID1 reaps it;
        # zombies own no file descriptors and cannot retain the anonymous jar.
        for pid in pids:
            directory = Path(f"/proc/{pid}/fd")
            for _ in range(100):
                try:
                    state = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()[0]
                    if state in ("Z", "X") or not list(directory.iterdir()):
                        break
                except FileNotFoundError:
                    break
                except PermissionError:
                    # Exiting Linux tasks can deny /proc access before their
                    # zombie state becomes visible. Retry; never assume closed.
                    pass
                time.sleep(0.02)
            else:
                self.fail("Cancelled synthetic process retained open descriptors")

    def test_actual_cookie_jar_load_save_and_stdout(self):
        process, _ = self.start()
        stdout, stderr = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0)
        self.assertEqual(stderr, "")
        info = json.loads(stdout)
        self.assertEqual(info["group"], info["parentGroup"])
        self.assertEqual(info["familyFlags"], [])
        self.assertEqual(self.source.read_bytes(), FAKE_COOKIE)
        self.assert_fds_closed([process.pid, info["pid"]])
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["extractor.py", "launcher.py", "source.txt"])

    def test_ip_family_reaches_extractor_as_one_fixed_flag(self):
        for value, flags in (("", []), ("4", ["--force-ipv4"]), ("6", ["--force-ipv6"])):
            with self.subTest(value=value):
                process, _ = self.start(ip_family=value)
                stdout, stderr = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 0)
                self.assertEqual(stderr, "")
                self.assertEqual(json.loads(stdout)["familyFlags"], flags)
                self.assertEqual(self.source.read_bytes(), FAKE_COOKIE)

    def test_concurrent_copies_are_distinct_and_group_sigkill_reclaims_them(self):
        first, first_path = self.start("hold", "first.json")
        second, second_path = self.start("hold", "second.json")
        a, b = self.ready(first, first_path), self.ready(second, second_path)
        self.assertNotEqual(a["inode"], b["inode"])
        self.assertEqual(self.source.read_bytes(), FAKE_COOKIE)
        for process, info in ((first, a), (second, b)):
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate(timeout=5)
            self.assertEqual(process.returncode, -signal.SIGKILL)
            self.assert_fds_closed([process.pid, info["pid"]])

    def test_wrapper_term_kills_stubborn_descendant_and_reclaims_jar(self):
        process, path = self.start("stubborn")
        info = self.ready(process, path)
        process.send_signal(signal.SIGTERM)
        _, stderr = process.communicate(timeout=6)
        self.assertEqual(stderr, "")
        self.assertEqual(process.returncode, -signal.SIGKILL)
        self.assert_fds_closed([process.pid, info["pid"], info["descendant"]])
        self.assertEqual(self.source.read_bytes(), FAKE_COOKIE)

    def test_provider_stderr_is_replaced_with_fixed_category(self):
        process, _ = self.start("failure")
        stdout, stderr = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(stdout, "")
        self.assertEqual(stderr, "confirm you are not a bot\n")

    def test_invalid_source_fails_closed_without_details(self):
        self.source.chmod(0o600)
        self.source.write_bytes(FAKE_COOKIE.replace(b".youtube.com", b".google.com"))
        self.source.chmod(0o400)
        process, _ = self.start()
        stdout, stderr = process.communicate(timeout=5)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(stdout, "")
        self.assertEqual(stderr, "YouTube authentication wrapper unavailable\n")

    def test_size_permissions_and_symlinks_rejected(self):
        self.source.chmod(0o600)
        with self.assertRaises(ValueError):
            wrapper.private_cookie_fd(str(self.source))
        self.source.write_bytes(b"X" * (wrapper.MAX_COOKIE_BYTES + 1))
        self.source.chmod(0o400)
        with self.assertRaises(ValueError):
            wrapper.private_cookie_fd(str(self.source))
        link = self.root / "link.txt"
        link.symlink_to(self.source)
        with self.assertRaises(OSError):
            wrapper.private_cookie_fd(str(link))


if __name__ == "__main__":
    unittest.main()
