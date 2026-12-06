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
import threading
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
module.ROUTE_DIRECTORY = sys.argv[4]
def probe(family, timeout):
    with open(sys.argv[4] + ".probes", "a") as output:
        output.write(family + "\\n")
    return family == sys.argv[5]
module.probe_route = probe
sys.exit(module.run(sys.argv[6:]))
'''

EXTRACTOR = '''import json, os, signal, stat, subprocess, sys, time
from yt_dlp.cookies import YoutubeDLCookieJar
path = sys.argv[sys.argv.index("--cookies") + 1]
mode = sys.argv[-2]
ready = sys.argv[-1]
assert sys.argv.count("--proxy") == 1
assert sys.argv[sys.argv.index("--proxy") + 1] == os.environ.get("YOUTUBE_PROXY_URL", "")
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
        "proxyUrl": sys.argv[sys.argv.index("--proxy") + 1],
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
elif mode == "partial403":
    print("PARTIAL_AUDIO", end="")
    print("HTTP Error 403 PRIVATE_TEST_VALUE https://example.invalid/?token=SECRET", file=sys.stderr)
    sys.exit(1)
else:
    print(json.dumps(info))
'''


class IpFamilyTests(unittest.TestCase):
    def test_unset_empty_and_explicit_families(self):
        for value, expected in ((None, []), ("", []), ("auto", []), ("4", ["--force-ipv4"]), ("6", ["--force-ipv6"])):
            with self.subTest(value=value):
                self.assertEqual(wrapper.ip_family_arguments(value), expected)

    def test_invalid_environment_fails_before_cookie_access_or_spawn(self):
        for value in ("ipv6", " 6", "6 ", "46", "0", "6\nPRIVATE_TEST_VALUE", "--proxy=PRIVATE_TEST_VALUE"):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"YOUTUBE_IP_FAMILY": value, "YOUTUBE_PROXY_URL": ""}), \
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


class ProxyEndpointTests(unittest.TestCase):
    def test_empty_and_credential_free_http_socks_endpoints(self):
        self.assertEqual(wrapper.proxy_url(None), "")
        self.assertEqual(wrapper.proxy_url(""), "")
        for value in ("socks5://172.20.0.1:40001", "http://127.0.0.1:40001",
                      "https://proxy.internal:443", "socks5://[::1]:1080",
                      "http://host.docker.internal:8080"):
            with self.subTest(value=value):
                self.assertEqual(wrapper.proxy_url(value), value)

    def test_invalid_proxy_fails_before_cookie_access_route_probes_or_spawn(self):
        values = (
            "http://user:PRIVATE_TEST_VALUE@172.20.0.1:40001",
            "socks5://PRIVATE_TEST_VALUE@172.20.0.1:40001", "http://@172.20.0.1:40001",
            " http://172.20.0.1:40001", "http://172.20.0.1:40001\nPRIVATE_TEST_VALUE",
            "http://172.20.0.1:40001\n", "http://172.20.0.1:40001\t", "http://172.20.0.1:40001 ",
            "http://172.20.0.1:40001/", "http://172.20.0.1:40001/path",
            "http://172.20.0.1:40001?secret=PRIVATE_TEST_VALUE", "http://172.20.0.1:40001#PRIVATE_TEST_VALUE",
            "http://172.20.0.1:40001?", "http://172.20.0.1:40001#",
            "file:///PRIVATE_TEST_VALUE", "socks4://172.20.0.1:40001", "--proxy=PRIVATE_TEST_VALUE",
            "http://172.20.0.1:40001 --force-ipv6", "http://172.20.0.1", "http://:40001",
            "http://172.20.0.1:0", "http://172.20.0.1:65536", "http://172.20.0.1:+80",
            "http://999.20.0.1:40001", "http://172.020.0.1:40001", "http://2130706433:40001",
            "socks5://[invalid]:1080", "socks5://[fe80::1%25eth0]:1080",
            "http://bad..host:40001", "http://-proxy:40001", "http://proxy-:40001",
            "http://%31%32%37.0.0.1:40001", "http://proxy\\@other:40001",
            "http://" + "x" * 64 + ":40001", "http://" + "x" * 513 + ":40001",
        )
        for value in values:
            with self.subTest(value=value), mock.patch.dict(os.environ, {"YOUTUBE_PROXY_URL": value, "YOUTUBE_IP_FAMILY": "auto"}), \
                    mock.patch.object(wrapper.os, "getpgrp", return_value=-1, create=True), \
                    mock.patch.object(wrapper, "private_cookie_fd") as cookies, \
                    mock.patch.object(wrapper, "select_route") as route, \
                    mock.patch.object(wrapper.subprocess, "Popen") as spawn, \
                    contextlib.redirect_stdout(io.StringIO()) as stdout, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(wrapper.run([]), 1)
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(stderr.getvalue(), "YouTube authentication wrapper unavailable\n")
                cookies.assert_not_called()
                route.assert_not_called()
                spawn.assert_not_called()


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux private files and flock are required")
class RouteSelectionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="bap-route-offline-")
        self.root = Path(self.directory.name)
        self.route = str(self.root / "route")
        self.clock = 1000.0
        self.calls = []

    def tearDown(self):
        self.directory.cleanup()

    def select(self, healthy):
        def probe(family, timeout):
            self.calls.append((family, timeout))
            return family in healthy
        return wrapper.select_route(directory=self.route, probe=probe, now=lambda: self.clock)

    def test_fallback_cached_then_expired_route_can_flip_back(self):
        first = self.select({"6"})
        self.assertEqual(first["family"], "6")
        self.assertEqual([call[0] for call in self.calls], ["4", "6"])
        self.assertTrue(all(0 < call[1] <= 3 for call in self.calls))
        self.clock += 20
        self.assertEqual(self.select({"4"}), first)
        self.assertEqual(len(self.calls), 2)
        self.clock += 41
        self.assertEqual(self.select({"4"})["family"], "4")
        self.assertEqual([call[0] for call in self.calls], ["4", "6", "6", "4"])
        self.assertEqual(os.stat(self.route).st_mode & 0o777, 0o700)
        for name in ("lock", "state.json"):
            self.assertEqual(os.stat(Path(self.route) / name).st_mode & 0o777, 0o600)

    def test_both_unavailable_preserve_family_and_cache_outage(self):
        self.select({"6"})
        self.clock += 61
        state = self.select(set())
        self.assertEqual(state["family"], "6")
        self.assertFalse(state["healthy"])
        wrapper.invalidate_route(state, directory=self.route, now=lambda: self.clock)
        self.clock += 20
        self.assertEqual(self.select({"4"}), state)
        self.assertEqual([call[0] for call in self.calls], ["4", "6", "6", "4"])

    def test_failed_extractor_invalidates_matching_generation_with_cooldown(self):
        first = self.select({"4"})
        self.clock += 1
        wrapper.invalidate_route(first, directory=self.route, now=lambda: self.clock)
        self.assertEqual(self.select({"6"})["family"], "4")
        self.assertEqual(len(self.calls), 1)
        self.clock += 10
        replacement = self.select({"6"})
        self.assertEqual(replacement["family"], "6")
        wrapper.invalidate_route(first, directory=self.route, now=lambda: self.clock)
        self.assertEqual(self.select({"4"}), replacement)
        self.assertEqual(len(self.calls), 3)

    def test_single_flight_for_concurrent_extractors(self):
        calls, results = [], []
        barrier = threading.Barrier(4)
        def probe(family, timeout):
            calls.append(family)
            time.sleep(0.12)
            return True
        def select():
            barrier.wait(timeout=2)
            results.append(wrapper.select_route(directory=self.route, probe=probe))
        threads = [threading.Thread(target=select) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=3)
            self.assertFalse(thread.is_alive())
        self.assertEqual(calls, ["4"])
        self.assertEqual(len(results), 4)
        self.assertTrue(all(result == results[0] for result in results))

    def test_shared_deadline_includes_lock_wait_and_cancel_skips_probe(self):
        directory_fd = wrapper.open_route_directory(self.route)
        lock_fd = wrapper.open_route_file(directory_fd, "lock", os.O_RDWR | os.O_CREAT)
        wrapper.fcntl.flock(lock_fd, wrapper.fcntl.LOCK_EX)
        def sleep(delay):
            self.clock += delay
        probe = mock.Mock(return_value=True)
        try:
            result = wrapper.select_route(directory=self.route, probe=probe, now=lambda: self.clock, sleep=sleep)
            self.assertEqual(result, {"family": "4"})
            self.assertLessEqual(self.clock, 1006.001)
            probe.assert_not_called()
        finally:
            os.close(lock_fd)
            os.close(directory_fd)
        wrapper.select_route(directory=self.route, probe=probe, cancelled=lambda: True)
        probe.assert_not_called()

    def test_untrusted_directory_and_lock_never_probed(self):
        Path(self.route).mkdir(mode=0o755)
        probe = mock.Mock(return_value=True)
        self.assertEqual(wrapper.select_route(directory=self.route, probe=probe), {"family": "4"})
        Path(self.route).chmod(0o700)
        target = self.root / "private-other-file"
        target.write_text("PRIVATE_TEST_VALUE")
        (Path(self.route) / "lock").symlink_to(target)
        self.assertEqual(wrapper.select_route(directory=self.route, probe=probe), {"family": "4"})
        probe.assert_not_called()
        self.assertEqual(target.read_text(), "PRIVATE_TEST_VALUE")

    def test_corrupt_or_unbounded_state_is_not_trusted(self):
        self.select({"6"})
        state_path = Path(self.route) / "state.json"
        oversized_integer = json.dumps({"version": 1, "family": "6", "checkedAt": 10 ** 310,
                                        "probeAfter": 1000, "healthy": True})
        for payload in ("X" * 513, '{"family":"6","private":"PRIVATE_TEST_VALUE"}', "NaN", oversized_integer):
            state_path.write_text(payload)
            self.assertEqual(self.select({"4"})["family"], "4")
            self.assertNotIn("PRIVATE_TEST_VALUE", state_path.read_text())

    def test_probe_checks_status_only_and_never_reads_or_sends_cookies(self):
        for status in (200, 400, 403, 429, 500):
            connection = mock.Mock()
            response = connection.getresponse.return_value
            response.status = status
            with self.subTest(status=status), mock.patch.object(wrapper.http.client, "HTTPSConnection", return_value=connection) as constructor:
                self.assertEqual(wrapper.probe_route("4", 0.5), status == 200)
            self.assertEqual(constructor.call_args.args, ("www.youtube.com",))
            method, path, body, headers = connection.request.call_args.args
            self.assertEqual(method, "POST")
            self.assertEqual(path, "/youtubei/v1/player?prettyPrint=false")
            self.assertEqual(body, wrapper.ROUTE_BODY)
            self.assertEqual(set(headers), {"Content-Type", "Connection"})
            response.read.assert_not_called()
            connection.close.assert_called_once()

    def test_probe_wall_clock_deadline_includes_dns(self):
        class Connection:
            def __init__(self, *args, **kwargs):
                pass
            def request(self, *args):
                self._create_connection(("www.youtube.com", 443), 1)
            def close(self):
                pass
        def delayed_dns(*args):
            time.sleep(0.4)
            return []
        previous = signal.getsignal(signal.SIGALRM)
        started = time.monotonic()
        with mock.patch.object(wrapper.http.client, "HTTPSConnection", Connection), mock.patch.object(wrapper.socket, "getaddrinfo", delayed_dns):
            self.assertFalse(wrapper.probe_route("6", 0.03))
        self.assertLess(time.monotonic() - started, 0.25)
        self.assertEqual(signal.getsignal(signal.SIGALRM), previous)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0))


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

    def start(self, mode="normal", name="ready.json", ip_family=None, healthy_family="4", proxy_url=None):
        ready = self.root / name
        environment = os.environ.copy()
        environment.pop("YOUTUBE_IP_FAMILY", None)
        environment.pop("YOUTUBE_PROXY_URL", None)
        if ip_family is not None:
            environment["YOUTUBE_IP_FAMILY"] = ip_family
        if proxy_url is not None:
            environment["YOUTUBE_PROXY_URL"] = proxy_url
        process = subprocess.Popen(
            [sys.executable, str(self.launcher), str(WRAPPER), str(self.source), str(self.extractor), str(self.root / "route"), healthy_family, mode, str(ready)],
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
        self.assertEqual(info["proxyUrl"], "")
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

    def test_proxy_reaches_extractor_without_direct_route_probe_or_family_flags(self):
        for proxy in ("http://172.20.0.1:40001", "https://proxy.internal:443", "socks5://172.20.0.1:40001"):
            for family in ("auto", "4", "6"):
                with self.subTest(proxy=proxy, family=family):
                    process, _ = self.start(ip_family=family, proxy_url=proxy)
                    stdout, stderr = process.communicate(timeout=10)
                    self.assertEqual(process.returncode, 0)
                    self.assertEqual(stderr, "")
                    info = json.loads(stdout)
                    self.assertEqual(info["proxyUrl"], proxy)
                    self.assertEqual(info["familyFlags"], [])
                    self.assertEqual(info["group"], info["parentGroup"])
                    self.assertEqual(self.source.read_bytes(), FAKE_COOKIE)
                    self.assertFalse((self.root / "route.probes").exists())
                    self.assertFalse((self.root / "route").exists())
                    self.assert_fds_closed([process.pid, info["pid"]])

    def test_proxy_failure_does_not_replay_partial_stdout_or_probe_direct_routes(self):
        process, _ = self.start("partial403", ip_family="auto", proxy_url="socks5://172.20.0.1:40001")
        stdout, stderr = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(stdout, "PARTIAL_AUDIO")
        self.assertEqual(stderr, "HTTP 403\n")
        self.assertFalse((self.root / "route.probes").exists())
        self.assertFalse((self.root / "route").exists())
        self.assertEqual(self.source.read_bytes(), FAKE_COOKIE)

    def test_proxy_cancellation_still_kills_descendants_and_reclaims_private_jar(self):
        process, path = self.start("stubborn", ip_family="auto", proxy_url="socks5://172.20.0.1:40001")
        info = self.ready(process, path)
        process.send_signal(signal.SIGTERM)
        _, stderr = process.communicate(timeout=6)
        self.assertEqual(stderr, "")
        self.assertEqual(process.returncode, -signal.SIGKILL)
        self.assert_fds_closed([process.pid, info["pid"], info["descendant"]])
        self.assertEqual(self.source.read_bytes(), FAKE_COOKIE)
        self.assertFalse((self.root / "route.probes").exists())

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

    def test_auto_selects_working_family_and_does_not_retry_partial_audio(self):
        process, _ = self.start(ip_family="auto", healthy_family="6")
        stdout, stderr = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0)
        self.assertEqual(stderr, "")
        self.assertEqual(json.loads(stdout)["familyFlags"], ["--force-ipv6"])
        self.assertEqual((self.root / "route.probes").read_text(), "4\n6\n")
        process, _ = self.start("partial403", ip_family="auto", healthy_family="4")
        stdout, stderr = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(stdout, "PARTIAL_AUDIO")
        self.assertEqual(stderr, "HTTP 403\n")
        self.assertEqual((self.root / "route.probes").read_text(), "4\n6\n")
        state = json.loads((self.root / "route" / "state.json").read_text())
        self.assertEqual(state["probeAfter"], state["checkedAt"] + wrapper.ROUTE_RECHECK_SECONDS)
        self.assertEqual(self.source.read_bytes(), FAKE_COOKIE)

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
