#!/usr/bin/python3 -I
# kvmd-updater-thirdparty: web updates for PiKVM
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Privileged jobs. They are started only by systemd and take no input from the web,
except for the request files that are validated in dispatch().

Everything is imported in advance: an update can replace Python itself
while the install job is still running, and a late import would fail then.
Only the standard library is used, so the package doesn't depend on a Python version.
"""

import base64
import datetime
import encodings.idna  # noqa: F401  # pylint: disable=unused-import
import fcntl
import grp
import http.client
import io
import json
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import traceback  # noqa: F401  # pylint: disable=unused-import
import urllib.parse

from collections.abc import Iterator


# =====
RUN = "/run/kvmd-updater"
REQUESTS = f"{RUN}/request"
SETTINGS = f"{RUN}/settings.json"
CHECK = f"{RUN}/check.json"
CHECKING = f"{RUN}/checking"
AUTO = f"{RUN}/auto.json"
AUTO_MARK = f"{RUN}/automatic"
INSTALL = f"{RUN}/install.json"
LOG = f"{RUN}/install.log"
MANIFEST = f"{RUN}/manifest.yaml"

# Survives a reboot. It's on the root filesystem, which is writable after an update.
LAST = "/var/lib/kvmd-updater"

# Survives a reboot and can be written without making the root filesystem writable
PST = "/var/lib/kvmd/pst/data/kvmd-updater"
PST_SETTINGS = f"{PST}/settings.json"

# The keys are readable only by root. The web service can replace them, but can't read them.
PUSHOVER = f"{RUN}/pushover.json"
PST_PUSHOVER = f"{PST}/pushover.json"
PUSHOVER_STATE = f"{RUN}/pushover-state.json"
PUSHOVER_HOST = "api.pushover.net"

# What has already been reported, to not repeat the same notifications
NOTIFIED = f"{RUN}/notified.json"
PST_NOTIFIED = f"{PST}/notified.json"

KVMD_SOCK = "/run/kvmd/kvmd.sock"

# The weekday is used for "week", and for "month": then it's the first such day of the month. 0 is Monday.
DEFAULT_SETTINGS = {"mode": "notify", "every": "day", "weekday": 6, "hour": 9, "ts": 0}
MODES = ("off", "notify", "install")
EVERY = ("day", "week", "month")

# pikvm-update doesn't count its own package as an update, so do the same
UPDATER_PACKAGE = "pikvm-os-updater"

RETRY_FAILED_CHECK = 3600
FRESH_CHECK = 600
AUTO_WINDOW_HOURS = 3
LOG_LIMIT = 2 * 1024 * 1024
WS_LIMIT = 4 * 1024 * 1024
REBOOT_DELAY = 8
REPORT_WITHIN = 24 * 3600  # Don't report old updates if Pushover is turned on later
REMIND_EVERY = 7 * 24 * 3600

ENV = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/bin",
    "HOME": "/root",
    "LC_ALL": "C",
    "LANG": "C",
}


# =====
def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def write_file(path: str, text: str, mode: int=0o644) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as file:
        os.fchmod(file.fileno(), mode)
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    os.replace(tmp, path)


def write_json(path: str, data: dict, mode: int=0o644) -> None:
    write_file(path, json.dumps(data), mode)


def read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
        return (data if isinstance(data, dict) else {})
    except (OSError, ValueError):
        return {}


def remove(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def run_with_pst(*cmd: str) -> bool:
    # Makes the persistent storage writable while the command is running
    try:
        proc = subprocess.run(
            ["kvmd-pstrun", "--", *cmd],
            env=ENV, stdin=subprocess.DEVNULL, timeout=60, check=False,
        )
        return (proc.returncode == 0)
    except (OSError, subprocess.SubprocessError) as ex:
        log(f"Can't run kvmd-pstrun: {ex}")
        return False


def get_boot_id() -> str:
    with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as file:
        return file.read().strip()


def take_lock(wait: bool=False) -> (int | None):
    fd = os.open(f"{RUN}/lock", os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        return fd
    except BlockingIOError:
        os.close(fd)
        return None


def redact(line: str) -> str:
    # pikvm-update prints its commands, including TAILSCALE_FLAGS with a possible auth key
    line = re.sub(r"(--auth-?key[= ]+)\S+", r"\1[hidden]", line)
    return re.sub(r"tskey-[\w-]+", "[hidden]", line)


# ===== Settings
def validate_settings(data: object) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Settings must be an object")
    mode = data.get("mode")
    every = data.get("every", DEFAULT_SETTINGS["every"])  # Before 0.2.0 it was always every day
    weekday = data.get("weekday", DEFAULT_SETTINGS["weekday"])
    hour = data.get("hour")
    if mode not in MODES:
        raise ValueError("Invalid mode")
    if every not in EVERY:
        raise ValueError("Invalid schedule")
    if type(weekday) is not int or not 0 <= weekday <= 6:  # pylint: disable=unidiomatic-typecheck
        raise ValueError("Invalid weekday")
    if type(hour) is not int or not 0 <= hour <= 23:  # pylint: disable=unidiomatic-typecheck
        raise ValueError("Invalid hour")
    ts = data.get("ts")
    return {
        "mode": mode,
        "every": every,
        "weekday": weekday,
        "hour": hour,
        "ts": (ts if isinstance(ts, (int, float)) else 0),
    }


def load_settings() -> dict:
    for path in (SETTINGS, PST_SETTINGS):
        try:
            return validate_settings(read_json(path))
        except ValueError:
            pass
    return dict(DEFAULT_SETTINGS)


def save_settings(data: object) -> None:
    settings = validate_settings(data)
    settings["ts"] = time.time()
    write_json(SETTINGS, settings)
    saved = run_with_pst("install", "-D", "-m644", SETTINGS, PST_SETTINGS)
    if not saved:
        log("The settings are applied, but will be lost after a reboot")
    write_json(SETTINGS, {**settings, "saved": saved})
    remove(AUTO)
    update_manifest()


# ===== Pushover
def load_pushover() -> dict:
    return (read_json(PUSHOVER) or read_json(PST_PUSHOVER))


def save_pushover(data: object) -> None:
    if not isinstance(data, dict):
        raise ValueError("Pushover settings must be an object")
    if data.get("remove") is True:
        remove(PUSHOVER)
        remove(PUSHOVER_STATE)
        if os.path.exists(PST_PUSHOVER) and not run_with_pst("rm", "-f", PST_PUSHOVER):
            log("Can't remove the Pushover keys from the persistent storage")
        return
    keys = {}
    for name in ("user", "token"):
        value = data.get(name)
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9]{20,64}", value):
            raise ValueError("Invalid Pushover keys")  # Don't log the value
        keys[name] = value
    write_json(PUSHOVER, keys, 0o600)
    if not run_with_pst("install", "-D", "-m600", PUSHOVER, PST_PUSHOVER):
        log("The Pushover keys are applied, but will be lost after a reboot")


def request_pushover(keys: dict, title: str, message: str) -> (str | None):
    """
    Returns an empty string if the message is sent, a text if Pushover
    has rejected it, or None if it makes sense to try again.
    """

    body = urllib.parse.urlencode({**keys, "title": title, "message": message})
    conn = http.client.HTTPSConnection(PUSHOVER_HOST, timeout=15, context=ssl.create_default_context())
    try:
        conn.request("POST", "/1/messages.json", body, {"Content-Type": "application/x-www-form-urlencoded"})
        resp = conn.getresponse()
        text = resp.read(65536)
        if resp.status == 200:
            return ""
        if 400 <= resp.status < 500:
            try:
                errors = [str(error) for error in json.loads(text)["errors"]]
            except (ValueError, KeyError, TypeError):
                errors = []
            return ("; ".join(errors)[:300] or f"error {resp.status}")
        log(f"Pushover is not available: error {resp.status}")
    except (OSError, http.client.HTTPException) as ex:
        log(f"Can't connect to Pushover: {ex}")
    finally:
        conn.close()
    return None


def notify(title: str, message: str, attempts: int=3) -> bool:
    try:
        keys = load_pushover()
        if not keys:
            return False
        error: (str | None) = None
        for attempt in range(attempts):
            if attempt > 0:
                time.sleep(10)
            error = request_pushover(keys, title, message)
            if error is not None:
                break
        if error is None:
            error = "can't connect to Pushover"
        write_json(PUSHOVER_STATE, {"ts": time.time(), "ok": (not error), "error": error})
        log(f"Pushover: {error or 'sent'}")
        return (not error)
    except Exception as ex:  # pylint: disable=broad-except
        # Notifications must never break an update
        log(f"Can't send the notification: {ex!r}")
        return False


def get_notified() -> dict:
    return (read_json(NOTIFIED) or read_json(PST_NOTIFIED))


def update_notified(save: bool=True, **changes: object) -> None:
    write_json(NOTIFIED, {**get_notified(), **changes})
    if save:
        run_with_pst("install", "-D", "-m644", NOTIFIED, PST_NOTIFIED)


def get_own_versions(packages: list[dict]) -> dict:
    return {package["name"]: package["new"] for package in packages if package["repo"] == "pikvm"}


def is_known(own: dict, before: dict) -> bool:
    return all(before.get(name) == version for (name, version) in own.items())


def get_kvmd_text(packages: list[dict]) -> str:
    for package in packages:
        if package["name"] == "kvmd":
            return f" KVMD {package['old']} -> {package['new']}."
    return ""


def notify_available(result: dict, every: str) -> None:
    # Arch has new packages almost every day, so the daily schedule notifies only about
    # the first updates after an installation, and then about new versions of PiKVM's
    # own packages. The other ones notify each time if there is something to install.
    if not result.get("ok") or not load_pushover():
        return
    packages = result["packages"]
    own = get_own_versions(packages)
    before = get_notified().get("available")
    if not packages:
        if before is not None:
            update_notified(available=None)
        set_done(every)
        return
    if every == "day" and before is not None and is_known(own, before):
        set_done(every)
        return
    count = len(packages)
    message = f"{count} update{'' if count == 1 else 's'} available for PiKVM.{get_kvmd_text(packages)}"
    if notify("PiKVM updates available", message):
        update_notified(available=own)
        set_done(every)


def notify_blocked(result: dict, reason: str, hour: int) -> None:
    # In the automatic mode, updates are normally just installed. So notify only if it was
    # impossible all the time when it's allowed: once, then about new versions of PiKVM's
    # own packages, and with a reminder every week.
    if not load_pushover():
        return
    now = time.time()
    ok = bool(result.get("ok"))
    packages = (result.get("packages") or [])
    if ok and not packages:
        return
    own = get_own_versions(packages)
    before = (get_notified().get("blocked") or {})
    if (
        0 <= now - before.get("ts", 0) < REMIND_EVERY
        and before["ok"] == ok
        and is_known(own, before["versions"])
    ):
        return
    again = f"PiKVM will try again after {hour:02}:00."
    if ok:
        count = len(packages)
        title = "PiKVM updates are waiting"
        message = (
            f"{count} update{' was' if count == 1 else 's were'} not installed automatically: {reason}."
            f" {again}{get_kvmd_text(packages)}"
        )
    else:
        title = "PiKVM can't check for updates"
        message = f"Automatic installation was skipped. Open the Updates page to see the details. {again}"
    if notify(title, message):
        update_notified(blocked={"ts": now, "ok": ok, "versions": own})


def notify_result(state: dict, attempts: int=3) -> None:
    status = state["status"]
    if not load_pushover() or get_notified().get("install") == state["started"]:
        return
    (old, new) = (state.get("kvmd_old"), state.get("kvmd_new"))
    paused = (" Automatic updates are paused." if load_settings()["mode"] == "install" else "")
    if status == "installed":
        title = "PiKVM is updated"
        message = "The updates are installed and PiKVM is back online."
        if old and new and old != new:
            message += f" KVMD {old} -> {new}."
    elif status == "interrupted":
        title = "PiKVM update was interrupted"
        message = f"PiKVM restarted during the update. Open the Updates page and install the updates again.{paused}"
    elif status == "config-broken":
        title = "PiKVM needs attention"
        message = f"The updates are installed, but KVMD's configuration has an error. Don't restart PiKVM until it's fixed.{paused}"
    elif status == "failed":
        title = "PiKVM update failed"
        message = f"Open the Updates page to see the log.{paused}"
    else:
        return
    if notify(title, message, attempts):
        update_notified(install=state["started"], **({"available": None, "blocked": None} if status == "installed" else {}))


def report() -> None:
    # Runs after every boot. An installed update is reported only here,
    # because the main thing is that PiKVM has come back after it.
    state = read_json(f"{LAST}/install.json")
    if (
        state
        and state.get("boot_id") != get_boot_id()
        and abs(time.time() - state["started"]) < REPORT_WITHIN
    ):
        if state["status"] == "running":
            state["status"] = "interrupted"
        notify_result(state, attempts=30)


def pushover_test() -> None:
    if not notify("PiKVM", "Test notification: Pushover works."):
        sys.exit(1)


# ===== Check
def pacman(db: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["pacman", "--dbpath", db, "--logfile", "/dev/null", *args],
        env=ENV, stdin=subprocess.DEVNULL, capture_output=True,
        text=True, errors="replace", timeout=600, check=False,
    )


def get_error_text(proc: subprocess.CompletedProcess) -> str:
    lines = [
        line.strip()
        for line in (proc.stderr + "\n" + proc.stdout).splitlines()
        if line.startswith(("error:", "::")) and not line.startswith(":: Synchronizing")
    ]
    return "\n".join(lines)[-2000:] or f"pacman has failed with code {proc.returncode}"


def find_updates() -> dict:
    # The databases go to a temporary directory, so the root filesystem
    # remains read-only and the real pacman databases are never touched.
    with tempfile.TemporaryDirectory(prefix="kvmd-updater-") as db:
        os.chmod(db, 0o755)  # pacman may download files as an unprivileged user
        real = subprocess.run(
            ["pacman-conf", "DBPath"],
            env=ENV, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True,
        ).stdout.strip()
        os.symlink(os.path.join(real, "local"), os.path.join(db, "local"))

        proc = pacman(db, "-Sy")
        if proc.returncode != 0:
            return {"ok": False, "kind": "download", "error": get_error_text(proc)}

        proc = pacman(db, "-Su", "--print-format", "%r %n %v %s")
        if proc.returncode != 0:
            return {"ok": False, "kind": "resolve", "error": get_error_text(proc)}

        installed = dict(
            line.split(" ", 1)
            for line in pacman(db, "-Q").stdout.splitlines()
            if " " in line
        )

    packages = []
    for line in proc.stdout.splitlines():
        parts = line.split(" ")
        if len(parts) == 4 and parts[3].isdigit() and parts[1] != UPDATER_PACKAGE:
            (repo, name, version, size) = parts
            packages.append({
                "repo": repo,
                "name": name,
                "old": installed.get(name),
                "new": version,
                "size": int(size),
            })
    return {
        "ok": True,
        "packages": packages,
        "download_size": sum(package["size"] for package in packages),
        "free_space": shutil.disk_usage("/").free,
    }


def check() -> dict:
    write_file(CHECKING, "")
    try:
        try:
            result = find_updates()
        except (OSError, subprocess.SubprocessError) as ex:
            result = {"ok": False, "kind": "internal", "error": str(ex)}
        result["ts"] = time.time()
        write_json(CHECK, result)
    finally:
        remove(CHECKING)
    update_manifest()
    log(f"Check: ok={result['ok']}, updates={len(result.get('packages', []))}")
    return result


def update_manifest() -> None:
    # KVMD reads this file each time when the main page is opened
    count = 0
    if load_settings()["mode"] != "off":
        count = len(read_json(CHECK).get("packages") or [])
    write_file(MANIFEST, "\n".join([
        "name: " + json.dumps(f"Updates ({count})" if count else "Updates"),
        "description: Check and install PiKVM updates",
        "icon: extras/updater/updater.svg",
        "path: extras/updater",
        "daemon: kvmd-updater",
        "place: 24",
        "",
    ]))


# ===== Install
def get_kvmd_version() -> str:
    proc = subprocess.run(
        ["pacman", "-Q", "kvmd"],
        env=ENV, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False,
    )
    return (proc.stdout.strip().split(" ")[-1] if proc.returncode == 0 else "")


def save_last(state: dict) -> bool:
    try:
        os.makedirs(LAST, mode=0o755, exist_ok=True)
        if os.path.exists(LOG):
            shutil.copyfile(LOG, f"{LAST}/install.log.tmp")
            shutil.copystat(LOG, f"{LAST}/install.log.tmp")
            shutil.chown(f"{LAST}/install.log.tmp", group="kvmd-updater")
            os.replace(f"{LAST}/install.log.tmp", f"{LAST}/install.log")
        write_json(f"{LAST}/install.json", state)
        return True
    except OSError:
        return False  # The filesystem is still read-only


def run_update(state: dict) -> int:
    saved = False
    size = 0
    with open(LOG, "w", encoding="utf-8") as file:
        os.fchmod(file.fileno(), 0o640)
        os.fchown(file.fileno(), 0, grp.getgrnam("kvmd-updater").gr_gid)
        with subprocess.Popen(
            ["pikvm-update", "--no-reboot"],
            env=ENV, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace",
        ) as proc:
            assert proc.stdout is not None
            for line in proc.stdout:
                line = redact(line)
                if size < LOG_LIMIT:
                    size += len(line)
                    file.write(line)
                    file.flush()
                if not saved:
                    # If the power goes out, the next boot will show that the update was interrupted
                    saved = save_last(state)
        return proc.returncode


def install() -> None:
    automatic = os.path.exists(AUTO_MARK)
    remove(AUTO_MARK)

    state = {
        "status": "running",
        "automatic": automatic,
        "started": time.time(),
        "boot_id": get_boot_id(),
        "kvmd_old": get_kvmd_version(),
        "updates": len(read_json(CHECK).get("packages") or []),
    }
    write_file(LOG, "")
    write_json(INSTALL, state)

    lock = take_lock(wait=True)  # A check may be running, let it finish
    assert lock is not None

    try:
        code = run_update(state)
    except OSError as ex:
        code = -1
        with open(LOG, "a", encoding="utf-8") as file:
            file.write(f"Can't run pikvm-update: {ex}\n")

    # See the exit codes in pikvm-update
    state["status"] = {
        0: "up-to-date",
        100: "installed",
        101: "config-broken",
    }.get(code, "failed")
    state["code"] = code
    state["finished"] = time.time()
    state["kvmd_new"] = get_kvmd_version()
    write_json(INSTALL, state)
    save_last(state)
    log(f"Install: status={state['status']}, code={code}")

    if state["status"] == "installed":
        os.sync()
        time.sleep(REBOOT_DELAY)  # Let the web page show the result
        subprocess.run(["systemctl", "reboot"], env=ENV, check=False)
    else:
        os.close(lock)
        if state["status"] == "up-to-date":
            check()
        notify_result(state)


# ===== Schedule
def get_slot(settings: dict, now: float) -> float:
    """
    Returns the latest scheduled time that has already come, in PiKVM's time zone.
    """

    today = datetime.date.fromtimestamp(now)
    for back in range(40):  # The first weekdays of two months are up to 35 days apart
        day = today - datetime.timedelta(days=back)
        if settings["every"] != "day" and day.weekday() != settings["weekday"]:
            continue
        if settings["every"] == "month" and day.day > 7:
            continue
        # If the clocks go back and this hour is repeated, it's always the first one. mktime() may return any of them.
        ts = datetime.datetime(day.year, day.month, day.day, settings["hour"]).timestamp()
        if ts <= now:
            return ts
    raise RuntimeError("Can't find the scheduled time")


def is_due(settings: dict, last: dict, now: float) -> bool:
    """
    Checks if there is still something to do for the latest scheduled time. If PiKVM was
    turned off or busy then, it remains due, and the installation is tried the next night.
    """

    slot = get_slot(settings, now)
    if slot < settings["ts"] <= now:
        return False  # It was before the settings were saved, so wait for the next one
    if slot <= get_notified().get("done", 0) <= now:
        return False
    return not (last.get("status") in ("installed", "up-to-date") and slot <= last["started"] <= now)


def set_done(every: str) -> None:
    # It's not important to remember this after a reboot if the next time is tomorrow anyway
    update_notified(save=(every != "day"), done=time.time())


# ===== Automatic mode
class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self.__path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.__path)


def ask_kvmd(path: str) -> dict:
    # KVMD allows requests from the local root without a password
    conn = UnixConnection(KVMD_SOCK, 10)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read()
        if resp.status != 200:
            raise RuntimeError(f"KVMD returned {resp.status} for {path}")
        return json.loads(body)["result"]
    finally:
        conn.close()


def read_ws_messages(file: io.BufferedReader) -> Iterator[bytes]:
    # Only what is needed to listen to KVMD: it sends each event as a single text frame
    while True:
        (first, length) = file.read(2)
        if length >= 126:  # The length is in the next 2 or 8 bytes. A masked frame can't come from a server
            length = int.from_bytes(file.read({126: 2, 127: 8}[length]), "big")
        if length > WS_LIMIT:
            raise RuntimeError("Too long message from KVMD")
        data = file.read(length)
        if first == 0x81:
            yield data
        elif first == 0x88:
            raise RuntimeError("KVMD has closed the connection")


def count_viewers() -> int:
    """
    Returns how many clients have opened the KVM page or VNC. A running streamer doesn't mean that
    someone is watching: V4 Plus and some other configurations keep it always on. So this is
    the same number that PiKVM shows on its OLED display. stream=0 means "don't count me".
    """

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(10)
        sock.connect(KVMD_SOCK)
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((
            "GET /ws?stream=0 HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        ).encode())
        with sock.makefile("rb") as file:
            status = file.readline(1024).split()
            if status[1:2] != [b"101"]:
                raise RuntimeError(f"KVMD returned {status} for /ws")
            while file.readline(8192).strip():
                pass  # Skip the headers
            deadline = time.monotonic() + 10
            for data in read_ws_messages(file):
                event = json.loads(data)
                if event["event_type"] == "clients":
                    sock.sendall(b"\x88\x80\0\0\0\0")  # Close the connection politely
                    return int(event["event"]["count"])
                if time.monotonic() > deadline:
                    break
    raise RuntimeError("KVMD didn't send the number of clients")


def get_busy_reason() -> str:
    try:
        if count_viewers() > 0:
            return "someone has the KVM page or VNC open"
        if (ask_kvmd("/msd").get("drive") or {}).get("connected"):
            return "the virtual drive is connected to the server"
    except Exception as ex:  # pylint: disable=broad-except
        log(f"Can't get the KVMD state: {ex!r}")
        return "can't find out if someone is connected"
    return ""


def is_in_window(hour: int, now: int) -> bool:
    return ((now - hour) % 24 < AUTO_WINDOW_HOURS)


def get_auto_block(settings: dict, last: dict, now: float) -> (str | None):
    """
    Returns None if it's not the time yet, an empty string if the installation
    is allowed, or the reason why it's not.
    """

    failed = (last.get("status") in ("running", "failed", "config-broken"))
    if failed and settings["ts"] < last.get("finished", last.get("started", 0)):
        return "paused, because the last update has failed. Save the settings again to resume"
    if is_in_window(settings["hour"], time.localtime(now).tm_hour) and is_due(settings, last, now):
        return ""
    return None


def auto() -> None:
    settings = load_settings()
    if settings["mode"] == "off":
        return

    lock = take_lock()
    if lock is None:
        log("Another job is running")
        return

    now = time.time()
    last = (read_json(INSTALL) or read_json(f"{LAST}/install.json"))
    last_check = read_json(CHECK)  # It doesn't survive a reboot, so there is always a check after it
    checked = last_check.get("ts", 0)
    if (
        not get_slot(settings, now) <= checked <= now
        or (not last_check.get("ok") and now - checked >= RETRY_FAILED_CHECK)
    ):
        last_check = check()

    if settings["mode"] != "install":
        if is_due(settings, last, now):
            notify_available(last_check, settings["every"])
        return

    reason = get_auto_block(settings, last, now)
    waiting = (reason == "")
    if waiting:
        result = read_json(CHECK)
        if not result.get("ok") or now - result["ts"] > FRESH_CHECK:
            result = check()
        if not result["ok"]:
            reason = "the check has failed"
        elif not result["packages"]:
            reason = None
            set_done(settings["every"])
        elif result["free_space"] < result["download_size"] * 2:
            reason = "not enough free space"
        else:
            reason = get_busy_reason()

    if reason is None:
        last_auto = read_json(AUTO)
        result = read_json(CHECK)
        if last_auto.get("waiting") and not is_in_window(settings["hour"], time.localtime(now).tm_hour):
            # The time is over, and the last attempt was unsuccessful too. Let the page show why.
            write_json(AUTO, {"ts": last_auto["ts"], "reason": last_auto["reason"], "skipped": True})
            notify_blocked(result, last_auto["reason"], settings["hour"])
        elif not last_auto.get("skipped") or (result.get("ok") and not result["packages"]):
            remove(AUTO)
    elif reason:
        log(f"Automatic installation: {reason}")
        write_json(AUTO, {"ts": now, "reason": reason, "waiting": waiting})
    else:
        remove(AUTO)
        write_file(AUTO_MARK, "")
        os.close(lock)
        start("kvmd-updater-install.service")


# ===== Requests from the web service
def start(unit: str) -> None:
    subprocess.run(["systemctl", "start", "--no-block", unit], env=ENV, check=False)


def take_request(name: str) -> (bytes | None):
    # This directory belongs to the unprivileged web service, so don't trust anything in it
    path = os.path.join(REQUESTS, name)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        return (os.read(fd, 4096) if stat.S_ISREG(os.fstat(fd).st_mode) else None)
    finally:
        os.close(fd)


def dispatch() -> None:
    found = {
        name: take_request(name)
        for name in ("settings", "pushover", "pushover-test", "check", "install")
    }

    # Always clean up, otherwise systemd will run this job again and again
    for name in os.listdir(REQUESTS):
        path = os.path.join(REQUESTS, name)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            remove(path)

    if found["settings"] is not None:
        try:
            save_settings(json.loads(found["settings"]))
        except ValueError as ex:
            log(f"Ignored invalid settings: {ex}")
    if found["pushover"] is not None:
        try:
            save_pushover(json.loads(found["pushover"]))
        except ValueError:
            log("Ignored invalid Pushover settings")
    if found["pushover-test"] is not None:
        start("kvmd-updater-pushover.service")
    if found["install"] is not None:
        remove(AUTO_MARK)
        start("kvmd-updater-install.service")
    elif found["check"] is not None:
        start("kvmd-updater-check.service")


def check_job() -> None:
    lock = take_lock()
    if lock is None:
        log("Another job is running")
        return
    if not check()["ok"]:
        sys.exit(1)


# =====
def main() -> None:
    jobs = {
        "check": check_job,
        "install": install,
        "auto": auto,
        "report": report,
        "dispatch": dispatch,
        "pushover-test": pushover_test,
    }
    if len(sys.argv) != 2 or sys.argv[1] not in jobs:
        sys.exit(f"Usage: {sys.argv[0]} {'|'.join(jobs)}")
    os.umask(0o022)
    jobs[sys.argv[1]]()


if __name__ == "__main__":
    main()
