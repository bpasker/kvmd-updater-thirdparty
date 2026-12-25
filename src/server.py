#!/usr/bin/python3 -I
# kvmd-updater-thirdparty: web updates for PiKVM
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The web API. It runs as an unprivileged user and can't install anything by itself:
it only creates request files, and systemd starts the root jobs for them (see jobs.py).

Nginx passes only the requests of logged-in users here. The dangerous ones
additionally need a password, which is checked by KVMD and never stored.
"""

import http.client
import http.server
import json
import os
import re
import signal
import socket
import socketserver
import sys
import threading
import time
import traceback  # noqa: F401  # pylint: disable=unused-import


# =====
VERSION = "0.2.2"

RUN = "/run/kvmd-updater"
WEB = f"{RUN}/web"
SOCK = f"{WEB}/updater.sock"
REQUESTS = f"{RUN}/request"
LAST = "/var/lib/kvmd-updater"
PST_SETTINGS = "/var/lib/kvmd/pst/data/kvmd-updater/settings.json"
PST_PUSHOVER = "/var/lib/kvmd/pst/data/kvmd-updater/pushover.json"
KVMD_SOCK = "/run/kvmd/kvmd.sock"

DEFAULT_SETTINGS = {"mode": "notify", "every": "day", "weekday": 6, "hour": 9}  # The same as in jobs.py
MODES = ("off", "notify", "install")
EVERY = ("day", "week", "month")

MAX_BODY = 4096
MAX_LOG = 200 * 1024
STALE_CHECKING = 1800


# =====
class ApiError(Exception):
    def __init__(self, status: int, msg: str) -> None:
        super().__init__(msg)
        self.status = status


def read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
        return (data if isinstance(data, dict) else {})
    except (OSError, ValueError):
        return {}


def get_boot_id() -> str:
    with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as file:
        return file.read().strip()


BOOT_ID = get_boot_id()


# =====
def get_install() -> dict:
    state = (read_json(f"{RUN}/install.json") or read_json(f"{LAST}/install.json"))
    if state and state.get("boot_id") != BOOT_ID:
        if state.get("status") == "running":
            state["status"] = "interrupted"
    elif state.get("status") == "installed":
        state["status"] = "rebooting"
    state.pop("boot_id", None)
    return state


def is_installing() -> bool:
    return (get_install().get("status") in ("running", "rebooting"))


def is_checking() -> bool:
    try:
        return (abs(time.time() - os.stat(f"{RUN}/checking").st_mtime) < STALE_CHECKING)
    except OSError:
        return False


def get_utc_offsets(now: float) -> list[list[int]]:
    # Pairs [since, offset] for the next 40 days, so the page can show the next scheduled time
    # in the browser's time zone, even if the clocks change before it
    step = 1800  # The clocks may change in the middle of a UTC hour
    start = int(now) // step * step
    offsets: list[list[int]] = []
    for ts in range(start, start + 40 * 24 * 3600, step):
        offset = time.localtime(ts).tm_gmtoff
        if not offsets or offsets[-1][1] != offset:
            offsets.append([ts, offset])
    return offsets


def get_state() -> dict:
    time.tzset()  # The time zone may be changed while the service is running
    now = time.time()
    return {
        "version": VERSION,
        "now": now,
        "clock": time.strftime("%H:%M %Z", time.localtime(now)),
        "utc_offsets": get_utc_offsets(now),
        "boot": BOOT_ID,
        "settings": {
            **DEFAULT_SETTINGS,
            **(read_json(f"{RUN}/settings.json") or read_json(PST_SETTINGS)),
        },
        "checking": is_checking(),
        "check": read_json(f"{RUN}/check.json"),
        "auto": read_json(f"{RUN}/auto.json"),
        "install": get_install(),
        "pushover": {
            # Only root can read the keys, so just check if they exist
            "enabled": (os.path.exists(f"{RUN}/pushover.json") or os.path.exists(PST_PUSHOVER)),
            "last": read_json(f"{RUN}/pushover-state.json"),
        },
    }


def get_log() -> str:
    for path in (f"{RUN}/install.log", f"{LAST}/install.log"):
        try:
            with open(path, "rb") as file:
                file.seek(max(0, os.fstat(file.fileno()).st_size - MAX_LOG))
                return file.read(MAX_LOG).decode("utf-8", errors="replace")
        except OSError:
            pass
    return ""


# =====
class KvmdConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(KVMD_SOCK)


_passwd_lock = threading.Lock()


def check_passwd(data: dict) -> None:
    user = data.get("user", "")
    passwd = data.get("passwd", "")
    if (
        not isinstance(user, str) or not re.fullmatch(r"[\x21-\x7e]{0,64}", user)
        or not isinstance(passwd, str) or not re.fullmatch(r"[\x20-\x7e]{0,512}", passwd)
    ):
        raise ApiError(403, "Wrong username or password")

    # One attempt at a time, with a delay after a wrong one
    with _passwd_lock:
        # If authorization is disabled in KVMD, it allows this request without a user
        headers = ({"X-KVMD-User": user, "X-KVMD-Passwd": passwd} if user else {})
        conn = KvmdConnection("localhost", timeout=30)
        try:
            conn.request("GET", "/auth/check", headers=headers)
            status = conn.getresponse().status
        except (OSError, http.client.HTTPException) as ex:
            raise ApiError(503, "Can't check the password: KVMD is not available") from ex
        finally:
            conn.close()
        if status != 200:
            time.sleep(1)
            raise ApiError(403, "Wrong username or password")


def make_request(name: str, data: (dict | None)=None) -> None:
    # Prepare the file in another directory, because systemd is watching this one
    tmp = f"{WEB}/{name}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as file:
        json.dump((data or {}), file)
    os.rename(tmp, f"{REQUESTS}/{name}")


# =====
def handle_check(_: dict) -> None:
    if is_installing():
        raise ApiError(409, "An update is being installed")
    make_request("check")


def handle_install(data: dict) -> None:
    check_passwd(data)
    if is_installing():
        raise ApiError(409, "An update is already being installed")
    make_request("install")


def handle_settings(data: dict) -> None:
    settings = {name: data.get(name, value) for (name, value) in DEFAULT_SETTINGS.items()}
    (mode, every, weekday, hour) = settings.values()
    if (
        mode not in MODES or every not in EVERY
        or type(weekday) is not int or not 0 <= weekday <= 6  # pylint: disable=unidiomatic-typecheck
        or type(hour) is not int or not 0 <= hour <= 23  # pylint: disable=unidiomatic-typecheck
    ):
        raise ApiError(400, "Invalid settings")
    if mode == "install":
        check_passwd(data)  # This allows installing updates, so it's the same as doing it by hand
    make_request("settings", settings)


def handle_pushover(data: dict) -> None:
    keys = {name: data.get(name) for name in ("user", "token")}
    for (name, value) in keys.items():
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9]{20,64}", value):
            raise ApiError(400, f"This doesn't look like a Pushover {'user key' if name == 'user' else 'API token'}")
    make_request("pushover", keys)
    make_request("pushover-test")


def handle_pushover_test(_: dict) -> None:
    make_request("pushover-test")


def handle_pushover_remove(_: dict) -> None:
    make_request("pushover", {"remove": True})


POST_HANDLERS = {
    "/check": handle_check,
    "/install": handle_install,
    "/settings": handle_settings,
    "/pushover": handle_pushover,
    "/pushover-test": handle_pushover_test,
    "/pushover-remove": handle_pushover_remove,
}


# =====
class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "kvmd-updater"
    sys_version = ""
    timeout = 30

    def address_string(self) -> str:
        return self.headers.get("X-Real-IP", "-")

    def log_request(self, code: (int | str)="-", size: (int | str)="-") -> None:
        if self.command != "GET":
            super().log_request(code, size)

    def do_GET(self) -> None:  # pylint: disable=invalid-name
        if self.path == "/state":
            self.__send(200, "application/json", json.dumps({"ok": True, "result": get_state()}))
        elif self.path == "/log":
            self.__send(200, "text/plain; charset=utf-8", get_log())
        else:
            self.__send_error(404, "Not found")

    def do_POST(self) -> None:  # pylint: disable=invalid-name
        try:
            handler = POST_HANDLERS.get(self.path)
            if handler is None:
                raise ApiError(404, "Not found")
            handler(self.__read_json())
        except ApiError as ex:
            self.__send_error(ex.status, str(ex))
        except OSError as ex:
            self.log_error("Can't handle the request: %s", ex)
            self.__send_error(500, "Internal error, see the kvmd-updater service log")
        else:
            self.__send(200, "application/json", json.dumps({"ok": True, "result": {}}))

    def __read_json(self) -> dict:
        # Other sites can't send this content type here without a permission,
        # so it protects from cross-site requests
        if self.headers.get_content_type() != "application/json":
            raise ApiError(415, "JSON is required")
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            size = -1
        if not 0 <= size <= MAX_BODY:
            raise ApiError(413, "Invalid request size")
        try:
            data = json.loads(self.rfile.read(size))
        except ValueError as ex:
            raise ApiError(400, "Invalid JSON") from ex
        if not isinstance(data, dict):
            raise ApiError(400, "Invalid JSON")
        return data

    def __send_error(self, status: int, msg: str) -> None:
        self.__send(status, "application/json", json.dumps({"ok": False, "result": {"error_msg": msg}}))

    def __send(self, status: int, content_type: str, text: str) -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32


# =====
def main() -> None:
    try:
        os.unlink(SOCK)
    except FileNotFoundError:
        pass
    signal.signal(signal.SIGTERM, (lambda *_: sys.exit(0)))
    os.umask(0o117)  # The directory has the setgid bit, so Nginx's group gets the socket
    with Server(SOCK, Handler) as server:
        os.umask(0o027)
        print(f"Listening {SOCK} ...", file=sys.stderr, flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
