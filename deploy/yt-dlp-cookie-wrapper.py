#!/usr/bin/env python3
"""Give each extractor a private, anonymous, writable YouTube cookie jar.

The read-only published jar is never modified. Linux reclaims the anonymous
copy even when the bot cancels the entire extractor process group with SIGKILL.
Only fixed diagnostic categories may reach stderr; never provider output.
"""

import http.client
import ipaddress
import json
import math
import os
import re
import secrets
import selectors
import signal
import socket
import stat
import subprocess
import sys
import time

try:
    import fcntl
except ImportError:  # Explicit 4/6 modes remain importable in offline Windows tests.
    fcntl = None

COOKIE_SOURCE = "/run/bap-youtube-auth/youtube-cookies.txt"
EXTRACTOR = "/opt/yt-dlp/bin/yt-dlp"
MAX_COOKIE_BYTES = 1024 * 1024
MAX_DIAGNOSTIC_BYTES = 64 * 1024
ROUTE_DIRECTORY = "/tmp/bap-youtube-route"
ROUTE_TTL_SECONDS = 60
ROUTE_RECHECK_SECONDS = 10
ROUTE_BUDGET_SECONDS = 6
ROUTE_PROBE_SECONDS = 3
MAX_ROUTE_BYTES = 512
ROUTE_BODY = b'{"context":{"client":{"clientName":"WEB","clientVersion":"2.20261203.00.00"}},"videoId":"He322O1JWgU"}'


class RouteProbeDeadline(Exception):
    pass


def ip_family_arguments(value):
    # Empty/unset preserves yt-dlp's default. Never turn environment text into
    # arbitrary extractor arguments, or echo an invalid value in diagnostics.
    if value in (None, "", "auto"):
        return []
    if value == "4":
        return ["--force-ipv4"]
    if value == "6":
        return ["--force-ipv6"]
    raise ValueError("Invalid IP family")


def proxy_url(value):
    # This admin setting is one credential-free endpoint, never extra argv.
    # Reject URL forms that could conceal credentials, paths, or parser tricks.
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or len(value) > 512:
        raise ValueError("Invalid proxy endpoint")
    match = re.fullmatch(r"(?:https?|socks5)://(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+):([0-9]{1,5})", value)
    if not match or not 1 <= int(match[2]) <= 65535:
        raise ValueError("Invalid proxy endpoint")
    host = match[1]
    if host.startswith("["):
        ipaddress.IPv6Address(host[1:-1])
    elif re.fullmatch(r"[0-9.]+", host):
        ipaddress.IPv4Address(host)
    elif len(host) > 253 or any(not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label) for label in host.split(".")):
        raise ValueError("Invalid proxy endpoint")
    return value


def probe_route(family, timeout):
    """Check only anonymous player API reachability; never send/load cookies.

    A 200 does not assert that any recording is playable. A fixed public probe
    can eventually stop being accepted; in that case selection preserves its
    previous family and the real extractor remains the authority.
    """
    connection = None
    previous_handler = signal.getsignal(signal.SIGALRM)
    previous_timer = signal.getitimer(signal.ITIMER_REAL)

    def expired(_signum, _frame):
        raise RouteProbeDeadline()

    def connect(address, socket_timeout, source_address=None):
        selected = socket.AF_INET6 if family == "6" else socket.AF_INET
        for af, kind, protocol, _, destination in socket.getaddrinfo(address[0], address[1], selected, socket.SOCK_STREAM):
            stream = socket.socket(af, kind, protocol)
            try:
                stream.settimeout(socket_timeout)
                stream.connect(destination)
                return stream
            except BaseException as error:
                stream.close()
                if not isinstance(error, OSError):
                    raise
        raise OSError("Route unavailable")

    started = time.monotonic()
    try:
        # Socket timeout alone does not bound DNS or a sequence of addresses.
        signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, max(0.001, timeout))
        connection = http.client.HTTPSConnection("www.youtube.com", timeout=timeout)
        connection._create_connection = connect
        connection.request("POST", "/youtubei/v1/player?prettyPrint=false", ROUTE_BODY,
                           {"Content-Type": "application/json", "Connection": "close"})
        response = connection.getresponse()
        return response.status == 200  # Do not read, retain or print its body.
    except Exception:
        return False
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        if connection is not None:
            connection.close()
        signal.signal(signal.SIGALRM, previous_handler)
        if previous_timer[0]:
            signal.setitimer(signal.ITIMER_REAL, max(0.001, previous_timer[0] - (time.monotonic() - started)), previous_timer[1])


def open_route_directory(directory):
    try:
        os.mkdir(directory, 0o700)
    except FileExistsError:
        pass
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    info = os.fstat(descriptor)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        os.close(descriptor)
        raise ValueError("Invalid route directory")
    return descriptor


def open_route_file(directory_fd, name, flags):
    descriptor = os.open(name, flags | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=directory_fd)
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
        os.close(descriptor)
        raise ValueError("Invalid route file")
    return descriptor


def read_route(directory_fd, now):
    try:
        descriptor = open_route_file(directory_fd, "state.json", os.O_RDONLY)
        with os.fdopen(descriptor, "rb") as stream:
            raw = stream.read(MAX_ROUTE_BYTES + 1)
        if len(raw) > MAX_ROUTE_BYTES:
            return None
        state = json.loads(raw)
        if not isinstance(state, dict) or set(state) != {"version", "family", "checkedAt", "probeAfter", "healthy"}:
            return None
        if type(state["version"]) is not int or state["version"] != 1 or state["family"] not in ("4", "6") or type(state["healthy"]) is not bool:
            return None
        if any(type(state[key]) not in (int, float) or not math.isfinite(state[key]) for key in ("checkedAt", "probeAfter")):
            return None
        if not 0 <= state["checkedAt"] <= now or not state["checkedAt"] <= state["probeAfter"] <= state["checkedAt"] + ROUTE_TTL_SECONDS:
            return None
        return state
    except (OSError, ValueError, TypeError, OverflowError):
        return None


def save_route(directory_fd, state):
    temporary = f"state-{os.getpid()}-{secrets.token_hex(4)}.tmp"
    try:
        descriptor = open_route_file(directory_fd, temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(state, stream, separators=(",", ":"), allow_nan=False)
        os.replace(temporary, "state.json", src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory_fd)
        except FileNotFoundError:
            pass


def select_route(*, directory=None, probe=None, now=None, sleep=None, cancelled=None):
    """Single-flight route checks, including bounded lock wait, before stdout.

    Both failures are cached too, avoiding a burst of probes during an outage.
    A file/lock problem falls back to IPv4 without accessing untrusted state.
    """
    directory = directory or ROUTE_DIRECTORY
    probe, now, sleep = probe or probe_route, now or time.monotonic, sleep or time.sleep
    cancelled = cancelled or (lambda: False)
    fallback = {"family": "4"}
    directory_fd = lock_fd = None
    deadline = now() + ROUTE_BUDGET_SECONDS
    try:
        directory_fd = open_route_directory(directory)
        lock_fd = open_route_file(directory_fd, "lock", os.O_RDWR | os.O_CREAT)
        while not cancelled():
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                state = read_route(directory_fd, now())
                if state and state["probeAfter"] > now():
                    return state
                if now() >= deadline:
                    return state or fallback
                sleep(min(0.05, max(0, deadline - now())))
        else:
            return fallback
        state = read_route(directory_fd, now())
        if state and state["probeAfter"] > now():
            return state
        preferred = state["family"] if state else "4"
        chosen, healthy = preferred, False
        for family in (preferred, "6" if preferred == "4" else "4"):
            remaining = deadline - now()
            if cancelled() or remaining <= 0:
                break
            if probe(family, min(ROUTE_PROBE_SECONDS, remaining)):
                chosen, healthy = family, True
                break
        if cancelled():
            return state or fallback
        checked = now()
        state = {"version": 1, "family": chosen, "checkedAt": checked,
                 "probeAfter": checked + ROUTE_TTL_SECONDS, "healthy": healthy}
        save_route(directory_fd, state)
        return state
    except (OSError, ValueError, TypeError, AttributeError):
        return fallback
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
        if directory_fd is not None:
            os.close(directory_fd)


def invalidate_route(selection, *, directory=None, now=None):
    # Ignore stale extractor results, simultaneous checks, and an already failed
    # probe. A per-video403 must not produce unrestricted anonymous API requests.
    directory_fd = lock_fd = None
    now = now or time.monotonic
    try:
        directory_fd = open_route_directory(directory or ROUTE_DIRECTORY)
        lock_fd = open_route_file(directory_fd, "lock", os.O_RDWR | os.O_CREAT)
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = read_route(directory_fd, now())
        if state and state["healthy"] and state["family"] == selection.get("family") and state["checkedAt"] == selection.get("checkedAt"):
            state["probeAfter"] = min(state["probeAfter"], max(now(), state["checkedAt"] + ROUTE_RECHECK_SECONDS))
            save_route(directory_fd, state)
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    finally:
        if lock_fd is not None:
            os.close(lock_fd)
        if directory_fd is not None:
            os.close(directory_fd)


def validate_cookie_bytes(payload):
    if not payload or len(payload) > MAX_COOKIE_BYTES:
        raise ValueError("Invalid cookie file")
    text = payload.decode("utf-8")
    if not text.startswith(("# Netscape HTTP Cookie File", "# HTTP Cookie File")):
        raise ValueError("Invalid cookie file")
    rows = 0
    for line in text.splitlines():
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != 7:
            raise ValueError("Invalid cookie file")
        domain, subdomains, path, secure, expires, name, _ = fields
        domain = domain.lower().lstrip(".")
        if not (domain == "youtube.com" or domain.endswith(".youtube.com")):
            raise ValueError("Invalid cookie domain")
        if subdomains not in ("TRUE", "FALSE") or secure not in ("TRUE", "FALSE"):
            raise ValueError("Invalid cookie file")
        if not path.startswith("/") or not name or (expires and not expires.isascii()):
            raise ValueError("Invalid cookie file")
        if expires and not expires.isdigit():
            raise ValueError("Invalid cookie file")
        rows += 1
    if not rows:
        raise ValueError("Empty cookie file")


def private_cookie_fd(source):
    source_fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(source_fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o400
                or info.st_size > MAX_COOKIE_BYTES):
            raise ValueError("Invalid cookie file permissions")
        payload = stream.read(MAX_COOKIE_BYTES + 1)
    validate_cookie_bytes(payload)
    descriptor = os.memfd_create("bap-youtube-cookie", os.MFD_CLOEXEC)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(os.dup(descriptor), "wb") as stream:
            stream.write(payload)
        os.lseek(descriptor, 0, os.SEEK_SET)
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def safe_diagnostic(raw):
    # These fixed phrases intentionally match src/media.mjs youtubeFailure().
    text = raw.decode("utf-8", errors="replace")
    text = re.sub(r"https?://[^\s\"'<>]+", "", text, flags=re.I)
    categories = (
        (r"confirm (?:that )?you(?:'|\u2019)?re not a bot|confirm you are not a bot|unusual traffic|automated (?:queries|requests)", "confirm you are not a bot"),
        (r"\b429\b|too many requests|rate.?limit|This content isn(?:'|\u2019)t available,? try again later", "too many requests"),
        (r"\bHTTP(?:/[\d.]+)?(?:\s+(?:Error|status(?: code)?))?\s*:?\s*5\d\d\b|\b(?:connection|read|connect)timeout\b|\btimed? out\b|\bconnection (?:reset|refused|aborted)\b|\btemporary failure\b", "connection timed out"),
        (r"no supported JavaScript runtime|JavaScript runtime[^\n]*(?:not found|unavailable|unsupported)|(?:yt-dlp-ejs|challenge solver)[^\n]*(?:not installed|missing|unavailable|unsupported)|n?sig(?:nature)? extraction failed", "no supported JavaScript runtime"),
        (r"sign in|log ?in|private video|video (?:is )?private|age.restrict|members.only|drm", "sign in required"),
        (r"\b403\b|Forbidden", "HTTP 403"),
        (r"requested format is not available|no (?:video|audio|playable) formats|only images are available", "requested format is not available"),
        (r"\bvideo(?:\s+is|\s+was|\s+has been)?\s+(?:unavailable|not available|no longer available|removed|deleted)\b|\b(?:removed|deleted)\s+video\b|\bhas been (?:removed|deleted)\b|\bcopyright\b", "video unavailable"),
    )
    for pattern, message in categories:
        if re.search(pattern, text, flags=re.I):
            return message
    return "YouTube extractor unavailable"


def run(arguments):
    cookie_fd = None
    child = None
    old_handlers = {}
    cancelled = 0
    forwarded = False
    deadline = None
    diagnostic = bytearray()
    route_selection = None
    owns_group = os.getpgrp() == os.getpid()

    def kill_family():
        if owns_group:
            # This intentionally also kills this wrapper. The kernel releases
            # every inherited anonymous jar even if a JS child ignores TERM.
            os.killpg(os.getpgrp(), signal.SIGKILL)
        elif child is not None and child.poll() is None:
            child.kill()

    def terminate(signum, _frame):
        nonlocal cancelled, forwarded, deadline
        if not cancelled:
            cancelled = signum
            deadline = time.monotonic() + 3
        if child is not None and not forwarded:
            forwarded = True  # killpg also delivers the signal to this handler.
            try:
                if owns_group:
                    os.killpg(os.getpgrp(), signum)
                elif child.poll() is None:
                    child.send_signal(signum)
            except ProcessLookupError:
                pass

    try:
        configured_proxy = proxy_url(os.environ.get("YOUTUBE_PROXY_URL"))
        configured_family = os.environ.get("YOUTUBE_IP_FAMILY")
        family_arguments = ip_family_arguments(configured_family)
        if configured_proxy:
            family_arguments = []
        for signum in (signal.SIGTERM, signal.SIGINT):
            old_handlers[signum] = signal.signal(signum, terminate)
        if not configured_proxy and configured_family == "auto":
            route_selection = select_route(cancelled=lambda: bool(cancelled))
            family_arguments = ip_family_arguments(route_selection["family"])
        if cancelled:
            return 128 + cancelled
        cookie_fd = private_cookie_fd(COOKIE_SOURCE)
        if cancelled:
            return 128 + cancelled
        # pass_fds preserves only this CLOEXEC descriptor. Keep the child in the
        # bot-created process group so cancellation also reaches its JS runtime.
        child = subprocess.Popen(
            [EXTRACTOR, "--ignore-config", "--cookies", f"/proc/self/fd/{cookie_fd}",
             "--proxy", configured_proxy, *family_arguments, *arguments],
            stdin=subprocess.DEVNULL, stdout=None, stderr=subprocess.PIPE,
            pass_fds=(cookie_fd,), start_new_session=False,
        )
        if cancelled:
            terminate(cancelled, None)
        exited_at = None
        with selectors.DefaultSelector() as selector:
            selector.register(child.stderr, selectors.EVENT_READ)
            while True:
                for key, _ in selector.select(0.1):
                    chunk = os.read(key.fd, 8192)
                    if chunk:
                        diagnostic.extend(chunk)
                        del diagnostic[:-MAX_DIAGNOSTIC_BYTES]
                    else:
                        selector.unregister(key.fileobj)
                status = child.poll()
                now = time.monotonic()
                if status is not None:
                    exited_at = exited_at or now
                    if not selector.get_map() or now - exited_at >= 0.2:
                        break
                if deadline is not None and now >= deadline:
                    kill_family()
        status = child.wait()
        if cancelled:
            kill_family()
            return 128 + cancelled
        if status:
            category = safe_diagnostic(diagnostic)
            if route_selection and category in ("HTTP 403", "connection timed out"):
                invalidate_route(route_selection)
            print(category, file=sys.stderr)
        return status if status >= 0 else 128 - status
    except Exception:
        # Deliberately omit exception details, paths, cookie names and values.
        print("YouTube authentication wrapper unavailable", file=sys.stderr, flush=True)
        if child is not None:
            kill_family()
        return 1
    finally:
        if child is not None:
            if child.poll() is None:
                kill_family()
                child.wait()
            if child.stderr is not None:
                child.stderr.close()
        if cookie_fd is not None:
            os.close(cookie_fd)
        for signum, handler in old_handlers.items():
            signal.signal(signum, handler)


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
