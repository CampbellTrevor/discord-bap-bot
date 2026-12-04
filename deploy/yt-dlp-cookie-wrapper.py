#!/usr/bin/env python3
"""Give each extractor a private, anonymous, writable YouTube cookie jar.

The read-only published jar is never modified. Linux reclaims the anonymous
copy even when the bot cancels the entire extractor process group with SIGKILL.
Only fixed diagnostic categories may reach stderr; never provider output.
"""

import os
import re
import selectors
import signal
import stat
import subprocess
import sys
import time

COOKIE_SOURCE = "/run/bap-youtube-auth/youtube-cookies.txt"
EXTRACTOR = "/opt/yt-dlp/bin/yt-dlp"
MAX_COOKIE_BYTES = 1024 * 1024
MAX_DIAGNOSTIC_BYTES = 64 * 1024


def ip_family_arguments(value):
    # Empty/unset preserves yt-dlp's default. Never turn environment text into
    # arbitrary extractor arguments, or echo an invalid value in diagnostics.
    if value in (None, ""):
        return []
    if value == "4":
        return ["--force-ipv4"]
    if value == "6":
        return ["--force-ipv6"]
    raise ValueError("Invalid IP family")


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
        family_arguments = ip_family_arguments(os.environ.get("YOUTUBE_IP_FAMILY"))
        for signum in (signal.SIGTERM, signal.SIGINT):
            old_handlers[signum] = signal.signal(signum, terminate)
        cookie_fd = private_cookie_fd(COOKIE_SOURCE)
        if cancelled:
            return 128 + cancelled
        # pass_fds preserves only this CLOEXEC descriptor. Keep the child in the
        # bot-created process group so cancellation also reaches its JS runtime.
        child = subprocess.Popen(
            [EXTRACTOR, "--ignore-config", "--cookies", f"/proc/self/fd/{cookie_fd}",
             "--proxy", "", *family_arguments, *arguments],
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
            print(safe_diagnostic(diagnostic), file=sys.stderr)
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
